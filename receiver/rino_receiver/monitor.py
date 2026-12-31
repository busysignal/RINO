"""Watches the configured frequencies: detects, records and reports each signal."""

import json
import logging
import os
import threading
import time
import uuid
from collections import deque
from datetime import datetime, timezone

import numpy as np

from . import __version__, clock, gps
from .dsp import Channel, Decimator, ToneMeter, lowpass, noise_density
from .sources import BufferedSource, SourceError

log = logging.getLogger("monitor")

BLOCK_S = 0.05
HANG_S = 0.5  # a drop-out shorter than this does not end a reception
UPDATE_S = 2.0  # how often an ongoing reception is refreshed on the map
NO_TONE_AFTER_S = 1.5  # with report_without_tone: wait this long for a tone first
MIN_PURITY = 0.45  # share of sub-audible energy that must be in one tone
MIN_TONE_DEV = 120.0  # Hz; real transmitters send CTCSS at about 500 to 800 Hz
# 2.6: the key-up is also recorded at the full width, for the fingerprint.
KEYUP_RATE = 240000  # samples per second. An SDR that is faster is brought down to about this
KEYUP_BEFORE, KEYUP_AFTER = 10, 30  # blocks: half a second before, and one and a half after


def iso(t):
    """Formats a time as ISO 8601 in UTC, with milliseconds.

    Args:
        t: Unix seconds.

    Returns:
        Such as 2026-12-29T14:05:09.123Z.
    """
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


class Running:
    """Mean, highest value and latest values of a series, in a fixed amount of memory."""

    def __init__(self):
        self.n, self.total, self.top, self.last = 0, 0.0, -1e9, deque(maxlen=20)

    def add(self, v):
        """Takes in one more value.

        Args:
            v: The value.
        """
        v = float(v)
        self.n, self.total, self.top = self.n + 1, self.total + v, max(self.top, v)
        self.last.append(v)

    def mean(self):
        """Returns the mean of all values, or None if there are none."""
        return round(self.total / self.n, 1) if self.n else None

    def recent(self):
        """Returns the mean of the last 20 values, or None if there are none."""
        return round(sum(self.last) / len(self.last), 1) if self.n else None

    def highest(self):
        """Returns the largest value, or None if there are none."""
        return round(self.top, 1) if self.n else None


class Sampled:
    """For a median: keeps every value at first, and an ever wider spaced selection later."""

    def __init__(self, most=1000):
        self.values, self.most, self.step, self.skip = [], most, 1, 0

    def add(self, v):
        """Takes in one more value. When the list is full, every second one is dropped.

        Args:
            v: The value.
        """
        self.skip += 1
        if self.skip < self.step:
            return
        self.skip = 0
        self.values.append(v)
        if len(self.values) >= self.most:
            self.values, self.step = self.values[::2], self.step * 2

    def median(self):
        """Returns the median of the kept values, or None if there are none."""
        return round(float(np.median(self.values)), 2) if self.values else None


