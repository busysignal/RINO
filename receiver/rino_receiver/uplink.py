"""Talks to the central server over TLS.

Live messages go out at once and are allowed to fail. The final record and the
IQ file wait on disk (as a .pending file) until the server confirms them, so an
internet outage or a reboot loses nothing.
"""

import glob
import hashlib
import json
import logging
import math
import os
import queue
import random
import shutil
import threading
import time

import requests

from . import __version__, clock, gps, joining
from .remote import proper, system
from .status import temperature

log = logging.getLogger("uplink")
HEARTBEAT_S = 15  # unless the server asks for another time
RETRY_S = 3600  # longest pause before a recording that failed is sent again
KEEP_PRINTS_S = 30 * 86400  # for a server that does not take fingerprints
FILES = (
    ".sigmf-data",
    ".sigmf-meta",
    ".recording",
    ".pending",
    ".rejected",
    ".corrupt",
    ".orphan",
    ".keyup",  # 2.6: the key-up at the full width
    ".analyze",  # waits for its fingerprint
    ".print",  # the fingerprint, waits for the server
)


def sound(answer):
    """3.0: takes from the answer to a heartbeat only what has the right form.

    Args:
        answer: What the server sent.

    Returns:
        A dictionary with the known fields that are right. Others are left out, and logged.

    Raises:
        requests.RequestException: If it is no answer of a RINO server.
    """

    def number(v):
        """Whether it is an ordinary number."""
        return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)

    if not isinstance(answer, dict):
        raise requests.RequestException("the server's answer makes no sense")
    rules = {
        "deployment": lambda v: isinstance(v, str),
        "max_upload_mb": lambda v: number(v) and v > 0,
        "every": lambda v: number(v) and v > 0,
        "again": lambda v: number(v) and v > 0,
        "new_token": lambda v: isinstance(v, bool),
        "trail": lambda v: isinstance(v, bool),  # 3.2
        "position": lambda v: isinstance(v, list) and len(v) == 2 and all(number(x) for x in v),
        "settings": proper,
    }
    wrong = [k for k in rules if answer.get(k) is not None and not rules[k](answer[k])]
    if wrong:
        log.error("ignored in the server's answer, because it is not right: %s", ", ".join(wrong))
    return {k: answer[k] for k in rules if answer.get(k) is not None and k not in wrong}


class Meter:
    """2.6: counts what was uploaded today, also across restarts. For sites on mobile data."""

    def __init__(self, folder):
        self.path = os.path.join(folder, "upload-today.json")
        try:
            with open(self.path) as fh:
                d = json.load(fh)
            self.day, self.bytes = str(d["day"]), int(d["bytes"])
        except (OSError, ValueError, KeyError, TypeError):
            self.day, self.bytes = "", 0

    def today(self):
        """Returns the bytes since midnight, by this computer's clock."""
        day = time.strftime("%Y-%m-%d")
        if day != self.day:
            self.day, self.bytes = day, 0
        return self.bytes

    def add(self, n):
        """Counts an upload.

        Args:
            n: Its bytes.
        """
        self.bytes = self.today() + n
        try:
            with open(self.path + ".tmp", "w") as fh:
                json.dump({"day": self.day, "bytes": self.bytes}, fh)
            os.replace(self.path + ".tmp", self.path)
        except OSError as e:
            log.error("cannot write %s: %s", self.path, e)


