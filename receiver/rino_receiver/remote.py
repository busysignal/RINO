"""Settings that a Super Admin sends from the dashboard.

receiver.conf stays as it is: it belongs to whoever runs this site. What comes from the dashboard
is kept in <recordings folder>/remote/ and laid over it. Only the radio settings listed in
canonical() can be changed this way. The site's name, position, token, server address and folders
cannot.

    current.json    the revision in use
    trial.json      a revision that is being tried, until the radios have started with it
    history.log     what was received, by whom, and what became of it: one JSON object per line, each
                    with the SHA-256 of the line before, so that a changed line is noticed
    revisions/      every revision as it was received
"""

import copy
import hashlib
import json
import logging
import os
import re
import threading
import time

from . import __version__, conffile
from .config import ConfigError, load

log = logging.getLogger("remote")
START_S = 45  # the radios must work with new settings within this time


# ---- one agreed form of the settings ----
# server/rino_server/devices.py has the same canonical() and digest(). Keep them the same.


def canonical(s):
    """Brings settings into the one form that both sides compare.

    Args:
        s: Settings as a dictionary, from anywhere.

    Returns:
        The same with fixed keys and number types.
    """
    return {
        "sdrs": {
            name: {
                "channels": [[int(f), float(t)] for f, t in d["channels"]],
                "squelch_db": float(d["squelch_db"]),
                "gain": None if d["gain"] is None else float(d["gain"]),
                "ppm": float(d["ppm"]),
                "report_without_tone": bool(d["report_without_tone"]),
            }
            for name, d in s["sdrs"].items()
        },
        "recording": {k: float(s["recording"][k]) for k in ("pre_s", "max_s")},
    }


