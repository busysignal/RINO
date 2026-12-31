"""3.2: where a mobile client is. It asks gpsd, Ubuntu's program for GPS receivers.

The place is used for two things only: each recording gets the way that was driven during it, and the trail, which
stays on this computer until somebody presses a button. Heartbeats never hold it.

A fixed client has no [gps] section, and nothing of this runs.
"""

import glob
import hashlib
import hmac
import json
import logging
import math
import os
import re
import secrets
import socket
import threading
import time
from datetime import datetime, timezone

log = logging.getLogger("gps")
OLD_S = 10.0  # a reading older than this is not where the car is
EVERY_S = 2.5  # seconds between two points of the trail
KEEP_S = 30 * 86400  # how long the trail is kept
SILENT_S = 15  # gpsd says nothing for so long: connect again
POINTS = 2000  # most points for one recording. Then every second one is dropped
DAY_RE = re.compile(r"20\d\d-\d\d-\d\d\.csv")


class Gps(threading.Thread):
    """Listens to gpsd, and remembers the last place."""

    def __init__(self, cfg):
        super().__init__(daemon=True, name="gps")
        self.host, self.port = cfg.gps_host, cfg.gps_port
        self.typed = (
            cfg.gps_typed
        )  # (latitude, longitude) for as long as no GPS was found, or None
        self.last = None  # (latitude, longitude, speed in km/h or None, monotonic time)
        self.satellites = None
        self.problem = "starting"
        self.stopping = threading.Event()

    def run(self):
        """Connects to gpsd, again and again."""
        while not self.stopping.is_set():
            try:
                with socket.create_connection((self.host, self.port), timeout=SILENT_S) as s:
                    self.listen(s)
            except OSError as e:
                self.problem = f"gpsd does not answer: {e.strerror or e}"
            self.stopping.wait(5)

    def listen(self, s):
        """Reads what gpsd says until it stops.

        Args:
            s: The connection.
        """
        s.sendall(b'?WATCH={"enable":true,"json":true};\n')
        self.problem, rest = "no GPS receiver is connected", b""
        while not self.stopping.is_set():
            part = s.recv(65536)
            if not part:
                raise OSError("it closed the connection")
            *lines, rest = (rest + part).split(b"\n")
            if len(rest) > 1 << 20:
                raise OSError("this is not gpsd")
            for line in lines:
                try:
                    self.take(json.loads(line))
                except (ValueError, TypeError, AttributeError, RecursionError):
                    continue

    def take(self, m):
        """Takes in one message.

        Args:
            m: The message: a dictionary with "class".
        """
        kind = m.get("class")
        if kind == "SKY":
            used = m.get("uSat")
            if used is None and isinstance(m.get("satellites"), list):
                used = sum(bool(x.get("used")) for x in m["satellites"])
            if isinstance(used, int):
                self.satellites = used
        elif kind == "DEVICES" and m.get("devices"):
            self.problem = "no position yet: the antenna needs a clear view of the sky"
        elif kind == "TPV":
            lat, lon, speed = m.get("lat"), m.get("lon"), m.get("speed")
            if m.get("mode", 0) < 2 or not number(lat, 90) or not number(lon, 180):
                self.problem = "no position: the antenna needs a clear view of the sky"
                return
            if not self.last:
                log.info("the GPS gives a position")
            kmh = round(speed * 3.6, 1) if number(speed, 300) and speed >= 0 else None
            self.last, self.problem = (float(lat), float(lon), kmh, time.monotonic()), ""

    def now(self):
        """Says where the car is.

        Returns:
            (latitude, longitude, speed or None, age of the reading in seconds or None if it was typed), or None.
        """
        if self.last:
            return (*self.last[:3], time.monotonic() - self.last[3])
        return (*self.typed, None, None) if self.typed else None

    def state(self):
        """Says how the GPS is, in one word: "ok", "lost", "typed" or "none"."""
        if self.last:
            return "ok" if time.monotonic() - self.last[3] <= OLD_S else "lost"
        return "typed" if self.typed else "none"


def number(v, most):
    """Returns whether a value is a number within its limits.

    Args:
        v: The value.
        most: Largest amount.
    """
    return type(v) in (int, float) and math.isfinite(v) and abs(v) <= most


