"""The web server: receiver API, website, and live updates."""

import asyncio
import contextlib
import contextvars
import hashlib
import json
import logging
import os
import re
import sqlite3
import ssl
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

from aiohttp import web

from . import __version__, checks, devices, enroll
from . import db as store
from .accounts import Accounts, Problem, extra_pages, fail, page_file
from .analysis import Analysis
from .audio import iq_to_wav
from .devices import Devices
from .enroll import Enroll
from .health import Health
from .status import Status
from .locate import estimate
from .maplink import VIEWER, MapLink, map_ended
from .trails import Trails
from .watch import Watch
from .storage import DATA, ID_RE, KEYUP, META, Full, Storage, tar_parts

log = logging.getLogger("server")
STATIC = os.path.join(os.path.dirname(__file__), "static")
STALE_S = 20
WRITE_QUEUE = 300  # database changes waiting; more than this means trouble
READ_QUEUE = 300  # 3.0: reads that may wait, for pages
DOOR_QUEUE = 100  # and for signing in receivers
BEARER = re.compile(r"Bearer ([A-Za-z0-9._~+/=-]{1,200})", re.IGNORECASE)
MEDIA_QUEUE = 4  # audio, estimates and downloads that may wait for a free place
MAX_AUDIO_BYTES = 80e6  # about 14 minutes of IQ
STREAMS, STREAMS_PER_ADDRESS = 300, 30
UPLOADS_PER_SITE = 3
UPLOADS_ALL = 16  # 3.0: of all sites together
UPLOAD_IDLE_S = 60  # an upload from which nothing comes for this long is ended
UPLOAD_RATE = 8000  # bytes in a second that an upload must reach in the end


OTHER = "a different recording is stored already. The original was kept"
META_BYTES = 65536  # largest description


class Busy(web.HTTPServiceUnavailable):
    """The server has too much to do. The client tries again in 5 seconds."""

    def __init__(self, what):
        super().__init__(text=what, headers={"Retry-After": "5"})


# What clients may send without a token. Everything else under /api/v1/ needs one.
OPEN_API = ("/api/v1/enroll",)


def sees_mobile(session):
    """3.2: may this visitor know of mobile receivers? Only Super Admins and Super Users.

    Args:
        session: From session(), or None.
    """
    return bool(
        session
        and session["stage"] == "full"
        and session["role"] in ("admin", "superuser")
        and not session.get("shared")
    )


def for_the_map(db, mobile=False):
    """2.6: the sites as every user may see them. What concerns the analysis is left out.

    Args:
        db: Open database connection.
        mobile: 3.2: whether to list mobile receivers, too.
    """
    hidden = ("analysis_waiting", "cellular", "upload_today", "upload_limit")
    return [
        {
            **{k: v for k, v in r.items() if k != "isolated" and (k != "mobile" or r["mobile"])},
            "health": {k: v for k, v in (r["health"] or {}).items() if k not in hidden},
        }
        for r in store.receivers(db)
        if mobile or not r["mobile"]
    ]


