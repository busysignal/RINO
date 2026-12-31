"""rino-ctl: manages users and receivers. Run it on the server."""

import argparse
import getpass
import json
import logging
import os
import re
import sys
import time

from . import __version__, accounts, conffile, config, db as store, enroll
from .accounts import (
    EMAIL_RE,
    NAME_RE,
    ROLE_NAMES,
    ROLES,
    Problem,
    access_password,
    clear_mfa,
    end_access_password,
    is_last_admin,
    new_access_password,
    send_mail,
    weak,
)


def ask_password():
    """Asks for a new password twice, or reads it from a pipe.

    Returns:
        The password.
    """
    if not sys.stdin.isatty():
        password = sys.stdin.readline().rstrip("\n")
    else:
        password = getpass.getpass(f"Password (at least {accounts.MIN_PASSWORD} characters): ")
        if getpass.getpass("Repeat it: ") != password:
            sys.exit("The passwords do not match.")
    if problem := weak(password):
        sys.exit(problem)
    return password


ACTOR = "rino-ctl " + (os.environ.get("SUDO_USER") or os.environ.get("USER") or "root")


class JsonLines(logging.Formatter):
    """One JSON object per line, for log collectors ([network] log_format = json)."""

    def format(self, record):
        """Formats one message as JSON.

        Args:
            record: The message, from Python's logging.

        Returns:
            One line.
        """
        out = {
            "time": round(record.created, 3),
            "level": record.levelname,
            "part": record.name,
            "message": record.getMessage(),
        }
        if record.exc_info:
            out["error"] = self.formatException(record.exc_info)
        return json.dumps(out)


