"""2.6: the Signal Analysis page: which recordings may come from the same transmitter?

Only Super Admins and Super Users can see it. To everybody else, its addresses do not exist: see
Accounts.authorize().

Three things are kept apart:
  what was measured    the fingerprint of each recording, made by the client. It never changes by hand
  what is suggested    worked out from the fingerprints each time, see match.py. Never stored
  what people decided  marks, labels, transmitters and their members. Every change is in the log
"""

import asyncio
import json
import os
import re
import secrets
import time

import numpy as np
from aiohttp import web

from . import __version__, checks, match
from . import db as store
from .accounts import Problem, fail
from .storage import BYTES, DATA, KEYUP, META, file_sha256, keyup_meta, tar_stream

PAGE = 100  # recordings in one answer
FREE, KNOWN, MOST = 500, 8, 1000  # transmissions compared: free ones, for each transmitter, in all
ERROR_DAYS, ERROR_ROWS = 30, 6000  # readings from which the errors of the SDRs are worked out
NOTICE_S = 7 * 86400
MARKS = {"": "no mark", "ok": "Known OK", "interference": "Possible interference"}
EXPORT_MOST, EXPORT_S = 5000, 3600
IMPORT_BYTES, IMPORT_GROUPS = 900_000, 500
PART_MB = (30, 100, 400)
FIELDS = (
    "id guid tx_id site_id site_name sdr frequency start end duration ctcss_expected ctcss_measured "
    "snr_avg_db snr_max_db offset_hz lost_ms incomplete iq_rate iq_state iq_bytes keyup_state keyup_bytes "
    "mark test_radio archived"
).split()


def row_of(r):
    """Turns a recording from the database into what the page gets.

    Args:
        r: Its row, joined with its transmitter.

    Returns:
        A dictionary.
    """
    return {
        **{k: r[k] for k in FIELDS},
        "print": json.loads(r["print"]) if r["print"] else None,
        "transmitter": r["code"],
        "transmitter_name": r["name"],
        "versions": r["versions"],
        # 3.0: somebody put it with its transmitter when it had another fingerprint.
        "outdated": bool(r["added"] and r["versions"] > 1 and (r["print_at"] or 0) > r["added"]),
    }


ROWS = """SELECT r.*, t.frequency, x.code, x.name, m.added,
    (SELECT COUNT(*) FROM prints p WHERE p.reception_id=r.id) AS versions FROM receptions r
    JOIN transmissions t ON t.id=r.tx_id
    LEFT JOIN members m ON m.reception_id=r.id LEFT JOIN transmitters x ON x.id=m.transmitter_id
    WHERE r.guid IS NOT NULL AND r.active=0"""


def condition(q):
    """Turns the filters of the page into a condition. Recordings from before 2.5 are never listed.

    Args:
        q: The filters, as text or numbers.

    Returns:
        (condition in SQL, values for the ? in it).

    Raises:
        HTTPBadRequest: If a filter is wrong.
    """
    where, args = "", []
    try:
        for key, sql, kind in (
            ("from", "r.start>=?", float),
            ("to", "r.start<?", float),
            ("before", "r.start<?", float),
            ("frequency", "t.frequency=?", int),
            ("site", "r.site_id=?", str),
            ("transmitter", "x.code=?", str),
        ):
            if q.get(key) not in (None, ""):
                where += " AND " + sql
                args.append(kind(q[key]))
    except (ValueError, OverflowError, TypeError):
        raise checks.bad("bad filter") from None
    mark = q.get("mark") or ""
    known = {
        "": "",
        "none": " AND r.mark='' AND r.test_radio=''",
        "ok": " AND r.mark='ok'",
        "interference": " AND r.mark='interference'",
        "test": " AND r.test_radio<>''",
        "archived": f" AND r.archived IS NOT NULL AND {BYTES}>0",
        "held": " AND r.iq_state='held'",
    }
    if mark not in known:
        raise checks.bad("bad filter")
    return where + known[mark], args


