"""2.8: this client's token, and asking the server to let it join.

The client makes its token itself. Nobody ever sends one: the server gets only a hash, and lists the client
until a Super Admin has compared the code and accepted it.

The service may not change receiver.conf. A token that it makes later is therefore kept in token.json, beside
the settings from the dashboard. A small program that runs as root then copies it into receiver.conf (see
settings.py). Until then, and if that does not work, token.json counts. A token that somebody writes into
receiver.conf afterwards counts again.
"""

import base64
import configparser
import hashlib
import json
import os
import re
import secrets

from . import __version__

GOOD = re.compile(r"[A-Za-z0-9_-]{32,128}")
# What the server says about a client that it does not accept, in words for people.
WORDS = {
    "waiting": "Waiting for approval",
    "refused": "The request to join was refused",
    "revoked": "The token does not work any more",
    "unknown": "Not registered yet",
    # 3.0
    "invite": "Needs an invitation",
    "isolated": "Shut out by a Super Admin",
}


def token_hash(token):
    """Returns the SHA-256 of a token, which is all that the server gets.

    Args:
        token: The secret token.

    Returns:
        64 hex digits.
    """
    return hashlib.sha256(token.encode()).hexdigest()


def code(site, hashed):
    """The code that both sides show. The same as in the server's enroll.py.

    Args:
        site: Site ID.
        hashed: What token_hash() returned.
    """
    text = base64.b32encode(
        hashlib.sha256(f"rino join {site} {hashed}".encode()).digest()[:5]
    ).decode()
    return f"{text[:4]}-{text[4:]}"


def request(cfg):
    """Returns what the client tells the server when it asks to join.

    Args:
        cfg: The settings in use.
    """
    return {
        "site": cfg.site_id,
        "name": cfg.site_name,
        **({"mobile": True} if cfg.mobile else {"lat": cfg.lat, "lon": cfg.lon}),  # 3.2
        "version": __version__,
        "token_sha256": token_hash(cfg.token),
        **({"invite": cfg.invite} if cfg.invite else {}),  # 3.0
        "sdrs": [
            f"{s.driver} {s.device}: {', '.join(f'{f / 1e6:g}' for f, _ in s.channels)} MHz"[:120]
            for s in cfg.sdrs
        ],
    }


# ---- token.json ----


def path(folder):
    """Returns the path of token.json.

    Args:
        folder: [recording] directory.
    """
    return os.path.join(folder, "remote", "token.json")


def read(folder):
    """Reads token.json.

    Args:
        folder: [recording] directory.

    Returns:
        {"token", "other", "replaces", "offered"}, or None. "other" is the token before, "replaces" the hash
        of what stood in receiver.conf. 3.0: "offered" is a new token that the server may know already.
    """
    try:
        with open(os.open(path(folder), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)) as fh:
            d = json.loads(fh.read(4000))
        keys = ("token", "other", "replaces")
        if all(isinstance(d[k], str) for k in keys) and GOOD.fullmatch(d["token"]):
            offered = d.get("offered")
            good = isinstance(offered, str) and GOOD.fullmatch(offered)
            return {**{k: d[k] for k in keys}, "offered": offered if good else ""}
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def write(folder, token, other, in_file, offered=""):
    """Writes token.json, readable only for the service.

    Args:
        folder: [recording] directory.
        token: The token that counts.
        other: The one before, or nothing.
        in_file: The token in receiver.conf at this moment.
        offered: 3.0: a new token that is about to be offered to the server.
    """
    target = path(folder)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    fd = os.open(target + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with open(fd, "w") as fh:
        json.dump(
            {
                "token": token,
                "other": other,
                "replaces": token_hash(in_file),
                "offered": offered,
            },
            fh,
        )
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(target + ".tmp", target)
    fd = os.open(os.path.dirname(target), os.O_RDONLY)  # so that it survives a power cut
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def present(folder, in_file):
    """Returns the token that counts.

    Args:
        folder: [recording] directory.
        in_file: The token in receiver.conf.
    """
    d = read(folder)
    if d and token_hash(in_file) in (
        d["replaces"],
        token_hash(d["token"]),
        token_hash(d["other"]),
    ):
        return d["token"]
    return in_file


def in_settings(file):
    """Returns the token that stands in receiver.conf now, or nothing.

    Args:
        file: Path of receiver.conf.
    """
    cp = configparser.ConfigParser(inline_comment_prefixes=("#",), interpolation=None)
    try:
        cp.read(file, encoding="utf-8")
    except (configparser.Error, OSError, UnicodeDecodeError):
        return ""
    return cp.get("server", "token", fallback="").strip()


def new_token():
    """Makes a token."""
    return secrets.token_urlsafe(32)