def main():
    # The commands and their options.
    """Reads the command line, and runs the command."""
    ap = argparse.ArgumentParser(prog="rino-ctl", description=__doc__)
    ap.add_argument("-c", "--config", default="/etc/rino/server.conf")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="what", required=True)
    sub.add_parser("serve", help="run the web server (used by systemd)")
    u = sub.add_parser(
        "user",
        help="people who may use the website",
        description="add NAME [--admin] [--email ADDRESS] | passwd NAME | role NAME superadmin|superuser|readonly | "
        "email NAME ADDRESS | mfa-reset NAME | disable NAME | enable NAME | "
        "remove NAME | list",
    )
    u.add_argument(
        "action",
        choices=[
            "add",
            "passwd",
            "role",
            "email",
            "mfa-reset",
            "disable",
            "enable",
            "remove",
            "list",
        ],
    )
    u.add_argument("name", nargs="?")
    u.add_argument("value", nargs="?")
    u.add_argument("--admin", action="store_true", help="make the new user a Super Admin")
    u.add_argument("--superuser", action="store_true", help="make the new user a Super User")
    u.add_argument("--email", default="", help="email address of the new user")
    r = sub.add_parser("receiver", help="SDR receiver sites")
    r.add_argument(
        "action",
        choices=[
            "add",
            "approve",
            "quarantine",
            "new-token",
            "revoke",
            "remove",
            "list",
            "waiting",
            "accept",
            "refuse",
            "isolate",
            "release",
            "invite",
        ],
    )
    r.add_argument("name", nargs="?", metavar="SITE-ID")
    r.add_argument(
        "code", nargs="?", metavar="CODE", help="with accept and refuse: the code the client shows"
    )
    r.add_argument(
        "--position", metavar="LAT,LON", help="the surveyed antenna position, for add and approve"
    )
    r.add_argument(
        "--mobile",
        action="store_true",
        help="with add and invite: a receiver in a car, with a GPS",
    )
    r.add_argument("--reason", default="", help="why, for quarantine and isolate")
    r.add_argument(
        "--days", type=float, default=0, help="with invite: how long the invitation works"
    )
    r.add_argument(
        "--overlap",
        type=float,
        default=0,
        metavar="HOURS",
        help="with new-token: the present token keeps working this long",
    )
    r.add_argument(
        "--expires", type=float, metavar="DAYS", help="the new token stops working after this"
    )
    e = sub.add_parser("email-test", help="send a test message with the [email] settings")
    e.add_argument("address")
    s = sub.add_parser("settings", help="settings changed on the Admin page")
    s.add_argument("action", choices=["list", "reset"])
    sub.add_parser("conf", help="every option, its value, and where the value comes from")
    sub.add_parser("check-config", help="check the settings, without starting anything")
    l = sub.add_parser("audit", help="who changed users, sites and settings")
    l.add_argument("--last", type=int, default=50)
    l.add_argument(
        "--verify", action="store_true", help="check that no entry was altered or removed"
    )
    l.add_argument(
        "--json", action="store_true", help="one JSON object per line, for other systems"
    )
    d = sub.add_parser(
        "device",
        help="remote receivers: uptime, events and settings. Changes are made on the website",
    )
    d.add_argument("action", choices=["list", "events", "settings"])
    d.add_argument("name", nargs="?", metavar="SITE-ID")
    d.add_argument("--days", type=int, default=30)
    p = sub.add_parser(
        "shared-password", help="read only access without a user name, for at most 30 days"
    )
    p.add_argument("action", choices=["new", "end", "status"])
    m = sub.add_parser("map-link", help="a secret link that shows only the map, without a login")
    m.add_argument("action", choices=["new", "end", "status"])
    m.add_argument(
        "--days", type=float, default=0, help="with new: it ends after this. 0 = never by itself"
    )
    m.add_argument(
        "--no-names",
        action="store_true",
        help="with new: visitors do not see which sites these are",
    )
    sub.add_parser("conflicts", help="reports that contradicted a finished observation")
    sub.add_parser(
        "support-bundle",
        help="write a file without secrets, for asking for help, to standard output",
    )
    a = ap.parse_args()
    # Every command needs the settings.
    try:
        cfg = config.load(a.config)
    except Exception as e:
        sys.exit(f"Problem in {a.config}: {e}")
    conffile.use("rino_server", cfg.tuned)  # 2.7: options that replace fixed values
    # Commands that do not need the database.
    if a.what == "conf":
        print(
            "\n".join(
                conffile.listing(conffile.read(a.config), conffile.from_website(cfg.website_path))
            )
        )
        return
    if a.what == "serve":
        from .app import run

        handler = logging.StreamHandler()
        handler.setFormatter(
            JsonLines()
            if cfg.log_format == "json"
            else logging.Formatter("%(levelname)s %(name)s: %(message)s")
        )
        logging.basicConfig(level=logging.INFO, handlers=[handler])
        for w in cfg.warnings:
            logging.warning("server.conf: %s", w)
        return run(cfg)
    if a.what == "check-config":
        for w in cfg.warnings:
            print("Note:", w)
        print("The settings are OK.")
        return
    if a.what == "support-bundle":
        from .support import bundle

        if sys.stdout.isatty():
            sys.exit(
                "Send it to a file:  sudo rino-ctl support-bundle > " + bundle(cfg, a.config)[0]
            )
        sys.stdout.buffer.write(bundle(cfg, a.config)[1])
        return
    if a.what == "email-test":
        if not cfg.mail_enabled:
            sys.exit("Set enabled = yes under [email] first.")
        try:
            send_mail(cfg, a.address, "RINO: test", "Email from RINO works.\n")
        except Exception as e:
            sys.exit(
                f"Email FAILED: {e or type(e).__name__}\nIf this is a time-out, your hosting provider may be blocking "
                f"port {cfg.mail_port}: see the guide."
            )
        print(f"Sent to {a.address}.")
        return
    # All others do.
    db = store.connect(cfg.db_path)
    if a.what == "audit" and a.verify:
        n, problem = store.verify_log(db)
        if problem:
            sys.exit(f"DAMAGED after {n} good entries: {problem}.")
        print(
            f"Good: {n} entries, none altered or missing. Newest hash: "
            + db.execute("SELECT hash FROM audit ORDER BY id DESC LIMIT 1").fetchone()["hash"]
        )
        return
    if a.what == "audit" and a.json:
        for e in db.execute(
            "SELECT * FROM (SELECT * FROM audit ORDER BY id DESC LIMIT ?) ORDER BY id", (a.last,)
        ):
            print(json.dumps(dict(e), ensure_ascii=False))
        return
    if a.what == "device":
        return device(db, a)
    if a.what == "shared-password":
        return shared_password(db, a, cfg)
    if a.what == "map-link":
        return map_link(db, a, cfg)
    if a.what == "audit":
        for e in db.execute(
            "SELECT * FROM (SELECT * FROM audit ORDER BY id DESC LIMIT ?) ORDER BY id", (a.last,)
        ):
            print(
                f"{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(e['time']))}  {e['actor']:<20} "
                f"{e['ip']:<16} {e['action']:<26} {e['subject']:<16} {e['detail']}"
            )
        return
    # Lists, and settings that the Admin page changed.
    if a.what == "conflicts":
        for e in db.execute("SELECT * FROM conflicts ORDER BY id"):
            print(
                f"{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(e['received']))}  {e['reception_id']}  "
                f"{e['kind']}  {e['body']}"
            )
        return
    if a.what == "settings":
        rows = db.execute("SELECT * FROM settings ORDER BY key").fetchall()
        if a.action == "reset":
            db.execute("DELETE FROM settings")
            store.audit(db, ACTOR, "settings changed", "website", "back to server.conf")
            print("Done. Restart the server: sudo systemctl restart rino-server")
        for row in rows if a.action == "list" else []:
            print(f"{row['key']} = {row['value']}")
        return
    # Users and receivers have functions of their own.
    if a.action not in ("list", "waiting") and not a.name:
        sys.exit("Give a name, for example: " + ap.prog + f" {a.what} {a.action} NAME")
    return user(db, a) if a.what == "user" else receiver(db, a, cfg)