class Trail(threading.Thread):
    """Writes where the car was, a line for each point, into one file for each day (UTC)."""

    def __init__(self, folder, gps):
        super().__init__(daemon=True, name="trail")
        self.folder, self.gps = os.path.join(folder, "trail"), gps
        self.stopping = threading.Event()
        self.problem = ""

    def run(self):
        """Adds a point every few seconds, for as long as the GPS works."""
        cleaned = 0
        while not self.stopping.wait(EVERY_S):
            try:
                self.point()
                if time.time() - cleaned > 3600:
                    cleaned = time.time()
                    self.clean()
                self.problem = ""
            except OSError as e:
                if not self.problem:
                    log.error("cannot write the trail: %s", e)
                self.problem = str(e.strerror or e)

    def point(self, now=None):
        """Adds the present place.

        Args:
            now: Unix seconds, for tests.
        """
        here = self.gps.now()
        if not here or here[3] is None or here[3] > EVERY_S * 2:
            return  # no reading that is new enough: the trail has a gap
        now = now or time.time()
        day = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d")
        os.makedirs(self.folder, mode=0o700, exist_ok=True)
        speed = "" if here[2] is None else f"{here[2]:.1f}"
        path = os.path.join(self.folder, day + ".csv")
        with open(os.open(path, os.O_RDWR | os.O_CREAT, 0o600), "rb+") as fh:
            end = fh.seek(0, os.SEEK_END)
            if end:  # a power cut can leave half a line
                fh.seek(max(end - 200, 0))
                tail = fh.read()
                if not tail.endswith(b"\n"):
                    end -= len(tail) - (tail.rfind(b"\n") + 1)
                    fh.truncate(end)
                fh.seek(end)
            fh.write(f"{now:.1f},{here[0]:.6f},{here[1]:.6f},{speed}\n".encode())
            fh.flush()
            os.fsync(fh.fileno())

    def days(self):
        """Lists the files, oldest first."""
        try:
            return sorted(n[:-4] for n in os.listdir(self.folder) if DAY_RE.fullmatch(n))
        except OSError:
            return []

    def read(self, day):
        """Returns the whole lines of a day.

        Args:
            day: From days().
        """
        if day not in self.days():
            raise FileNotFoundError(day)
        with open(os.path.join(self.folder, day + ".csv"), "rb") as fh:
            body = fh.read()
        return body[: body.rfind(b"\n") + 1]

    def clean(self):
        """Deletes days that are too old."""
        first = datetime.fromtimestamp(time.time() - KEEP_S, timezone.utc).strftime("%Y-%m-%d")
        for day in self.days():
            if day < first:
                os.remove(os.path.join(self.folder, day + ".csv"))

    def between(self, start, end):
        """Finds the way during a recording that a power cut has interrupted.

        Args:
            start: Unix seconds.
            end: Unix seconds.

        Returns:
            Points as in Path.points, without signal strength.
        """
        out = []
        for day in self.days():
            low = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()
            if low > end or low + 86400 < start:
                continue
            for line in self.read(day).split():
                p = line.split(b",")
                try:
                    if start <= float(p[0]) <= end:
                        at = round(float(p[0]) - start, 1)
                        out.append([at, float(p[1]), float(p[2]), None, 0.0])
                except (ValueError, IndexError):
                    continue
        return out[:POINTS]


class Path:
    """The way that was driven during one recording."""

    def __init__(self, gps, start):
        self.gps, self.start = gps, start
        self.points = []  # [seconds since the start, latitude, longitude, SNR or None, age or None]
        self.every, self.skip = 1, 0
        self.typed = False

    def add(self, t, snr):
        """Adds the present place.

        Args:
            t: The present time in Unix seconds, as the recording counts it.
            snr: Signal above the noise in dB, or None.
        """
        here = self.gps.now()
        self.skip += 1
        if not here or self.skip % self.every:
            return
        self.typed = here[3] is None
        age = None if here[3] is None else round(here[3], 1)
        self.points.append(
            [round(t - self.start, 1), round(here[0], 6), round(here[1], 6), snr, age]
        )
        if len(self.points) >= POINTS:
            self.points, self.every = self.points[::2], self.every * 2


