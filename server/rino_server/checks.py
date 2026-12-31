"""Strict checks of what receivers and browsers send. Every problem becomes a clear 400."""

import json
import math
import re

from aiohttp import web

GUID_RE = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")


def bad(what):
    """Makes the answer to a request that is wrong.

    Args:
        what: What is wrong.

    Returns:
        An exception to raise: HTTP 400.
    """
    return web.HTTPBadRequest(text=what)


def strict_json(body):
    """3.0: reads JSON that can have only one meaning.

    Args:
        body: The bytes that came.

    Returns:
        What it says.

    Raises:
        HTTPBadRequest: If it is no JSON, has a name twice, or a number that is none.
    """

    def once(pairs):
        """Makes a dictionary, unless a name is there twice.

        Args:
            pairs: [(name, value), ...]
        """
        out = dict(pairs)
        if len(out) != len(pairs):
            raise ValueError("a name is there twice")
        return out

    def never(word):
        """Refuses NaN and Infinity.

        Args:
            word: What stands there.
        """
        raise ValueError(word)

    try:
        return json.loads(body, object_pairs_hook=once, parse_constant=never)
    except (ValueError, RecursionError):
        raise bad("expected a JSON object") from None


def description(body, guid, iq_rate):
    """3.0: checks the SigMF description of a recording. File, report and database must name it alike.

    Args:
        body: The bytes that came.
        guid: GUID in the report, or None.
        iq_rate: Samples a second in the report.

    Raises:
        HTTPBadRequest: If it is something else.
    """
    try:
        meta = strict_json(body)
    except web.HTTPBadRequest:
        raise bad("the description is not JSON") from None
    about = meta.get("global") if isinstance(meta, dict) else None
    if not isinstance(about, dict) or not all(
        isinstance(meta.get(k), list) and all(isinstance(x, dict) for x in meta[k])
        for k in ("captures", "annotations")
    ):
        raise bad("the description is not in SigMF format")
    if about.get("core:datatype") != "ci16_le" or about.get("core:sample_rate") != iq_rate:
        raise bad("the description does not fit the report")
    if guid and about.get("rino:guid") not in (None, guid):
        raise bad("the GUID in the description is not that of the report")


def number(v, name, lo, hi, required=False, whole=False):
    """Checks a number.

    Args:
        v: The value to check.
        name: Its name, for the message.
        lo: Smallest value allowed.
        hi: Largest value allowed.
        required: Whether it may not be missing.
        whole: Whether it must be a whole number.

    Returns:
        The number, or None if it is missing.

    Raises:
        HTTPBadRequest: If it is something else.
    """
    if v is None and not required:
        return None
    if (
        isinstance(v, bool)
        or not isinstance(v, (int, float))
        or not math.isfinite(v)
        or not lo <= v <= hi
    ):
        raise bad(f"{name} must be a number from {lo:g} to {hi:g}")
    if whole and v != int(v):
        raise bad(f"{name} must be a whole number")
    return int(v) if whole else v


def boolean(v, name, required=False):
    """Checks for true or false.

    Args:
        v: The value to check.
        name: Its name, for the message.
        required: Whether it may not be missing.

    Returns:
        The value, or None if it is missing.

    Raises:
        HTTPBadRequest: If it is something else.
    """
    if v is None and not required:
        return None
    if not isinstance(v, bool):
        raise bad(f"{name} must be true or false")
    return v


def text(v, name, longest, required=False):
    """Checks a text, and cuts it to its longest length.

    Args:
        v: The value to check.
        name: Its name, for the message.
        longest: Characters that are kept.
        required: Whether it may not be missing.

    Returns:
        The text, or None if it is missing.

    Raises:
        HTTPBadRequest: If it is something else.
    """
    if v is None and not required:
        return None
    if not isinstance(v, str) or "\0" in v:
        raise bad(f"{name} must be text")
    return v[:longest]


def items(v, name, most):
    """Checks a list of objects.

    Args:
        v: The value to check.
        name: Its name, for the message.
        most: How many it may have.

    Returns:
        The list, empty if it is missing.

    Raises:
        HTTPBadRequest: If it is something else.
    """
    if v is None:
        return []
    if not isinstance(v, list) or len(v) > most or not all(isinstance(i, dict) for i in v):
        raise bad(f"{name} must be a list of at most {most} objects")
    return v


