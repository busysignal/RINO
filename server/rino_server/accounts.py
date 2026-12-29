"""User accounts: login, roles, authenticator codes, password resets by email, and settings."""
import asyncio
import base64
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import re
import secrets
import smtplib
import ssl
import struct
import time
from email.message import EmailMessage
from urllib.parse import quote

from aiohttp import web

from . import db as store

log = logging.getLogger("accounts")
STATIC = os.path.join(os.path.dirname(__file__), "static")
COOKIE = "rino_session"
# ---- 2.0: three levels ----
# admin     "Super Admin": everything, and the only one who can change settings of remote devices
# superuser "Super User":  sees devices, reports and alerts; flags transmissions and writes notes
# readonly  "Read only":   sees the map, listens, downloads. Also what the shared password gives
# "admin" keeps its name in the database, so that an earlier version still knows its administrators.
ROLES = ("admin", "superuser", "readonly")
ROLE_NAMES = {"admin": "Super Admin", "superuser": "Super User", "readonly": "Read only"}
SHARED = "shared:"          # sessions of the shared password: no user can have a name with a colon
MFA_POLICIES = ("admins", "everyone")      # administrators always need it
RECENT_S = 15 * 60          # changes to users and sites need a login or check this fresh
# Everything that visitors may fetch: the main page with its login, and nothing that was received.
OPEN = ("/", "/login", "/login/mfa", "/login/info", "/login/shared", "/logout", "/forgot", "/reset",
        "/theme.css", "/healthz",
        "/status", "/status.json")          # 2.1: these decide by themselves, see status.py
MIN_PASSWORD = 10
NAME_RE = re.compile(r"[A-Za-z0-9._@-]{1,64}")
EMAIL_RE = re.compile(r"[^@\s<>,;:\"\\]{1,64}@[A-Za-z0-9.-]{1,190}\.[A-Za-z]{2,}")
RESET_S, INVITE_S = 30 * 60, 48 * 3600


# ---- authenticator app codes (TOTP, RFC 6238: SHA-1, 6 digits, 30 seconds) ----

def totp(secret, step):
    mac = hmac.new(base64.b32decode(secret), struct.pack(">Q", step), hashlib.sha1).digest()
    at = mac[-1] & 15
    return f"{(struct.unpack('>I', mac[at:at + 4])[0] & 0x7fffffff) % 1000000:06d}"


