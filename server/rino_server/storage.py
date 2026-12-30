"""IQ recordings on disk: admission, limits, safe storing, recovery and streaming."""

import contextlib
import errno
import hashlib
import io
import json
import logging
import os
import re
import shutil
import tarfile
import threading
import time

from . import db as store

log = logging.getLogger("storage")
ID_RE = re.compile(r"([A-Z0-9][A-Z0-9-]{1,31})_sdr\d+_\d+_\d{8}T\d{9}Z")
DATA, META, KEYUP = ".sigmf-data", ".sigmf-meta", ".keyup"
BYTES = "(r.iq_bytes+r.keyup_bytes)"  # what a recording uses on the disk


class Full(Exception):
    """There is no room, and nothing that may be deleted to make some."""


class Storage:
    """The recordings on the disk, within the space that they may use.

    Uploads reserve their space first. That way several at once cannot fill the disk together.
    """

    def __init__(self, cfg):
        self.dir = os.path.join(cfg.data_dir, "iq")
        os.makedirs(self.dir, exist_ok=True)
        self.budget = cfg.max_gb * 1e9
        self.site_budget = (cfg.site_max_gb or cfg.max_gb / 2) * 1e9
        self.min_free = cfg.min_free_gb * 1e9
        self.keep_s = cfg.keep_days * 86400
        self.archive_budget = cfg.archive_gb * 1e9
        self.archive_s = cfg.archive_days * 86400
        self.reserved, self.lock = {}, threading.Lock()
        self.counts = {"refused": 0, "archived": 0, "deleted_from_archive": 0, "deleted_by_age": 0}

    def path(self, rx_id):
        """Recordings are filed by site id, then by day. None for an impossible id."""
        m = ID_RE.fullmatch(rx_id)
        return m and os.path.join(self.dir, m.group(1), rx_id.rsplit("_", 1)[1][:8], rx_id)

    # ---- room -------------------------------------------------------------

    def usage(self, db):
        """Adds up the space that recordings use, without the archive.

        Args:
            db: Open database connection.

        Returns:
            ({site: bytes}, bytes of protected ones, bytes of the archive). Protected are those that
            are marked as possible interference.
        """
        rows = db.execute(f"""SELECT r.site_id, r.archived IS NOT NULL AS old, SUM({BYTES}) AS n,
            SUM(CASE WHEN r.mark='interference' THEN {BYTES} ELSE 0 END) AS m
            FROM receptions r WHERE {BYTES}>0 GROUP BY 1, 2""").fetchall()
        return (
            {r["site_id"]: r["n"] for r in rows if not r["old"]},
            sum(r["m"] for r in rows if not r["old"]),
            sum(r["n"] for r in rows if r["old"]),
        )

    def stage(self, site, size):
        """3.0: reserves room on the disk for an upload that is still to be checked. Deletes nothing.

        An upload may use a part of the reserve for a moment: when it is good, admit() makes room.

        Args:
            site: Site ID of the receiver.
            size: Size in bytes.

        Raises:
            Full: If it can never fit, or the disk is full.
        """
        with self.lock:
            waiting = sum(self.reserved.values())
            free = shutil.disk_usage(self.dir).free
            if (
                size > min(self.budget, self.site_budget)
                or free - waiting - size < self.min_free / 4
            ):
                self.counts["refused"] += 1
                raise Full("there is no room for this recording")
            self.reserved[site] = self.reserved.get(site, 0) + size

    def admit(self, db, site, size):
        """Makes room for an upload that is complete and good. The oldest recordings go to the archive.

        Recordings that are marked as possible interference go last. The archive is a second, smaller
        space, where recordings wait some days for a last download before they are deleted.

        3.0: called only when the upload has been checked, in the same transaction that takes it over. So a
        damaged upload never costs a good recording.

        Args:
            db: Open database connection, in a transaction.
            site: Site ID of the receiver.
            size: Size in bytes. The file is on the disk already.

        Returns:
            The ids whose files must be removed once the transaction is committed.

        Raises:
            Full: If there is no room.
        """
        with self.lock:
            waiting = sum(self.reserved.values()) - size  # what others still have to write
        used, _, archive = self.usage(db)
        total, here = sum(used.values()), used.get(site, 0)
        moved = []

        def over_site():
            """Returns whether the site would use more than its share."""
            return here + size > self.site_budget

        def over_all():
            """Returns whether all sites together have no room."""
            return total + size > self.budget

        for only, over in ((site, over_site), (None, over_all)):
            if not over():
                continue
            for r in self._oldest(db, "archived IS NULL AND (:s IS NULL OR r.site_id=:s)", only):
                if not over():
                    break
                if r["id"] in moved:
                    continue
                moved.append(r["id"])
                total -= r["n"]
                here -= r["n"] if r["site_id"] == site else 0
                archive += r["n"]
            if over():
                self.counts["refused"] += 1
                raise Full("this recording is larger than the space for recordings")
        now = time.time()
        db.executemany("UPDATE receptions SET archived=? WHERE id=?", [(now, i) for i in moved])
        if moved:
            self.counts["archived"] += len(moved)
            store.audit(
                db, "retention", "archived", f"{len(moved)} recordings", ", ".join(moved[:5])
            )
        # The archive has a limit, too, and the disk must keep its reserve.
        free = shutil.disk_usage(self.dir).free - waiting - self.min_free
        return self._shrink(db, archive - self.archive_budget, -free)

    @staticmethod
    def _oldest(db, where, site=None):
        """Lists recordings in the order in which they may go: protected ones last, then by age.

        Args:
            db: Open database connection.
            where: Condition in SQL, never made of text from outside.
            site: Value of :s in it.
        """
        return db.execute(
            f"""SELECT r.id, r.site_id, {BYTES} AS n FROM receptions r
            WHERE {where} AND {BYTES}>0 AND r.iq_state<>'committing'
            ORDER BY r.mark='interference', r.received, r.start""",
            {"s": site},
        ).fetchall()

    def _shrink(self, db, over, short):
        """Deletes from the archive, and if the disk itself is full, then also elsewhere.

        Args:
            db: Open database connection.
            over: Bytes by which the archive is over its limit.
            short: Bytes that are missing on the disk.

        Returns:
            IDs of the recordings whose files can go.

        Raises:
            Full: If the disk is filled up by something else.
        """
        gone = []
        for r in self._oldest(db, "archived IS NOT NULL"):
            if over <= 0 and short <= 0:
                break
            gone.append(r["id"])
            over, short = over - r["n"], short - r["n"]
        if short > 0:
            for r in self._oldest(db, "archived IS NULL"):
                if short <= 0:
                    break
                gone.append(r["id"])
                short -= r["n"]
        if short > 0:
            self.counts["refused"] += 1
            raise Full("the server's disk is full of other files")
        self._mark_deleted(db, gone, "deleted_from_archive")
        return gone

    def release(self, site, size):
        """Gives back the space that an upload had reserved.

        Args:
            site: Site ID of the receiver.
            size: Size in bytes.
        """
        with self.lock:
            self.reserved[site] = max(self.reserved.get(site, 0) - size, 0)

    def _mark_deleted(self, db, ids, why):
        """Notes in the database and in the log that recordings are gone. The reports stay.

        Args:
            db: Open database connection.
            ids: IDs of the receptions.
            why: Key in self.counts that says why.
        """
        db.executemany(
            """UPDATE receptions SET iq_bytes=0, keyup_bytes=0, archived=NULL,
            iq_state=CASE WHEN iq_state='stored' THEN 'deleted' ELSE iq_state END,
            keyup_state=CASE WHEN keyup_state='stored' THEN 'deleted' ELSE keyup_state END
            WHERE id=?""",
            [(i,) for i in ids],
        )
        if ids:
            self.counts[why] += len(ids)
            store.audit(
                db,
                "retention",
                why.replace("_", " "),
                f"{len(ids)} recordings",
                ", ".join(ids[:5]),
            )

    def expire(self, db, now):
        """Every hour: deletes what waited in the archive for long enough, and shrinks to the limits.

        2.6: recordings with a GUID have no limit in days, only in gigabytes, and what is known about
        them stays for good. keep_days counts only for those from before 2.5, which have none.
        """
        late = [
            r["id"]
            for r in db.execute(
                f"SELECT r.id FROM receptions r WHERE r.archived<? AND {BYTES}>0",
                (now - self.archive_s,),
            )
        ]
        self._mark_deleted(db, late, "deleted_from_archive")
        old = "t.flagged=0 AND r.active=0 AND COALESCE(r.received, r.updated)<?"
        gone = [
            r["id"]
            for r in db.execute(
                f"""SELECT r.id FROM receptions r JOIN transmissions t ON t.id=r.tx_id
            WHERE {old} AND r.guid IS NULL AND r.iq_bytes>0""",
                (now - self.keep_s,),
            )
        ]
        self._mark_deleted(db, gone, "deleted_by_age")
        db.execute(
            """DELETE FROM transmissions WHERE flagged=0 AND active=0 AND start<? AND id NOT IN (
            SELECT tx_id FROM receptions WHERE COALESCE(received, updated)>=? OR guid IS NOT NULL)""",
            (now, now - self.keep_s),
        )
        return late + gone

    def remove_files(self, ids):
        """Deletes the files of recordings.

        Args:
            ids: IDs of the receptions.
        """
        for i in ids:
            for ext in (DATA, META, KEYUP):
                with contextlib.suppress(FileNotFoundError):
                    os.remove(self.path(i) + ext)

    # ---- storing ----------------------------------------------------------

    def commit(self, tmp, path):
        """Gives a finished temporary file its real name, so that it survives a power cut.

        Args:
            tmp: The temporary file.
            path: Its name from now on.

        Raises:
            FileExistsError: If there is another file with that name. It stays.
        """
        os.makedirs(os.path.dirname(path), exist_ok=True)
        # 3.0: never over a file that is there. link() fails then, while a rename would replace it.
        try:
            os.link(tmp, path)
        except FileExistsError:
            if file_sha256(tmp) != file_sha256(path):
                raise
        except OSError as e:  # a file system without links
            if e.errno not in (errno.EPERM, errno.ENOTSUP, errno.EMLINK):
                raise
            if os.path.exists(path):
                raise FileExistsError(path) from None
            os.replace(tmp, path)
            return
        os.remove(tmp)
        fd = os.open(os.path.dirname(path), os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def take(self, tmp, path):
        """3.0: like commit(), for a file that the database has just promised this name.

        If something else is there, the database knows nothing of it. It is set aside, and not lost.

        Args:
            tmp: The temporary file.
            path: Its name from now on.
        """
        try:
            self.commit(tmp, path)
        except FileExistsError:
            os.replace(path, f"{path}.unowned-{time.time():.0f}")
            self.commit(tmp, path)

    def reconcile(self, db):
        """At start: finishes or undoes what a crash interrupted. Returns what it found."""
        found = {"finished": 0, "undone": 0, "missing": 0, "leftovers": 0, "unknown_files": 0}
        for name in os.listdir(self.dir):
            if name.startswith(".upload-"):
                os.remove(os.path.join(self.dir, name))
                found["leftovers"] += 1
        known = set()
        for r in db.execute(
            "SELECT id, iq_state, iq_sha256, iq_bytes FROM receptions WHERE iq_state<>''"
        ).fetchall():
            path = (self.path(r["id"]) or "") + DATA
            here = os.path.exists(path)
            if r["iq_state"] == "committing":
                good = here and file_sha256(path) == r["iq_sha256"]
                db.execute(
                    "UPDATE receptions SET iq_state=?, iq_bytes=? WHERE id=?",
                    ("stored" if good else "", os.path.getsize(path) if good else 0, r["id"]),
                )
                found["finished" if good else "undone"] += 1
                if here and not good:
                    self.remove_files([r["id"]])
            elif r["iq_state"] == "stored" and not here:
                db.execute(
                    "UPDATE receptions SET iq_state='missing', iq_bytes=0 WHERE id=?", (r["id"],)
                )
                found["missing"] += 1
            elif r["iq_state"] == "deleted" and here:
                self.remove_files([r["id"]])
                found["leftovers"] += 1
            known.add(r["id"])
        # 2.6: the same for the key-ups. They are small, so what is in doubt is sent once more.
        for r in db.execute(
            "SELECT id, keyup_state, keyup_sha256 FROM receptions WHERE keyup_state IN ('stored', 'committing')"
        ).fetchall():
            path = (self.path(r["id"]) or "") + KEYUP
            good = os.path.exists(path) and (
                r["keyup_state"] == "stored" or file_sha256(path) == r["keyup_sha256"]
            )
            if not good or r["keyup_state"] == "committing":
                db.execute(
                    "UPDATE receptions SET keyup_state=?, keyup_bytes=? WHERE id=?",
                    ("stored" if good else "", os.path.getsize(path) if good else 0, r["id"]),
                )
                found["finished" if good else "undone"] += 1
        for _, _, files in os.walk(self.dir):
            found["unknown_files"] += sum(
                f.endswith(DATA) and f[: -len(DATA)] not in known for f in files
            )
        if any(found.values()):
            store.audit(db, "start", "storage checked", "recordings", str(found))
            log.warning("storage check at start: %s", found)
        return found


def file_sha256(path):
    """Returns the SHA-256 of a file, without loading it into memory.

    Args:
        path: Path of the file.

    Returns:
        64 hex digits.
    """
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def keyup_meta(row):
    """Describes a key-up in the SigMF format.

    Args:
        row: The reception, from the database.

    Returns:
        A dictionary.
    """
    k = json.loads(row["keyup"])
    begin = row["start"] - k["before_s"]
    return {
        "global": {
            "core:datatype": "ci8",
            "core:sample_rate": k["rate"],
            "core:version": "1.0.0",
            "core:description": f"key-up, {row['site_id']}, {row['sdr']}",
            "core:extensions": [{"name": "rino", "version": "1.0.0", "optional": True}],
            "rino:guid": row["guid"],
            "rino:scale": k["scale"],
        },
        "captures": [
            {
                "core:sample_start": 0,
                "core:frequency": row["frequency"],
                "core:datetime": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(begin))
                + f".{int(begin * 1000) % 1000:03d}Z",
            }
        ],
        "annotations": [],
    }


