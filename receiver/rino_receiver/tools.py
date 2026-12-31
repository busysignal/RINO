"""Setup helpers: position check, radio test and frequency calibration."""

import io
import json
import logging
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from types import SimpleNamespace

import numpy as np

from . import __version__, clock, fingerprint
from .dsp import Channel, noise_density
from .config import SDR
from .monitor import BLOCK_S, ChannelMonitor
from .sources import BufferedSource, SourceError, synth_fm

SEARCH_HZ = 40000


def position(cfg):
    """Describes the position, with a link to a map.

    Args:
        cfg: The settings in use.

    Returns:
        Two lines of text.
    """
    if cfg.mobile:
        return "  Mobile: the position comes from the GPS"
    ns, ew = "N" if cfg.lat >= 0 else "S", "E" if cfg.lon >= 0 else "W"
    return (
        f"  Position: {abs(cfg.lat):.5f} {ns}, {abs(cfg.lon):.5f} {ew}\n"
        f"  Confirm it on a map: https://www.openstreetmap.org/"
        f"?mlat={cfg.lat:.6f}&mlon={cfg.lon:.6f}#map=16/{cfg.lat:.6f}/{cfg.lon:.6f}"
    )


def test_radio(sdr, seconds=1.5):
    """Receives briefly. Returns (worked, explanation)."""
    block = int(sdr.sample_rate * BLOCK_S)
    source = None
    try:
        source = BufferedSource(sdr, block)
        noise, clipped = [], 0.0
        for _ in range(int(seconds / BLOCK_S)):
            _, x = source.read()
            noise.append(noise_density(x, sdr.sample_rate))
            clipped = max(clipped, float(np.mean(np.abs(x.view(np.float32)) > 0.97)))
    except SourceError as e:
        text = str(e)
        if "in use" in text:
            text += " (stop the service first: sudo systemctl stop rino-receiver)"
        return False, text
    finally:
        if source:
            source.close()
    bandwidth = Channel(sdr.sample_rate, sdr.iq_rate, 0, block).noise_bw
    level = 10 * np.log10(np.median(noise) * bandwidth)
    note = ". The gain is too high: lower it" if clipped > 0.01 else ""
    return True, f"receiving, noise {level:.0f} dBFS{note}"


def measure_offset(sdr, timeout=60, need=1.5, say=lambda text: None):
    """Finds a strong signal near the first frequency. Returns its offset in Hz, or None."""
    block = int(sdr.sample_rate * BLOCK_S)
    nfft = int(sdr.sample_rate / 250)
    window = np.hanning(nfft).astype(np.float32)
    freqs = np.fft.fftfreq(nfft, 1 / sdr.sample_rate) - (sdr.channels[0][0] - sdr.center_hz)
    near = np.abs(freqs) <= SEARCH_HZ
    source = BufferedSource(sdr, block)
    total, heard, ended = 0, 0, time.monotonic() + timeout
    try:
        while heard * BLOCK_S < need:
            if time.monotonic() > ended:
                return None
            _, x = source.read()
            segs = len(x) // nfft
            power = np.mean(
                np.abs(np.fft.fft(x[: segs * nfft].reshape(segs, nfft) * window, axis=1)) ** 2,
                axis=0,
            )
            if power[near].max() > 100 * np.median(power):  # 20 dB: a radio close by
                if not heard:
                    say("Signal found, measuring. Keep transmitting.")
                total, heard = total + power, heard + 1
    finally:
        source.close()
    f, p = freqs[near], total[near] - np.median(total)
    centre = f[np.argmax(p)]
    for _ in range(5):  # settle on the middle of the signal, not its strongest peak
        part = np.abs(f - centre) <= 8000
        weight = np.clip(p[part], 0, None)
        centre = float(np.sum(f[part] * weight) / np.sum(weight))
    return centre


