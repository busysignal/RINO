"""Encrypted backups of the database, recordings and settings, and restoring them.

Called by /usr/local/bin/rino-backup, as root. Encryption is done by GnuPG with a passphrase file.
"""

import argparse
import contextlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time

from . import __version__, config
from . import db as store
from .storage import DATA, KEYUP, META, file_sha256

NAME = "RINO_{date}_v{version}_backup_{time}.tar.gpg"
WORK_FILES = ("rino.db", "manifest.json", "server.conf")


class BackupError(Exception):
    """A backup cannot be made or used. The text is meant for people."""

    pass


def gpg(arguments, passphrase_file):
    """Prepares a run of GnuPG that uses only the passphrase, and no keys of any user.

    Args:
        arguments: What to run.
        passphrase_file: File with the passphrase.

    Returns:
        (a temporary home folder to delete afterwards, the command line).

    Raises:
        BackupError: If the passphrase file is missing, too short, or readable by others.
    """
    if not os.path.isfile(passphrase_file) or os.path.getsize(passphrase_file) < 12:
        raise BackupError(f"{passphrase_file} must hold a passphrase of at least 12 characters")
    if os.stat(passphrase_file).st_mode & 0o077:
        raise BackupError(f"{passphrase_file} can be read by others: chmod 600 {passphrase_file}")
    home = tempfile.mkdtemp(prefix="rino-gpg-")
    os.chmod(home, 0o700)
    return home, [
        "gpg",
        "--homedir",
        home,
        "--batch",
        "--quiet",
        "--no-tty",
        "--pinentry-mode",
        "loopback",
        "--passphrase-file",
        passphrase_file,
        *arguments,
    ]


def recordings(db):
    """The recordings that a consistent copy must hold: {path below iq/: sha256 or None}."""
    out = {}
    for r in db.execute("SELECT id, site_id, iq_sha256 FROM receptions WHERE iq_state='stored'"):
        base = os.path.join(r["site_id"], r["id"].rsplit("_", 1)[1][:8], r["id"])
        out[base + DATA], out[base + META] = r["iq_sha256"], None
    for r in db.execute(
        "SELECT id, site_id, keyup_sha256 FROM receptions WHERE keyup_state='stored'"
    ):
        base = os.path.join(r["site_id"], r["id"].rsplit("_", 1)[1][:8], r["id"])
        out[base + KEYUP] = r["keyup_sha256"]
    return out