class Uplink:
    """Everything that goes to the server: heartbeats, live reports and recordings.

    Three threads do the work. Recordings wait on the disk, so nothing is lost while the server
    is away.
    """

    def __init__(self, cfg, status, remote=None):
        self.rescue = None  # 3.4: set by the service, see rescue.py
        self.cfg, self.status, self.remote = cfg, status, remote
        self.beat = threading.Event()  # set when there is news for the server
        self.dir = os.path.join(cfg.rec_dir, "recordings")
        self.live = queue.Queue(maxsize=500)
        self.wake, self.stopping = threading.Event(), threading.Event()
        self.online = None
        # 2.0.2: for the status page
        self.last_contact, self.problem, self.deployment, self.heard = None, "", "", {}
        self.live_dropped, self.not_before = 0, 0.0
        # 2.8: what a receiver waits for that is not accepted. See not_accepted() and renew().
        self.joining, self.ask_again, self.wrong = None, 0.0, set()
        self.trail_wanted, self.trail_said = False, ""  # 3.2
        self.tries, self.retry_at = {}, {}  # for reports that fail by themselves
        self.meter = Meter(cfg.rec_dir)
        try:
            with open(os.path.join(cfg.rec_dir, "losses.log"), "rb") as fh:
                self.losses = sum(1 for _ in fh)
        except OSError:
            self.losses = 0
        self.threads = [
            threading.Thread(
                target=self._steady, args=(f,), daemon=True, name=f.__name__.strip("_")
            )
            for f in (self._live, self._heartbeat, self._upload)
        ]

    def _steady(self, work):
        """3.0: runs the work of a thread. An unexpected error is logged, and the work begins again.

        Args:
            work: The method. It returns when the program ends.
        """
        while not self.stopping.is_set():
            try:
                return work()
            except Exception:
                log.exception("unexpected error, going on in 5 seconds")
                self.stopping.wait(5)

    def session(self):
        """Makes an HTTP session that logs in with this site's token.

        Returns:
            A requests session.
        """
        s = requests.Session()
        s.headers.update(
            {
                "X-Site-ID": self.cfg.site_id,
                "User-Agent": "rino/" + __version__,
            }
        )
        # 3.0: a redirect could lead anywhere. The server never sends one to a receiver.
        s.max_redirects = 0
        s.auth = self.sign  # 2.8: at each request, because the token can change
        if self.cfg.ca_file:
            s.verify = self.cfg.ca_file
            s.trust_env = False  # otherwise REQUESTS_CA_BUNDLE would win over ca_file
        return s

    def sign(self, r):
        """Adds the present token to a request.

        Args:
            r: The prepared request.

        Returns:
            The same request.
        """
        r.headers["Authorization"] = "Bearer " + self.cfg.token
        return r

    def renew(self, session):
        """2.8: makes a new token, because a Super Admin asked for it on the website.

        3.0: it is on the disk before the server hears of it. The present one works until the server has
        seen the new one in use. So a crash or a lost answer at any point only means another try.

        Args:
            session: The requests session to use.
        """
        c, d = self.cfg, joining.read(self.cfg.rec_dir)
        new = d["offered"] if d else ""
        other = d["other"] if d else ""
        if not new:
            new = joining.new_token()
            joining.write(c.rec_dir, c.token, other, c.token_in_file, new)
        r = session.post(
            c.url + "/api/v1/token",
            json={"token_sha256": joining.token_hash(new)},
            timeout=10,
        )
        if r.status_code == 200:
            joining.write(c.rec_dir, new, c.token, c.token_in_file)
            c.token = new
            self.beat.set()  # the next heartbeat uses it, which finishes the change
            log.info("this receiver has a new token, as asked for on the website")
        elif r.status_code == 409:  # the server will never take this one
            joining.write(c.rec_dir, c.token, other, c.token_in_file)
            log.warning("the server did not take the new token: %s", r.text[:200])
        else:
            log.warning("the new token is offered again later: %s", r.status_code)

    def settle(self):
        """3.0: the server accepts the token in use. If that is the offered one, it is now the present one."""
        c, d = self.cfg, joining.read(self.cfg.rec_dir)
        if d and d["offered"] and c.token == d["offered"]:
            joining.write(c.rec_dir, c.token, d["token"], c.token_in_file)

    def not_accepted(self, session):
        """2.8: the server does not know this token. Finds out why, and asks to join if nobody did.

        Args:
            session: The requests session to use.
        """
        c = self.cfg
        # "rino-receiver --join" may have made a new one. If the change to a new one was interrupted, the
        # one before may be right.
        if self.remote:  # the file may have changed since this program started
            c.token_in_file = joining.in_settings(self.remote.path) or c.token_in_file
        d = joining.read(c.rec_dir)
        more = [d["offered"], d["other"]] if d else []
        for token in [joining.present(c.rec_dir, c.token_in_file), *more]:
            if token and token != c.token and token not in self.wrong:
                self.wrong = {*self.wrong, c.token}
                c.token = token
                self.beat.set()
                return
        # None of them works. What is shown and asked for is the one that counts.
        self.wrong = {*self.wrong, c.token}
        c.token = joining.present(c.rec_dir, c.token_in_file)
        r = session.get(c.url + "/api/v1/hello", timeout=10)
        if r.status_code == 200:
            self.beat.set()
            return
        try:
            why = str(r.json().get("state") or "")
        except (ValueError, AttributeError):
            why = ""
        if why == "unknown" and time.monotonic() >= self.ask_again:
            self.ask_again = time.monotonic() + 600
            r = session.post(c.url + "/api/v1/enroll", json=joining.request(c), timeout=10)
            if r.status_code == 202:
                why = "waiting"
                log.info(
                    "asked the server to let this receiver join. The code is %s",
                    joining.code(c.site_id, joining.token_hash(c.token)),
                )
            else:
                log.warning("the server did not take the request to join: %s", r.text[:200])
                if r.status_code == 403:  # 3.0: only invited receivers may ask
                    why = "invite"
        elif why == "unknown" and (self.joining or {}).get("state") == "invite":
            why = "invite"  # asked a moment ago
        self.joining = {
            "state": why or "waiting",
            "text": joining.WORDS.get(why, "Not accepted yet"),
            "code": joining.code(c.site_id, joining.token_hash(c.token)),
        }

    def start(self):
        """Starts the three threads."""
        for t in self.threads:
            t.start()

    def stop(self):
        """Asks the threads to end, and waits for them for a few seconds."""
        self.stopping.set()
        self.beat.set()
        self.wake.set()
        for t in self.threads:
            t.join(timeout=5)

    def send(self, record):
        # For the status page.
        """Queues a live report. Never waits, so a slow network cannot disturb the radio.

        Args:
            record: The report from Reception.record().
        """
        self.heard[(record.get("sdr"), record.get("frequency"))] = {
            "receiving": record.get("state") != "end",
            "last_heard": record.get("end") or time.time(),
        }
        try:
            self.live.put_nowait(record)
        except queue.Full:
            self.live_dropped += 1

    def finished(self):
        """Tells the upload thread that a recording is ready."""
        self.wake.set()

    def heartbeat(self, session):
        """Checks in with the server.

        Args:
            session: The requests session to use.

        Returns:
            Its answer, which can carry new settings.

        Raises:
            requests.RequestException: If the server cannot be reached or refuses.
        """
        r = session.post(
            self.cfg.url + "/api/v1/heartbeat",
            timeout=10,
            json={
                "time": time.time(),
                "version": __version__,
                "name": self.cfg.site_name,
                **(
                    {"mobile": True, "gps": gps.HERE.state() if gps.HERE else "none"}
                    if self.cfg.mobile
                    else {"lat": self.cfg.lat, "lon": self.cfg.lon}
                ),
                "sdrs": self.status(),
                "health": self.health(),
                "system": system(),
                "remote": self.remote and self.remote.report(),
            },
        )
        r.raise_for_status()
        answer = sound(r.json())
        self.last_contact, self.deployment = time.time(), str(answer.get("deployment") or "")[:60]
        self.fit_limit(answer.get("max_upload_mb"))
        return answer

    def longest_mb(self):
        """The size of the longest recording that the settings allow, in MB (1,000,000 bytes)."""
        return max(s.iq_rate for s in self.cfg.sdrs) * 4 * (self.cfg.max_s + 0.1) / 1e6

    def fit_limit(self, limit_mb):
        """Recordings longer than the server accepts would all be refused, so they are cut in time."""
        if limit_mb and self.longest_mb() > limit_mb:
            seconds = int(limit_mb * 1e6 / 4 / max(s.iq_rate for s in self.cfg.sdrs)) - 1
            log.warning(
                "max_seconds = %g is more than the server accepts (%g MB): recording at most %d s",
                self.cfg.max_s,
                limit_mb,
                seconds,
            )
            self.cfg.max_s = max(seconds, 1)

    def _set_online(self, ok, why=""):
        """Notes whether the server can be reached. Logs only changes.

        Args:
            ok: Whether the last heartbeat arrived.
            why: The reason if not.
        """
        self.problem = why
        if ok != self.online:
            self.online = ok
            if ok:
                log.info("connected to %s", self.cfg.url)
                self.wake.set()
            else:
                log.warning("cannot reach the server: %s", why)

    def _heartbeat(self):
        """Sends a heartbeat every 15 seconds, or as the server says, or sooner when there is news."""
        s, every = self.session(), HEARTBEAT_S
        while not self.stopping.is_set():
            wait = every
            try:
                answer = self.heartbeat(s)
                self._set_online(True)
                self.joining, self.wrong = None, set()
                self.settle()
                if answer.get("new_token") is True:
                    self.renew(s)
                if answer.get("trail") is True:  # 3.2: somebody waits for the trail
                    self.want_trail()
                if self.remote:
                    self.remote.placed(answer.get("position"))
                # 2.0: the answer can carry new settings, and ask for the next heartbeat sooner.
                if self.remote and isinstance(answer.get("settings"), dict):
                    self.remote.receive(answer["settings"], self.beat.set)
                # 2.7: the server says how often. It counts the heartbeats for the uptime.
                every = min(max(answer.get("every", HEARTBEAT_S), 5), 60)
                wait = min(max(answer.get("again", every), 2), every)
                if any(not d["ok"] for d in self.status()):
                    wait = min(wait, 3)
            except requests.RequestException as e:
                self._set_online(False, explain(e))
                if getattr(getattr(e, "response", None), "status_code", None) == 401:
                    try:
                        self.not_accepted(s)
                    except (requests.RequestException, OSError) as e2:
                        log.warning("cannot ask to join: %s", e2)
            except OSError as e:
                log.error("the new token cannot be stored: %s", e)
            self.beat.wait(wait)
            self.beat.clear()

    def _live(self):
        """Sends the live reports as they come. Those that cannot be sent are dropped."""
        s = self.session()
        while not self.stopping.is_set() or not self.live.empty():
            try:
                rec = self.live.get(timeout=0.5)
            except queue.Empty:
                continue
            if self.online is False:  # nobody is watching live; the final report waits on disk
                self.live_dropped += 1
                continue
            for _ in range(2):  # the second try covers a keep-alive connection gone stale
                try:
                    r = s.post(self.cfg.url + "/api/v1/reception", json=rec, timeout=5)
                    if r.status_code >= 400:
                        log.warning("server refused a message: %s %s", r.status_code, r.text[:200])
                    break
                except requests.RequestException:
                    continue
            else:
                self.live_dropped += 1

    # ---- the queue on disk ------------------------------------------------
    #
    #  .pending   waits for the server
    #  .rejected  the server will never accept it as it is. Kept for rejected_keep_days
    #  .corrupt   the queue entry itself cannot be read
    #  no such file: the server has confirmed it. The local copy stays for local_keep_days
    #
    # Whatever is deleted without having reached the server is written to losses.log.

    def _upload(self):
        """Uploads finished recordings, with growing pauses while the server refuses them."""
        s, last_clean, delay = self.session(), 0, 0
        while not self.stopping.is_set():
            self.wake.wait(delay or 60)
            self.wake.clear()
            # Woken too early: wait on, but stop at once if the program ends.
            if delay and time.monotonic() < self.not_before:
                self.stopping.wait(min(self.not_before - time.monotonic(), 5))
                self.wake.set()
                continue
            # The random part keeps many sites from coming back at the same moment.
            wait = self.upload_all(s) or self.upload_prints(s)
            if self.trail_wanted:
                self.send_trail(s)
            # Longer and longer, and never all sites at the same moment after an outage.
            delay = min(max(delay * 2, wait, 5), 600) * random.uniform(0.7, 1.3) if wait else 0
            self.not_before = time.monotonic() + delay
            if time.time() - last_clean > 600:
                last_clean = time.time()
                self.clean()

    def want_trail(self):
        """3.2: somebody pressed a button: the trail goes to the server with the next upload."""
        if gps.TRAIL and not self.trail_wanted:
            self.trail_wanted, self.trail_said = True, "The upload begins."
            self.wake.set()

    def send_trail(self, s):
        """3.2: sends the days of the trail that the server does not have yet.

        Args:
            s: The requests session to use.
        """
        self.trail_wanted = False
        try:
            days = {d: gps.TRAIL.read(d) for d in gps.TRAIL.days()}
            known = {d: hashlib.sha256(b).hexdigest() for d, b in days.items() if b}
            for _ in range(2):  # the second time the server confirms that all is there
                r = s.post(self.cfg.url + "/api/v1/trail", json={"days": known}, timeout=20)
                r.raise_for_status()
                want = r.json().get("want")
                if not isinstance(want, list):
                    raise ValueError("a strange answer")
                want = [d for d in want if d in known]
                if not want:
                    self.trail_said = f"All {len(known)} days are on the server."
                    return
                for n, d in enumerate(want, 1):
                    self.trail_said = f"Uploading day {n} of {len(want)}."
                    s.put(
                        f"{self.cfg.url}/api/v1/trail/{d}",
                        data=days[d],
                        headers={"X-SHA256": known[d], "Content-Type": "text/csv"},
                        timeout=(10, 300),
                    ).raise_for_status()
            self.trail_said = "The server did not take all days."
        except (requests.RequestException, OSError, ValueError, AttributeError) as e:
            why = explain(e) if isinstance(e, requests.RequestException) else str(e)
            self.trail_said = f"That did not work: {why}. Try again later."
            log.warning("the trail was not uploaded: %s", why)

    def upload_all(self, s):
        """Sends what waits, oldest first.

        Returns 0, or the seconds to wait if the server has a problem.
        """
        for path in sorted(glob.glob(self.dir + "/*.pending"), key=modified):
            base = path[: -len(".pending")]
            if self.stopping.is_set():
                return 0
            if self.retry_at.get(base, 0) > time.monotonic():
                continue
            try:
                with open(path) as fh:
                    rec = json.load(fh)
                if (
                    not isinstance(rec, dict)
                    or not isinstance(rec.get("id"), str)
                    or "iq_samples" not in rec
                ):
                    raise ValueError("not a report")
            except FileNotFoundError:
                continue
            except (ValueError, UnicodeDecodeError) as e:
                log.error("%s cannot be read and is set aside: %s", os.path.basename(path), e)
                os.replace(path, base + ".corrupt")
                continue
            except OSError as e:
                log.error("cannot read %s: %s", os.path.basename(path), e)
                continue
            try:
                r, step = self._upload_one(s, base, rec)
            except (requests.RequestException, OSError) as e:
                log.warning("upload will be retried: %s", explain(e))
                return 10
            code = r.status_code
            if code < 400:
                log.info("uploaded %s", rec["id"])
                os.remove(path)
                self.retry_at.pop(base, None)
                self.drop_copy(base)
            elif code in (400, 409, 413) or code == 404 and step != "report":
                self._reject(base, rec, code, r.text[:300])
            elif code in (422, 500):  # a problem with this one: the others go on
                tries = self.tries[base] = self.tries.get(base, 0) + 1
                log.warning("%s will be retried: %s %s", rec["id"], code, r.text[:200])
                self.retry_at[base] = time.monotonic() + min(30 * 2**tries, RETRY_S)
            else:  # a problem with the server or this site's token
                log.warning("uploads wait: %s %s", code, r.text[:200])
                after = r.headers.get("Retry-After", "")
                return max(int(after) if after.isdigit() else 0, 30)
        return 0

    def drop_copy(self, base):
        """With local_keep_days = 0: deletes a recording once nothing more is to be done with it.

        Args:
            base: Path of the recording without its ending.
        """
        if self.cfg.local_keep_days <= 0 and not any(
            os.path.exists(base + e) for e in (".pending", ".rejected", ".analyze", ".print")
        ):
            self._delete(base)

    def upload_prints(self, s):
        """2.6: sends the fingerprints whose recordings the server knows already.

        Args:
            s: The requests session to use.

        Returns:
            0, or the seconds to wait if the server has a problem.
        """
        for path in sorted(glob.glob(self.dir + "/*.print"), key=modified):
            base = path[: -len(".print")]
            if self.stopping.is_set():
                return 0
            if os.path.exists(base + ".pending") or self.retry_at.get(path, 0) > time.monotonic():
                continue
            try:
                with open(path) as fh:
                    d = json.load(fh)
                r = s.put(
                    f"{self.cfg.url}/api/v1/reception/{d['id']}/print",
                    json={"guid": d["guid"], "print": d["print"]},
                    timeout=15,
                )
            except (ValueError, KeyError, TypeError) as e:
                log.error("%s cannot be read: %s", os.path.basename(path), e)
                os.remove(path)
                continue
            except (requests.RequestException, OSError) as e:
                log.warning("fingerprints wait: %s", explain(e))
                return 10
            if r.status_code < 400 or r.status_code in (400, 409, 413):
                if r.status_code >= 400:
                    log.error("fingerprint of %s refused: %s", d["id"], r.text[:200])
                os.remove(path)
                self.drop_copy(base)
            elif r.status_code in (404, 405):
                # A server before 2.6, or one that no longer knows this recording.
                if time.time() - modified(path) > KEEP_PRINTS_S:
                    os.remove(path)
                self.retry_at[path] = time.monotonic() + 3600
            else:
                return 30
        return 0

    def over_limit(self, more):
        """Returns whether an upload would go beyond this site's daily limit.

        Args:
            more: Its bytes.
        """
        limit = self.cfg.daily_limit_gb * 1e9
        return bool(self.cfg.cellular and limit and self.meter.today() + more > limit)

    def put_file(self, s, url, path):
        """Uploads a file with its SHA-256, so that damage on the way is noticed.

        Args:
            s: The requests session to use.
            url: Where to.
            path: The file.

        Returns:
            The answer of the server.
        """
        digest = hashlib.sha256()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                digest.update(chunk)
            fh.seek(0)
            r = s.put(url, data=fh, timeout=(10, 120), headers={"X-SHA256": digest.hexdigest()})
        self.meter.add(os.path.getsize(path))
        return r

    def _reject(self, base, rec, code, text):
        """Sets a report aside that the server will never take. People can look into it.

        Args:
            base: Path of the recording without its ending.
            rec: The report.
            code: HTTP status of the server.
            text: What the server said.
        """
        log.error("the server rejected %s: %s %s. It is kept as .rejected", rec["id"], code, text)
        with open(base + ".tmp", "w") as fh:
            json.dump(
                {**rec, "rejected": {"status": code, "text": text, "time": time.time()}},
                fh,
                indent=1,
            )
        os.replace(base + ".tmp", base + ".rejected")
        os.remove(base + ".pending")

    def requeue(self):
        """Gives rejected reports another chance, for example after the server was corrected."""
        n = 0
        for path in glob.glob(self.dir + "/*.rejected"):
            base = path[: -len(".rejected")]
            with open(path) as fh:
                rec = json.load(fh)
            rec.pop("rejected", None)
            with open(base + ".tmp", "w") as fh:
                json.dump(rec, fh, indent=1)
            os.replace(base + ".tmp", base + ".pending")
            os.remove(path)
            n += 1
        return n

    def _upload_one(self, s, base, rec):
        # 1. The report. The answer says whether the IQ is still wanted.
        """Uploads one recording: the final report, then the IQ, then its description.

        Args:
            s: The requests session to use.
            base: Path of the recording without its ending.
            rec: The final report.

        Returns:
            (the last answer of the server, which step it belongs to).
        """
        data = base + ".sigmf-data"
        size = os.path.getsize(data) if os.path.exists(data) else 0
        held = size > 0 and self.over_limit(size)
        if held:
            log.warning("%s stays here: the daily upload limit is reached", rec["id"])
        body = {**rec, "iq_held": True} if held else rec
        r = s.post(self.cfg.url + "/api/v1/reception", json=body, timeout=15)
        if r.status_code >= 400:
            return r, "report"
        try:
            answer = r.json()
        except ValueError:
            answer = {}
        iq = answer.get("iq", "wanted")  # servers before 1.8 do not say
        u = f"{self.cfg.url}/api/v1/reception/{rec['id']}"
        # 2. The key-up. It is small, so it is sent also beyond the daily limit. Servers before 2.6
        # do not ask for it.
        if answer.get("keyup") == "wanted" and os.path.exists(base + ".keyup"):
            k = self.put_file(s, u + "/keyup", base + ".keyup")
            if k.status_code >= 400:
                return k, "keyup"
        # 3.0: something that the server waits for and that is not here any more is a loss, and no success.
        expected = rec["iq_samples"] and iq == "wanted" and not held
        if answer.get("keyup") == "wanted" and not os.path.exists(base + ".keyup"):
            self.note_loss(base, "the key-up was missing at the upload")
        if expected and not size:
            self.note_loss(base, "the IQ file was missing at the upload")
        if iq == "deleted" or held or not rec["iq_samples"] or not size:
            return r, "report"
        try:
            with open(base + ".sigmf-meta", "rb") as fh:
                meta = fh.read()
        except FileNotFoundError:
            meta = None
            self.note_loss(base, "the description was missing at the upload")
        # The IQ of the whole signal.
        if iq != "stored":
            r = self.put_file(s, u + "/iq", data)
            if r.status_code >= 400:
                return r, "iq"
        if meta is None:
            return r, "iq"
        # 3. The description, in SigMF format.
        return s.put(u + "/meta", data=meta, timeout=15), "meta"

    @staticmethod
    def _delete(base):
        """Deletes all files of a recording.

        Args:
            base: Path of the recording without its ending.
        """
        for ext in FILES:
            try:
                os.remove(base + ext)
            except OSError:
                pass

    def note_loss(self, base, why):
        """Writes into the journal of losses that something never reached the server.

        Args:
            base: Path of the recording without its ending.
            why: The reason, for people.
        """
        self.losses += 1
        name = os.path.basename(base)
        log.error("LOST before its upload: %s (%s)", name, why)
        try:
            with open(os.path.join(self.cfg.rec_dir, "losses.log"), "a") as fh:
                fh.write(json.dumps({"time": round(time.time()), "id": name, "why": why}) + "\n")
        except OSError as e:
            log.error("cannot write losses.log: %s", e)

    def _lose(self, base, why):
        """Deletes something that never reached the server, and says so in the journal of losses."""
        self.note_loss(base, why)
        self._delete(base)

    def clean(self):
        """Deletes old local copies.

        Over the size limit, confirmed ones go first, then rejected ones, and those that still wait
        only when nothing else is left.
        """
        items = {}
        try:
            names = os.listdir(self.dir)
        except OSError:
            return
        for name in names:
            base, ext = os.path.splitext(os.path.join(self.dir, name))
            if ext in FILES:
                try:
                    st = os.stat(base + ext)
                except OSError:
                    continue
                i = items.setdefault(base, {"size": 0, "time": 0, "ext": set()})
                i["size"] += st.st_size
                i["time"] = max(i["time"], st.st_mtime)
                i["ext"].add(ext)
        now, order = time.time(), []
        for base, i in items.items():
            if ".recording" in i["ext"]:
                continue  # being recorded now
            state = (
                2
                if ".pending" in i["ext"]
                else 1
                if i["ext"] & {".rejected", ".corrupt", ".orphan"}
                else 0
            )
            order.append((state, i["time"], base, i["size"]))
        total = sum(i["size"] for i in items.values())
        for state, when, base, size in sorted(order):
            days = {0: self.cfg.local_keep_days, 1: self.cfg.rejected_keep_days, 2: float("inf")}[
                state
            ]
            over = total > self.cfg.local_max_gb * 1e9
            if not over and now - when <= days * 86400:
                continue
            if state == 0:
                self._delete(base)
            else:
                self._lose(
                    base, "local_max_gb was reached" if over else "kept for rejected_keep_days"
                )
            total -= size

    def health(self):
        """What the server shows administrators about this site."""
        n, oldest, size = dict.fromkeys(FILES, 0), None, 0
        try:
            with os.scandir(self.dir) as entries:
                for e in entries:
                    ext = os.path.splitext(e.name)[1]
                    try:
                        st = e.stat()
                    except OSError:
                        continue
                    size += st.st_size
                    if ext in n:
                        n[ext] += 1
                    if ext == ".pending":
                        oldest = min(oldest or st.st_mtime, st.st_mtime)
            free = shutil.disk_usage(self.dir).free
        except OSError:
            free = None
        synced, error_ms = clock.state()
        return {
            "queue_pending": n[".pending"],
            "queue_rejected": n[".rejected"],
            "queue_corrupt": n[".corrupt"],
            "orphans": n[".orphan"],
            "queue_oldest_s": round(max(time.time() - oldest, 0)) if oldest else 0,
            "queue_bytes": size,
            "lost_recordings": self.losses,
            "live_dropped": self.live_dropped,
            "clock_synced": synced,
            "clock_error_ms": error_ms,
            "disk_free": free,
            "temperature_c": temperature(),
            # 2.6
            "analysis_waiting": n[".analyze"],
            "cellular": self.cfg.cellular,
            "upload_today": self.meter.today(),
            "upload_limit": self.cfg.daily_limit_gb * 1e9 if self.cfg.cellular else 0,
            **(self.rescue.info() if self.rescue else {}),  # 3.4
        }


def modified(path):
    """Returns when a file was changed, or 0 if it does not exist.

    Args:
        path: Path of the file.
    """
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0


def explain(e):
    """Turns an error of the connection into words that help.

    Args:
        e: The exception.

    Returns:
        The text.
    """
    text = str(e)
    if isinstance(e, requests.TooManyRedirects):
        return "the server sends this receiver to another address. That is not followed: check url in receiver.conf"
    if "CERTIFICATE_VERIFY_FAILED" in text:
        return "the server's TLS certificate is not trusted (see ca_file in receiver.conf)"
    code = getattr(getattr(e, "response", None), "status_code", None)
    if code == 401:
        return "the server has not accepted this receiver"
    return text
