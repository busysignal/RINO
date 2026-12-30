"""2.1: how a client joins without anybody copying a token.

The client makes its token itself and keeps it. It sends only the token's SHA-256 here, with its
site ID, position and SDRs, to an address that needs no login. Nothing happens by that: the request
waits on the Admin page. A Super Admin compares the short code there with the one that the client's
installer shows, and accepts. From then on the token works.

Whoever sends a false request gains nothing: the code comes from the token's hash, so another token
has another code. The answer is the same for every site ID, so it does not tell which ones exist.
"""

import base64
import hashlib
import shlex
import ssl
import json
import re
import time

from aiohttp import web

from . import checks
from . import db as store
from .accounts import Problem, count_attempts, fail
from .config import channels, private_address

WAIT_DAYS, MOST_WAITING = 7, 50
ADDRESS_ASKS, ALL_ASKS = 20, 200  # requests in an hour, from one address and from all
MAILS = 5  # emails about clients that ask to join, in an hour
OVERLAP_S = 86400  # after a change the token before goes on working for this long
LAB_CA = (
    "/var/www/rino-acme/rino-lab-ca.crt"  # the public half, which clients fetch from here, too
)
NAME_RE = re.compile(r"[^\x00-\x1f\x7f]{0,80}")
SITE_RE = re.compile(r"[A-Z0-9][A-Z0-9-]{1,31}")


def code(site, token_hash):
    """What both sides show.

    40 bits, such as K7QF-2MXA. The client's wizard.py computes the same.
    """
    raw = hashlib.sha256(f"rino join {site} {token_hash}".encode()).digest()[:5]
    text = base64.b32encode(raw).decode()
    return f"{text[:4]}-{text[4:]}"


def waiting(db):
    """Lists the clients that ask to join.

    Args:
        db: Open database connection.

    Returns:
        Dictionaries with the code that the client shows, too.
    """
    return [
        {
            **{
                k: r[k]
                for k in ("id", "created", "site_id", "name", "lat", "lon", "version", "address")
            },
            "sdrs": json.loads(r["sdrs"]),
            "code": code(r["site_id"], r["token"]),
            "known": bool(r["known"]),
        }
        for r in db.execute(
            """SELECT e.*, r.site_id AS known FROM enrollments e
                LEFT JOIN receivers r ON r.site_id=e.site_id
                WHERE e.state='waiting' AND e.created>? ORDER BY e.id""",
            (time.time() - WAIT_DAYS * 86400,),
        )
    ]


def state(db, site, token):
    """2.8: says why a client is not accepted. Only who has its token can ask.

    Args:
        db: Open database connection.
        site: Its site ID.
        token: Hash of its token.

    Returns:
        "waiting", "refused", "revoked" (this token will never work again), or "unknown": the client has
        not asked yet, or nobody has answered in time.
    """
    if db.execute("SELECT 1 FROM receiver_tokens WHERE token=?", (token,)).fetchone():
        return "revoked"
    row = db.execute(
        "SELECT state, created FROM enrollments WHERE token=? AND site_id=?", (token, site)
    ).fetchone()
    if row and row["state"] == "refused":
        return "refused"
    fresh = row and row["created"] > time.time() - WAIT_DAYS * 86400
    return "waiting" if fresh and row["state"] == "waiting" else "unknown"


def ask(db, e, address):
    """Notes a request.

    A new one of the same site from the same address takes the place of the one before. 2.8: one that was
    refused, or that nobody has answered in time, is listed again.

    Args:
        db: Open database connection.
        e: The request.
        address: Where it comes from.

    Returns:
        Whether it is news for the Super Admins.

    Raises:
        Problem: If the token cannot be used any more, or too many clients wait.
    """
    if db.execute("SELECT 1 FROM receiver_tokens WHERE token=?", (e["token"],)).fetchone():
        raise Problem(
            "This token was used before, or was revoked. The client must make a new one.",
            409,
            new_token=True,
        )
    db.execute(
        "UPDATE enrollments SET state='replaced' WHERE state='waiting' AND site_id=? AND address=? AND token<>?",
        (e["site_id"], address, e["token"]),
    )
    if state(db, e["site_id"], e["token"]) == "waiting":
        return False  # the client asks again after a lost answer
    if len(waiting(db)) >= MOST_WAITING:
        raise Problem(
            "Too many clients are waiting. A Super Admin must accept or refuse some first.", 429
        )
    db.execute("DELETE FROM enrollments WHERE token=?", (e["token"],))
    db.execute(
        """INSERT INTO enrollments(created,site_id,name,lat,lon,token,version,sdrs,address)
        VALUES(?,?,?,?,?,?,?,?,?)""",
        (
            time.time(),
            e["site_id"],
            e["name"],
            e["lat"],
            e["lon"],
            e["token"],
            e["version"],
            json.dumps(e["sdrs"]),
            address,
        ),
    )
    store.audit(
        db,
        "unknown",
        "client asks to join",
        e["site_id"],
        f"code {code(e['site_id'], e['token'])}",
    )
    return True