def compare_all(db):
    """Compares the newest transmissions with each other and with the known transmitters.

    Args:
        db: Open database connection.

    Returns:
        A dictionary with the suggested groups, and with the errors of the SDRs.
    """
    # What each SDR itself adds to the frequency.
    now = time.time()
    readings = []
    for r in db.execute(
        """SELECT r.tx_id, r.site_id, r.sdr, t.frequency, json_extract(r.print,'$.offset_hz') AS o
        FROM receptions r JOIN transmissions t ON t.id=r.tx_id
        WHERE r.print IS NOT NULL AND r.start>? ORDER BY r.start DESC LIMIT ?""",
        (now - ERROR_DAYS * 86400, ERROR_ROWS),
    ):
        if r["o"] is not None:
            sdr = f"{r['site_id']}/{r['sdr']}"
            readings.append((r["tx_id"], sdr, r["o"] / r["frequency"] * 1e6))
    errors = match.sdr_errors(readings)
    # The newest free transmissions, and the newest ones of each transmitter.
    free = [
        r[0]
        for r in db.execute(
            """SELECT r.tx_id FROM receptions r LEFT JOIN members m ON m.reception_id=r.id
            WHERE r.print IS NOT NULL GROUP BY r.tx_id HAVING COUNT(m.reception_id)=0
            ORDER BY MAX(r.start) DESC LIMIT ?""",
            (FREE,),
        )
    ]
    known = {}
    for r in db.execute(
        """SELECT m.transmitter_id AS x, r.tx_id FROM members m JOIN receptions r ON r.id=m.reception_id
        WHERE r.print IS NOT NULL GROUP BY 1, 2 ORDER BY MAX(r.start) DESC"""
    ):
        if sum(v == r["x"] for v in known.values()) < KNOWN and r["tx_id"] not in known:
            known[r["tx_id"]] = r["x"]
    chosen = (list(known) + free)[:MOST]
    rows = {}
    for i in range(0, len(chosen), 500):
        part = chosen[i : i + 500]
        for r in db.execute(
            f"{ROWS} AND r.print IS NOT NULL AND r.tx_id IN ({','.join('?' * len(part))})", part
        ):
            rows.setdefault(r["tx_id"], []).append(row_of(r))
    ids, items = [], []
    for tx in chosen:
        item = match.combine(
            [
                {
                    "sdr": f"{r['site_id']}/{r['sdr']}",
                    "frequency": r["frequency"],
                    "snr": r["snr_avg_db"],
                    "print": r["print"],
                }
                for r in rows.get(tx, [])
            ]
            or [{"print": None, "snr": None, "sdr": "", "frequency": 0}],
            errors,
        )
        if item:
            ids.append(tx)
            items.append(item)
    out = {
        "groups": [],
        "sdrs": {
            s: {"ppm": round(e, 2), "sd": round(sd, 2), "group": g}
            for s, (e, sd, g) in errors.items()
        },
        "compared": len(items),
    }
    if len(items) < 2:
        return out
    at = {tx: i for i, tx in enumerate(ids)}
    apart = [
        (at[r["a"]], at[r["b"]])
        for r in db.execute("SELECT a, b FROM separated")
        if r["a"] in at and r["b"] in at
    ]
    score, parts = match.compare(items)
    start = [known.get(tx) for tx in ids]
    names = {r["id"]: dict(r) for r in db.execute("SELECT id, code, name FROM transmitters")}
    for g in match.groups(score, start, apart):
        new = [i for i in g if start[i] is None]
        old = [i for i in g if start[i] is not None]
        if not new or len(g) < 2:
            continue
        others = old or new
        pairs = [float(score[i, j]) for i in new for j in others if i != j]
        why = {}
        for i in new[:20]:
            for x in match.reasons(parts, i, [j for j in others if j != i][:20]):
                why.setdefault(x["name"], []).append(x["weight"])
        x = names.get(start[old[0]]) if old else None
        out["groups"].append(
            {
                "transmitter": x and x["code"],
                "name": x["name"] if x else "",
                "score": round(float(np.mean(pairs)), 3),
                "why": sorted(
                    ({"name": k, "weight": round(float(np.mean(v)), 1)} for k, v in why.items()),
                    key=lambda w: -abs(w["weight"]),
                ),
                "transmissions": [
                    {
                        "tx_id": ids[i],
                        "start": min(r["start"] for r in rows[ids[i]]),
                        "frequency": rows[ids[i]][0]["frequency"],
                        "duration": max(r["duration"] or 0 for r in rows[ids[i]]),
                        "sites": sorted({r["site_id"] for r in rows[ids[i]]}),
                        "marks": sorted({r["mark"] for r in rows[ids[i]] if r["mark"]}),
                        "ids": [r["id"] for r in rows[ids[i]]],
                    }
                    for i in sorted(new, key=lambda i: -rows[ids[i]][0]["start"])
                ],
            }
        )
    out["groups"].sort(key=lambda g: (g["transmitter"] is None, -len(g["transmissions"])))
    return out


def transmitters(db):
    """Lists the transmitters with what belongs to them.

    Args:
        db: Open database connection.
    """
    return [
        dict(r)
        for r in db.execute(
            """SELECT x.id, x.code, x.name, x.note, x.created, x.created_by,
            COUNT(r.id) AS recordings, COUNT(DISTINCT r.tx_id) AS transmissions,
            COUNT(DISTINCT r.site_id) AS sites, MIN(r.start) AS first, MAX(r.start) AS last,
            COALESCE(SUM(r.mark='interference'), 0) AS interference, COALESCE(SUM(r.mark='ok'), 0) AS ok,
            GROUP_CONCAT(DISTINCT t.frequency) AS frequencies
            FROM transmitters x LEFT JOIN members m ON m.transmitter_id=x.id
            LEFT JOIN receptions r ON r.id=m.reception_id LEFT JOIN transmissions t ON t.id=r.tx_id
            GROUP BY x.id ORDER BY last DESC"""
        )
    ]


