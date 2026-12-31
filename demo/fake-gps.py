#!/usr/bin/env python3
"""A pretend GPS receiver for tests with the real gpsd: writes NMEA lines to a terminal of its own.

It prints the name of the device, for: gpsdctl add DEVICE
"""

import math
import os
import pty
import time
import tty


def line(text):
    """Returns an NMEA sentence with its checksum.

    Args:
        text: What stands between $ and *.
    """
    total = 0
    for c in text.encode():
        total ^= c
    return f"${text}*{total:02X}\r\n".encode()


def angle(value, width):
    """Returns degrees and minutes as NMEA writes them.

    Args:
        value: Degrees, not negative.
        width: Digits of the degrees.
    """
    whole = math.floor(value)
    return f"{whole:0{width}d}{(value - whole) * 60:07.4f}"


def main():
    """Drives north for as long as it runs."""
    ours, theirs = pty.openpty()
    tty.setraw(theirs)
    print(os.ttyname(theirs), flush=True)
    lat, lon = 40.80, 73.00
    while True:
        now = time.gmtime()
        clock, day = time.strftime("%H%M%S.00", now), time.strftime("%d%m%y", now)
        at = f"{angle(lat, 2)},N,{angle(lon, 3)},W"
        os.write(ours, line(f"GPGGA,{clock},{at},1,08,1.0,30.0,M,-34.0,M,,"))
        os.write(ours, line("GPGSA,A,3,01,02,03,04,05,06,07,08,,,,,1.5,1.0,1.1"))
        os.write(ours, line(f"GPRMC,{clock},A,{at},030.0,000.0,{day},,,A"))
        lat += 0.0002
        time.sleep(1)


if __name__ == "__main__":
    main()
