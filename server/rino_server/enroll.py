"""2.1: how a client joins without anybody copying a token.

The client makes its token itself and keeps it. It sends only the token's SHA-256 here, with its
site ID, position and SDRs, to an address that needs no login. Nothing happens by that: the request
waits on the Admin page. A Super Admin compares the short code there with the one that the client's
installer shows, and accepts. From then on the token works.

Whoever sends a false request gains nothing: the code comes from the token's hash, so another token
has another code. The answer is the same for every site ID, so it does not tell which ones exist.

3.0: only invited clients may ask. The line for the operator holds an invitation: it works once, for one site
ID, for some days. It is no token: whoever finds it can at most ask to join, and a person still compares the
code. [receivers] join = open lets everybody ask, as before 3.0.

3.1: with join = queue, clients without an invitation wait in a list of their own. They can do nothing but
wait. The list is short, and has a limit for each address, so that strangers cannot fill it. Nobody without an
invitation can take the place of a known receiver, whatever the setting.
"""

import base64
import hashlib
import shlex
import ssl
import json
import re
import secrets
import time

from aiohttp import web

from . import __version__, checks
from . import db as store
from .accounts import Problem, count_attempts, fail
from .config import INSTALLER, channels, private_address
from .installer import INSTALLER_SHA256, MOBILE_SHA256

WAIT_DAYS, MOST_WAITING = 7, 50
# 3.1: the same for clients without an invitation, and how many of them for one address, with join = queue
QUEUE_DAYS, QUEUE_WAITING, QUEUE_ADDRESS = 7, 10, 2
INVITE_DAYS = 7  # 3.0: how long an invitation works, unless the Super Admin chooses otherwise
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


def new_invitation(db, site, actor, days):
    """3.0: makes an invitation. The ones for the same site before it end.

    Args:
        db: Open database connection.
        site: Site ID that it is for.
        actor: Who does it, for the log.
        days: How long it works.

    Returns:
        Its secret. Only the hash is stored.
    """
    text = base64.b32encode(secrets.token_bytes(10)).decode()
    text = "-".join(text[i : i + 4] for i in range(0, 16, 4))
    now = time.time()
    db.execute("UPDATE invitations SET ended=1 WHERE site_id=? AND used IS NULL", (site,))
    db.execute(
        "INSERT INTO invitations(hash,site_id,created,created_by,expires) VALUES(?,?,?,?,?)",
        (store.hash_token(text), site, now, actor, now + days * 86400),
    )
    store.audit(db, actor, "receiver invited", site, f"for {days:g} days")
    return text


def invitations(db):
    """3.0: lists the invitations that nobody has used yet.

    Args:
        db: Open database connection.
    """
    return [
        dict(r)
        for r in db.execute(
            """SELECT id, site_id, created, created_by, expires FROM invitations
            WHERE used IS NULL AND ended=0 AND expires>? ORDER BY id""",
            (time.time(),),
        )
    ]