def new_transmitter(db, actor):
    """Makes a transmitter with a short ID that is not in use.

    Args:
        db: Open database connection.
        actor: Who does it.

    Returns:
        (its number, its short ID).
    """
    while True:
        code = "TX-" + secrets.token_hex(2).upper()
        if not db.execute("SELECT 1 FROM transmitters WHERE code=?", (code,)).fetchone():
            break
    n = db.execute(
        "INSERT INTO transmitters(code,created,created_by) VALUES(?,?,?)",
        (code, time.time(), actor),
    ).lastrowid
    return n, code


def find_transmitter(db, code):
    """Finds a transmitter by its short ID.

    Args:
        db: Open database connection.
        code: Such as TX-7F3A.

    Raises:
        HTTPBadRequest: If there is none.
    """
    x = db.execute("SELECT * FROM transmitters WHERE code=?", (str(code),)).fetchone()
    if not x:
        raise checks.bad("There is no transmitter with this ID.")
    return x


def add_members(db, actor, number, ids, import_id=None):
    """Puts recordings into a transmitter. Those that belong to another one move.

    Args:
        db: Open database connection.
        actor: Who does it.
        number: Number of the transmitter.
        ids: IDs of the recordings.
        import_id: Number of the results file that it comes from, or None.
    """
    now = time.time()
    db.executemany(
        """INSERT INTO members VALUES(?,?,?,?,?) ON CONFLICT(reception_id) DO UPDATE SET
        transmitter_id=excluded.transmitter_id, added=excluded.added, added_by=excluded.added_by,
        import_id=excluded.import_id""",
        [(i, number, now, actor, import_id) for i in ids],
    )
    drop_empty(db, actor)


def drop_empty(db, actor):
    """Deletes transmitters without recordings.

    Args:
        db: Open database connection.
        actor: Who caused it, for the log.
    """
    for x in db.execute(
        "SELECT * FROM transmitters WHERE id NOT IN (SELECT transmitter_id FROM members)"
    ).fetchall():
        db.execute("DELETE FROM transmitters WHERE id=?", (x["id"],))
        store.audit(db, actor, "transmitter removed", x["code"], "no recordings are left in it")


def separate(db, actor, txs):
    """Notes that transmissions do not belong together, so that this is not suggested again.

    Args:
        db: Open database connection.
        actor: Who says so.
        txs: Numbers of the transmissions: each one against each other one.
    """
    txs, now = sorted(set(txs)), time.time()
    db.executemany(
        "INSERT OR IGNORE INTO separated VALUES(?,?,?,?)",
        [(a, b, now, actor) for k, a in enumerate(txs) for b in txs[k + 1 :]],
    )