class Server(Accounts, Devices, Health, Enroll, Status, MapLink, Analysis, Trails):
    """The whole website and the API for clients.

    One thread writes to the database, three read, and slow work such as hashing has threads of
    its own. The other parts of the website are in the classes it is made of.
    """

    def __init__(self, cfg):
        self.cfg = cfg
        self.db = store.connect(cfg.db_path)  # for starting up only
        self.storage = Storage(cfg)
        self.storage_found = self.storage.reconcile(self.db)
        # One thread owns all writing, others read. None of this happens on the event loop, so a
        # slow disk or a locked database never stops the other requests.
        self.writer = ThreadPoolExecutor(1, "db-write")
        self.readers = ThreadPoolExecutor(3, "db-read")
        self.waiting, self.local = 0, threading.local()
        # 3.0: receivers have a thread of their own for signing in. Other reads can wait in a line.
        self.door_pool = ThreadPoolExecutor(1, "door")
        self.at_the_door = self.reading = 0
        self.watch = Watch()
        self.watch.load(self.db)
        self.mailed_at = 0.0  # when alerts were last sent by email
        # Separate places for passwords and for media: playing recordings cannot block logins.
        self.auth_pool = ThreadPoolExecutor(2, "auth")
        self.media_pool = ThreadPoolExecutor(2, "media")
        self.media_waiting = 0
        self.downloads = asyncio.Semaphore(4)
        self.uploading = {}
        self.receiving = set()  # 3.0: (recording, kind) that are being received now
        self.listeners = {}  # queue of each open map -> (address, session, whether a viewer)
        self.tasks = set()  # emails on their way
        self.areas = {}  # finished location estimates, by their readings
        self.metrics = {
            "started": time.time(),
            "loop_delay_max_ms": 0.0,
            "db_write_max_ms": 0.0,
            "errors": 0,
            "refused_busy": 0,
            "conflicts": 0,
            "uploads_too_slow": 0,
        }
        self.strangers = {}  # addresses that tried a wrong receiver token, and when
        self.load_settings(self.db)
        self.log_state, self.log_checked = store.verify_log(self.db), 0.0
        store.audit(
            self.db,
            "server",
            "server started",
            "server",
            f"version {__version__}"
            + (", lab mode without required authenticator apps" if cfg.lab_without_app else ""),
        )

    # ---- database access --------------------------------------------------

    def _connection(self, read_only):
        """Returns the database connection of this thread.

        Args:
            read_only: Whether it is one of the reading threads.
        """
        if not hasattr(self.local, "db"):
            self.local.db = store.connect(self.cfg.db_path, read_only=read_only)
        return self.local.db

    def _write(self, work, *args):
        """Runs work in one transaction. Runs in the writing thread.

        Args:
            work: Function that gets the connection first.
            args: Arguments passed on.

        Returns:
            What it returned.
        """
        db, began = self._connection(False), time.monotonic()
        db.execute("BEGIN IMMEDIATE")
        try:
            result = work(db, *args)
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise
        self.metrics["db_write_max_ms"] = max(
            self.metrics["db_write_max_ms"], (time.monotonic() - began) * 1000
        )
        return result

    async def write(self, work, *args):
        """Runs work(db, ...) as one transaction: all of it happens, or nothing."""
        if self.waiting >= WRITE_QUEUE:
            self.metrics["refused_busy"] += 1
            raise Busy("the database is busy, try again")
        self.waiting += 1
        try:
            return await asyncio.get_running_loop().run_in_executor(
                self.writer, contextvars.copy_context().run, self._write, work, *args
            )
        except sqlite3.OperationalError as e:
            log.error("database: %s", e)
            raise Busy("the database is busy, try again") from None
        finally:
            self.waiting -= 1

    async def read(self, work, *args):
        """Runs work(db, ...) in a reading thread.

        Args:
            work: Function that gets the connection first.
            args: Arguments passed on.

        Returns:
            What it returned.
        """
        if self.reading >= READ_QUEUE:
            self.metrics["refused_busy"] += 1
            raise Busy("the server has too much to do, try again")
        self.reading += 1
        try:
            return await asyncio.get_running_loop().run_in_executor(
                self.readers, lambda: work(self._connection(True), *args)
            )
        finally:
            self.reading -= 1

    async def media(self, work, *args):
        """Runs an expensive job. Refuses it at once when too many are waiting already."""
        if self.media_waiting >= MEDIA_QUEUE + 2:
            self.metrics["refused_busy"] += 1
            raise Busy("too many recordings are being prepared, try again in a moment")
        self.media_waiting += 1
        try:
            return await asyncio.get_running_loop().run_in_executor(self.media_pool, work, *args)
        finally:
            self.media_waiting -= 1

    # ---- plumbing ---------------------------------------------------------

    def app(self):
        """Puts the web application together: addresses, headers, start and end.

        Returns:
            The aiohttp application.
        """
        app = web.Application(middlewares=[self.tidy, self.guard], client_max_size=256 * 1024)
        app.add_routes(
            [
                web.get("/healthz", self.healthz),
                web.post("/api/v1/heartbeat", self.heartbeat),
                web.post("/api/v1/reception", self.reception),
                web.put("/api/v1/reception/{id}/{kind:iq|meta|keyup}", self.upload),
                web.put("/api/v1/reception/{id}/print", self.fingerprint),
                web.get("/", self.front),
                web.get("/map", self.map_page),
                web.get("/api/state", self.state),
                web.get("/api/history", self.history),
                web.get("/api/stream", self.stream),
                web.post("/api/transmission/{id:\\d+}", self.annotate),
                web.get("/api/transmission/{id:\\d+}/location", self.location),
                web.get("/api/reception/{id}/audio.wav", self.audio),
                web.get("/api/reception/{id}/path", self.path),
                web.get("/api/reception/{id}/iq", self.download),
                web.get("/theme.css", self.theme),
                web.static("/static", STATIC),
                *self.account_routes(),
                *self.device_routes(),
                *self.health_routes(),
                *self.enroll_routes(),
                *self.status_routes(),
                *self.map_link_routes(),
                *self.trail_routes(),
                *self.analysis_routes(),
                web.post("/api/admin/transmissions", self.admin_transmissions),
            ]
        )
        app.on_response_prepare.append(self.add_headers)
        app.cleanup_ctx.append(self.background)
        app.on_shutdown.append(self.shutdown)
        return app

    @web.middleware
    async def tidy(self, request, handler):
        """3.0: closes the connection if a request was answered before its whole body was read.

        Otherwise the rest of the body could be taken for the next request.

        Args:
            request: The HTTP request.
            handler: What answers the request.

        Returns:
            Its answer.
        """
        try:
            answer = await handler(request)
        except web.HTTPException as e:
            if request.can_read_body and not request.content.at_eof():
                e.force_close()
            raise
        if not answer.prepared and request.can_read_body and not request.content.at_eof():
            answer.force_close()
        return answer

    @web.middleware
    async def guard(self, request, handler):
        """Checks every request before anything else sees it.

        Args:
            request: The HTTP request.
            handler: What answers the request.

        Returns:
            Its answer, or the refusal.
        """
        try:
            path = request.path
            store.ADDRESS.set(self.full_address(request))  # goes into every entry of the log
            if "Content-Encoding" in request.headers:
                raise web.HTTPUnsupportedMediaType(text="compressed requests are not accepted")
            # Who is it? Clients show a token, people a session.
            if path in OPEN_API:  # 2.1: a client asks to join. It has no token yet
                pass
            elif path.startswith("/api/v1/"):
                refusal = await self.door(request)
                if refusal is not None:
                    return refusal
            else:
                self.own_page(request)
                await self.authorize(request)
            return await handler(request)
        # Expected problems go to the visitor in words. Others go to the log.
        except Problem as e:
            text, status, more = e.answer
            return fail(text, status, **more)
        except (web.HTTPException, asyncio.CancelledError, ConnectionError):
            raise
        except Exception:
            self.metrics["errors"] += 1
            log.exception("unexpected error in %s %s", request.method, request.path)
            return web.Response(
                status=500, text="Something went wrong on the server. Its log has the details."
            )

    async def door(self, request):
        """3.0: lets a receiver in, or not. What is wrong at first sight never reaches the database.

        Args:
            request: The HTTP request. Gets "site" and "token".

        Returns:
            None, or the answer that refuses it.

        Raises:
            HTTPException: If it is refused in an ordinary way.
        """
        w = self.watch
        sites = request.headers.getall("X-Site-ID", [])
        words = request.headers.getall("Authorization", [])
        m = BEARER.fullmatch(words[0]) if len(words) == 1 else None
        if not m or len(sites) != 1 or not enroll.SITE_RE.fullmatch(sites[0]):
            w.note("malformed")
            raise web.HTTPUnauthorized(text="one X-Site-ID and one bearer token are needed")
        site, token = sites[0], store.hash_token(m[1])
        address = self.client_address(request)
        if w.shut_out(address, site):
            w.note("too_many")
            raise web.HTTPTooManyRequests(
                text="too many wrong tokens, try again in a minute", headers={"Retry-After": "60"}
            )
        found = await self.at_door(store.access, site, token)
        if found == "isolated":
            w.note("isolated")
            if request.path == "/api/v1/hello":
                return fail("this receiver is isolated", 401, state="isolated")
            raise web.HTTPUnauthorized(  # as after a revocation: every version then keeps its recordings
                text="this receiver is isolated", headers={"Retry-After": "300"}
            )
        if not found:
            w.failed(address, site)
            why = await self.at_door(enroll.state, site, token)
            w.note("revoked" if why == "revoked" else "bad_token")
            if why == "revoked":
                w.names[site] = time.time()
            if request.path == "/api/v1/hello":
                # 2.8: the client shows on its status page what it waits for
                return fail("unknown site id or token", 401, state=why)
            await self.note_stranger(site, why)
            raise web.HTTPUnauthorized(text="unknown site id or token")
        w.names.pop(site, None)
        if w.passed(address, site):
            w.note("too_many")
            raise web.HTTPTooManyRequests(
                text="too many requests from this receiver", headers={"Retry-After": "5"}
            )
        request["site"], request["token"] = site, token
        return None

    async def at_door(self, work, *args):
        """3.0: reads from the database in a thread that is kept for receivers.

        So neither many open pages nor wrong requests can keep heartbeats waiting.

        Args:
            work: Function that gets the connection first.
            args: Arguments passed on.

        Returns:
            What it returned.
        """
        if self.at_the_door >= DOOR_QUEUE:
            self.metrics["refused_busy"] += 1
            raise Busy("the server has too much to do, try again")
        self.at_the_door += 1
        try:
            return await asyncio.get_running_loop().run_in_executor(
                self.door_pool, lambda: work(self._connection(True), *args)
            )
        finally:
            self.at_the_door -= 1

    def own_page(self, request):
        """3.0: refuses changes that do not come from a page of this server (CR-055).

        A page of another website can make a browser send a form, but not this header: for that the
        browser would first ask this server, which never agrees.

        Args:
            request: The HTTP request.

        Raises:
            HTTPForbidden: If it comes from elsewhere.
        """
        if request.method in ("GET", "HEAD"):
            return
        h = request.headers
        origin = urlsplit(h.get("Origin", "")).hostname
        if (
            h.get("X-RINO") != "1"
            or h.get("Sec-Fetch-Site", "same-origin") != "same-origin"
            or "Origin" in h
            and origin != urlsplit("//" + request.host).hostname
        ):
            self.watch.note("cross_site")
            raise web.HTTPForbidden(text="cross-site request")

    async def note_stranger(self, site, why=""):
        """A wrong token or site ID: one entry in the log for each address in 10 minutes.

        Args:
            site: Site ID that it names.
            why: From enroll.state().
        """
        now, address = time.time(), store.ADDRESS.get()
        self.strangers = {a: t for a, t in self.strangers.items() if now - t < 600}
        # 2.1: one that asked to join calls until it is accepted
        if why == "waiting" or address in self.strangers or len(self.strangers) >= 1000:
            return
        self.strangers[address] = now
        await self.write(
            store.audit,
            "unknown",
            "receiver refused",
            site,
            "a token that was revoked" if why == "revoked" else "wrong site ID or token",
        )

    async def add_headers(self, request, resp):
        """On every answer, also errors, redirects, downloads and the live stream."""
        tiles = re.match(r"https?://[^/]+", self.cfg.tile_url.replace("{s}", "*"))
        for name, value in {
            "Content-Security-Policy": "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: "
            f"{tiles.group(0) if tiles else ''}; frame-ancestors 'none'; "
            "base-uri 'none'; form-action 'self'",
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY",
            # OpenStreetMap's tile servers require a Referer header.
            "Referrer-Policy": "strict-origin-when-cross-origin",
            "Cross-Origin-Resource-Policy": "same-origin",
            "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
            "Cache-Control": "no-cache" if request.path.startswith("/static/") else "no-store",
        }.items():
            resp.headers.setdefault(name, value)
        resp.headers["Server"] = "RINO"

    async def background(self, app):
        """Runs the regular jobs while the server runs, and ends everything in order.

        Args:
            app: The aiohttp application.
        """
        tasks = [asyncio.create_task(t) for t in (self.housekeeping(), self.watch_loop())]
        yield
        for t in tasks:
            t.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await t
        for pool in (
            self.media_pool,
            self.auth_pool,
            self.door_pool,
            self.readers,
            self.writer,
        ):
            pool.shutdown(wait=True, cancel_futures=True)
        self.db.close()

    async def shutdown(self, app):
        """Closes all open maps, so that the server can stop at once.

        Args:
            app: The aiohttp application.
        """
        for q in list(self.listeners):
            self.close_map(q)

    async def housekeeping(self):
        """Does the regular jobs: uptime every minute, silent signals, cleaning every hour."""
        next_clean = next_tick = next_count = 0
        while True:
            try:
                if time.monotonic() >= next_tick:
                    # In step with the clock: a late round does not make the next ones late too.
                    next_tick = max(next_tick + devices.TICK_S, time.monotonic() + 5)
                    if await self.write(devices.tick, self.offline_s()):
                        await self.publish_receivers()
                for tx in await self.write(store.close_stale, STALE_S):
                    await self.publish_tx(tx)
                if time.monotonic() > next_count:  # 3.0: the counters, and what follows from them
                    next_count = time.monotonic() + 60
                    await self.write(self.watch.store, self.watch.take())
                    await self.tell_alerts()
                    if await self.read(map_ended):  # 3.0: the map link has reached its end
                        self.close_viewers()
                if time.time() > next_clean:
                    next_clean = time.time() + 3600
                    await self.clean()
            except web.HTTPException as e:
                log.warning("housekeeping is late: %s", e.text)
            except Exception:
                log.exception("housekeeping failed")
            await asyncio.sleep(5)

    async def clean(self):
        """Applies the retention limits. Flagged transmissions are always kept."""

        def work(db):
            """Deletes what is over its time from the database.

            Args:
                db: Open database connection.

            Returns:
                IDs of the recordings whose files can go.
            """
            now = time.time()
            if idle_s:
                db.execute(
                    """DELETE FROM sessions WHERE MAX(active,COALESCE(created,0))<?
                    AND user NOT LIKE ?""",
                    (now - idle_s, VIEWER + "%"),
                )
            for table in ("sessions", "resets", "trusted_browsers"):
                db.execute(f"DELETE FROM {table} WHERE expires<?", (now,))
            db.execute("DELETE FROM throttle WHERE at<?", (now - 3600,))
            db.execute("DELETE FROM known_clients WHERE seen<?", (now - 90 * 86400,))
            devices.prune(db, self.cfg.heartbeat_keep_days)
            db.execute(
                "DELETE FROM device_events WHERE time<?", (now - self.cfg.log_keep_days * 86400,)
            )
            store.shorten_log(db, self.cfg.log_keep_days)
            return self.storage.expire(db, now)

        idle_s = self.setting("logout_minutes") * 60
        gone = await self.write(work)
        await self.media(self.storage.remove_files, gone)
        await self.media(self.remove_trails, await self.write(self.old_trails))  # 3.2
        self.log_state = await self.read(store.verify_log)

    def publish(self, kind, data, full=None):
        """Sends an event to every open map.

        Users get what changed. Viewers with the map link hear only that something did: what they
        may see of it, they then fetch from /api/state.

        Args:
            kind: Name of the event.
            data: What changed. None = this event is only for those who may see mobile receivers.
            full: 3.2: what those get instead, if it differs.
        """
        some, every = (
            None if d is None else f"event: {kind}\ndata: {json.dumps(d)}\n\n".encode()
            for d in (data, data if full is None else full)
        )
        for q, (_, _, viewer, mobile) in list(self.listeners.items()):
            msg = every if mobile else some
            if msg is None:
                continue
            if viewer:
                msg = b"event: change\ndata: {}\n\n"
            if q.full():  # a browser that cannot keep up: it reconnects by itself
                self.close_map(q)
            else:
                q.put_nowait(msg)

    def close_map(self, q):
        """Ends the event stream of a map.

        Args:
            q: Its queue.
        """
        self.listeners.pop(q, None)
        if q.full():
            q.get_nowait()
        q.put_nowait(None)

    async def publish_tx(self, tx):
        """Sends a transmission to all open maps.

        Args:
            tx: Number of the transmission.
        """
        full = await self.read(store.transmissions, "id=?", (tx,), 1, True)
        if not full:
            return
        some = full
        if any(r.get("mobile") for r in full[0]["receptions"]):  # 3.2
            some = await self.read(store.transmissions, "id=?", (tx,), 1)
        self.publish("tx", some[0] if some else None, full[0])

    async def publish_receivers(self):
        """Sends the state of all sites to all open maps."""
        rows = await self.read(for_the_map, True)
        self.publish("receivers", [r for r in rows if not r.get("mobile")], rows)

    def settings_changed(self):
        """Tells all open maps to load the settings again."""
        self.publish("settings", {})

    def session_ended(self, token):
        """Somebody logged out: their open maps get nothing more."""
        for q in [q for q, v in self.listeners.items() if v[1] == token]:
            self.close_map(q)

    def close_viewers(self):
        """2.2: the map link ended or changed: all maps that were opened with it close."""
        for q in [q for q, v in self.listeners.items() if v[2]]:
            self.close_map(q)

    def offline_s(self):
        """2.2: returns after how many seconds without a heartbeat a site counts as offline."""
        return self.setting("offline_minutes") * 60

    def circle(self):
        """Describes the circles on the map."""
        return {
            "show": self.setting("circle_show"),
            "meters": self.setting("circle_miles") * 1609.344,
            "color": self.setting("circle_color") or self.cfg.colors["map_marker"],
            "width": self.setting("circle_width"),
            "fill": self.setting("circle_fill") / 100,
        }

    # ---- receivers --------------------------------------------------------

    async def json_body(self, request):
        """Reads the body of a request.

        Args:
            request: The HTTP request.

        Returns:
            A dictionary.

        Raises:
            HTTPBadRequest: If it is not a JSON object.
        """
        # 3.0: exactly one meaning: the right media type, no name twice, only real numbers.
        if request.content_type != "application/json":
            raise web.HTTPUnsupportedMediaType(text="expected application/json")
        body = checks.strict_json(await request.read())
        if not isinstance(body, dict):
            raise web.HTTPBadRequest(text="expected a JSON object")
        return body

    async def chunks(self, request, limit):
        """3.0: gives the body of a request piece by piece, and ends one that takes too long.

        Args:
            request: The HTTP request.
            limit: Most bytes that may come.

        Yields:
            The pieces.

        Raises:
            HTTPRequestTimeout: If nothing comes for a while, or all of it is far too slow.
            HTTPRequestEntityTooLarge: If more comes than allowed.
        """
        loop, got = asyncio.get_running_loop(), 0
        end = loop.time() + 60 + limit / UPLOAD_RATE
        while True:
            try:
                left = min(UPLOAD_IDLE_S, end - loop.time())
                part = await asyncio.wait_for(request.content.read(1 << 18), max(left, 0.001))
            except (TimeoutError, asyncio.TimeoutError):
                self.metrics["uploads_too_slow"] += 1
                self.watch.note("slow_upload")
                raise web.HTTPRequestTimeout(
                    text="the upload is too slow", headers={"Connection": "close"}
                ) from None
            if not part:
                return
            got += len(part)
            if got > limit:
                raise web.HTTPRequestEntityTooLarge(max_size=limit, actual_size=got)
            yield part

    async def whole_body(self, request, limit):
        """3.0: reads the whole body. One read() alone gives only what has arrived so far.

        Args:
            request: The HTTP request.
            limit: Most bytes that may come.
        """
        return b"".join([part async for part in self.chunks(request, limit)])

    @staticmethod
    def still_allowed(db, request):
        """3.0: called in the transaction that stores something: the token may have been revoked meanwhile.

        Args:
            db: Open database connection.
            request: The HTTP request.

        Raises:
            HTTPUnauthorized: If the token is not good any more.
        """
        if not store.token_lives(db, request["site"], request["token"]):
            raise web.HTTPUnauthorized(text="unknown site id or token")

    async def heartbeat(self, request):
        """A receiver checks in. The answer can carry new settings for it: see devices.py."""
        site = request["site"]
        h = checks.heartbeat(await self.json_body(request), site, time.time())

        def work(db):
            """Stores it, and finds out whether new settings wait for this site.

            Args:
                db: Open database connection.
            """
            before = db.execute("SELECT * FROM receivers WHERE site_id=?", (site,)).fetchone()
            self.still_allowed(db, request)
            if h["mobile"] and not before["mobile"]:  # 3.2: a person decides that, not the client
                raise web.HTTPConflict(
                    text="this receiver was accepted as a fixed one. Invite it again as a mobile one"
                )
            store.finish_token(db, site, request["token"], enroll.OVERLAP_S)
            changed = store.save_heartbeat(db, site, h, self.cfg.position_tolerance_m)
            devices.record_heartbeat(db, site, before, h, store.ADDRESS.get())
            r = db.execute("SELECT * FROM receivers WHERE site_id=?", (site,)).fetchone()
            more = {"new_token": True} if r["renew"] else {}
            if r["mobile"]:
                if r["trail_wanted"]:
                    more["trail"] = True  # somebody waits for its trail
            elif store.corrected(r, h["lat"], h["lon"], self.cfg.position_tolerance_m):
                more["position"] = [r["appr_lat"], r["appr_lon"]]
            return changed, devices.sync(db, site, before, h), more

        changed, (command, busy, news), more = await self.write(work)
        await self.publish_receivers()
        if news:
            self.settings_changed()
        for tx in changed:
            await self.publish_tx(tx)
        answer = {
            "ok": True,
            "time": time.time(),
            "max_upload_mb": self.cfg.max_upload_mb,
            "every": devices.TICK_S,  # 2.7: seconds between two heartbeats
            "deployment": self.mark(),
            **more,  # 2.8: make a new token; the position was corrected on the website
        }
        if command:
            answer["settings"] = command
        if busy:
            answer["again"] = 5  # seconds: check in sooner until the change is confirmed
        return web.json_response(answer)

    async def reception(self, request):
        """Answers with what to do about the IQ file: wanted, stored or deleted."""
        site, rec = (
            request["site"],
            checks.reception(await self.json_body(request), request["site"], ID_RE),
        )

        def work(db):
            """Stores it, and finds out whether the IQ is still wanted.

            Args:
                db: Open database connection.
            """
            self.still_allowed(db, request)
            # A site that has never sent a heartbeat has no position yet.
            r = db.execute(
                "SELECT lat, mobile, last_seen FROM receivers WHERE site_id=?", (site,)
            ).fetchone()
            if r["last_seen"] is None or r["lat"] is None and not r["mobile"]:
                raise Busy("send a heartbeat first")
            what, tx = store.save_reception(db, site, rec, self.cfg.group_window_s)
            if what == "guid":
                return what, tx, None
            # 2.6: the site has reached its daily limit for uploads.
            if rec["iq_held"]:
                db.execute(
                    "UPDATE receptions SET iq_state='held' WHERE id=? AND iq_state=''",
                    (rec["id"],),
                )
            row = db.execute("SELECT * FROM receptions WHERE id=?", (rec["id"],)).fetchone()
            known = {"stored": "stored", "deleted": "deleted"}
            return (
                what,
                tx,
                {
                    "iq": known.get(row["iq_state"], "wanted"),
                    **({"keyup": known.get(row["keyup_state"], "wanted")} if row["keyup"] else {}),
                },
            )

        what, tx, files = await self.write(work)
        if what == "guid":
            self.metrics["conflicts"] += 1
            self.watch.note("conflict")
            log.warning("%s: its GUID belongs to another recording", rec["id"])
            raise web.HTTPConflict(text="this GUID belongs to another recording")
        if what == "conflict":
            self.metrics["conflicts"] += 1
            self.watch.note("conflict")
            log.warning(
                "%s: a report contradicts the finished one. The original was kept", rec["id"]
            )
            raise web.HTTPConflict(
                text="this observation is finished and different. The original was kept"
            )
        if what == "saved":
            await self.publish_tx(tx)
        return web.json_response({"ok": True, **files})

    async def fingerprint(self, request):
        """2.6: takes the fingerprint of a recording. 3.0: earlier ones are kept beside it.

        Args:
            request: The HTTP request.
        """
        site, rx_id, b = request["site"], request.match_info["id"], await self.json_body(request)
        guid, found = checks.guid(b.get("guid")), checks.fingerprint(b.get("print"))

        def work(db):
            """Stores it.

            Args:
                db: Open database connection.
            """
            self.still_allowed(db, request)
            row = db.execute(
                "SELECT guid FROM receptions WHERE id=? AND site_id=?", (rx_id, site)
            ).fetchone()
            if not row:
                raise web.HTTPNotFound(text="unknown reception")
            if not guid or row["guid"] != guid:
                raise web.HTTPConflict(text="this GUID belongs to another recording")
            r = db.execute("SELECT version FROM receivers WHERE site_id=?", (site,)).fetchone()
            store.add_print(db, rx_id, found, f"receiver {r['version'] or 'unknown'}")

        await self.write(work)
        self.prints_changed()
        return web.json_response({"ok": True})

    async def upload(self, request):
        """Takes the IQ or the description of a recording. What is stored never changes.

        Args:
            request: The HTTP request.
        """
        site, rx_id, kind = request["site"], request.match_info["id"], request.match_info["kind"]
        size, digest = request.content_length, request.headers.get("X-SHA256", "")
        limit = self.cfg.max_upload_mb * 1e6 if kind != "meta" else META_BYTES
        # Is there room for it, and does the report exist?
        if size is None:
            raise web.HTTPLengthRequired(text="Content-Length is needed")
        if size > limit:
            raise web.HTTPRequestEntityTooLarge(max_size=int(limit), actual_size=size)
        row = await self.read(
            lambda db: db.execute(
                "SELECT * FROM receptions WHERE id=? AND site_id=?", (rx_id, site)
            ).fetchone()
        )
        if not row:
            raise web.HTTPNotFound(text="unknown reception")
        path = self.storage.path(rx_id)
        if kind == "meta":
            return await self.upload_meta(request, path, row)
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise web.HTTPBadRequest(text="X-SHA256 is needed")
        # It must fit the final report.
        if row["end"] is None and not row["incomplete"]:
            raise web.HTTPConflict(text="send the final report first")
        if kind == "keyup":
            if not row["keyup"] or size != json.loads(row["keyup"])["samples"] * 2:
                raise web.HTTPBadRequest(text="the size does not match the final report")
        elif row["iq_samples"] is not None and size != row["iq_samples"] * 4:
            raise web.HTTPBadRequest(text="the size does not match the final report")
        state, known = row[kind + "_state"], row[kind + "_sha256"]
        # Sent once more: fine if it is the same, a conflict if not.
        if state == "deleted" or state == "stored" and known in (digest, None):
            await self.drain(request, size)
            return web.json_response({"ok": True, kind: state})
        if state == "stored":
            await self.other_one(site, rx_id, kind, digest, size)
            await self.drain(request, size)
            raise web.HTTPConflict(text=OTHER)
        # One site cannot use up all connections, and all sites together not the whole server. 3.0: and
        # each file is received only once at a time.
        me = (rx_id, kind)
        if self.uploading.get(site, 0) >= UPLOADS_PER_SITE:
            raise Busy("too many uploads from this site at once")
        if sum(self.uploading.values()) >= UPLOADS_ALL:
            self.metrics["refused_busy"] += 1
            raise Busy("too many uploads at once")
        if me in self.receiving:
            raise Busy("this recording is being received already")
        self.receiving.add(me)
        self.uploading[site] = self.uploading.get(site, 0) + 1
        try:
            return await self.receive_iq(
                request, site, rx_id, path, size, digest, row["tx_id"], kind
            )
        finally:
            self.uploading[site] -= 1
            self.receiving.discard(me)

    async def other_one(self, site, rx_id, kind, digest, size):
        """Notes that something else came for a recording that is stored already.

        Args:
            site: Site ID of the receiver.
            rx_id: ID of the reception.
            kind: "iq" or "keyup".
            digest: SHA-256 of what came.
            size: Its size in bytes.
        """
        await self.write(store.add_conflict, rx_id, site, kind, {"sha256": digest, "size": size})
        self.metrics["conflicts"] += 1
        self.watch.note("conflict")

    async def receive_iq(self, request, site, rx_id, path, size, digest, tx, kind="iq"):
        """Receives the IQ, or the key-up, into a temporary file, checks it, and takes it over.

        3.0: only a file that is complete and good makes room for itself. Whether it may be stored is
        decided in one transaction, together with that.

        Args:
            request: The HTTP request.
            site: Site ID of the receiver.
            rx_id: ID of the reception.
            path: Path of the recording without its ending.
            size: Size in bytes.
            digest: SHA-256 that the client announced.
            tx: Number of the transmission.
            kind: "iq" or "keyup". Its columns in the database begin with the same word.
        """
        try:
            self.storage.stage(site, size)
        except Full as e:
            raise self.no_room(site, e) from None
        loop, tmp, handed = asyncio.get_running_loop(), None, False
        try:
            # Write and check at the same time.
            fd, tmp = tempfile.mkstemp(dir=self.storage.dir, prefix=".upload-")
            got, check = 0, hashlib.sha256()
            with os.fdopen(fd, "wb") as fh:
                async for chunk in self.chunks(request, size):
                    got += len(chunk)
                    check.update(chunk)
                    await loop.run_in_executor(None, fh.write, chunk)
                await loop.run_in_executor(None, lambda: (fh.flush(), os.fsync(fh.fileno())))
            if got != size or check.hexdigest() != digest:
                raise web.HTTPUnprocessableEntity(text="the upload was damaged, please retry")
            # From here on it is finished, also if the client goes away: a task of its own, which also
            # cleans up behind itself.
            job = asyncio.ensure_future(
                self.take_over(request, rx_id, path, size, digest, tmp, kind)
            )
            tmp, handed = None, True
            self.tasks.add(job)
            job.add_done_callback(self.tasks.discard)
            await asyncio.shield(job)
        except Full as e:
            raise self.no_room(site, e) from None
        except OSError as e:
            log.error("cannot store a recording: %s", e)
            raise web.HTTPInsufficientStorage(text="the server could not write the file") from None
        finally:
            # Whatever happened: free the reserved space, and leave no scraps.
            if not handed:
                self.let_go(site, size, tmp)
        await self.publish_tx(tx)
        return web.json_response({"ok": True, kind: "stored"})

    def let_go(self, site, size, tmp):
        """Frees the space that an upload had reserved, and removes its temporary file.

        Args:
            site: Site ID of the receiver.
            size: Size in bytes.
            tmp: The temporary file, or None.
        """
        self.storage.release(site, size)
        if tmp:
            with contextlib.suppress(FileNotFoundError):
                os.remove(tmp)

    @staticmethod
    def no_room(site, why):
        """Makes the answer to an upload for which there is no room.

        Args:
            site: Site ID of the receiver.
            why: The reason.
        """
        log.error("upload from %s refused: %s", site, why)
        return web.HTTPInsufficientStorage(text=str(why), headers={"Retry-After": "600"})

    async def take_over(self, request, rx_id, path, size, digest, tmp, kind):
        """3.0: stores a checked file, and cleans up in any case.

        Args:
            request: The HTTP request.
            rx_id: ID of the reception.
            path: Path of the recording without its ending.
            size: Size in bytes.
            digest: Its SHA-256.
            tmp: The temporary file.
            kind: "iq" or "keyup".
        """
        try:
            await self.make_original(request, rx_id, path, size, digest, tmp, kind)
        finally:
            self.let_go(request["site"], size, tmp)

    async def make_original(self, request, rx_id, path, size, digest, tmp, kind):
        """3.0: makes a checked file the one original of a recording.

        In this order, a crash at any point can be finished or undone at the next start.

        Args:
            request: The HTTP request.
            rx_id: ID of the reception.
            path: Path of the recording without its ending.
            size: Size in bytes.
            digest: Its SHA-256.
            tmp: The temporary file.
            kind: "iq" or "keyup".
        """
        site = request["site"]

        def announce(db):
            """Makes room, and notes that the file is about to get its name.

            Args:
                db: Open database connection.

            Returns:
                (the state before, IDs of recordings that had to go).
            """
            self.still_allowed(db, request)
            row = db.execute(
                f"SELECT {kind}_state AS state, {kind}_sha256 AS sha FROM receptions WHERE id=?",
                (rx_id,),
            ).fetchone()
            if not row:
                raise web.HTTPNotFound(text="unknown reception")
            if row["state"] in ("stored", "committing", "deleted"):
                same = row["state"] == "deleted" or row["sha"] == digest
                return "same" if same else "other", []
            gone = self.storage.admit(db, site, size)
            db.execute(
                f"UPDATE receptions SET {kind}_state='committing', {kind}_sha256=?, {kind}_bytes=? WHERE id=?",
                (digest, size, rx_id),
            )
            return "", gone

        def settle(db, state, n):
            """Notes how it ended.

            Args:
                db: Open database connection.
                state: "stored", or nothing if it could not be stored.
                n: Its size in bytes.
            """
            db.execute(
                f"UPDATE receptions SET {kind}_state=?, {kind}_bytes=? WHERE id=?",
                (state, n, rx_id),
            )

        before, gone = await self.write(announce)
        if before == "other":
            await self.other_one(site, rx_id, kind, digest, size)
            raise web.HTTPConflict(text=OTHER)
        if before == "same":
            return
        try:
            await asyncio.get_running_loop().run_in_executor(
                None, self.storage.take, tmp, path + (DATA if kind == "iq" else KEYUP)
            )
        except OSError:
            await self.write(settle, "", 0)
            raise
        await self.write(settle, "stored", size)
        if gone:
            await asyncio.get_running_loop().run_in_executor(None, self.storage.remove_files, gone)

    async def upload_meta(self, request, path, row):
        """Takes the SigMF description of a recording.

        Args:
            request: The HTTP request.
            path: Path of the recording without its ending.
            row: The reception.
        """
        body = await self.whole_body(request, META_BYTES)
        if len(body) != request.content_length:
            raise web.HTTPUnprocessableEntity(text="the upload was damaged, please retry")
        if row["end"] is None and not row["incomplete"]:
            raise web.HTTPConflict(text="send the final report first")
        checks.description(body, row["guid"], row["iq_rate"])
        if row["iq_state"] == "deleted":  # its files are gone, so nothing new begins
            return web.json_response({"ok": True, "meta": "deleted"})

        def save():
            """Writes it, unless there is one.

            Returns:
                False if there is a different one.
            """
            fd, tmp = tempfile.mkstemp(dir=self.storage.dir, prefix=".upload-")
            try:
                with os.fdopen(fd, "wb") as fh:
                    fh.write(body)
                    fh.flush()
                    os.fsync(fh.fileno())
                self.storage.commit(tmp, path + META)
                return True
            except FileExistsError:
                return False
            finally:
                with contextlib.suppress(FileNotFoundError):
                    os.remove(tmp)

        await self.read(self.still_allowed, request)
        try:
            saved = await asyncio.get_running_loop().run_in_executor(None, save)
        except OSError as e:
            log.error("cannot store a description: %s", e)
            raise web.HTTPInsufficientStorage(text="the server could not write the file") from None
        if not saved:
            raise web.HTTPConflict(
                text="a different description is stored already. The original was kept"
            )
        return web.json_response({"ok": True})

    async def drain(self, request, size):
        """Reads and drops a body that is not needed, so that the answer arrives.

        Args:
            request: The HTTP request.
            size: Its size in bytes.
        """
        async for _ in self.chunks(request, size):
            pass

    # ---- people -----------------------------------------------------------

    async def front(self, request):
        """The main page: what this is, and the login. It holds no data. Users go on to the map."""
        s = request["session"]
        # A viewer of the map link can still log in here.
        if s and s["stage"] != "mfa" and s["role"] != "viewer":
            raise web.HTTPFound("/map" if s["stage"] == "full" else "/account")
        return page_file("login.html")

    async def theme(self, request):
        """The colors from server.conf, as CSS variables that style.css uses."""
        css = "".join(f"--{k.replace('_', '-')}: {v}; " for k, v in self.cfg.colors.items())
        return web.Response(text=":root { " + css + "}\n", content_type="text/css")

    async def state(self, request):
        """Answers everything that the map needs when it opens.

        Args:
            request: The HTTP request.
        """
        if request["session"]["role"] == "viewer":
            return await self.viewer_answer(request["session"]["names"])
        mobile = sees_mobile(request["session"])
        txs, rows, notices = await self.read(
            lambda db: (
                store.transmissions(db, mobile=mobile),
                for_the_map(db, mobile),
                devices.notices(db, mobile),
            )
        )
        role = request["session"]["role"]
        return web.json_response(
            {
                "brand": self.cfg.brand,
                "title": self.cfg.title,
                "offline_s": self.offline_s(),
                "user": request["user"],
                "time": time.time(),
                "admin": role == "admin",
                "pages": extra_pages(role),
                "editor": role in ("admin", "superuser"),
                "shared": request["session"]["shared"],
                "notices": notices,
                "bloom": self.cfg.bloom,
                "tile_url": self.cfg.tile_url,
                "tile_attribution": self.cfg.tile_attribution,
                "map_style": self.cfg.map_style,
                "locate": self.cfg.locate,
                "model": {
                    "exponent": self.cfg.locate_exponent,
                    "spread_db": self.cfg.locate_spread_db,
                    "reach_miles": self.cfg.locate_reach_miles,
                },
                "circle": self.circle(),
                "receivers": rows,
                "transmissions": txs,
            }
        )

    async def history(self, request):
        """Answers older transmissions: by dates, time of day, frequency and flag.

        Args:
            request: The HTTP request.
        """
        where, args, q = ["1"], [], request.query
        try:
            if q.get("before"):
                where.append("start<?")
                args.append(float(q["before"]))
            if q.get("frequency"):
                where.append("frequency=?")
                args.append(int(q["frequency"]))
            # 2.2: from one moment to another, and only between two times of the day.
            for key, condition in (("from", "start>=?"), ("to", "start<?")):
                if q.get(key):
                    where.append(condition)
                    args.append(float(q[key]))
            if q.get("minutes"):
                first, last = (int(m) for m in q["minutes"].split("-"))
                if not (0 <= first < 1440 and 0 <= last < 1440):
                    raise ValueError("no such time")
                # From 22:00 to 06:00 goes across midnight: then it is one or the other.
                both = "AND" if first <= last else "OR"
                minute = "minute_of_day(start,?,?)"
                where.append(f"({minute}>=? {both} {minute}<=?)")
                zone = q.get("zone", "")[:60], int(q.get("offset") or 0)
                args += [*zone, first, *zone, last]
        except (ValueError, OverflowError):
            raise web.HTTPBadRequest(text="bad filter") from None
        if q.get("flagged") == "1":
            where.append("flagged=1")
        return web.json_response(
            await self.read(
                store.transmissions,
                " AND ".join(where),
                args,
                100,
                sees_mobile(request["session"]),
            )
        )

    async def admin_transmissions(self, request):
        """2.2: clears the list of transmissions, or brings it back. Nothing is deleted.

        Args:
            request: The HTTP request.
        """
        b, me = await self.json_body(request), request["user"]
        if b.get("action") == "clear":
            n = await self.write(store.clear_list, me, b.get("flagged") is True)
        elif b.get("action") == "restore":
            n = await self.write(store.restore_list, me)
        else:
            return fail("Unknown action.")
        self.publish("cleared", {})
        return web.json_response({"ok": True, "count": n})

    async def annotate(self, request):
        """Sets the flag or the note of a transmission.

        Args:
            request: The HTTP request.
        """
        b, tx = await self.json_body(request), int(request.match_info["id"])
        flagged, note = (
            checks.boolean(b.get("flagged"), "flagged"),
            checks.text(b.get("note"), "note", 2000),
        )

        def work(db):
            """Stores it, with an entry in the log.

            Args:
                db: Open database connection.
            """
            for column, value in (
                ("flagged", None if flagged is None else int(flagged)),
                ("note", note),
            ):
                if (
                    value is not None
                    and db.execute(
                        f"UPDATE transmissions SET {column}=?, edited_by=? WHERE id=?",
                        (value, request["user"], tx),
                    ).rowcount
                ):
                    store.audit(
                        db,
                        request["user"],
                        f"{column} changed",
                        f"transmission {tx}",
                        str(value)[:200],
                    )

        await self.write(work)
        await self.publish_tx(tx)
        return web.json_response({"ok": True})

    async def location(self, request):
        """The estimated area of the transmitter, or the reason why there is none."""
        if not self.cfg.locate:
            raise web.HTTPNotFound(text="location estimates are turned off in server.conf")
        tx = int(request.match_info["id"])

        heard, silent, left_out = await self.read(
            store.location_data, tx, sees_mobile(request["session"])
        )
        if len({s[:2] for s in heard}) < self.cfg.locate_min_sites:
            return web.json_response(
                {
                    "left_out": left_out,
                    "reason": f"it needs at least {self.cfg.locate_min_sites} sites with a verified, complete reading; "
                    f"this one has {len(heard)}",
                }
            )
        key = (tuple(sorted(heard)), tuple(sorted(silent)))
        if key not in self.areas:
            area = await self.media(
                estimate,
                heard,
                silent,
                self.cfg.locate_exponent,
                self.cfg.locate_spread_db,
                self.cfg.locate_reach_miles,
            )
            if len(self.areas) >= 200:
                self.areas.pop(next(iter(self.areas)))
            self.areas[key] = area
        return web.json_response({**self.areas[key], "left_out": left_out})

    async def path(self, request):
        """3.2: answers the way that a mobile receiver drove during a recording.

        Args:
            request: The HTTP request.
        """
        if not sees_mobile(request["session"]):
            raise web.HTTPNotFound(text="unknown recording")
        row = await self.read(
            lambda db: db.execute(
                "SELECT path, place FROM receptions WHERE id=? AND mobile=1",
                (request.match_info["id"],),
            ).fetchone()
        )
        if not row:
            raise web.HTTPNotFound(text="unknown recording")
        return web.json_response(
            {"place": row["place"], "points": json.loads(row["path"] or "[]")}
        )

    async def stream(self, request):
        """Server-sent events: pushes every change to the open maps as it happens."""
        address = self.client_address(request)
        viewer = request["session"]["role"] == "viewer"
        # Viewers get at most half of the places, so that they can never keep the users out.
        if (
            len(self.listeners) >= STREAMS
            or sum(v[0] == address for v in self.listeners.values()) >= STREAMS_PER_ADDRESS
            or viewer
            and sum(v[2] for v in self.listeners.values()) >= STREAMS // 2
        ):
            self.metrics["refused_busy"] += 1
            raise Busy("too many open maps")
        q, checked = asyncio.Queue(maxsize=200), time.time()
        s = request["session"]
        self.listeners[q] = address, s["token"], viewer, sees_mobile(s)
        resp = web.StreamResponse(
            headers={"Content-Type": "text/event-stream", "X-Accel-Buffering": "no"}
        )
        try:
            await resp.prepare(request)
            await resp.write(b"retry: 2000\nevent: hello\ndata: {}\n\n")
            while True:
                try:
                    msg = await asyncio.wait_for(q.get(), 15)
                except asyncio.TimeoutError:
                    msg = b"event: ping\ndata: {}\n\n"
                if time.time() - checked > 10:  # logged out, expired or removed meanwhile?
                    checked, s = time.time(), await self.session(request)
                    if not s or s["stage"] != "full":
                        break
                    if q in self.listeners:  # 3.2: the role may have changed
                        self.listeners[q] = (*self.listeners[q][:3], sees_mobile(s))
                if msg is None:
                    break
                await resp.write(msg)
        except (ConnectionError, RuntimeError):
            pass
        finally:
            self.listeners.pop(q, None)
        return resp

    async def recording(self, request):
        """Finds a recording for a download.

        Args:
            request: The HTTP request.

        Returns:
            (the row of the reception, path without its ending).

        Raises:
            HTTPNotFound: If it is not there.
        """
        rx_id = request.match_info["id"]
        path = self.storage.path(rx_id)
        row = path and await self.read(
            lambda db: db.execute("SELECT * FROM receptions WHERE id=?", (rx_id,)).fetchone()
        )
        if row and row["mobile"] and not sees_mobile(request["session"]):  # 3.2
            row = None
        if not row or row["iq_state"] != "stored" or not os.path.exists(path + DATA):
            raise web.HTTPNotFound(text="the recording has not been uploaded, or was deleted")
        return row, path

    async def audio(self, request):
        """Sends a recording as sound.

        Args:
            request: The HTTP request.
        """
        row, path = await self.recording(request)
        if row["iq_bytes"] > MAX_AUDIO_BYTES:
            return fail("This recording is too long to play here. Download the IQ instead.", 413)
        wav = await self.media(iq_to_wav, path + DATA, row["iq_rate"])
        return web.Response(body=wav, content_type="audio/wav")

    async def download(self, request):
        """A .sigmf archive: a plain tar holding the IQ data and its description."""
        row, path = await self.recording(request)
        if self.downloads.locked():
            self.metrics["refused_busy"] += 1
            raise Busy("too many downloads at once, try again in a moment")
        await self.write(
            store.audit,
            request["user"],
            "recording downloaded",
            row["id"],
            f"{row['iq_bytes']} bytes",
        )
        async with self.downloads:
            size, parts = tar_parts(row["id"], path)
            resp = web.StreamResponse(
                headers={
                    "Content-Type": "application/x-tar",
                    "Content-Length": str(size),
                    "Content-Disposition": f'attachment; filename="{row["id"]}.sigmf"',
                }
            )
            await resp.prepare(request)
            loop = asyncio.get_running_loop()
            while (chunk := await loop.run_in_executor(None, next, parts, None)) is not None:
                await resp.write(chunk)
        return resp


def run(cfg):
    """Runs the server until systemd stops it.

    Args:
        cfg: The settings in use.
    """
    ctx = None
    if cfg.tls_cert:
        ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(cfg.tls_cert, cfg.tls_key)

    async def make():
        """Builds the server inside the event loop, where its parts belong."""
        return Server(cfg).app()

    web.run_app(
        make(),
        host=cfg.listen,
        port=cfg.port,
        ssl_context=ctx,
        access_log=None,
        print=None,
        shutdown_timeout=5,
    )
