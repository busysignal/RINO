"""IQ recordings on disk: admission, limits, safe storing, recovery and streaming."""

import contextlib
import hashlib
import logging
import os
import re
import shutil
import tarfile
import threading

from . import db as store

log = logging.getLogger("storage")
ID_RE = re.compile(r"([A-Z0-9][A-Z0-9-]{1,31})_sdr\d+_\d+_\d{8}T\d{9}Z")
DATA, META = ".sigmf-data", ".sigmf-meta"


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
        self.reserved, self.lock = {}, threading.Lock()
        self.counts = {"refused": 0, "deleted_for_space": 0, "deleted_by_age": 0}

    def path(self, rx_id):
        """Recordings are filed by site id, then by day. None for an impossible id."""
        m = ID_RE.fullmatch(rx_id)
        return m and os.path.join(self.dir, m.group(1), rx_id.rsplit("_", 1)[1][:8], rx_id)

    # ---- room -------------------------------------------------------------

    def usage(self, db):
        """Adds up the space that recordings use.

        Args:
            db: Open database connection.

        Returns:
            ({site: bytes}, bytes of flagged ones).
        """
        rows = db.execute("""SELECT r.site_id, SUM(r.iq_bytes) AS n, SUM(CASE WHEN t.flagged THEN r.iq_bytes
            ELSE 0 END) AS f FROM receptions r JOIN transmissions t ON t.id=r.tx_id
            WHERE r.iq_bytes>0 GROUP BY r.site_id""").fetchall()
        return {r["site_id"]: r["n"] for r in rows}, sum(r["f"] for r in rows)

    def admit(self, db, site, size):
        """Reserves room for an upload, deleting the oldest unflagged recordings if needed.

        Runs on the single writer thread, so parallel uploads cannot share the same room.
        Returns the ids whose files must be removed once the transaction is committed.
        """
        with self.lock:
            waiting, mine = sum(self.reserved.values()), self.reserved.get(site, 0)
        used, _ = self.usage(db)
        free = shutil.disk_usage(self.dir).free - waiting - self.min_free
        gone, freed, freed_site = [], 0, 0

        def over_site():
            """Returns whether the site would use more than its share."""
            return used.get(site, 0) - freed_site + mine + size > self.site_budget

        def over_all():
            """Returns whether all sites together, or the disk, have no room."""
            return sum(used.values()) - freed + waiting + size > self.budget or free + freed < size

        for only, over in ((site, over_site), (None, over_all)):
            if not over():
                continue
            for r in db.execute(
                """SELECT r.id, r.site_id, r.iq_bytes FROM receptions r JOIN transmissions t
                    ON t.id=r.tx_id WHERE t.flagged=0 AND r.iq_state='stored' AND (? IS NULL OR r.site_id=?)
                    ORDER BY r.received, r.start""",
                (only, only),
            ).fetchall():
                if not over():
                    break
                if r["id"] in gone:
                    continue
                gone.append(r["id"])
                freed += r["iq_bytes"]
                freed_site += r["iq_bytes"] if r["site_id"] == site else 0
            if over():
                self.counts["refused"] += 1
                raise Full(
                    "this site's share of the storage is used up by flagged recordings"
                    if only
                    else "the server's storage is used up by flagged recordings or other files"
                )
        self._mark_deleted(db, gone, "deleted_for_space")
        with self.lock:
            self.reserved[site] = self.reserved.get(site, 0) + size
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
            "UPDATE receptions SET iq_bytes=0, iq_state='deleted' WHERE id=?", [(i,) for i in ids]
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
        """Applies keep_days, counted from when a report arrived. Flagged ones are always kept."""
        old = "t.flagged=0 AND r.active=0 AND COALESCE(r.received, r.updated)<?"
        gone = [
            r["id"]
            for r in db.execute(
                f"""SELECT r.id FROM receptions r JOIN transmissions t ON t.id=r.tx_id
            WHERE {old} AND r.iq_bytes>0""",
                (now - self.keep_s,),
            )
        ]
        self._mark_deleted(db, gone, "deleted_by_age")
        db.execute(
            """DELETE FROM transmissions WHERE flagged=0 AND active=0 AND id NOT IN (
            SELECT tx_id FROM receptions WHERE COALESCE(received, updated)>=?)""",
            (now - self.keep_s,),
        )
        return gone

    def remove_files(self, ids):
        """Deletes the files of recordings.

        Args:
            ids: IDs of the receptions.
        """
        for i in ids:
            for ext in (DATA, META):
                with contextlib.suppress(FileNotFoundError):
                    os.remove(self.path(i) + ext)

    # ---- storing ----------------------------------------------------------

    def commit(self, tmp, path):
        """Gives a finished temporary file its real name, so that it survives a power cut."""
        os.makedirs(os.path.dirname(path), exist_ok=True)
        os.replace(tmp, path)
        fd = os.open(os.path.dirname(path), os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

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


def tar_parts(rx_id, path):
    """A .sigmf archive (a plain tar), piece by piece and without a temporary copy.

    Returns (size, generator).
    """
    files, size = [], 1024  # a tar ends with two empty blocks
    for ext in (META, DATA):
        if os.path.exists(path + ext):
            info = tarfile.TarInfo(f"{rx_id}/{rx_id}{ext}")
            info.size, info.mtime, info.mode = (
                os.path.getsize(path + ext),
                int(os.path.getmtime(path + ext)),
                0o644,
            )
            head = info.tobuf(tarfile.PAX_FORMAT)
            files.append((path + ext, info.size, head))
            size += len(head) + (info.size + 511) // 512 * 512

    def parts():
        """Yields headers, contents and padding of the archive."""
        for name, length, head in files:
            yield head
            with open(name, "rb") as fh:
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