class Analysis:
    """The part of the server behind the Signal Analysis page."""

    analysis_version, analysis_cache = 0, None
    exports = None

    def analysis_routes(self):
        """Returns the addresses of this part."""
        return [
            web.get("/analysis", self.page("analysis.html")),
            web.get("/api/analysis", self.analysis_list),
            web.get("/api/analysis/groups", self.analysis_groups),
            web.post("/api/analysis/mark", self.analysis_mark),
            web.post("/api/analysis/transmitter", self.analysis_transmitter),
            web.post("/api/analysis/export", self.analysis_export),
            web.get("/api/analysis/export/{key}/{part:\\d+}", self.analysis_part),
            web.get("/api/analysis/recording/{id}", self.analysis_download),
            web.post("/api/analysis/import", self.analysis_import),
            web.post("/api/analysis/decide", self.analysis_decide),
            web.get("/api/analysis/prints/{id}", self.analysis_prints),
            web.post("/api/analysis/prints", self.analysis_use_print),
        ]

    async def analysis_prints(self, request):
        """3.0: lists all fingerprints that a recording ever had.

        Args:
            request: The HTTP request.
        """
        rx = request.match_info["id"]
        found = await self.read(
            lambda db: [
                dict(r)
                for r in db.execute(
                    """SELECT p.n, p.v, p.input, p.software, p.came, p.print=r.print AS used
                    FROM prints p JOIN receptions r ON r.id=p.reception_id
                    WHERE p.reception_id=? ORDER BY p.n DESC""",
                    (rx,),
                )
            ]
        )
        return web.json_response({"prints": found})

    async def analysis_use_print(self, request):
        """3.0: takes an earlier fingerprint into use again. It becomes the newest line of the history.

        Args:
            request: The HTTP request.
        """
        b, me = await self.json_body(request), request["user"]
        rx, n = str(b.get("id") or "")[:80], b.get("n")

        def work(db):
            """Copies it.

            Args:
                db: Open database connection.
            """
            r = db.execute(
                "SELECT print FROM prints WHERE reception_id=? AND n=?",
                (rx, n if type(n) is int else 0),
            ).fetchone()
            if not r:
                raise Problem("There is no such fingerprint.", 404)
            if not store.add_print(db, rx, json.loads(r["print"]), f"version {n}, chosen by {me}"):
                raise Problem("This one is in use already.", 409)
            store.audit(db, me, "fingerprint chosen", rx, f"version {n}")

        await self.write(work)
        self.prints_changed()
        return web.json_response({"ok": True})

    def prints_changed(self):
        """Something changed that can change the suggestions."""
        self.analysis_version += 1

    async def analysis_list(self, request):
        """Answers the recordings that fit the filters, newest first, and what the page needs else.

        Args:
            request: The HTTP request.
        """
        where, args = condition(request.query)

        def work(db):
            """Collects everything in one go.

            Args:
                db: Open database connection.
            """
            rows = [
                row_of(r)
                for r in db.execute(
                    f"{ROWS}{where} ORDER BY r.start DESC LIMIT ?", (*args, PAGE + 1)
                )
            ]
            count = db.execute(f"SELECT COUNT(*) FROM ({ROWS}{where})", args).fetchone()[0]
            used, protected, archive = self.storage.usage(db)
            return {
                "recordings": rows[:PAGE],
                "more": len(rows) > PAGE,
                "count": count,
                "waiting": db.execute(
                    "SELECT COUNT(*) FROM receptions WHERE guid IS NOT NULL AND active=0 AND print IS NULL"
                ).fetchone()[0],
                "sites": [
                    r[0]
                    for r in db.execute(
                        "SELECT DISTINCT site_id FROM receptions WHERE guid IS NOT NULL ORDER BY 1"
                    )
                ],
                "frequencies": [
                    r[0]
                    for r in db.execute(
                        """SELECT DISTINCT t.frequency FROM transmissions t JOIN receptions r ON r.tx_id=t.id
                        WHERE r.guid IS NOT NULL ORDER BY 1"""
                    )
                ],
                "transmitters": transmitters(db),
                "storage": {
                    "used": sum(used.values()),
                    "budget": self.storage.budget,
                    "protected": protected,
                    "archive": archive,
                    "archive_budget": self.storage.archive_budget,
                    "archive_days": self.storage.archive_s / 86400,
                },
                "imports": [
                    {
                        **{k: r[k] for k in ("id", "time", "by", "name")},
                        "body": json.loads(r["body"]),
                        "decided": json.loads(r["decided"]),
                    }
                    for r in db.execute("SELECT * FROM imports ORDER BY id DESC LIMIT 5")
                ],
            }

        answer = await self.read(work)
        return web.json_response(
            {
                "brand": self.cfg.brand,
                "user": request["user"],
                "admin": request["session"]["role"] == "admin",
                **answer,
            }
        )

    async def analysis_groups(self, request):
        """Answers the suggested groups, and what is new from transmitters with interference.

        Args:
            request: The HTTP request.
        """
        # Worked out once for each change, however many people look at it.
        if not self.analysis_cache or self.analysis_cache[0] != self.analysis_version:
            version = self.analysis_version
            task = asyncio.ensure_future(self.read(compare_all))
            self.analysis_cache = (version, task)
        version, task = self.analysis_cache
        try:
            found = await asyncio.shield(task)
        except Exception:
            self.analysis_cache = None
            raise
        bad = await self.read(
            lambda db: {r["code"]: r["name"] for r in transmitters(db) if r["interference"]}
        )
        now = time.time()
        return web.json_response(
            {
                **found,
                "groups": found["groups"][:60],
                "more_groups": max(len(found["groups"]) - 60, 0),
                "notices": [
                    {
                        **t,
                        "transmitter": g["transmitter"],
                        "name": bad[g["transmitter"]],
                        "score": g["score"],
                    }
                    for g in found["groups"]
                    if g["transmitter"] in bad
                    for t in g["transmissions"]
                    if now - t["start"] < NOTICE_S
                ][:20],
            }
        )

    @staticmethod
    def recording_ids(b, most=1000):
        """Reads a list of recordings from a request.

        Args:
            b: The body of the request.
            most: How many it may have.

        Raises:
            HTTPBadRequest: If it is something else, or empty.
        """
        ids = b.get("ids")
        if (
            not isinstance(ids, list)
            or not 0 < len(ids) <= most
            or not all(isinstance(i, str) and len(i) < 200 for i in ids)
        ):
            raise checks.bad(f"Choose from 1 to {most} recordings.")
        return list(dict.fromkeys(ids))

    @staticmethod
    def existing(db, ids):
        """Finds recordings, and makes sure that all of them are there.

        Args:
            db: Open database connection.
            ids: Their IDs.

        Returns:
            Their rows.

        Raises:
            HTTPBadRequest: If one is missing.
        """
        rows = []
        for i in range(0, len(ids), 500):
            part = ids[i : i + 500]
            rows += db.execute(
                f"{ROWS} AND r.id IN ({','.join('?' * len(part))})", part
            ).fetchall()
        if len(rows) != len(ids):
            raise checks.bad("One of these recordings does not exist, or is still going on.")
        return rows

    async def analysis_mark(self, request):
        """Marks recordings, or labels them as those of a test radio. Only these, no others.

        Args:
            request: The HTTP request.
        """
        b, me = await self.json_body(request), request["user"]
        ids = self.recording_ids(b)
        mark, radio = b.get("mark"), checks.text(b.get("test_radio"), "test_radio", 40)
        if mark is None and radio is None or mark is not None and mark not in MARKS:
            raise checks.bad("Unknown mark.")

        def work(db):
            """Stores it, with an entry in the log for each recording that changes.

            Args:
                db: Open database connection.
            """
            changed = 0
            for r in self.existing(db, ids):
                for column, value, words in (
                    ("mark", mark, MARKS.get(mark)),
                    ("test_radio", radio if radio is None else radio.strip(), radio),
                ):
                    if value is None or r[column] == value:
                        continue
                    db.execute(f"UPDATE receptions SET {column}=? WHERE id=?", (value, r["id"]))
                    store.audit(
                        db,
                        me,
                        "recording marked" if column == "mark" else "test radio",
                        r["id"],
                        words or "label removed",
                    )
                    changed += 1
            return changed

        n = await self.write(work)
        return web.json_response({"ok": True, "count": n})

    async def analysis_transmitter(self, request):
        """Everything that people decide about transmitters.

        Args:
            request: The HTTP request.
        """
        b, me = await self.json_body(request), request["user"]
        action = b.get("action")

        def work(db):
            """Does it, with entries in the log.

            Args:
                db: Open database connection.

            Returns:
                The short ID that it is about, or an empty text.
            """
            if action in ("create", "add", "remove", "separate"):
                rows = self.existing(db, self.recording_ids(b))
                ids = [r["id"] for r in rows]
                n = f"{len(ids)} recordings: {', '.join(ids[:5])}"
            if action == "create":
                number, code = new_transmitter(db, me)
                store.audit(db, me, "transmitter created", code, n)
                add_members(db, me, number, ids)
                return code
            if action == "add":
                x = find_transmitter(db, b.get("code"))
                store.audit(db, me, "recordings added", x["code"], n)
                add_members(db, me, x["id"], ids)
                return x["code"]
            if action == "remove":
                for code in sorted({r["code"] for r in rows if r["code"]}):
                    store.audit(db, me, "recordings removed", code, n)
                    # What was taken out is not suggested for this transmitter again.
                    rest = [
                        r[0]
                        for r in db.execute(
                            """SELECT DISTINCT r.tx_id FROM members m JOIN receptions r ON r.id=m.reception_id
                            JOIN transmitters x ON x.id=m.transmitter_id WHERE x.code=? ORDER BY r.start DESC
                            LIMIT 50""",
                            (code,),
                        )
                    ]
                    out = {r["tx_id"] for r in rows if r["code"] == code}
                    now = time.time()
                    db.executemany(
                        "INSERT OR IGNORE INTO separated VALUES(?,?,?,?)",
                        [
                            (min(a, c), max(a, c), now, me)
                            for a in out
                            for c in rest
                            if c not in out
                        ],
                    )
                db.executemany("DELETE FROM members WHERE reception_id=?", [(i,) for i in ids])
                drop_empty(db, me)
                return ""
            if action == "separate":
                txs = {r["tx_id"] for r in rows}
                if len(txs) > 200:
                    raise checks.bad("At most 200 transmissions at once.")
                if b.get("code"):  # they do not belong to this transmitter
                    x = find_transmitter(db, b["code"])
                    now = time.time()
                    theirs = db.execute(
                        """SELECT DISTINCT r.tx_id FROM members m JOIN receptions r ON r.id=m.reception_id
                        WHERE m.transmitter_id=? ORDER BY r.start DESC LIMIT 50""",
                        (x["id"],),
                    ).fetchall()
                    db.executemany(
                        "INSERT OR IGNORE INTO separated VALUES(?,?,?,?)",
                        [
                            (min(a, c[0]), max(a, c[0]), now, me)
                            for a in txs
                            for c in theirs
                            if a != c[0]
                        ],
                    )
                else:
                    separate(db, me, txs)
                store.audit(db, me, "suggestion rejected", b.get("code") or "new group", n)
                return ""
            if action == "merge":
                x, into = find_transmitter(db, b.get("code")), find_transmitter(db, b.get("into"))
                if x["id"] == into["id"]:
                    raise checks.bad("Choose two different transmitters.")
                store.audit(
                    db, me, "transmitters merged", into["code"], f"{x['code']} went into it"
                )
                db.execute(
                    "UPDATE members SET transmitter_id=? WHERE transmitter_id=?",
                    (into["id"], x["id"]),
                )
                drop_empty(db, me)
                return into["code"]
            if action == "describe":
                x = find_transmitter(db, b.get("code"))
                name = (checks.text(b.get("name"), "name", 60) or "").strip()
                note = (checks.text(b.get("note"), "note", 1000) or "").strip()
                heard = db.execute(
                    """SELECT COUNT(DISTINCT r.tx_id) FROM members m JOIN receptions r ON r.id=m.reception_id
                    WHERE m.transmitter_id=?""",
                    (x["id"],),
                ).fetchone()[0]
                if name and name != x["name"] and heard < 2:
                    raise checks.bad(
                        "A name is possible only after at least two different transmissions were matched."
                    )
                db.execute(
                    "UPDATE transmitters SET name=?, note=? WHERE id=?", (name, note, x["id"])
                )
                store.audit(db, me, "transmitter described", x["code"], f"name: {name or 'none'}")
                return x["code"]
            raise checks.bad("Unknown action.")

        code = await self.write(work)
        self.prints_changed()
        return web.json_response({"ok": True, "code": code})

    # ---- export -----------------------------------------------------------

    async def analysis_export(self, request):
        """Plans an export: which recordings, in how many files. The files are fetched afterwards.

        Fingerprints and key-ups of everything chosen, and the IQ of some. It holds the names of the
        sites, but no positions, users, addresses, passwords or tokens.

        Args:
            request: The HTTP request.
        """
        b, me = await self.json_body(request), request["user"]
        filters = b.get("filters") or {}
        if not isinstance(filters, dict):
            raise checks.bad("bad filter")
        where, args = condition(filters)
        only = set(self.recording_ids(b, EXPORT_MOST)) if b.get("ids") else None
        iq = b.get("iq") or "none"
        size_mb = b.get("part_mb") or 100
        if iq not in ("none", "ticked", "all") or size_mb not in PART_MB:
            raise checks.bad("bad export")
        ticked = b.get("iq_ids") or []
        if not isinstance(ticked, list):
            raise checks.bad("bad export")
        ticked = set(map(str, ticked[:EXPORT_MOST]))

        def work(db):
            """Collects the recordings.

            Args:
                db: Open database connection.
            """
            rows = db.execute(
                f"{ROWS}{where} ORDER BY r.start DESC LIMIT ?", (*args, EXPORT_MOST)
            ).fetchall()
            return [r for r in rows if only is None or r["id"] in only]

        rows = await self.read(work)
        if not rows:
            return fail("No recording fits.")

        def plan():
            """Shares the files out, and writes the table of contents. Reads from the disk."""
            parts, content, room = [[]], [], 0
            for r in rows:
                path, files = self.storage.path(r["id"]), []
                if r["keyup_state"] == "stored" and os.path.exists(path + KEYUP):
                    files.append(
                        (f"{r['guid']}-keyup.sigmf-data", path + KEYUP, r["keyup_sha256"])
                    )
                    meta = json.dumps(keyup_meta(r), indent=1).encode()
                    files.append((f"{r['guid']}-keyup.sigmf-meta", meta, None))
                wanted = iq == "all" or iq == "ticked" and r["id"] in ticked
                if wanted and r["iq_state"] == "stored" and os.path.exists(path + DATA):
                    digest = r["iq_sha256"] or file_sha256(path + DATA)
                    files.append((f"{r['guid']}.sigmf-data", path + DATA, digest))
                    try:
                        with open(path + META) as fh:
                            meta = json.load(fh)
                        meta["global"].pop("core:geolocation", None)
                        files.append(
                            (f"{r['guid']}.sigmf-meta", json.dumps(meta, indent=1).encode(), None)
                        )
                    except (OSError, ValueError, KeyError):
                        pass
                size = sum(
                    len(f[1]) if isinstance(f[1], bytes) else os.path.getsize(f[1]) for f in files
                )
                if room and room + size > size_mb * 1e6 * 0.95:
                    parts.append([])
                    room = 0
                room += size
                parts[-1] += files
                row = row_of(r)
                keyup = json.loads(r["keyup"]) if r["keyup"] else None
                content.append(
                    {
                        **{k: v for k, v in row.items() if k not in ("archived",)},
                        "keyup": keyup,
                        "part": len(parts),
                        "files": [{"name": f[0], "sha256": f[2]} for f in files],
                    }
                )
            return parts, content

        parts, content = await self.media(plan)
        now = time.time()
        self.exports = {
            k: v for k, v in (self.exports or {}).items() if now - v["time"] < EXPORT_S
        }
        while len(self.exports) >= 4:
            self.exports.pop(next(iter(self.exports)))
        key = secrets.token_hex(8)
        manifest = {
            "format": "rino-export",
            "version": 1,
            "rino": __version__,
            "made": round(now),
            "export": key,
            "parts": len(parts),
            "match_version": match.VERSION,
            "recordings": content,
        }
        self.exports[key] = {"time": now, "user": me, "parts": parts, "manifest": manifest}
        with_iq = sum(
            any(
                f["name"].endswith(".sigmf-data") and "-keyup" not in f["name"] for f in c["files"]
            )
            for c in content
        )
        await self.write(
            store.audit,
            me,
            "export made",
            f"{len(content)} recordings",
            f"{with_iq} with IQ, {len(parts)} files",
        )
        return web.json_response(
            {
                "key": key,
                "recordings": len(content),
                "with_iq": with_iq,
                "limited": len(rows) >= EXPORT_MOST,
                "files": [
                    {
                        "url": f"/api/analysis/export/{key}/{i}",
                        "bytes": sum(
                            len(f[1]) if isinstance(f[1], bytes) else os.path.getsize(f[1])
                            for f in p
                        )
                        + len(json.dumps(manifest)),
                    }
                    for i, p in enumerate(parts, 1)
                ],
            }
        )

    async def send_tar(self, request, files, name):
        """Streams a tar archive to the browser.

        Args:
            request: The HTTP request.
            files: As for storage.tar_stream().
            name: Name of the download.
        """
        if self.downloads.locked():
            self.metrics["refused_busy"] += 1
            raise web.HTTPServiceUnavailable(
                text="too many downloads at once, try again in a moment",
                headers={"Retry-After": "5"},
            )
        async with self.downloads:
            size, parts = tar_stream(files)
            resp = web.StreamResponse(
                headers={
                    "Content-Type": "application/x-tar",
                    "Content-Length": str(size),
                    "Content-Disposition": f'attachment; filename="{name}"',
                }
            )
            await resp.prepare(request)
            loop = asyncio.get_running_loop()
            while (chunk := await loop.run_in_executor(None, next, parts, None)) is not None:
                await resp.write(chunk)
        return resp

    async def analysis_part(self, request):
        """Sends one file of an export. Recordings that are gone by now are left out.

        Args:
            request: The HTTP request.
        """
        x, part = (
            (self.exports or {}).get(request.match_info["key"]),
            int(request.match_info["part"]),
        )
        if not x or x["user"] != request["user"] or not 0 < part <= len(x["parts"]):
            raise web.HTTPNotFound(text="this export is no longer there. Make it again")
        files = [("rino-export/manifest.json", json.dumps(x["manifest"], indent=1).encode())]
        files += [
            ("rino-export/" + name, source)
            for name, source, _ in x["parts"][part - 1]
            if isinstance(source, bytes) or os.path.exists(source)
        ]
        day = time.strftime("%Y-%m-%d", time.localtime(x["time"]))
        n = len(x["parts"])
        more = f"_part-{part}-of-{n}" if n > 1 else ""
        return await self.send_tar(request, files, f"RINO_{day}_v{__version__}_export{more}.tar")

    async def analysis_download(self, request):
        """Sends one recording with its key-up and fingerprint.

        Args:
            request: The HTTP request.
        """
        rx_id = request.match_info["id"]
        path = self.storage.path(rx_id)
        row = path and await self.read(
            lambda db: db.execute(f"{ROWS} AND r.id=?", (rx_id,)).fetchone()
        )
        if not row:
            raise web.HTTPNotFound(text="there is no such recording")
        files = [
            (f"{rx_id}/{rx_id}{ext}", path + ext)
            for ext in (META, DATA)
            if os.path.exists(path + ext)
        ]
        if row["keyup_state"] == "stored" and os.path.exists(path + KEYUP):
            files.append((f"{rx_id}/{rx_id}-keyup.sigmf-data", path + KEYUP))
            files.append(
                (
                    f"{rx_id}/{rx_id}-keyup.sigmf-meta",
                    json.dumps(keyup_meta(row), indent=1).encode(),
                )
            )
        if row["print"]:
            files.append((f"{rx_id}/fingerprint.json", row["print"].encode()))
        earlier = await self.read(
            lambda db: [
                dict(r)
                for r in db.execute(
                    "SELECT n,v,input,software,came,print FROM prints WHERE reception_id=? ORDER BY n",
                    (rx_id,),
                )
            ]
        )
        if len(earlier) > 1:  # 3.0
            for r in earlier:
                r["print"] = json.loads(r["print"])
            files.append((f"{rx_id}/fingerprint-history.json", json.dumps(earlier).encode()))
        if not files:
            raise web.HTTPNotFound(text="its files have been deleted")
        await self.write(
            store.audit,
            request["user"],
            "recording downloaded",
            rx_id,
            "with key-up and fingerprint",
        )
        return await self.send_tar(request, files, rx_id + ".sigmf")

    # ---- results of an analysis elsewhere ---------------------------------

    async def analysis_import(self, request):
        """Takes a results file. Nothing changes until somebody accepts its groups.

        Args:
            request: The HTTP request.
        """
        size = request.content_length
        if size is None or size > IMPORT_BYTES:
            raise checks.bad(f"The file is larger than {IMPORT_BYTES // 1000} kB.")
        try:
            b = checks.strict_json(await self.whole_body(request, IMPORT_BYTES))
        except web.HTTPBadRequest:
            raise checks.bad("This is not a results file: it is not JSON.") from None
        body = check_results(b)

        def work(db):
            """Stores it.

            Args:
                db: Open database connection.
            """
            guids = {g for x in body["groups"] for g in x["members"]}
            known = {
                r["guid"]
                for r in db.execute("SELECT guid FROM receptions WHERE guid IS NOT NULL")
                if r["guid"] in guids
            }
            if not known:
                raise checks.bad("None of its recordings are on this server.")
            for x in body["groups"]:
                x["unknown"] = sum(g not in known for g in x["members"])
            n = db.execute(
                "INSERT INTO imports(time,by,name,body) VALUES(?,?,?,?)",
                (time.time(), request["user"], body["name"], json.dumps(body)),
            ).lastrowid
            store.audit(
                db,
                request["user"],
                "results uploaded",
                f"results {n}",
                f"{len(body['groups'])} groups",
            )
            return n

        n = await self.write(work)
        return web.json_response({"ok": True, "id": n, "groups": len(body["groups"])})

    async def analysis_decide(self, request):
        """Accepts or rejects a group of a results file, or takes the decision back.

        Args:
            request: The HTTP request.
        """
        b, me = await self.json_body(request), request["user"]
        number = checks.number(b.get("id"), "id", 1, 2**53, True, whole=True)
        action = b.get("action")
        if action not in ("accept", "reject", "undo"):
            raise checks.bad("Unknown action.")
        every = b.get("group") == "all"
        chosen = (
            None if every else checks.number(b.get("group"), "group", 0, 1e6, True, whole=True)
        )

        def work(db):
            """Does it, for one group or for all that are still open.

            Args:
                db: Open database connection.
            """
            row = db.execute("SELECT * FROM imports WHERE id=?", (number,)).fetchone()
            if not row:
                raise checks.bad("This results file is not there.")
            body, decided = json.loads(row["body"]), json.loads(row["decided"])
            count, problems = 0, []
            for i, g in enumerate(body["groups"]):
                key = str(i)
                if not every and i != chosen:
                    continue
                if action == "undo":
                    d = decided.pop(key, None)
                    if d and d["state"] == "accepted":
                        db.executemany(
                            "DELETE FROM members WHERE reception_id=? AND import_id=?",
                            [(x, number) for x in d["added"]],
                        )
                    count += bool(d)
                    continue
                if key in decided:
                    continue
                if action == "reject":
                    decided[key] = {"state": "rejected", "by": me}
                    count += 1
                    continue
                try:
                    decided[key] = accept(db, me, number, g)
                    count += 1
                except web.HTTPBadRequest as e:
                    if not every:
                        raise
                    problems.append(f"{g['name']}: {e.text}")
            drop_empty(db, me)
            db.execute("UPDATE imports SET decided=? WHERE id=?", (json.dumps(decided), number))
            store.audit(
                db,
                me,
                {
                    "accept": "results accepted",
                    "reject": "results rejected",
                    "undo": "results undone",
                }[action],
                f"results {number}",
                f"{count} groups",
            )
            return count, problems

        count, problems = await self.write(work)
        self.prints_changed()
        return web.json_response({"ok": True, "count": count, "problems": problems[:20]})


