"""3.4: brings back an SDR that was lost, without a person.

An SDR can hang, or vanish from USB. SdrWorker opens it again and again. If that does not help, this module goes
on step by step: it resets the USB port, restarts the service, and in the end the whole computer. What was done
is kept on the disk, so that it still counts after a restart.

The service has no rights for USB ports and reboots. It writes what it wants to a file. rino-rescue.path sees
that, and starts this file as root (see main), which checks the wish and carries it out.
"""

import argparse
import glob
import json
import logging
import os
import re
import subprocess
import sys
import threading
import time

from .config import ConfigError, load

log = logging.getLogger("rescue")

LIMIT = 7  # restarts of the service, before the computer is restarted
FIRST_S = 120.0  # from the loss to the first restart
EVERY_S = 540.0  # from one restart to the next: 7 in about an hour
USB_S = 30.0  # from the loss to the first reset of the USB port
GRACE_S = 15  # opening an SDR takes a moment. That is no loss
STABLE_S = 3600.0  # after working for so long, counting begins again
BOOT_S = 600.0  # never restart the computer sooner after its start than this
MONTH_S = 30 * 86400
TICK_S = 2
FRESH_S = 120  # a wish that is older is not carried out
RESTART = 75  # exit code of the service when it restarts itself. systemd starts it again
PORT = r"\d{1,3}-\d{1,3}(\.\d{1,3}){0,6}"


def key(sdr):
    """Names an SDR in the notes. With another device it is another one.

    Args:
        sdr: Its settings.
    """
    return f"{sdr.name}|{sdr.driver}|{sdr.device}"