def digest(settings):
    """Returns the SHA-256 of settings in canonical form.

    Args:
        settings: Settings from canonical().

    Returns:
        64 hex digits.
    """
    return hashlib.sha256(
        json.dumps(settings, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def effective(cfg):
    """What this program is really running with, in the agreed form."""
    return canonical(
        {
            "sdrs": {
                s.name: {
                    "channels": s.channels,
                    "squelch_db": s.squelch_db,
                    "gain": s.gain,
                    "ppm": s.ppm,
                    "report_without_tone": s.report_without_tone,
                }
                for s in cfg.sdrs
            },
            "recording": {"pre_s": cfg.pre_s, "max_s": cfg.max_s},
        }
    )


# ---- files ----


def _write(path, obj):
    """Complete or not at all, also when the power fails."""
    with open(path + ".tmp", "w") as fh:
        json.dump(obj, fh, indent=1)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(path + ".tmp", path)


def _read(path):
    """Reads a JSON file.

    Args:
        path: Path of the file.

    Returns:
        Its content, or None if it does not exist or is damaged.
    """
    try:
        with open(path) as fh:
            return json.load(fh)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        log.error("%s cannot be read: %s", path, e)
        return None


def proper(order):
    """3.0: does an order for new settings have the right form? What is in it is checked later.

    Args:
        order: What the server sent.
    """
    return (
        isinstance(order, dict)
        and isinstance(order.get("revision"), int)
        and not isinstance(order["revision"], bool)
        and 0 < order["revision"] < 10**9
        and isinstance(order.get("sha256"), str)
        and re.fullmatch(r"[0-9a-f]{64}", order["sha256"]) is not None
        and isinstance(order.get("settings"), dict)
    )


class History:
    """The log at the site. The server keeps its own: the two can be compared."""

    def __init__(self, folder):
        self.path = os.path.join(folder, "history.log")

    def add(self, event, **more):
        """Appends one line, chained to the one before by its SHA-256.

        Args:
            event: What happened.
            more: What else to note.
        """
        prev = ""
        try:
            with open(self.path) as fh:
                for line in fh:
                    prev = line
        except OSError:
            pass
        entry = {
            "time": round(time.time(), 3),
            "event": event,
            **more,
            "prev": hashlib.sha256(prev.encode()).hexdigest() if prev else "",
        }
        try:
            with open(self.path, "a") as fh:
                fh.write(json.dumps(entry) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
        except OSError as e:
            log.error("cannot write %s: %s", self.path, e)
        log.info("%s %s", event, json.dumps(more))

    def verify(self):
        """Returns (lines, what is wrong or None)."""
        prev, n = "", 0
        try:
            with open(self.path) as fh:
                for line in fh:
                    try:
                        ok = json.loads(line)["prev"] == (
                            hashlib.sha256(prev.encode()).hexdigest() if prev else ""
                        )
                    except (ValueError, KeyError, TypeError):
                        ok = False
                    if not ok:
                        return n, f"line {n + 1} does not follow the one before it"
                    prev, n = line, n + 1
        except OSError:
            pass
        return n, None


# ---- the computer this runs on ----

STARTED = time.time()


def system():
    """Lets the server notice reboots and restarts.

    The boot ID is hashed: it names this computer.
    """
    try:
        with open("/proc/sys/kernel/random/boot_id") as fh:
            boot = hashlib.sha256(("rino" + fh.read().strip()).encode()).hexdigest()[:32]
        with open("/proc/uptime") as fh:
            up = float(fh.read().split()[0])
    except (OSError, ValueError):
        return None
    return {"boot_id": boot, "booted": round(time.time() - up, 1), "started": round(STARTED, 1)}


# ---- settings ----


def website_path(cfg):
    """Returns the path of the file that says which settings came from the dashboard.

    Args:
        cfg: The settings in use.
    """
    return os.path.join(cfg.rec_dir, "remote", "website-settings.json")


class Remote:
    """The settings from the dashboard, as this site keeps and uses them."""

    def __init__(self, path):
        """Reads receiver.conf, and lays the present revision over it if the site allows that."""
        self.path = path
        self.cfg = load(path)
        self.folder = os.path.join(self.cfg.rec_dir, "remote")
        self.current, self.result = {"revision": 0, "settings": None, "sha256": ""}, None
        self.history = History(self.folder)
        self.busy, self.place = threading.Lock(), None
        found = _read(os.path.join(self.folder, "current.json"))
        if not found:
            return
        self.current = found
        if found["settings"] is None:  # --remote-reset: receiver.conf counts again
            return
        if not self.cfg.remote_allow:
            log.warning(
                "[remote] allow = no: revision %s from the dashboard is not used",
                found["revision"],
            )
            return
        try:
            if digest(canonical(found["settings"])) != found["sha256"]:
                raise ConfigError("the stored settings were changed on the disk")
            self.cfg = load(path, found["settings"])
        except (ConfigError, KeyError, TypeError, ValueError) as e:
            # For example after a radio was removed from receiver.conf.
            log.error(
                "revision %s from the dashboard cannot be used, receiver.conf counts: %s",
                found["revision"],
                e,
            )
            self.current = {**found, "settings": None}
            self.result = {
                "revision": found["revision"],
                "state": "failed",
                "detail": str(e)[:300],
            }

    def placed(self, position):
        """2.8: a Super Admin has corrected the position on the website. receiver.conf shall show it.

        Args:
            position: [latitude, longitude] from the server, or None.
        """
        try:
            place = [round(float(v), 6) for v in position] if position else None
        except (TypeError, ValueError):
            return
        if place != self.place and (place is None or len(place) == 2):
            self.place = place
            self.tell()

    def tell(self):
        """2.7: writes down what the dashboard replaces, so that receiver.conf can show it."""
        out = {}
        if self.current["settings"] is not None and self.cfg.remote_allow:
            now = effective(self.cfg)
            for name, d in now["sdrs"].items():
                out[f"{name}.frequency"] = ", ".join(
                    f"{f / 1e6:.6g}" if f % 1000 == 0 else f"{f / 1e6:.6f}"
                    for f, _ in d["channels"]
                )
                out[f"{name}.ctcss"] = ", ".join(f"{t:g}" for _, t in d["channels"])
                out[f"{name}.gain"] = "auto" if d["gain"] is None else f"{d['gain']:g}"
                out[f"{name}.report_without_tone"] = "yes" if d["report_without_tone"] else "no"
                for key in ("squelch_db", "ppm"):
                    out[f"{name}.{key}"] = f"{d[key]:g}"
            out["recording.pre_seconds"] = f"{now['recording']['pre_s']:g}"
            out["recording.max_seconds"] = f"{now['recording']['max_s']:g}"
        if self.place:
            out["site.latitude"], out["site.longitude"] = (f"{v:.6f}" for v in self.place)
        try:
            os.makedirs(self.folder, exist_ok=True)
            conffile.tell(website_path(self.cfg), out)
        except OSError as e:
            log.warning("the notes for receiver.conf cannot be written: %s", e)

    def begin(self, runner):
        """Called when the radios are about to start. Finishes what a power cut interrupted."""
        self.runner = runner
        os.makedirs(os.path.join(self.folder, "revisions"), exist_ok=True)
        trial = _read(os.path.join(self.folder, "trial.json"))
        if trial:
            os.remove(os.path.join(self.folder, "trial.json"))
            self.fail(trial, "the receiver stopped while it was trying these settings")
        self.tell()

    def report(self):
        """Goes with every heartbeat, so that the server can compare."""
        used = self.current["settings"] is not None and self.cfg.remote_allow
        return {
            "allow": self.cfg.remote_allow,
            "revision": self.current["revision"],
            "sha256": self.current["sha256"] if used else "",
            "source": "dashboard" if used else "receiver.conf",
            "settings": effective(self.cfg),
            "result": self.result,
            "limits": {
                s.name: {"driver": s.driver, "sample_rate": s.sample_rate, "iq_rate": s.iq_rate}
                for s in self.cfg.sdrs
            },
        }

    def fail(self, order, why):
        """Notes that an order was not carried out.

        Args:
            order: The order from the server.
            why: The reason, for people.
        """
        self.result = {"revision": order["revision"], "state": "failed", "detail": why[:300]}
        self.history.add(
            "failed", revision=order["revision"], why=why, kept=self.current["revision"]
        )

    def receive(self, order, tell):
        """An order from the server.

        Works on a thread of its own, so heartbeats go on. `tell` is called when there is something
        to report.
        """
        if not proper(order) or not self.busy.acquire(blocking=False):
            return
        if (
            order["revision"] <= self.current["revision"]
            or self.result
            and self.result["revision"] == order["revision"]
        ):
            self.busy.release()
            return

        def work():
            """Carries out the order in a thread of its own, and tells the server at once."""
            try:
                self.apply(order)
            except Exception as e:
                log.exception("unexpected error with revision %s", order.get("revision"))
                self.fail(order, f"unexpected error: {e}")
            finally:
                self.busy.release()
                tell()

        threading.Thread(target=work, name="remote", daemon=True).start()

    def apply(self, order):
        # First the history: whatever happens next, the order is on record.
        """Tries the settings of an order, and goes back if a radio does not work with them.

        Args:
            order: The order from the server: see docs/API.md.
        """
        who = {k: str(order.get(k, ""))[:300] for k in ("by", "role", "reason")}
        self.history.add(
            "received",
            revision=order["revision"],
            sha256=order["sha256"],
            issued=order.get("issued"),
            **who,
            settings=order["settings"],
            before=effective(self.cfg),
        )
        if not self.cfg.remote_allow:
            return self.fail(order, "this site does not allow it: [remote] allow = no")
        try:
            # Is it complete, undamaged and possible? Nothing is touched before that is clear.
            settings = canonical(order["settings"])
            if digest(settings) != order["sha256"]:
                raise ConfigError("the settings were damaged on the way")
            wanted = load(self.path, settings)  # all checks of receiver.conf apply here too
        except (ConfigError, KeyError, TypeError, ValueError) as e:
            return self.fail(order, str(e))
        # From here on a power cut is harmless: begin() finds trial.json and goes back.
        order = {**order, "settings": settings, "version": __version__}
        _write(os.path.join(self.folder, "revisions", f"{order['revision']:06d}.json"), order)
        _write(os.path.join(self.folder, "trial.json"), order)
        # Try it. Only radios that worked before have to work again.
        before, worked = copy.copy(self.cfg), self.runner.working()
        self.runner.use(self.cfg, wanted)
        if not self.runner.wait(worked, START_S):
            bad = self.runner.problems()
            self.runner.use(self.cfg, before)
            os.remove(os.path.join(self.folder, "trial.json"))
            return self.fail(
                order, f"the radio did not work with it, and the earlier settings are back. {bad}"
            )
        # It works, so it becomes the present setting.
        os.replace(
            os.path.join(self.folder, "trial.json"), os.path.join(self.folder, "current.json")
        )
        self.current, self.result = (
            order,
            {"revision": order["revision"], "state": "applied", "detail": ""},
        )
        self.history.add(
            "in use",
            revision=order["revision"],
            sha256=order["sha256"],
            running=effective(self.cfg),
        )
        self.tell()

    def reset(self):
        """Goes back to the settings of receiver.conf. For --remote-reset, at the site."""
        if self.current["settings"] is None:
            return False
        os.makedirs(self.folder, exist_ok=True)
        _write(os.path.join(self.folder, "current.json"), {**self.current, "settings": None})
        self.history.add(
            "reset at the site",
            revision=self.current["revision"],
            by=os.environ.get("SUDO_USER") or os.environ.get("USER") or "unknown",
        )
        self.current = {**self.current, "settings": None}
        self.tell()
        return True


class Runner:
    """Starts and stops the radios, also while the program goes on."""

    def __init__(self, make):
        self.make, self.workers = make, []

    def start(self, cfg):
        """Starts one worker for each SDR.

        Args:
            cfg: The settings in use.
        """
        self.workers = [self.make(cfg, s) for s in cfg.sdrs]
        for w in self.workers:
            w.start()

    def stop(self):
        """Stops all workers, and waits until their recordings are finished."""
        for w in self.workers:
            w.stop()
        for w in self.workers:
            w.join(timeout=10)  # recordings that are under way are finished first

    def use(self, cfg, new):
        """Restarts the radios with the radio settings of `new`. Everything else in cfg stays."""
        self.stop()
        cfg.sdrs, cfg.pre_s, cfg.max_s = new.sdrs, new.pre_s, new.max_s
        self.start(cfg)

    def status(self):
        """Returns the state of each SDR, as dictionaries."""
        return [dict(w.status) for w in self.workers]

    def working(self):
        """Returns the names of the SDRs that work."""
        return {s["name"] for s in self.status() if s["ok"]}

    def wait(self, names, seconds):
        """Do the radios that worked before work again?

        One that was unplugged before does not count.
        """
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            if names <= self.working():
                return True
            time.sleep(0.25)
        return False

    def problems(self):
        """Returns all errors of the SDRs in one text."""
        return "; ".join(f"{s['name']}: {s['error']}" for s in self.status() if s["error"])
