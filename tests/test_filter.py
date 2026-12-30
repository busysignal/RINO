"""3.0, ticket S3: the faster filter gives the same numbers as the plain one that it replaces."""

import os
import sys

import numpy as np
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "receiver"))
from rino_receiver import dsp  # noqa: E402


REAL = dsp.Decimator


class Plain:
    """The filter as it was until 2.8: one sum over all taps for each sample that is kept."""

    def __init__(self, taps, decim, dtype):
        self.taps, self.decim, self.dtype = taps, decim, dtype
        self.hist = np.zeros(len(taps) - 1, dtype)

    def process(self, x):
        buf = np.concatenate((self.hist, x.astype(self.dtype, copy=False)))
        self.hist = buf[len(buf) - (len(self.taps) - 1) :]
        win = np.lib.stride_tricks.sliding_window_view(buf, len(self.taps))[:: self.decim]
        return win @ self.taps


def samples(n, dtype, seed=0):
    """Noise with a strong and a weak signal in it."""
    rng, t = np.random.default_rng(seed), np.arange(n)
    x = 0.01 * (rng.standard_normal(n) + 1j * rng.standard_normal(n))
    x += 0.9 * np.exp(0.3j * t) + 1e-4 * np.exp(0.02j * t)
    return x.astype(dtype) if dtype is np.complex64 else x.real.astype(dtype)


@pytest.mark.parametrize("dtype", [np.complex64, np.float32])
@pytest.mark.parametrize(
    "rate,cut,width,decim",
    [
        (240000, 9000, 5000, 10),  # RTL-SDR
        (2400000, 9000, 5000, 100),  # HackRF
        (2500000, 9000, 5000, 100),  # Airspy
        (24000, 400, 600, 20),  # the tone
        (2400000, 84000, 60000, 10),  # the key-up of a HackRF
        (48000, 9000, 5000, 1),
        (48000, 20000, 40000, 8),  # fewer taps than samples that are dropped
    ],
)
@pytest.mark.parametrize("way", ["in_windows", "in_pieces"])
def test_same_as_the_plain_filter(rate, cut, width, decim, dtype, way):
    taps = dsp.lowpass(cut, width, rate)
    a, b, pos = Plain(taps, decim, dtype), dsp.Decimator(taps, decim, dtype), 0
    b.sums = getattr(b, way)
    x = samples(decim * 3000, dtype)
    # Blocks of different length, also shorter than the filter.
    for n in (600, 600, 1, 7, 600, 200, 2, 990):
        part = x[pos : pos + n * decim]
        pos += n * decim
        old, new = a.process(part), b.process(part)
        assert new.dtype == old.dtype and new.shape == old.shape
        assert np.abs(new - old).max() < 1e-6


@pytest.mark.parametrize("way", ["in_windows", "in_pieces"])
def test_the_result_does_not_change_later(way):
    """Recordings keep the blocks: they must not share memory with the next one."""
    f = dsp.Decimator(dsp.lowpass(9000, 5000, 240000), 10, np.complex64)
    f.sums = getattr(f, way)
    first = f.process(samples(12000, np.complex64))
    kept = first.copy()
    f.process(samples(12000, np.complex64, 1))
    assert np.array_equal(first, kept)


class Exact(Plain):
    """The same in double precision, to see which of the two is nearer to the truth."""

    def process(self, x):
        self.hist, self.dtype = self.hist.astype(np.complex128), np.complex128
        return super().process(x)


@pytest.mark.parametrize("pieces", [False, True])
def test_a_channel_hears_the_same(monkeypatch, pieces):
    """IQ, FM and power of a whole channel, next to a signal that is 1000 times stronger."""
    monkeypatch.setattr(dsp.Decimator, "compare", lambda self: pieces)
    for rate in (240000, 2400000):
        dsp.Decimator.ways.clear()
        n, channels = rate // 20, []
        for kind in (dsp.Decimator, Plain, Exact):
            monkeypatch.setattr(dsp, "Decimator", kind)
            channels.append(dsp.Channel(rate, 24000, 60000, n))
        monkeypatch.setattr(dsp, "Decimator", REAL)
        x, wrong = samples(rate, np.complex64), np.zeros((2, 2))
        for i in range(20):
            new, old, true = (c.process(x[i * n : (i + 1) * n]) for c in channels)
            assert abs(10 * np.log10(new[2] / true[2])) < 1e-3
            loud = np.abs(true[0]) > np.abs(true[0]).max() / 10
            for k, found in enumerate((new, old)):
                errors = (
                    np.abs(found[0] - true[0]).max(),
                    np.median(np.abs(found[1] - true[1])[loud]),
                )
                wrong[k] = np.maximum(wrong[k], errors)
        # The typical error of the frequency is a small part of 1 Hz. A tone has 500 Hz and more.
        assert wrong[0, 0] < 1e-6 and wrong[0, 1] < 0.2
        assert (wrong[0] < 2 * wrong[1]).all(), wrong


def test_the_faster_way_is_chosen(monkeypatch):
    """Ubuntu's plain library is faster with windows, OpenBLAS with pieces. Neither may be assumed."""
    monkeypatch.setattr(dsp.Decimator, "ways", {})
    f, now = dsp.Decimator(dsp.lowpass(9000, 5000, 240000), 10, np.complex64), [0.0]
    assert len(dsp.Decimator.ways) == 1 and f.sums in (f.in_windows, f.in_pieces)
    for slow, fast in (("in_windows", True), ("in_pieces", False)):

        def takes(name):
            return lambda buf, n: now.__setitem__(0, now[0] + (2 if name == slow else 1))

        f.in_windows, f.in_pieces = takes("in_windows"), takes("in_pieces")
        assert f.compare(lambda: now[0]) is fast
    # It is tried only once for each size.
    monkeypatch.setattr(dsp.Decimator, "compare", None)
    dsp.Decimator(dsp.lowpass(9000, 5000, 240000), 10, np.complex64)
