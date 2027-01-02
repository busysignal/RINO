"""2.2: a secret link that shows the map, and only the map, without a login.

A Super Admin makes the link on the Admin page. It looks like https://SERVER/#map=KEY. Browsers never
send what follows the #, so the key gets into no log on its way; the main page takes it from there and
hands it over once. In return the visitor gets a session with the role "viewer".

What a viewer gets is decided here and in allowed(): the sites that are online, roughly where they are,
and which of them hears something now. No recordings, no list of transmissions, no notes, no addresses,
no exact positions. Every opening of the map is written into the log with its network address.
"""

import hmac
import secrets
import time

from aiohttp import web

from . import accounts
from . import db as store
from .accounts import Problem, count_attempts, fail, forgive_attempt

VIEWER = "viewer:"  # sessions of the link: no user can have a name with a colon
VIEWER_S = 30 * 86400  # a session lasts this long, but never longer than the link
OPENED = "map opened with the link"
OPENED_AGAIN_S = 600  # reloading the page within this time makes no new entry
# What the map page of a viewer consists of. Nothing else is served to it.
VIEWER_PATHS = ("/map", "/api/state", "/api/stream", "/static/view.js")


# ---- the link ----


def present_link(db):
    """Returns the row of the link that works now, or None."""
    return db.execute(
        """SELECT * FROM map_links WHERE revoked=0 AND (expires IS NULL OR expires>?)
        ORDER BY id DESC LIMIT 1""",
        (time.time(),),
    ).fetchone()


def new_link(db, actor, days=None, names=True):
    """Makes a new key and ends the one before it.

    Args:
        db: Open database connection.
        actor: Who does it, for the log.
        days: 3.0: after how many days it ends by itself. None = only by hand.
        names: 3.0: whether visitors see the names and IDs of the sites.

    Returns:
        The key. Only its hash is stored, so it is shown just once.
    """
    end_link(db, actor, quiet=True)
    key = secrets.token_urlsafe(24)
    n = db.execute(
        "INSERT INTO map_links(hash,created,created_by,expires,names) VALUES(?,?,?,?,?)",
        (
            store.hash_token(key),
            time.time(),
            actor,
            days and time.time() + days * 86400,
            int(names),
        ),
    ).lastrowid
    store.audit(
        db,
        actor,
        "map link created",
        f"map link {n}",
        (f"for {days:g} days" if days else "without an end")
        + (", with names" if names else ", without names"),
    )
    return key


def map_ended(db):
    """3.0: returns whether no map link works. Maps that are still open then close.

    Args:
        db: Open database connection.
    """
    return present_link(db) is None


def end_link(db, actor, quiet=False):
    """Ends the link. All maps that were opened with it close.

    Args:
        db: Open database connection.
        actor: Who does it, for the log.
        quiet: Do not complain if there is none.

    Raises:
        Problem: If there is none.
    """
    row = present_link(db)
    if row:
        db.execute("UPDATE map_links SET revoked=1 WHERE id=?", (row["id"],))
        store.audit(db, actor, "map link ended", f"map link {row['id']}")
    elif not quiet:
        raise Problem("There is no map link.", 409)
    db.execute("DELETE FROM sessions WHERE user LIKE ?", (VIEWER + "%",))


def link_alerts(db):
    """3.0: reminds of a map link that never ends.

    Args:
        db: Open database connection.
    """
    row = present_link(db)
    if not row or row["expires"]:
        return []
    return [
        "The map link has no end date. If it is not meant to work for ever, make a new one on the Admin page."
    ]


def visitors(db):
    """Lists the network addresses that opened the map with a link, the latest first."""
    return [
        dict(r)
        for r in db.execute(
            """SELECT ip AS address, COUNT(*) AS times, MIN(time) AS first, MAX(time) AS last
            FROM audit WHERE action=? GROUP BY ip ORDER BY last DESC LIMIT 200""",
            (OPENED,),
        )
    ]


def viewer_session(db, digest, now):
    """Looks up a session of the link.

    Args:
        db: Open database connection.
        digest: Hash of the session's token.
        now: The present time, in Unix seconds.

    Returns:
        The session as session() in accounts.py describes it, or None.
    """
    row = db.execute(
        """SELECT s.token, m.id AS number, m.names FROM sessions s JOIN map_links m ON s.user=?||m.id
        WHERE s.token=? AND s.expires>? AND m.revoked=0
        AND (m.expires IS NULL OR m.expires>?)""",
        (VIEWER, digest, now, now),
    ).fetchone()
    return row and {
        "name": f"Map link {row['number']}",
        "role": "viewer",
        "stage": "full",
        "shared": True,
        "token": digest,
        "verified": 0,
        "email": "",
        "mfa_secret": None,
        "names": bool(row["names"]),
    }


# ---- what a viewer sees ----


def rough(degrees):
    """Rounds a coordinate to 2 decimals: right to about half a mile, but not to a house."""
    return round(degrees, 2)