def device(db, a):
    """Shows remote receivers: rino-ctl device list, events or settings.

    Args:
        db: Open database connection.
        a: The command line.
    """
    from . import devices

    def when(t):
        """Writes a time in the server's time zone.

        Args:
            t: Unix seconds, or None for never.
        """
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t)) if t else "never"

    if a.action == "list":
        up = devices.uptime(db, a.days)
        for r in db.execute("SELECT * FROM receivers ORDER BY site_id"):
            c, u = devices.latest_revision(db, r["site_id"]), up.get(r["site_id"])
            print(
                f"{r['site_id']:<20} {'online' if r['online'] else 'offline':<8} "
                f"{'-' if not u else format(u['pct'], '.2f') + '%':>8} in {a.days} days  {r['last_ip'] or '-':<16} "
                f"RINO {r['version'] or '-':<8} "
                + (f"settings revision {c['rev']} {c['state']}" if c else "own settings")
            )
        return
    if not a.name:
        sys.exit("Give the site ID.")
    site = a.name.upper()
    if a.action == "events":
        for e in db.execute(
            "SELECT * FROM device_events WHERE site_id=? AND time>? ORDER BY time, id",
            (site, time.time() - a.days * 86400),
        ):
            print(f"{when(e['time'])}  {e['kind']:<9} {e['detail']}")
        return
    for c in db.execute("SELECT * FROM config_revisions WHERE site_id=? ORDER BY rev", (site,)):
        print(
            f"Revision {c['rev']}: {c['state']} since {when(c['state_at'])}  {c['detail']}\n"
            f"  ordered {when(c['created'])} by {c['author']} ({ROLE_NAMES.get(c['author_role'])}) from {c['ip']}\n"
            f"  reason: {c['reason']}\n  change: {c['summary']}\n  delivered {when(c['delivered'])}, first check "
            f"{when(c['applied'])}, confirmed {when(c['confirmed'])}\n  SHA-256 {c['sha256']}\n"
        )