def best(points, typed):
    """Finds the place for the description of a recording: where the signal was strongest.

    Args:
        points: From Path.
        typed: Whether the place was typed in.

    Returns:
        (latitude, longitude), or None.
    """
    good = [p for p in points or [] if typed or p[4] is not None and p[4] <= OLD_S]
    p = max(good, key=lambda p: -999 if p[3] is None else p[3], default=None)
    return p and (p[1], p[2])


def gpx(site, day, body):
    """Writes a day of the trail as GPX, which map programs can open.

    Args:
        site: Site ID.
        day: The day.
        body: From Trail.read().

    Returns:
        The file.
    """
    out = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<gpx version="1.1" creator="RINO" xmlns="http://www.topografix.com/GPX/1/1">',
        f"<trk><name>{site} {day}</name><trkseg>",
    ]
    last = None
    for line in body.decode("ascii", "replace").splitlines():
        try:
            t, lat, lon = (float(x) for x in line.split(",")[:3])
        except ValueError:
            continue
        if last and t - last > 300:  # it stood still, or had no GPS: a new piece
            out.append("</trkseg><trkseg>")
        when = datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-5]
        out.append(f'<trkpt lat="{lat:.6f}" lon="{lon:.6f}"><time>{when}Z</time></trkpt>')
        last = t
    return "\n".join([*out, "</trkseg></trk></gpx>", ""]).encode()


# What runs in this program. Both stay None in a fixed client.
HERE = None
TRAIL = None


def start(cfg):
    """Starts both, if this is a mobile client.

    Args:
        cfg: The settings.
    """
    global HERE, TRAIL
    if not cfg.mobile:
        return
    HERE = Gps(cfg)
    TRAIL = Trail(cfg.rec_dir, HERE)
    HERE.start()
    TRAIL.start()


def stop():
    """Ends both."""
    for t in (TRAIL, HERE):
        if t:
            t.stopping.set()


# ---- the password for the trail ----


def scramble(password):
    """Turns a password into what the settings file holds.

    Args:
        password: The password.
    """
    salt = secrets.token_bytes(16)
    got = hashlib.scrypt(password.encode(), salt=salt, n=1 << 14, r=8, p=1, dklen=32)
    return f"scrypt:{salt.hex()}:{got.hex()}"


def fits(password, stored):
    """Checks a password.

    Args:
        password: As typed.
        stored: What the settings file holds: from scramble(), or a password that somebody typed there.
    """
    m = re.fullmatch(r"scrypt:([0-9a-f]{32}):([0-9a-f]{64})", stored)
    if not m:
        return bool(stored) and hmac.compare_digest(password.encode(), stored.encode())
    got = hashlib.scrypt(
        password.encode(), salt=bytes.fromhex(m[1]), n=1 << 14, r=8, p=1, dklen=32
    )
    return hmac.compare_digest(got, bytes.fromhex(m[2]))


# ---- finding the GPS, for the installer ----

# USB chips that are in GPS receivers and hardly in anything else. Others are found by asking gpsd.
CHIPS = {"1546": "u-blox"}
WORDS = re.compile(r"gps|gnss|u-?blox|navilock|globalsat|sirf|glonass|bu-353", re.IGNORECASE)


def ports(root="/sys"):
    """Lists the serial ports on USB, the likely GPS receivers first.

    Args:
        root: Where to look, for tests.

    Returns:
        [(port such as /dev/ttyACM0, what it is, whether it is surely a GPS), ...]
    """
    out = []
    for path in glob.glob(root + "/class/tty/ttyACM*") + glob.glob(root + "/class/tty/ttyUSB*"):
        place, facts = os.path.realpath(path + "/device"), {}
        for _ in range(6):  # upwards until the USB device itself
            if os.path.exists(place + "/idVendor"):
                for name in ("idVendor", "idProduct", "manufacturer", "product"):
                    try:
                        with open(os.path.join(place, name), errors="replace") as fh:
                            facts[name] = fh.read().strip()
                    except OSError:
                        facts[name] = ""
                break
            place = os.path.dirname(place)
        words = f"{facts.get('manufacturer', '')} {facts.get('product', '')}".strip()
        sure = facts.get("idVendor") in CHIPS or bool(WORDS.search(words))
        out.append(("/dev/" + os.path.basename(path), words or "unknown device", sure))
    return sorted(out, key=lambda p: (not p[2], p[0]))
