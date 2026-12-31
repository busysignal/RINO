"""Remote receivers: settings sent from the dashboard, uptime, reboots, and their reports.

How a change of settings travels (docs/DEVICES.md describes it for users):

  1. A Super Admin saves a new REVISION for one site. It is never edited afterwards. State: queued.
  2. The receiver asks every 15 seconds. The answer to its heartbeat carries the revision: delivered.
  3. The receiver checks it, starts the radios with it, and reports what they are really running.
     FIRST CHECK: that report must match what was sent, value by value and by SHA-256: applied.
  4. SECOND CHECK: a later heartbeat must match again, with every radio working: confirmed.

Anything else ends as `failed`, and the receiver goes back to the settings it had. The receiver
always fetches: the server never opens a connection to a site, so no port is open there.
"""

import csv
import hashlib
import io
import json
import time

from aiohttp import web

from . import checks
from . import db as store
from .accounts import ROLE_NAMES, Problem

SLOT_S = 300  # heartbeats are counted in slots of 5 minutes
TICK_S = 15  # receivers check in this often, and the server counts itself as often
SECOND_CHECK_S = 10  # the second check of new settings comes at least this much later
OPEN_STATES = ("queued", "delivered", "applied")
NOTICE_S = 14 * 86400  # changes of settings are shown beside the map this long


# ---- settings: one agreed form, so that server and receiver can compare them ----
# receiver/rino_receiver/remote.py has the same canonical() and digest(). Keep them the same.


def canonical(s):
    """Brings settings into the one form that both sides compare.

    Args:
        s: Settings as a dictionary, from anywhere.

    Returns:
        The same with fixed keys and number types.
    """
    return {
        "sdrs": {
            name: {
                "channels": [[int(f), float(t)] for f, t in d["channels"]],
                "squelch_db": float(d["squelch_db"]),
                "gain": None if d["gain"] is None else float(d["gain"]),
                "ppm": float(d["ppm"]),
                "report_without_tone": bool(d["report_without_tone"]),
            }
            for name, d in s["sdrs"].items()
        },
        "recording": {k: float(s["recording"][k]) for k in ("pre_s", "max_s")},
    }