def shared_password(db, a, cfg):
    """Makes, ends or shows the shared password.

    Args:
        db: Open database connection.
        a: The command line.
        cfg: The settings in use.
    """
    if a.action == "status":
        row = access_password(db)
        print(
            f"Made by {row['created_by']}, ends in {(row['expires'] - time.time()) / 86400:.1f} days, "
            f"used {row['uses']} times."
            if row
            else "There is none."
        )
        return
    db.execute("BEGIN IMMEDIATE")
    try:
        text = (
            new_access_password(db, ACTOR, cfg.access_days)
            if a.action == "new"
            else end_access_password(db, ACTOR)
        )
    except Problem as e:
        sys.exit(str(e))
    db.execute("COMMIT")
    print(
        f"{text}\nIt works for {cfg.access_days:g} days and is shown only once. The one before no longer works."
        if text
        else "Done. Everybody who used it was logged out."
    )


def map_link(db, a, cfg):
    """2.2: makes, ends or shows the secret link to the map.

    Args:
        db: Open database connection.
        a: The command line.
        cfg: The settings in use.
    """
    from . import maplink

    if a.action == "status":
        row = maplink.present_link(db)
        print(
            f"Made by {row['created_by']} on {time.ctime(row['created'])}, opened {row['uses']} times. "
            + (
                f"It ends on {time.ctime(row['expires'])}. "
                if row["expires"]
                else "It has no end. "
            )
            + ("With" if row["names"] else "Without")
            + " the names of the sites."
            if row
            else "There is none."
        )
        for v in maplink.visitors(db):
            print(f"  {v['address']:<40} {v['times']} times, last on {time.ctime(v['last'])}")
        return
    db.execute("BEGIN IMMEDIATE")
    try:
        if a.action == "new":
            key = maplink.new_link(db, ACTOR, a.days or None, not a.no_names)
        else:
            key = maplink.end_link(db, ACTOR)
    except Problem as e:
        sys.exit(str(e))
    db.execute("COMMIT")
    print(
        f"{cfg.public_url or 'https://YOUR-SERVER'}/#map={key}\nIt is shown only once. "
        "Whoever has it sees the map without a login. The link before no longer works."
        if key
        else "Done. All maps that were opened with it close."
    )