class KeyUp:
    """The moment in which a transmitter comes on the air, at the full width.

    Only a few numbers for each sample are kept: 8 bits, like those of an RTL-SDR. It is about 1 MB.
    """

    def __init__(self, chan, before):
        """Starts with the blocks from just before the signal.

        Args:
            chan: The Channel that finds the frequency in the SDR's band.
            before: Blocks of the SDR's samples, the oldest first.
        """
        rate, n = chan.rate, len(chan.osc)
        self.decim = max(
            (d for d in range(1, max(rate // KEYUP_RATE, 1) + 1) if not (rate % d or n % d)),
            default=1,
        )
        self.rate, self.chan = rate // self.decim, chan
        self.fir = (
            Decimator(lowpass(self.rate * 0.35, self.rate * 0.25, rate), self.decim, np.complex64)
            if self.decim > 1
            else None
        )
        self.phase, self.parts = 1.0 + 0j, []
        self.left = len(before) + KEYUP_AFTER
        self.before = len(before)
        for x in before:
            self.add(x)

    def add(self, x):
        """Takes in one block, until there are enough.

        Args:
            x: The SDR's samples.
        """
        if self.left <= 0:
            return
        self.left -= 1
        y = x * self.chan.osc * np.complex64(self.phase)
        self.phase *= self.chan.step
        self.phase /= abs(self.phase)
        self.parts.append(self.fir.process(y) if self.fir else y)

    def save(self, path):
        """Writes the file.

        Args:
            path: Its path.

        Returns:
            Its description for the report, or None if it could not be written.
        """
        iq = np.concatenate(self.parts).astype(np.complex64) if self.parts else np.zeros(0)
        self.parts = []
        if not len(iq):
            return None
        flat = iq.view(np.float32)
        scale = float(np.abs(flat).max()) or 1.0
        try:
            with open(path, "wb") as fh:
                fh.write(np.round(flat / scale * 127).astype(np.int8).tobytes())
                fh.flush()
                os.fsync(fh.fileno())
        except OSError as e:
            log.error("cannot write the key-up: %s", e)
            return None
        return {
            "rate": self.rate,
            "samples": len(iq),
            "before_s": round(self.before * BLOCK_S, 3),
            "scale": round(scale, 6),
        }


class Reception:
    """One transmission heard on one frequency by one SDR."""

    def __init__(self, mon, start, preroll):
        self.mon, self.start = mon, start
        self.blocks = list(preroll)
        self.rec_start = start - len(preroll) * BLOCK_S
        self.fh, self.samples = None, 0
        self.active = False  # reported to the server
        self.tone_ok = False
        self.hits = 0
        self.tones, self.offsets, self.snrs, self.rssis = (
            Sampled(),
            Sampled(),
            Running(),
            Running(),
        )
        # gaps: (sample number, time) where the IQ goes on after a loss
        self.lost_ms, self.gaps = 0, []
        self.stopped = False  # the IQ file is at its limit, or could not be written
        self.clock_offset = clock.offset()
        self.last_heard = self.last_update = start
        stamp = datetime.fromtimestamp(start, timezone.utc).strftime("%Y%m%dT%H%M%S%f")[:-3]
        self.id = f"{mon.cfg.site_id}_{mon.sdr.name}_{mon.freq}_{stamp}Z"
        self.path = os.path.join(mon.cfg.rec_dir, "recordings", self.id)
        # 2.5: names this recording for good, also when it is copied, exported or renamed.
        self.guid = str(uuid.uuid4())
        self.way = gps.Path(gps.HERE, start) if gps.HERE else None  # 3.2
        self.saving = None  # the thread of save_now()
        self.keyup = None  # a KeyUp while it is taken in, then its description

    def add(self, iq):
        """Takes in the IQ of one block: into the file, or into memory until the tone is known.

        Args:
            iq: Complex samples at the IQ rate.
        """
        if self.fh:
            self._write(iq)
            return
        self.blocks.append(iq)
        keep = int((self.mon.cfg.pre_s + 5) / BLOCK_S)
        if len(self.blocks) > keep:  # still waiting for the tone: keep the recent part
            self.rec_start += (len(self.blocks) - keep) * BLOCK_S
            self.blocks = self.blocks[-keep:]

    def _write(self, iq):
        """Appends samples to the IQ file as pairs of 16-bit numbers.

        Stops at the length limit, and at the first error, such as a full disk.

        Args:
            iq: Complex samples at the IQ rate.
        """
        if self.stopped or self.samples >= self.mon.cfg.max_s * self.mon.sdr.iq_rate:
            self.stopped = True
            return
        raw = np.empty(len(iq) * 2, "<i2")
        raw[0::2] = np.clip(iq.real * 32767, -32767, 32767)
        raw[1::2] = np.clip(iq.imag * 32767, -32767, 32767)
        try:
            self.fh.write(raw.tobytes())
            self.samples += len(iq)
        except OSError as e:
            log.error("cannot write the recording: %s", e)
            self.mon.cfg_error = f"cannot write recordings: {e.strerror}"
            self.stopped = True

    def activate(self):
        """Starts to report this signal: opens its file, and writes what waited in memory."""
        self.active = True
        try:
            # Says that a recording is under way. After a power cut, recover() finds it.
            write_json(self.path + ".recording", self.record("start"))
            self.fh = open(self.path + ".sigmf-data", "wb")
        except OSError as e:
            log.error("cannot create the recording: %s", e)
            self.blocks = []
            return
        for b in self.blocks:
            self._write(b)
        self.blocks = []

    def save_now(self):
        """3.2: a car can lose its power at any moment: what is recorded goes to the disk every few seconds.

        In a thread, because a memory card can take its time, and the radio must not wait.
        """
        if not self.fh or self.stopped or self.saving and self.saving.is_alive():
            return
        try:
            self.fh.flush()
            fd = os.dup(self.fh.fileno())
        except OSError:
            return  # finish_file() will say so

        def save():
            """Waits for the disk."""
            try:
                os.fdatasync(fd)
            except OSError as e:
                log.warning("the recording is not safe on the disk: %s", e)
            finally:
                os.close(fd)

        self.saving = threading.Thread(target=save, daemon=True)
        self.saving.start()

    def lost(self, blocks, t):
        """Samples are missing before the block that ends at t."""
        self.lost_ms += round(blocks * BLOCK_S * 1000)
        if self.fh and not self.stopped and len(self.gaps) < 1000:
            self.gaps.append((self.samples, round(t - BLOCK_S, 3)))

    def finish_file(self):
        """Closes the IQ file safely.

        Returns:
            How many samples it really holds.
        """
        if not self.fh:
            return 0
        # Everything must be on the disk before anybody is told that the file is complete.
        try:
            self.fh.flush()
            self.fh.truncate(self.samples * 4)  # a full disk can leave part of a block
            os.fsync(self.fh.fileno())
        except OSError as e:
            log.error("cannot finish the recording: %s", e)
        finally:
            try:
                self.fh.close()
            except OSError:
                pass
        try:
            # Trust the disk, not the counter.
            size = os.path.getsize(self.path + ".sigmf-data")
        except OSError:
            size = 0
        self.samples = min(self.samples, size // 4)
        return self.samples

    def record(self, state, end=None):
        """Describes this signal for the server.

        Args:
            state: "start", "update" or "end".
            end: When it ended, in Unix seconds, or None.

        Returns:
            A dictionary, as docs/API.md describes it.
        """
        synced, error_ms = clock.state()
        last = end or self.last_heard
        return {
            "id": self.id,
            "guid": self.guid,
            **({"path": list(self.way.points), "typed": self.way.typed} if self.way else {}),
            **({"keyup": self.keyup} if isinstance(self.keyup, dict) else {}),
            "state": state,
            "sdr": self.mon.sdr.name,
            "frequency": self.mon.freq,
            "start": round(self.start, 3),
            "end": round(end, 3) if end else None,
            "duration": round(max(last - self.start, 0), 2),
            "ctcss_expected": self.mon.tone,
            "ctcss_ok": self.tone_ok,
            "ctcss_measured": self.tones.median(),
            "snr_db": self.snrs.recent(),
            "snr_max_db": self.snrs.highest(),
            "snr_avg_db": self.snrs.mean(),
            "rssi_dbfs": self.rssis.recent(),
            "offset_hz": self.offsets.median(),
            "record_start": round(self.rec_start, 3),
            "iq_rate": self.mon.sdr.iq_rate,
            "iq_samples": self.samples,
            "lost_ms": self.lost_ms,
            "clock_synced": synced,
            "clock_error_ms": error_ms,
            "clock_jump": abs(clock.offset() - self.clock_offset) > 0.5,
        }


class ChannelMonitor:
    """The detector for one frequency on one SDR."""

    def __init__(self, cfg, sdr, freq, tone, block_len, emit, finished):
        self.cfg, self.sdr, self.freq, self.tone = cfg, sdr, freq, tone
        self.chan = Channel(sdr.sample_rate, sdr.iq_rate, freq - sdr.center_hz, block_len)
        self.meter = ToneMeter(sdr.iq_rate)
        self.emit, self.finished = emit, finished
        self.preroll = deque(maxlen=max(int(cfg.pre_s / BLOCK_S), 1))
        self.wide = deque(maxlen=KEYUP_BEFORE)  # the SDR's own samples from just now
        self.rx = None
        self.cfg_error = None

    def process(self, x, t_end, n0, lost=0):
        """Takes in one block of the SDR's samples, and acts on what it holds.

        Args:
            x: Complex samples at the SDR's rate.
            t_end: When the block ended, in Unix seconds.
            n0: Noise density of the SDR at the moment.
            lost: Blocks that were lost just before this one.
        """
        if lost:
            self.wide.clear()  # a key-up with a gap in it would mislead
        self.wide.append(x)
        iq, fm, power = self.chan.process(x)
        snr = 10 * np.log10(power / (n0 * self.chan.noise_bw) + 1e-12)
        start = t_end - BLOCK_S
        # Quiet so far. Does a signal begin?
        if self.rx is None:
            if snr >= self.sdr.squelch_db:
                self.meter.reset()
                self.rx = Reception(self, start, self.preroll)
                # Not right after another signal: then the beginning cannot be seen.
                if len(self.wide) == KEYUP_BEFORE:
                    self.rx.keyup = KeyUp(self.chan, list(self.wide)[:-1])
                self.cfg_error = None
            else:
                self.preroll.append(iq)
                return
        # A signal is going on. Losses are noted, because the IQ has a gap there.
        rx = self.rx
        if lost:
            rx.lost(lost, t_end)
            self.meter.reset()  # its phase does not go on across a gap
            if isinstance(rx.keyup, KeyUp) and rx.keyup.left > 0:
                rx.keyup = None
        rx.add(iq)
        if isinstance(rx.keyup, KeyUp):
            rx.keyup.add(x)
        # 2 dB of hysteresis, so a signal near the threshold does not chatter.
        if snr >= self.sdr.squelch_db - 2:
            rx.last_heard = t_end
            rx.snrs.add(snr)
            rx.rssis.add(10 * np.log10(power + 1e-12))
            self.meter.process(fm)
            self._tone(rx, float(np.mean(fm)))
        elif t_end - rx.last_heard >= HANG_S:
            self.close()
            return
        # Report it once its tone is right, or after a while if any tone is wanted.
        if not rx.active and (
            rx.tone_ok or (self.sdr.report_without_tone and t_end - rx.start >= NO_TONE_AFTER_S)
        ):
            if rx.way:
                rx.way.add(t_end, rx.snrs.recent())
            rx.activate()
            rx.last_update = t_end
            log.info(
                "%s %.4f MHz: signal, tone %s, SNR %.0f dB",
                self.sdr.name,
                self.freq / 1e6,
                rx.record("start")["ctcss_measured"],
                snr,
            )
            self.emit(rx.record("start"))
        elif rx.active and t_end - rx.last_update >= UPDATE_S:
            rx.last_update = t_end
            if rx.way:
                rx.way.add(t_end, rx.snrs.recent())
                rx.save_now()
            self.emit(rx.record("update"))

    def _tone(self, rx, offset):
        """Measures the tone, and decides whether it is the right one.

        Args:
            rx: The reception under way.
            offset: Mean frequency error of this block in Hz.
        """
        m = self.meter.measure()
        if m is None:
            return
        hz, dev, purity = m
        rx.offsets.add(offset)
        # No clear tone in this window.
        if purity < MIN_PURITY or dev < MIN_TONE_DEV:
            rx.hits = 0
            return
        # Three good readings in a row are needed, so that noise cannot pass.
        match = abs(hz - self.tone) <= self.sdr.tolerance
        rx.hits = rx.hits + 1 if match else 0
        if rx.hits >= 3 and not rx.tone_ok:
            rx.tone_ok = True
            rx.tones = Sampled()  # drop readings from before the tone settled
        if match or not rx.tone_ok:
            rx.tones.add(hz)

    def close(self):
        """Ends the reception under way: finishes its file, and sends the final report."""
        rx, self.rx = self.rx, None
        self.preroll.clear()
        self.wide.clear()
        if rx is None or not rx.active:
            return
        rx.finish_file()
        # A signal shorter than the key-up's one and a half seconds ends within it: that is fine.
        rx.keyup = rx.keyup.save(rx.path + ".keyup") if isinstance(rx.keyup, KeyUp) else None
        final = rx.record("end", rx.last_heard)
        write_sidecars(self.cfg, rx.path, final, rx.gaps)
        log.info(
            "%s %.4f MHz: ended after %.1f s", self.sdr.name, self.freq / 1e6, final["duration"]
        )
        self.emit(final)
        self.finished()


def write_json(path, obj):
    """Complete or not at all, also when the power fails."""
    with open(path + ".tmp", "w") as fh:
        json.dump(obj, fh, indent=1)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(path + ".tmp", path)


def write_sidecars(cfg, path, rec, gaps=()):
    """Writes the SigMF description, and the .pending file that queues the upload."""
    # A report that an earlier version left behind has no GUID. It gets none later: see VERSIONING.md.
    place = gps.best(rec.get("path"), rec.get("typed")) if cfg.mobile else (cfg.lat, cfg.lon)
    own = {}
    if rec.get("guid"):
        own = {
            "core:extensions": [{"name": "rino", "version": "1.0.0", "optional": True}],
            "rino:guid": rec["guid"],
        }
    meta = {
        "global": {
            "core:datatype": "ci16_le",
            "core:sample_rate": rec["iq_rate"],
            "core:version": "1.0.0",
            "core:recorder": f"rino {__version__}",
            "core:description": f"{cfg.site_id} {cfg.site_name}, {rec['sdr']}, "
            f"CTCSS {rec['ctcss_measured']} Hz",
            **(
                {"core:geolocation": {"type": "Point", "coordinates": [place[1], place[0]]}}
                if place
                else {}
            ),
            **own,
            **({"rino:keyup": rec["keyup"]} if rec.get("keyup") else {}),
        },
        "captures": [
            {
                "core:sample_start": 0,
                "core:frequency": rec["frequency"],
                "core:datetime": iso(rec["record_start"]),
            }
        ],
        "annotations": [],
    }
    # After lost samples a new capture begins, with its own time: that is how SigMF describes a
    # gap.
    meta["captures"] += [
        {"core:sample_start": n, "core:frequency": rec["frequency"], "core:datetime": iso(t)}
        for n, t in gaps
        if 0 < n < rec["iq_samples"]
    ]
    try:
        write_json(path + ".sigmf-meta", meta)
        # 2.6: the queue of the analysis. It comes first, so that no recording is forgotten.
        if rec.get("guid") and rec.get("ctcss_expected") and rec["iq_samples"]:
            write_json(path + ".analyze", rec)
        write_json(path + ".pending", rec)
        if os.path.exists(path + ".recording"):
            os.remove(path + ".recording")
    except OSError as e:
        # The .recording file stays, so the next start can still finish this.
        log.error("cannot write recording details: %s", e)


def recover(cfg):
    """At start: finishes recordings that a power cut or crash interrupted.

    Returns (finished, orphans).

    What cannot be known any more is left open: such a recording has no end time and is marked
    incomplete. Files without any description are renamed to .orphan and kept.
    """
    folder, finished, orphans = os.path.join(cfg.rec_dir, "recordings"), 0, 0
    names = set(os.listdir(folder))
    for name in sorted(names):
        base, ext = os.path.splitext(os.path.join(folder, name))
        if ext == ".tmp":
            os.remove(os.path.join(folder, name))
        elif ext == ".recording":
            short = os.path.basename(base)
            if (
                short + ".pending" in names
                or short + ".sigmf-meta" in names
                and short + ".rejected" in names
            ):
                os.remove(base + ext)
                continue
            try:
                with open(base + ext) as fh:
                    rec = json.load(fh)
                size = (
                    os.path.getsize(base + ".sigmf-data")
                    if os.path.exists(base + ".sigmf-data")
                    else 0
                )
                rec.update(state="end", end=None, incomplete=True, iq_samples=size // 4)
                heard = rec["record_start"] + rec["iq_samples"] / rec["iq_rate"] - rec["start"]
                rec["duration"] = round(max(heard, rec["duration"]), 2)
                if cfg.mobile and not rec.get("typed"):  # 3.2: the trail knows the way
                    found = gps.Trail(cfg.rec_dir, None).between(
                        rec["start"], rec["start"] + rec["duration"]
                    )
                    path = rec.get("path") or []
                    path += [p for p in found if not path or p[0] > path[-1][0]]
                    rec["path"] = path[:: len(path) // gps.POINTS + 1]
                if size % 4:
                    os.truncate(base + ".sigmf-data", size // 4 * 4)
                write_sidecars(cfg, base, rec)
                finished += 1
            except (ValueError, KeyError, TypeError) as e:
                log.error("%s is damaged: %s", name, e)
                os.replace(base + ext, base + ".corrupt")
        elif ext == ".sigmf-data":
            short = os.path.basename(base)
            if not any(
                short + e in names for e in (".recording", ".sigmf-meta", ".pending", ".rejected")
            ):
                os.replace(base + ext, base + ".orphan")
                orphans += 1
    if finished or orphans:
        log.warning(
            "after an interruption: %d recordings finished, %d files without description set aside",
            finished,
            orphans,
        )
    return finished, orphans


DEAD_S = 10  # an SDR that sends one and the same value for so long hangs


class SdrWorker(threading.Thread):
    """Runs one SDR, and restarts it if it is unplugged or fails."""

    def __init__(self, cfg, sdr, emit, finished):
        super().__init__(name=sdr.name, daemon=True)
        self.cfg, self.sdr, self.emit, self.finished = cfg, sdr, emit, finished
        self.stopping = threading.Event()
        self.on_air = False  # whether a signal is being received now
        self.status = {
            "name": sdr.name,
            "driver": sdr.driver,
            "ok": False,
            "error": "starting",
            "noise_dbfs": None,
            "lost_ms": 0,
            "channels": [
                {"frequency": f, "ctcss": t, "squelch_db": sdr.squelch_db} for f, t in sdr.channels
            ],
        }

    def run(self):
        """Receives until stopped. After an error, tries again after 2 to 60 seconds."""
        delay = 2
        while not self.stopping.is_set():
            started = time.monotonic()
            try:
                self._receive()
            except SourceError as e:
                log.error("%s: %s", self.sdr.name, e)
                self.status.update(ok=False, error=str(e))
            except Exception as e:
                log.exception("%s: unexpected error", self.sdr.name)
                self.status.update(ok=False, error=f"unexpected error: {e}")
            if time.monotonic() - started > 60:
                delay = 2
            self.stopping.wait(delay)
            delay = min(delay * 2, 60)

    def _receive(self):
        # One source, and one monitor for each frequency that it carries.
        """Opens the SDR, and hands its samples to the monitors of its channels.

        Raises:
            SourceError: If the SDR cannot be opened or stops.
        """
        block_len = int(self.sdr.sample_rate * BLOCK_S)
        source = BufferedSource(self.sdr, block_len)
        chans = [
            ChannelMonitor(self.cfg, self.sdr, f, t, block_len, self.emit, self.finished)
            for f, t in self.sdr.channels
        ]
        log.info(
            "%s: listening on %s",
            self.sdr.name,
            ", ".join(f"{f / 1e6:.4f} MHz (CTCSS {t})" for f, t in self.sdr.channels),
        )
        count = dropped = 0
        dead = None  # since when all samples are the same
        shift = clock.offset()
        try:
            while not self.stopping.is_set():
                t_end, x = source.read()
                # 3.4: an SDR can hang and go on sending one and the same value.
                if x.size and (x == x[0]).all():
                    dead = dead or t_end
                    if t_end - dead > DEAD_S:
                        raise SourceError("the SDR sends only one and the same value")
                else:
                    dead = None
                # The noise of the whole band is the reference for every channel.
                n0 = noise_density(x, self.sdr.sample_rate) + 1e-20
                if all(c.rx is None for c in chans):
                    shift = clock.offset()  # never during a reception: see clock.py
                for c in chans:
                    c.process(x, t_end + shift, n0, source.lost)
                self.on_air = any(c.rx is not None for c in chans)
                count += 1
                # About twice a second, refresh what the status page and the server see.
                if count % 20 == 0:
                    err = next((c.cfg_error for c in chans if c.cfg_error), None)
                    if source.dropped > dropped:
                        self.status["lost_ms"] += round(
                            (source.dropped - dropped) * BLOCK_S * 1000
                        )
                        dropped = source.dropped
                        err = "this computer is too slow: samples were dropped"
                        log.warning("%s: %s", self.sdr.name, err)
                    self.status.update(
                        ok=True,
                        error=err,
                        noise_dbfs=round(10 * np.log10(n0 * chans[0].chan.noise_bw), 1),
                    )
        except SourceError as e:
            self.status.update(
                ok=False, error=str(e)
            )  # 3.4: at once. Closing a hung SDR takes time
            raise
        finally:
            self.on_air = False
            for c in chans:
                c.close()
            source.close()

    def stop(self):
        """Asks the thread to end. It finishes the recording under way first."""
        self.stopping.set()
