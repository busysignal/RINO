"""How good this computer's clock is, as the Linux kernel sees it.

Times in reports are UTC seconds. A signal's `start` is when its first block of samples arrived,
less the length of that block: the real start is up to about 0.1 seconds earlier, because of the
USB and program buffers. During one reception the time runs on the monotonic clock, so that a
correction of the system clock cannot stretch or shorten it.
"""

import ctypes
import time

STA_UNSYNC = 0x40
TRUSTED = False  # [site] clock = trusted: something else keeps the time, such as a GPS receiver
_cached = [0.0, (None, None)]


class _Timex(ctypes.Structure):
    """The kernel's struct timex, as adjtimex() fills it in."""

    _fields_ = [
        ("modes", ctypes.c_int),
        ("offset", ctypes.c_long),
        ("freq", ctypes.c_long),
        ("maxerror", ctypes.c_long),
        ("esterror", ctypes.c_long),
        ("status", ctypes.c_int),
        ("room", ctypes.c_char * 512),
    ]


def _read():
    """(synchronized, largest possible error in ms), or (None, None) if the kernel does not say."""
    if TRUSTED:
        return True, None
    try:
        t = _Timex()
        if ctypes.CDLL(None, use_errno=True).adjtimex(ctypes.byref(t)) < 0:
            return None, None
        return not t.status & STA_UNSYNC, round(t.maxerror / 1000, 1)
    except (OSError, AttributeError):
        return None, None


def state():
    """Says how good the clock is. Asks the kernel at most every 5 seconds.

    Returns:
        (synchronized, largest possible error in ms). Either can be None if the kernel does
        not say.
    """
    if time.monotonic() - _cached[0] > 5 or _cached[1] == (None, None):
        _cached[:] = time.monotonic(), _read()
    return _cached[1]


def offset():
    """Wall clock minus monotonic clock. It jumps when somebody or something sets the clock."""
    return time.time() - time.monotonic()
