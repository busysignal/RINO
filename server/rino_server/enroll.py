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
import json
import re
import time

from aiohttp import web

from . import checks
from . import db as store
from .accounts import Problem, fail

WAIT_DAYS, MOST_WAITING = 7, 50
ADDRESS_ASKS, ALL_ASKS = 20, 200  # requests in an hour, from one address and from all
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


def ask(db, e, address):
    """Notes a request.

    A new one of the same site from the same address takes the place of the one before.
    """
    db.execute(
        "UPDATE enrollments SET state='replaced' WHERE state='waiting' AND site_id=? AND address=? AND token<>?",
        (e["site_id"], address, e["token"]),
    )
    if db.execute("SELECT 1 FROM enrollments WHERE token=?", (e["token"],)).fetchone():
        return  # the installer asks again after a lost answer
    if len(waiting(db)) >= MOST_WAITING:
        raise Problem(
            "Too many clients are waiting. A Super Admin must accept or refuse some first.", 429
        )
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


def decide(db, number, accept, actor):
    """Accepts or refuses. Returns the site ID."""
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
        if not found["known"]:
            store.add_receiver(db, site, actor, (row["lat"], row["lon"]), row["name"])
        # A known site keeps its approved position: a different one has to be approved as always.
        store.set_receiver_token(db, site, actor, row["token"])
    return site


class Enroll:
    """Mixed into Server."""

    def enroll_routes(self):
        """Lists the addresses that this part answers."""
        return [
            web.post("/api/v1/enroll", self.enroll),
            web.get("/api/v1/hello", self.hello),
            web.post("/api/admin/enrollment", self.admin_enrollment),
            web.post("/api/admin/token", self.admin_token),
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
        await self.write(ask, e, address)
        self.settings_changed()
        return web.json_response(
            {"ok": True, "code": code(site, token), "days": WAIT_DAYS}, status=202
        )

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
        site = await self.write(decide, b["id"], b["action"] == "accept", me)
        await self.publish_receivers()
        return web.json_response({"ok": True, "site": site})

    async def admin_token(self, request):
        """A token made on the website, for a new site or a known one.

        It is shown once and never stored.
        """
        b, me = await self.json_body(request), request["user"]
        site = str(b.get("site", "")).strip().upper()
        if not SITE_RE.fullmatch(site):
            return fail("A site ID has 2 to 32 letters, digits and dashes, such as NORTH-01.")
        try:
            overlap = checks.number(b.get("overlap_hours"), "overlap", 0, 168) or 0
            days = checks.number(b.get("days"), "days", 1, 3650)
        except web.HTTPException:
            return fail(
                "The old token can go on working for 0 to 168 hours, and the new one can last 1 to 3650 days."
            )

        def work(db):
            """Adds the site if it is new, and makes its token.

            Args:
                db: Open database connection.

            Returns:
                (whether the site is new, the token).
            """
            new = not db.execute("SELECT 1 FROM receivers WHERE site_id=?", (site,)).fetchone()
            if new and b.get("known"):
                raise Problem(f"There is no receiver {site}.", 404)
            if not new and not b.get("known"):
                raise Problem(
                    f"{site} exists already. To give it a new token, use the button in its row.",
                    409,
                )
            if new:
                store.add_receiver(db, site, me)
            return new, store.new_receiver_token(
                db, site, me, overlap * 3600, days and time.time() + days * 86400
            )

        new, token = await self.write(work)
        await self.publish_receivers()
        return web.json_response(
            {"site": site, "new": new, "token": token, "url": self.cfg.public_url}
        )