def calibrate(cfg, name):
    # Find the SDR in the settings.
    """Measures the frequency error of an SDR with a radio nearby, and prints the ppm setting.

    Args:
        cfg: The settings in use.
        name: Section of the SDR, such as sdr1.
    """
    sdr = next((s for s in cfg.sdrs if s.name == name), None)
    if not sdr:
        sys.exit(f"There is no enabled [{name}] in the settings.")
    freq = sdr.channels[0][0]
    print(
        f"Listening on {freq / 1e6:.4f} MHz with {name}, for up to 60 seconds.\n"
        "Transmit on that frequency from a radio nearby, at low power, without speaking,\n"
        "for about 5 seconds. Identify your station as usual.",
        flush=True,
    )
    try:
        # Listen until somebody transmits.
        offset = measure_offset(sdr, say=lambda t: print(t, flush=True))
    except SourceError as e:
        sys.exit(f"Radio FAILED: {e}")
    if offset is None:
        sys.exit("No strong signal was found. Move closer, or check the antenna and frequency.")
    # What was set already counts, too.
    ppm = sdr.ppm - offset / freq * 1e6
    print(
        f"The signal was {offset:+.0f} Hz from where it should be.\n"
        f"In receiver.conf, under [{name}], set:\n\n    ppm = {ppm:.1f}\n"
    )


def benchmark():
    """Measures how many SDRs this computer can handle. Needs no SDR and no settings."""
    print(
        "Measuring, about 20 seconds. Stop the receiver service first, for a fair result.",
        flush=True,
    )
    logging.disable(logging.INFO)
    load = {}
    with tempfile.TemporaryDirectory() as folder:
        os.makedirs(folder + "/recordings")
        cfg = SimpleNamespace(
            site_id="TEST", site_name="", lat=0, lon=0, rec_dir=folder, pre_s=0.5, max_s=60
        )
        for name, rate in (("RTL-SDR", 240000), ("HackRF", 2400000)):
            freq, n = 441625000, int(rate * BLOCK_S)
            sdr = SDR("sdr1", "sim", "", [(freq, 162.2)], rate, 24000, None, 0, 8.0, 1.0, False)
            mon = ChannelMonitor(cfg, sdr, freq, 162.2, n, lambda m: None, lambda: None)
            noise = (
                np.random.default_rng(0)
                .standard_normal(2 * n)
                .astype(np.float32)
                .view(np.complex64)
            )
            blocks = [
                noise * np.float32(0.007) + synth_fm(n, rate, freq - sdr.center_hz, i * n)
                for i in range(10)
            ]
            count, start, used = 0, time.perf_counter(), time.process_time()
            while time.perf_counter() - start < 8:  # receiving a signal: the heaviest case
                x = blocks[count % 10]
                mon.process(x, count * BLOCK_S, noise_density(x, rate))
                count += 1
            used = time.process_time() - used
            mon.close()
            # Reading the SDR and switching between threads about doubles the work.
            load[name] = 2 * used / (count * BLOCK_S)
            print(f"  One {name}: about {load[name]:.0%} of one processor core while receiving")
        # 2.6: the fingerprint, which is made between the signals.
        base = os.path.join(folder, "recordings", "analysis")
        signal = synth_fm(24000, 24000, 300, 0)
        noise = np.random.default_rng(1).standard_normal(48000).astype(np.float32)
        second = np.round((signal * 5 + noise.view(np.complex64) * 0.01).view(np.float32) * 32767)
        with open(base, "wb") as fh:
            for _ in range(60):
                fh.write(second.astype("<i2").tobytes())
        used = time.process_time()
        fingerprint.measure(base, 24000, 162.2, 0)
        used = time.process_time() - used
    minutes = 60 / max(used + 1.5, 0.1) * 0.5
    print(f"  Fingerprint of one minute of signal: {used:.1f} s of one core")
    print()
    print(
        f"Analysis: about {minutes * 60:.0f} minutes of signal in one hour, at half of one core. "
        + ("Enough." if minutes >= 2 else "TOO SLOW: tell the RINO project.")
    )
    print()
    for rtl, hackrf in ((1, 0), (2, 0), (3, 0), (0, 1), (2, 1)):
        total = rtl * load["RTL-SDR"] + hackrf * load["HackRF"]
        what = " + ".join([f"{rtl} RTL-SDR"] * bool(rtl) + ["1 HackRF"] * bool(hackrf))
        verdict = "yes" if total < 0.7 else "marginal: test it" if total < 1.1 else "no, too slow"
        print(f"  {what:22} {total:5.0%}   {verdict}")


