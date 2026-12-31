"""3.2: trails of mobile receivers: where a car drove, in points of time and place.

A mobile client keeps its trail for itself. It sends it only after somebody pressed a button: a Super Admin on the
Devices page, or whoever knows the password of the client's own status page. The trail is never shown on the map.
Super Admins and Super Users can download it, and each download is in the log.

A trail comes as one file for each day (UTC), with one line for each point:

    unix time,latitude,longitude,speed in km/h or nothing
"""

import asyncio
import contextlib
import hashlib
import os
import re
import tempfile
import time
from datetime import datetime, timezone

from aiohttp import web

from . import checks
from . import db as store
from .accounts import Problem
from .storage import Full

KEEP_DAYS = 30  # how long the server keeps a trail
DAY_BYTES = 10_000_000  # largest file for one day
DAY_RE = re.compile(r"20\d\d-[01]\d-[0-3]\d")
LINE_RE = re.compile(
    rb"(\d{9,11}(?:\.\d)?),(-?\d{1,2}\.\d{1,7}),(-?\d{1,3}\.\d{1,7}),(\d{1,4}(?:\.\d)?)?"
)


def points(body):
    """Reads a trail strictly.

    Args:
        body: The file.

    Returns:
        [(time, latitude, longitude, speed or None), ...]

    Raises:
        HTTPBadRequest: If any line is something else.
    """
    out = []
    for line in body.splitlines():
        m = LINE_RE.fullmatch(line)
        if not m or abs(float(m[2])) > 90 or abs(float(m[3])) > 180:
            raise checks.bad(f"line {len(out) + 1} is not a point of a trail")
        out.append((float(m[1]), float(m[2]), float(m[3]), float(m[4]) if m[4] else None))
    return out


def gpx(site, day, found):
    """Writes a trail as GPX, which map programs can open.

    Args:
        site: Site ID. It has only letters, digits and dashes.
        day: The day.
        found: From points().

    Returns:
        The file.
    """

    def when(t):
        """Writes a time as GPX wants it.

        Args:
            t: Unix seconds.
        """
        return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-5] + "Z"

    out = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<gpx version="1.1" creator="RINO" xmlns="http://www.topografix.com/GPX/1/1">',
        f"<trk><name>{site} {day}</name><trkseg>",
    ]
    last = None
    for t, lat, lon, _ in found:
        if last and t - last > 300:  # it stood still, or had no GPS: a new piece
            out.append("</trkseg><trkseg>")
        out.append(f'<trkpt lat="{lat:.6f}" lon="{lon:.6f}"><time>{when(t)}</time></trkpt>')
        last = t
    return "\n".join([*out, "</trkseg></trk></gpx>", ""]).encode()


def listing(db, site):
    """Lists the trails of a receiver, newest first.

    Args:
        db: Open database connection.
        site: Site ID.
    """
    return [
        dict(r)
        for r in db.execute(
            "SELECT day, came, points, bytes FROM trails WHERE site_id=? ORDER BY day DESC",
            (site,),
        )
    ]


