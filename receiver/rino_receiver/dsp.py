"""Signal processing: channel filter, FM discriminator and CTCSS measurement."""

import time

import numpy as np


def lowpass(cutoff_hz, transition_hz, rate):
    """Windowed-sinc low-pass FIR with unity gain at DC."""
    n = int(np.ceil(3.3 * rate / transition_hz)) | 1
    t = np.arange(n) - (n - 1) / 2
    h = np.sinc(2 * cutoff_hz / rate * t) * np.hamming(n)
    return (h / h.sum()).astype(np.float32)


class Decimator:
    """Streaming FIR filter and decimator. Block lengths must be a multiple of `decim`.

    3.0: there are two ways to compute the same. Which one is faster depends on the library that NumPy uses
    on this computer: Ubuntu's plain one, or OpenBLAS. So the first use of each size tries both.
    """

    ways = {}  # (number of taps, decim, dtype): whether pieces are faster here

    def __init__(self, taps, decim, dtype):
        self.taps, self.decim, self.dtype = taps, decim, dtype
        self.parts = 2 if np.issubdtype(dtype, np.complexfloating) else 1  # numbers in one sample
        self.hist = np.zeros(len(taps) - 1, dtype)
        fill = -len(taps) % decim  # zeros that fill up the last piece
        self.pieces = np.append(taps, np.zeros(fill, np.float32)).reshape(-1, decim)
        key = len(taps), decim, np.dtype(dtype).str
        if key not in self.ways:
            self.ways[key] = self.compare()
        self.sums = self.in_pieces if self.ways[key] else self.in_windows

    def compare(self, clock=time.perf_counter):
        """Returns whether in_pieces() is faster than in_windows() on this computer. Takes some ms.

        Args:
            clock: Tells the time, for tests.
        """
        n = 600
        # No zeros: some libraries skip them, and would seem fast.
        buf = np.linspace(0.1, 0.9, len(self.hist) + n * self.decim).astype(self.dtype)
        best = []
        for way in (self.in_windows, self.in_pieces):
            took = []
            for _ in range(5):
                start = clock()
                way(buf, n)
                took.append(clock() - start)
            best.append(min(took))
        return best[1] < 0.9 * best[0]  # only if it is clearly faster

    def process(self, x):
        """Filters a block, and keeps every decim-th sample.

        Args:
            x: The next samples. Their number must be a multiple of decim.

        Returns:
            The filtered samples at the lower rate.
        """
        # The end of the block before goes first, so that no gap appears between blocks.
        buf = np.concatenate((self.hist, x.astype(self.dtype, copy=False)))
        self.hist = buf[len(buf) - (len(self.taps) - 1) :]
        return self.sums(buf, len(x) // self.decim)

    def in_windows(self, buf, n):
        """One sum over all taps for each sample that is kept.

        Args:
            buf: The samples, with those of the block before in front.
            n: Number of samples to compute.
        """
        return (
            np.lib.stride_tricks.sliding_window_view(buf, len(self.taps))[:: self.decim]
            @ self.taps
        )

    def in_pieces(self, buf, n):
        """The sums split into pieces of decim taps: one product of two matrices of real numbers.

        Args:
            buf: The samples, with those of the block before in front.
            n: Number of samples to compute.
        """
        m, p = len(self.pieces), self.parts
        # One row for each stretch of decim samples, real and imaginary parts one below the other.
        rows = n + m - 1
        flat = np.zeros(rows * self.decim * p, np.float32)
        real = buf.view(np.float32)[: len(flat)]
        flat[: len(real)] = real
        table = flat.reshape(rows, self.decim, p).transpose(0, 2, 1).reshape(rows * p, self.decim)
        sums = (table @ self.pieces.T).reshape(rows, p, m)
        out = np.zeros((n, p), np.float32)
        for k in range(m):
            out += sums[k : k + n, :, k]
        return out.view(self.dtype)[:, 0]


class Channel:
    """Shifts one frequency to 0 Hz, filters it, and FM-demodulates it."""

    HALF_WIDTH = 8000.0

    def __init__(self, rate, iq_rate, offset_hz, block_len):
        self.rate, self.offset = rate, float(offset_hz)
        n = np.arange(block_len)
        self.osc = np.exp(-2j * np.pi * self.offset / rate * n).astype(np.complex64)
        self.step = np.exp(-2j * np.pi * self.offset / rate * block_len)
        self.phase = 1.0 + 0j
        taps = lowpass(self.HALF_WIDTH + 1000, 5000, rate)
        self.noise_bw = float(rate * np.sum(taps.astype(np.float64) ** 2))
        self.fir = Decimator(taps, rate // iq_rate, np.complex64)
        self.iq_rate = iq_rate
        self.last = np.complex64(0)

    def process(self, x):
        """Returns (channel IQ, instantaneous frequency in Hz, mean power)."""
        y = self.fir.process(x * self.osc * np.complex64(self.phase))
        self.phase *= self.step
        self.phase /= abs(self.phase)
        prev = np.concatenate(([self.last], y[:-1]))
        self.last = y[-1]
        fm = np.angle(y * np.conj(prev)) * (self.iq_rate / (2 * np.pi))
        return y.astype(np.complex64), fm.astype(np.float32), float(np.mean(np.abs(y) ** 2))


def noise_density(x, rate, nfft=1024):
    """Median power per Hz over the middle 80% of the band.

    Using the median means a few busy channels do not move the estimate, so the
    squelch adapts to the noise at each site without any calibration.
    """
    segs = min(len(x) // nfft, 12)
    w = np.hanning(nfft).astype(np.float32)
    s = np.fft.fft(x[: segs * nfft].reshape(segs, nfft) * w, axis=1)
    psd = np.fft.fftshift(np.mean(np.abs(s) ** 2, axis=0)) / (rate * np.sum(w**2))
    edge, mid = nfft // 10, nfft // 2
    keep = np.r_[psd[edge : mid - 3], psd[mid + 4 : nfft - edge]]  # skip the DC spike
    return float(np.median(keep)) + 1e-20


class ToneMeter:
    """Measures the sub-audible tone in FM audio.

    It measures the actual frequency rather than only testing for one tone, so
    neighbours such as 159.8 and 165.5 Hz are told apart from 162.2 Hz.
    """

    WINDOW_S = 0.5
    NFFT = 16384

    def __init__(self, iq_rate):
        decim = iq_rate // 1200
        self.fs = iq_rate / decim
        self.fir = Decimator(lowpass(400, 600, iq_rate), decim, np.float32)
        self.n = int(self.WINDOW_S * self.fs)
        self.win = np.hanning(self.n)
        self.freqs = np.fft.rfftfreq(self.NFFT, 1 / self.fs)
        self.band = np.flatnonzero((self.freqs >= 60) & (self.freqs <= 260))
        self.reset()

    def reset(self):
        """Forgets everything heard so far."""
        self.buf = np.zeros(0, np.float32)
        self.pending = np.zeros(0, np.float32)

    def process(self, fm):
        """Takes in more demodulated audio.

        Args:
            fm: Frequency deviation in Hz, at the IQ rate.
        """
        fm = np.concatenate((self.pending, fm))
        # The filter needs whole multiples. What is left over waits for the next call.
        use = len(fm) - len(fm) % self.fir.decim
        self.pending = fm[use:]
        if use:
            self.buf = np.concatenate((self.buf, self.fir.process(fm[:use])))[-self.n :]

    def measure(self):
        """Returns (tone Hz, deviation Hz, purity 0..1), or None until the window is full."""
        if len(self.buf) < self.n:
            return None
        x = (self.buf - self.buf.mean()) * self.win
        mag = np.abs(np.fft.rfft(x, self.NFFT))
        power = mag**2
        k = self.band[np.argmax(power[self.band])]
        a, b, c = mag[k - 1], mag[k], mag[k + 1]
        denom = a - 2 * b + c
        shift = 0.5 * (a - c) / denom if denom else 0.0
        hz = (k + shift) * self.fs / self.NFFT
        near = self.band[np.abs(self.freqs[self.band] - hz) <= 2 / self.WINDOW_S]
        purity = float(power[near].sum() / (power[self.band].sum() + 1e-20))
        return float(hz), float(2 * b / self.win.sum()), purity