def user(db, a):
    """Lists, adds and changes users.

    Args:
        db: Open database connection.
        a: The command line.
    """
    row = a.name and db.execute("SELECT * FROM users WHERE name=?", (a.name,)).fetchone()
    if a.action == "list":
        for u in db.execute("SELECT * FROM users ORDER BY name"):
            print(
                f"{u['name']:<20}  {ROLE_NAMES.get(u['role'], u['role']):<11} {'MFA' if u['mfa_secret'] else '-':<4} "
                f"{'DISABLED ' if u['disabled'] else ''}{u['email']}"
            )
        return
    # A new user.
    if a.action == "add":
        if row:
            sys.exit(f"{a.name} already exists.")
        if not NAME_RE.fullmatch(a.name):
            sys.exit("A user name has 1 to 64 letters, digits, or . _ @ -")
        if a.email and not EMAIL_RE.fullmatch(a.email):
            sys.exit("That is not an email address.")
        role = "admin" if a.admin else "superuser" if a.superuser else "readonly"
        store.add_user(db, a.name, store.hash_password(ask_password()), role, a.email)
        store.audit(db, ACTOR, "user added", a.name, role)
        print(f"Added {a.name} ({ROLE_NAMES[role]}).")
        return
    # Everything else needs a user who exists.
    if not row:
        sys.exit(f"There is no user {a.name}.")
    if a.action == "role":
        a.value = {
            "superadmin": "admin",
            "super-admin": "admin",
            "super-user": "superuser",
            "read-only": "readonly",
        }.get(a.value, a.value)
    if is_last_admin(db, row) and (
        a.action in ("remove", "disable") or a.action == "role" and a.value != "admin"
    ):
        sys.exit("This is the only Super Admin. Make someone else a Super Admin first.")
    if a.action == "passwd":
        db.execute(
            "UPDATE users SET password=? WHERE name=?",
            (store.hash_password(ask_password()), a.name),
        )
        db.execute("DELETE FROM resets WHERE user=?", (a.name,))
    elif a.action == "role":
        if a.value not in ROLES:
            sys.exit("Give the role: superadmin, superuser or readonly")
        db.execute("UPDATE users SET role=? WHERE name=?", (a.value, a.name))
        store.audit(db, ACTOR, "user: role", a.name, a.value)
        print(f"{a.name} is now {ROLE_NAMES[a.value]}.")
        return
    elif a.action == "email":
        if a.value and not EMAIL_RE.fullmatch(a.value):
            sys.exit("That is not an email address.")
        db.execute("UPDATE users SET email=? WHERE name=?", (a.value or "", a.name))
        store.audit(db, ACTOR, "user: email", a.name)
        print("Done.")
        return
    elif a.action == "mfa-reset":
        clear_mfa(db, a.name)
    elif a.action in ("disable", "enable"):
        db.execute(
            "UPDATE users SET disabled=? WHERE name=?", (int(a.action == "disable"), a.name)
        )
    else:
        store.remove_user(db, a.name)
    # After a change of access, the user has to log in again.
    db.execute("DELETE FROM sessions WHERE user=?", (a.name,))
    store.audit(db, ACTOR, f"user: {a.action}", a.name)
    print("Done. Any open sessions of this user were logged out.")


