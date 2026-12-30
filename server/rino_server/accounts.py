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

from . import about, conffile
from . import db as store

log = logging.getLogger("accounts")
STATIC = os.path.join(os.path.dirname(__file__), "static")
COOKIE = "rino_session"
TRUSTED = "rino_trusted"  # 2.6: this browser needs no code from the authenticator app
# ---- 2.0: three levels ----
# admin     "Super Admin": everything, and the only one who can change settings of remote devices
# superuser "Super User":  sees devices, reports and alerts; flags transmissions and writes notes
# readonly  "Read only":   sees the map, listens, downloads. Also what the shared password gives
# viewer    2.2: a map opened with the secret link, see maplink.py. No user can have this role
# "admin" keeps its name in the database, so that an earlier version still knows its
# administrators.
ROLES = ("admin", "superuser", "readonly")
ROLE_NAMES = {"admin": "Super Admin", "superuser": "Super User", "readonly": "Read only"}
SHARED = "shared:"  # sessions of the shared password: no user can have a name with a colon
MFA_POLICIES = ("admins", "everyone")  # administrators always need it
RECENT_S = 15 * 60  # changes to users and sites need a login or check this fresh
# Everything that visitors may fetch: the main page with its login, and nothing that was received.
OPEN = (
    "/",
    "/about",
    "/login",
    "/login/mfa",
    "/login/info",
    "/login/shared",
    "/login/map",
    "/logout",
    "/forgot",
    "/reset",
    "/theme.css",
    "/healthz",
    "/status",
    "/status.json",
)  # 2.1: these decide by themselves, see status.py
# 2.2: the files that the main page itself needs. All other files are served only after a login, and
# whoever asks for one without it gets the same answer as for a name that does not exist.
OPEN_FILES = ("login.js", "common.js", "style.css") + tuple(
    "fonts/" + name for name in sorted(os.listdir(os.path.join(STATIC, "fonts")))
)
OPEN += tuple("/static/" + name for name in OPEN_FILES)
ACTIVE_S = 20  # activity of a user is written down at most this often
MIN_PASSWORD = 10
NAME_RE = re.compile(r"[A-Za-z0-9._@-]{1,64}")
EMAIL_RE = re.compile(r"[^@\s<>,;:\"\\]{1,64}@[A-Za-z0-9.-]{1,190}\.[A-Za-z]{2,}")
RESET_S, INVITE_S = 30 * 60, 48 * 3600
# 2.7: these, like most values in capitals, can be changed in server.conf. See TUNED in config.py.
CODE_S = 300  # time to enter the code of the authenticator app
WINDOW_S = 900  # attempts are counted for this long
PAIR_TRIES, ACCOUNT_TRIES, ADDRESS_TRIES = 10, 30, 60  # logins: name and address, name, address
CODE_TRIES, RESET_TRIES = 8, 5


# ---- authenticator app codes (TOTP, RFC 6238: SHA-1, 6 digits, 30 seconds) ----


def totp(secret, step):
    """Computes the code of an authenticator app (RFC 6238).

    Args:
        secret: The shared secret in Base32.
        step: Number of the 30 second step.

    Returns:
        Six digits.
    """
    mac = hmac.new(base64.b32decode(secret), struct.pack(">Q", step), hashlib.sha1).digest()
    at = mac[-1] & 15
    return f"{(struct.unpack('>I', mac[at : at + 4])[0] & 0x7FFFFFFF) % 1000000:06d}"