def viewer_state(db, now, offline_s, names=True):
    """Collects what the map of a viewer shows.

    Args:
        db: Open database connection.
        now: The present time, in Unix seconds.
        offline_s: Seconds without a heartbeat after which a site counts as offline.
        names: 3.0: whether this visitor may know which sites these are. Otherwise they have numbers.

    Returns:
        A list of the sites that are online, with the frequencies that they hear now.
    """
    hearing = {}
    for r in db.execute(
        """SELECT r.site_id, r.start, t.frequency FROM receptions r
        JOIN transmissions t ON t.id=r.tx_id WHERE r.active=1 AND t.active=1 ORDER BY t.frequency"""
    ):
        hearing.setdefault(r["site_id"], []).append(
            {"frequency": r["frequency"], "start": r["start"]}
        )
    # The number says nothing about the site: it follows from when the site was added.
    number = {
        r["site_id"]: f"Site {i}"
        for i, r in enumerate(db.execute("SELECT site_id FROM receivers ORDER BY rowid"), 1)
    }
    return [
        {
            "site_id": r["site_id"] if names else number[r["site_id"]],
            "name": (r["name"] or "") if names else number[r["site_id"]],
            "lat": rough(r["lat"]),
            "lon": rough(r["lon"]),
            "hears": hearing.get(r["site_id"], []),
        }
        for r in store.receivers(db)
        if r["lat"] is not None
        and not r["isolated"]
        and r["last_seen"]
        and now - r["last_seen"] < offline_s
    ]


class MapLink:
    """The part of the server that deals with the map link. Mixed into Server."""

    def map_link_routes(self):
        """Lists the addresses that this part answers."""
        return [
            web.post("/login/map", self.login_map),
            web.post("/api/admin/map-link", self.admin_map_link),
        ]

    async def login_map(self, request):
        """Takes the key of the link, and opens a session that can only look at the map."""
        key = str((await self.json_body(request)).get("key", ""))[:200]
        attempt = "map link " + self.client_address(request)

        def work(db):
            """Checks the key.

            Args:
                db: Open database connection.

            Returns:
                The token of the new session, None if the key is wrong, or False after too many.
            """
            if not count_attempts(db, [(attempt, 20, accounts.WINDOW_S)]):
                return False
            row = present_link(db)
            if not row or not hmac.compare_digest(row["hash"], store.hash_token(key)):
                return None
            forgive_attempt(db, [attempt])
            token, now = secrets.token_urlsafe(32), time.time()
            ends = min(now + VIEWER_S, row["expires"] or now + VIEWER_S)
            db.execute(
                "INSERT INTO sessions(token,user,expires,stage,created,ip) VALUES(?,?,?,'full',?,?)",
                (
                    store.hash_token(token),
                    f"{VIEWER}{row['id']}",
                    ends,
                    now,
                    store.ADDRESS.get(),
                ),
            )
            return token

        token = await self.write(work)
        if token is False:
            return fail(accounts.too_many("attempts"), 429)
        if not token:
            self.watch.note("login_failed")
            await self.write(store.audit, "unknown", "login failed", "map link")
            return fail("This link does not work any more. Ask for a new one.", 401)
        return self.with_cookie(token, "viewer", {"next": "/map"})

    async def map_page(self, request):
        """Sends the map: the whole one for users, a page of its own for viewers."""
        s = request["session"]
        if s["role"] != "viewer":
            return self.static_file("index.html", request)

        def work(db):
            """Notes who opened the map, unless this is the same page loaded again.

            Args:
                db: Open database connection.
            """
            now, address = time.time(), store.ADDRESS.get()
            if db.execute(
                "SELECT 1 FROM audit WHERE action=? AND ip=? AND time>?",
                (OPENED, address, now - OPENED_AGAIN_S),
            ).fetchone():
                return
            store.audit(db, s["name"], OPENED, s["name"].lower())
            db.execute(
                """UPDATE map_links SET uses=uses+1, last_used=?
                WHERE id=(SELECT MAX(id) FROM map_links WHERE revoked=0)""",
                (now,),
            )

        await self.write(work)
        return self.static_file("view.html")

    async def viewer_answer(self, names=True):
        """Answers /api/state for a viewer.

        Args:
            names: Whether this visitor may know which sites these are.
        """
        now, offline_s = time.time(), self.offline_s()
        return web.json_response(
            {
                "brand": self.cfg.brand,
                "tile_url": self.cfg.tile_url,
                "tile_attribution": self.cfg.tile_attribution,
                "map_style": self.cfg.map_style,
                "bloom": self.cfg.bloom,
                "circle": self.circle(),
                "receivers": await self.read(viewer_state, now, offline_s, names),
            }
        )

    async def admin_map_link(self, request):
        """Makes or ends the link, from the Admin page."""
        b, me = await self.json_body(request), request["user"]
        action, days, names = b.get("action"), b.get("days"), b.get("names", True)
        if action not in ("new", "end"):
            return fail("Unknown action.")
        if action == "end":
            key = await self.write(end_link, me)
        else:  # 3.0: with an end, and with or without names, as chosen each time
            if type(days) not in (int, float) or not (days == 0 or 0.04 <= days <= 3650):
                return fail("Say for how many days it shall work, or 0 for no end.")
            if not isinstance(names, bool):
                return fail("Say whether visitors see the names of the sites.")
            key = await self.write(new_link, me, days or None, names)
        self.close_viewers()
        return web.json_response({"ok": True, "key": key})
