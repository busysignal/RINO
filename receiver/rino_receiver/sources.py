"""IQ sources. Each one yields complex64 blocks of a fixed length."""

import logging
import os
import queue
import re
import subprocess
import threading
import time

import numpy as np

log = logging.getLogger(__name__)


class SourceError(Exception):
    """The SDR cannot be used. The text is meant for people."""

    pass


class ProgramSource:
    """An SDR read through its standard command-line program, which writes 8-bit IQ to a pipe."""

    PROGRAM = PACKAGE = ""

    def __init__(self, cfg, block_len):
        self.nbytes = block_len * 2
        try:
            self.proc = subprocess.Popen(
                [self.PROGRAM] + self.arguments(cfg),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
        except FileNotFoundError:
            raise SourceError(
                f"{self.PROGRAM} is not installed (sudo apt install {self.PACKAGE})"
            ) from None
        self.messages = []
        threading.Thread(target=self._stderr, daemon=True).start()

    def _stderr(self):
        """Keeps the last messages of the program. Runs in a thread of its own."""
        for line in self.proc.stderr:
            self.messages = (self.messages + [line.decode(errors="replace").strip()])[-12:]

    def read(self):
        """The bytes as the program sends them: a quarter of the memory of finished samples."""
        raw = self.proc.stdout.read(self.nbytes)
        if len(raw) < self.nbytes:
            time.sleep(0.2)
            text = " ".join(self.messages).lower()
            if "claim_interface error -6" in text or "resource busy" in text:
                raise SourceError("the SDR is in use by another program")
            bad = [
                m
                for m in self.messages
                if any(
                    w in m.lower()
                    for w in ("no supported", "no matching", "not found", "fail", "error")
                )
            ]
            raise SourceError(bad[-1] if bad else "the SDR stopped sending samples")
        return raw

    def close(self):
        """Stops the program."""
        # Stop it politely, so it can switch the radio off. It must be able to empty its pipe.
        self.proc.terminate()
        threading.Thread(target=self._drain, daemon=True).start()
        try:
            self.proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                # 3.4: stuck in the USB driver, where nothing can end it. Waiting for ever hid the fault.
                log.error("%s hangs in the USB driver and cannot be ended", self.PROGRAM)

    def _drain(self):
        """Drops what the program still sends."""
        while self.proc.stdout.read(65536):
            pass


class RtlSdr(ProgramSource):
    """RTL-SDR dongles, including the Nooelec NESDR series."""

    PROGRAM, PACKAGE = "rtl_sdr", "rtl-sdr"

    @classmethod
    def connected(cls):
        """Lists the serial numbers of all dongles, as rtl_sdr counts them.

        Returns [(number, serial)]. Asked for a dongle that cannot exist, rtl_sdr lists them all
        and ends without opening one.
        """
        try:
            r = subprocess.run(
                [cls.PROGRAM, "-d", "list-only-no-such-dongle", "-f", "100000000", "-"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                timeout=10,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return []
        return [
            (int(n), serial.strip())
            for n, serial in re.findall(
                r"^ *(\d+):.*?, SN: ?(.*)$", r.stderr.decode(errors="replace"), re.M
            )
        ]

    @classmethod
    def find(cls, device, alone=False):
        """2.1.1: finds what to give to rtl_sdr -d for the dongle with this serial number.

        Left alone, rtl_sdr takes a serial number of digits, such as the usual 00000001, for a
        place in its list.

        2.6.1: a serial number that was changed later no longer stops a site with a single dongle.

        Args:
            device: The serial number in the settings.
            alone: Whether this is the only RTL-SDR in the settings.

        Returns:
            Its place in the list, as text.

        Raises:
            SourceError: If it is not clear which dongle is meant.
        """
        found = cls.connected()
        if not found:
            return device  # rtl_sdr itself then says what is wrong
        same = [n for n, serial in found if serial == device]
        if len(same) > 1:
            raise SourceError(
                f"{len(same)} RTL-SDRs have the serial number {device}. Give each its own: run the "
                "installer with --setup"
            )
        begins = [n for n, serial in found if serial.startswith(device)]
        if same or len(begins) == 1:
            return str((same or begins)[0])
        if re.fullmatch(r"\d", device) and int(device) < len(found):
            return device  # a place in the list, as earlier versions allowed
        # One in the settings and one connected: there is nothing to mix up.
        if alone and len(found) == 1:
            log.warning(
                "the settings name the RTL-SDR %s, but the connected one has the serial number %s. It is "
                "the only one, so it is used. To correct the settings: sudo rino-update client --setup",
                device,
                found[0][1] or "(none)",
            )
            return str(found[0][0])
        raise SourceError(
            f"no RTL-SDR with the serial number {device} is connected. Connected: "
            + ", ".join(s or "one without a number" for _, s in found)
            + ". To choose again: sudo rino-update client --setup"
            + (
                ". A dongle holds only about 11 to 15 characters: a longer number was never stored"
                if len(device) > 15
                else ""
            )
        )

    @staticmethod
    def arguments(cfg):
        """Builds the command line of rtl_sdr.

        Args:
            cfg: Settings of the SDR.

        Returns:
            The arguments without the program's name.
        """
        args = [
            "-f",
            str(cfg.tune_hz),
            "-s",
            str(cfg.sample_rate),
            "-g",
            "0" if cfg.gain is None else str(cfg.gain),
            "-b",
            "16384",
        ]
        return args + (["-d", RtlSdr.find(cfg.device, cfg.alone)] if cfg.device else []) + ["-"]

    @staticmethod
    def convert(raw):
        """Turns unsigned 8-bit pairs into complex samples from -1 to 1.

        Args:
            raw: Bytes as the program sends them.

        Returns:
            Complex samples.
        """
        iq = (np.frombuffer(raw, np.uint8).astype(np.float32) - 127.4) / 128
        return iq.view(np.complex64)


class HackRf(ProgramSource):
    """HackRF One and compatible boards. Only the receive mode is ever used."""

    PROGRAM, PACKAGE = "hackrf_transfer", "hackrf"

    @staticmethod
    def arguments(cfg):
        """Builds the command line of hackrf_transfer, for receiving only.

        Args:
            cfg: Settings of the SDR.

        Returns:
            The arguments without the program's name.
        """
        o = cfg.options
        args = [
            "-r",
            "-",
            "-f",
            str(cfg.tune_hz),
            "-s",
            str(cfg.sample_rate),
            "-a",
            "1" if o.get("amp") else "0",
            "-l",
            str(o.get("lna_gain", 24)),
            "-g",
            str(o.get("vga_gain", 30)),
        ]
        return args + (["-d", cfg.device] if cfg.device else [])

    @staticmethod
    def convert(raw):
        """Turns signed 8-bit pairs into complex samples from -1 to 1.

        Args:
            raw: Bytes as the program sends them.

        Returns:
            Complex samples.
        """
        iq = np.frombuffer(raw, np.int8).astype(np.float32) / 128
        return iq.view(np.complex64)


class Soapy:
    """Any other SDR with a SoapySDR driver: Airspy, SDRplay, LimeSDR, USRP and others."""

    def __init__(self, cfg, block_len):
        try:
            import SoapySDR
            from SoapySDR import SOAPY_SDR_CF32, SOAPY_SDR_RX
        except ImportError:
            raise SourceError(
                "SoapySDR is not installed (sudo apt install python3-soapysdr soapysdr-module-all)"
            ) from None
        self.n, self.overflows = block_len, 0
        try:
            self.dev = SoapySDR.Device(cfg.device)
            self.dev.setSampleRate(SOAPY_SDR_RX, 0, cfg.sample_rate)
            actual = self.dev.getSampleRate(SOAPY_SDR_RX, 0)
            if abs(actual - cfg.sample_rate) > 1:
                raise SourceError(
                    f"the SDR does not support sample_rate {cfg.sample_rate} "
                    f"(it chose {actual:.0f})"
                )
            self.dev.setFrequency(SOAPY_SDR_RX, 0, cfg.tune_hz)
            if cfg.options.get("antenna"):
                self.dev.setAntenna(SOAPY_SDR_RX, 0, cfg.options["antenna"])
            if cfg.gain is None:
                self.dev.setGainMode(SOAPY_SDR_RX, 0, True)
            else:
                if self.dev.hasGainMode(SOAPY_SDR_RX, 0):
                    self.dev.setGainMode(SOAPY_SDR_RX, 0, False)
                self.dev.setGain(SOAPY_SDR_RX, 0, cfg.gain)
            self.stream = self.dev.setupStream(SOAPY_SDR_RX, SOAPY_SDR_CF32)
            self.dev.activateStream(self.stream)
        except RuntimeError as e:
            raise SourceError(str(e)) from None

    def read(self):
        """Reads one block.

        Returns:
            Complex samples.

        Raises:
            SourceError: If the SDR sends nothing for 5 seconds.
        """
        out, got = np.empty(self.n, np.complex64), 0
        deadline = time.monotonic() + 5
        while got < self.n:
            r = self.dev.readStream(self.stream, [out[got:]], self.n - got, timeoutUs=500000)
            # -1 is a timeout and -4 an overflow in the driver: both can pass.
            if r.ret > 0:
                got += r.ret
            elif r.ret == -4:
                self.overflows += 1
            elif r.ret not in (0, -1, -4) or time.monotonic() > deadline:  # timeout, overflow
                raise SourceError(f"the SDR stopped sending samples (code {r.ret})")
        return out

    def close(self):
        """Closes the stream. Errors do not matter any more."""
        try:
            self.dev.deactivateStream(self.stream)
            self.dev.closeStream(self.stream)
        except Exception:
            pass


def synth_fm(
    n,
    rate,
    offset_hz,
    start_sample=0,
    ctcss=162.2,
    ctcss_dev=600.0,
    audio_dev=2000.0,
    amplitude=0.1,
):
    """A narrow-band FM transmission with a CTCSS tone and warbling audio."""
    t = (start_sample + np.arange(n)) / rate
    phase = 2 * np.pi * offset_hz * t
    if ctcss:
        phase += ctcss_dev / ctcss * np.sin(2 * np.pi * ctcss * t)
    phase += (
        audio_dev / 1000 * np.sin(2 * np.pi * 1000 * t) * (0.6 + 0.4 * np.sin(2 * np.pi * 3 * t))
    )
    return (amplitude * np.exp(1j * phase)).astype(np.complex64)


# 2.6: pretend transmitters, each with its own character: frequency error (ppm), exact tone (Hz) and its
# deviation (Hz), rise of the power (ms), and how the frequency swings in: by how many Hz, for how many
# ms, and how often a second. The last value is a steady whine: its frequency and deviation in Hz.
RADIOS = (
    dict(ppm=1.1, tone=0.02, dev=610, rise=1.5, swing=4200, calm=9, turns=55, whine=(0, 0)),
    dict(ppm=-0.8, tone=-0.09, dev=720, rise=4.0, swing=-2600, calm=18, turns=20, whine=(0, 0)),
    dict(ppm=0.2, tone=0.14, dev=520, rise=0.6, swing=1200, calm=4, turns=0, whine=(3700, 60)),
    dict(ppm=1.9, tone=0.02, dev=655, rise=1.6, swing=3900, calm=10, turns=50, whine=(0, 0)),
)


def synth_radio(radio, n, rate, offset_hz, start, tone, freq, amplitude=0.1, audio_dev=2000.0):
    """One of the pretend transmitters, from its key-up on.

    Args:
        radio: One of RADIOS.
        n: How many samples.
        rate: Samples per second.
        offset_hz: Where the channel lies in the received band.
        start: Number of the first sample, counted from the key-up. Below 0 there is nothing.
        tone: Nominal CTCSS tone in Hz.
        freq: Frequency on the air in Hz, for the frequency error.
        amplitude: Amplitude once it is settled.
        audio_dev: Deviation of the pretend voice in Hz.

    Returns:
        Complex samples.
    """
    t = (start + np.arange(n)) / rate
    on = np.clip(t, 0, None)
    hz, whine, dev = tone + radio["tone"], *radio["whine"]
    phase = 2 * np.pi * (offset_hz + radio["ppm"] * freq / 1e6) * on
    phase += radio["dev"] / hz * np.sin(2 * np.pi * hz * on)
    # The voice comes and goes, as in speech.
    talk = (
        audio_dev
        / 700
        * (np.sin(2 * np.pi * 0.7 * on) > -0.2)
        * (0.6 + 0.4 * np.sin(6 * np.pi * on))
    )
    phase += talk * np.sin(2 * np.pi * 700 * on)
    if whine:
        phase += dev / whine * np.sin(2 * np.pi * whine * on)
    # A damped swing of the frequency, as phase: the integral of exp(-t/calm) * cos(turns * t).
    k = -1000 / radio["calm"] + 2j * np.pi * radio["turns"]
    phase += 2 * np.pi * radio["swing"] * ((np.exp(k * on) - 1) / k).real
    level = amplitude * (1 - np.exp(-on * 1000 / (radio["rise"] / 2.2))) * (t >= 0)
    return (level * np.exp(1j * phase)).astype(np.complex64)


class Simulator:
    """Pretend SDR for trying the system without hardware (driver = sim)."""

    def __init__(self, cfg, block_len):
        o = cfg.options
        self.cfg, self.n = cfg, block_len
        self.period = float(o.get("sim_period", 30))
        self.length = float(o.get("sim_length", 8))
        self.delay = float(o.get("sim_delay", 5))
        self.tone = float(o.get("sim_tone", cfg.channels[0][1]))
        self.noise = 0.01
        chan_noise = self.noise**2 * 18000 / cfg.sample_rate
        self.amp = float(np.sqrt(chan_noise * 10 ** (float(o.get("sim_snr", 25)) / 10)))
        self.offset = cfg.channels[0][0] - cfg.center_hz
        # 2.6: how many of the pretend transmitters take turns, and this SDR's own frequency error.
        self.radios = RADIOS[: int(o.get("sim_radios", 0))]
        self.error = float(o.get("sim_error", 0)) * cfg.channels[0][0] / 1e6
        self.drive = float(o.get("sim_drive", 0))  # 3.2: dB, as if it drove past the transmitter
        self.gone = o.get("sim_gone", "").strip()  # 3.4: unplugged while this file exists
        if self.gone and os.path.exists(self.gone):
            raise SourceError("the pretend SDR is unplugged")
        self.rng = np.random.default_rng()
        self.t0, self.pos = time.time(), 0

    def read(self):
        # Keep to real time, like a radio.
        """Makes one block of noise, and of a signal if it is its time.

        Returns:
            Complex samples.
        """
        if self.gone and os.path.exists(self.gone):
            raise SourceError("the pretend SDR is unplugged")
        wait = self.t0 + (self.pos + self.n) / self.cfg.sample_rate - time.time()
        if wait > 0:
            time.sleep(wait)
        g = self.rng.standard_normal(2 * self.n, np.float32) * float(self.noise / 2**0.5)
        x = g.view(np.complex64)
        now = self.t0 + self.pos / self.cfg.sample_rate
        # All pretend radios with the same settings send at the same moments.
        since = (now % self.period) - self.delay
        way = abs(2 * min(max(since / self.length, 0), 1) - 1)  # 1 at both ends, 0 in the middle
        amp = self.amp * 10 ** (-self.drive * way / 20)
        if self.radios and -self.n / self.cfg.sample_rate < since < self.length:
            # The same one at all sites: it follows from the time.
            x = x + synth_radio(
                self.radios[int(now // self.period) % len(self.radios)],
                self.n,
                self.cfg.sample_rate,
                self.offset + self.error,
                round(since * self.cfg.sample_rate),
                self.tone,
                self.cfg.channels[0][0],
                amp,
            )
        elif not self.radios and 0 <= since < self.length:
            x = x + synth_fm(
                self.n,
                self.cfg.sample_rate,
                self.offset,
                self.pos,
                ctcss=self.tone,
                amplitude=amp,
            )
        self.pos += self.n
        return x

    def close(self):
        """Does nothing: there is no device to close."""
        pass


DRIVERS = {"rtlsdr": RtlSdr, "hackrf": HackRf, "soapy": Soapy, "sim": Simulator}


MAX_BUFFER = 48e6  # bytes that may wait for the processor, for each SDR


class BufferedSource:
    """Reads the SDR on its own thread, so slow disk or CPU never stalls the radio.

    When the buffer is full, blocks are dropped and counted. The count travels with the next block,
    so that the recording made at that moment is marked. Samples lost inside the USB driver of
    rtl_sdr or hackrf_transfer cannot be seen here: those programs do not report them.
    """

    def __init__(self, cfg, block_len):
        self.src = DRIVERS[cfg.driver](cfg, block_len)
        self.convert = getattr(self.src, "convert", lambda x: x)
        bytes_each = block_len * (2 if hasattr(self.src, "convert") else 8)
        self.q = queue.Queue(maxsize=int(max(min(200, MAX_BUFFER / bytes_each), 4)))
        self.lost = 0  # blocks, belonging to the block that read() returned last
        self.dropped = 0
        self.stop = False
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        """Reads the SDR into the buffer. Runs in a thread of its own."""
        lost = overflows = 0
        try:
            while not self.stop:
                block = self.src.read()
                # An overflow does not say how much was lost. One block is the least it can be
                # called.
                now = getattr(self.src, "overflows", 0)
                lost, overflows = lost + now - overflows, now
                try:
                    self.q.put_nowait((time.monotonic(), block, lost))
                    lost = 0
                except queue.Full:
                    lost += 1
        except Exception as e:
            if not self.stop:
                self.q.put(e)

    def read(self):
        """Returns (time the block ended, on the monotonic clock, and its samples)."""
        try:
            item = self.q.get(timeout=10)
        except queue.Empty:
            raise SourceError("no samples from the SDR for 10 seconds") from None
        if isinstance(item, Exception):
            raise item if isinstance(item, SourceError) else SourceError(str(item))
        t_end, block, self.lost = item
        self.dropped += self.lost
        return t_end, self.convert(block)

    def close(self):
        """Stops the thread and closes the SDR."""
        self.stop = True
        if isinstance(self.src, Soapy):  # its stream must not be closed during a read
            self.thread.join(timeout=6)
        self.src.close()