def totp_step(secret, code, last_step, now=None):
    """The time step this code belongs to, or None. A code is never accepted twice."""
    step = int((now or time.time()) // 30)
    for s in (step, step - 1, step + 1):  # allow for a phone clock that is a little off
        if s > (last_step or 0) and hmac.compare_digest(totp(secret, s).encode(), code.encode()):
            return s
    return None


def recovery_codes():
    """Makes ten recovery codes.

    Returns:
        Such as 1a2b3-c4d5e.
    """
    raw = [secrets.token_hex(5) for _ in range(10)]
    return [f"{r[:5]}-{r[5:]}" for r in raw]


# ---- settings that administrators can change on the web page ----


def extra_pages(role):
    """2.6: pages that others must not even know of. The menu gets them from here.

    Args:
        role: Role of the user.
    """
    if role in ("admin", "superuser"):
        return [{"path": "/analysis", "name": "Signal Analysis"}]
    return []


def page_file(name):
    """Makes the answer that sends a page. Its footer has the addresses from server.conf.

    Args:
        name: Name of the file in the static folder.
    """
    path = os.path.join(STATIC, name)
    if not name.endswith(".html") or not about.changed():
        return web.FileResponse(path)
    with open(path, encoding="utf-8") as fh:
        return web.Response(text=about.with_links(fh.read()), content_type="text/html")


def too_many(what):
    """Says that somebody must wait.

    Args:
        what: What there were too many of.
    """
    return f"Too many {what}. Try again in {max(round(WINDOW_S / 60), 1)} minutes."


def _number(lo, hi):
    """Makes a check for a number.

    Args:
        lo: Smallest value allowed.
        hi: Largest value allowed.

    Returns:
        A function that returns the number or raises ValueError.
    """

    def check(v):
        """Checks one value.

        Args:
            v: The value to check.
        """
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
            raise ValueError(f"must be a number from {lo} to {hi}")
        return v

    return check


def _bool(v):
    """Checks for yes or no.

    Args:
        v: The value to check.
    """
    if not isinstance(v, bool):
        raise ValueError("must be yes or no")
    return v


def _color(v):
    """Checks a color. Nothing is right, too: then the one of server.conf counts.

    Args:
        v: The value to check.
    """
    if v != "" and not re.fullmatch(r"#[0-9a-fA-F]{6}", str(v)):
        raise ValueError("must be a color such as #0b5fa5")
    return str(v).lower()


def _policy(v):
    """Checks the setting that says who needs an authenticator app.

    Args:
        v: The value to check.
    """
    if v in ("off", "optional"):  # up to version 1.7: administrators could go without
        return "admins"
    if v not in MFA_POLICIES:
        raise ValueError("must be " + ", ".join(MFA_POLICIES))
    return v


def _join(v):
    """3.0: checks who may ask to join.

    Args:
        v: The value.
    """
    if v not in ("no", "invited", "queue", "open"):
        raise ValueError("must be no, invited, queue or open")
    return v


SETTINGS = {
    "mfa": _policy,
    "circle_show": _bool,
    "circle_miles": _number(0.1, 200),
    "circle_color": _color,
    "circle_width": _number(1, 10),
    "circle_fill": _number(0, 100),
    # 2.2
    "offline_minutes": _number(0.5, 60),
    "logout_minutes": _number(0, 1440),
    "join": _join,  # 3.0
}


def check_settings(values):
    """Checks settings from the Admin page or the database.

    Args:
        values: {name: value}.

    Returns:
        The same, in their final form.

    Raises:
        ValueError: If one is unknown or wrong.
    """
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
        smtp = smtplib.SMTP_SSL(
            cfg.mail_host, cfg.mail_port, timeout=20, context=ssl.create_default_context()
        )
    else:
        smtp = smtplib.SMTP(cfg.mail_host, cfg.mail_port, timeout=20)
    with smtp:
        if cfg.mail_security == "starttls":
            smtp.starttls(context=ssl.create_default_context())  # fails rather than go on in clear
        if cfg.mail_user:
            smtp.login(cfg.mail_user, cfg.mail_password)
        smtp.send_message(m)


def fail(text, status=400, **more):
    """Makes an answer that says what went wrong.

    Args:
        text: For the visitor.
        status: HTTP status.
        more: Further fields.

    Returns:
        The answer, as JSON.
    """
    return web.json_response({"error": text, **more}, status=status)


class Problem(Exception):
    """Something to tell the user. Undoes the transaction it is raised in."""

    def __init__(self, text, status=400, **more):
        super().__init__(text)
        self.answer = text, status, more


# ---- database work, each called as one transaction ----


def find(db, name):
    """Returns the row of a user, or None.

    Args:
        db: Open database connection.
        name: Name of the user, in any case.
    """
    return db.execute("SELECT * FROM users WHERE name=?", (name,)).fetchone()


def count_attempts(db, rules):
    """rules: [(key, limit, seconds)].

    Counts one attempt for each, or returns False when there were too many. Kept in the database,
    so a restart does not give new attempts.
    """
    now = time.time()
    if any(
        db.execute("SELECT COUNT(*) FROM throttle WHERE key=? AND at>?", (k, now - s)).fetchone()[
            0
        ]
        >= n
        for k, n, s in rules
    ):
        return False
    db.executemany("INSERT INTO throttle VALUES(?,?)", [(k, now) for k, _, _ in rules])
    return True


def forgive_attempt(db, keys):
    """Takes back this attempt only, so a correct login does not wipe out earlier failures."""
    for k in keys:
        db.execute(
            "DELETE FROM throttle WHERE rowid=(SELECT rowid FROM throttle WHERE key=? "
            "ORDER BY at DESC LIMIT 1)",
            (k,),
        )


def open_session(db, user, checked_password, stage, life, coded=False):
    """Starts a session, if the account is still as it was when the password was checked.

    Args:
        db: Open database connection.
        user: Name of the user.
        checked_password: Hash of the password that was right.
        stage: "mfa" while the code is missing, else "full".
        life: How many seconds it lasts.
        coded: 3.0: whether a code of the authenticator app was entered.

    Returns:
        Its secret.
    """
    now_row = find(db, user)
    if not now_row or now_row["disabled"] or now_row["password"] != checked_password:
        raise Problem("Wrong user name or password.", 401)
    token, now = secrets.token_urlsafe(32), time.time()
    ip = store.ADDRESS.get()
    db.execute(
        "INSERT INTO sessions(token,user,expires,stage,verified,created,ip,coded) VALUES(?,?,?,?,?,?,?,?)",
        (
            store.hash_token(token),
            now_row["name"],
            now + life,
            stage,
            now if stage == "full" else 0,
            now,
            ip,
            now if coded else 0,
        ),
    )
    if stage == "full":
        db.execute(
            "UPDATE users SET last_login=?, last_ip=? WHERE name=?", (now, ip, now_row["name"])
        )
        store.audit(
            db,
            now_row["name"],
            "logged in",
            now_row["name"],
            ROLE_NAMES.get(now_row["role"], now_row["role"]),
        )
    return token


def end_sessions(db, user, keep=None):
    """Logs a user out everywhere.

    Args:
        db: Open database connection.
        user: Name of the user.
        keep: Hash of a session that stays, or None.
    """
    db.execute("DELETE FROM sessions WHERE user=? AND token IS NOT ?", (user, keep))
    # 2.6: whatever ends all sessions, such as a new password or phone, ends the trust as well.
    db.execute("DELETE FROM trusted_browsers WHERE user=?", (user,))


def trusted(db, user, plain):
    """2.6: did this browser show a valid code within the last trust_days?

    Args:
        db: Open database connection.
        user: Name of the user.
        plain: Its key, from the cookie.
    """
    return bool(
        plain
        and db.execute(
            "SELECT 1 FROM trusted_browsers WHERE token=? AND user=? AND expires>?",
            (store.hash_token(plain[:100]), user, time.time()),
        ).fetchone()
    )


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
    return (
        db.execute(
            "DELETE FROM recovery WHERE user=? AND code=?",
            (user, store.hash_token(code.replace("-", ""))),
        ).rowcount
        == 1
    )


def set_password(db, user, hashed, keep=None):
    """Stores a new password. Links and other sessions of the user end.

    Args:
        db: Open database connection.
        user: Name of the user.
        hashed: The password from db.hash_password().
        keep: Hash of a session that stays, or None.
    """
    db.execute("UPDATE users SET password=? WHERE name=?", (hashed, user))
    db.execute("DELETE FROM resets WHERE user=?", (user,))
    end_sessions(db, user, keep)


def new_codes(db, user):
    """Ten new recovery codes. The earlier ones stop working."""
    codes = recovery_codes()
    db.execute("DELETE FROM recovery WHERE user=?", (user,))
    db.executemany(
        "INSERT INTO recovery VALUES(?,?)",
        [(user, store.hash_token(c.replace("-", ""))) for c in codes],
    )
    return codes


def clear_mfa(db, user):
    """Removes the authenticator app and the recovery codes of a user.

    Args:
        db: Open database connection.
        user: Name of the user.
    """
    db.execute(
        "UPDATE users SET mfa_secret=NULL, mfa_pending=NULL, mfa_step=0 WHERE name=?", (user,)
    )
    db.execute("DELETE FROM recovery WHERE user=?", (user,))


def new_reset(db, user, life):
    """Makes a link for choosing a password. It ends the one before.

    Args:
        db: Open database connection.
        user: Name of the user.
        life: Seconds until it ends.

    Returns:
        The token for the link. Only its hash is stored.
    """
    token = secrets.token_urlsafe(32)
    db.execute("DELETE FROM resets WHERE user=? OR expires<?", (user, time.time()))
    db.execute(
        "INSERT INTO resets VALUES(?,?,?)", (store.hash_token(token), user, time.time() + life)
    )
    return token


def is_last_admin(db, row):
    """Returns whether this is the only Super Admin who can log in.

    Args:
        db: Open database connection.
        row: The user.
    """
    return (
        row["role"] == "admin"
        and not row["disabled"]
        and db.execute("SELECT COUNT(*) FROM users WHERE role='admin' AND disabled=0").fetchone()[
            0
        ]
        == 1
    )


# ---- 2.0: the shared password: read only, without a user name, for at most 30 days ----


def new_access_password(db, actor, days):
    """Makes a new one and ends the one before it.

    Only its hash is stored, so it is shown just once.
    """
    letters = "abcdefghjkmnpqrstuvwxyz23456789"
    plain = "".join(secrets.choice(letters) for _ in range(20))  # about 99 bits: cannot be guessed
    end_access_password(db, actor, quiet=True)
    now = time.time()
    n = db.execute(
        "INSERT INTO access_passwords(hash,created,created_by,expires) VALUES(?,?,?,?)",
        (store.hash_token(plain), now, actor, now + days * 86400),
    ).lastrowid
    store.audit(
        db, actor, "shared password created", f"shared password {n}", f"valid for {days:g} days"
    )
    return "-".join(plain[i : i + 5] for i in range(0, 20, 5))


def end_access_password(db, actor, quiet=False):
    """Ends the shared password, and logs out everybody who used it.

    Args:
        db: Open database connection.
        actor: Who does it, for the log.
        quiet: Do not complain if there is none.

    Raises:
        Problem: If there is none.
    """
    row = access_password(db)
    if row:
        db.execute("UPDATE access_passwords SET revoked=1 WHERE id=?", (row["id"],))
        store.audit(db, actor, "shared password ended", f"shared password {row['id']}")
    elif not quiet:
        raise Problem("There is no shared password.", 409)
    db.execute("DELETE FROM sessions WHERE user LIKE ?", (SHARED + "%",))


def access_password(db):
    """The one that works now, or None."""
    return db.execute(
        "SELECT * FROM access_passwords WHERE revoked=0 AND expires>? ORDER BY id DESC LIMIT 1",
        (time.time(),),
    ).fetchone()


class Accounts:
    """The part of the server that deals with people. Mixed into Server."""

    def account_routes(self):
        """Lists the addresses that this part answers."""
        page = self.page
        return [
            web.get("/login", self.to_front),
            web.post("/login", self.login),
            web.post("/login/mfa", self.login_mfa),
            web.post("/login/shared", self.login_shared),
            web.post("/logout", self.logout),
            web.post("/api/active", self.active),
            web.get("/forgot", page("login.html")),
            web.post("/forgot", self.forgot),
            web.get("/reset", page("login.html")),
            web.post("/reset", self.reset),
            web.get("/about", self.about_page),
            web.get("/login/info", self.login_info),
            web.get("/account", page("account.html")),
            web.get("/api/account", self.account),
            web.post("/api/account/{action}", self.account_action),
            web.get("/admin", page("admin.html")),
            web.get("/api/admin", self.admin),
            web.post("/api/admin/user", self.admin_user),
            web.post("/api/admin/receiver", self.admin_receiver),
            web.post("/api/admin/shared", self.admin_shared),
            web.post("/api/admin/settings", self.admin_settings),
            web.post("/api/admin/email-test", self.admin_email_test),
        ]

    @staticmethod
    def page(name):
        """Makes a handler that sends a page from the static folder.

        Args:
            name: Name of the file.
        """

        async def handler(request):
            """Sends it. The page holds no data: it asks for that itself.

            Args:
                request: The HTTP request.
            """
            return Accounts.static_file(name)

        return handler

    @staticmethod
    def static_file(name):
        """Makes the answer that sends a file from the static folder.

        Args:
            name: Name of the file.
        """
        return page_file(name)

    async def to_front(self, request):
        """Sends visitors of the old login address to the main page.

        Args:
            request: The HTTP request.
        """
        raise web.HTTPFound("/")

    # ---- settings, sessions and rights ------------------------------------

    def load_settings(self, db):
        """Loads what Super Admins changed on the website.

        Args:
            db: Open database connection.
        """
        found = {}
        for r in db.execute("SELECT * FROM settings"):
            try:
                found.update(check_settings({r["key"]: json.loads(r["value"])}))
            except ValueError as e:
                log.warning("ignoring a stored setting: %s", e)
        self.overrides = found
        # 2.7: written down, so that server.conf can show what is used instead of its own values.
        try:
            conffile.tell(self.cfg.website_path, self.for_the_file(found))
        except OSError as e:
            log.warning("%s cannot be written: %s", self.cfg.website_path, e)

    @staticmethod
    def for_the_file(found):
        """Returns settings from the website under their names in server.conf.

        Args:
            found: {name: value} from the database.
        """
        out = {}
        for key, value in found.items():
            section = {"offline_minutes": "receivers", "join": "receivers"}.get(
                key, "map" if key.startswith("circle") else "access"
            )
            text = ("yes" if value else "no") if isinstance(value, bool) else str(value)
            if text:
                out[f"{section}.{key}"] = text
        return out

    def setting(self, key):
        """Returns a setting: from the Admin page, or else from server.conf.

        Args:
            key: Its name.
        """
        return self.overrides.get(key, getattr(self.cfg, key))

    def mfa_required(self, role):
        """Returns whether a role needs an authenticator app.

        Args:
            role: admin, superuser or readonly.
        """
        if self.setting("mfa") == "everyone":
            return True
        return role in ("admin", "superuser") and not self.cfg.lab_without_app  # 2.0.2: lab mode

    async def session(self, request):
        """Who is asking: {name, role, stage, ...} or None.

        The stage is 'full'; 'mfa' while the authenticator code is still missing; or 'enroll' while
        the app must still be set up.
        """
        token = request.cookies.get(COOKIE)
        if not token:
            return None
        from .maplink import viewer_session

        digest, now = store.hash_token(token), time.time()
        idle_s = self.setting("logout_minutes") * 60

        def work(db):
            """Looks the session up, for the shared password and for users.

            Args:
                db: Open database connection.
            """
            if viewer := viewer_session(db, digest, now):
                return viewer
            # 2.2: whoever did nothing for too long is logged out, whatever the browser says.
            if (
                idle_s
                and db.execute(
                    "SELECT 1 FROM sessions WHERE token=? AND MAX(active,COALESCE(created,0))<?",
                    (digest, now - idle_s),
                ).fetchone()
            ):
                return None
            shared = db.execute(
                """SELECT s.*, a.id AS number FROM sessions s JOIN access_passwords a
                ON s.user=?||a.id WHERE s.token=? AND s.expires>? AND a.revoked=0 AND a.expires>?""",
                (SHARED, digest, now, now),
            ).fetchone()
            if shared:
                return {
                    "name": f"Shared access {shared['number']}",
                    "role": "readonly",
                    "stage": "full",
                    "shared": True,
                    "token": digest,
                    "verified": 0,
                    "email": "",
                    "mfa_secret": None,
                }
            row = db.execute(
                """SELECT u.*, s.stage, s.token, s.verified, s.active, s.coded
                FROM sessions s JOIN users u ON u.name=s.user
                WHERE s.token=? AND s.expires>? AND u.disabled=0""",
                (digest, now),
            ).fetchone()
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
        if path in OPEN:
            return
        own = path in ("/account", "/api/active") or path.startswith(("/api/account", "/static/"))
        if not s or s["stage"] == "mfa":
            if api:
                raise web.HTTPUnauthorized(text="please log in")
            raise web.HTTPFound("/")
        # 2.6: for all others, the Signal Analysis page does not exist.
        if path.startswith(("/analysis", "/api/analysis", "/static/analysis")) and (
            s["role"] not in ("admin", "superuser") or s["shared"]
        ):
            raise web.HTTPNotFound()
        if s["stage"] == "enroll" and not own:
            if api:
                raise web.HTTPForbidden(text="set up your authenticator app first")
            raise web.HTTPFound("/account")
        if s["role"] == "viewer":  # 2.2: the map, and nothing else
            if self.allowed("viewer", request.method, path):
                return
            raise web.HTTPForbidden(text="log in for this") if api else web.HTTPFound("/")
        if s["shared"] and path.startswith(("/account", "/api/account")):  # nobody's own account
            raise (
                web.HTTPForbidden(text="the shared password has no account")
                if api
                else web.HTTPFound("/map")
            )
        if not own and not self.allowed(s["role"], request.method, path):
            if api:
                raise web.HTTPForbidden(text="your account may not do this")
            raise web.HTTPFound("/map")
        # Users, sites and settings: a session left open on some screen is not enough.
        if request.method == "POST" and path.startswith("/api/admin/"):
            missing = bool(s["mfa_secret"]) and not s["coded"] and await self.risky(request)
            if missing or time.time() - s["verified"] > RECENT_S:
                known = await self.trusts(request, s)
                raise Problem(
                    "This needs a code of your authenticator app, once after each login."
                    if missing
                    else "Confirm that it is you.",
                    403,
                    verify=True,
                    app=missing or bool(s["mfa_secret"]) and not known,
                )

    async def risky(self, request):
        """3.0: does this change need a code of the authenticator app, once in each login?

        That is so for users, receivers, tokens, the map link, the shared password, the rules for logging
        in, and the radio settings of receivers, also in a browser that is trusted for 30 days.

        Args:
            request: The HTTP request.
        """
        path = request.path.removeprefix("/api/admin/")
        if path == "settings":
            b = await self.json_body(request)
            return b.get("restore") is True or bool({"mfa", "logout_minutes", "join"} & set(b))
        return path not in ("transmissions", "email-test")

    async def trusts(self, request, s):
        """2.6: returns whether this browser needs no code from the authenticator app.

        Args:
            request: The HTTP request.
            s: The session, or the row of the user.
        """
        plain = request.cookies.get(TRUSTED, "")
        return bool(plain and self.cfg.trust_days and await self.read(trusted, s["name"], plain))

    @staticmethod
    def allowed(role, method, path):
        """The whole table of rights. What is not named here is for Super Admins only."""
        if role == "admin":
            return True
        if role == "viewer":
            from .maplink import VIEWER_PATHS

            return method in ("GET", "HEAD") and (
                path in VIEWER_PATHS or path.startswith("/static/leaflet/")
            )
        if path.startswith("/admin") or path.startswith("/api/admin"):
            return False
        devices = path == "/devices" or path.startswith("/api/device")
        if role == "superuser":
            return method in ("GET", "HEAD") or path.startswith(
                ("/api/transmission/", "/api/analysis/")
            )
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
        if ip.version == 6:  # one customer usually has a whole /64
            return str(ipaddress.ip_network((ip, 64), strict=False))
        return str(ip)

    async def limit(self, *rules, text=""):
        """Counts an attempt, and refuses it if there were too many.

        Args:
            rules: (what to count, how many are allowed, within how many seconds).
            text: What to say then.

        Raises:
            Problem: If there were too many.
        """
        text = text or too_many("attempts")
        if not await self.write(count_attempts, [(k, n, s) for k, n, s in rules]):
            raise Problem(text, 429)

    async def hashing(self, function, *args):
        """Runs a slow password function in a thread of its own.

        Args:
            function: The function.
            args: Arguments passed on.

        Returns:
            What it returned.
        """
        return await asyncio.get_running_loop().run_in_executor(self.auth_pool, function, *args)

    def with_cookie(self, token, stage, answer):
        """Makes an answer that hands over a session.

        Args:
            token: Secret of the session.
            stage: "mfa" while the code is missing, else "full".
            answer: What to send as JSON.

        Returns:
            The answer with its cookie.
        """
        response = web.json_response(answer)
        response.set_cookie(
            COOKIE,
            token,
            max_age=int(self.life(stage)),
            httponly=True,
            secure=True,
            samesite="Strict",
            path="/",
        )
        return response

    def life(self, stage):
        """Returns how many seconds a session lasts.

        Args:
            stage: "mfa" while the code is missing, "viewer" for the map link, else "full".
        """
        if stage == "viewer":
            from .maplink import VIEWER_S

            return VIEWER_S
        return CODE_S if stage == "mfa" else self.cfg.session_hours * 3600

    # ---- logging in -------------------------------------------------------

    async def about_page(self, request):
        """2.3: sends the About page, which everybody can read.

        Args:
            request: The HTTP request.
        """
        return web.Response(
            text=about.page(self.cfg.brand, self.cfg.club), content_type="text/html"
        )

    async def login_info(self, request):
        """Answers what the main page shows to everybody: title, text, and whether email works.

        Args:
            request: The HTTP request.
        """
        return web.json_response(
            {
                "brand": self.cfg.brand,
                "title": self.cfg.title,
                "email": self.cfg.mail_enabled,
                "trust_days": self.cfg.trust_days,
                "about": self.cfg.about or about.summary(self.cfg.club),
            }
        )

    async def login(self, request):
        """Logs in with name and password.

        Args:
            request: The HTTP request.
        """
        addr = self.client_address(request)
        b = await self.json_body(request)
        name, password = str(b.get("user", ""))[:100], str(b.get("password", ""))[:1000]
        account = name.lower()

        def begin(db):
            """Counts this attempt, and finds the user.

            Args:
                db: Open database connection.

            Returns:
                (what was counted, or False, and the user).
            """
            known = db.execute(
                "SELECT 1 FROM known_clients WHERE user=? AND client=?", (name, addr)
            ).fetchone()
            # Many people may share one address, so its limit is generous. The limit for guessing
            # one account from many addresses leaves out addresses that logged in to it before:
            # so an attacker cannot lock out its owner.
            rules = [
                ("from " + addr, ADDRESS_TRIES, WINDOW_S),
                (f"pair {account} {addr}", PAIR_TRIES, WINDOW_S),
            ]
            if not known:
                rules.append(("account " + account, ACCOUNT_TRIES, WINDOW_S))
            return count_attempts(db, rules) and [k for k, _, _ in rules], find(db, name)

        # Count the attempt first, so that many at once cannot slip through.
        keys, row = await self.write(begin)
        if not keys:
            return fail(too_many("attempts"), 429)
        # Unknown and disabled names take the same time to check.
        ok = await self.hashing(
            store.check_password, password, row["password"] if row else store.DUMMY
        )
        if not (ok and row and not row["disabled"]):
            log.warning(
                "failed login for %r from %s", row["name"] if row else "an unknown name", addr
            )
            # An unknown name is not written down: people sometimes type their password there.
            self.watch.note("login_failed")
            await self.write(
                store.audit,
                row["name"] if row else "unknown",
                "login failed",
                row["name"] if row else "unknown user",
                "disabled account" if row and row["disabled"] else "",
            )
            return fail("Wrong user name or password.", 401)
        # Users with an app get a short session, which is good only for the code.
        known = bool(row["mfa_secret"]) and await self.trusts(request, row)
        stage = "mfa" if row["mfa_secret"] and not known else "full"

        def finish(db):
            """Opens the session.

            Args:
                db: Open database connection.

            Returns:
                Its token.
            """
            token = open_session(db, row["name"], row["password"], stage, self.life(stage))
            forgive_attempt(db, keys)
            if stage == "full":
                self.remember(db, row["name"], addr)
            if known:
                store.audit(
                    db, row["name"], "trusted browser", row["name"], "logged in without a new code"
                )
            return token

        token = await self.write(finish)
        if stage == "full":
            log.info("%s logged in from %s", row["name"], addr)
        return self.with_cookie(token, stage, {"next": "mfa" if stage == "mfa" else "/map"})

    @staticmethod
    def remember(db, user, addr):
        """Notes that this user has logged in from this address.

        Args:
            db: Open database connection.
            user: Name of the user.
            addr: The address.
        """
        db.execute("INSERT OR REPLACE INTO known_clients VALUES(?,?,?)", (user, addr, time.time()))

    async def login_mfa(self, request):
        """Takes the code of the authenticator app, the second step of the login.

        Args:
            request: The HTTP request.
        """
        s, addr = request["session"], self.client_address(request)
        if not s or s["stage"] != "mfa":
            return fail("Log in again: this took too long.", 401)
        b = await self.json_body(request)
        code, key = b.get("code"), "mfa " + s["name"].lower()
        days = self.cfg.trust_days if b.get("trust") is True else 0
        secret = secrets.token_urlsafe(32)
        await self.limit((key, CODE_TRIES, WINDOW_S), text=too_many("codes"))

        def work(db):
            """Checks the code, and changes the short session for a full one.

            Args:
                db: Open database connection.

            Returns:
                The new token, or None if the code is wrong.
            """
            if not use_code(db, s["name"], code):
                return None
            forgive_attempt(db, [key])
            db.execute("DELETE FROM sessions WHERE token=?", (s["token"],))
            self.remember(db, s["name"], addr)
            token = open_session(db, s["name"], s["password"], "full", self.life("full"), True)
            if token and days:
                now = time.time()
                db.execute(
                    "INSERT INTO trusted_browsers VALUES(?,?,?,?,?)",
                    (
                        store.hash_token(secret),
                        s["name"],
                        now,
                        now + days * 86400,
                        store.ADDRESS.get(),
                    ),
                )
                store.audit(
                    db, s["name"], "browser trusted", s["name"], f"no code for {days:g} days"
                )
            return token

        token = await self.write(work)
        if not token:
            log.warning("wrong authenticator code for %s from %s", s["name"], addr)
            self.watch.note("login_failed")
            await self.write(
                store.audit, s["name"], "login failed", s["name"], "wrong authenticator code"
            )
            return fail("That code is not right. Use the newest one in your app.", 401)
        log.info("%s logged in from %s", s["name"], addr)
        response = self.with_cookie(token, "full", {"next": "/map"})
        if days:
            response.set_cookie(
                TRUSTED,
                secret,
                max_age=int(days * 86400),
                httponly=True,
                secure=True,
                samesite="Strict",
                path="/",
            )
        return response

    async def login_shared(self, request):
        """The shared password, without a user name. Whoever has it gets the read only view."""
        plain = re.sub(
            r"[\s-]", "", str((await self.json_body(request)).get("password", ""))[:100]
        ).lower()
        key = "shared " + self.client_address(request)
        await self.limit((key, PAIR_TRIES, WINDOW_S))

        def work(db):
            """Checks the shared password, and opens a session that ends with it at the latest.

            Args:
                db: Open database connection.

            Returns:
                The token, or None if it is wrong.
            """
            row = access_password(db)
            if not row or not hmac.compare_digest(row["hash"], store.hash_token(plain)):
                return None
            forgive_attempt(db, [key])
            token, now = secrets.token_urlsafe(32), time.time()
            db.execute(
                "INSERT INTO sessions(token,user,expires,stage,created,ip) VALUES(?,?,?,'full',?,?)",
                (
                    store.hash_token(token),
                    f"{SHARED}{row['id']}",
                    min(now + self.life("full"), row["expires"]),
                    now,
                    store.ADDRESS.get(),
                ),
            )
            db.execute(
                "UPDATE access_passwords SET uses=uses+1, last_used=? WHERE id=?", (now, row["id"])
            )
            store.audit(
                db,
                f"Shared access {row['id']}",
                "logged in",
                f"shared password {row['id']}",
                "Read only",
            )
            return token

        token = await self.write(work)
        if not token:
            self.watch.note("login_failed")
            await self.write(store.audit, "unknown", "login failed", "shared password")
            return fail(
                "This password is wrong or has expired. Ask the administrator for the new one.",
                401,
            )
        return self.with_cookie(token, "full", {"next": "/map"})

    def access_alerts(self, db):
        """Lists what Super Admins should know about access.

        Args:
            db: Open database connection.

        Returns:
            A list of sentences.
        """
        from . import enroll

        row, now, out = access_password(db), time.time(), []
        out += [
            f"{w['site_id']} asks to join, with the code {w['code']}"
            + (". " if w["invited"] else ", without an invitation. ")
            + "A Super Admin can accept it on the Admin page."
            for w in enroll.waiting(db)
        ]
        if self.cfg.lab_without_app and self.setting("mfa") != "everyone":
            out.append(
                "Lab mode: authenticator apps are not required, so a password alone opens every account "
                "that has none."
            )
        if self.setting("join") == "open":  # 3.0
            out.append(
                "Everybody can ask to join: see Access. A separate list for those without an invitation is safer."
            )
        if row and row["expires"] - now < 5 * 86400:
            out.append(
                f"The shared password ends in {(row['expires'] - now) / 86400:.0f} days. "
                "Make a new one on the Admin page."
            )
        return out

    async def admin_shared(self, request):
        """Makes or ends the shared password, from the Admin page.

        Args:
            request: The HTTP request.
        """
        action, me = (await self.json_body(request)).get("action"), request["user"]
        if action == "new":
            plain = await self.write(new_access_password, me, self.cfg.access_days)
            return web.json_response({"ok": True, "password": plain, "days": self.cfg.access_days})
        if action != "end":
            return fail("Unknown action.")
        await self.write(end_access_password, me)
        return web.json_response({"ok": True})

    async def logout(self, request):
        """Ends the session.

        Args:
            request: The HTTP request.
        """
        digest = store.hash_token(request.cookies.get(COOKIE, ""))
        s = request["session"]
        # 2.2: the browser says when it logs out by itself.
        idle = "after a time without activity" if request.query.get("idle") else ""

        def work(db):
            """Deletes it, with an entry in the log.

            Args:
                db: Open database connection.
            """
            if db.execute("DELETE FROM sessions WHERE token=?", (digest,)).rowcount and s:
                store.audit(db, s["name"], "logged out", s["name"], idle)

        await self.write(work)
        self.session_ended(digest)
        resp = web.json_response({"ok": True})
        resp.del_cookie(COOKIE, path="/")
        return resp

    async def active(self, request):
        """2.2: the browser says that its user is doing something. Open maps alone do not count.

        Args:
            request: The HTTP request.
        """
        s, now = request["session"], time.time()

        def work(db):
            """Notes the time.

            Args:
                db: Open database connection.
            """
            db.execute("UPDATE sessions SET active=? WHERE token=?", (now, s["token"]))

        if now - (s.get("active") or 0) > ACTIVE_S:
            await self.write(work)
        return web.json_response({"logout_minutes": self.setting("logout_minutes")})

    # ---- password resets by email -----------------------------------------

    def link(self, token):
        """Returns the address for choosing a password. Behind # it never gets into a log.

        Args:
            token: Token from new_reset().
        """
        # After the #, the secret never reaches a server log.
        return f"{self.cfg.public_url}/reset#{token}"

    async def mail(self, to, subject, text):
        """Sends in the background thread pool. Returns None, or what went wrong."""
        try:
            await asyncio.get_running_loop().run_in_executor(
                None, send_mail, self.cfg, to, subject, text
            )
            return None
        except (OSError, smtplib.SMTPException, ValueError) as e:
            log.error("cannot send email: %s", e)
            return str(e) or type(e).__name__

    def later(self, coroutine):
        """Runs something without waiting for it.

        Args:
            coroutine: What to run.
        """
        task = asyncio.create_task(coroutine)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def forgot(self, request):
        """Sends a reset link. The answer is the same whether the user exists or not.

        Args:
            request: The HTTP request.
        """
        if not self.cfg.mail_enabled:
            return fail("Resets by email are turned off. Ask an administrator.", 403)
        who = str((await self.json_body(request)).get("who", "")).strip()[:200]
        await self.limit(
            ("forgot " + self.client_address(request), RESET_TRIES, WINDOW_S),
            text=too_many("requests"),
        )

        def work(db):
            """Makes links for all accounts that fit.

            Args:
                db: Open database connection.

            Returns:
                [(name, address, token)].
            """
            out = []
            for row in db.execute(
                "SELECT * FROM users WHERE email<>'' AND disabled=0 AND (name=? OR email=?) "
                "LIMIT 5",
                (who, who),
            ).fetchall():
                if count_attempts(db, [("reset " + row["name"].lower(), 3, 3600)]):
                    out.append((row["name"], row["email"], new_reset(db, row["name"], RESET_S)))
            return out

        for name, email, token in await self.write(work):
            self.later(
                self.mail(
                    email,
                    f"{self.mark()}: reset your password",
                    (
                        f"Hello {name},\n\nSomeone, probably you, asked to reset your password "
                        f"for {self.cfg.title}.\n\nTo choose a new password, open this link within "
                        f"30 minutes. It works once:\n\n{self.link(token)}\n\nIf you did not ask for this, ignore "
                        "this message. Your password stays as it is.\n"
                    ),
                )
            )
            log.info("password reset requested for %s", name)
        # The same answer in every case, so nobody can find out who has an account.
        return web.json_response({"ok": True})

    def mark(self):
        """Returns the short name of this deployment, such as RINO."""
        return self.cfg.title.split(" - ")[0]

    async def reset(self, request):
        """Sets the password with a link from an email.

        Args:
            request: The HTTP request.
        """
        b = await self.json_body(request)
        password, digest = str(b.get("password", "")), store.hash_token(str(b.get("token", "")))
        await self.limit(
            ("token " + self.client_address(request), 20, WINDOW_S),
            text=too_many("requests"),
        )
        if problem := weak(password):
            return fail(problem)
        hashed = await self.hashing(store.hash_password, password)

        def work(db):
            """Checks the link, and uses it up.

            Args:
                db: Open database connection.

            Returns:
                Name of the user.
            """
            row = db.execute(
                "SELECT r.user FROM resets r JOIN users u ON u.name=r.user WHERE r.token=? "
                "AND r.expires>? AND u.disabled=0",
                (digest, time.time()),
            ).fetchone()
            if not row:
                raise Problem("This link has expired or was already used. Ask for a new one.", 410)
            set_password(db, row["user"], hashed)
            store.audit(db, row["user"], "password set with an emailed link", row["user"])
            return row["user"]

        user = await self.write(work)
        await self.notify(
            user,
            "your password was changed",
            "Your password was changed with a link sent to this address.",
        )
        return web.json_response({"ok": True})

    async def notify(self, user, subject, text, to=None):
        """Tells people about security changes, so that they notice one they did not make."""
        if not self.cfg.mail_enabled:
            return
        if to is None:
            row = await self.read(find, user)
            to = row and row["email"]
        if to:
            self.later(
                self.mail(
                    to,
                    f"{self.mark()}: {subject}",
                    (
                        f"Hello {user},\n\n{text}\n\nIf this was not you, tell an administrator of "
                        f"{self.cfg.title} right away.\n"
                    ),
                )
            )

    # ---- your own account -------------------------------------------------

    async def account(self, request):
        """Answers what the Account page shows.

        Args:
            request: The HTTP request.
        """
        s = request["session"]
        left, browsers = await self.read(
            lambda db: (
                db.execute("SELECT COUNT(*) FROM recovery WHERE user=?", (s["name"],)).fetchone()[
                    0
                ],
                db.execute(
                    "SELECT COUNT(*) FROM trusted_browsers WHERE user=? AND expires>?",
                    (s["name"], time.time()),
                ).fetchone()[0],
            )
        )
        return web.json_response(
            {
                "brand": self.cfg.brand,
                "title": self.cfg.title,
                "user": s["name"],
                "role": s["role"],
                "email": s["email"],
                "stage": s["stage"],
                "mfa": bool(s["mfa_secret"]),
                "codes_left": left,
                "trusted": browsers,
                "pages": extra_pages(s["role"]) if s["stage"] == "full" else [],
                "mfa_required": self.mfa_required(s["role"]),
                "mail": self.cfg.mail_enabled,
                "min_password": MIN_PASSWORD,
            }
        )

    async def account_action(self, request):
        """Changes something in the visitor's own account.

        Args:
            request: The HTTP request.
        """
        s, b, action = (
            request["session"],
            await self.json_body(request),
            request.match_info["action"],
        )
        me, key = s["name"], "own " + s["name"].lower()
        if action == "mfa-confirm":
            return await self.confirm_mfa(s, str(b.get("code", "")), key)
        if action == "trust-end":  # 2.6: this only makes the account safer

            def forget(db):
                """Ends the trust in all browsers of this user.

                Args:
                    db: Open database connection.
                """
                db.execute("DELETE FROM trusted_browsers WHERE user=?", (me,))
                store.audit(db, me, "own account: trust-end", me)

            await self.write(forget)
            return web.json_response({"ok": True})
        # Is the request possible at all? This needs no password yet.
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
            return fail(
                "An authenticator app is required for your account. To change phones, ask another "
                "administrator to remove it, or use: sudo rino-ctl user mfa-reset",
                403,
            )
        if action in ("mfa-codes", "mfa-off") and not s["mfa_secret"]:
            return fail("Turn on the authenticator app first.", 409)
        # The password again, and a new code: an unattended screen or a stolen password is not
        # enough.
        await self.limit((key, CODE_TRIES, WINDOW_S))
        if not await self.hashing(
            store.check_password, str(b.get("current", ""))[:1000], s["password"]
        ):
            return fail("Your current password is not right.", 403)
        # Slow work before the transaction.
        if action == "password":
            hashed = await self.hashing(store.hash_password, new)
        secret = base64.b32encode(secrets.token_bytes(20)).decode()
        # 2.6: a trusted browser confirms with the password alone. Changes to the own login always
        # need a code.
        known = action == "verify" and not b.get("code") and await self.trusts(request, s)

        def work(db):
            """Checks the code, and makes the change, in one transaction.

            Args:
                db: Open database connection.

            Returns:
                New recovery codes, or None.
            """
            if s["mfa_secret"] and not known and not use_code(db, me, b.get("code")):
                raise Problem(
                    "That code is not right. Each code works once, so wait for the next one "
                    "if you have just used it.",
                    403,
                )
            forgive_attempt(db, [key])
            codes = None
            if action == "verify":
                db.execute(
                    "UPDATE sessions SET verified=?, coded=MAX(coded, ?) WHERE token=?",
                    (time.time(), 0 if known else time.time(), s["token"]),
                )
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

        # Then tell the owner by email, in case it was somebody else.
        codes = await self.write(work)
        if action == "password":
            await self.notify(
                me, "your password was changed", "Your password was changed on the Account page."
            )
        elif action == "email" and s["email"] and s["email"].lower() != email.lower():
            await self.notify(
                me,
                "your email address was changed",
                "The email address of your account was changed.",
                to=s["email"],
            )
        elif action == "mfa-off":
            await self.notify(
                me,
                "authenticator app turned off",
                "The authenticator app was removed from your account.",
            )
        elif action == "mfa-codes":
            await self.notify(
                me,
                "new recovery codes",
                "New recovery codes were made. The earlier ones stopped working.",
            )
            return web.json_response({"ok": True, "codes": codes})
        elif action == "mfa-start":
            issuer = self.mark()
            return web.json_response(
                {
                    "secret": secret,
                    "uri": f"otpauth://totp/{quote(issuer)}:{quote(me)}?secret={secret}&issuer={quote(issuer)}",
                }
            )
        return web.json_response({"ok": True})

    async def confirm_mfa(self, s, code, key):
        """Finishes the setup of an authenticator app with its first code.

        Args:
            s: The visitor's session.
            code: The code as typed.
            key: What to count wrong codes under.
        """
        me, code = s["name"], re.sub(r"\s", "", code)
        await self.limit((key, CODE_TRIES, WINDOW_S))

        def work(db):
            """Checks the code, and turns the app on.

            Args:
                db: Open database connection.

            Returns:
                Recovery codes, or None if the code is wrong.
            """
            pending = find(db, me)["mfa_pending"]
            if not pending:
                raise Problem("Start again: no setup is under way.", 409)
            step = totp_step(pending, code, 0)
            if step is None:
                return None
            forgive_attempt(db, [key])
            db.execute(
                "UPDATE users SET mfa_secret=mfa_pending, mfa_pending=NULL, mfa_step=? WHERE name=?",
                (step, me),
            )
            end_sessions(db, me, s["token"])
            db.execute("UPDATE sessions SET coded=? WHERE token=?", (time.time(), s["token"]))
            store.audit(db, me, "authenticator app turned on", me)
            return new_codes(db, me)

        codes = await self.write(work)
        if not codes:
            return fail(
                "That code is not right. Check that your phone sets its time automatically."
            )
        await self.notify(
            me, "authenticator app turned on", "An authenticator app was added to your account."
        )
        return web.json_response({"ok": True, "codes": codes})

    # ---- administration ---------------------------------------------------

    async def admin(self, request):
        """Answers what the Admin page shows.

        Args:
            request: The HTTP request.
        """
        from . import enroll
        from .maplink import present_link, visitors

        users, sites, shared = await self.read(
            lambda db: (
                [
                    {
                        "name": u["name"],
                        "email": u["email"],
                        "role": u["role"],
                        "mfa": bool(u["mfa_secret"]),
                        "disabled": bool(u["disabled"]),
                        "created": u["created"],
                        "last_login": u["last_login"],
                        "last_ip": u["last_ip"],
                    }
                    for u in db.execute("SELECT * FROM users ORDER BY name")
                ],
                store.receivers(db),
                access_password(db),
            )
        )
        # 2.2: the map link with its visitors, and how many transmissions are listed or cleared.
        link, visited, counts = await self.read(
            lambda db: (
                present_link(db),
                visitors(db),
                tuple(
                    db.execute(
                        "SELECT COALESCE(SUM(cleared=0),0), COALESCE(SUM(cleared),0) FROM transmissions"
                    ).fetchone()
                ),
            )
        )
        return web.json_response(
            {
                "pages": extra_pages("admin"),
                "brand": self.cfg.brand,
                "title": self.cfg.title,
                "me": request["user"],
                "users": users,
                "receivers": sites,
                "waiting": await self.read(enroll.waiting),
                "invitations": await self.read(enroll.invitations),  # 3.0
                "invite_days": enroll.INVITE_DAYS,
                "queue_days": enroll.QUEUE_DAYS,  # 3.1
                "isolated": await self.read(
                    lambda db: {
                        r["site_id"]: r["isolated"]
                        for r in db.execute("SELECT site_id, isolated FROM receivers")
                        if r["isolated"]
                    }
                ),
                # 2.8: receivers that shall make a new token, and what new ones usually listen to
                "renew": await self.read(
                    lambda db: [
                        r["site_id"]
                        for r in db.execute(
                            "SELECT site_id FROM receivers WHERE renew IS NOT NULL"
                        )
                    ]
                ),
                "channels": self.cfg.new_channels,
                "join_mail": self.cfg.mail_enabled and self.cfg.join_email,
                "tiles": {"url": self.cfg.tile_url, "text": self.cfg.tile_attribution},
                "shared": shared
                and {
                    k: shared[k]
                    for k in ("id", "created", "created_by", "expires", "uses", "last_used")
                },
                "shared_days": self.cfg.access_days,
                "map_link": link
                and {
                    k: link[k]
                    for k in ("created", "created_by", "uses", "last_used", "expires", "names")
                },
                "map_visitors": visited,
                "listed": counts[0],
                "cleared": counts[1],
                "lab_without_app": self.cfg.lab_without_app,
                "mail": self.cfg.mail_enabled,
                "map_marker": self.cfg.colors["map_marker"],
                "settings": {k: self.setting(k) for k in SETTINGS},
                "changed": sorted(self.overrides),
            }
        )

    async def admin_user(self, request):
        """Adds or changes a user, from the Admin page.

        Args:
            request: The HTTP request.
        """
        b, me = await self.json_body(request), request["user"]
        action, name = b.get("action"), str(b.get("name", "")).strip()
        email, role, password = b.get("email"), b.get("role"), str(b.get("password") or "")
        # Is the request complete and possible?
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
            return fail(
                "Give a password, or an email address to send an invitation to."
                if self.cfg.mail_enabled
                else "Give a password."
            )
        if action == "password" and not password:
            return fail("Give a password.")
        if action not in (
            "add",
            "remove",
            "role",
            "email",
            "password",
            "mfa-reset",
            "disable",
            "enable",
            "send-link",
        ):
            return fail("Unknown action.")
        # Slow work before the transaction. An invited user gets a password that nobody knows.
        hashed = (
            await self.hashing(store.hash_password, password or secrets.token_urlsafe(32))
            if action in ("add", "password")
            else None
        )

        def work(db):
            """Makes the change, in one transaction.

            Args:
                db: Open database connection.

            Returns:
                (name, email address, token for a link or None).
            """
            row, token = find(db, name), None
            # A new user.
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
            # Everything else needs one who exists, and one Super Admin must always remain.
            keep = request["session"]["token"] if real == me else None
            if is_last_admin(db, row) and (
                action in ("remove", "disable") or action == "role" and role != "admin"
            ):
                raise Problem(
                    "This is the only Super Admin. Make someone else a Super Admin first.", 409
                )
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
                db.execute(
                    "UPDATE users SET disabled=? WHERE name=?", (int(action == "disable"), real)
                )
                if action == "disable":
                    end_sessions(db, real)
                    db.execute("DELETE FROM resets WHERE user=?", (real,))
            elif action == "send-link":
                if not (self.cfg.mail_enabled and row["email"]) or row["disabled"]:
                    raise Problem(
                        "This user has no email address or is disabled, or email is turned off."
                    )
                token = new_reset(db, real, INVITE_S)
            store.audit(db, me, f"user: {action}", real, role or "")
            return real, row["email"], token

        # Then the emails: an invitation or link, or news for the user.
        name, to, token = await self.write(work)
        if token:
            error = await self.mail(
                to,
                f"{self.mark()}: choose your password",
                (
                    f"Hello {name},\n\nAn administrator asks you to choose a password for {self.cfg.title}."
                    f"\n\nYour user name is: {name}\n\nOpen this link within 48 hours. It works once:\n\n"
                    f"{self.link(token)}\n"
                ),
            )
            if error and invite:
                return web.json_response(
                    {
                        "ok": True,
                        "warning": "The user was added, but the "
                        f"invitation could not be sent: {error}",
                    }
                )
            if error:
                return fail(f"The email could not be sent: {error}", 502)
        if action == "password":
            await self.notify(
                name, "your password was changed", "An administrator set a new password for you."
            )
        elif action == "mfa-reset":
            await self.notify(
                name,
                "authenticator app removed",
                "An administrator removed the authenticator app from your account.",
            )
        return web.json_response({"ok": True})

    async def admin_receiver(self, request):
        """Approves, quarantines or revokes a receiver, from the Admin page.

        Args:
            request: The HTTP request.
        """
        b, me = await self.json_body(request), request["user"]
        action, site, reason = (
            b.get("action"),
            str(b.get("site", "")),
            str(b.get("reason") or "")[:200],
        )
        if action not in ("approve", "quarantine", "revoke", "isolate", "release"):
            return fail("Unknown action.")
        if action in ("quarantine", "isolate") and not reason.strip():
            return fail("Give a reason, for those who look at this later.")

        def work(db):
            """Makes the change.

            Args:
                db: Open database connection.
            """
            if not db.execute("SELECT 1 FROM receivers WHERE site_id=?", (site,)).fetchone():
                raise Problem(f"There is no receiver {site}.", 404)
            try:
                if action == "approve":
                    store.approve_receiver(db, site, me)
                elif action == "quarantine":
                    store.quarantine_receiver(db, site, me, reason)
                elif action == "isolate":
                    store.isolate_receiver(db, site, me, reason)
                elif action == "release":
                    store.release_receiver(db, site, me)
                else:
                    store.revoke_receiver(db, site, me)
            except ValueError as e:
                raise Problem(str(e), 409) from None

        await self.write(work)
        await self.publish_receivers()
        return web.json_response({"ok": True})

    async def admin_settings(self, request):
        """Changes settings of the website, or goes back to those of server.conf.

        Args:
            request: The HTTP request.
        """
        b, me = await self.json_body(request), request["user"]
        try:
            values = {} if b.get("restore") is True else check_settings(b)
        except ValueError as e:
            return fail(str(e))

        def work(db):
            """Stores them, with an entry in the log.

            Args:
                db: Open database connection.
            """
            if values:
                db.executemany(
                    "INSERT OR REPLACE INTO settings VALUES(?,?)",
                    [(k, json.dumps(v)) for k, v in values.items()],
                )
            else:
                db.execute("DELETE FROM settings")
            store.audit(
                db, me, "settings changed", "website", str(values or "back to server.conf")
            )

        await self.write(work)
        await self.read(self.load_settings)
        self.settings_changed()
        return web.json_response({"ok": True})

    async def admin_email_test(self, request):
        """Sends a test message to the visitor's own address.

        Args:
            request: The HTTP request.
        """
        if not self.cfg.mail_enabled:
            return fail("Email is turned off in server.conf.")
        to = request["session"]["email"]
        if not to:
            return fail("Enter your own email address on the Account page first.")
        await self.limit(("mailtest", 5, WINDOW_S), text=too_many("tests"))
        if error := await self.mail(to, f"{self.mark()}: test", "Email from RINO works.\n"):
            return fail(f"The email could not be sent: {error}", 502)
        return web.json_response({"ok": True, "to": to})


def weak(password):
    """Says what is wrong with a new password.

    Args:
        password: The password as typed.

    Returns:
        The text, or None if it is good enough.
    """
    if not MIN_PASSWORD <= len(password) <= 1000:
        return f"The password must have at least {MIN_PASSWORD} characters."
    if len(set(password)) < 4:
        return "The password is too simple."
    return None