def digest(settings):
    """Returns the SHA-256 of settings in canonical form.

    Args:
        settings: Settings from canonical().

    Returns:
        64 hex digits.
    """
    return hashlib.sha256(
        json.dumps(settings, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def fits(channels, sample_rate):
    """Can one radio hear all of these at once? The same rule as SDR.center_hz in the receiver."""
    freqs = [f for f, _ in channels]
    if len(freqs) == 1:
        return True
    lo, hi = min(freqs), max(freqs)
    return any(
        all(20000 <= abs(f - c) <= sample_rate * 0.4 for f in freqs)
        for step in range(0, sample_rate // 2, 5000)
        for c in ((lo + hi) // 2 + step, (lo + hi) // 2 - step)
    )


def check_settings(b, limits=None, max_upload_mb=None):
    """Checks settings from a browser or a receiver.

    Raises 400 with a text that says what is wrong.
    """
    if (
        not isinstance(b, dict)
        or not isinstance(b.get("sdrs"), dict)
        or not isinstance(b.get("recording"), dict)
        or not 1 <= len(b["sdrs"]) <= store.MAX_SDRS
    ):
        raise checks.bad("the settings are not complete")
    out = {
        "sdrs": {},
        "recording": {
            "pre_s": checks.number(
                b["recording"].get("pre_s"), "seconds before a signal", 0, 5, True
            ),
            "max_s": checks.number(
                b["recording"].get("max_s"), "longest recording", 1, 36000, True
            ),
        },
    }
    for name, d in b["sdrs"].items():
        if (
            not isinstance(d, dict)
            or not isinstance(d.get("channels"), list)
            or not 1 <= len(d["channels"]) <= 20
            or not all(isinstance(c, list) and len(c) == 2 for c in d["channels"])
        ):
            raise checks.bad(f"{str(name)[:20]}: give 1 to 20 frequencies, each with its tone")
        channels = [
            [
                checks.number(f, f"{name[:20]}: frequency in Hz", 1e6, 6e9, True, whole=True),
                checks.number(t, f"{name[:20]}: tone in Hz", 60, 260, True),
            ]
            for f, t in d["channels"]
        ]
        if len({f for f, _ in channels}) != len(channels):
            raise checks.bad(f"{name[:20]}: a frequency is there twice")
        if limits is not None:
            if name not in limits:
                raise checks.bad(f"this receiver has no radio called {name[:20]}")
            if not fits(channels, limits[name]["sample_rate"]):
                raise checks.bad(
                    f"{name[:20]}: these frequencies are too far apart for one radio "
                    f"(sample rate {limits[name]['sample_rate']}). Use another radio of this site"
                )
            size = limits[name]["iq_rate"] * 4 * (out["recording"]["max_s"] + 0.1) / 1e6
            if max_upload_mb and size > max_upload_mb:
                raise checks.bad(
                    f"recordings of that length would have {size:.0f} MB, and this server accepts "
                    f"{max_upload_mb:g} MB"
                )
        out["sdrs"][name] = {
            "channels": channels,
            "squelch_db": checks.number(d.get("squelch_db"), "squelch in dB", 0.01, 60, True),
            "gain": checks.number(d.get("gain"), "gain in dB", -20, 120),
            "ppm": checks.number(d.get("ppm"), "ppm", -200, 200, True),
            "report_without_tone": checks.boolean(
                d.get("report_without_tone"), "report without tone", True
            ),
        }
    if limits is not None and set(limits) != set(out["sdrs"]):
        raise checks.bad("the settings must hold every radio of this receiver")
    return canonical(out)


def channel_text(channels):
    """Writes channels in words.

    Args:
        channels: [(frequency in Hz, tone in Hz)].
    """
    return ", ".join(f"{f / 1e6:.4f} MHz (tone {t:g})" for f, t in channels)


def changes(old, new):
    """What differs, in words. Returns (text, whether frequencies or tones changed)."""
    out, frequencies = [], False
    for name, d in new["sdrs"].items():
        was = (old or {}).get("sdrs", {}).get(name)
        if not was:
            out.append(f"{name}: {channel_text(d['channels'])}")
            frequencies = True
            continue
        if was["channels"] != d["channels"]:
            out.append(
                f"{name}: {channel_text(was['channels'])} changed to {channel_text(d['channels'])}"
            )
            frequencies = True
        for key, word in (
            ("squelch_db", "squelch"),
            ("gain", "gain"),
            ("ppm", "ppm"),
            ("report_without_tone", "report without tone"),
        ):
            if was[key] != d[key]:
                a, b = (
                    "auto"
                    if key == "gain" and v is None
                    else {True: "yes", False: "no"}.get(v, f"{v:g}")
                    if isinstance(v, bool)
                    else "auto"
                    if v is None
                    else f"{v:g}"
                    for v in (was[key], d[key])
                )
                out.append(f"{name}: {word} {a} changed to {b}")
    for key, word in (("pre_s", "seconds before a signal"), ("max_s", "longest recording")):
        a, b = (old or {}).get("recording", {}).get(key), new["recording"][key]
        if a != b:
            out.append(f"{word} {'' if a is None else f'{a:g} '}changed to {b:g}")
    return "; ".join(out), frequencies


# ---- database work ----


def event(db, site, kind, detail="", at=None):
    """Notes something that happened to a device.

    Args:
        db: Open database connection.
        site: Site ID of the receiver.
        kind: Kind of event, such as "reboot".
        detail: More about it.
        at: When, in Unix seconds, or None for now.
    """
    db.execute(
        "INSERT INTO device_events(time,site_id,kind,detail) VALUES(?,?,?,?)",
        (at or time.time(), site, kind, detail),
    )


def set_state(db, row, state, detail=""):
    """Notes the new state of a revision, in the log as well.

    Args:
        db: Open database connection.
        row: The revision.
        state: delivered, applied, confirmed, failed or superseded.
        detail: More about it.
    """
    now = time.time()
    stamp = {"delivered": "delivered", "applied": "applied", "confirmed": "confirmed"}.get(state)
    db.execute(
        f"UPDATE config_revisions SET state=?, state_at=?, detail=?{f', {stamp}=?' if stamp else ''} "
        "WHERE site_id=? AND rev=?",
        (state, now, detail, *([now] if stamp else []), row["site_id"], row["rev"]),
    )
    store.audit(
        db,
        "receiver " + row["site_id"],
        f"settings {state}",
        f"{row['site_id']} revision {row['rev']}",
        f"SHA-256 {row['sha256']}. {row['summary']}" + (f". {detail}" if detail else ""),
    )
    event(
        db,
        row["site_id"],
        "settings",
        f"revision {row['rev']} {state}" + (f": {detail}" if detail else ""),
    )


def latest_revision(db, site):
    """Returns the newest revision that counts, or None.

    Args:
        db: Open database connection.
        site: Site ID of the receiver.
    """
    return db.execute(
        """SELECT * FROM config_revisions WHERE site_id=? AND state NOT IN ('cancelled','superseded')
        ORDER BY rev DESC LIMIT 1""",
        (site,),
    ).fetchone()


def new_revision(db, site, settings, base, reason, who, max_upload_mb):
    """Saves a change that a Super Admin asked for.

    Nothing in a saved revision changes any more.
    """
    r = db.execute("SELECT * FROM receivers WHERE site_id=?", (site,)).fetchone()
    if not r:
        raise Problem(f"There is no receiver {site}.", 404)
    if r["remote_ok"] is None:
        raise Problem(
            "This receiver cannot be set from here. It needs RINO 2.0 or later, "
            "and must have connected.",
            409,
        )
    if not r["remote_ok"]:
        raise Problem(
            "This site does not allow it: [remote] allow = no in its receiver.conf.", 409
        )
    running = json.loads(r["running"])
    settings = check_settings(settings, running["limits"], max_upload_mb)
    last = (
        db.execute("SELECT MAX(rev) FROM config_revisions WHERE site_id=?", (site,)).fetchone()[0]
        or 0
    )
    if base != last:
        raise Problem(
            "Somebody else has changed these settings meanwhile. Open the device again.", 409
        )
    summary, frequencies = changes(running["settings"], settings)
    if not summary:
        raise Problem("These are the settings that the receiver is running already.")
    for old in db.execute(
        """SELECT * FROM config_revisions WHERE site_id=? AND
            state IN ('queued','delivered','applied')""",
        (site,),
    ).fetchall():
        db.execute(
            "UPDATE config_revisions SET state='superseded', state_at=? WHERE site_id=? AND rev=?",
            (time.time(), site, old["rev"]),
        )
    # A receiver can know of a higher number, when this database came from an older backup.
    rev, sha = max(last, r["config_rev"] or 0) + 1, digest(settings)
    db.execute(
        """INSERT INTO config_revisions(site_id,rev,created,author,author_role,ip,reason,settings,sha256,
        summary,frequencies,before,state,state_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,'queued',?)""",
        (
            site,
            rev,
            time.time(),
            who["name"],
            who["role"],
            store.ADDRESS.get(),
            reason,
            json.dumps(settings),
            sha,
            summary,
            int(frequencies),
            json.dumps(running["settings"]),
            time.time(),
        ),
    )
    store.audit(
        db,
        who["name"],
        "settings ordered",
        f"{site} revision {rev}",
        f"SHA-256 {sha}. {summary}. Reason: {reason}",
    )
    event(db, site, "settings", f"revision {rev} ordered: {summary}")
    return rev


def cancel_revision(db, site, who):
    """Takes back a revision that the receiver does not have yet.

    Args:
        db: Open database connection.
        site: Site ID of the receiver.
        who: The session of the Super Admin.

    Raises:
        Problem: If it is too late.
    """
    row = latest_revision(db, site)
    if not row or row["state"] != "queued":
        raise Problem("Nothing is waiting: the receiver already has its settings.", 409)
    db.execute(
        "UPDATE config_revisions SET state='cancelled', state_at=? WHERE site_id=? AND rev=?",
        (time.time(), site, row["rev"]),
    )
    store.audit(
        db, who["name"], "settings cancelled", f"{site} revision {row['rev']}", row["summary"]
    )
    event(db, site, "settings", f"revision {row['rev']} cancelled before the receiver had it")


def sync(db, site, before, h):
    """Compares what a receiver reports with what was ordered.

    Returns (command or None, busy, changed).
    """
    remote = h["remote"]
    if remote is None:  # a receiver before 2.0
        db.execute("UPDATE receivers SET remote_ok=NULL WHERE site_id=?", (site,))
        return None, False, False
    db.execute(
        "UPDATE receivers SET remote_ok=?, config_rev=?, running=? WHERE site_id=?",
        (
            int(remote["allow"]),
            remote["revision"],
            json.dumps({k: remote[k] for k in ("settings", "limits", "source")}),
            site,
        ),
    )
    row = latest_revision(db, site)
    if not row:
        return None, False, False
    result, state = remote["result"], row["state"]
    if (
        result
        and result["revision"] == row["rev"]
        and state in OPEN_STATES
        and result["state"] == "failed"
    ):
        set_state(db, row, "failed", result["detail"])
        return None, False, True
    if remote["revision"] == row["rev"]:
        # The double check: compare what is really running, not only the number of the revision.
        same = (
            remote["settings"] == json.loads(row["settings"]) and remote["sha256"] == row["sha256"]
        )
        if state in ("queued", "delivered"):
            set_state(
                db,
                row,
                *(
                    ("applied", "first check passed")
                    if same
                    else ("failed", "the receiver reports other settings than were sent")
                ),
            )
            return None, same, True
        if state == "applied":
            if not same:
                set_state(db, row, "failed", "the second check found other settings")
                return None, False, True
            if h["received"] - row["applied"] >= SECOND_CHECK_S and all(
                s["ok"] for s in h["sdrs"]
            ):
                set_state(db, row, "confirmed", "second check passed, all radios work")
                return None, False, True
            return None, True, False
        if state == "confirmed" and not same:
            set_state(
                db, row, "changed at site", "the receiver runs other settings than were confirmed"
            )
            return None, False, True
        if state == "changed at site" and same:
            set_state(db, row, "confirmed", "the receiver runs the ordered settings again")
            return None, False, True
        return None, False, False
    if (
        remote["revision"] < row["rev"]
        and remote["allow"]
        and state in (*OPEN_STATES, "confirmed")
    ):
        if state != "delivered":
            set_state(
                db,
                row,
                "delivered",
                ""
                if state == "queued"
                else f"sent again: the receiver came back with revision {remote['revision']}",
            )
        return (
            {
                "revision": row["rev"],
                "settings": json.loads(row["settings"]),
                "sha256": row["sha256"],
                "by": row["author"],
                "role": row["author_role"],
                "reason": row["reason"],
                "issued": row["created"],
            },
            True,
            state != "delivered",
        )
    return None, False, False


def record_heartbeat(db, site, before, h, address):
    """Uptime, reboots and addresses.

    Returns True when something was noted that people want to see.
    """
    now, noted = h["received"], False
    db.execute(
        """INSERT INTO heartbeats(site_id,slot,n) VALUES(?,?,1)
        ON CONFLICT(site_id,slot) DO UPDATE SET n=n+1""",
        (site, int(now // SLOT_S)),
    )
    if not before["online"]:
        gone = before["last_seen"]
        event(
            db, site, "online", f"after {duration(now - gone)}" if gone else "first contact", now
        )
        noted = True
    s = h["system"]
    if s:
        if before["boot_id"] and s["boot_id"] != before["boot_id"]:
            event(
                db,
                site,
                "reboot",
                f"the computer was started again, {duration(now - s['booted'])} ago",
                now,
            )
            store.audit(db, "receiver " + site, "device rebooted", site)
            noted = True
        elif before["boot_id"] and before["started"] and abs(s["started"] - before["started"]) > 5:
            event(db, site, "restart", "the RINO program was started again", now)
        db.execute(
            "UPDATE receivers SET boot_id=?, booted=?, started=? WHERE site_id=?",
            (s["boot_id"], s["booted"], s["started"], site),
        )
    if before["version"] and h["version"] and before["version"] != h["version"]:
        event(db, site, "version", f"{before['version']} changed to {h['version']}", now)
    if address != before["last_ip"]:
        event(db, site, "address", f"{before['last_ip'] or 'none'} changed to {address}", now)
        store.audit(
            db,
            "receiver " + site,
            "network address",
            site,
            f"now {address}, before {before['last_ip'] or 'none'}",
        )
    db.execute("UPDATE receivers SET online=1, last_ip=? WHERE site_id=?", (address, site))
    return noted


def duration(s):
    """Says in words how long something took.

    Args:
        s: Seconds.
    """
    s = max(s, 0)
    return (
        f"{s:.0f} seconds"
        if s < 120
        else f"{s / 60:.0f} minutes"
        if s < 7200
        else f"{s / 3600:.1f} hours"
        if s < 172800
        else f"{s / 86400:.1f} days"
    )


def tick(db, offline_s):
    """Every 15 seconds: counts the server's own presence, and notes which sites went offline.

    A site is measured only against the time that the server itself was running.

    Args:
        db: Open database connection.
        offline_s: Seconds without a heartbeat after which a site is offline.
    """
    now = time.time()
    db.execute(
        """INSERT INTO heartbeats(site_id,slot,n) VALUES('',?,1)
        ON CONFLICT(site_id,slot) DO UPDATE SET n=n+1""",
        (int(now // SLOT_S),),
    )
    gone = db.execute(
        "SELECT site_id, last_seen FROM receivers WHERE online=1 AND last_seen<?",
        (now - offline_s,),
    ).fetchall()
    for r in gone:
        db.execute("UPDATE receivers SET online=0 WHERE site_id=?", (r["site_id"],))
        event(db, r["site_id"], "offline", "no heartbeat since then", r["last_seen"])
    return bool(gone)


def uptime(db, days, site=None):
    """Computes the uptime of each site, or of one, in UTC days.

    Returns {site: {"pct": over the whole period or None, "days": [{"day", "pct", "online_s"}]}}.

    One missed heartbeat in 5 minutes is not counted: that is the internet, not the receiver.
    """
    first = (int(time.time() // 86400) - days + 1) * 288
    out = {}
    for r in db.execute(
        f"""
            WITH born AS (SELECT site_id, MIN(slot) AS slot FROM heartbeats WHERE site_id<>'' GROUP BY site_id)
            SELECT b.site_id, s.slot/288 AS day, SUM(s.n) AS want, SUM(MIN(s.n, COALESCE(h.n + 1, 0))) AS got
            FROM born b JOIN heartbeats s ON s.site_id='' AND s.slot>=MAX(b.slot, ?)
            LEFT JOIN heartbeats h ON h.site_id=b.site_id AND h.slot=s.slot
            {"WHERE b.site_id=?" if site else ""} GROUP BY b.site_id, day ORDER BY day""",
        (first, *([site] if site else [])),
    ):
        u = out.setdefault(r["site_id"], {"want": 0, "got": 0, "days": []})
        u["want"] += r["want"]
        u["got"] += r["got"]
        u["days"].append(
            {
                "day": time.strftime("%Y-%m-%d", time.gmtime(r["day"] * 86400)),
                "pct": round(100 * r["got"] / r["want"], 2),
                "online_s": r["got"] * TICK_S,
                "measured_s": r["want"] * TICK_S,
            }
        )
    return {
        k: {"pct": round(100 * u["got"] / u["want"], 2), "days": u["days"]} for k, u in out.items()
    }


def notices(db, mobile=False):
    """Changes of settings, for everybody who sees the map.

    Without names: those are in the device's own page.

    Args:
        db: Open database connection.
        mobile: 3.2: whether to include mobile receivers.
    """
    return [
        dict(r)
        for r in db.execute(
            """SELECT site_id, rev, created, state, state_at, summary, frequencies
        FROM config_revisions WHERE created>? AND state NOT IN ('cancelled','superseded')
        AND (? OR site_id NOT IN (SELECT site_id FROM receivers WHERE mobile=1))
        ORDER BY created DESC LIMIT 20""",
            (time.time() - NOTICE_S, int(mobile)),
        )
    ]


def prune(db, days):
    """Deletes heartbeats that are older than the settings keep.

    Args:
        db: Open database connection.
        days: How many days are kept.
    """
    old = time.time() - days * 86400
    db.execute("DELETE FROM heartbeats WHERE slot<?", (int(old // SLOT_S),))


def device_alerts(db):
    """Reboots, failed changes and the like, for the Health section."""
    out, now = [], time.time()
    for r in db.execute(
        """SELECT site_id, COUNT(*) AS n, MAX(time) AS last FROM device_events
            WHERE kind='reboot' AND time>? GROUP BY site_id""",
        (now - 86400,),
    ):
        out.append(
            f"{r['site_id']} rebooted {'once' if r['n'] == 1 else str(r['n']) + ' times'} in the last 24 hours, "
            f"most recently {duration(now - r['last'])} ago."
        )
    for r in db.execute(
        """SELECT site_id, COUNT(*) AS n FROM device_events
            WHERE kind='restart' AND time>? GROUP BY site_id HAVING n>=3""",
        (now - 86400,),
    ):
        out.append(
            f"{r['site_id']}: the RINO program was started again {r['n']} times in the last 24 hours."
        )
    for (site,) in db.execute("SELECT site_id FROM receivers ORDER BY site_id").fetchall():
        c = latest_revision(db, site)
        if not c:
            continue
        name = f"{site}: settings revision {c['rev']}"
        if c["state"] == "failed":
            out.append(f"{name} failed: {c['detail']}. The receiver kept its earlier settings.")
        elif c["state"] == "changed at site":
            out.append(
                f"{name} is no longer what the receiver runs. Somebody changed it at the site."
            )
        elif c["state"] in OPEN_STATES and now - c["state_at"] > 600:
            out.append(
                f"{name} has been {c['state']} for {duration(now - c['state_at'])}, and is not confirmed."
            )
    return out


def details(db, site, days, with_addresses):
    """Collects everything about one device.

    Args:
        db: Open database connection.
        site: Site ID of the receiver.
        days: How many days back.
        with_addresses: Whether to include IP addresses: only for Super Admins.

    Returns:
        A dictionary for the web page.

    Raises:
        Problem: If there is no such receiver.
    """
    r = next((r for r in store.receivers(db) if r["site_id"] == site), None)
    if not r:
        raise Problem(f"There is no receiver {site}.", 404)
    raw = db.execute("SELECT * FROM receivers WHERE site_id=?", (site,)).fetchone()
    running = json.loads(raw["running"]) if raw["running"] else None
    since = time.time() - days * 86400
    hidden = "" if with_addresses else " AND kind<>'address'"
    out = {
        "receiver": r,
        "uptime": uptime(db, days, site).get(site),
        "booted": raw["booted"],
        "started": raw["started"],
        "remote": {None: "unknown", 0: "refused", 1: "allowed"}[raw["remote_ok"]],
        "running": running,
        "revision": raw["config_rev"] or 0,
        "base": db.execute(
            "SELECT COALESCE(MAX(rev), 0) FROM config_revisions WHERE site_id=?", (site,)
        ).fetchone()[0],
        "reboots": db.execute(
            "SELECT COUNT(*) FROM device_events WHERE site_id=? AND kind='reboot' AND time>?",
            (site, since),
        ).fetchone()[0],
        "events": [
            dict(e)
            for e in db.execute(
                f"""SELECT time, kind, detail FROM device_events
               WHERE site_id=? AND time>?{hidden} ORDER BY time DESC, id DESC LIMIT 500""",
                (site, since),
            )
        ],
        "revisions": [],
    }
    # Every revision ever ordered, newest first.
    for c in db.execute(
        "SELECT * FROM config_revisions WHERE site_id=? ORDER BY rev DESC LIMIT 100", (site,)
    ):
        c = {**dict(c), "settings": json.loads(c["settings"]), "before": json.loads(c["before"])}
        if not with_addresses:
            del c["ip"]
        out["revisions"].append(c)
    if with_addresses:
        out["address"] = raw["last_ip"]
    if raw["mobile"]:  # 3.2
        from .trails import listing

        out["trails"], out["trail_wanted"] = listing(db, site), raw["trail_wanted"]
    return out


def table(name, head, rows):
    """A CSV download. Cells that a spreadsheet could take for a formula are made harmless."""

    def cell(v):
        """Writes a cell so that no spreadsheet takes it for a formula.

        Args:
            v: The value.
        """
        v = "" if v is None else str(v)
        return (
            "'" + v if v and v[0] in "=+-@\t\r" and not v[1:].replace(".", "", 1).isdigit() else v
        )

    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(head)
    w.writerows([cell(v) for v in r] for r in rows)
    return web.Response(
        body=("\ufeff" + out.getvalue()).encode(),
        headers={
            "Content-Type": "text/csv; charset=utf-8",
            "Content-Disposition": f'attachment; filename="{name}.csv"',
        },
    )


def utc(t):
    """Writes a time as ISO 8601 in UTC, or nothing for None.

    Args:
        t: Unix seconds.
    """
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t)) if t else ""


def report_days(request):
    """Reads ?days= of an address.

    Args:
        request: The HTTP request.

    Returns:
        From 1 to 400.

    Raises:
        HTTPBadRequest: If it is not a number.
    """
    try:
        return min(max(int(request.query.get("days", 30)), 1), 400)
    except ValueError:
        raise checks.bad("days must be a number") from None


# ---- web ----


EXPORT = (
    "site ID",
    "name",
    "state",
    "last contact (UTC)",
    "trust",
    "reason",
    "latitude",
    "longitude",
    "reported latitude",
    "reported longitude",
    "RINO version",
    "SDRs",
    "SDRs working",
    "listening on",
    "problems",
    "online in 30 days (percent)",
    "reboots in 30 days",
    "computer running since (UTC)",
    "RINO running since (UTC)",
    "temperature (C)",
    "free disk space (GB)",
    "clock off by (s)",
    "recordings waiting",
    "settings revision",
    "settings state",
    "added (UTC)",
    "network address",
)


def export_rows(db, now, offline_s, with_addresses):
    """2.2: collects the lines of the CSV file with all receivers, in the order of EXPORT.

    Args:
        db: Open database connection.
        now: The present time, in Unix seconds.
        offline_s: Seconds without a heartbeat after which a site is offline.
        with_addresses: Whether to include IP addresses: only for Super Admins.

    Returns:
        A list of lists.
    """
    up, out = uptime(db, 30), []
    for r in store.receivers(db):
        site, health, seen = r["site_id"], r["health"], r["last_seen"]
        raw = db.execute("SELECT * FROM receivers WHERE site_id=?", (site,)).fetchone()
        c, u = latest_revision(db, site), up.get(site)
        reboots = db.execute(
            "SELECT COUNT(*) FROM device_events WHERE site_id=? AND kind='reboot' AND time>?",
            (site, now - 30 * 86400),
        ).fetchone()[0]
        state = (
            "never connected" if not seen else "online" if now - seen < offline_s else "offline"
        )
        row = [
            site,
            r["name"],
            state,
            utc(seen),
            r["status"],
            r["reason"],
            r["lat"],
            r["lon"],
            r["reported"]["lat"],
            r["reported"]["lon"],
            r["version"],
            len(r["sdrs"]),
            sum(bool(s["ok"]) for s in r["sdrs"]),
            "; ".join(
                f"{s['name']}: "
                + channel_text([(x["frequency"], x["ctcss"]) for x in s["channels"]])
                for s in r["sdrs"]
            ),
            "; ".join(f"{s['name']}: {s['error']}" for s in r["sdrs"] if s["error"]),
            u["pct"] if u else "",
            reboots,
            utc(raw["booted"]),
            utc(raw["started"]),
            health.get("temperature_c"),
            round(health["disk_free"] / 1e9, 1) if health.get("disk_free") else "",
            r["clock_error"],
            health.get("queue_pending"),
            c["rev"] if c else "",
            c["state"] if c else "",
            utc(raw["created"]),
        ]
        out.append(row + ([raw["last_ip"]] if with_addresses else []))
    return out


class Devices:
    """The part of the server that manages remote receivers. Mixed into Server."""

    def device_routes(self):
        """Lists the addresses that this part answers."""
        return [
            web.get("/devices", self.page("devices.html")),
            web.get("/api/devices", self.devices),
            web.get("/api/devices.csv", self.devices_export),
            web.get("/api/device/{site}", self.device),
            web.get("/api/device/{site}/report.csv", self.device_report),
            web.post("/api/admin/device/{site}/settings", self.device_settings),
            web.post("/api/admin/device/{site}/cancel", self.device_cancel),
        ]

    async def devices(self, request):
        """Answers the list of all devices, with uptime and settings.

        Args:
            request: The HTTP request.
        """
        days = report_days(request)
        admin = request["session"]["role"] == "admin"

        def work(db):
            """Reads it from the database.

            Args:
                db: Open database connection.
            """
            up, rows = uptime(db, days), store.receivers(db)
            for r in rows:
                raw = db.execute(
                    "SELECT * FROM receivers WHERE site_id=?", (r["site_id"],)
                ).fetchone()
                c = latest_revision(db, r["site_id"])
                r.update(
                    uptime=up.get(r["site_id"]),
                    booted=raw["booted"],
                    remote_ok=raw["remote_ok"],
                    config=c and {k: c[k] for k in ("rev", "state", "state_at", "summary")},
                    reboots=db.execute(
                        """SELECT COUNT(*) FROM device_events WHERE site_id=? AND kind='reboot'
                            AND time>?""",
                        (r["site_id"], time.time() - days * 86400),
                    ).fetchone()[0],
                )
                if admin:
                    r["address"] = raw["last_ip"]
            return rows

        rows = await self.read(work)
        return web.json_response(
            {
                "brand": self.cfg.brand,
                "title": self.cfg.title,
                "offline_s": self.offline_s(),
                "user": request["user"],
                "admin": admin,
                "pages": [{"path": "/analysis", "name": "Signal Analysis"}],
                "days": days,
                "time": time.time(),
                "keep_days": self.cfg.heartbeat_keep_days,
                "devices": rows,
                "alerts": (await self.health_data())["alerts"],
            }
        )

    async def devices_export(self, request):
        """2.2: sends everything known about the receivers as a CSV file, one line for each.

        Args:
            request: The HTTP request.
        """
        admin = request["session"]["role"] == "admin"
        now, offline_s = time.time(), self.offline_s()
        rows = await self.read(lambda db: export_rows(db, now, offline_s, admin))
        await self.write(store.audit, request["user"], "report downloaded", "all receivers")
        head = [name for name in EXPORT if admin or name != "network address"]
        return table(f"RINO_{time.strftime('%Y-%m-%d')}_receivers", head, rows)

    async def device(self, request):
        """Answers everything about one device.

        Args:
            request: The HTTP request.
        """
        s = request["session"]
        d = await self.read(
            details, request.match_info["site"], report_days(request), s["role"] == "admin"
        )
        return web.json_response({**d, "offline_s": self.offline_s()})

    async def device_report(self, request):
        """Sends a report as a CSV file, and notes in the log who took it.

        Args:
            request: The HTTP request.
        """
        site, days, kind = (
            request.match_info["site"],
            report_days(request),
            request.query.get("kind", "uptime"),
        )
        admin = request["session"]["role"] == "admin"
        d = await self.read(details, site, days, admin)
        # Each kind of report has columns of its own.
        if kind == "uptime":
            head = ("day (UTC)", "uptime percent", "seconds online", "seconds measured")
            rows = [
                (u["day"], u["pct"], u["online_s"], u["measured_s"])
                for u in (d["uptime"] or {"days": []})["days"]
            ]
        elif kind == "events":
            head = ("time (UTC)", "event", "detail")
            rows = [(utc(e["time"]), e["kind"], e["detail"]) for e in d["events"]]
        elif kind == "settings":
            head = (
                "revision",
                "ordered (UTC)",
                "by",
                "role",
                *(("address",) if admin else ()),
                "reason",
                "change",
                "state",
                "state since (UTC)",
                "delivered (UTC)",
                "first check (UTC)",
                "confirmed (UTC)",
                "detail",
                "SHA-256",
            )
            rows = [
                (
                    c["rev"],
                    utc(c["created"]),
                    c["author"],
                    ROLE_NAMES.get(c["author_role"], c["author_role"]),
                    *((c["ip"],) if admin else ()),
                    c["reason"],
                    c["summary"],
                    c["state"],
                    utc(c["state_at"]),
                    utc(c["delivered"]),
                    utc(c["applied"]),
                    utc(c["confirmed"]),
                    c["detail"],
                    c["sha256"],
                )
                for c in d["revisions"]
            ]
        else:
            raise checks.bad("kind must be uptime, events or settings")
        await self.write(
            store.audit, request["user"], "report downloaded", site, f"{kind}, {days} days"
        )
        return table(f"RINO_{time.strftime('%Y-%m-%d')}_{site}_{kind}_{days}_days", head, rows)

    async def device_settings(self, request):
        """Only for Super Admins with a fresh check: see authorize()."""
        b, site = await self.json_body(request), request.match_info["site"]
        reason = (checks.text(b.get("reason"), "reason", 300) or "").strip()
        if len(reason) < 3:
            raise Problem("Say why. It becomes part of the record.")
        base = checks.number(b.get("base"), "base", 0, 1e9, True, whole=True)
        rev = await self.write(
            new_revision,
            site,
            b.get("settings"),
            base,
            reason,
            request["session"],
            self.cfg.max_upload_mb,
        )
        self.settings_changed()
        return web.json_response({"ok": True, "revision": rev})

    async def device_cancel(self, request):
        """Takes back settings that are still waiting.

        Args:
            request: The HTTP request.
        """
        await self.write(cancel_revision, request.match_info["site"], request["session"])
        self.settings_changed()
        return web.json_response({"ok": True})
