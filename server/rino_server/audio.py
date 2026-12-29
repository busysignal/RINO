"""Turns an IQ recording into listenable audio."""

import io
import wave

import numpy as np

CHUNK = 1 << 17


def _demodulate(path, rate, decim):
    """FM audio at rate / decim. Works through the file in pieces, so memory use stays small."""
    n = 24 * decim + 1  # low-pass, so that decimating does not add whistles
    t = np.arange(n) - n // 2
    taps = (np.sinc(2 * 3600 / rate * t) * np.hamming(n)).astype(np.float32)
    taps /= taps.sum()
    size, last = CHUNK - CHUNK % decim, np.complex64(0)
    tail, out = np.zeros(n - 1, np.float32), []
    with open(path, "rb") as fh:
        while len(raw := np.fromfile(fh, "<i2", 2 * size)) >= 2 * decim:
            raw = raw[: len(raw) // (2 * decim) * (2 * decim)]
            iq = raw.astype(np.float32).view(np.complex64)
            before = np.concatenate(([last], iq[:-1]))
            last = iq[-1]
            fm = np.concatenate((tail, np.angle(iq * np.conj(before)).astype(np.float32)))
            tail = fm[len(fm) - (n - 1) :]
            out.append(np.convolve(fm, taps, "valid")[::decim])
    return np.concatenate(out) if out else np.zeros(2, np.float32)


def iq_to_wav(path, rate):
    """Turns a recording into sound for the browser.

    Args:
        path: Path of the IQ file.
        rate: Its samples per second.

    Returns:
        A WAV file, as bytes.
    """
    decim = max(rate // 8000, 1)
    fm, audio_rate = _demodulate(path, rate, decim), rate / decim
    # Keep 300-3400 Hz (this removes the CTCSS tone) and de-emphasise.
    spec = np.fft.rfft(fm - fm.mean())
    f = np.fft.rfftfreq(len(fm), 1 / audio_rate)
    spec *= (f >= 300) & (f <= 3400)
    # Undo the boost of high tones that FM transmitters add.
    spec[1:] *= 300 / np.maximum(f[1:], 300)
    audio = np.fft.irfft(spec, len(fm))
    # Bring it to an even loudness, and write it as 16-bit sound.
    level = np.percentile(np.abs(audio), 99) or 1
    pcm = (np.clip(audio / level * 0.7, -1, 1) * 32767).astype("<i2")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(round(audio_rate))
        w.writeframes(pcm.tobytes())
    return buf.getvalue()
