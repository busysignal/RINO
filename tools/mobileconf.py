"""3.2: writes receiver/mobile.conf.example, the settings file of a mobile client.

Use: python3 tools/mobileconf.py [--check]

It is receiver.conf.example with other words for the position and the upload, and with the sections [gps] and
[trail]. So an option that is added there cannot be forgotten here. A test compares them.
"""

import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIXED = os.path.join(ROOT, "receiver/receiver.conf.example")
MOBILE = os.path.join(ROOT, "receiver/mobile.conf.example")
SECTIONS = """# ---------------------------------------------------------------------
#  GPS - only in a mobile client
#
#  The program gpsd reads the GPS receiver, and RINO asks gpsd. Each recording
#  gets the way that was driven during it. The position is never sent between
#  recordings.
# ---------------------------------------------------------------------
[gps]

# yes = this is a mobile client. The server must have accepted it as one.
enabled = yes

# Port and speed of the GPS receiver. auto = gpsd finds out. By hand, for
# example: device = /dev/ttyUSB0 and speed = 9600 (4800, 9600, 19200, 38400,
# 57600 or 115200). After a change run:  sudo rino-update client
device = auto
speed = auto

# Where gpsd listens. Only if it runs on another computer.
host = 127.0.0.1
port = 2947

# A position typed in by hand, for as long as no GPS has given one. Empty = none.
# The same forms as 41.62130 or 41 37.278 N are possible.
latitude =
longitude =

# A reading older than this many seconds is not where the car is. A recording
# without any newer one shows the last known place, and says so.
#old_seconds = 10


# ---------------------------------------------------------------------
#  TRAIL - where the car was. It stays on this computer
#
#  Nothing of it goes to the server until somebody presses a button: on the
#  page https://IP-OF-THIS-COMPUTER:8443/trail, or a Super Admin on the
#  Devices page. The map never shows it.
# ---------------------------------------------------------------------
[trail]

# Password of that page, at least 8 characters. The installer writes it in a
# form that cannot be read back. Empty = there is no such page.
password =

# Seconds between two points, and days until a day of the trail is deleted.
#every_seconds = 2.5
#keep_days = 30


"""


def make():
    """Returns the text."""
    with open(FIXED, encoding="utf-8") as fh:
        text = fh.read()

    def change(pattern, new):
        """Replaces one place, which must be there exactly once.

        Args:
            pattern: What to look for.
            new: What to put there.
        """
        nonlocal text
        text, n = re.subn(pattern, lambda _: new, text, flags=re.M | re.S)
        if n != 1:
            sys.exit(f"receiver.conf.example has changed: {pattern!r} fits {n} times")

    change(r"^#  RECEIVER settings$", "#  MOBILE RECEIVER settings, for a car with a GPS")
    change(
        r"^#  This is a client at a fixed place\..*?mobile\.conf\.example$",
        "#  This is a mobile client, in a car with a GPS.",
    )
    change(
        r"^# GPS position of the ANTENNA\..*?^longitude = 0\.0\n",
        "# There is no position here: it comes from the GPS, see [gps] below.\n",
    )
    change(r"^id = SITE-01$", "id = CAR-01")
    change(r"^name = Example Hilltop$", "name = Example Car")
    change(
        r"^# It shows no token and no position, and",
        "# It shows no token, and the position only with a password, and",
    )
    change(r"^cellular = no$", "cellular = yes")
    change(r"^daily_limit_gb = 5$", "daily_limit_gb = 0")
    change(
        r"^# -+\n#  SERVER - the central server",
        SECTIONS + "# " + "-" * 69 + "\n#  SERVER - the central server",
    )
    return text


def main():
    """Writes or checks the file."""
    text = make()
    if "--check" in sys.argv:
        with open(MOBILE, encoding="utf-8") as fh:
            if fh.read() != text:
                sys.exit("mobile.conf.example is out of date: python3 tools/mobileconf.py")
        return
    with open(MOBILE, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


if __name__ == "__main__":
    main()