def receiver(db, a, cfg):
    """Lists, adds and changes receivers, and accepts clients that ask to join.

    Args:
        db: Open database connection.
        a: The command line.
        cfg: The settings in use.
    """
    if a.action == "list":
        for row in db.execute("SELECT * FROM receivers ORDER BY site_id"):
            seen = (
                f"seen {time.time() - row['last_seen']:.0f} s ago"
                if row["last_seen"]
                else "never connected"
            )
            print(
                f"{row['site_id']:<20} {row['status']:<12} {row['name'] or '':<30} {seen}  {row['reason']}"
            )
        return
    if a.action == "waiting":  # 2.1: clients that asked to join
        for w in enroll.waiting(db):
            print(
                f"{w['site_id']:<20} code {w['code']}  {w['lat']:.5f}, {w['lon']:.5f}  from {w['address']}  "
                f"{w['name']}"
                + ("" if w["invited"] else "  NOT INVITED")
                + (
                    ""
                    if not w["known"]
                    else "  REPLACES THE TOKEN OF THIS SITE"
                    if w["invited"]
                    else "  EXISTS ALREADY, NEEDS AN INVITATION"
                )
            )
        return
    site, position, now = a.name.upper(), None, time.time()
    # A client that asks to join: its code must fit.
    if a.action in ("accept", "refuse"):
        found = [
            w
            for w in enroll.waiting(db)
            if (w["site_id"], w["code"]) == (site, (a.code or "").upper())
        ]
        if not found:
            sys.exit(
                f"No request of {site} with that code is waiting. See: rino-ctl receiver waiting"
            )
        db.execute("BEGIN IMMEDIATE")
        try:
            enroll.decide(db, found[0]["id"], a.action == "accept", ACTOR)
        except enroll.Problem as e:
            sys.exit(str(e))
        db.execute("COMMIT")
        print("Done." + (" The client connects by itself." if a.action == "accept" else ""))
        return
    # Receivers that are known, and new ones.
    exists = db.execute("SELECT 1 FROM receivers WHERE site_id=?", (site,)).fetchone()
    if a.position:
        try:
            lat, lon = (float(v) for v in a.position.split(","))
            assert -90 <= lat <= 90 and -180 <= lon <= 180
            position = lat, lon
        except (ValueError, AssertionError):
            sys.exit("Give the position in degrees, for example --position=40.94900,-73.09400")
    if a.action == "invite":  # 3.0
        if not re.fullmatch(r"[A-Z0-9][A-Z0-9-]{1,31}", site):
            sys.exit("A site ID uses only letters, digits and dashes (2 to 32 characters).")
        db.execute("BEGIN IMMEDIATE")
        text = enroll.new_invitation(db, site, ACTOR, a.days or enroll.INVITE_DAYS)
        db.execute("COMMIT")
        how = "with install-mobile.sh, add" if a.mobile else "add"
        print(
            f"The invitation for {site}. It works once:  {text}\n\n"
            f"New receiver:              {how}  --id {site} --invite {text}  to the installer's options\n"
            f"Receiver with RINO on it:  sudo rino-receiver --join --invite {text}"
        )
        return
    if a.action != "add" and not exists:
        sys.exit(f"There is no receiver {site}.")
    db.execute("BEGIN IMMEDIATE")
    if a.action == "add":
        if not re.fullmatch(r"[A-Z0-9][A-Z0-9-]{1,31}", site):
            sys.exit("A site ID uses only letters, digits and dashes (2 to 32 characters).")
        if exists:
            sys.exit(f"{site} already exists. Use: receiver new-token {site}")
        if a.mobile:  # 3.2
            store.add_receiver(db, site, ACTOR)
            db.execute("UPDATE receivers SET mobile=1 WHERE site_id=?", (site,))
            store.approve_receiver(db, site, ACTOR)
        else:
            store.add_receiver(db, site, ACTOR, position)
    elif a.action == "approve":
        try:
            store.approve_receiver(db, site, ACTOR, position)
        except ValueError as e:
            sys.exit(f"Not possible: {e}. Give one with --position=LAT,LON")
    elif a.action == "quarantine":
        if not a.reason:
            sys.exit("Give a reason: --reason 'antenna was moved'")
        store.quarantine_receiver(db, site, ACTOR, a.reason)
    elif a.action == "isolate":
        store.isolate_receiver(db, site, ACTOR, a.reason)
    elif a.action == "release":
        store.release_receiver(db, site, ACTOR)
    elif a.action == "revoke":
        store.revoke_receiver(db, site, ACTOR)
    elif a.action == "remove":
        store.remove_receiver(db, site, ACTOR)
    if a.action not in ("add", "new-token"):
        db.execute("COMMIT")
        print("Done." + (" Its past recordings are kept." if a.action == "remove" else ""))
        return
    token = store.new_receiver_token(
        db, site, ACTOR, max(a.overlap, 0) * 3600, a.expires and now + a.expires * 86400
    )
    db.execute("COMMIT")
    if a.action == "new-token":
        print(
            f"The present token works for another {a.overlap:g} hours.\n"
            if a.overlap
            else "The present token no longer works.\n"
        )
    elif not position and not a.mobile:
        print("After the receiver has connected, approve its position on the Admin page.\n")
    # In lab mode the receiver's installer fills in the address, because each network may need
    # another one.
    lab = re.fullmatch(r"https://[0-9.]+", cfg.public_url)
    url = "" if lab else f"url = {cfg.public_url or 'https://YOUR-SERVER'}\n"
    if lab:
        print(
            "Lab mode: the receiver's installer fills in the server's address: "
            "sudo rino-update client --lab ADDRESS\n"
        )
    print(
        f"Put these lines in receiver.conf at the site. The token is shown only once.\n\n"
        f"[site]\nid = {site}\n\n[server]\n"
        f"{url}token = {token}"
    )


if __name__ == "__main__":
    main()
