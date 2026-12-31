"""SQLite storage: users, sessions, receivers, transmissions and receptions.

Every change to the tables only adds columns or tables, so the previous version can still
open the database after a rollback (see VERSIONING.md).
"""

import contextvars
import hashlib
import hmac
import json
import logging
import math
import os
import secrets
import sqlite3
import time
from datetime import datetime
from zoneinfo import ZoneInfo

# The network address of whoever caused the present work. The web server sets it for each request,
# so that every entry in the log has it without passing it through every function.
ADDRESS = contextvars.ContextVar("address", default="")
LOG_MIN_DAYS = 90  # entries of the log younger than this cannot be deleted, by nobody

SCHEMA = """
-- People who may log in. Passwords only as scrypt hashes, see hash_password().
CREATE TABLE IF NOT EXISTS users(
  name TEXT PRIMARY KEY COLLATE NOCASE, password TEXT NOT NULL, created REAL NOT NULL,
  role TEXT NOT NULL DEFAULT 'readonly', email TEXT NOT NULL DEFAULT '' COLLATE NOCASE,
  mfa_secret TEXT, mfa_pending TEXT, mfa_step INTEGER NOT NULL DEFAULT 0, last_login REAL);
-- Logins. Here and below, token is the SHA-256 of the secret, never the secret.
CREATE TABLE IF NOT EXISTS sessions(
  token TEXT PRIMARY KEY, user TEXT NOT NULL COLLATE NOCASE, expires REAL NOT NULL,
  stage TEXT NOT NULL DEFAULT 'full');
-- Links for choosing a password. Each works once.
CREATE TABLE IF NOT EXISTS resets(
  token TEXT PRIMARY KEY, user TEXT NOT NULL COLLATE NOCASE, expires REAL NOT NULL);
-- Recovery codes of authenticator apps, as hashes.
CREATE TABLE IF NOT EXISTS recovery(user TEXT NOT NULL COLLATE NOCASE, code TEXT NOT NULL);
-- What Super Admins changed on the website. It counts before server.conf.
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
-- Sites with their last heartbeat.
CREATE TABLE IF NOT EXISTS receivers(
  site_id TEXT PRIMARY KEY, token TEXT NOT NULL, created REAL NOT NULL, name TEXT,
  lat REAL, lon REAL, last_seen REAL, clock_error REAL, version TEXT, sdrs TEXT);
-- A transmission is one keying of a transmitter. Each site that heard it adds a reception.
CREATE TABLE IF NOT EXISTS transmissions(
  id INTEGER PRIMARY KEY, frequency INTEGER NOT NULL, start REAL NOT NULL, end REAL,
  active INTEGER NOT NULL, flagged INTEGER NOT NULL DEFAULT 0, note TEXT NOT NULL DEFAULT '',
  edited_by TEXT);
CREATE INDEX IF NOT EXISTS tx_start ON transmissions(start);
-- What one site heard of a transmission.
CREATE TABLE IF NOT EXISTS receptions(
  id TEXT PRIMARY KEY, tx_id INTEGER NOT NULL REFERENCES transmissions(id) ON DELETE CASCADE,
  site_id TEXT NOT NULL, site_name TEXT, lat REAL, lon REAL, sdr TEXT, active INTEGER NOT NULL,
  updated REAL NOT NULL, start REAL NOT NULL, end REAL, duration REAL,
  ctcss_expected REAL, ctcss_measured REAL, ctcss_ok INTEGER,
  snr_db REAL, snr_max_db REAL, snr_avg_db REAL, rssi_dbfs REAL, offset_hz REAL,
  iq_rate INTEGER, iq_bytes INTEGER NOT NULL DEFAULT 0);
-- Sites that were listening on the frequency when a transmission began. Those without a
-- reception heard nothing, which also says something about where the transmitter was.
CREATE TABLE IF NOT EXISTS listeners(
  tx_id INTEGER NOT NULL REFERENCES transmissions(id) ON DELETE CASCADE, site_id TEXT NOT NULL,
  lat REAL NOT NULL, lon REAL NOT NULL, squelch_db REAL NOT NULL,
  confirmed INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(tx_id, site_id));
-- Who changed what. Entries are only ever added.
CREATE TABLE IF NOT EXISTS audit(
  id INTEGER PRIMARY KEY, time REAL NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL,
  subject TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '');
-- Reports that contradict a finished observation. The original always stays as it was.
CREATE TABLE IF NOT EXISTS conflicts(
  id INTEGER PRIMARY KEY, reception_id TEXT NOT NULL, site_id TEXT NOT NULL,
  received REAL NOT NULL, kind TEXT NOT NULL, body TEXT NOT NULL);
-- Tokens of the sites. During a change two can work at the same time.
CREATE TABLE IF NOT EXISTS receiver_tokens(
  token TEXT PRIMARY KEY, site_id TEXT NOT NULL, created REAL NOT NULL, expires REAL,
  revoked INTEGER NOT NULL DEFAULT 0);
-- Attempts to log in, for the limits.
CREATE TABLE IF NOT EXISTS throttle(key TEXT NOT NULL, at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS throttle_key ON throttle(key, at);
-- Addresses from which a user has logged in before.
CREATE TABLE IF NOT EXISTS known_clients(
  user TEXT NOT NULL COLLATE NOCASE, client TEXT NOT NULL, seen REAL NOT NULL,
  PRIMARY KEY(user, client));
CREATE INDEX IF NOT EXISTS rx_tx ON receptions(tx_id);
CREATE INDEX IF NOT EXISTS rx_active ON receptions(active);
-- 2.1: clients that asked to join. See enroll.py. Only a hash of the token.
CREATE TABLE IF NOT EXISTS enrollments(
  id INTEGER PRIMARY KEY, created REAL NOT NULL, site_id TEXT NOT NULL, name TEXT NOT NULL, lat REAL NOT NULL,
  lon REAL NOT NULL, token TEXT NOT NULL UNIQUE, version TEXT NOT NULL, sdrs TEXT NOT NULL, address TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'waiting');
-- 2.0: remote settings. A revision is written once; only its state moves on.
CREATE TABLE IF NOT EXISTS config_revisions(
  site_id TEXT NOT NULL, rev INTEGER NOT NULL, created REAL NOT NULL, author TEXT NOT NULL,
  author_role TEXT NOT NULL, ip TEXT NOT NULL, reason TEXT NOT NULL, settings TEXT NOT NULL,
  sha256 TEXT NOT NULL, summary TEXT NOT NULL, frequencies INTEGER NOT NULL, before TEXT NOT NULL,
  state TEXT NOT NULL, state_at REAL NOT NULL, detail TEXT NOT NULL DEFAULT '',
  delivered REAL, applied REAL, confirmed REAL, PRIMARY KEY(site_id, rev));
CREATE TRIGGER IF NOT EXISTS revision_fixed BEFORE UPDATE OF site_id,rev,created,author,author_role,ip,
  reason,settings,sha256,summary,before ON config_revisions
  BEGIN SELECT RAISE(ABORT, 'a revision cannot be changed'); END;
CREATE TRIGGER IF NOT EXISTS revision_kept BEFORE DELETE ON config_revisions
  BEGIN SELECT RAISE(ABORT, 'a revision cannot be deleted'); END;
-- 2.0: heartbeats, counted in slots of 5 minutes. site_id '' counts the server itself.
CREATE TABLE IF NOT EXISTS heartbeats(
  site_id TEXT NOT NULL, slot INTEGER NOT NULL, n INTEGER NOT NULL, PRIMARY KEY(site_id, slot)) WITHOUT ROWID;
-- 2.0: online, offline, reboot, restart, version, address, settings
CREATE TABLE IF NOT EXISTS device_events(
  id INTEGER PRIMARY KEY, time REAL NOT NULL, site_id TEXT NOT NULL, kind TEXT NOT NULL,
  detail TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS event_site ON device_events(site_id, time);
-- 2.0: the shared password for read only access without a user name.
CREATE TABLE IF NOT EXISTS access_passwords(
  id INTEGER PRIMARY KEY, hash TEXT NOT NULL UNIQUE, created REAL NOT NULL, created_by TEXT NOT NULL,
  expires REAL NOT NULL, revoked INTEGER NOT NULL DEFAULT 0, uses INTEGER NOT NULL DEFAULT 0, last_used REAL);
-- 2.2: secret links that show the map without a login. See maplink.py. Only a hash of the key.
CREATE TABLE IF NOT EXISTS map_links(
  id INTEGER PRIMARY KEY, hash TEXT NOT NULL UNIQUE, created REAL NOT NULL, created_by TEXT NOT NULL,
  revoked INTEGER NOT NULL DEFAULT 0, uses INTEGER NOT NULL DEFAULT 0, last_used REAL);
-- 3.2: trails of mobile receivers, one file for each day (UTC), sent when somebody asked for it.
CREATE TABLE IF NOT EXISTS trails(
  site_id TEXT NOT NULL, day TEXT NOT NULL, came REAL NOT NULL, points INTEGER NOT NULL, bytes INTEGER NOT NULL,
  sha256 TEXT NOT NULL, PRIMARY KEY(site_id, day)) WITHOUT ROWID;
-- 3.0: one-time invitations for receivers. Only a hash. used: hash of the token that used it.
CREATE TABLE IF NOT EXISTS invitations(
  id INTEGER PRIMARY KEY, hash TEXT NOT NULL UNIQUE, site_id TEXT NOT NULL, created REAL NOT NULL,
  created_by TEXT NOT NULL, expires REAL NOT NULL, used TEXT, used_at REAL, ended INTEGER NOT NULL DEFAULT 0);
-- 3.0: tokens that must never work again, also after their site was removed or a backup was restored.
CREATE TABLE IF NOT EXISTS dead_tokens(
  token TEXT PRIMARY KEY, site_id TEXT NOT NULL, at REAL NOT NULL) WITHOUT ROWID;
-- 3.0: every fingerprint that a recording ever had. The one in use is also in receptions.print.
-- v: version of the method. input: SHA-256 of the IQ file that it was made from. software: who made it.
CREATE TABLE IF NOT EXISTS prints(
  reception_id TEXT NOT NULL REFERENCES receptions(id) ON DELETE CASCADE, n INTEGER NOT NULL, v INTEGER,
  input TEXT, software TEXT NOT NULL DEFAULT '', came REAL NOT NULL, print TEXT NOT NULL,
  PRIMARY KEY(reception_id, n)) WITHOUT ROWID;
-- 3.0: what was refused, in each hour. No addresses or names. See watch.py.
CREATE TABLE IF NOT EXISTS security_counts(
  hour INTEGER NOT NULL, kind TEXT NOT NULL, n INTEGER NOT NULL, PRIMARY KEY(hour, kind)) WITHOUT ROWID;
-- 2.6: possible transmitters, and the recordings that people have put together. See analysis.py.
CREATE TABLE IF NOT EXISTS transmitters(
  id INTEGER PRIMARY KEY, code TEXT NOT NULL UNIQUE, created REAL NOT NULL, created_by TEXT NOT NULL,
  name TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS members(
  reception_id TEXT PRIMARY KEY REFERENCES receptions(id) ON DELETE CASCADE,
  transmitter_id INTEGER NOT NULL REFERENCES transmitters(id) ON DELETE CASCADE,
  added REAL NOT NULL, added_by TEXT NOT NULL, import_id INTEGER);
CREATE INDEX IF NOT EXISTS member_of ON members(transmitter_id);
-- Pairs of transmissions that people have separated: they are not suggested again.
CREATE TABLE IF NOT EXISTS separated(
  a INTEGER NOT NULL, b INTEGER NOT NULL, at REAL NOT NULL, by TEXT NOT NULL,
  PRIMARY KEY(a, b)) WITHOUT ROWID;
-- Results of an analysis elsewhere, with what was decided about each group.
CREATE TABLE IF NOT EXISTS imports(
  id INTEGER PRIMARY KEY, time REAL NOT NULL, by TEXT NOT NULL, name TEXT NOT NULL, body TEXT NOT NULL,
  decided TEXT NOT NULL DEFAULT '{}');
-- 2.6: browsers that need no code from the authenticator app for some days. Only a hash of the key.
CREATE TABLE IF NOT EXISTS trusted_browsers(
  token TEXT PRIMARY KEY, user TEXT NOT NULL COLLATE NOCASE, created REAL NOT NULL, expires REAL NOT NULL,
  ip TEXT NOT NULL DEFAULT '');
"""
# Entries of the log cannot be altered, and not be deleted before their time. These come after the
# columns have been added.
LOG_TRIGGERS = f"""
CREATE TRIGGER IF NOT EXISTS audit_fixed BEFORE UPDATE ON audit WHEN OLD.hash<>''
  BEGIN SELECT RAISE(ABORT, 'the log cannot be changed'); END;
CREATE TRIGGER IF NOT EXISTS audit_kept BEFORE DELETE ON audit
  WHEN OLD.time > CAST(strftime('%s','now') AS REAL) - {LOG_MIN_DAYS * 86400}
  BEGIN SELECT RAISE(ABORT, 'the log cannot be deleted'); END;
"""