def tar_stream(files):
    """Makes a tar archive piece by piece, without a temporary copy.

    Args:
        files: [(name in the archive, path of the file or its content as bytes), ...].

    Returns:
        (size, generator).
    """
    plan, size = [], 1024  # a tar ends with two empty blocks
    for name, source in files:
        info = tarfile.TarInfo(name)
        fixed = isinstance(source, bytes)
        info.size = len(source) if fixed else os.path.getsize(source)
        info.mtime = int(time.time() if fixed else os.path.getmtime(source))
        info.mode = 0o644
        head = info.tobuf(tarfile.PAX_FORMAT)
        plan.append((source, info.size, head))
        size += len(head) + (info.size + 511) // 512 * 512

    def parts():
        """Yields headers, contents and padding of the archive."""
        for source, length, head in plan:
            yield head
            with io.BytesIO(source) if isinstance(source, bytes) else open(source, "rb") as fh:
                left = length
                while left:
                    chunk = fh.read(min(left, 1 << 18))
                    if not chunk:
                        raise OSError("the recording was deleted during the download")
                    left -= len(chunk)
                    yield chunk
            yield b"\0" * (-length % 512)
        yield b"\0" * 1024

    return size, parts()


def tar_parts(rx_id, path):
    """A .sigmf archive (a plain tar) of one recording.

    Args:
        rx_id: ID of the reception.
        path: Path of the recording without its ending.

    Returns:
        (size, generator).
    """
    return tar_stream(
        [
            (f"{rx_id}/{rx_id}{ext}", path + ext)
            for ext in (META, DATA)
            if os.path.exists(path + ext)
        ]
    )
