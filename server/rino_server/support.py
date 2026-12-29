"""A bundle for asking others for help. It holds no secrets, and no positions of sites."""

import io
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import time
from configparser import ConfigParser

from . import __version__, db as store

SECRET = re.compile(r"password|username|token|secret|key|from|public_url|host", re.I)


def redact(text):
    """Removes what may identify or give access: tokens, addresses, positions."""
    text = re.sub(
        r"(?i)(bearer|token|password|secret|code)([\"'=:\s]+)\S+", r"\1\2[removed]", text
    )
    text = re.sub(r"[A-Za-z0-9_-]{40,}", "[removed]", text)
    text = re.sub(r"[\w.+-]+@[\w-]+\.[\w.-]+", "[email]", text)
    text = re.sub(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", "[address]", text)
    text = re.sub(r"(?i)\b(?:[0-9a-f]{1,4}:){3,7}[0-9a-f]{0,4}\b", "[address]", text)
    return re.sub(r"-?\d{1,3}\.\d{4,}", "[number]", text)


def settings(path):
    """Lists all settings without passwords, tokens and keys.

    Args:
        path: Path of server.conf.

    Returns:
        One line for each setting.
    """
    cp = ConfigParser(inline_comment_prefixes=("#",), interpolation=None)
    cp.read(path, encoding="utf-8")
    return "\n".join(
        f"[{s}] {k} = {'[removed]' if v and SECRET.search(k) else v}"
        for s in cp.sections()
        for k, v in cp[s].items()
    )


def output(*command):
    """Runs a command for the bundle.

    Args:
        command: The program and its arguments.

    Returns:
        What it printed, or why it could not run.
    """
    try:
        return subprocess.run(
            command, capture_output=True, text=True, timeout=20, check=False
        ).stdout
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"not available: {e}"


def bundle(cfg, config_path):
    """Makes the support bundle. Sites get other names, and nobody can log in with its content.

    Args:
        cfg: The settings in use.
        config_path: Path of server.conf.

    Returns:
        (file name, content of the .tar.gz file).
    """
    db = store.connect(cfg.db_path, read_only=True)

    def count(sql):
        """Runs a query that returns one number.

        Args:
            sql: The query.
        """
        return db.execute(sql).fetchone()[0]

    # SITE-A, SITE-B and so on take the place of the real names.
    names = {
        r["site_id"]: f"SITE-{chr(65 + i % 26)}{i // 26 or ''}"
        for i, r in enumerate(db.execute("SELECT site_id FROM receivers ORDER BY site_id"))
    }
    sites = [
        {
            "site": names[r["site_id"]],
            "status": r["status"],
            "seconds_since_seen": r["last_seen"] and round(time.time() - r["last_seen"]),
            "clock_error": r["clock_error"],
            "version": r["version"],
            "health": r["health"],
            "sdrs": [{k: s.get(k) for k in ("name", "driver", "ok", "error")} for s in r["sdrs"]],
        }
        for r in store.receivers(db)
    ]
    # Facts about program, database and disk.
    disk = shutil.disk_usage(cfg.data_dir)
    facts = {
        "rino": __version__,
        "made": time.time(),
        "python": sys.version,
        "system": platform.platform(),
        "packages": {m: getattr(__import__(m), "__version__", "?") for m in ("aiohttp", "numpy")},
        "schema": {
            t: [c["name"] for c in db.execute(f"PRAGMA table_info({t})")]
            for (t,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        },
        "rows": {
            t: count(f"SELECT COUNT(*) FROM {t}")
            for t in ("users", "receivers", "transmissions", "receptions", "conflicts", "audit")
        },
        "iq_states": {
            r[0] or "none": r[1]
            for r in db.execute("SELECT iq_state, COUNT(*) FROM receptions GROUP BY iq_state")
        },
        "disk_free": disk.free,
        "disk_total": disk.total,
        "warnings": cfg.warnings,
        "sites": sites,
    }
    # The log, without the lines about who did what.
    if os.environ.get("RINO_LOG") == "stdin":  # rino-ctl: root reads the log for this user
        log = sys.stdin.buffer.read(5_000_000).decode(errors="replace")
    else:
        log = output(
            "journalctl", "-u", "rino-server", "-n", "500", "--no-pager", "-o", "short-iso"
        )
    # Entries of the audit log hold names and addresses of people. They stay here.
    log = "\n".join(
        x for x in log.splitlines() if " audit: " not in x and '"part": "audit"' not in x
    )
    for site, name in names.items():
        log = log.replace(site, name)
    files = {
        "facts.json": redact(json.dumps(facts, indent=1)),
        "settings.txt": redact(settings(config_path)),
        "service.txt": redact(
            output("systemctl", "status", "rino-server", "--no-pager", "-n", "0")
        ),
        "log.txt": redact(
            re.sub(r"(failed login for |user |^\S+ \S+ ?)'[^']*'", r"\1[name]", log)
        ),
    }
    # Pack everything in memory: no copy is left on the disk.
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        for name, text in files.items():
            info = tarfile.TarInfo("rino-support/" + name)
            info.size, info.mtime = len(text.encode()), int(time.time())
            tar.addfile(info, io.BytesIO(text.encode()))
    return time.strftime(
        "RINO_%Y-%m-%d_v"
    ) + __version__ + "_support_server.tar.gz", out.getvalue()