def totp_step(secret, code, last_step, now=None):
    """The time step this code belongs to, or None. A code is never accepted twice."""
    step = int((now or time.time()) // 30)
    for s in (step, step - 1, step + 1):        # allow for a phone clock that is a little off
        if s > (last_step or 0) and hmac.compare_digest(totp(secret, s).encode(), code.encode()):
            return s
    return None


def recovery_codes():
    raw = [secrets.token_hex(5) for _ in range(10)]
    return [f"{r[:5]}-{r[5:]}" for r in raw]


# ---- settings that administrators can change on the web page ----

def _number(lo, hi):
    def check(v):
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
            raise ValueError(f"must be a number from {lo} to {hi}")
        return v
    return check


def _bool(v):
    if not isinstance(v, bool):
        raise ValueError("must be yes or no")
    return v


def _color(v):
    if v != "" and not re.fullmatch(r"#[0-9a-fA-F]{6}", str(v)):
        raise ValueError("must be a color such as #0b5fa5")
    return str(v).lower()


def _policy(v):
    if v in ("off", "optional"):        # up to version 1.7: administrators could go without
        return "admins"
    if v not in MFA_POLICIES:
        raise ValueError("must be " + ", ".join(MFA_POLICIES))
    return v


SETTINGS = {"mfa": _policy, "circle_show": _bool,
            "circle_miles": _number(0.1, 200), "circle_color": _color,
            "circle_width": _number(1, 10), "circle_fill": _number(0, 100)}


def check_settings(values):
    out = {}
    for key, value in values.items():
        if key not in SETTINGS:
            raise ValueError(f"unknown setting {key}")
        try:
            out[key] = SETTINGS[key](value)
        except ValueError as e:
            raise ValueError(f"{key} {e}") from None
    return out


# ---- email ----

def send_mail(cfg, to, subject, text):
    """Sends one message. Raises OSError or smtplib.SMTPException if that fails."""
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = cfg.mail_from, to, subject
    m["Auto-Submitted"] = "auto-generated"
    m.set_content(text)
    if cfg.mail_security == "tls":
        smtp = smtplib.SMTP_SSL(cfg.mail_host, cfg.mail_port, timeout=20,
                                context=ssl.create_default_context())
    else:
        smtp = smtplib.SMTP(cfg.mail_host, cfg.mail_port, timeout=20)
    with smtp:
        if cfg.mail_security == "starttls":
            smtp.starttls(context=ssl.create_default_context())     # fails rather than go on in clear
        if cfg.mail_user:
            smtp.login(cfg.mail_user, cfg.mail_password)
        smtp.send_message(m)


def fail(text, status=400, **more):
    return web.json_response({"error": text, **more}, status=status)


class Problem(Exception):
    """Something to tell the user. Undoes the transaction it is raised in."""

    def __init__(self, text, status=400, **more):
        super().__init__(text)
        self.answer = text, status, more


# ---- database work, each called as one transaction ----

def find(db, name):
    return db.execute("SELECT * FROM users WHERE name=?", (name,)).fetchone()


def count_attempts(db, rules):
    """rules: [(key, limit, seconds)]. Counts one attempt for each, or returns False when there
    were too many. Kept in the database, so a restart does not give new attempts."""
    now = time.time()
    if any(db.execute("SELECT COUNT(*) FROM throttle WHERE key=? AND at>?", (k, now - s)).fetchone()[0] >= n
           for k, n, s in rules):
        return False
    db.executemany("INSERT INTO throttle VALUES(?,?)", [(k, now) for k, _, _ in rules])
    return True


def forgive_attempt(db, keys):
    """Takes back this attempt only, so a correct login does not wipe out earlier failures."""
    for k in keys:
        db.execute("DELETE FROM throttle WHERE rowid=(SELECT rowid FROM throttle WHERE key=? "
                   "ORDER BY at DESC LIMIT 1)", (k,))


def open_session(db, user, checked_password, stage, life):
    """Starts a session, if the account is still as it was when the password was checked."""
    now_row = find(db, user)
    if not now_row or now_row["disabled"] or now_row["password"] != checked_password:
        raise Problem("Wrong user name or password.", 401)
    token, now = secrets.token_urlsafe(32), time.time()
    ip = store.ADDRESS.get()
    db.execute("INSERT INTO sessions(token,user,expires,stage,verified,created,ip) VALUES(?,?,?,?,?,?,?)",
               (store.hash_token(token), now_row["name"], now + life, stage, now if stage == "full" else 0, now, ip))
    if stage == "full":
        db.execute("UPDATE users SET last_login=?, last_ip=? WHERE name=?", (now, ip, now_row["name"]))
        store.audit(db, now_row["name"], "logged in", now_row["name"], ROLE_NAMES.get(now_row["role"], now_row["role"]))
    return token


def end_sessions(db, user, keep=None):
    db.execute("DELETE FROM sessions WHERE user=? AND token IS NOT ?", (user, keep))


def use_code(db, user, code):
    """Checks an authenticator code or a recovery code, and marks it as used."""
    code = re.sub(r"\s", "", str(code or ""))[:40].lower()
    row = find(db, user)
    if not row or not row["mfa_secret"]:
        return False
    if re.fullmatch(r"\d{6}", code):
        step = totp_step(row["mfa_secret"], code, row["mfa_step"])
        if step is not None:
            db.execute("UPDATE users SET mfa_step=? WHERE name=?", (step, user))
        return step is not None
    return db.execute("DELETE FROM recovery WHERE user=? AND code=?",
                      (user, store.hash_token(code.replace("-", "")))).rowcount == 1


def set_password(db, user, hashed, keep=None):
    db.execute("UPDATE users SET password=? WHERE name=?", (hashed, user))
    db.execute("DELETE FROM resets WHERE user=?", (user,))
    end_sessions(db, user, keep)


def new_codes(db, user):
    """Ten new recovery codes. The earlier ones stop working."""
    codes = recovery_codes()
    db.execute("DELETE FROM recovery WHERE user=?", (user,))
    db.executemany("INSERT INTO recovery VALUES(?,?)",
                   [(user, store.hash_token(c.replace("-", ""))) for c in codes])
    return codes


def clear_mfa(db, user):
    db.execute("UPDATE users SET mfa_secret=NULL, mfa_pending=NULL, mfa_step=0 WHERE name=?", (user,))
    db.execute("DELETE FROM recovery WHERE user=?", (user,))


def new_reset(db, user, life):
    token = secrets.token_urlsafe(32)
    db.execute("DELETE FROM resets WHERE user=? OR expires<?", (user, time.time()))
    db.execute("INSERT INTO resets VALUES(?,?,?)", (store.hash_token(token), user, time.time() + life))
    return token


def is_last_admin(db, row):
    return row["role"] == "admin" and not row["disabled"] and db.execute(
        "SELECT COUNT(*) FROM users WHERE role='admin' AND disabled=0").fetchone()[0] == 1


# ---- 2.0: the shared password: read only, without a user name, for at most 30 days ----

def new_access_password(db, actor, days):
    """Makes a new one and ends the one before it. Only its hash is stored, so it is shown just once."""
    letters = "abcdefghjkmnpqrstuvwxyz23456789"
    plain = "".join(secrets.choice(letters) for _ in range(20))         # about 99 bits: cannot be guessed
    end_access_password(db, actor, quiet=True)
    now = time.time()
    n = db.execute("INSERT INTO access_passwords(hash,created,created_by,expires) VALUES(?,?,?,?)",
                   (store.hash_token(plain), now, actor, now + days * 86400)).lastrowid
    store.audit(db, actor, "shared password created", f"shared password {n}", f"valid for {days:g} days")
    return "-".join(plain[i:i + 5] for i in range(0, 20, 5))


def end_access_password(db, actor, quiet=False):
    row = access_password(db)
    if row:
        db.execute("UPDATE access_passwords SET revoked=1 WHERE id=?", (row["id"],))
        store.audit(db, actor, "shared password ended", f"shared password {row['id']}")
    elif not quiet:
        raise Problem("There is no shared password.", 409)
    db.execute("DELETE FROM sessions WHERE user LIKE ?", (SHARED + "%",))


def access_password(db):
    """The one that works now, or None."""
    return db.execute("SELECT * FROM access_passwords WHERE revoked=0 AND expires>? ORDER BY id DESC LIMIT 1",
                      (time.time(),)).fetchone()


class Accounts:
    """The part of the server that deals with people. Mixed into Server."""

    def account_routes(self):
        page = self.page
        return [
            web.get("/login", self.to_front), web.post("/login", self.login),
            web.post("/login/mfa", self.login_mfa), web.post("/login/shared", self.login_shared),
            web.post("/logout", self.logout),
            web.get("/forgot", page("login.html")), web.post("/forgot", self.forgot),
            web.get("/reset", page("login.html")), web.post("/reset", self.reset),
            web.get("/login/info", self.login_info),
            web.get("/account", page("account.html")), web.get("/api/account", self.account),
            web.post("/api/account/{action}", self.account_action),
            web.get("/admin", page("admin.html")), web.get("/api/admin", self.admin),
            web.post("/api/admin/user", self.admin_user),
            web.post("/api/admin/receiver", self.admin_receiver),
            web.post("/api/admin/shared", self.admin_shared),
            web.post("/api/admin/settings", self.admin_settings),
            web.post("/api/admin/email-test", self.admin_email_test)]

    @staticmethod
    def page(name):
        async def handler(request):
            return web.FileResponse(os.path.join(STATIC, name))
        return handler

    async def to_front(self, request):
        raise web.HTTPFound("/")

    # ---- settings, sessions and rights ------------------------------------

    def load_settings(self, db):
        found = {}
        for r in db.execute("SELECT * FROM settings"):
            try:
                found.update(check_settings({r["key"]: json.loads(r["value"])}))
            except ValueError as e:
                log.warning("ignoring a stored setting: %s", e)
        self.overrides = found

    def setting(self, key):
        return self.overrides.get(key, getattr(self.cfg, key))

    def mfa_required(self, role):
        if self.setting("mfa") == "everyone":
            return True
        return role in ("admin", "superuser") and not self.cfg.lab_without_app     # 2.0.2: lab mode

    async def session(self, request):
        """Who is asking: {name, role, stage, ...} or None. The stage is 'full'; 'mfa' while the
        authenticator code is still missing; or 'enroll' while the app must still be set up."""
        token = request.cookies.get(COOKIE)
        if not token:
            return None
        digest, now = store.hash_token(token), time.time()

        def work(db):
            shared = db.execute("""SELECT s.*, a.id AS number FROM sessions s JOIN access_passwords a
                ON s.user=?||a.id WHERE s.token=? AND s.expires>? AND a.revoked=0 AND a.expires>?""",
                                (SHARED, digest, now, now)).fetchone()
            if shared:
                return {"name": f"Shared access {shared['number']}", "role": "readonly", "stage": "full",
                        "shared": True, "token": digest, "verified": 0, "email": "", "mfa_secret": None}
            row = db.execute("""SELECT u.*, s.stage, s.token, s.verified FROM sessions s JOIN users u ON u.name=s.user
                WHERE s.token=? AND s.expires>? AND u.disabled=0""", (digest, now)).fetchone()
            return row and {**dict(row), "shared": False}
        s = await self.read(work)
        if not s or s["shared"]:
            return s
        if s["stage"] == "full" and not s["mfa_secret"] and self.mfa_required(s["role"]):
            s["stage"] = "enroll"
        return s

    async def authorize(self, request):
        """Decides whether this request may go on. Everything not listed as open needs a login."""
        path, api = request.path, request.path.startswith("/api/")
        request["session"] = s = await self.session(request)
        request["user"] = s["name"] if s and s["stage"] == "full" else None
        if path.startswith("/static/") or path in OPEN:
            return
        own = path == "/account" or path.startswith("/api/account")
        if not s or s["stage"] == "mfa":
            if api:
                raise web.HTTPUnauthorized(text="please log in")
            raise web.HTTPFound("/")
        if s["stage"] == "enroll" and not own:
            if api:
                raise web.HTTPForbidden(text="set up your authenticator app first")
            raise web.HTTPFound("/account")
        if s["shared"] and own:             # nobody's own account
            raise web.HTTPForbidden(text="the shared password has no account") if api else web.HTTPFound("/map")
        if not own and not self.allowed(s["role"], request.method, path):
            if api:
                raise web.HTTPForbidden(text="your account may not do this")
            raise web.HTTPFound("/map")
        # Users, sites and settings: a session left open on some screen is not enough.
        if request.method == "POST" and path.startswith("/api/admin/") and time.time() - s["verified"] > RECENT_S:
            raise Problem("Confirm that it is you.", 403, verify=True, app=bool(s["mfa_secret"]))

    @staticmethod
    def allowed(role, method, path):
        """The whole table of rights. What is not named here is for Super Admins only."""
        if role == "admin":
            return True
        if path.startswith("/admin") or path.startswith("/api/admin"):
            return False
        devices = path == "/devices" or path.startswith("/api/device")
        if role == "superuser":
            return method in ("GET", "HEAD") or path.startswith("/api/transmission/")
        return method in ("GET", "HEAD") and not devices

    def full_address(self, request):
        """The visitor's address, for the log. Only nginx on this machine may name another one."""
        address = request.remote or ""
        if address in ("127.0.0.1", "::1"):
            address = request.headers.get("X-Forwarded-For", address).split(",")[-1].strip()
        try:
            return str(ipaddress.ip_address(address))
        except ValueError:
            return "unknown"

    def client_address(self, request):
        """The address to count attempts for."""
        address = self.full_address(request)
        if address == "unknown":
            return address
        ip = ipaddress.ip_address(address)
        if ip.version == 6:             # one customer usually has a whole /64
            return str(ipaddress.ip_network((ip, 64), strict=False))
        return str(ip)

    async def limit(self, *rules, text="Too many attempts. Try again in 15 minutes."):
        if not await self.write(count_attempts, [(k, n, s) for k, n, s in rules]):
            raise Problem(text, 429)

    async def hashing(self, function, *args):
        return await asyncio.get_running_loop().run_in_executor(self.auth_pool, function, *args)

    def with_cookie(self, token, stage, answer):
        response = web.json_response(answer)
        response.set_cookie(COOKIE, token, max_age=int(self.life(stage)), httponly=True, secure=True,
                            samesite="Strict", path="/")
        return response

    def life(self, stage):
        return 300 if stage == "mfa" else self.cfg.session_hours * 3600

    # ---- logging in -------------------------------------------------------

    async def login_info(self, request):
        return web.json_response({"title": self.cfg.title, "email": self.cfg.mail_enabled,
                                  "about": self.cfg.about})

    async def login(self, request):
        addr = self.client_address(request)
        b = await self.json_body(request)
        name, password = str(b.get("user", ""))[:100], str(b.get("password", ""))[:1000]
        account = name.lower()

        def begin(db):
            known = db.execute("SELECT 1 FROM known_clients WHERE user=? AND client=?", (name, addr)).fetchone()
            # Many people may share one address, so its limit is generous. The limit for guessing
            # one account from many addresses leaves out addresses that logged in to it before:
            # so an attacker cannot lock out its owner.
            rules = [("from " + addr, 60, 900), (f"pair {account} {addr}", 10, 900)]
            if not known:
                rules.append(("account " + account, 30, 900))
            return count_attempts(db, rules) and [k for k, _, _ in rules], find(db, name)
        keys, row = await self.write(begin)
        if not keys:
            return fail("Too many attempts. Try again in 15 minutes.", 429)
        # Unknown and disabled names take the same time to check.
        ok = await self.hashing(store.check_password, password, row["password"] if row else store.DUMMY)
        if not (ok and row and not row["disabled"]):
            log.warning("failed login for %r from %s", row["name"] if row else "an unknown name", addr)
            # An unknown name is not written down: people sometimes type their password there.
            await self.write(store.audit, row["name"] if row else "unknown", "login failed",
                             row["name"] if row else "unknown user",
                             "disabled account" if row and row["disabled"] else "")
            return fail("Wrong user name or password.", 401)
        stage = "mfa" if row["mfa_secret"] else "full"

        def finish(db):
            token = open_session(db, row["name"], row["password"], stage, self.life(stage))
            forgive_attempt(db, keys)
            if stage == "full":
                self.remember(db, row["name"], addr)
            return token
        token = await self.write(finish)
        if stage == "full":
            log.info("%s logged in from %s", row["name"], addr)
        return self.with_cookie(token, stage, {"next": "mfa" if stage == "mfa" else "/map"})

    @staticmethod
    def remember(db, user, addr):
        db.execute("INSERT OR REPLACE INTO known_clients VALUES(?,?,?)", (user, addr, time.time()))

    async def login_mfa(self, request):
        s, addr = request["session"], self.client_address(request)
        if not s or s["stage"] != "mfa":
            return fail("Log in again: this took too long.", 401)
        code, key = (await self.json_body(request)).get("code"), "mfa " + s["name"].lower()
        await self.limit((key, 8, 900), text="Too many codes. Try again in 15 minutes.")

        def work(db):
            if not use_code(db, s["name"], code):
                return None
            forgive_attempt(db, [key])
            db.execute("DELETE FROM sessions WHERE token=?", (s["token"],))
            self.remember(db, s["name"], addr)
            return open_session(db, s["name"], s["password"], "full", self.life("full"))
        token = await self.write(work)
        if not token:
            log.warning("wrong authenticator code for %s from %s", s["name"], addr)
            await self.write(store.audit, s["name"], "login failed", s["name"], "wrong authenticator code")
            return fail("That code is not right. Use the newest one in your app.", 401)
        log.info("%s logged in from %s", s["name"], addr)
        return self.with_cookie(token, "full", {"next": "/map"})

    async def login_shared(self, request):
        """The shared password, without a user name. Whoever has it gets the read only view."""
        plain = re.sub(r"[\s-]", "", str((await self.json_body(request)).get("password", ""))[:100]).lower()
        key = "shared " + self.client_address(request)
        await self.limit((key, 10, 900))

        def work(db):
            row = access_password(db)
            if not row or not hmac.compare_digest(row["hash"], store.hash_token(plain)):
                return None
            forgive_attempt(db, [key])
            token, now = secrets.token_urlsafe(32), time.time()
            db.execute("INSERT INTO sessions(token,user,expires,stage,created,ip) VALUES(?,?,?,'full',?,?)",
                       (store.hash_token(token), f"{SHARED}{row['id']}", min(now + self.life("full"), row["expires"]),
                        now, store.ADDRESS.get()))
            db.execute("UPDATE access_passwords SET uses=uses+1, last_used=? WHERE id=?", (now, row["id"]))
            store.audit(db, f"Shared access {row['id']}", "logged in", f"shared password {row['id']}", "Read only")
            return token
        token = await self.write(work)
        if not token:
            await self.write(store.audit, "unknown", "login failed", "shared password")
            return fail("This password is wrong or has expired. Ask the administrator for the new one.", 401)
        return self.with_cookie(token, "full", {"next": "/map"})

    def access_alerts(self, db):
        from . import enroll
        row, now, out = access_password(db), time.time(), []
        out += [f"{w['site_id']} asks to join, with the code {w['code']}. "
                "A Super Admin can accept it on the Admin page."
                for w in enroll.waiting(db)]
        if self.cfg.lab_without_app and self.setting("mfa") != "everyone":
            out.append("Lab mode: authenticator apps are not required, so a password alone opens every account "
                       "that has none.")
        if row and row["expires"] - now < 5 * 86400:
            out.append(f"The shared password ends in {(row['expires'] - now) / 86400:.0f} days. "
                       "Make a new one on the Admin page.")
        return out

    async def admin_shared(self, request):
        action, me = (await self.json_body(request)).get("action"), request["user"]
        if action == "new":
            plain = await self.write(new_access_password, me, self.cfg.access_days)
            return web.json_response({"ok": True, "password": plain, "days": self.cfg.access_days})
        if action != "end":
            return fail("Unknown action.")
        await self.write(end_access_password, me)
        return web.json_response({"ok": True})

    async def logout(self, request):
        digest = store.hash_token(request.cookies.get(COOKIE, ""))
        s = request["session"]

        def work(db):
            if db.execute("DELETE FROM sessions WHERE token=?", (digest,)).rowcount and s:
                store.audit(db, s["name"], "logged out", s["name"])
        await self.write(work)
        self.session_ended(digest)
        resp = web.json_response({"ok": True})
        resp.del_cookie(COOKIE, path="/")
        return resp

    # ---- password resets by email -----------------------------------------

    def link(self, token):
        # After the #, the secret never reaches a server log.
        return f"{self.cfg.public_url}/reset#{token}"

    async def mail(self, to, subject, text):
        """Sends in the background thread pool. Returns None, or what went wrong."""
        try:
            await asyncio.get_running_loop().run_in_executor(
                None, send_mail, self.cfg, to, subject, text)
            return None
        except (OSError, smtplib.SMTPException, ValueError) as e:
            log.error("cannot send email: %s", e)
            return str(e) or type(e).__name__

    def later(self, coroutine):
        task = asyncio.create_task(coroutine)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def forgot(self, request):
        if not self.cfg.mail_enabled:
            return fail("Resets by email are turned off. Ask an administrator.", 403)
        who = str((await self.json_body(request)).get("who", "")).strip()[:200]
        await self.limit(("forgot " + self.client_address(request), 5, 900),
                         text="Too many requests. Try again in 15 minutes.")

        def work(db):
            out = []
            for row in db.execute("SELECT * FROM users WHERE email<>'' AND disabled=0 AND (name=? OR email=?) "
                                  "LIMIT 5", (who, who)).fetchall():
                if count_attempts(db, [("reset " + row["name"].lower(), 3, 3600)]):
                    out.append((row["name"], row["email"], new_reset(db, row["name"], RESET_S)))
            return out
        for name, email, token in await self.write(work):
            self.later(self.mail(email, f"{self.mark()}: reset your password", (
                f"Hello {name},\n\nSomeone, probably you, asked to reset your password "
                f"for {self.cfg.title}.\n\nTo choose a new password, open this link within "
                f"30 minutes. It works once:\n\n{self.link(token)}\n\nIf you did not ask for this, ignore "
                "this message. Your password stays as it is.\n")))
            log.info("password reset requested for %s", name)
        # The same answer in every case, so nobody can find out who has an account.
        return web.json_response({"ok": True})

    def mark(self):
        return self.cfg.title.split(" - ")[0]

    async def reset(self, request):
        b = await self.json_body(request)
        password, digest = str(b.get("password", "")), store.hash_token(str(b.get("token", "")))
        await self.limit(("token " + self.client_address(request), 20, 900),
                         text="Too many requests. Try again in 15 minutes.")
        if problem := weak(password):
            return fail(problem)
        hashed = await self.hashing(store.hash_password, password)

        def work(db):
            row = db.execute("SELECT r.user FROM resets r JOIN users u ON u.name=r.user WHERE r.token=? "
                             "AND r.expires>? AND u.disabled=0", (digest, time.time())).fetchone()
            if not row:
                raise Problem("This link has expired or was already used. Ask for a new one.", 410)
            set_password(db, row["user"], hashed)
            store.audit(db, row["user"], "password set with an emailed link", row["user"])
            return row["user"]
        user = await self.write(work)
        await self.notify(user, "your password was changed", "Your password was changed with a "
                          "link sent to this address.")
        return web.json_response({"ok": True})

    async def notify(self, user, subject, text, to=None):
        """Tells people about security changes, so that they notice one they did not make."""
        if not self.cfg.mail_enabled:
            return
        if to is None:
            row = await self.read(find, user)
            to = row and row["email"]
        if to:
            self.later(self.mail(to, f"{self.mark()}: {subject}", (
                f"Hello {user},\n\n{text}\n\nIf this was not you, tell an administrator of "
                f"{self.cfg.title} right away.\n")))

    # ---- your own account -------------------------------------------------

    async def account(self, request):
        s = request["session"]
        left = await self.read(lambda db: db.execute(
            "SELECT COUNT(*) FROM recovery WHERE user=?", (s["name"],)).fetchone()[0])
        return web.json_response({
            "title": self.cfg.title, "user": s["name"], "role": s["role"], "email": s["email"],
            "stage": s["stage"], "mfa": bool(s["mfa_secret"]), "codes_left": left,
            "mfa_required": self.mfa_required(s["role"]),
            "mail": self.cfg.mail_enabled, "min_password": MIN_PASSWORD})

    async def account_action(self, request):
        s, b, action = request["session"], await self.json_body(request), request.match_info["action"]
        me, key = s["name"], "own " + s["name"].lower()
        if action == "mfa-confirm":
            return await self.confirm_mfa(s, str(b.get("code", "")), key)
        if action not in ("verify", "password", "email", "mfa-start", "mfa-off", "mfa-codes"):
            raise web.HTTPNotFound()
        # Prepared first, so that a mistake here does not use up a code.
        new, email, hashed = str(b.get("password", "")), str(b.get("email", "")).strip(), None
        if action == "password" and (problem := weak(new)):
            return fail(problem)
        if action == "email" and email and not EMAIL_RE.fullmatch(email):
            return fail("That is not an email address.")
        if action == "mfa-start" and s["mfa_secret"]:
            return fail("It is already on. Turn it off first to use another phone.", 409)
        if action == "mfa-off" and self.mfa_required(s["role"]):
            return fail("An authenticator app is required for your account. To change phones, ask another "
                        "administrator to remove it, or use: sudo rino-ctl user mfa-reset", 403)
        if action in ("mfa-codes", "mfa-off") and not s["mfa_secret"]:
            return fail("Turn on the authenticator app first.", 409)
        # The password again, and a new code: an unattended screen or a stolen password is not enough.
        await self.limit((key, 8, 900))
        if not await self.hashing(store.check_password, str(b.get("current", ""))[:1000], s["password"]):
            return fail("Your current password is not right.", 403)
        if action == "password":
            hashed = await self.hashing(store.hash_password, new)
        secret = base64.b32encode(secrets.token_bytes(20)).decode()

        def work(db):
            if s["mfa_secret"] and not use_code(db, me, b.get("code")):
                raise Problem("That code is not right. Each code works once, so wait for the next one "
                              "if you have just used it.", 403)
            forgive_attempt(db, [key])
            codes = None
            if action == "verify":
                db.execute("UPDATE sessions SET verified=? WHERE token=?", (time.time(), s["token"]))
                return None
            if action == "password":
                set_password(db, me, hashed, s["token"])
            elif action == "email":
                db.execute("UPDATE users SET email=? WHERE name=?", (email, me))
                db.execute("DELETE FROM resets WHERE user=?", (me,))
            elif action == "mfa-start":
                db.execute("UPDATE users SET mfa_pending=? WHERE name=?", (secret, me))
            elif action == "mfa-off":
                clear_mfa(db, me)
            elif action == "mfa-codes":
                codes = new_codes(db, me)
            store.audit(db, me, f"own account: {action}", me)
            return codes
        codes = await self.write(work)
        if action == "password":
            await self.notify(me, "your password was changed", "Your password was changed on the Account page.")
        elif action == "email" and s["email"] and s["email"].lower() != email.lower():
            await self.notify(me, "your email address was changed",
                              "The email address of your account was changed.", to=s["email"])
        elif action == "mfa-off":
            await self.notify(me, "authenticator app turned off",
                              "The authenticator app was removed from your account.")
        elif action == "mfa-codes":
            await self.notify(me, "new recovery codes",
                              "New recovery codes were made. The earlier ones stopped working.")
            return web.json_response({"ok": True, "codes": codes})
        elif action == "mfa-start":
            issuer = self.mark()
            return web.json_response({"secret": secret, "uri":
                f"otpauth://totp/{quote(issuer)}:{quote(me)}?secret={secret}&issuer={quote(issuer)}"})
        return web.json_response({"ok": True})

    async def confirm_mfa(self, s, code, key):
        me, code = s["name"], re.sub(r"\s", "", code)
        await self.limit((key, 8, 900))

        def work(db):
            pending = find(db, me)["mfa_pending"]
            if not pending:
                raise Problem("Start again: no setup is under way.", 409)
            step = totp_step(pending, code, 0)
            if step is None:
                return None
            forgive_attempt(db, [key])
            db.execute("UPDATE users SET mfa_secret=mfa_pending, mfa_pending=NULL, mfa_step=? WHERE name=?",
                       (step, me))
            end_sessions(db, me, s["token"])
            store.audit(db, me, "authenticator app turned on", me)
            return new_codes(db, me)
        codes = await self.write(work)
        if not codes:
            return fail("That code is not right. Check that your phone sets its time automatically.")
        await self.notify(me, "authenticator app turned on", "An authenticator app was added to your account.")
        return web.json_response({"ok": True, "codes": codes})

    # ---- administration ---------------------------------------------------

    async def admin(self, request):
        from . import enroll
        users, sites, shared = await self.read(lambda db: (
            [{"name": u["name"], "email": u["email"], "role": u["role"], "mfa": bool(u["mfa_secret"]),
              "disabled": bool(u["disabled"]), "created": u["created"], "last_login": u["last_login"],
              "last_ip": u["last_ip"]}
             for u in db.execute("SELECT * FROM users ORDER BY name")], store.receivers(db), access_password(db)))
        return web.json_response({
            "title": self.cfg.title, "me": request["user"], "users": users, "receivers": sites,
            "waiting": await self.read(enroll.waiting),
            "shared": shared and {k: shared[k] for k in (
                "id", "created", "created_by", "expires", "uses", "last_used")},
            "shared_days": self.cfg.access_days, "lab_without_app": self.cfg.lab_without_app,
            "mail": self.cfg.mail_enabled, "map_marker": self.cfg.colors["map_marker"],
            "settings": {k: self.setting(k) for k in SETTINGS}, "changed": sorted(self.overrides)})

    async def admin_user(self, request):
        b, me = await self.json_body(request), request["user"]
        action, name = b.get("action"), str(b.get("name", "")).strip()
        email, role, password = b.get("email"), b.get("role"), str(b.get("password") or "")
        if email is not None:
            email = str(email).strip()
            if email and not EMAIL_RE.fullmatch(email):
                return fail("That is not an email address.")
        if role is not None and role not in ROLES or action == "role" and role is None:
            return fail("Choose Super Admin, Super User or Read only.")
        if password and (problem := weak(password)):
            return fail(problem)
        invite = action == "add" and not password
        if action == "add" and not NAME_RE.fullmatch(name):
            return fail("A user name has 1 to 64 letters, digits, or . _ @ -")
        if invite and not (self.cfg.mail_enabled and email):
            return fail("Give a password, or an email address to send an invitation to."
                        if self.cfg.mail_enabled else "Give a password.")
        if action == "password" and not password:
            return fail("Give a password.")
        if action not in ("add", "remove", "role", "email", "password", "mfa-reset", "disable", "enable", "send-link"):
            return fail("Unknown action.")
        hashed = await self.hashing(store.hash_password, password or secrets.token_urlsafe(32)) \
            if action in ("add", "password") else None

        def work(db):
            row, token = find(db, name), None
            if action == "add":
                if row:
                    raise Problem(f"There is already a user {name}.", 409)
                store.add_user(db, name, hashed, role or "readonly", email or "")
                token = new_reset(db, name, INVITE_S) if invite else None
                store.audit(db, me, "user added", name, role or "readonly")
                return name, email, token
            if not row:
                raise Problem(f"There is no user {name}.", 404)
            real = row["name"]
            keep = request["session"]["token"] if real == me else None
            if is_last_admin(db, row) and (action in ("remove", "disable") or action == "role" and role != "admin"):
                raise Problem("This is the only Super Admin. Make someone else a Super Admin first.", 409)
            if action == "remove":
                store.remove_user(db, real)
            elif action == "role":
                db.execute("UPDATE users SET role=? WHERE name=?", (role, real))
            elif action == "email":
                db.execute("UPDATE users SET email=? WHERE name=?", (email or "", real))
                db.execute("DELETE FROM resets WHERE user=?", (real,))
            elif action == "password":
                set_password(db, real, hashed, keep)
            elif action == "mfa-reset":
                clear_mfa(db, real)
                end_sessions(db, real, keep)
            elif action in ("disable", "enable"):
                db.execute("UPDATE users SET disabled=? WHERE name=?", (int(action == "disable"), real))
                if action == "disable":
                    end_sessions(db, real)
                    db.execute("DELETE FROM resets WHERE user=?", (real,))
            elif action == "send-link":
                if not (self.cfg.mail_enabled and row["email"]) or row["disabled"]:
                    raise Problem("This user has no email address or is disabled, or email is turned off.")
                token = new_reset(db, real, INVITE_S)
            store.audit(db, me, f"user: {action}", real, role or "")
            return real, row["email"], token
        name, to, token = await self.write(work)
        if token:
            error = await self.mail(to, f"{self.mark()}: choose your password", (
                f"Hello {name},\n\nAn administrator asks you to choose a password for {self.cfg.title}."
                f"\n\nYour user name is: {name}\n\nOpen this link within 48 hours. It works once:\n\n"
                f"{self.link(token)}\n"))
            if error and invite:
                return web.json_response({"ok": True, "warning": "The user was added, but the "
                                          f"invitation could not be sent: {error}"})
            if error:
                return fail(f"The email could not be sent: {error}", 502)
        if action == "password":
            await self.notify(name, "your password was changed", "An administrator set a new password for you.")
        elif action == "mfa-reset":
            await self.notify(name, "authenticator app removed", "An administrator removed the authenticator "
                              "app from your account.")
        return web.json_response({"ok": True})

    async def admin_receiver(self, request):
        b, me = await self.json_body(request), request["user"]
        action, site, reason = b.get("action"), str(b.get("site", "")), str(b.get("reason") or "")[:200]
        if action not in ("approve", "quarantine", "revoke"):
            return fail("Unknown action.")
        if action == "quarantine" and not reason.strip():
            return fail("Give a reason, for those who look at this later.")

        def work(db):
            if not db.execute("SELECT 1 FROM receivers WHERE site_id=?", (site,)).fetchone():
                raise Problem(f"There is no receiver {site}.", 404)
            try:
                if action == "approve":
                    store.approve_receiver(db, site, me)
                elif action == "quarantine":
                    store.quarantine_receiver(db, site, me, reason)
                else:
                    store.revoke_receiver(db, site, me)
            except ValueError as e:
                raise Problem(str(e), 409) from None
        await self.write(work)
        await self.publish_receivers()
        return web.json_response({"ok": True})

    async def admin_settings(self, request):
        b, me = await self.json_body(request), request["user"]
        try:
            values = {} if b.get("restore") is True else check_settings(b)
        except ValueError as e:
            return fail(str(e))

        def work(db):
            if values:
                db.executemany("INSERT OR REPLACE INTO settings VALUES(?,?)",
                               [(k, json.dumps(v)) for k, v in values.items()])
            else:
                db.execute("DELETE FROM settings")
            store.audit(db, me, "settings changed", "website", str(values or "back to server.conf"))
        await self.write(work)
        await self.read(self.load_settings)
        self.settings_changed()
        return web.json_response({"ok": True})

    async def admin_email_test(self, request):
        if not self.cfg.mail_enabled:
            return fail("Email is turned off in server.conf.")
        to = request["session"]["email"]
        if not to:
            return fail("Enter your own email address on the Account page first.")
        await self.limit(("mailtest", 5, 900), text="Too many tests. Try again in 15 minutes.")
        if error := await self.mail(to, f"{self.mark()}: test", "Email from RINO works.\n"):
            return fail(f"The email could not be sent: {error}", 502)
        return web.json_response({"ok": True, "to": to})


def weak(password):
    if not MIN_PASSWORD <= len(password) <= 1000:
        return f"The password must have at least {MIN_PASSWORD} characters."
    if len(set(password)) < 4:
        return "The password is too simple."
    return None