def clock_report():
    """Says in words whether the clock can be trusted.

    Returns:
        (good, explanation).
    """
    synced, error_ms = clock.state()
    if synced is None:
        return True, "the kernel does not say whether the clock is synchronized"
    if not synced:
        return False, (
            "not synchronized. Reports from this site will be marked as uncertain. "
            "Run: sudo timedatectl set-ntp true, and wait a few minutes"
        )
    return True, "synchronized" + (
        f", at most {error_ms:.0f} ms off" if error_ms is not None else ""
    )


def _output(*command):
    """Runs a command for the support bundle.

    Args:
        command: The program and its arguments.

    Returns:
        What it printed, or why it could not run.
    """
    try:
        return subprocess.run(
            command, capture_output=True, text=True, timeout=20, check=False
        ).stdout
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"not available: {e}"


def _redact(text, cfg):
    """Removes tokens, addresses and positions."""
    host = cfg.url.split("//")[-1].split(":")[0]
    for secret, word in (
        (cfg.token, "[token]"),
        (cfg.invite, "[invitation]"),
        (cfg.url, "[server]"),
        (host, "[server]"),
        (cfg.site_id, "SITE-X"),
        (cfg.site_name, "[name]"),
    ):
        text = text.replace(secret, word) if secret else text
    text = re.sub(r"[A-Za-z0-9-]{40,}", "[removed]", text)
    text = re.sub(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", "[address]", text)
    return re.sub(r"-?\d{1,3}\.\d{5,}", "[number]", text)


def support_bundle(cfg, health):
    """Returns (file name, content) of a bundle for asking for help.

    No token, position or name in it.
    """
    disk = shutil.disk_usage(cfg.rec_dir if os.path.isdir(cfg.rec_dir) else "/")
    facts = {
        "rino": __version__,
        "made": time.time(),
        "python": sys.version,
        "system": platform.platform(),
        "numpy": np.__version__,
        "clock": clock.state(),
        "health": health,
        "warnings": cfg.warnings,
        "disk_free": disk.free,
        "disk_total": disk.total,
        "recording": {"pre_s": cfg.pre_s, "max_s": cfg.max_s, "local_max_gb": cfg.local_max_gb},
        "sdrs": [
            {
                "name": s.name,
                "driver": s.driver,
                "channels": s.channels,
                "sample_rate": s.sample_rate,
                "iq_rate": s.iq_rate,
                "gain": s.gain,
                "ppm": s.ppm,
                "squelch_db": s.squelch_db,
            }
            for s in cfg.sdrs
        ],
    }
    files = {
        "facts.json": json.dumps(facts, indent=1),
        "usb.txt": _output("lsusb"),
        "service.txt": _output("systemctl", "status", "rino-receiver", "--no-pager", "-n", "0"),
        "log.txt": sys.stdin.buffer.read(5_000_000).decode(errors="replace")
        # the command: root reads the log for this user
        if os.environ.get("RINO_LOG") == "stdin"
        else _output(
            "journalctl", "-u", "rino-receiver", "-n", "500", "--no-pager", "-o", "short-iso"
        ),
    }
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        for name, text in files.items():
            data = _redact(text, cfg).encode()
            info = tarfile.TarInfo("rino-support/" + name)
            info.size, info.mtime = len(data), int(time.time())
            tar.addfile(info, io.BytesIO(data))
    return time.strftime(
        "RINO_%Y-%m-%d_v"
    ) + __version__ + "_support_receiver.tar.gz", out.getvalue()