# Columns that databases of earlier versions lack.
COLUMNS = (
    ("receptions", "snr_avg_db", "REAL"),
    ("users", "role", "TEXT NOT NULL DEFAULT 'readonly'"),
    ("users", "email", "TEXT NOT NULL DEFAULT '' COLLATE NOCASE"),
    ("users", "mfa_secret", "TEXT"),
    ("users", "mfa_pending", "TEXT"),
    ("users", "mfa_step", "INTEGER NOT NULL DEFAULT 0"),
    ("users", "last_login", "REAL"),
    ("sessions", "stage", "TEXT NOT NULL DEFAULT 'full'"),
    # 1.8
    ("users", "disabled", "INTEGER NOT NULL DEFAULT 0"),
    ("sessions", "verified", "REAL NOT NULL DEFAULT 0"),
    # name, lat and lon are what the receiver reports; appr_* is what an administrator approved.
    ("receivers", "status", "TEXT NOT NULL DEFAULT 'pending'"),
    ("receivers", "reason", "TEXT NOT NULL DEFAULT ''"),
    ("receivers", "appr_lat", "REAL"),
    ("receivers", "appr_lon", "REAL"),
    ("receivers", "appr_name", "TEXT"),
    ("receivers", "health", "TEXT"),
    ("receptions", "received", "REAL"),
    ("receptions", "trusted", "INTEGER NOT NULL DEFAULT 1"),
    ("receptions", "trust_reason", "TEXT NOT NULL DEFAULT ''"),
    ("receptions", "reported_lat", "REAL"),
    ("receptions", "reported_lon", "REAL"),
    ("receptions", "clock_synced", "INTEGER"),
    ("receptions", "clock_error_ms", "REAL"),
    ("receptions", "time_ok", "INTEGER NOT NULL DEFAULT 1"),
    ("receptions", "time_reason", "TEXT NOT NULL DEFAULT ''"),
    ("receptions", "lost_ms", "REAL NOT NULL DEFAULT 0"),
    ("receptions", "incomplete", "INTEGER NOT NULL DEFAULT 0"),
    ("receptions", "iq_samples", "INTEGER"),
    ("receptions", "iq_sha256", "TEXT"),
    # '', 'committing', 'stored', 'deleted' (by retention) or 'missing' (file lost)
    ("receptions", "iq_state", "TEXT NOT NULL DEFAULT ''"),
    # 2.0. The log is a chain: each entry's hash covers the entry and the hash before it.
    ("audit", "ip", "TEXT NOT NULL DEFAULT ''"),
    ("audit", "prev", "TEXT NOT NULL DEFAULT ''"),
    ("audit", "hash", "TEXT NOT NULL DEFAULT ''"),
    ("sessions", "created", "REAL"),
    ("sessions", "ip", "TEXT NOT NULL DEFAULT ''"),
    ("users", "last_ip", "TEXT NOT NULL DEFAULT ''"),
    ("receivers", "online", "INTEGER NOT NULL DEFAULT 0"),
    ("receivers", "last_ip", "TEXT NOT NULL DEFAULT ''"),
    ("receivers", "boot_id", "TEXT NOT NULL DEFAULT ''"),
    ("receivers", "booted", "REAL"),
    ("receivers", "started", "REAL"),
    # remote_ok: NULL = before 2.0 or never connected, 0 = the site refuses, 1 = allowed.
    ("receivers", "remote_ok", "INTEGER"),
    ("receivers", "config_rev", "INTEGER"),
    ("receivers", "running", "TEXT"),
    # 2.2. active: when the user last did something, for the automatic logout.
    ("sessions", "active", "REAL NOT NULL DEFAULT 0"),
    # cleared: no longer in the list. The observation itself stays.
    ("transmissions", "cleared", "INTEGER NOT NULL DEFAULT 0"),
    # 2.5. guid: made by the client for each recording. NULL = recorded before 2.5.
    ("receptions", "guid", "TEXT"),
    # 2.6. keyup: description of the key-up as JSON, and its file. print: the fingerprint as JSON.
    ("receptions", "keyup", "TEXT"),
    ("receptions", "keyup_state", "TEXT NOT NULL DEFAULT ''"),
    ("receptions", "keyup_bytes", "INTEGER NOT NULL DEFAULT 0"),
    ("receptions", "keyup_sha256", "TEXT"),
    ("receptions", "print", "TEXT"),
    # 2.8. said_*: where the client says that it is, when a Super Admin corrected that. renew: when a new
    # token was asked for on the website.
    ("receivers", "said_lat", "REAL"),
    ("receivers", "said_lon", "REAL"),
    ("receivers", "renew", "REAL"),
    # 3.0. next_token: hash of a token that the client has offered, but not yet used.
    ("receivers", "next_token", "TEXT"),
    # 3.0. isolated: since when nothing is accepted from this site, for security reasons.
    ("receivers", "isolated", "REAL"),
    ("enrollments", "invitation", "INTEGER"),
    # 3.2. mobile: a receiver in a car. It has no position of its own: each recording has one.
    # trail_wanted: since when somebody waits for its trail.
    ("receivers", "mobile", "INTEGER NOT NULL DEFAULT 0"),
    ("receivers", "trail_wanted", "REAL"),
    ("enrollments", "mobile", "INTEGER NOT NULL DEFAULT 0"),
    # path: [[seconds since the start, latitude, longitude, SNR, age of the GPS reading], ...]. lat and lon are
    # then the place where the signal was strongest. place: "gps", "old", "typed" or "none".
    ("receptions", "mobile", "INTEGER NOT NULL DEFAULT 0"),
    ("receptions", "path", "TEXT"),
    ("receptions", "place", "TEXT NOT NULL DEFAULT ''"),
    # A map link may end by itself, and may hide which sites these are. Old links: no end, with names.
    ("map_links", "expires", "REAL"),
    ("map_links", "names", "INTEGER NOT NULL DEFAULT 1"),
    # coded: when a code of the authenticator app was entered in this login. 0 = not yet.
    ("sessions", "coded", "REAL NOT NULL DEFAULT 0"),
    ("receptions", "print_at", "REAL"),
    # mark: '', 'ok' or 'interference'. archived: since when it waits for a last download.
    ("receptions", "mark", "TEXT NOT NULL DEFAULT ''"),
    ("receptions", "test_radio", "TEXT NOT NULL DEFAULT ''"),
    ("receptions", "archived", "REAL"),
)