def decide(db, number, accept, actor, position=None):
    """Accepts or refuses a client.

    Args:
        db: Open database connection.
        number: Number of the request.
        accept: Whether to accept it.
        actor: Who decides, for the log.
        position: 2.8: (latitude, longitude) of the antenna, if a Super Admin has corrected it.

    Returns:
        The site ID.

    Raises:
        Problem: If the request does not wait any more.
    """
    found = next((w for w in waiting(db) if w["id"] == number), None)
    if not found:
        raise Problem("This request is no longer waiting. Look at the list again.", 404)
    row = db.execute("SELECT * FROM enrollments WHERE id=?", (number,)).fetchone()
    db.execute(
        "UPDATE enrollments SET state=? WHERE id=?", ("accepted" if accept else "refused", number)
    )
    site = row["site_id"]
    store.audit(
        db,
        actor,
        "client accepted" if accept else "client refused",
        site,
        f"code {found['code']}, asked from {row['address']}",
    )
    if accept:
        said = (row["lat"], row["lon"])
        if not found["known"]:
            store.add_receiver(db, site, actor)
        # A known site keeps its approved position: a different one has to be approved as always.
        if position or not found["known"]:
            store.approve_receiver(
                db, site, actor, position or said, row["name"], position and said
            )
        store.set_receiver_token(db, site, actor, row["token"])
    return site


def lab_fingerprint():
    """2.8: returns the fingerprint of the lab's certificate authority, or nothing. It is no secret."""
    try:
        with open(LAB_CA) as fh:
            return hashlib.sha256(ssl.PEM_cert_to_DER_cert(fh.read())).hexdigest().upper()
    except (OSError, ValueError):
        return ""


def renewal(db, site):
    """2.8: returns whether a client shall make a new token.

    Args:
        db: Open database connection.
        site: Its site ID.
    """
    r = db.execute("SELECT renew FROM receivers WHERE site_id=?", (site,)).fetchone()
    return bool(r and r["renew"])


def new_enough(version):
    """2.8: returns whether a client can make a new token by itself.

    Args:
        version: The version that it reports.
    """
    m = re.match(r"(\d+)\.(\d+)", version or "")
    return bool(m) and (int(m[1]), int(m[2])) >= (2, 8)