def create(cfg, config_path, folder, passphrase_file, with_iq=True):
    """Makes one encrypted file. The server keeps running meanwhile."""
    os.makedirs(folder, mode=0o700, exist_ok=True)
    now = time.localtime()
    target = os.path.join(
        folder,
        NAME.format(
            date=time.strftime("%Y-%m-%d", now),
            version=__version__,
            time=time.strftime("%H%M%S", now),
        ),
    )
    work = tempfile.mkdtemp(prefix=".rino-backup-", dir=folder)
    home = None
    try:
        copy = os.path.join(work, "rino.db")
        live = sqlite3.connect(f"file:{cfg.db_path}?mode=ro", uri=True)
        db = sqlite3.connect(copy)
        with contextlib.closing(live):
            live.backup(db)  # one consistent moment, also while the server writes
        db.row_factory = sqlite3.Row
        wanted = recordings(db) if with_iq else {}
        # Logins and unfinished password resets are not worth keeping, and are secrets.
        for table in ("sessions", "resets", "throttle", "trusted_browsers"):
            db.execute(f"DELETE FROM {table}")
        db.commit()
        db.execute("PRAGMA journal_mode=DELETE")
        db.close()
        shutil.copy(config_path, os.path.join(work, "server.conf"))
        manifest = {
            "format": 1,
            "version": __version__,
            "created": time.time(),
            "with_iq": with_iq,
            "database": file_sha256(copy),
            "config": file_sha256(os.path.join(work, "server.conf")),
            "iq": {},
            "gone": [],
        }
        home, command = gpg(
            ["--symmetric", "--cipher-algo", "AES256", "--output", target + ".part"],
            passphrase_file,
        )
        run = subprocess.Popen(command, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            with tarfile.open(fileobj=run.stdin, mode="w|") as tar:
                for name in ("rino.db", "server.conf"):
                    tar.add(os.path.join(work, name), name)
                for name, known in sorted(wanted.items()):
                    path = os.path.join(cfg.data_dir, "iq", name)
                    try:
                        with open(path, "rb") as fh:
                            info = tar.gettarinfo(arcname="iq/" + name, fileobj=fh)
                            manifest["iq"][name] = {
                                "size": info.size,
                                "sha256": known or file_sha256(path),
                            }
                            tar.addfile(info, fh)
                    except FileNotFoundError:  # retention removed it a moment ago
                        manifest["gone"].append(name)
                with open(os.path.join(work, "manifest.json"), "w") as fh:
                    json.dump(manifest, fh, indent=1)
                tar.add(os.path.join(work, "manifest.json"), "manifest.json")
            run.stdin.close()
        except BrokenPipeError:
            pass
        error = run.stderr.read().decode(errors="replace").strip()
        if run.wait():
            raise BackupError(f"encryption failed: {error}")
        os.chmod(target + ".part", 0o600)
        with open(target + ".part", "rb") as fh:
            os.fsync(fh.fileno())
        os.rename(target + ".part", target)
        return target, manifest
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.remove(target + ".part")
        shutil.rmtree(work, ignore_errors=True)
        if home:
            shutil.rmtree(home, ignore_errors=True)


def unpack(archive, folder, passphrase_file):
    """Decrypts into folder, and checks everything against the manifest."""
    home, command = gpg(["--decrypt", archive], passphrase_file)
    run = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        with tarfile.open(fileobj=run.stdout, mode="r|") as tar:
            for info in tar:
                parts = info.name.split("/")
                if (
                    not info.isfile()
                    or ".." in parts
                    or info.name.startswith("/")
                    or not (info.name in WORK_FILES or parts[0] == "iq")
                ):
                    raise BackupError(f"unexpected entry {info.name}")
                path = os.path.join(folder, info.name)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "wb") as out:
                    shutil.copyfileobj(tar.extractfile(info), out, 1 << 20)
    except (tarfile.TarError, EOFError):
        run.kill()
        raise BackupError(
            "cannot read it: the passphrase is wrong or the file is damaged. "
            + run.stderr.read().decode(errors="replace").strip()[-200:]
        ) from None
    finally:
        run.stdout.close()
        failed = run.wait()
        shutil.rmtree(home, ignore_errors=True)
    if failed:
        raise BackupError(
            "the file is damaged: " + run.stderr.read().decode(errors="replace").strip()[-200:]
        )
    try:
        with open(os.path.join(folder, "manifest.json")) as fh:
            manifest = json.load(fh)
    except (OSError, ValueError):
        raise BackupError("the list of contents is missing") from None
    checks = {
        "rino.db": manifest["database"],
        "server.conf": manifest["config"],
        **{"iq/" + n: i["sha256"] for n, i in manifest["iq"].items()},
    }
    for name, digest in checks.items():
        path = os.path.join(folder, name)
        if not os.path.isfile(path) or file_sha256(path) != digest:
            raise BackupError(f"{name} is missing or damaged")
    with contextlib.closing(sqlite3.connect(os.path.join(folder, "rino.db"))) as db:
        if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise BackupError("the database in it is damaged")
    return manifest


def verify(archive, passphrase_file):
    """Unpacks a backup in a temporary folder, to see that it can be restored.

    Args:
        archive: Path of the encrypted backup.
        passphrase_file: File with the passphrase.

    Returns:
        Its manifest.

    Raises:
        BackupError: If anything is missing or damaged.
    """
    with tempfile.TemporaryDirectory(
        prefix=".rino-verify-", dir=os.path.dirname(os.path.abspath(archive))
    ) as d:
        return unpack(archive, d, passphrase_file)


