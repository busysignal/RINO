"""2.6: measures what is typical for the transmitter in a recording.

The same file is part of the analysis skill, so that a recording can be measured again elsewhere. It
needs only NumPy, and knows nothing about sites, servers or settings.

From the voice channel (24 kHz, the whole signal): the carrier's frequency error and drift, the exact
frequency and deviation of the CTCSS tone, the deviation of the voice, and steady oscillations such as
hum or whine. From the key-up (about 240 kHz, 2 seconds): how fast the power rises, and how the
frequency settles.

What the receiver itself adds, above all the frequency error of its SDR, is still in these numbers.
match.py on the server allows for it.
"""

import numpy as np

VERSION = 1
MIN_SECONDS = 1.0  # shorter signals say too little
CURVE_MS = 100  # the key-up's frequency, one value for each millisecond
MOST_LINES = 6


def lowpass(cutoff_hz, transition_hz, rate):
    """Makes a low-pass filter with a gain of 1 at 0 Hz.

    Args:
        cutoff_hz: Middle of its edge.
        transition_hz: Width of its edge.
        rate: Samples per second.

    Returns:
        The coefficients.
    """
    n = int(np.ceil(3.3 * rate / transition_hz)) | 1
    t = np.arange(n) - (n - 1) / 2
    h = np.sinc(2 * cutoff_hz / rate * t) * np.hamming(n)
    return h / h.sum()


def discriminate(iq, rate):
    """Computes the momentary frequency.

    Args:
        iq: Complex samples.
        rate: Samples per second.

    Returns:
        Hz, one value fewer than samples.
    """
    return np.angle(iq[1:] * np.conj(iq[:-1])) * (rate / (2 * np.pi))