class Trails:
    """The part of the server that deals with trails. Mixed into Server."""

    def trail_routes(self):
        """Lists the addresses that this part answers."""
        return [
            web.post("/api/v1/trail", self.trail_days),
            web.put("/api/v1/trail/{day}", self.trail_upload),
            web.post("/api/admin/device/{site}/trail", self.trail_ask),
            web.get("/api/device/{site}/trail/{day}", self.trail_download),
        ]

    def trail_path(self, site, day):
        """Returns where the file of a day lies.

        Args:
            site: Site ID, checked.
            day: The day, checked.
        """
        return os.path.join(self.cfg.data_dir, "trails", site, f"{day}.csv")

    async def trail_ask(self, request):
        """A Super Admin asks a mobile receiver for its trail. It sends it with its next check-ins.

        Args:
            request: The HTTP request.
        """
        site, me = request.match_info["site"], request["user"]

        def work(db):
            """Notes it.

            Args:
                db: Open database connection.
            """
            r = db.execute("SELECT mobile FROM receivers WHERE site_id=?", (site,)).fetchone()
            if not r or not r["mobile"]:
                raise Problem("There is no such mobile receiver.", 404)
            db.execute("UPDATE receivers SET trail_wanted=? WHERE site_id=?", (time.time(), site))
            store.audit(db, me, "trail requested", site)

        await self.write(work)
        return web.json_response({"ok": True})

    async def trail_days(self, request):
        """A mobile receiver says which days it has. Answers which of them it shall send.

        Args:
            request: The HTTP request.
        """
        site, days = request["site"], (await self.json_body(request)).get("days")
        if (
            not isinstance(days, dict)
            or len(days) > 400
            or not all(DAY_RE.fullmatch(d) for d in days)
            or not all(
                isinstance(h, str) and re.fullmatch(r"[0-9a-f]{64}", h) for h in days.values()
            )
        ):
            raise checks.bad("days must name days with the SHA-256 of each")
        first = datetime.fromtimestamp(time.time() - KEEP_DAYS * 86400, timezone.utc).strftime(
            "%Y-%m-%d"
        )

        def work(db):
            """Compares them with those that are here.

            Args:
                db: Open database connection.
            """
            self.still_allowed(db, request)
            self.only_mobile(db, site)
            have = {
                r["day"]: r["sha256"]
                for r in db.execute("SELECT day, sha256 FROM trails WHERE site_id=?", (site,))
            }
            want = [d for d, h in sorted(days.items()) if d >= first and have.get(d) != h]
            if not want:  # all of it is here
                db.execute("UPDATE receivers SET trail_wanted=NULL WHERE site_id=?", (site,))
            return want

        return web.json_response({"want": await self.write(work)})

    @staticmethod
    def only_mobile(db, site):
        """Refuses trails of fixed receivers.

        Args:
            db: Open database connection.
            site: Site ID.
        """
        r = db.execute("SELECT mobile FROM receivers WHERE site_id=?", (site,)).fetchone()
        if not r or not r["mobile"]:
            raise web.HTTPConflict(text="this receiver was accepted as a fixed one")

    async def trail_upload(self, request):
        """Takes the trail of one day. The same day can come again later, when it has grown.

        Args:
            request: The HTTP request.
        """
        site, day = request["site"], request.match_info["day"]
        if not DAY_RE.fullmatch(day):
            raise checks.bad("no such day")
        await self.read(self.only_mobile, site)
        body = await self.whole_body(request, DAY_BYTES)
        digest = hashlib.sha256(body).hexdigest()
        if request.headers.get("X-SHA256") != digest:
            raise web.HTTPUnprocessableEntity(text="the upload was damaged, please retry")
        found = await self.media(points, body)
        path = self.trail_path(site, day)

        def save():
            """Writes the file under another name.

            Returns:
                Its path.
            """
            os.makedirs(os.path.dirname(path), mode=0o750, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".trail-")
            with os.fdopen(fd, "wb") as fh:
                fh.write(body)
                fh.flush()
                os.fsync(fh.fileno())
            return tmp

        def note(db):
            """Notes it, if the receiver may still send something, and the new file is no shorter.

            Args:
                db: Open database connection.
            """
            self.still_allowed(db, request)
            self.only_mobile(db, site)
            old = db.execute(
                "SELECT points FROM trails WHERE site_id=? AND day=?", (site, day)
            ).fetchone()
            if old and old["points"] > len(found):
                raise web.HTTPConflict(text="a longer trail of this day is stored already")
            db.execute(
                "INSERT OR REPLACE INTO trails(site_id,day,came,points,bytes,sha256) VALUES(?,?,?,?,?,?)",
                (site, day, time.time(), len(found), len(body), digest),
            )
            store.audit(db, "receiver", "trail received", site, f"{day}, {len(found)} points")

        try:
            self.storage.stage(site, len(body))
        except Full as e:
            raise self.no_room(site, e) from None
        tmp = None
        try:
            tmp = await asyncio.get_running_loop().run_in_executor(None, save)
            await self.write(note)
            os.replace(tmp, path)
            tmp = None
        finally:
            self.storage.release(site, len(body))
            if tmp:
                with contextlib.suppress(OSError):
                    os.remove(tmp)
        return web.json_response({"ok": True})

    async def trail_download(self, request):
        """Sends the trail of one day, as GPX or CSV, and notes in the log who took it.

        Args:
            request: The HTTP request.
        """
        site, day = request.match_info["site"], request.match_info["day"]
        form = request.query.get("format", "gpx")
        row = DAY_RE.fullmatch(day) and await self.read(
            lambda db: db.execute(
                "SELECT 1 FROM trails WHERE site_id=? AND day=?", (site, day)
            ).fetchone()
        )
        if not row or form not in ("gpx", "csv"):
            raise web.HTTPNotFound(text="there is no such trail")

        def load():
            """Reads the file, and turns it into the wanted form."""
            with open(self.trail_path(site, day), "rb") as fh:
                body = fh.read()
            if form == "gpx":
                return gpx(site, day, points(body))
            return b"unix_time,latitude,longitude,speed_kmh\n" + body

        try:
            body = await self.media(load)
        except OSError:
            raise web.HTTPNotFound(text="the file is missing") from None
        await self.write(store.audit, request["user"], "trail downloaded", site, f"{day}, {form}")
        return web.Response(
            body=body,
            content_type="application/gpx+xml" if form == "gpx" else "text/csv",
            headers={"Content-Disposition": f'attachment; filename="{site}_{day}.{form}"'},
        )

    def old_trails(self, db):
        """Forgets trails that are too old, or whose receiver was removed. Called once an hour.

        Args:
            db: Open database connection.

        Returns:
            The files to delete.
        """
        gone = db.execute(
            """SELECT site_id, day FROM trails WHERE came<? OR
            site_id NOT IN (SELECT site_id FROM receivers)""",
            (time.time() - KEEP_DAYS * 86400,),
        ).fetchall()
        for r in gone:
            db.execute("DELETE FROM trails WHERE site_id=? AND day=?", (r["site_id"], r["day"]))
        return [self.trail_path(r["site_id"], r["day"]) for r in gone]

    @staticmethod
    def remove_trails(paths):
        """Deletes files of trails.

        Args:
            paths: From old_trails().
        """
        for p in paths:
            with contextlib.suppress(FileNotFoundError):
                os.remove(p)