def keep_locked(present, restored):
    """3.0: whatever was shut out since the backup was made stays shut out after restoring it.

    An older state would otherwise bring back tokens that were revoked, receivers that were isolated or
    removed, links and shared passwords that were ended, and users who were disabled.

    Args:
        present: Path of the database in use until now. It is only read.
        restored: Path of the database from the backup. It is changed.

    Returns:
        Sentences for the person who restores.
    """
    out = []
    if not os.path.exists(present):
        return [
            "There is no present database to compare with. Check on the Admin page that no receiver, user, map "
            "link or shared password works that had been ended since the backup."
        ]
    new = store.connect(restored)
    try:
        old = sqlite3.connect(f"file:{present}?mode=ro", uri=True)
        old.row_factory = sqlite3.Row

        def ask(question):
            """Reads from the present database. One from before 3.0 may not have the table.

            Args:
                question: SQL.
            """
            try:
                return old.execute(question).fetchall()
            except sqlite3.DatabaseError:
                return []

        now = time.time()
        new.execute("BEGIN IMMEDIATE")
        dead = {
            r["token"]: r["site_id"]
            for r in (
                *ask("SELECT token, site_id FROM receiver_tokens WHERE revoked=1"),
                *ask("SELECT token, site_id FROM dead_tokens"),
            )
        }
        for token, site in dead.items():
            new.execute("INSERT OR IGNORE INTO dead_tokens VALUES(?,?,?)", (token, site, now))
            if new.execute(
                "UPDATE receiver_tokens SET revoked=1 WHERE token=? AND revoked=0", (token,)
            ).rowcount:
                out.append(f"A token of {site} was revoked since the backup. It stays revoked.")
        for r in ask("SELECT site_id, isolated FROM receivers WHERE isolated IS NOT NULL"):
            if new.execute(
                "UPDATE receivers SET isolated=? WHERE site_id=? AND isolated IS NULL",
                (r["isolated"], r["site_id"]),
            ).rowcount:
                out.append(f"{r['site_id']} was isolated since the backup. It stays isolated.")
        for table, words in (
            ("map_links", "The map link"),
            ("access_passwords", "The shared password"),
        ):
            for r in ask(f"SELECT hash FROM {table} WHERE revoked=1"):
                if new.execute(
                    f"UPDATE {table} SET revoked=1 WHERE hash=? AND revoked=0", (r["hash"],)
                ).rowcount:
                    out.append(f"{words} of that time was ended since the backup. It stays ended.")
        for r in ask("SELECT hash FROM invitations WHERE ended=1 OR used IS NOT NULL"):
            new.execute("UPDATE invitations SET ended=1 WHERE hash=?", (r["hash"],))
        for r in ask("SELECT name FROM users WHERE disabled=1"):
            if new.execute(
                "UPDATE users SET disabled=1 WHERE name=? AND disabled=0", (r["name"],)
            ).rowcount:
                out.append(f"The user {r['name']} was disabled since the backup, and stays so.")
        there = {r["name"].lower() for r in ask("SELECT name FROM users")}
        for r in new.execute("SELECT name FROM users WHERE disabled=0").fetchall():
            if there and r["name"].lower() not in there:
                out.append(
                    f"CHECK: the user {r['name']} was removed since the backup, and is back."
                )
        store.audit(new, "rino-backup", "backup restored", "server", " ".join(out)[:900])
        new.execute("COMMIT")
        old.close()
        new.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        new.close()
    return out


def restore(archive, data_dir, config_path, passphrase_file, with_config=False):
    """Puts a backup in place. What is there now is renamed, never deleted."""
    # A disk of its own cannot be renamed. Then the present data goes into a folder on it.
    mounted = os.path.ismount(data_dir)
    parent = data_dir if mounted else os.path.dirname(os.path.abspath(data_dir))
    fresh = tempfile.mkdtemp(prefix=".rino-restore-", dir=parent)
    try:
        manifest = unpack(archive, fresh, passphrase_file)
        stamp = time.strftime("%Y%m%dT%H%M%S")
        kept = []
        os.remove(os.path.join(fresh, "manifest.json"))
        os.makedirs(os.path.join(fresh, "iq"), exist_ok=True)
        said = keep_locked(os.path.join(data_dir, "rino.db"), os.path.join(fresh, "rino.db"))
        conf = os.path.join(fresh, "server.conf")
        if with_config:
            if os.path.exists(config_path):
                os.rename(config_path, f"{config_path}.before-restore-{stamp}")
                kept.append(f"{config_path}.before-restore-{stamp}")
            shutil.copy(conf, config_path)
            os.chmod(config_path, 0o640)
            own(config_path, 0)
        os.remove(conf)
        for root, _, files in os.walk(fresh):
            own(root)
            os.chmod(root, 0o750)
            for f in files:
                own(os.path.join(root, f))
                os.chmod(os.path.join(root, f), 0o600)
        if mounted:
            keep = os.path.join(data_dir, f"before-restore-{stamp}")
            os.mkdir(keep, 0o700)
            for name in os.listdir(data_dir):
                if name not in ("lost+found", os.path.basename(keep), os.path.basename(fresh)):
                    os.rename(os.path.join(data_dir, name), os.path.join(keep, name))
            for name in os.listdir(fresh):
                os.rename(os.path.join(fresh, name), os.path.join(data_dir, name))
            own(data_dir)
            return {**manifest, "locked": said}, [*kept, keep]
        if os.path.exists(data_dir):
            os.rename(data_dir, f"{data_dir}.before-restore-{stamp}")
            kept.append(f"{data_dir}.before-restore-{stamp}")
        os.rename(fresh, data_dir)
        return {**manifest, "locked": said}, kept
    finally:
        shutil.rmtree(fresh, ignore_errors=True)