def check_results(b):
    """Checks a results file.

    Args:
        b: Its content.

    Returns:
        Only the known fields.

    Raises:
        HTTPBadRequest: If something is wrong.
    """
    if not isinstance(b, dict) or b.get("format") != "rino-results" or b.get("version") != 1:
        raise checks.bad("This is not a results file of the RINO analysis.")
    out = []
    for i, g in enumerate(checks.items(b.get("groups"), "groups", IMPORT_GROUPS), 1):
        members = g.get("members")
        if not isinstance(members, list) or not 0 < len(members) <= EXPORT_MOST:
            raise checks.bad(f"group {i} has no members")
        code = checks.text(g.get("transmitter"), "transmitter", 20) or ""
        if code and not re.fullmatch(r"TX-[0-9A-F]{4}", code):
            raise checks.bad(f"group {i}: a transmitter looks like TX-7F3A")
        out.append(
            {
                "name": checks.text(g.get("name"), "name", 60) or f"Group {i}",
                "transmitter": code,
                "score": checks.number(g.get("score"), "score", 0, 1),
                "why": checks.text(g.get("why"), "why", 1000) or "",
                "members": list(dict.fromkeys(checks.guid(m) or "" for m in members)),
            }
        )
    if not out:
        raise checks.bad("This results file has no groups.")
    return {
        "name": checks.text(b.get("name"), "name", 100) or "Analysis",
        "note": checks.text(b.get("note"), "note", 4000) or "",
        "groups": out,
    }