HEALTH = {
    "queue_pending": 1e9,
    "queue_rejected": 1e9,
    "queue_corrupt": 1e9,
    "queue_oldest_s": 1e10,
    "queue_bytes": 1e15,
    "lost_recordings": 1e9,
    "live_dropped": 1e9,
    "orphans": 1e9,
    "clock_error_ms": 1e12,
    "disk_free": 1e16,
    "temperature_c": 200,
    # 2.6
    "analysis_waiting": 1e9,
    "upload_today": 1e15,
    "upload_limit": 1e16,
    # 3.4: see rescue.py of the receiver
    "recovery_since": 1e11,
    "recovery_restarts": 1e6,
    "recovery_limit": 1e6,
    "recovery_losses": 1e6,
    "recovery_month": 1e6,
    "recovery_reboots": 1e6,
    "recovery_resets": 1e6,
    "recovery_tried": 100,
}


def heartbeat(b, site, now):
    """Checks what a client says about itself.

    Args:
        b: The body of the request.
        site: Site ID of the receiver.
        now: When it arrived, in Unix seconds.

    Returns:
        Only the known fields.

    Raises:
        HTTPBadRequest: If a field is wrong.
    """
    sdrs = []
    for s in items(b.get("sdrs"), "sdrs", 3):
        sdrs.append(
            {
                "name": text(s.get("name"), "sdr name", 20, True),
                "driver": text(s.get("driver"), "sdr driver", 20),
                "ok": boolean(s.get("ok"), "sdr ok", True),
                "error": text(s.get("error"), "sdr error", 200),
                "noise_dbfs": number(s.get("noise_dbfs"), "noise_dbfs", -300, 100),
                "lost_ms": number(s.get("lost_ms"), "lost_ms", 0, 1e13),
                "channels": [
                    {
                        "frequency": number(c.get("frequency"), "frequency", 1e6, 6e9, True),
                        "ctcss": number(c.get("ctcss"), "ctcss", 60, 260, True),
                        "squelch_db": number(c.get("squelch_db"), "squelch_db", 0, 60),
                    }
                    for c in items(s.get("channels"), "channels", 20)
                ],
            }
        )
    h = b.get("health")
    if h is not None and not isinstance(h, dict):
        raise bad("health must be an object")
    health = {k: number(h.get(k), k, 0, top) for k, top in HEALTH.items()} if h else {}
    if h:
        health["clock_synced"] = boolean(h.get("clock_synced"), "clock_synced")
        for k in ("recovery", "recovery_whole"):
            health[k] = boolean(h.get(k), k)
        health["cellular"] = boolean(h.get("cellular"), "cellular") or False
    mobile = boolean(b.get("mobile"), "mobile") or False
    if mobile:  # whether its GPS works, not where it is
        health["gps"] = text(b.get("gps"), "gps", 20) or "none"
    return {
        "name": text(b.get("name"), "name", 80) or site,
        "mobile": mobile,
        # 3.2: a mobile client says nothing about its place here
        "lat": None if mobile else number(b.get("lat"), "lat", -90, 90, True),
        "lon": None if mobile else number(b.get("lon"), "lon", -180, 180, True),
        "received": now,
        "clock_error": round(number(b.get("time"), "time", 0, 1e11, True) - now, 2),
        "version": text(b.get("version"), "version", 20),
        "sdrs": sdrs,
        "health": health,
        "system": system(b.get("system")),
        "remote": remote(b.get("remote")),
    }


# ---- 2.0: what a receiver says about its computer and its settings ----


def system(b):
    """Checks when a client's computer and program started.

    Args:
        b: That part of the heartbeat, or None from old clients.

    Returns:
        Only the known fields, or None.

    Raises:
        HTTPBadRequest: If a field is wrong.
    """
    if b is None:
        return None
    if not isinstance(b, dict):
        raise bad("system must be an object")
    return {
        "boot_id": text(b.get("boot_id"), "boot_id", 64, True),
        "booted": number(b.get("booted"), "booted", 0, 1e11, True),
        "started": number(b.get("started"), "started", 0, 1e11, True),
    }