class Rescue(threading.Thread):
    """Watches the SDRs, and decides what to do about a lost one."""

    def __init__(self, cfg, runner, restart, clock=time.monotonic, wall=time.time):
        """Reads what an earlier run has noted.

        Args:
            cfg: The settings of this receiver.
            runner: Has the workers of the SDRs.
            restart: Function that ends the service, so that systemd starts it again.
            clock: Seconds that only go forward.
            wall: The time of day.
        """
        super().__init__(name="rescue", daemon=True)
        self.cfg, self.runner, self.restart = cfg, runner, restart
        self.clock, self.wall = clock, wall
        self.folder = os.path.join(cfg.rec_dir, "rescue")
        self.stopping = threading.Event()
        self.seen = {}  # key: when it began to work or to fail, in this run: (ok, since, worked in this run)
        self.whole = None  # since when all are lost, in this run
        self.quiet = clock()  # since when at least one works
        self.did = {}  # when the port of an SDR was reset last, in this run
        self.asked = None  # when a restart of the computer was asked for
        self.restarting = False
        self.notes = {
            "worked": {},  # key: the USB port where it worked
            "partial": {},  # key: restarts for it while others worked
            "restarts": 0,
            "losses": 0,
            "reboots": 0,
            "since": None,  # since when all are lost, time of day
            "log": [],  # [time, "restart", "reboot" or "usb"], for 30 days
            "last_reboot": 0,
        }
        try:
            with open(os.path.join(self.folder, "state.json"), encoding="utf-8") as fh:
                old = json.load(fh)
            for k, v in self.notes.items():
                if isinstance(old.get(k), type(v)) or k in ("since", "last_reboot"):
                    self.notes[k] = old.get(k)
        except (OSError, ValueError, AttributeError):
            pass

    def save(self):
        """Keeps the notes.

        Returns:
            Whether that worked. If not, nothing is restarted: it could not be counted, and might never end.
        """
        now = self.wall()
        self.notes["log"] = [
            e for e in self.notes["log"] if isinstance(e, list) and now - e[0] < MONTH_S
        ][-1000:]
        try:
            write(os.path.join(self.folder, "state.json"), self.notes)
            return True
        except OSError as e:
            log.error("cannot write down what was done, so nothing is restarted: %s", e)
            return False

    def run(self):
        """Looks at the SDRs until stopped."""
        while not self.stopping.wait(TICK_S):
            try:
                self.step()
            except Exception:
                log.exception("unexpected error")

    def step(self):
        """Looks once, and does what is due."""
        now, working, lost = self.clock(), [], []
        for w in list(self.runner.workers):
            k, ok = key(w.sdr), bool(w.status["ok"])
            was = self.seen.get(k)
            if was is None or was[0] != ok:
                self.seen[k] = was = (ok, now, ok or bool(was and was[2]))
                if ok:
                    self.found(k, w.sdr)
            (working if ok else lost).append((k, w, now - was[1], was[2]))
        # It worked for long enough: what happened before is over.
        for k, _, for_s, _ in working:
            if for_s >= STABLE_S and self.notes["partial"].pop(k, None):
                self.save()
        if working:
            if self.whole is not None:
                log.info("an SDR works again")
                self.whole, self.quiet = None, now
            if self.notes["since"]:
                self.notes["since"] = None
                self.save()
            if now - self.quiet >= STABLE_S and any(
                self.notes[n] for n in ("restarts", "losses", "reboots")
            ):
                self.notes.update(restarts=0, losses=0, reboots=0)
                self.save()
        if not self.cfg.recover or self.restarting:
            return
        # Only an SDR that has worked here can be lost.
        known = [x for x in lost if x[0] in self.notes["worked"]]
        if working:
            self.some(known, working)
        elif known:
            self.all(known, now)

    def found(self, k, sdr):
        """Notes where an SDR works.

        Args:
            k: Its key.
            sdr: Its settings.
        """
        port = place(sdr)
        if self.notes["worked"].get(k) != port:
            self.notes["worked"][k] = port or self.notes["worked"].get(k, "")
            self.save()

    def some(self, lost, working):
        """Handles lost SDRs while others work: one restart, and only between two signals.

        Args:
            lost: The lost ones that have worked before.
            working: The others.
        """
        for k, w, for_s, _ in lost:
            self.reset(k, w, for_s)
            if (
                for_s >= FIRST_S
                and not self.notes["partial"].get(k)
                and not any(x.on_air for _, x, _, _ in working)
            ):
                self.notes["partial"][k] = 1
                self.again(f"{w.sdr.name} is lost, the others work")
                return

    def all(self, lost, now):
        """Handles the loss of all SDRs: restarts, then the computer.

        Args:
            lost: The lost ones that have worked before.
            now: The time, as from clock().
        """
        if self.whole is None:
            if max(x[2] for x in lost) < GRACE_S:
                return
            self.whole = now
            if any(x[3] for x in lost):  # it worked in this run: a new loss
                self.notes["losses"] += 1
            self.notes["since"] = self.notes["since"] or self.wall()
            self.save()
        for k, w, for_s, _ in lost:
            self.reset(k, w, for_s)
        # A restart did not bring it back: wait longer than at first.
        wait = FIRST_S if any(x[3] for x in lost) else EVERY_S
        if self.asked is not None:
            if now - self.asked < EVERY_S:
                return
            log.error("this computer was not restarted. See: journalctl -u rino-rescue")
            self.asked = None
            self.notes["reboots"] = max(self.notes["reboots"] - 1, 0)
            self.notes["log"] = [
                e for e in self.notes["log"] if e != [self.notes["last_reboot"], "reboot"]
            ]
            self.notes["last_reboot"] = 0
        if now - self.whole < wait:
            return
        if self.notes["restarts"] < LIMIT:
            self.notes["restarts"] += 1
            self.again(f"no SDR works, restart {self.notes['restarts']} of {LIMIT}")
        elif self.cfg.recover_reboot and self.pause_over():
            self.notes["reboots"] += 1
            self.notes["last_reboot"] = self.wall()
            self.notes["log"].append([self.notes["last_reboot"], "reboot"])
            if self.save():
                log.error("no SDR works after %d restarts: restarting this computer", LIMIT)
                self.asked = now
                self.ask({"what": "reboot"})

    def pause_over(self):
        """Returns whether the computer may be restarted again. The pauses grow."""
        n = self.notes["reboots"]
        if not n:
            return True
        pauses = self.cfg.recover_pauses
        pause = pauses[min(n, len(pauses)) - 1] * 3600
        return self.wall() - (self.notes["last_reboot"] or 0) >= pause

    def again(self, why):
        """Restarts the service, if that can be noted.

        Args:
            why: The reason, for the log.
        """
        self.notes["log"].append([self.wall(), "restart"])
        if self.save():
            log.error("%s: restarting the RINO service", why)
            self.restarting = True
            self.restart()

    def reset(self, k, w, for_s):
        """Resets the USB port of a lost SDR, if it is time.

        Args:
            k: Its key.
            w: Its worker.
            for_s: How long it has been lost.
        """
        now, port = self.clock(), self.notes["worked"].get(k)
        last = self.did.get(k)
        if not port or for_s < USB_S or (last is not None and now - last < EVERY_S):
            return
        self.did[k] = now
        log.warning("%s is lost: resetting its USB port %s", w.sdr.name, port)
        self.notes["log"].append([self.wall(), "usb"])
        self.save()
        self.ask({"what": "usb", "port": port})

    def ask(self, wish):
        """Writes a wish for the part that runs as root.

        Args:
            wish: What to do.
        """
        try:
            write(os.path.join(self.folder, "ask.json"), {**wish, "up": time.monotonic()})
        except OSError as e:
            log.error("cannot ask for help: %s", e)

    def info(self):
        """Returns how it stands, for the server and the status page."""
        month = [e[1] for e in self.notes["log"] if self.wall() - e[0] < MONTH_S]
        return {
            "recovery": self.cfg.recover,
            "recovery_whole": self.whole is not None,
            "recovery_since": self.notes["since"],
            "recovery_restarts": self.notes["restarts"],
            "recovery_limit": LIMIT,
            "recovery_losses": self.notes["losses"],
            "recovery_month": month.count("restart"),
            "recovery_reboots": month.count("reboot"),
            "recovery_resets": month.count("usb"),
            "recovery_tried": len(self.notes["partial"]),
        }