def accept(db, me, number, g):
    """Puts a group of a results file into a transmitter.

    Args:
        db: Open database connection.
        me: Who accepts it.
        number: Number of the results file.
        g: The group.

    Returns:
        What was done, for undoing it.

    Raises:
        HTTPBadRequest: If its recordings belong to several transmitters already.
    """
    rows = []
    for i in range(0, len(g["members"]), 500):
        part = g["members"][i : i + 500]
        rows += db.execute(
            f"""SELECT r.id, x.code FROM receptions r LEFT JOIN members m ON m.reception_id=r.id
            LEFT JOIN transmitters x ON x.id=m.transmitter_id WHERE r.guid IN ({",".join("?" * len(part))})""",
            part,
        ).fetchall()
    if not rows:
        raise checks.bad("None of its recordings are on this server.")
    there = sorted({r["code"] for r in rows if r["code"]} | ({g["transmitter"]} - {""}))
    if len(there) > 1:
        raise checks.bad(
            f"They belong to {' and '.join(there)}. Merge these first, or reject the group."
        )
    if there and db.execute("SELECT 1 FROM transmitters WHERE code=?", (there[0],)).fetchone():
        x = find_transmitter(db, there[0])
        n, code = x["id"], x["code"]
    else:
        n, code = new_transmitter(db, me)
        store.audit(db, me, "transmitter created", code, f"from results {number}: {g['name']}")
    new = [r["id"] for r in rows if not r["code"]]
    add_members(db, me, n, new, number)
    return {"state": "accepted", "by": me, "transmitter": code, "added": new}
