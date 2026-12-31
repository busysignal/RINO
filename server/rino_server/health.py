"""Health of the server and the sites, for administrators and for monitoring."""

import asyncio
import os
import re
import shutil
import time

from aiohttp import web

from . import __version__, build, devices
from .maplink import link_alerts
from . import db as store


FULL = 0.8  # share of the space from which on a warning is shown
HOT_C = 80  # temperature of a receiver's computer from which on a warning is shown
QUEUE_S = 3600  # recordings that wait longer than this for their upload are worth a warning


URGENT = "URGENT: "


def sdr_alerts(name, sdrs, h):
    """3.4: puts lost SDRs into words, and what the receiver does about them by itself.

    Args:
        name: Site ID.
        sdrs: The SDRs, from its last heartbeat.
        h: Its health. Receivers before 3.4 say nothing about recovery.

    Returns:
        A list of sentences.
    """
    down = [d for d in sdrs if not d["ok"]]
    out = [f"{name} {d['name']}: {d['error'] or 'not working'}." for d in down]
    n, limit = int(h.get("recovery_restarts") or 0), int(h.get("recovery_limit") or 0)
    losses, look = int(h.get("recovery_losses") or 0), "Look at power supply, cable and dongle."
    if not limit:
        return out
    since = h.get("recovery_since")
    ago = f" for {max(time.time() - since, 0) / 60:.0f} minutes" if since else ""
    if h.get("recovery_whole"):
        if not h.get("recovery"):
            out.insert(
                0,
                f"{URGENT}{name}: no SDR works{ago}, and recovery is turned off there. {look}",
            )
        elif n >= limit:
            again = int(h.get("recovery_reboots") or 0)
            out.insert(
                0,
                f"{URGENT}{name}: the receiver was restarted {n} times and still no SDR works{ago}. "
                f"Restarts of its computer for this in 30 days: {again}. {look}",
            )
        else:
            out.insert(
                0,
                f"{name}: no SDR works{ago}. It recovers by itself: {n} of {limit} restarts so far.",
            )
    elif max(n, losses) >= limit:
        out.insert(
            0,
            f"{URGENT}{name}: its SDR works again, but was lost {losses} times and restarted {n} times "
            f"in a short time. {look}",
        )
    elif down and h.get("recovery_tried"):
        out.append(
            f"{name}: one restart did not bring back the lost SDR. {len(sdrs) - len(down)} of {len(sdrs)} "
            f"go on. {look}"
        )
    return out