def invited(db, text, site, token):
    """3.0: returns the number of an invitation if it is good for this client, or None.

    Args:
        db: Open database connection.
        text: What the client sent.
        site: Its site ID.
        token: Hash of its token. The one that used the invitation may ask again.
    """
    r = db.execute(
        """SELECT id FROM invitations WHERE hash=? AND site_id=? AND ended=0 AND expires>?
        AND (used IS NULL OR used=?)""",
        (store.hash_token(text.strip().upper()), site, time.time(), token),
    ).fetchone()
    return r and r["id"]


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
            "invited": bool(r["invitation"]),
            "mobile": bool(r["mobile"]),  # 3.2
        }
        for r in db.execute(
            """SELECT e.*, r.site_id AS known FROM enrollments e
                LEFT JOIN receivers r ON r.site_id=e.site_id
                WHERE e.state='waiting'
                AND e.created>CASE WHEN e.invitation IS NULL THEN ? ELSE ? END ORDER BY e.id""",
            (time.time() - QUEUE_DAYS * 86400, time.time() - WAIT_DAYS * 86400),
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
    if store.token_known(db, token):
        return "revoked"
    row = db.execute(
        "SELECT state, created, invitation FROM enrollments WHERE token=? AND site_id=?",
        (token, site),
    ).fetchone()
    if row and row["state"] == "refused":
        return "refused"
    days = WAIT_DAYS if row and row["invitation"] else QUEUE_DAYS
    fresh = row and row["created"] > time.time() - days * 86400
    return "waiting" if fresh and row["state"] == "waiting" else "unknown"


def ask(db, e, address, invitation=None, queue=False):
    """Notes a request.

    A new one of the same site from the same address takes the place of the one before. 2.8: one that was
    refused, or that nobody has answered in time, is listed again.

    Args:
        db: Open database connection.
        e: The request.
        address: Where it comes from.
        invitation: 3.0: number of its invitation, or None if it has none.
        queue: 3.1: whether the shorter list for clients without an invitation counts.

    Returns:
        Whether it is news for the Super Admins.

    Raises:
        Problem: If the token cannot be used any more, or too many clients wait.
    """
    if store.token_known(db, e["token"]):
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
        if invitation:  # 3.1: it waited without one, and has got one now
            db.execute(
                "UPDATE enrollments SET invitation=? WHERE token=? AND invitation IS NULL",
                (invitation, e["token"]),
            )
            use_invitation(db, invitation, e["token"])
        return False  # the client asks again after a lost answer
    # 3.0: strangers cannot take the place of those who were invited.
    others = [] if invitation else [w for w in waiting(db) if not w["invited"]]
    if queue and sum(w["address"] == address for w in others) >= QUEUE_ADDRESS:
        raise Problem(
            "Other clients at your address are waiting already. A Super Admin must accept or refuse them "
            "first, or invite this one.",
            429,
        )
    if len(others) >= (QUEUE_WAITING if queue else MOST_WAITING):
        raise Problem(
            "Too many clients are waiting. A Super Admin must accept or refuse some first.", 429
        )
    db.execute("DELETE FROM enrollments WHERE token=?", (e["token"],))
    db.execute(
        """INSERT INTO enrollments(created,site_id,name,lat,lon,token,version,sdrs,address,invitation,mobile)
        VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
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
            invitation,
            int(e.get("mobile", False)),
        ),
    )
    if invitation:
        use_invitation(db, invitation, e["token"])
    store.audit(
        db,
        "unknown",
        "client asks to join",
        e["site_id"],
        f"code {code(e['site_id'], e['token'])}"
        + ("" if invitation else ", without an invitation"),
    )
    return True


def use_invitation(db, number, token):
    """Notes who has used an invitation. From then on only that client can.

    Args:
        db: Open database connection.
        number: Number of the invitation.
        token: Hash of the client's token.
    """
    db.execute(
        "UPDATE invitations SET used=?, used_at=COALESCE(used_at, ?) WHERE id=?",
        (token, time.time(), number),
    )


def decide(db, number, accept, actor, position=None, shown=None, replace=True):
    """Accepts or refuses a client.

    Args:
        db: Open database connection.
        number: Number of the request.
        accept: Whether to accept it.
        actor: Who decides, for the log.
        position: 2.8: (latitude, longitude) of the antenna, if a Super Admin has corrected it.
        shown: 3.0: the code that the Super Admin has compared. It must be the one of this very request.
        replace: 3.0: whether the Super Admin agreed that it takes the place of a known receiver.

    Returns:
        The site ID.

    Raises:
        Problem: If the request does not wait any more.
    """
    found = next((w for w in waiting(db) if w["id"] == number), None)
    if not found:
        raise Problem("This request is no longer waiting. Look at the list again.", 404)
    if accept and shown is not None and shown != found["code"]:
        raise Problem("The code does not belong to this request. Look at the list again.", 409)
    if accept and found["known"] and not found["invited"]:  # 3.1
        raise Problem(
            f"{found['site_id']} exists already. To put this client in its place, make an invitation for "
            f"{found['site_id']} first. On the client: sudo rino-receiver --join --invite CODE",
            409,
        )
    if accept and found["known"] and not replace:
        raise Problem(
            f"{found['site_id']} exists already. Confirm that this client replaces it.", 409
        )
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
        # 3.2: from now on it is a mobile one, or a fixed one. Changing that needs a new look at its position.
        was = db.execute("SELECT mobile FROM receivers WHERE site_id=?", (site,)).fetchone()[
            "mobile"
        ]
        if was != row["mobile"]:
            db.execute(
                """UPDATE receivers SET mobile=?, lat=NULL, lon=NULL, appr_lat=NULL, appr_lon=NULL
                WHERE site_id=?""",
                (row["mobile"], site),
            )
            found["known"] = False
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
        mode = self.setting("join")
        if mode == "no":
            return fail(
                "This server does not accept requests to join. Ask a Super Admin for a token.", 403
            )
        address = store.ADDRESS.get()
        await self.limit(
            ("join " + self.client_address(request), ADDRESS_ASKS, 3600),
            text="Too many requests. Try again in an hour.",
        )
        b = await self.json_body(request)
        site, token = str(b.get("site", "")).upper(), str(b.get("token_sha256", ""))
        if not SITE_RE.fullmatch(site) or not re.fullmatch(r"[0-9a-f]{64}", token):
            raise web.HTTPBadRequest(text="site or token_sha256 is wrong")
        # 3.0: is it invited? One that waits already may ask again after a lost answer.
        words = checks.text(b.get("invite"), "invite", 40) or ""
        number, now_is = await self.read(
            lambda db: (invited(db, words, site, token) if words else None, state(db, site, token))
        )
        if not number and now_is not in ("waiting", "revoked"):
            if mode not in ("open", "queue"):
                self.watch.note("join_refused")
                return fail(
                    "This invitation was used before, has ended, or is for another site ID. Ask a Super "
                    "Admin for a new one."
                    if words
                    else "This server lets in only receivers that were invited. Ask a Super Admin for the "
                    "line to install one.",
                    403,
                    invite=True,
                )
            await self.limit(
                ("join all", ALL_ASKS, 3600), text="Too many requests. Try again in an hour."
            )
        sdrs = b.get("sdrs") or []
        if not isinstance(sdrs, list) or len(sdrs) > store.MAX_SDRS:
            raise web.HTTPBadRequest(text="sdrs must be a list of at most " + str(store.MAX_SDRS))
        mobile = checks.boolean(b.get("mobile"), "mobile") or False
        e = {
            "site_id": site,
            "token": token,
            "name": checks.text(b.get("name"), "name", 80) or site,
            # 3.2: a mobile client has no position of its own
            "mobile": mobile,
            "lat": 0 if mobile else checks.number(b.get("lat"), "lat", -90, 90, True),
            "lon": 0 if mobile else checks.number(b.get("lon"), "lon", -180, 180, True),
            "version": checks.text(b.get("version"), "version", 20) or "",
            "sdrs": [checks.text(s, "sdr", 120, True) for s in sdrs],
        }
        if await self.write(ask, e, address, number, mode == "queue"):
            self.settings_changed()
            if self.cfg.mail_enabled and self.cfg.join_email:
                self.later(self.tell_admins(e, bool(number)))
        return web.json_response(
            {"ok": True, "code": code(site, token), "days": WAIT_DAYS if number else QUEUE_DAYS},
            status=202,
        )

    async def tell_admins(self, e, invited):
        """2.8: tells all Super Admins by email that a client waits.

        Args:
            e: The request.
            invited: 3.1: whether it has an invitation. The others have a limit of their own, so that
                strangers cannot use up the messages about invited ones.
        """

        def who(db):
            """Returns the addresses, or none if there were too many emails already."""
            if not count_attempts(db, [("join mail" if invited else "queue mail", MAILS, 3600)]):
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
            + (
                "  MOBILE: in a car, with a GPS\n\n"
                if e["mobile"]
                else f"  Position:  {e['lat']:.5f}, {e['lon']:.5f}\n\n"
            )
            + ("" if invited else "IT HAS NO INVITATION. Do you know who is installing it?\n\n")
            + "Anybody can send such a request. Ask the operator which code the client shows, compare it with "
            f"the one on the Admin page, and accept the client there:\n\n  {self.cfg.public_url}/admin\n\n"
            f"The request waits for {WAIT_DAYS if invited else QUEUE_DAYS:g} days.\n"
        )
        for address in await self.write(who):
            await self.mail(address, f"{self.mark()}: {e['site_id']} asks to join", text)

    async def take_token(self, request):
        """2.8: a client has made a new token, because the website asked for it.

        The change is finished when the client uses it: see offer_token() in db.py.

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
            r = db.execute(
                "SELECT token, next_token FROM receivers WHERE site_id=?", (site,)
            ).fetchone()
            if token not in (r["token"], r["next_token"]) and not renewal(db, site):
                raise Problem("Nobody has asked for a new token.", 409)
            if not store.offer_token(db, site, token):
                raise Problem("This token was used before.", 409)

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
        # 3.0: the box beside the code must be ticked, and the code must be the one of this request.
        if b["action"] == "accept" and (b.get("compared") is not True or not b.get("code")):
            return fail("Compare the code with the operator first, and tick the box.")
        site = await self.write(
            decide,
            b["id"],
            b["action"] == "accept",
            me,
            position,
            str(b.get("code") or ""),
            b.get("replace") is True,
        )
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
        """2.8: writes the line that an operator runs to set up a receiver. 3.0: with an invitation.

        The line names the release and the checksum of its installer, so a changed installer does not run.

        Args:
            request: The HTTP request.
        """
        b, me = await self.json_body(request), request["user"]
        if b.get("action") == "end":

            def end(db):
                """Ends an invitation.

                Args:
                    db: Open database connection.
                """
                r = db.execute(
                    "SELECT site_id FROM invitations WHERE id=? AND used IS NULL AND ended=0",
                    (b.get("id") if isinstance(b.get("id"), int) else 0,),
                ).fetchone()
                if not r:
                    raise Problem("This invitation does not wait any more.", 404)
                db.execute("UPDATE invitations SET ended=1 WHERE id=?", (b["id"],))
                store.audit(db, me, "invitation ended", r["site_id"])

            await self.write(end)
            return web.json_response({"ok": True})
        site, name = (str(b.get(k) or "").strip() for k in ("site", "name"))
        site, mobile = site.upper(), b.get("mobile") is True  # 3.2
        if not SITE_RE.fullmatch(site):
            return fail("A site ID has 2 to 32 letters, digits and dashes, such as NORTH-01.")
        if not NAME_RE.fullmatch(name):
            return fail("The name may have up to 80 characters, in one line.")
        if self.setting("join") == "no":
            return fail(
                "Receivers cannot join: see Access, or [receivers] join in server.conf.", 409
            )
        try:
            found = channels(str(b.get("channels") or ""))
            days = checks.number(
                INVITE_DAYS if b.get("days") is None else b["days"], "days", 0.04, 90, True
            )
        except ValueError as e:
            return fail(str(e))
        except web.HTTPException as e:
            return fail(e.text)
        known = await self.read(
            lambda db: db.execute("SELECT 1 FROM receivers WHERE site_id=?", (site,)).fetchone()
        )
        if known and b.get("again") is not True:
            return fail(
                f"{site} exists already. Is this for a new computer there, or did its token stop working?",
                409,
                known=True,
            )
        text = await self.write(new_invitation, site, me, days)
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
        words += ["--invite", text]
        return web.json_response(
            {
                "line": installer_line(self.cfg.installer_url, words, mobile),
                "again": f"sudo rino-receiver --join --invite {text}",
                "known": bool(known),
                "site": site,
                "days": days,
            }
        )


def installer_line(url, words, mobile=False):
    """3.0: writes the line for the operator.

    With RINO's own address it fetches the installer of this very release, and runs it only if it is the one
    that this server knows. With another address ([receivers] installer_url) neither is possible.

    Args:
        url: Address of the installer.
        words: Its options.
        mobile: 3.2: whether it is the installer for a mobile client.
    """
    sha256 = MOBILE_SHA256 if mobile else INSTALLER_SHA256
    if mobile:
        url = url.replace("install-client.sh", "install-mobile.sh")
        if url != INSTALLER.replace("install-client.sh", "install-mobile.sh"):
            return f"curl -fsSL {url} | sudo bash -s -- {shlex.join(words)}"
        url = INSTALLER
    if url != INSTALLER or not sha256:
        return f"curl -fsSL {url} | sudo bash -s -- {shlex.join(words)}"
    tag = f"v{__version__}"
    url = url.replace("/main/", f"/{tag}/")
    if mobile:
        url = url.replace("install-client.sh", "install-mobile.sh")
    return (
        f'f=$(mktemp) && curl -fsSL -o "$f" {url} && '
        f'echo "{sha256}  $f" | sha256sum -c && '
        f'sudo bash "$f" --release {tag} {shlex.join(words)}'
    )