def minute_of_day(t, zone, offset):
    """Says how many minutes after midnight a moment is. For the filter by time of day, in SQL.

    Args:
        t: Unix seconds.
        zone: Name of a time zone, such as America/New_York.
        offset: Minutes to add to UTC, if this computer does not know the zone.

    Returns:
        From 0 to 1439.
    """
    try:
        local = datetime.fromtimestamp(t, ZoneInfo(zone))
        return local.hour * 60 + local.minute
    except (ValueError, OSError, KeyError):
        return int(t // 60 + offset) % 1440


def connect(path, timeout=10, read_only=False):
    """Opens the database. The first time it is made, later it is brought up to date.

    Args:
        path: Path of the file.
        timeout: Seconds to wait for another writer.
        read_only: Refuse every change on this connection.

    Returns:
        The connection.
    """
    new = not os.path.exists(path)
    db = sqlite3.connect(path, timeout=timeout, isolation_level=None, check_same_thread=False)
    db.row_factory = sqlite3.Row
    db.create_function("minute_of_day", 3, minute_of_day, deterministic=True)
    if read_only:
        db.execute("PRAGMA query_only=ON")
        return db
    # Nobody but the service may read it.
    if new:
        os.chmod(path, 0o600)
    db.executescript(
        "PRAGMA journal_mode=WAL; PRAGMA synchronous=FULL; PRAGMA foreign_keys=ON;" + SCHEMA
    )
    # All changes for a new version happen together, or none.
    db.execute("BEGIN IMMEDIATE")
    try:
        _migrate(db)
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise
    return db


def _migrate(db):
    # Columns that are missing.
    """Changes the tables of earlier versions into those of this one.

    Args:
        db: Open database connection.
    """
    added = set()
    for table, column, kind in COLUMNS:
        if column not in [c["name"] for c in db.execute(f"PRAGMA table_info({table})")]:
            db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
            added.add((table, column))
    # 2.5: a GUID names one recording only. Recordings without one do not count here.
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS rx_guid ON receptions(guid)")
    # The log gets its chain, and the triggers that forbid changes.
    seal_log(db)
    for statement in LOG_TRIGGERS.split("END;"):
        if statement.strip():
            db.execute(statement + "END;")
    # Before 1.8 every position counted as approved.
    if ("receivers", "status") in added:
        # Sites that already worked keep working: their present position becomes the approved one.
        for site in db.execute("SELECT * FROM receivers WHERE lat IS NOT NULL").fetchall():
            db.execute(
                """UPDATE receivers SET status='approved', appr_lat=lat, appr_lon=lon,
                appr_name=name WHERE site_id=?""",
                (site["site_id"],),
            )
            audit(
                db,
                "upgrade",
                "position approved",
                site["site_id"],
                f"{site['lat']:.6f}, {site['lon']:.6f}, taken over from the previous version",
            )
    # Rows written by an earlier version, before an upgrade or after a rollback.
    db.execute("UPDATE receptions SET iq_state='stored' WHERE iq_bytes>0 AND iq_state=''")
    db.execute("UPDATE receptions SET received=updated WHERE received IS NULL")
    # Since 1.8.1 a login is always required. Without this, going back to an earlier version would
    # open the map to everybody again if that had once been chosen on the Admin page.
    db.execute("DELETE FROM settings WHERE key='login_required'")
    # Also after a return from the previous version, which knows only this one token.
    db.execute("""INSERT OR IGNORE INTO receiver_tokens(token,site_id,created)
        SELECT token, site_id, created FROM receivers WHERE length(token)=64""")


# ---- the log: who did what, when, from where ----

LOG_FIELDS = ("id", "time", "actor", "ip", "action", "subject", "detail")


def _link(prev, row):
    """Computes the hash of a log entry, which covers the one before.

    Args:
        prev: Hash of the entry before.
        row: The entry.

    Returns:
        64 hex digits.
    """
    text = json.dumps([row[k] for k in LOG_FIELDS], separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256((prev + text).encode()).hexdigest()


def audit(db, actor, action, subject, detail="", ip=None):
    """Adds an entry to the log, and the same line to the system's journal as a second copy."""
    prev = db.execute("SELECT hash FROM audit WHERE hash<>'' ORDER BY id DESC LIMIT 1").fetchone()
    last = db.execute("SELECT COALESCE(MAX(id), 0) FROM audit").fetchone()[0]
    row = {
        "id": last + 1,
        "time": round(time.time(), 3),
        "actor": actor,
        "ip": ADDRESS.get() if ip is None else ip,
        "action": action,
        "subject": subject,
        "detail": detail,
    }
    prev = prev["hash"] if prev else ""
    row.update(prev=prev, hash=_link(prev, row))
    db.execute(
        f"INSERT INTO audit({','.join(row)}) VALUES({','.join('?' * len(row))})",
        tuple(row.values()),
    )
    logging.getLogger("audit").info("%s", json.dumps(row, ensure_ascii=False))


def seal_log(db):
    """Takes entries of an earlier version into the chain.

    It then says so in an entry of its own.
    """
    rows = db.execute("SELECT * FROM audit WHERE hash='' ORDER BY id").fetchall()
    if not rows:
        return
    prev = db.execute("SELECT hash FROM audit WHERE hash<>'' ORDER BY id DESC LIMIT 1").fetchone()
    prev = prev["hash"] if prev else ""
    # Entries that an earlier version added after a rollback have higher numbers than the chain's
    # end.
    for r in rows:
        link = _link(prev, r)
        db.execute("UPDATE audit SET prev=?, hash=? WHERE id=?", (prev, link, r["id"]))
        prev = link
    audit(
        db,
        "upgrade",
        "log sealed",
        "log",
        f"{len(rows)} entries of an earlier version, up to number {rows[-1]['id']}",
    )


def verify_log(db):
    """Goes through the whole chain. Returns (number of entries, what is wrong or None)."""
    prev = n = 0
    anchors = {
        r["detail"].rsplit(" ", 1)[-1]
        for r in db.execute("SELECT detail FROM audit WHERE action='log shortened'")
    }
    for r in db.execute("SELECT * FROM audit ORDER BY id"):
        if n == 0:
            if r["prev"] and r["prev"] not in anchors:
                return n, f"entries before number {r['id']} are missing"
        elif r["prev"] != prev["hash"] or r["id"] != prev["id"] + 1:
            return (
                n,
                f"an entry between number {prev['id']} and {r['id']} is missing or was replaced",
            )
        if _link(r["prev"], r) != r["hash"]:
            return n, f"entry number {r['id']} was altered"
        prev, n = r, n + 1
    return n, None


def shorten_log(db, days):
    """Removes entries whose time is over.

    The hash of the last one is noted, so the chain stays provable.
    """
    old = db.execute(
        "SELECT id, hash FROM audit WHERE time<? ORDER BY id DESC LIMIT 1",
        (time.time() - max(days, LOG_MIN_DAYS) * 86400,),
    ).fetchone()
    if old:
        audit(
            db,
            "server",
            "log shortened",
            "log",
            f"entries up to number {old['id']} are older than {days:g} days. Hash of the last one: {old['hash']}",
        )
        db.execute("DELETE FROM audit WHERE id<=?", (old["id"],))


def _scrypt(password, salt):
    """Computes scrypt with the settings of this program.

    Args:
        password: The password as typed.
        salt: 16 random bytes.

    Returns:
        64 bytes.
    """
    return hashlib.scrypt(password.encode(), salt=salt, n=2**15, r=8, p=1, maxmem=2**26)


def hash_password(password):
    """Hashes a password with a salt of its own. Slow on purpose.

    Args:
        password: The password as typed.

    Returns:
        Salt and hash, as text for the database.
    """
    salt = secrets.token_bytes(16)
    return salt.hex() + "$" + _scrypt(password, salt).hex()


DUMMY = "00" * 16 + "$" + "00" * 64


def check_password(password, stored):
    """Compares a password with its hash. Takes the same time whether it fits or not.

    Args:
        password: The password as typed.
        stored: What hash_password() returned.

    Returns:
        True or False.
    """
    salt, want = stored.split("$")
    return hmac.compare_digest(_scrypt(password, bytes.fromhex(salt)), bytes.fromhex(want))


def add_user(db, name, hashed, role, email=""):
    """Adds a user.

    Args:
        db: Open database connection.
        name: Name for the login.
        hashed: The password from hash_password().
        role: admin, superuser or readonly.
        email: For password resets, or nothing.
    """
    db.execute(
        "INSERT INTO users(name,password,created,role,email) VALUES(?,?,?,?,?)",
        (name, hashed, time.time(), role, email),
    )


def remove_user(db, name):
    """Removes a user, with sessions, reset links and recovery codes.

    Args:
        db: Open database connection.
        name: Name of the user.
    """
    db.execute("DELETE FROM users WHERE name=?", (name,))
    for table in ("sessions", "resets", "recovery", "known_clients"):
        db.execute(f"DELETE FROM {table} WHERE user=?", (name,))


def hash_token(token):
    """Tokens are long and random, so a plain hash is enough."""
    return hashlib.sha256(token.encode()).hexdigest()


# ---- receivers: identity and trust ----


def receiver_token_ok(db, site_id, token):
    """Checks a client's token.

    Args:
        db: Open database connection.
        site_id: Site ID of the receiver.
        token: What the client sent.

    Returns:
        True or False.
    """
    row = db.execute(
        """SELECT 1 FROM receiver_tokens t JOIN receivers r ON r.site_id=t.site_id
        WHERE t.token=? AND t.site_id=? AND t.revoked=0 AND (t.expires IS NULL OR t.expires>?)""",
        (hash_token(token), site_id, time.time()),
    ).fetchone()
    return bool(row)


def access(db, site_id, token_hash):
    """3.0: may this receiver come in?

    Args:
        db: Open database connection.
        site_id: Site ID that it names.
        token_hash: Hash of its token.

    Returns:
        "ok", "isolated", or "" if the token is wrong.
    """
    r = db.execute(
        """SELECT r.isolated FROM receiver_tokens t JOIN receivers r ON r.site_id=t.site_id
        WHERE t.token=? AND t.site_id=? AND t.revoked=0 AND (t.expires IS NULL OR t.expires>?)""",
        (token_hash, site_id, time.time()),
    ).fetchone()
    return "" if not r else "isolated" if r["isolated"] else "ok"


def token_lives(db, site_id, token_hash):
    """3.0: is this token still good at this moment? Asked inside the transaction that stores something.

    A request can take minutes. If its token was revoked or its site isolated meanwhile, nothing of it is
    stored.

    Args:
        db: Open database connection.
        site_id: Site ID of the receiver.
        token_hash: Hash of the token that came with the request.
    """
    return access(db, site_id, token_hash) == "ok"


def new_receiver_token(db, site_id, actor, overlap_s=0, expires=None):
    """Makes a token.

    The present ones keep working for overlap_s, so that a site can change over.
    """
    token = secrets.token_urlsafe(32)
    set_receiver_token(db, site_id, actor, hash_token(token), overlap_s, expires)
    return token


def set_receiver_token(db, site_id, actor, token_hash, overlap_s=0, expires=None):
    """2.1: the same with a token that the client has made. Only its hash is known here."""
    now = time.time()
    if overlap_s > 0:
        db.execute(
            """UPDATE receiver_tokens SET expires=MIN(COALESCE(expires, ?), ?)
            WHERE site_id=? AND revoked=0""",
            (now + overlap_s, now + overlap_s, site_id),
        )
    else:
        db.execute("UPDATE receiver_tokens SET revoked=1 WHERE site_id=?", (site_id,))
    db.execute(
        "INSERT INTO receiver_tokens(token,site_id,created,expires) VALUES(?,?,?,?)",
        (token_hash, site_id, now, expires),
    )
    db.execute(
        "UPDATE receivers SET token=?, next_token=NULL, renew=NULL WHERE site_id=?",
        (token_hash, site_id),
    )
    audit(
        db,
        actor,
        "token created",
        site_id,
        f"old tokens {'valid for %g more hours' % (overlap_s / 3600) if overlap_s else 'revoked'}"
        + (f", ends {time.strftime('%Y-%m-%d', time.gmtime(expires))}" if expires else ""),
    )


def offer_token(db, site_id, token_hash):
    """3.0: a client offers a new token. It works from now on, and so does the present one.

    The change is finished by finish_token(), when the client has used the new one. So a lost answer or a
    crash on either side can never lock it out.

    Args:
        db: Open database connection.
        site_id: Site ID of the receiver.
        token_hash: Hash of the new token.

    Returns:
        False if this token cannot be used, because it was used before.
    """
    r = db.execute(
        "SELECT token, next_token FROM receivers WHERE site_id=?", (site_id,)
    ).fetchone()
    if token_hash in (r["token"], r["next_token"]):
        return True  # offered again after a lost answer
    if token_known(db, token_hash):
        return False
    if r["next_token"]:  # the client has lost the one that it offered before
        db.execute("UPDATE receiver_tokens SET revoked=1 WHERE token=?", (r["next_token"],))
    db.execute(
        "INSERT INTO receiver_tokens(token,site_id,created) VALUES(?,?,?)",
        (token_hash, site_id, time.time()),
    )
    db.execute("UPDATE receivers SET next_token=? WHERE site_id=?", (token_hash, site_id))
    audit(db, f"receiver {site_id}", "new token offered", site_id)
    return True


def finish_token(db, site_id, used, overlap_s):
    """3.0: called with each heartbeat. The first one with the new token finishes the change.

    Args:
        db: Open database connection.
        site_id: Site ID of the receiver.
        used: Hash of the token that came with this heartbeat.
        overlap_s: How long the tokens before go on working.
    """
    r = db.execute("SELECT next_token FROM receivers WHERE site_id=?", (site_id,)).fetchone()
    if not r["next_token"] or r["next_token"] != used:
        return
    end = time.time() + overlap_s
    db.execute(
        """UPDATE receiver_tokens SET expires=MIN(COALESCE(expires, ?), ?)
        WHERE site_id=? AND revoked=0 AND token<>?""",
        (end, end, site_id, used),
    )
    db.execute(
        "UPDATE receivers SET token=?, next_token=NULL, renew=NULL WHERE site_id=?",
        (used, site_id),
    )
    audit(
        db,
        f"receiver {site_id}",
        "token changed",
        site_id,
        f"the one before works for {overlap_s / 3600:g} more hours",
    )


def revoke_receiver(db, site_id, actor):
    """Ends all tokens of a site at once.

    Args:
        db: Open database connection.
        site_id: Site ID of the receiver.
        actor: Who does it, for the log.
    """
    db.execute("UPDATE receiver_tokens SET revoked=1 WHERE site_id=?", (site_id,))
    db.execute(
        "UPDATE receivers SET token=?, next_token=NULL, renew=NULL WHERE site_id=?",
        ("revoked-" + secrets.token_hex(8), site_id),
    )
    audit(db, actor, "all tokens revoked", site_id)


def add_print(db, rx_id, found, software, at=None):
    """3.0: stores a fingerprint, and keeps all earlier ones of the recording.

    Args:
        db: Open database connection.
        rx_id: ID of the reception.
        found: The checked fingerprint.
        software: Who made it, for example "receiver 3.0.0".
        at: When it came, if not now.

    Returns:
        Whether it differs from the one in use.
    """
    r = db.execute(
        "SELECT print, print_at, iq_sha256 FROM receptions WHERE id=?", (rx_id,)
    ).fetchone()
    text = json.dumps(found, separators=(",", ":"))
    if r["print"] == text:
        return False

    def add(body, who, when, source):
        """Adds a line to the history.

        Args:
            body: The fingerprint as JSON.
            who: Who made it.
            when: When it came.
            source: SHA-256 of the IQ file.
        """
        db.execute(
            """INSERT INTO prints(reception_id,n,v,input,software,came,print)
            SELECT ?, COALESCE(MAX(n),0)+1, ?, ?, ?, ?, ? FROM prints WHERE reception_id=?""",
            (rx_id, json.loads(body).get("v"), source, who, when, body, rx_id),
        )

    # One from before 3.0 becomes the first line.
    if (
        r["print"]
        and not db.execute("SELECT 1 FROM prints WHERE reception_id=?", (rx_id,)).fetchone()
    ):
        add(r["print"], "", r["print_at"] or 0, None)
    now = at or time.time()
    add(text, software, now, r["iq_sha256"])
    db.execute("UPDATE receptions SET print=?, print_at=? WHERE id=?", (text, now, rx_id))
    return True


def token_known(db, token_hash):
    """3.0: was this token ever used here? Then it cannot be used to join again.

    Args:
        db: Open database connection.
        token_hash: Its hash.
    """
    return bool(
        db.execute(
            """SELECT 1 FROM receiver_tokens WHERE token=? UNION ALL
            SELECT 1 FROM dead_tokens WHERE token=?""",
            (token_hash, token_hash),
        ).fetchone()
    )


def isolate_receiver(db, site_id, actor, reason=""):
    """3.0: shuts a receiver out at once, until a Super Admin lets it back in.

    Its token, its settings and all that it has reported stay. Whatever it sends is refused.

    Args:
        db: Open database connection.
        site_id: Site ID of the receiver.
        actor: Who does it, for the log.
        reason: Why.
    """
    db.execute(
        "UPDATE receivers SET isolated=COALESCE(isolated, ?) WHERE site_id=?",
        (time.time(), site_id),
    )
    audit(db, actor, "receiver isolated", site_id, reason)


def release_receiver(db, site_id, actor):
    """3.0: ends the isolation.

    Args:
        db: Open database connection.
        site_id: Site ID of the receiver.
        actor: Who does it, for the log.
    """
    db.execute("UPDATE receivers SET isolated=NULL WHERE site_id=?", (site_id,))
    audit(db, actor, "isolation ended", site_id)


def add_receiver(db, site_id, actor, position=None, name=""):
    """Adds a site, still without a token.

    Args:
        db: Open database connection.
        site_id: Site ID of the receiver.
        actor: Who does it, for the log.
        position: (latitude, longitude) if it was surveyed, or None.
        name: Name on the map.
    """
    db.execute(
        "INSERT INTO receivers(site_id,token,created) VALUES(?,?,?)",
        (site_id, "new-" + secrets.token_hex(8), time.time()),
    )
    audit(db, actor, "receiver added", site_id)
    if position:
        approve_receiver(db, site_id, actor, position, name)


def remove_receiver(db, site_id, actor):
    """Removes a site. What it reported stays.

    Args:
        db: Open database connection.
        site_id: Site ID of the receiver.
        actor: Who does it, for the log.
    """
    # Its tokens never work again, whoever shows them.
    db.execute(
        """INSERT OR IGNORE INTO dead_tokens SELECT token, site_id, ? FROM receiver_tokens
        WHERE site_id=?""",
        (time.time(), site_id),
    )
    db.execute("UPDATE invitations SET ended=1 WHERE site_id=? AND used IS NULL", (site_id,))
    # A new computer that later gets the same ID must not receive the old one's settings.
    db.execute(
        """UPDATE config_revisions SET state='superseded', state_at=? WHERE site_id=?
        AND state NOT IN ('cancelled','superseded')""",
        (time.time(), site_id),
    )
    for table in ("receivers", "receiver_tokens"):
        db.execute(f"DELETE FROM {table} WHERE site_id=?", (site_id,))
    audit(db, actor, "receiver removed", site_id)


def approve_receiver(db, site_id, actor, position=None, name=None, said=None):
    """Makes a position the approved one: the given one, or what the receiver reports now.

    Args:
        db: Open database connection.
        site_id: Site ID of the receiver.
        actor: Who does it, for the log.
        position: (latitude, longitude), or None.
        name: Name on the map, or None.
        said: 2.8: the position that the client reports, if a person has corrected it.

    Raises:
        ValueError: If there is no position.
    """
    r = db.execute("SELECT * FROM receivers WHERE site_id=?", (site_id,)).fetchone()
    if r["mobile"]:  # 3.2: there is no position to approve
        db.execute(
            """UPDATE receivers SET status='approved', reason='', appr_lat=NULL, appr_lon=NULL,
            said_lat=NULL, said_lon=NULL, appr_name=? WHERE site_id=?""",
            (name or r["name"], site_id),
        )
        audit(db, actor, "mobile receiver approved", site_id)
        return
    lat, lon = position or (r["lat"], r["lon"])
    if lat is None:
        raise ValueError("this receiver has not reported a position yet")
    db.execute(
        """UPDATE receivers SET status='approved', reason='', appr_lat=?, appr_lon=?,
        appr_name=?, said_lat=?, said_lon=? WHERE site_id=?""",
        (lat, lon, name or r["name"], *(said or (None, None)), site_id),
    )
    before = "none" if r["appr_lat"] is None else f"{r['appr_lat']:.6f}, {r['appr_lon']:.6f}"
    audit(
        db,
        actor,
        "position approved",
        site_id,
        f"{lat:.6f}, {lon:.6f} (before: {before})"
        + (f", corrected: the client says {said[0]:.6f}, {said[1]:.6f}" if said else ""),
    )


def quarantine_receiver(db, site_id, actor, reason):
    """Stops trusting a site. Its reports are still stored, but count for nothing.

    Args:
        db: Open database connection.
        site_id: Site ID of the receiver.
        actor: Who does it, for the log.
        reason: Why, for those who look at it later.
    """
    db.execute(
        "UPDATE receivers SET status='quarantined', reason=? WHERE site_id=?", (reason, site_id)
    )
    audit(db, actor, "quarantined", site_id, reason)


def distance_m(lat, lon, lat0, lon0):
    """Returns the distance of two points in meters.

    Args:
        lat: Latitude of the first.
        lon: Longitude of the first.
        lat0: Latitude of the second.
        lon0: Longitude of the second.
    """
    kx = math.cos(math.radians((lat + lat0) / 2))
    return 6371000 * math.radians(1) * math.hypot((lon - lon0) * kx, lat - lat0)


def corrected(r, lat, lon, tolerance_m):
    """2.8: does the client still say what a Super Admin has corrected?

    Args:
        r: Row of the receiver.
        lat: Latitude that the client reports.
        lon: Longitude that the client reports.
        tolerance_m: See [receivers] position_tolerance_m.
    """
    return (
        r["said_lat"] is not None
        and r["appr_lat"] is not None
        and distance_m(lat, lon, r["said_lat"], r["said_lon"]) <= tolerance_m
    )


def save_heartbeat(db, site_id, h, tolerance_m):
    """Stores what a receiver reports about itself. This never changes its approved position."""
    r = db.execute("SELECT * FROM receivers WHERE site_id=?", (site_id,)).fetchone()
    status, reason = r["status"], r["reason"]
    if r["mobile"]:  # 3.2: it says nothing about its place, and nothing about it is stored here
        h = {**h, "lat": None, "lon": None}
        if status == "moved":
            status, reason = "approved", ""
    elif corrected(r, h["lat"], h["lon"], tolerance_m):
        h = {**h, "lat": r["appr_lat"], "lon": r["appr_lon"]}
    if not r["mobile"] and status in ("approved", "moved") and r["appr_lat"] is not None:
        moved = distance_m(h["lat"], h["lon"], r["appr_lat"], r["appr_lon"])
        if moved > tolerance_m:
            new = "moved", f"reports a position {moved / 1609.344:.2f} miles from the approved one"
        else:
            new = "approved", ""
        if new[0] != status:
            audit(
                db,
                "receiver",
                "position mismatch" if new[0] == "moved" else "position matches again",
                site_id,
                f"reported {h['lat']:.6f}, {h['lon']:.6f}",
            )
        status, reason = new
    db.execute(
        """UPDATE receivers SET name=?,lat=?,lon=?,last_seen=?,clock_error=?,version=?,sdrs=?,
        health=?,status=?,reason=? WHERE site_id=?""",
        (
            h["name"],
            h["lat"],
            h["lon"],
            h["received"],
            h["clock_error"],
            h["version"],
            json.dumps(h["sdrs"]),
            json.dumps(h["health"]),
            status,
            reason,
            site_id,
        ),
    )
    return confirm_listener(db, site_id)


def receivers(db):
    """Lists all sites, as the website may show them.

    Args:
        db: Open database connection.

    Returns:
        Dictionaries without tokens and addresses.
    """
    out = []
    for r in db.execute("SELECT * FROM receivers ORDER BY site_id"):
        r = dict(r)
        # Not for everybody who sees the map: the Devices page has these, for those who may see
        # them.
        for k in (
            "token",
            "last_ip",
            "boot_id",
            "booted",
            "started",
            "running",
            "remote_ok",
            "config_rev",
            "said_lat",
            "said_lon",
            "renew",
            "next_token",
            "trail_wanted",
        ):
            del r[k]
        r["sdrs"], r["health"] = json.loads(r["sdrs"] or "[]"), json.loads(r["health"] or "{}")
        r["reported"] = {"name": r["name"], "lat": r["lat"], "lon": r["lon"]}
        if r["mobile"]:
            r["name"], r["lat"], r["lon"] = r["appr_name"] or r["name"], None, None
        # The map shows the approved position, whatever the site says now.
        elif r["appr_lat"] is not None:
            r["name"], r["lat"], r["lon"] = (
                r["appr_name"] or r["name"],
                r["appr_lat"],
                r["appr_lon"],
            )
        for k in ("appr_name", "appr_lat", "appr_lon"):
            del r[k]
        out.append(r)
    return out


# ---- observations ----

# What makes up a finished observation. Once stored, none of it changes any more.
FINAL = (
    "sdr",
    "start",
    "end",
    "duration",
    "ctcss_expected",
    "ctcss_measured",
    "ctcss_ok",
    "snr_db",
    "snr_max_db",
    "snr_avg_db",
    "rssi_dbfs",
    "offset_hz",
    "iq_rate",
)
# Added in 1.8. Rows of earlier versions hold nothing here to compare with.
FINAL_NEW = ("iq_samples", "lost_ms", "incomplete", "clock_synced", "clock_error_ms")
CLOCK_LIMIT_S = 2.0
MAX_SDRS = 8  # that one receiver may have. Its own settings allow 3 unless they are changed


def time_problem(r, now, site_clock_error):
    """Why the times of a report cannot be trusted, or an empty text."""
    if r["clock_synced"] is False:
        return "the receiver's clock was not synchronized"
    if r["clock_jump"]:
        return "the receiver's clock was changed during the recording"
    if r["clock_error_ms"] is not None and r["clock_error_ms"] > CLOCK_LIMIT_S * 1000:
        return "the receiver's clock may be off by more than 2 seconds"
    if r["start"] > now + CLOCK_LIMIT_S:
        return "the start time was in the future when the report arrived"
    if (
        r["state"] == "start"
        and site_clock_error is not None
        and abs(site_clock_error) > CLOCK_LIMIT_S
    ):
        return f"the receiver's clock differed from the server's by {abs(site_clock_error):.0f} seconds"
    return ""


def save_reception(db, site_id, r, window):
    """Adds or refreshes a reception, and groups it into a transmission.

    Returns (what happened, tx id). What happened is 'saved', 'same' for a repeated final
    report, 'late' for a live message about a finished reception, or 'conflict' for a report
    that contradicts a finished one: that is kept in `conflicts`, and changes nothing. 'guid'
    means that the GUID is wrong: another recording has it, or this one has a different one.
    """
    now = time.time()
    r = {
        "lost_ms": 0,
        "incomplete": False,
        "iq_samples": None,
        "clock_synced": None,
        "clock_error_ms": None,
        "clock_jump": False,
        "guid": None,
        "keyup": None,
        "path": None,
        **r,
    }
    old = db.execute(
        """SELECT r.*, t.frequency FROM receptions r JOIN transmissions t ON t.id=r.tx_id
        WHERE r.id=?""",
        (r["id"],),
    ).fetchone()
    ended = r["state"] == "end"
    # A GUID stays with its recording for good.
    if r["guid"]:
        other = db.execute(
            "SELECT id FROM receptions WHERE guid=? AND id<>?", (r["guid"], r["id"])
        ).fetchone()
        if other or old and old["guid"] not in (None, r["guid"]):
            add_conflict(db, r["id"], site_id, "guid", r)
            return "guid", old["tx_id"] if old else None
    if old and (old["end"] is not None or old["incomplete"]):
        if not ended:
            return "late", old["tx_id"]
        new_known = old["iq_samples"] is not None
        differs = [
            k
            for k in ("frequency", *FINAL, *(FINAL_NEW if new_known else ()))
            if (old[k] or 0) != (r[k] or 0)
        ]
        if not differs:
            return "same", old["tx_id"]
        add_conflict(db, r["id"], site_id, "report", {**r, "differs": differs})
        return "conflict", old["tx_id"]
    site = db.execute("SELECT * FROM receivers WHERE site_id=?", (site_id,)).fetchone()
    problem = time_problem(r, now, site["clock_error"]) or (old["time_reason"] if old else "")
    # A report that waited out an internet outage must not light up the map as live.
    active = not ended and now - r["start"] - (r["duration"] or 0) < 30
    vals = {
        "active": int(active),
        "updated": now,
        "start": r["start"],
        "end": r["end"] if ended else None,
        **{
            k: r[k]
            for k in (
                "duration",
                "ctcss_expected",
                "ctcss_measured",
                "snr_db",
                "snr_max_db",
                "rssi_dbfs",
                "offset_hz",
                "iq_rate",
                "snr_avg_db",
                "iq_samples",
                "clock_error_ms",
                "lost_ms",
            )
        },
        "guid": r["guid"] or (old["guid"] if old else None),
        "keyup": json.dumps(r["keyup"]) if r["keyup"] else None,
        "ctcss_ok": int(bool(r["ctcss_ok"])),
        "incomplete": int(bool(r["incomplete"])),
        "clock_synced": None if r["clock_synced"] is None else int(r["clock_synced"]),
        "time_ok": int(not problem),
        "time_reason": problem,
    }
    if site[
        "mobile"
    ]:  # 3.2: the place belongs to the recording, and can still change while it runs
        vals.update(spot(r["path"], r.get("typed"), old))
    if old:
        tx = old["tx_id"]
        db.execute(
            f"UPDATE receptions SET {','.join(k + '=?' for k in vals)} WHERE id=?",
            (*vals.values(), r["id"]),
        )
    else:
        tx = None if problem else _find_transmission(db, r, site_id, window)
        if tx is None:
            tx = db.execute(
                "INSERT INTO transmissions(frequency,start,active) VALUES(?,?,1)",
                (r["frequency"], r["start"]),
            ).lastrowid
            if not problem:
                _add_listeners(db, tx, r, now)
        approved = site["appr_lat"] is not None
        vals.update(
            id=r["id"],
            tx_id=tx,
            site_id=site_id,
            sdr=r["sdr"],
            received=now,
            site_name=approved and site["appr_name"] or site["name"],
            mobile=site["mobile"],
            reported_lat=site["lat"],
            reported_lon=site["lon"],
            trusted=int(site["status"] == "approved" and not site["mobile"]),
            trust_reason="readings of mobile receivers are not used yet"
            if site["mobile"]
            else {
                "approved": "",
                "pending": "the site's position is not approved yet",
            }.get(site["status"], site["reason"] or site["status"]),
        )
        if not site["mobile"]:
            vals.update(
                lat=site["appr_lat"] if approved else site["lat"],
                lon=site["appr_lon"] if approved else site["lon"],
            )
        db.execute(
            f"INSERT INTO receptions({','.join(vals)}) VALUES({','.join('?' * len(vals))})",
            tuple(vals.values()),
        )
    refresh_transmission(db, tx)
    return "saved", tx


GPS_OLD_S = 10  # 3.2: a GPS reading older than this is not where the car is


def spot(path, typed, old=None):
    """3.2: finds where a mobile receiver heard a signal best.

    Args:
        path: The checked points of the recording, or None.
        typed: Whether the position was typed in, because there is no GPS.
        old: The recording as stored so far, or None.

    Returns:
        The columns lat, lon, place and path.
    """
    if not path:  # a report without points takes nothing away
        if old:
            return {k: old[k] for k in ("lat", "lon", "place", "path")}
        return {"lat": None, "lon": None, "place": "none", "path": None}
    good = [p for p in path if typed or p[4] is not None and p[4] <= GPS_OLD_S]
    if good:
        best = max(good, key=lambda p: -999 if p[3] is None else p[3])
    else:  # the last place that is known
        best = min(path, key=lambda p: 1e12 if p[4] is None else p[4])
    return {
        "lat": best[1],
        "lon": best[2],
        "place": "typed" if typed else "gps" if good else "old",
        "path": json.dumps(path, separators=(",", ":")),
    }


def add_conflict(db, rx_id, site_id, kind, body):
    """Keeps a report that contradicts a finished one. At most 20 for each reception.

    Args:
        db: Open database connection.
        rx_id: ID of the reception.
        site_id: Site ID of the receiver.
        kind: What differs, such as "iq".
        body: The report.
    """
    if (
        db.execute("SELECT COUNT(*) FROM conflicts WHERE reception_id=?", (rx_id,)).fetchone()[0]
        < 20
    ):
        db.execute(
            "INSERT INTO conflicts(reception_id,site_id,received,kind,body) VALUES(?,?,?,?,?)",
            (rx_id, site_id, time.time(), kind, json.dumps(body)),
        )


def _add_listeners(db, tx, r, now):
    """Notes which trusted sites were listening for this signal.

    Skipped for reports that come late.
    """
    if now - r["start"] > 60:
        return
    for site in db.execute(
        "SELECT * FROM receivers WHERE status='approved' AND mobile=0 AND last_seen>?", (now - 45,)
    ).fetchall():
        squelch = [
            c.get("squelch_db") or 8.0
            for s in json.loads(site["sdrs"] or "[]")
            if s["ok"]
            for c in s["channels"]
            if c["frequency"] == r["frequency"]
            and abs(c["ctcss"] - (r["ctcss_expected"] or c["ctcss"])) < 1
        ]
        if squelch:
            db.execute(
                """INSERT OR IGNORE INTO listeners(tx_id,site_id,lat,lon,squelch_db)
                VALUES(?,?,?,?,?)""",
                (tx, site["site_id"], site["appr_lat"], site["appr_lon"], min(squelch)),
            )


def confirm_listener(db, site_id):
    """Notes that a site was listening during the last transmissions.

    Called at each check-in: only now is it certain that the site was running, and not
    switched off. Returns the transmissions this changes.
    """
    rows = db.execute(
        """SELECT l.tx_id FROM listeners l JOIN transmissions t ON t.id=l.tx_id
        WHERE l.site_id=? AND l.confirmed=0 AND t.start>?""",
        (site_id, time.time() - 60),
    ).fetchall()
    for r in rows:
        db.execute(
            "UPDATE listeners SET confirmed=1 WHERE tx_id=? AND site_id=?", (r["tx_id"], site_id)
        )
    return [
        r["tx_id"]
        for r in rows
        if not db.execute(
            "SELECT 1 FROM receptions WHERE tx_id=? AND site_id=?", (r["tx_id"], site_id)
        ).fetchone()
    ]


def location_data(db, tx, mobile=False):
    """What an estimate may use: only trusted, complete readings with good times.

    3.2: readings of mobile receivers are left out, and mentioned only to who may see them (mobile).

    Returns ([(lat, lon, level)] of sites that heard it, [(lat, lon, squelch)] of the sites that
    were listening, [reasons why some sites were left out]).
    """
    heard, everyone, left_out, used = {}, set(), [], []
    for r in db.execute("SELECT * FROM receptions WHERE tx_id=? AND mobile<=?", (tx, int(mobile))):
        everyone.add(r["site_id"])
        why = (
            r["trust_reason"]
            if not r["trusted"]
            else r["time_reason"]
            if not r["time_ok"]
            else "samples were lost"
            if r["lost_ms"]
            else "the recording is incomplete"
            if r["incomplete"]
            else ""
        )
        if why:
            left_out.append(f"{r['site_id']}: {why}")
            continue
        # Receivers before version 1.7 send no average. Their last reading comes closest.
        level = r["snr_avg_db"] if r["snr_avg_db"] is not None else r["snr_db"]
        if level is not None and level > heard.get(r["site_id"], (0, 0, -99))[2]:
            heard[r["site_id"]] = (r["lat"], r["lon"], level)
        used.append(r)
    # The strongest site is the reference. One that heard a beginning or end at another time may
    # have heard another station, or only a part: its average level says nothing about this one.
    spans = site_spans(used)
    if heard:
        best = spans[max(heard, key=lambda s: heard[s][2])]
        for site in [s for s in heard if apart(spans[s], best)]:
            del heard[site]
            left_out.append(f"{site}: heard it begin or end at another time")
    silent = [
        (s["lat"], s["lon"], s["squelch_db"])
        for s in db.execute("SELECT * FROM listeners WHERE tx_id=? AND confirmed=1", (tx,))
        if s["site_id"] not in everyone
    ]
    return list(heard.values()), silent, sorted(set(left_out))


def _find_transmission(db, r, site_id, window):
    """Same frequency, and either started together or overlapping in time."""
    end = r["start"] + (r["duration"] or 0)
    rows = db.execute(
        """SELECT t.*, (SELECT MAX(COALESCE(end, start+duration)) FROM receptions
        WHERE tx_id=t.id) AS last FROM transmissions t
        WHERE frequency=? AND start<=? AND start>=? AND NOT EXISTS(
            SELECT 1 FROM receptions WHERE tx_id=t.id AND time_ok=0)""",
        (r["frequency"], end + window, r["start"] - 86400),
    ).fetchall()
    best = None
    for t in rows:
        last = time.time() if t["active"] else (t["last"] or t["start"])
        together = abs(t["start"] - r["start"]) <= window
        overlap = r["start"] < last and t["start"] < end
        if not (together or overlap):
            continue
        # The same site hearing two separate, short keyings means two transmissions.
        if (
            not overlap
            and db.execute(
                "SELECT 1 FROM receptions WHERE tx_id=? AND site_id=?", (t["id"], site_id)
            ).fetchone()
        ):
            continue
        gap = abs(t["start"] - r["start"])
        if best is None or gap < best[0]:
            best = (gap, t["id"])
    return best[1] if best else None


def refresh_transmission(db, tx):
    """Computes start, end and state of a transmission from its receptions.

    Args:
        db: Open database connection.
        tx: Number of the transmission.
    """
    db.execute(
        """UPDATE transmissions SET
        start=(SELECT MIN(start) FROM receptions WHERE tx_id=:t),
        active=(SELECT MAX(active) FROM receptions WHERE tx_id=:t),
        end=(SELECT CASE WHEN MAX(active)=1 THEN NULL
             ELSE MAX(COALESCE(end, start+duration)) END FROM receptions WHERE tx_id=:t),
        cleared=(SELECT CASE WHEN MAX(active)=1 THEN 0 ELSE cleared END
             FROM receptions WHERE tx_id=:t)
        WHERE id=:t""",
        {"t": tx},
    )


def close_stale(db, seconds):
    """Ends receptions whose receiver went silent, for example after a power cut."""
    rows = db.execute(
        "SELECT id, tx_id FROM receptions WHERE active=1 AND updated<?", (time.time() - seconds,)
    ).fetchall()
    for r in rows:
        db.execute("UPDATE receptions SET active=0 WHERE id=?", (r["id"],))
        refresh_transmission(db, r["tx_id"])
    return {r["tx_id"] for r in rows}


SPREAD_S = 3.0  # sites that start or end further apart may have heard different stations


def site_spans(receptions):
    """{site: (first start, last end or None)}. A weak signal can come in several pieces."""
    out = {}
    for r in receptions:
        first, last = out.get(r["site_id"], (r["start"], 0))
        out[r["site_id"]] = (
            min(first, r["start"]),
            max(last, r["end"] or 0) if last is not None and r["end"] else None,
        )
    return out


def apart(a, b):
    """Returns whether two readings are too far apart to have the same source.

    Args:
        a: (start, end), where the end can be None.
        b: (start, end), where the end can be None.
    """
    return abs(a[0] - b[0]) > SPREAD_S or bool(a[1] and b[1] and abs(a[1] - b[1]) > SPREAD_S)


def doubts(t):
    """What is uncertain about a transmission, in words for the reader."""
    rx, out = t["receptions"], []
    spans = list(site_spans(rx).values())
    if any(apart(a, b) for a in spans for b in spans):
        out.append(
            "The sites heard it begin or end at different times. This may be more than one transmission."
        )
    for test, text in (
        (lambda r: not r["trusted"] and not r.get("mobile"), "Not verified"),
        (lambda r: not r["time_ok"], "Time uncertain"),
        (lambda r: r["lost_ms"], "Samples were lost"),
        (lambda r: r["incomplete"], "Recording cut short"),
    ):
        sites = sorted({r["site_id"] for r in rx if test(r)})
        if sites:
            out.append(f"{text}: {', '.join(sites)}.")
    return out


def clear_list(db, actor, flagged):
    """2.2: takes all finished transmissions out of the list. Nothing is deleted.

    Args:
        db: Open database connection.
        actor: Who does it, for the log.
        flagged: Whether to take out those that are flagged, too.

    Returns:
        How many there were.
    """
    n = db.execute(
        "UPDATE transmissions SET cleared=1 WHERE cleared=0 AND active=0 AND (flagged=0 OR ?)",
        (int(flagged),),
    ).rowcount
    audit(
        db,
        actor,
        "list cleared",
        "transmissions",
        f"{n}, flagged ones {'too' if flagged else 'kept'}",
    )
    return n


def restore_list(db, actor):
    """2.2: puts everything back into the list that clear_list() took out.

    Args:
        db: Open database connection.
        actor: Who does it, for the log.

    Returns:
        How many there were.
    """
    n = db.execute("UPDATE transmissions SET cleared=0 WHERE cleared=1").rowcount
    audit(db, actor, "list restored", "transmissions", str(n))
    return n


# 2.6: columns that only the Signal Analysis page shows, to Super Admins and Super Users.
PRIVATE = (
    "path guid keyup keyup_state keyup_bytes keyup_sha256 print print_at mark test_radio archived"
).split()


def transmissions(db, where="1", args=(), limit=200, mobile=False):
    """Lists transmissions with everything that belongs to them, newest first.

    Args:
        db: Open database connection.
        where: Condition in SQL. Never made of text from outside.
        args: Values for the ? in it.
        limit: How many at most.
        mobile: 3.2: whether to show what mobile receivers heard. If not, there is no trace of them.

    Returns:
        Dictionaries for the web page.
    """
    txs = [
        dict(t)
        for t in db.execute(
            f"""SELECT * FROM transmissions WHERE cleared=0 AND {where}
                AND EXISTS(SELECT 1 FROM receptions r WHERE r.tx_id=transmissions.id AND r.mobile<=?)
                ORDER BY start DESC LIMIT ?""",
            (*args, int(mobile), limit),
        )
    ]
    by_id = {t["id"]: t for t in txs}
    # What is uncertain is said with each one.
    for t in txs:
        del t["edited_by"], t["cleared"]  # a user name: it is in the log
        t["receptions"], t["silent"], t["unknown"] = [], [], []
    # In portions, because SQLite limits the number of values.
    ids = list(by_id)
    for i in range(0, len(ids), 500):
        part = ids[i : i + 500]
        for r in db.execute(
            f"""SELECT * FROM receptions WHERE mobile<=? AND tx_id IN ({",".join("?" * len(part))})
                ORDER BY snr_max_db DESC""",
            (int(mobile), *part),
        ):
            row = {k: v for k, v in dict(r).items() if k not in PRIVATE}
            if r["mobile"]:
                row["points"] = r["path"].count("[") - 1 if r["path"] else 0
            else:
                del row["mobile"], row["place"]
            by_id[r["tx_id"]]["receptions"].append(row)
        for r in db.execute(
            f"""SELECT tx_id, site_id, confirmed FROM listeners WHERE tx_id IN
                ({",".join("?" * len(part))}) ORDER BY site_id""",
            part,
        ):
            if all(x["site_id"] != r["site_id"] for x in by_id[r["tx_id"]]["receptions"]):
                by_id[r["tx_id"]]["silent" if r["confirmed"] else "unknown"].append(r["site_id"])
    for t in txs:
        if not mobile:  # begin and end follow from what is shown
            rx = t["receptions"]
            t["start"] = min(r["start"] for r in rx)
            t["active"] = max(r["active"] for r in rx)
            t["end"] = (
                None
                if t["active"]
                else max(r["end"] or r["start"] + (r["duration"] or 0) for r in rx)
            )
        t["doubts"] = doubts(t) if t["receptions"] else []
        # Sites are matched by time and frequency alone, so a group is always a best guess.
        t["grouping"] = (
            "tentative" if len({r["site_id"] for r in t["receptions"]}) > 1 else "single site"
        )
    return txs