class Health:
    """The part of the server that watches itself. Mixed into Server."""

    def health_routes(self):
        """Lists the addresses that this part answers."""
        return [
            web.get("/api/admin/health", self.health),
            web.get("/api/admin/audit", self.audit_log),
            web.get("/api/admin/audit.csv", self.audit_log),
        ]

    async def watch_loop(self):
        """Measures how late the event loop runs. A high value means that requests are waiting."""
        while True:
            began = time.monotonic()
            await asyncio.sleep(0.25)
            late = (time.monotonic() - began - 0.25) * 1000
            self.metrics["loop_delay_max_ms"] = max(self.metrics["loop_delay_max_ms"], late)

    async def healthz(self, request):
        """For the installer and for uptime checks: says only whether the service works."""
        await asyncio.wait_for(self.read(lambda db: db.execute("SELECT 1").fetchone()), 5)
        return web.json_response({"ok": True})

    async def health(self, request):
        """Answers the health page of the website.

        Args:
            request: The HTTP request.
        """
        return web.json_response(await self.health_data())

    async def health_data(self):
        """Collects the state of server, storage and sites, with the alerts.

        Returns:
            A dictionary for the web page.
        """

        def work(db):
            """Reads what is needed from the database.

            Args:
                db: Open database connection.
            """
            used, flagged, archive = self.storage.usage(db)
            missing = db.execute(
                "SELECT COUNT(*) FROM receptions WHERE iq_state='missing'"
            ).fetchone()[0]
            conflicts = db.execute("SELECT COUNT(*) FROM conflicts").fetchone()[0]
            return (
                used,
                flagged,
                archive,
                missing,
                conflicts,
                store.receivers(db),
                devices.device_alerts(db) + self.access_alerts(db) + link_alerts(db),
            )

        used, flagged, archive, missing, conflicts, sites, more = await self.read(work)
        disk = shutil.disk_usage(self.storage.dir)
        total = sum(used.values())
        alerts = self.alerts(total, used, flagged, archive, missing, conflicts, disk, sites) + more
        # Checking the whole log takes a while, so it is done once a minute at most.
        if time.monotonic() > self.log_checked + 60:
            self.log_checked = time.monotonic()
            self.log_state = await self.read(store.verify_log)
        entries, broken = self.log_state
        alerts += self.watch.alerts()
        if broken:
            alerts.insert(0, f"THE LOG WAS TAMPERED WITH OR DAMAGED: {broken}.")
        return {
            "log": {"entries": entries, "problem": broken},
            "security": self.watch.summary(),
            "release": build.release(__version__),
            "version": __version__,
            "uptime_s": round(time.time() - self.metrics["started"]),
            "alerts": alerts,
            "storage": {
                "used": total,
                "budget": self.storage.budget,
                "protected": flagged,
                "archive": archive,
                "archive_budget": self.storage.archive_budget,
                "by_site": used,
                "site_budget": self.storage.site_budget,
                "disk_free": disk.free,
                "disk_total": disk.total,
                "database": os.path.getsize(self.cfg.db_path),
                **self.storage.counts,
            },
            "at_start": self.storage_found,
            "missing": missing,
            "conflicts": conflicts,
            "load": {
                "loop_delay_max_ms": round(self.metrics["loop_delay_max_ms"], 1),
                "db_write_max_ms": round(self.metrics["db_write_max_ms"], 1),
                "db_waiting": self.waiting,
                "open_maps": len(self.listeners),
                "errors": self.metrics["errors"],
                "refused_busy": self.metrics["refused_busy"],
            },
            "sites": [
                {
                    "site_id": s["site_id"],
                    "status": s["status"],
                    "last_seen": s["last_seen"],
                    "version": s["version"],
                    "clock_error": s["clock_error"],
                    **s["health"],
                }
                for s in sites
            ],
        }

    def alerts(self, total, used, flagged, archive, missing, conflicts, disk, sites):
        """Puts everything that needs attention into words.

        Args:
            total: Bytes that all recordings use.
            used: Bytes for each site.
            flagged: Bytes of recordings marked as possible interference.
            archive: Bytes that wait for a last download.
            missing: How many recordings the disk lost.
            conflicts: How many reports contradicted an earlier one.
            disk: Space of the disk, from shutil.disk_usage().
            sites: The receivers, from db.receivers().

        Returns:
            A list of sentences.
        """
        out, now = [], time.time()

        def gb(n):
            """Writes bytes as gigabytes.

            Args:
                n: Bytes.
            """
            return f"{n / 1e9:.1f} GB"

        # First the server itself.
        if disk.free < self.storage.min_free * 1.5:
            out.append(f"The disk is nearly full: {gb(disk.free)} free.")
        if flagged > self.storage.budget * FULL:
            out.append(
                f"Recordings marked as possible interference use {gb(flagged)} of {gb(self.storage.budget)}. "
                "When nothing else is left, the oldest of them go to the archive. Download what you want to keep."
            )
        for site, n in used.items():
            if n > self.storage.site_budget * 0.95:
                out.append(
                    f"{site} has used up its share of the storage ({gb(n)}). "
                    "Its oldest recordings go to the archive."
                )
        if archive > 0:
            out.append(
                f"{gb(archive)} of recordings are in the archive. They are deleted after "
                f"{self.storage.archive_s / 86400:g} days: see Signal Analysis, filter Archive."
            )
        if self.storage.counts["refused"]:
            out.append(
                f"{self.storage.counts['refused']} uploads were refused for lack of room. "
                "The receivers keep them."
            )
        if missing:
            out.append(f"{missing} recordings are missing from the disk.")
        if conflicts:
            out.append(
                f"{conflicts} reports contradicted finished observations. The originals were kept."
            )
        if self.metrics["errors"]:
            out.append(
                f"{self.metrics['errors']} unexpected errors since the start. See journalctl -u rino-server."
            )
        # Then each site.
        for s in sites:
            h, name = s["health"], s["site_id"]
            found = re.match(r"(\d+)\.(\d+)", s["version"] or "")  # 3.0
            if found and (int(found[1]), int(found[2])) < (3, 0):
                old = (int(found[1]), int(found[2])) < (2, 5)
                out.append(
                    f"{name} runs {s['version']}"
                    + (", which is no longer supported" if old else "")
                    + ". Update it: sudo rino-update"
                )
            if s["isolated"]:
                out.append(f"{name} is isolated: nothing that it sends is accepted.")
                continue
            if s["status"] != "approved":
                out.append(
                    f"{name} is not trusted: "
                    + (s["reason"] or "its position is waiting for approval")
                    + "."
                )
            if s["last_seen"] and now - s["last_seen"] > self.offline_s():
                if s["mobile"]:
                    continue  # a car that is parked
                out.append(
                    f"{name} has been offline for {(now - s['last_seen']) / 60:.0f} minutes."
                )
                continue
            if s["mobile"] and h.get("gps") in ("none", "lost"):  # 3.2
                out.append(f"{name}: its GPS gives no position.")
            if (h.get("temperature_c") or 0) >= HOT_C:
                out.append(
                    f"{name}: the computer is hot ({h['temperature_c']:.0f} °C). Improve its cooling."
                )
            if h.get("clock_synced") is False or abs(s["clock_error"] or 0) > store.CLOCK_LIMIT_S:
                out.append(f"{name}: the clock is not reliable.")
            if (h.get("queue_oldest_s") or 0) > QUEUE_S:
                out.append(
                    f"{name}: {h['queue_pending']:.0f} recordings wait for upload, the oldest for "
                    f"{h['queue_oldest_s'] / 3600:.0f} hours."
                )
            for key, words in (
                ("queue_rejected", "uploads were rejected and need attention"),
                ("queue_corrupt", "damaged queue entries were set aside"),
                ("lost_recordings", "recordings were lost before they could be uploaded"),
            ):
                if h.get(key):
                    out.append(f"{name}: {h[key]:.0f} {words}.")
            out += sdr_alerts(name, s["sdrs"], h)
        # 3.4: first what a person has to do now.
        return sorted(out, key=lambda text: not text.startswith(URGENT))

    async def tell_alerts(self):
        """3.0: sends security alerts by email, if [logging] alert_email is on: at most one message an hour."""
        words = [w for w in self.watch.alerts()]
        now = time.time()
        if not (words and self.cfg.alert_email and self.cfg.mail_enabled):
            return
        if now < self.mailed_at + 3600:
            return
        self.mailed_at = now
        to = await self.read(
            lambda db: [
                r["email"]
                for r in db.execute(
                    "SELECT email FROM users WHERE role='admin' AND disabled=0 AND email<>''"
                )
            ]
        )
        text = (
            "\n".join(words)
            + f"\n\nSee Health on the Admin page:\n\n  {self.cfg.public_url}/admin\n"
        )
        for address in to:
            self.later(self.mail(address, f"{self.mark()}: security alert", text))

    async def audit_log(self, request):
        """The log, newest first. ?q= searches, ?before= goes further back, .csv downloads it."""
        q, as_csv = request.query, request.path.endswith(".csv")
        try:
            before, since = (
                int(q.get("before") or 2**62),
                time.time() - float(q.get("days") or 36500) * 86400,
            )
        except ValueError:
            raise web.HTTPBadRequest(text="bad filter") from None
        like = "%" + re.sub(r"([%_\\])", r"\\\1", q.get("q", "")[:100]) + "%"
        rows = await self.read(
            lambda db: [
                dict(r)
                for r in db.execute(
                    """SELECT * FROM audit WHERE id<? AND time>?
            AND (actor||' '||ip||' '||action||' '||subject||' '||detail) LIKE ? ESCAPE '\\'
            ORDER BY id DESC LIMIT ?""",
                    (before, since, like, 100000 if as_csv else 200),
                )
            ]
        )
        if not as_csv:
            return web.json_response(rows)
        await self.write(
            store.audit, request["user"], "log downloaded", "log", f"{len(rows)} entries"
        )
        return devices.table(
            f"RINO_{time.strftime('%Y-%m-%d')}_log",
            (
                "number",
                "time (UTC)",
                "who",
                "address",
                "action",
                "about",
                "detail",
                "hash before",
                "hash",
            ),
            [
                (
                    r["id"],
                    devices.utc(r["time"]),
                    r["actor"],
                    r["ip"],
                    r["action"],
                    r["subject"],
                    r["detail"],
                    r["prev"],
                    r["hash"],
                )
                for r in rows
            ],
        )