def words(h):
    """Puts the state of the recovery into a sentence.

    Args:
        h: What info() returned.

    Returns:
        The sentence, or nothing if there is nothing to say.
    """
    n, limit = h["recovery_restarts"], h["recovery_limit"]
    if h["recovery_whole"]:
        if not h["recovery"]:
            return "No SDR works. Recovery is turned off"
        if n >= limit:
            return f"Restarted {n} times, and still no SDR works. Look at power supply, cable and dongle"
        return f"No SDR works. Recovering by itself: {n} of {limit} restarts so far"
    if max(n, h["recovery_losses"]) >= limit:
        return f"Works again, but was lost {h['recovery_losses']} times. Look at power supply, cable and dongle"
    return ""


def write(path, obj):
    """Writes a file completely or not at all, also when the power fails.

    Args:
        path: Path of the file.
        obj: What to write, as JSON.
    """
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".tmp", "w", encoding="utf-8") as fh:
        json.dump(obj, fh)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(path + ".tmp", path)


def place(sdr, root="/sys"):
    """Finds the USB port of an SDR that works.

    Args:
        sdr: Its settings.
        root: Where to look, for tests.

    Returns:
        The port, such as 1-1.2, or nothing if that is not certain.
    """
    from .wizard import detect  # noqa: PLC0415 - the wizard needs this program's other parts first

    same = [s for s in detect(root) if s["driver"] == sdr.driver]
    fits = [
        s
        for s in same
        if sdr.device
        and s["serial"]
        and (s["serial"].endswith(sdr.device) or s["serial"].startswith(sdr.device))
    ] or same
    return fits[0]["port"] if len(fits) == 1 else ""


# ---- as root ----