def remote(b):
    """Checks the settings that a client reports.

    Args:
        b: That part of the heartbeat, or None from old clients.

    Returns:
        Only the known fields, or None.

    Raises:
        HTTPBadRequest: If a field is wrong.
    """
    if b is None:
        return None
    from .devices import check_settings

    if not isinstance(b, dict) or not isinstance(b.get("limits"), dict):
        raise bad("remote must be an object with limits")
    settings, limits = check_settings(b.get("settings")), {}
    for name in settings["sdrs"]:
        d = b["limits"].get(name)
        if not isinstance(d, dict):
            raise bad(f"limits of {name[:20]} are missing")
        limits[name] = {
            "driver": text(d.get("driver"), "driver", 20, True),
            "sample_rate": number(d.get("sample_rate"), "sample_rate", 1, 1e9, True, whole=True),
            "iq_rate": number(d.get("iq_rate"), "iq_rate", 1000, 1e7, True, whole=True),
        }
    r = b.get("result")
    if r is not None and not isinstance(r, dict):
        raise bad("result must be an object")
    return {
        "allow": boolean(b.get("allow"), "allow", True),
        "settings": settings,
        "limits": limits,
        "revision": number(b.get("revision"), "revision", 0, 1e9, True, whole=True),
        "sha256": text(b.get("sha256"), "sha256", 64) or "",
        "source": text(b.get("source"), "source", 20) or "",
        "result": r
        and {
            "revision": number(r.get("revision"), "revision", 0, 1e9, True, whole=True),
            "state": text(r.get("state"), "state", 20, True),
            "detail": text(r.get("detail"), "detail", 300) or "",
        },
    }


def guid(value):
    """Checks the GUID of a recording. Clients before 2.5 send none.

    Args:
        value: What the client sent.

    Returns:
        The GUID, or None.

    Raises:
        HTTPBadRequest: If it is not a GUID in small letters, such as uuid.uuid4() makes.
    """
    value = text(value, "guid", 64)
    if value and not GUID_RE.fullmatch(value):
        raise bad("guid must look like 0f8fad5b-d9cb-469f-a165-70867728950e")
    return value or None


def keyup(v):
    """2.6: checks the description of a key-up.

    Args:
        v: What the client sent, or None.

    Returns:
        Only the known fields, or None.

    Raises:
        HTTPBadRequest: If a field is wrong.
    """
    if v is None:
        return None
    if not isinstance(v, dict):
        raise bad("keyup must be an object")
    return {
        "rate": number(v.get("rate"), "keyup rate", 20000, 5e6, True, whole=True),
        "samples": number(v.get("samples"), "keyup samples", 1, 5e6, True, whole=True),
        "before_s": number(v.get("before_s"), "keyup before_s", 0, 10, True),
        "scale": number(v.get("scale"), "keyup scale", 0, 1e6, True),
    }


def fingerprint(v):
    """2.6: checks a fingerprint. See fingerprint.py of the client for what the values mean.

    Args:
        v: What the client or a results file has sent.

    Returns:
        Only the known fields.

    Raises:
        HTTPBadRequest: If a field is wrong.
    """
    if not isinstance(v, dict):
        raise bad("print must be an object")

    def pairs(x):
        """Checks the list of steady oscillations.

        Args:
            x: [[frequency, deviation], ...] or None.
        """
        if x is None:
            return []
        if (
            not isinstance(x, list)
            or len(x) > 20
            or any(not isinstance(p, list) or len(p) != 2 for p in x)
        ):
            raise bad("lines must be a list of pairs")
        return [[number(n, "lines", 0, 1e6, True) for n in p] for p in x]

    out = {"v": number(v.get("v"), "v", 1, 1000, True, whole=True)}
    for k, lo, hi in (
        ("seconds", 0, 1e6),
        ("offset_hz", -1e6, 1e6),
        ("drift_hz", -1e6, 1e6),
        ("noise", 0, 1e3),
        ("voice_dev_hz", 0, 1e6),
        ("tone_hz", 1, 1000),
        ("tone_error_hz", 0, 100),
        ("tone_dev_hz", 0.1, 1e5),
    ):
        if v.get(k) is not None:
            out[k] = number(v[k], k, lo, hi)
    out["lines"] = pairs(v.get("lines"))
    k = v.get("keyup")
    if k is not None:
        if not isinstance(k, dict) or not isinstance(k.get("curve"), list):
            raise bad("keyup must be an object with a curve")
        if len(k["curve"]) != 100:
            raise bad("the curve must have 100 values")
        out["keyup"] = {
            "snr_db": number(k.get("snr_db"), "snr_db", -100, 200, True),
            "rise_ms": number(k.get("rise_ms"), "rise_ms", 0, 1000),
            "peak_hz": number(k.get("peak_hz"), "peak_hz", -1e6, 1e6, True),
            "settle_ms": number(k.get("settle_ms"), "settle_ms", 0, 1000, True),
            "curve": [number(n, "curve", -1e6, 1e6, True) for n in k["curve"]],
        }
    return out


