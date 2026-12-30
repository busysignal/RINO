"""2.6: makes the fingerprints, in the background and only when the computer has nothing better to do.

Recording always comes first. Each finished recording gets an .analyze file, so the queue survives a
restart. A program of its own with the lowest priority does the arithmetic. While a signal is on the
air or the processor is hot, it is stopped, and goes on afterwards.

The result is written as a .print file, which uplink.py sends.
"""

import glob
import json
import logging
import os
import signal
import subprocess
import sys
import threading
import time

from . import fingerprint
from .status import temperature

log = logging.getLogger("analysis")
HOT_C = 75  # above this, the analysis waits
LONGEST_S = 900  # of computing for one recording. Then something is wrong with it
KEEP_S = 30 * 86400  # what waits longer than this is given up


def make(base):
    """Makes the fingerprint of one recording. Runs in the program of its own.

    Args:
        base: Path of the recording without its ending.
    """
    from .monitor import write_json

    with open(base + ".analyze") as fh:
        rec = json.load(fh)
    start, k = None, rec.get("keyup")
    if k and os.path.exists(base + ".keyup"):
        import numpy as np

        raw = np.fromfile(base + ".keyup", np.int8).astype(np.float32)
        start = raw[: len(raw) // 2 * 2].view(np.complex64), k["rate"]
    data = base + ".sigmf-data"
    out = fingerprint.measure(
        data if os.path.exists(data) else None,
        rec["iq_rate"],
        rec["ctcss_expected"],
        max(rec["start"] - rec["record_start"], 0),
        start,
    )
    write_json(base + ".print", {"id": rec["id"], "guid": rec["guid"], "print": out})
    os.remove(base + ".analyze")


class Analyst(threading.Thread):
    """Works through the queue, one recording at a time."""

    def __init__(self, folder, on_air, done):
        super().__init__(name="analysis", daemon=True)
        self.dir, self.on_air, self.done = folder, on_air, done
        self.wake, self.stopping = threading.Event(), threading.Event()
        self.made = 0

    def waits(self):
        """Returns why the analysis must wait at the moment, or an empty text."""
        if self.on_air():
            return "a signal is on the air"
        if (temperature() or 0) >= HOT_C:
            return "the processor is hot"
        return ""

    def run(self):
        """Looks for work every 30 seconds, and at once when a recording has ended."""
        while not self.stopping.is_set():
            try:
                self.work()
            except OSError as e:
                log.error("%s", e)
            self.wake.wait(30)
            self.wake.clear()

    def work(self):
        """Makes the fingerprints that are waiting, oldest first."""
        for path in sorted(glob.glob(self.dir + "/*.analyze"), key=os.path.getmtime):
            if self.stopping.is_set():
                return
            base = path[: -len(".analyze")]
            if time.time() - os.path.getmtime(path) > KEEP_S:
                os.remove(path)
                continue
            while self.waits():
                if self.stopping.wait(1):
                    return
            if self.one(base):
                self.made += 1
                self.done()

    def one(self, base):
        """Has one fingerprint made, and holds that program while it must wait.

        Args:
            base: Path of the recording without its ending.

        Returns:
            Whether there is one now.
        """
        code = "import os, sys; os.nice(19); from rino_receiver.analysis import make; make(sys.argv[1])"
        env = {**os.environ, "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1"}
        env["PYTHONPATH"] = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        p = subprocess.Popen(
            [sys.executable, "-c", code, base],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )
        worked, held = 0.0, False
        try:
            while p.poll() is None:
                if self.stopping.is_set() or worked > LONGEST_S:
                    p.kill()
                    break
                hold = bool(self.waits())
                if hold != held:
                    p.send_signal(signal.SIGSTOP if hold else signal.SIGCONT)
                    held = hold
                time.sleep(0.1)
                worked += 0 if held else 0.1
        finally:
            error = p.communicate()[1]
        if p.returncode == 0:
            return True
        if not self.stopping.is_set():
            # Trying again would end in the same way. The recording itself is not touched.
            why = (error or "it took too long").strip().splitlines()[-1:]
            log.error("no fingerprint of %s: %s", os.path.basename(base), " ".join(why)[:300])
            try:
                os.remove(base + ".analyze")
            except FileNotFoundError:
                pass
        return False

    def stop(self):
        """Asks the thread to end. What it was working on is done after the next start."""
        self.stopping.set()
        self.wake.set()