def switch(port, root="/sys"):
    """Turns a USB port off and on again.

    Args:
        port: Such as 1-1.2.
        root: Where the kernel shows its devices, for tests.

    Returns:
        What was done, in words.

    Raises:
        ValueError: If this is no port of an SDR.
        OSError: If the kernel refuses.
    """
    from .wizard import detect  # noqa: PLC0415

    if not isinstance(port, str) or not re.fullmatch(PORT, port):
        raise ValueError("that is no USB port")
    device = f"{root}/bus/usb/devices/{port}"
    here = os.path.exists(device + "/idVendor")
    if here and port not in [s["port"] for s in detect(root)]:
        raise ValueError(f"the device at USB port {port} is no SDR")
    hub, _, n = port.rpartition(".")
    if hub:
        socket = f"{root}/bus/usb/devices/{hub}:1.0/{hub}-port{n}"
    else:
        bus, _, n = port.partition("-")
        socket = f"{root}/bus/usb/devices/{bus}-0:1.0/usb{bus}-port{n}"
    for path, off, on, what in (
        (socket + "/disable", "1", "0", "turned the port off and on"),
        (device + "/authorized", "0", "1", "disconnected the device and connected it again"),
    ):
        if os.path.exists(path):
            try:
                put(path, off)
                time.sleep(3)
            finally:
                put(path, on)
            return what
    raise ValueError(f"USB port {port} cannot be reset")


def put(path, text):
    """Writes to a file of the kernel.

    Args:
        path: Its path.
        text: What to write.
    """
    with open(path, "w", encoding="ascii") as fh:
        fh.write(text)


def installing():
    """Returns whether software is being installed. Then the computer must not be restarted."""
    for path in glob.glob("/proc/[0-9]*/comm"):
        try:
            with open(path, encoding="ascii", errors="replace") as fh:
                if fh.read().strip() in ("dpkg", "apt", "apt-get", "do-release-upgr"):
                    return True
        except OSError:
            continue
    return False


def carry_out(cfg, wish):
    """Checks a wish of the service, and carries it out.

    Args:
        cfg: The settings, which only root can change.
        wish: What the service wrote.

    Returns:
        What was done, in words.

    Raises:
        ValueError: If it is refused.
        OSError: If it does not work.
    """
    age = time.monotonic() - float(wish["up"])
    if not 0 <= age < FRESH_S:
        raise ValueError("the wish is old")
    if not cfg.recover:
        raise ValueError("[recovery] enabled = no")
    if wish["what"] == "usb":
        return switch(wish["port"])
    if wish["what"] != "reboot":
        raise ValueError("unknown wish")
    if not cfg.recover_reboot:
        raise ValueError("[recovery] reboot = no")
    with open("/proc/uptime", encoding="ascii") as fh:
        up = float(fh.read().split()[0])
    if up < BOOT_S:
        raise ValueError(f"this computer started only {up / 60:.0f} minutes ago")
    if installing():
        raise ValueError("software is being installed")
    subprocess.run(["systemctl", "reboot"], check=True, timeout=60)
    return "restarting this computer"


def main(argv=None):
    """Runs as root, started by rino-rescue.service.

    Args:
        argv: The command line, for tests.

    Returns:
        The exit code.
    """
    from . import conffile  # noqa: PLC0415

    p = argparse.ArgumentParser(description="Carries out what the RINO receiver asks for.")
    p.add_argument("--conf", default="/etc/rino/receiver.conf")
    a = p.parse_args(argv)
    try:
        cfg = load(a.conf)
        conffile.use("rino_receiver", cfg.tuned)
        # The service could have been taken over: follow no link, and read no more than a wish needs.
        fd = os.open(os.path.join(cfg.rec_dir, "rescue", "ask.json"), os.O_RDONLY | os.O_NOFOLLOW)
        with open(fd, encoding="utf-8") as fh:
            wish = json.loads(fh.read(1000))
        # "python -m" runs this file as __main__: the options were set in the imported module.
        done = sys.modules["rino_receiver.rescue"].carry_out(cfg, wish)
    except (
        ConfigError,
        OSError,
        ValueError,
        KeyError,
        TypeError,
        subprocess.SubprocessError,
    ) as e:
        print(f"Not done: {e}")
        return 1
    print(f"Done: {done}")
    return 0


if __name__ == "__main__":
    from rino_receiver import rescue  # noqa: F401 - see main()

    sys.exit(main())