PATH_POINTS = 3000


def path(v):
    """3.2: checks where a mobile client was during a recording.

    Args:
        v: [[seconds since the start, latitude, longitude, SNR or null, age of the GPS reading or null], ...]

    Returns:
        The same, rounded, or None.

    Raises:
        HTTPBadRequest: If it is something else.
    """
    if v is None:
        return None
    if not isinstance(v, list) or len(v) > PATH_POINTS:
        raise bad(f"path must be a list of at most {PATH_POINTS} points")
    out = []
    for p in v:
        if not isinstance(p, list) or len(p) != 5:
            raise bad("a point of the path has five values")
        t, snr, age = (
            number(p[0], "path time", -60, 1e6, True),
            number(p[3], "path SNR", -300, 300),
            number(p[4], "path age", 0, 1e9),
        )
        lat = number(p[1], "path latitude", -90, 90, True)
        lon = number(p[2], "path longitude", -180, 180, True)
        out.append(
            [
                round(t, 1),
                round(lat, 6),
                round(lon, 6),
                None if snr is None else round(snr, 1),
                None if age is None else round(age, 1),
            ]
        )
    return out or None


def reception(b, site, id_re):
    """Checks a report of a signal.

    Args:
        b: The body of the request.
        site: Site ID of the receiver.
        id_re: What the ID of a reception looks like.

    Returns:
        Only the known fields.

    Raises:
        HTTPBadRequest: If a field is wrong or does not fit another one.
    """
    m = id_re.fullmatch(text(b.get("id"), "id", 200, True))
    if not m or m.group(1) != site:
        raise bad("this reception id does not belong to this site")
    if b.get("state") not in ("start", "update", "end"):
        raise bad("state must be start, update or end")
    incomplete = boolean(b.get("incomplete"), "incomplete") or False
    final = b["state"] == "end"
    r = {
        "id": b["id"],
        "guid": guid(b.get("guid")),
        "keyup": keyup(b.get("keyup")),
        "iq_held": boolean(b.get("iq_held"), "iq_held") or False,
        "state": b["state"],
        "incomplete": incomplete,
        "sdr": text(b.get("sdr"), "sdr", 20, True),
        "frequency": number(b.get("frequency"), "frequency", 1e6, 6e9, True, whole=True),
        "start": number(b.get("start"), "start", 0, 1e11, True),
        "end": number(b.get("end"), "end", 0, 1e11, final and not incomplete),
        "duration": number(b.get("duration"), "duration", 0, 1e8, True),
        "iq_rate": number(b.get("iq_rate"), "iq_rate", 1000, 1e7, True, whole=True),
        "iq_samples": number(b.get("iq_samples"), "iq_samples", 0, 1e12, whole=True),
        "ctcss_ok": boolean(b.get("ctcss_ok"), "ctcss_ok", True),
        "ctcss_expected": number(b.get("ctcss_expected"), "ctcss_expected", 0, 1000),
        "ctcss_measured": number(b.get("ctcss_measured"), "ctcss_measured", 0, 1000),
        "lost_ms": number(b.get("lost_ms"), "lost_ms", 0, 1e10) or 0,
        "clock_synced": boolean(b.get("clock_synced"), "clock_synced"),
        "clock_jump": boolean(b.get("clock_jump"), "clock_jump") or False,
        "clock_error_ms": number(b.get("clock_error_ms"), "clock_error_ms", 0, 1e12),
    }
    for k in ("snr_db", "snr_max_db", "snr_avg_db", "rssi_dbfs", "offset_hz"):
        r[k] = number(b.get(k), k, -1e6, 1e6)
    r["path"], r["typed"] = path(b.get("path")), boolean(b.get("typed"), "typed") or False  # 3.2
    # A final report must not contradict itself.
    if final and r["end"] is not None:
        if r["end"] < r["start"]:
            raise bad("end is before start")
        if abs(r["end"] - r["start"] - r["duration"]) > 5:
            raise bad("duration does not match start and end")
    return r