def read_ci16(path, start=0, count=-1):
    """Reads part of a recording of the voice channel.

    Args:
        path: Path of the .sigmf-data file.
        start: First sample.
        count: How many samples. -1 = all.

    Returns:
        Complex samples.
    """
    raw = np.fromfile(path, "<i2", count if count < 0 else 2 * count, offset=4 * start)
    raw = raw[: len(raw) // 2 * 2].astype(np.float32)
    return raw.view(np.complex64) / 32768


def voice(path, rate, tone, lead_s=0.5):
    """Measures the voice channel. Works through the file in seconds, so memory use stays small.

    Args:
        path: Path of the .sigmf-data file.
        rate: Its samples per second.
        tone: Frequency of the CTCSS tone that belongs there, in Hz.
        lead_s: Seconds of silence before the signal, which are skipped.

    Returns:
        A dictionary with the measured values, or None if the signal is too short or too noisy.
    """
    # Where the signal is: seconds that are nearly as strong as the strongest ones. The first
    # 0.3 s belong to the key-up, and the last ones can be cut off.
    at, step = int((lead_s + 0.3) * rate), rate
    freqs, tones, peaks, spectra = [], [], [], []
    powers = []
    decim = max(rate // 1200, 1)
    slow = lowpass(400, 600, rate)
    n = np.arange(step)
    window = np.hanning(step)
    while True:
        iq = read_ci16(path, at, step + 1)
        if len(iq) < step + 1:
            break
        powers.append(float(np.mean(np.abs(iq) ** 2)))
        fm = discriminate(iq, rate).astype(np.float64)
        level = np.abs(iq)
        # Without a steady carrier, the values of this second mean nothing.
        good = float(np.std(level) / (np.mean(level) + 1e-12))
        freqs.append((float(np.median(fm)), float(np.mean(fm)), good))
        # The tone: its phase against the ideal tone, twice a second.
        mean = fm - np.mean(fm)
        for part in (slice(0, step // 2), slice(step // 2, step)):
            m = len(mean[part])
            ref = np.exp(-2j * np.pi * tone * (n[part] + at) / rate)
            tones.append(2 * np.sum(mean[part] * ref * np.hanning(m)) / (m / 2))
        # What is left without the tone is the voice.
        quick = np.convolve(mean, slow, "same")[::decim]
        rest = mean - np.interp(n, n[::decim], quick)
        chunks = np.abs(rest[: step // 480 * 480]).reshape(-1, 480)
        peaks.append(float(np.percentile(chunks.max(axis=1), 90)))
        spectra.append((np.abs(np.fft.rfft(mean * window)) * 4 / step).astype(np.float32))
        at += step
        if len(spectra) >= 60:  # a minute is enough for steady oscillations
            spectra = spectra[::2]
    if not powers:
        return None
    powers = np.array(powers)
    good = np.array([f[2] for f in freqs])
    keep = (powers > 0.1 * np.median(powers)) & (good < 0.6)
    if keep.sum() < 1:
        return None
    f = np.array([f[1] for f in freqs])[keep]
    out = {
        "seconds": int(keep.sum()),
        "offset_hz": round(float(np.median(f)), 1),
        "drift_hz": None,
        "noise": round(float(np.median(good[keep])), 3),
        "voice_dev_hz": round(float(np.percentile(np.array(peaks)[keep], 90))),
    }
    # How far the carrier moved from the beginning to the end.
    if keep.sum() >= 6:
        third = len(f) // 3
        out["drift_hz"] = round(float(np.median(f[-third:]) - np.median(f[:third])), 1)
    out.update(_tone(np.array(tones), np.repeat(keep, 2), tone))
    out["lines"] = _lines(np.array(spectra), out.get("tone_hz") or tone)
    return out


def _tone(z, keep, nominal):
    """Works out the exact frequency of the tone from how its phase turns.

    Args:
        z: Complex amplitude of the tone, twice a second.
        keep: Which of them are usable.
        nominal: Frequency that the phases are relative to, in Hz.

    Returns:
        tone_hz, its error, and tone_dev_hz, or an empty dictionary.
    """
    dev = float(np.median(np.abs(z[keep])))
    keep = keep & (np.abs(z) > 0.7 * dev) & (np.abs(z) < 1.3 * dev)
    at = np.flatnonzero(keep)
    if dev < 100 or len(at) < 2:
        return {}
    # The step from one half second to the next says how many turns belong between later ones.
    near = np.flatnonzero(np.diff(at) == 1)
    if not len(near):
        return {}
    steps = z[at[near + 1]] / z[at[near]]
    steps /= np.abs(steps)
    turn = np.angle(np.median(steps.real) + 1j * np.median(steps.imag))
    phase = np.angle(z[at] * np.exp(-1j * turn * at))
    # Take out what remains, second by second, without losing count of the turns.
    phase = np.unwrap(phase)
    slope = 0.0
    error = 0.08
    if len(at) >= 4:
        a = np.vstack([at, np.ones(len(at))]).T
        (slope, level), *_ = np.linalg.lstsq(a, phase, rcond=None)
        left = phase - a @ np.array([slope, level])
        spread = float(np.std(left))
        if spread < 1.0:
            error = spread / (np.std(at) * np.sqrt(len(at))) * 2 / (2 * np.pi)
        else:  # the phase jumped: the tone was switched, or this is not one signal
            slope = 0.0
    return {
        "tone_hz": round(float(nominal + (turn + slope) * 2 / (2 * np.pi)), 4),
        "tone_error_hz": round(float(max(error, 0.002)), 4),
        "tone_dev_hz": round(dev, 1),
    }


def _lines(spectra, tone):
    """Finds oscillations that are there all the time, unlike the voice.

    Args:
        spectra: Deviation in Hz at 0, 1, 2 ... Hz, one row for each second.
        tone: Frequency of the CTCSS tone. It and its multiples do not count.

    Returns:
        [[frequency in Hz, deviation in Hz], ...], the strongest first.
    """
    if len(spectra) < 4:
        return []
    # A quarter of the time is quiet enough to see them between the words.
    steady = np.percentile(spectra, 25, axis=0)
    top = min(len(steady), 9000)
    floor = np.array([np.median(steady[max(i - 40, 5) : i + 41]) for i in range(0, top, 20)])
    floor = np.interp(np.arange(top), np.arange(0, top, 20), floor)
    found = []
    for i in range(30, top - 1):
        multiple = i / tone
        if abs(multiple - round(multiple)) * tone <= 4:
            continue
        v = steady[i]
        if v > 6 and v > 6 * floor[i] and v >= steady[i - 1] and v > steady[i + 1]:
            found.append([i, round(float(v), 1)])
    # What stands right beside a stronger one belongs to it.
    lines = []
    for f, v in sorted(found, key=lambda x: -x[1]):
        if all(abs(f - g) > 12 for g, _ in lines):
            lines.append([f, v])
    return lines[:MOST_LINES]


def keyup(raw, rate, tone):
    """Measures how the transmitter came on the air.

    Args:
        raw: Complex samples around the key-up, with the channel at 0 Hz.
        rate: Samples per second.
        tone: Frequency of the CTCSS tone, in Hz.

    Returns:
        A dictionary with the measured values, or None if the beginning cannot be seen.
    """
    # Only this channel, without its neighbours. 12.5 kHz on each side leave room to settle.
    h = lowpass(16000, 9000, rate)
    iq = np.convolve(raw, h, "same")
    half = max(rate // 8000, 1)  # an eighth of a millisecond
    n = len(iq) // half
    power = np.mean(np.abs(iq[: n * half].reshape(n, half)) ** 2, axis=1)
    per_ms = rate / half / 1000
    noise = float(np.median(power[: int(200 * per_ms)]))
    steady = float(np.median(power[int(len(power) * 0.6) :]))
    if steady < 10 * noise:  # less than 10 dB
        return None
    # The beginning: from here on it stays above the middle between noise and signal.
    smooth = np.convolve(power, np.ones(5) / 5, "same")
    above = smooth > noise + 0.25 * (steady - noise)
    run = int(5 * per_ms)
    counts = np.convolve(above, np.ones(run), "valid")
    first = np.flatnonzero(counts >= run)
    if not len(first) or first[0] < int(20 * per_ms):
        return None  # it was on the air already
    on = int(first[0])
    # Rise from 10 to 90 % of the amplitude.
    area = np.sqrt(
        np.clip(smooth[max(on - int(20 * per_ms), 0) : on + int(60 * per_ms)] - noise, 0, None)
    )
    full = np.sqrt(steady - noise)
    high = np.flatnonzero(area >= 0.9 * full)
    low = np.flatnonzero(area[: high[0] + 1] < 0.1 * full) if len(high) else []
    rise = (high[0] - low[-1]) / per_ms if len(high) and len(low) else None
    # The frequency, millisecond by millisecond.
    fm = discriminate(iq, rate)
    start = on * half
    ms = rate // 1000
    if start + (CURVE_MS + 400) * ms > len(fm):
        return None
    tail = fm[start + 300 * ms :]
    tail = tail[: int(len(tail) // (rate / tone) * (rate / tone))]
    final = float(np.mean(tail))
    turn = max(round(1000 / tone), 1)
    values = CURVE_MS + turn
    x = fm[start : start + values * ms].reshape(values, ms)
    weight = np.abs(iq[start : start + values * ms]).reshape(values, ms)
    curve = np.sum(x * weight, axis=1) / (np.sum(weight, axis=1) + 1e-12) - final
    # The CTCSS tone swings with about 600 Hz. Averaging over one of its turns takes it out.
    padded = np.pad(curve, (turn // 2, turn - 1 - turn // 2), "edge")
    calm = np.convolve(padded, np.ones(turn) / turn, "valid")[:CURVE_MS]
    away = np.flatnonzero(np.abs(calm) > 300)
    return {
        "snr_db": round(float(10 * np.log10(steady / max(noise, 1e-20))), 1),
        "rise_ms": None if rise is None else round(float(rise), 2),
        "peak_hz": round(float(calm[np.argmax(np.abs(calm))])),
        "settle_ms": int(away[-1]) + 1 if len(away) else 0,
        "curve": [int(round(v)) for v in calm],
    }


def measure(path, rate, tone, lead_s=0.5, start=None):
    """Makes the fingerprint of a recording.

    Args:
        path: Path of the .sigmf-data file, or None.
        rate: Its samples per second.
        tone: Frequency of the CTCSS tone that belongs there, in Hz.
        lead_s: Seconds of silence before the signal.
        start: (complex samples, samples per second) of the key-up, or None.

    Returns:
        The fingerprint. Values that could not be measured are missing.
    """
    out = {"v": VERSION}
    v = voice(path, rate, tone, lead_s) if path else None
    if v:
        out.update(v)
    k = keyup(*start, tone) if start else None
    if k:
        out["keyup"] = k
    return out