def own(path, uid=None):
    """The service's user owns its data. Root owns the settings, and the service may read them."""
    if os.geteuid() != 0:
        return
    import pwd

    with contextlib.suppress(KeyError):
        u = pwd.getpwnam("rino")
        os.chown(path, u.pw_uid if uid is None else uid, u.pw_gid)


def running():
    """Returns whether the server's service is running."""
    return (
        subprocess.run(["systemctl", "is-active", "-q", "rino-server"], check=False).returncode
        == 0
    )


def set_timer(when):
    """Sets the time of the daily backup. It says nothing about whether the timer is on.

    Args:
        when: Time of day, such as 03:20.
    """
    folder = "/etc/systemd/system/rino-backup.timer.d"
    os.makedirs(folder, exist_ok=True)
    with open(folder + "/time.conf", "w") as fh:
        fh.write(
            "# Written by rino-backup timer for [backup] time\n"
            f"[Timer]\nOnCalendar=\nOnCalendar=*-*-* {when}\n"
        )
    subprocess.run(["systemctl", "daemon-reload"], check=True)
    print(f"The daily backup is set to {when}, if it is turned on.")


def main():
    """Runs the command rino-backup: create, verify or restore."""
    ap = argparse.ArgumentParser(
        prog="rino-backup", description="Encrypted backups of the RINO server"
    )
    ap.add_argument("-c", "--config", default="/etc/rino/server.conf")
    ap.add_argument("--passphrase-file", default="/etc/rino/backup.passphrase")
    sub = ap.add_subparsers(dest="what", required=True)
    p = sub.add_parser("create", help="make a backup. The server keeps running")
    p.add_argument("--to", metavar="FOLDER", help="instead of [backup] folder")
    p.add_argument(
        "--scheduled", action="store_true", help="use [backup] keep and recordings of server.conf"
    )
    p.add_argument(
        "--no-iq", action="store_true", help="leave out the recordings: small and quick"
    )
    p.add_argument(
        "--keep",
        type=int,
        metavar="N",
        help="afterwards delete all but the newest N backups there",
    )
    sub.add_parser("timer", help="set the daily time from [backup] time of server.conf")
    sub.add_parser("verify", help="check that a backup can be restored").add_argument("file")
    p = sub.add_parser("restore", help="put a backup in place of the present data")
    p.add_argument("file")
    p.add_argument("--with-config", action="store_true", help="also restore server.conf")
    p.add_argument("--data-dir", help="for a new server without settings: usually /var/lib/rino")
    a = ap.parse_args()
    began = time.monotonic()
    try:
        if a.what == "timer":
            return set_timer(config.load(a.config).backup_time)
        if a.what == "create":
            cfg = config.load(a.config)
            a.to = a.to or cfg.backup_folder
            if a.scheduled:
                a.keep, a.no_iq = cfg.backup_keep, not cfg.backup_recordings
            target, m = create(cfg, a.config, a.to, a.passphrase_file, not a.no_iq)
            print(
                f"{target}\n{os.path.getsize(target) / 1e6:.1f} MB, {len(m['iq']) // 2} recordings, "
                f"{time.monotonic() - began:.0f} s"
            )
            # Only files that this program named itself are ever deleted.
            if a.keep:
                old = sorted(
                    (
                        f
                        for f in os.listdir(a.to)
                        if f.startswith("RINO_")
                        and f.endswith("_backup_" + f[-14:])
                        and f.endswith(".tar.gpg")
                    ),
                    key=lambda f: os.path.getmtime(os.path.join(a.to, f)),
                )
                for f in old[: -a.keep]:
                    os.remove(os.path.join(a.to, f))
                    print(f"Deleted the older {f}")
        elif a.what == "verify":
            m = verify(a.file, a.passphrase_file)
            print(
                f"Good: version {m['version']}, made {time.ctime(m['created'])}, {len(m['iq']) // 2} recordings"
            )
        else:
            if running():
                sys.exit("Stop the server first: sudo systemctl stop rino-server")
            # A new server has no settings yet, so the folder can be given.
            folder = a.data_dir or config.load(a.config).data_dir
            m, kept = restore(a.file, folder, a.config, a.passphrase_file, a.with_config)
            print(
                f"Restored the state of {time.ctime(m['created'])} in {time.monotonic() - began:.0f} s."
            )
            for text in m["locked"]:
                print(text)
            for k in kept:
                print(f"The earlier data is kept in {k}")
            print(
                "Now start the server: sudo systemctl start rino-server\nEverybody has to log in again."
            )
    except (BackupError, ValueError, OSError, sqlite3.Error) as e:
        sys.exit(f"FAILED: {e}")


if __name__ == "__main__":
    main()