class Enroll:
    """Mixed into Server."""

    def enroll_routes(self):
        """Lists the addresses that this part answers."""
        return [
            web.post("/api/v1/enroll", self.enroll),
            web.get("/api/v1/hello", self.hello),
            web.post("/api/admin/enrollment", self.admin_enrollment),
            web.post("/api/v1/token", self.take_token),
            web.post("/api/admin/token", self.admin_token),
            web.post("/api/admin/invite", self.admin_invite),
        ]

    async def enroll(self, request):
        """Needs no token: see OPEN_API in app.py."""
        if not self.cfg.join:
            return fail(
                "This server does not accept requests to join. Ask a Super Admin for a token.", 403
            )
        address = store.ADDRESS.get()
        await self.limit(
            ("join " + self.client_address(request), ADDRESS_ASKS, 3600),
            ("join all", ALL_ASKS, 3600),
            text="Too many requests. Try again in an hour.",
        )
        b = await self.json_body(request)
        site, token = str(b.get("site", "")).upper(), str(b.get("token_sha256", ""))
        if not SITE_RE.fullmatch(site) or not re.fullmatch(r"[0-9a-f]{64}", token):
            raise web.HTTPBadRequest(text="site or token_sha256 is wrong")
        sdrs = b.get("sdrs") or []
        if not isinstance(sdrs, list) or len(sdrs) > store.MAX_SDRS:
            raise web.HTTPBadRequest(text="sdrs must be a list of at most " + str(store.MAX_SDRS))
        e = {
            "site_id": site,
            "token": token,
            "name": checks.text(b.get("name"), "name", 80) or site,
            "lat": checks.number(b.get("lat"), "lat", -90, 90, True),
            "lon": checks.number(b.get("lon"), "lon", -180, 180, True),
            "version": checks.text(b.get("version"), "version", 20) or "",
            "sdrs": [checks.text(s, "sdr", 120, True) for s in sdrs],
        }
        if await self.write(ask, e, address):
            self.settings_changed()
            if self.cfg.mail_enabled and self.cfg.join_email:
                self.later(self.tell_admins(e))
        return web.json_response(
            {"ok": True, "code": code(site, token), "days": WAIT_DAYS}, status=202
        )

    async def tell_admins(self, e):
        """2.8: tells all Super Admins by email that a client waits.

        Args:
            e: The request.
        """

        def who(db):
            """Returns the addresses, or none if there were too many emails already."""
            if not count_attempts(db, [("join mail", MAILS, 3600)]):
                return []
            return [
                r["email"]
                for r in db.execute(
                    "SELECT email FROM users WHERE role='admin' AND disabled=0 AND email<>''"
                )
            ]

        text = (
            f"A client asks to join {self.mark()}:\n\n"
            f"  Site ID:   {e['site_id']}\n  Name:      {e['name']}\n"
            f"  Position:  {e['lat']:.5f}, {e['lon']:.5f}\n\n"
            "Anybody can send such a request. Ask the operator which code the client shows, compare it with "
            f"the one on the Admin page, and accept the client there:\n\n  {self.cfg.public_url}/admin\n\n"
            f"The request waits for {WAIT_DAYS:g} days.\n"
        )
        for address in await self.write(who):
            await self.mail(address, f"{self.mark()}: {e['site_id']} asks to join", text)

    async def take_token(self, request):
        """2.8: a client has made a new token, because the website asked for it.

        The one before goes on working for a while, so nothing is lost when the answer is.

        Args:
            request: The HTTP request, signed in with the present token.
        """
        site, b = request["site"], await self.json_body(request)
        token = str(b.get("token_sha256", ""))
        if not re.fullmatch(r"[0-9a-f]{64}", token):
            raise web.HTTPBadRequest(text="token_sha256 is wrong")

        def work(db):
            """Stores its hash.

            Args:
                db: Open database connection.
            """
            now = db.execute("SELECT token FROM receivers WHERE site_id=?", (site,)).fetchone()
            if now["token"] == token:
                return  # asked again after a lost answer
            if not renewal(db, site):
                raise Problem("Nobody has asked for a new token.", 409)
            if db.execute("SELECT 1 FROM receiver_tokens WHERE token=?", (token,)).fetchone():
                raise Problem("This token was used before.", 409)
            store.set_receiver_token(db, site, f"receiver {site}", token, OVERLAP_S)
            db.execute("UPDATE receivers SET renew=NULL WHERE site_id=?", (site,))

        await self.write(work)
        return web.json_response({"ok": True})

    async def hello(self, request):
        """Tells a client that its token works."""
        return web.json_response({"ok": True, "deployment": self.mark()})

    async def admin_enrollment(self, request):
        """Accepts or refuses a client, from the Admin page.

        Args:
            request: The HTTP request.
        """
        b, me = await self.json_body(request), request["user"]
        if b.get("action") not in ("accept", "refuse") or not isinstance(b.get("id"), int):
            return fail("Unknown action.")
        position = None
        if b.get("lat") is not None or b.get("lon") is not None:
            try:
                position = (
                    checks.number(b.get("lat"), "latitude", -90, 90, True),
                    checks.number(b.get("lon"), "longitude", -180, 180, True),
                )
            except web.HTTPException as e:
                return fail(e.text)
        site = await self.write(decide, b["id"], b["action"] == "accept", me, position)
        await self.publish_receivers()
        return web.json_response({"ok": True, "site": site})

    async def admin_token(self, request):
        """2.8: asks a client to make a new token. It does so with its next heartbeat.

        No token is ever shown on the website. For scripts there is rino-ctl receiver new-token.

        Args:
            request: The HTTP request.
        """
        b, me = await self.json_body(request), request["user"]
        site = str(b.get("site", "")).strip().upper()

        def work(db):
            """Notes it.

            Args:
                db: Open database connection.
            """
            r = db.execute("SELECT * FROM receivers WHERE site_id=?", (site,)).fetchone()
            if not r:
                raise Problem("There is no such receiver.", 404)
            if not new_enough(r["version"]):
                raise Problem(
                    f"{site} runs {r['version'] or 'an unknown version'}. Clients can do this from 2.8 on, so "
                    "update it first: sudo rino-update",
                    409,
                )
            db.execute("UPDATE receivers SET renew=? WHERE site_id=?", (time.time(), site))
            store.audit(db, me, "new token asked for", site)

        await self.write(work)
        return web.json_response({"ok": True, "site": site})

    async def admin_invite(self, request):
        """2.8: writes the line that an operator runs to set up a new receiver. It holds no secret.

        Args:
            request: The HTTP request.
        """
        b = await self.json_body(request)
        site, name = (str(b.get(k) or "").strip() for k in ("site", "name"))
        site = site.upper()
        if not SITE_RE.fullmatch(site):
            return fail("A site ID has 2 to 32 letters, digits and dashes, such as NORTH-01.")
        if not NAME_RE.fullmatch(name):
            return fail("The name may have up to 80 characters, in one line.")
        try:
            found = channels(str(b.get("channels") or ""))
        except ValueError as e:
            return fail(str(e))
        if await self.read(
            lambda db: db.execute("SELECT 1 FROM receivers WHERE site_id=?", (site,)).fetchone()
        ):
            return fail(
                f"{site} exists already. For another computer at the same site, use its site ID in the "
                "client's installer.",
                409,
            )
        url = self.cfg.public_url or f"https://{request.host}"
        host = url.removeprefix("https://")
        words = ["--server", host]
        if private_address(url):
            words = ["--lab", host]
            if shown := lab_fingerprint():  # otherwise the operator compares it by eye
                words += ["--fingerprint", shown]
        words += ["--id", site]
        if name:
            words += ["--name", name]
        if found:
            words += ["--channels", ",".join(f"{f:g}:{t:g}" for f, t in found)]
        line = f"curl -fsSL {self.cfg.installer_url} | sudo bash -s -- {shlex.join(words)}"
        return web.json_response({"line": line, "site": site})
