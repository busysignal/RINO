"""2.0.2: the status page of this client, for people on the local network.

Its address is https://THIS-COMPUTER:8443

It needs no login, so it shows nothing secret: no token, no position, no recordings. It can only be
read, never change anything. Visitors from other than private addresses are cut off before a word
is said. The page is made here, without scripts, and loads itself again every 10 seconds.

3.2: a mobile client has a second page, /trail, with a password: where the car is and was, and a button that
sends the trail to the server.
"""

import glob
import html
import ipaddress
import json
import logging
import os
import re
import secrets
import shutil
import socket
import ssl
import subprocess
import threading
import time
import urllib.parse
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import __version__, build, gps, rescue

log = logging.getLogger("status")
LOCAL = [
    ipaddress.ip_network(n)
    for n in (
        "127.0.0.0/8",
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "169.254.0.0/16",
        "::1/128",
        "fc00::/7",
        "fe80::/10",
    )
]
VISITORS = 16  # connections at once
CERT_DAYS = 820
REPOSITORY = "https://github.com/busysignal/RINO"
CLUB_SITE = "https://www.SuffolkCountyRadioClub.org"
CLUB_SHORT = "https://scrc.io"


# ---- facts about this computer ----


def _number(path):
    """Reads a number from a file of the kernel.

    Args:
        path: Path of the file.

    Returns:
        The number, or None.
    """
    try:
        with open(path) as fh:
            return float(fh.read())
    except (OSError, ValueError):
        return None


def _word(path):
    """Reads a short text from a file of the kernel.

    Args:
        path: Path of the file.

    Returns:
        The text, or nothing if it cannot be read.
    """
    try:
        with open(path) as fh:
            return fh.read().strip()
    except OSError:
        return ""


def temperature(root="/sys"):
    """The processor's temperature in degrees Celsius, or None. The hottest sensor counts."""
    found = {}
    for zone in glob.glob(root + "/class/thermal/thermal_zone*"):
        found.setdefault(_word(zone + "/type").lower(), []).append(_number(zone + "/temp"))
    for chip in glob.glob(root + "/class/hwmon/hwmon*"):
        name = _word(chip + "/name").lower()
        found.setdefault(name, []).extend(_number(p) for p in glob.glob(chip + "/temp*_input"))
    # A sensor of the processor if there is one, not that of a disk or a Wi-Fi chip.
    cpu = [k for k in found if re.search(r"cpu|x86_pkg|coretemp|k10temp|soc", k)]
    values = [v / 1000 for k in cpu or found for v in found[k] if v is not None and 0 < v < 150000]
    return round(max(values), 1) if values else None


def computer(folder):
    """Collects the state of this computer.

    Args:
        folder: Where recordings are kept, for the free space.

    Returns:
        A dictionary for facts().
    """
    memory = dict(re.findall(r"^(\w+): +(\d+) kB", _word("/proc/meminfo"), re.M))
    total, free = int(memory.get("MemTotal", 0)), int(memory.get("MemAvailable", 0))
    up = _word("/proc/uptime").split()
    try:
        disk = shutil.disk_usage(folder)
    except OSError:
        disk = None
    return {
        "temperature_c": temperature(),
        "load": os.getloadavg()[0],
        "cores": os.cpu_count(),
        "memory_used_percent": round(100 * (1 - free / total)) if total else None,
        "disk_free_gb": round(disk.free / 1e9, 1) if disk else None,
        "up_s": round(float(up[0])) if up else None,
    }


# ---- what the page says ----


def facts(cfg, runner, uplink, remote):
    """Everything that is shown, also at /status.json."""
    health, now, report = uplink.health(), time.time(), remote.report() if remote else {}
    live = {s["name"]: s for s in runner.status()}
    sdrs = []
    for s in list(cfg.sdrs):
        state = live.get(s.name, {})
        sdrs.append(
            {
                "name": s.name,
                "driver": s.driver,
                "works": bool(state.get("ok")),
                "problem": state.get("error"),
                "noise_dbfs": state.get("noise_dbfs"),
                "lost_ms": state.get("lost_ms", 0),
                "squelch_db": s.squelch_db,
                "gain": gain(s),
                "ppm": s.ppm,
                "sample_rate": s.sample_rate,
                "report_without_tone": s.report_without_tone,
                "channels": [
                    {
                        "mhz": round(f / 1e6, 6),
                        "tone_hz": t,
                        **uplink.heard.get((s.name, f), {"receiving": False, "last_heard": None}),
                    }
                    for f, t in s.channels
                ],
            }
        )
    return {
        "site": cfg.site_id,
        "name": cfg.site_name,
        "version": __version__,
        "build": build.COMMIT,
        "built": build.DATE,
        "release": build.release(__version__),
        "time": now,
        "connection": {
            "server": cfg.url,
            "deployment": uplink.deployment,
            "connected": uplink.online,
            "last_contact": uplink.last_contact,
            "problem": uplink.problem,
            "join": uplink.joining,  # 2.8: what it waits for, and the code to compare
            "recordings_waiting": health["queue_pending"],
            "recordings_refused": health["queue_rejected"],
            "analysis_waiting": health["analysis_waiting"],
            "cellular": health["cellular"],
            "uploaded_today_gb": round(health["upload_today"] / 1e9, 2),
            "daily_limit_gb": health["upload_limit"] / 1e9,
        },
        "computer": {**computer(cfg.rec_dir), "clock_synchronized": health["clock_synced"]},
        **(
            {"gps": {**gps_facts(), "trail": bool(cfg.trail_password)}} if cfg.mobile else {}
        ),  # 3.2: how it is, not where
        "recovery": {k: v for k, v in health.items() if k.startswith("recovery")},  # 3.4
        "sdrs_set_up": len(sdrs),
        "sdrs_working": sum(s["works"] for s in sdrs),
        "sdrs": sdrs,
        "settings": {
            "from": report.get("source"),
            "revision": report.get("revision"),
            "changes_from_dashboard": report.get("allow"),
            "seconds_before_signal": cfg.pre_s,
            "longest_recording_s": cfg.max_s,
        },
    }


def rows(*pairs):
    """Writes a list of names and values.

    Args:
        pairs: (name, value, whether it is a problem).
    """
    return (
        "<dl>"
        + "".join(
            f"<dt>{html.escape(str(a))}</dt><dd{' class=bad' if bad else ''}>{html.escape(str(b))}</dd>"
            for a, b, bad in pairs
        )
        + "</dl>"
    )


def recovery(h):
    """3.4: writes how the recovery of lost SDRs stands.

    Args:
        h: What Rescue.info() returned, or nothing if the service does not run.

    Returns:
        Parts of the page.
    """
    if not h:
        return []
    said = rescue.words(h)
    return [
        f"<p class=bad><b>{html.escape(said)}</b></p>" if said else "",
        rows(
            (
                "Recovery",
                "automatic" if h["recovery"] else "turned off",
                False,
            ),
            (
                "Restarts for a lost SDR",
                f"{h['recovery_restarts']} of {h['recovery_limit']}, {h['recovery_month']} in 30 days",
                h["recovery_restarts"] >= h["recovery_limit"],
            ),
            ("Restarts of this computer for it", f"{h['recovery_reboots']} in 30 days", False),
            ("Resets of a USB port", f"{h['recovery_resets']} in 30 days", False),
        ),
    ]


def gps_facts():
    """3.2: says how the GPS is. The position is not for everybody who can open this page."""
    here = gps.HERE
    if not here:
        return {"state": "none", "satellites": None, "problem": "not started"}
    return {"state": here.state(), "satellites": here.satellites, "problem": here.problem}


GPS_WORDS = {"ok": "Working", "lost": "Lost for now", "typed": "Typed position", "none": "None"}


def gain(s):
    """Describes the gain of an SDR in words.

    Args:
        s: Settings of the SDR.

    Returns:
        The text.
    """
    if s.driver == "hackrf":
        return (
            f"LNA {s.options.get('lna_gain')}, VGA {s.options.get('vga_gain')} dB, amplifier "
            + ("on" if s.options.get("amp") else "off")
        )
    return "automatic" if s.gain is None else f"{s.gain:g} dB"


def ago(then, now):
    """Says how long ago something was.

    Args:
        then: Unix seconds, or None for never.
        now: The present time, in Unix seconds.

    Returns:
        Such as "12 minutes ago".
    """
    if not then:
        return "never"
    s = max(now - then, 0)
    return (
        f"{s:.0f} seconds ago"
        if s < 120
        else f"{s / 60:.0f} minutes ago"
        if s < 7200
        else f"{s / 3600:.0f} hours ago"
        if s < 172800
        else f"{s / 86400:.0f} days ago"
    )


NEW_TAB = 'target="_blank" rel="noopener noreferrer"'
STYLE = """:root{color-scheme:dark}*{box-sizing:border-box}
body{margin:0;background:#0a3557;color:#fff;font:16px/1.5 "Chakra Petch",system-ui,sans-serif}
header{background:#0b4672;border-bottom:2px solid #f56a00;padding:0 16px 0 0;
display:flex;align-items:center;flex-wrap:wrap}
header b{background:#f56a00;font-size:21px;padding:8px 26px 8px 16px;
clip-path:polygon(0 0,100% 0,calc(100% - 14px) 100%,0 100%)}
main{max-width:980px;margin:22px auto;padding:0 16px;display:grid;gap:16px;
grid-template-columns:repeat(auto-fit,minmax(290px,1fr))}
section{background:#0b4672;border:1px solid #3f8fc4;padding:14px 18px}section.wide{grid-column:1/-1}
h1{font-size:17px;font-weight:500;margin:8px 0}h2{font-size:18px;margin:0 0 8px}p{margin:6px 0}
dl{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:3px 14px;margin:0}
.wide dl{max-width:560px}header h1{margin:8px 0 8px 16px}
header i{color:#f56a00;font:700 21px "Chakra Petch",system-ui,sans-serif;margin-left:14px}
header u{text-decoration:none;margin-left:16px}
dd{margin:0;font-weight:600;overflow-wrap:anywhere}
.release{margin:8px 16px 8px auto;font-weight:600}
.code{white-space:nowrap}.big{font-size:30px;font-weight:700;margin:0 0 6px}.good{color:#7cc7f5}.bad{color:#ff9a3d}
table{border-collapse:collapse;width:100%;margin-top:10px}
td,th{text-align:left;padding:5px 12px 5px 0;border-top:1px solid #3f8fc4}
.big.code{font-size:24px}
footer{max-width:980px;margin:0 auto;padding:0 16px 14px;font-size:14px}a{color:#7cc7f5}"""


def page(f):
    """Writes the status page as HTML. Everything from outside is escaped.

    Args:
        f: The facts from facts().

    Returns:
        The whole page.
    """

    def e(x):
        """Escapes a value for HTML.

        Args:
            x: Any value.
        """
        return html.escape(str(x))

    # Short names, and the words for the state of the connection.
    c, pc, st, now = f["connection"], f["computer"], f["settings"], f["time"]
    word, tone = {True: ("Connected", "good"), False: ("Not connected", "bad")}.get(
        c["connected"], ("Starting", "")
    )
    # 2.8: not accepted yet. The code is no secret: it only shows that this is the right receiver.
    join = c["join"] if not c["connected"] else None
    if join:
        word = join["text"]
    help_ = {
        "waiting": "Tell this code to a Super Admin, who accepts the receiver on the website. It then "
        "connects by itself.",
        "refused": "To ask again, on this computer: sudo rino-receiver --join",
        "revoked": "Ask a Super Admin for an invitation. Then, on this computer: "
        "sudo rino-receiver --join --invite CODE",
        "invite": "Ask a Super Admin for an invitation. Then, on this computer: "
        "sudo rino-receiver --join --invite CODE",
        "isolated": "Nothing is accepted at the moment. The recordings stay here. Ask a Super Admin.",
    }
    warm = pc["temperature_c"]
    # The head of the page, and three boxes: connection, computer, SDRs.
    n, works = f["sdrs_set_up"], f["sdrs_working"]
    out = [
        f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta http-equiv="refresh" content="10">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{e(f["site"])} status - RINO</title>
<style>{STYLE}</style></head><body><header><b>RINO</b>
<u>Repeater Input Network Observatory</u><i>{e(c["deployment"].removeprefix("RINO").strip())}</i>
<h1>Status of {e(f["site"])}, {e(f["name"])}</h1>
<span class=release>{e(f["release"])}</span></header><main>
<section><h2>Connection</h2><p class="big {tone}">{e(word)}</p>""",
        *(
            [
                f"<p class='big code'>Code: {e(join['code'])}</p><p>{e(help_.get(join['state'], help_['waiting']))}</p>"
            ]
            if join
            else []
        ),
        rows(
            ("Server", c["server"].removeprefix("https://"), False),
            ("Last contact", ago(c["last_contact"], now), not c["connected"]),
            *([("Problem", c["problem"], True)] if c["problem"] and not join else []),
            ("Recordings waiting", c["recordings_waiting"], False),
            ("Waiting for analysis", c["analysis_waiting"], False),
            *(
                [
                    (
                        "Uploaded today",
                        f"{c['uploaded_today_gb']:g} GB of {c['daily_limit_gb']:g} GB"
                        if c["daily_limit_gb"]
                        else f"{c['uploaded_today_gb']:g} GB, no limit",
                        bool(c["daily_limit_gb"])
                        and c["uploaded_today_gb"] >= 0.9 * c["daily_limit_gb"],
                    )
                ]
                if c["cellular"]
                else []
            ),
            *(
                [("Recordings refused", c["recordings_refused"], True)]
                if c["recordings_refused"]
                else []
            ),
        ),
        "</section>",
        *(
            [
                "<section><h2>GPS</h2>"
                f"<p class='big {'good' if f['gps']['state'] == 'ok' else 'bad'}'>"
                f"{GPS_WORDS[f['gps']['state']]}</p>",
                rows(
                    ("Satellites used", f["gps"]["satellites"] or "unknown", False),
                    *([("Problem", f["gps"]["problem"], True)] if f["gps"]["problem"] else []),
                ),
                "<p><a href='/trail'>Position and trail</a></p></section>"
                if f["gps"].get("trail")
                else "</section>",
            ]
            if "gps" in f
            else []
        ),
        "<section><h2>Temperature</h2>",
        f"<p class='big {'bad' if warm >= 80 else 'good'}'>{warm:g} °C</p><p>{warm * 1.8 + 32:.0f} °F, processor"
        + (". Too hot: improve the cooling" if warm >= 80 else "")
        + "</p>"
        if warm is not None
        else "<p>This computer has no temperature sensor that RINO can read.</p>",
        rows(
            (
                "Running for",
                ago(now - pc["up_s"], now).replace(" ago", "") if pc["up_s"] else "unknown",
                False,
            ),
            ("Load", f"{pc['load']:.2f} on {pc['cores']} cores", pc["load"] > (pc["cores"] or 1)),
            (
                "Memory used",
                f"{pc['memory_used_percent']}%",
                (pc["memory_used_percent"] or 0) > 90,
            ),
            ("Disk free", f"{pc['disk_free_gb']} GB", (pc["disk_free_gb"] or 9) < 1),
            (
                "Clock",
                {True: "synchronized", False: "NOT synchronized"}.get(
                    pc["clock_synchronized"], "unknown"
                ),
                pc["clock_synchronized"] is False,
            ),
        ),
        "</section><section><h2>SDRs</h2>"
        f"<p class='big {'good' if works == n else 'bad'}'>{works} of {n} working</p>",
        *recovery(f["recovery"]),
        rows(
            ("Frequencies", sum(len(s["channels"]) for s in f["sdrs"]), False),
            (
                "Settings from",
                f"the dashboard, revision {st['revision']}"
                if st["from"] == "dashboard"
                else "receiver.conf",
                False,
            ),
            ("Dashboard may change them", "yes" if st["changes_from_dashboard"] else "no", False),
            ("Longest recording", f"{st['longest_recording_s']:g} s", False),
            ("Before a signal", f"{st['seconds_before_signal']:g} s", False),
        ),
        "</section>",
    ]
    # One wide box for each SDR, with a table of its frequencies.
    for s in f["sdrs"]:
        out += [
            f"<section class=wide><h2>{e(s['name'])}: {e(s['driver'])}, "
            + ("<span class=good>works" if s["works"] else "<span class=bad>does not work")
            + "</span></h2>",
            f"<p class=bad>{e(s['problem'])}</p>" if s["problem"] else "",
            rows(
                ("Squelch", f"{s['squelch_db']:g} dB above noise", False),
                ("Gain", s["gain"], False),
                ("Correction", f"{s['ppm']:g} ppm", False),
                ("Sample rate", f"{s['sample_rate']:,} per second", False),
                (
                    "Noise",
                    f"{s['noise_dbfs']} dBFS"
                    if s["noise_dbfs"] is not None
                    else "not measured yet",
                    False,
                ),
                (
                    "Signals with another tone",
                    "reported" if s["report_without_tone"] else "ignored",
                    False,
                ),
                *([("Samples lost", f"{s['lost_ms'] / 1000:g} s", True)] if s["lost_ms"] else []),
            ),
            "<table><tr><th>Frequency</th><th>Tone</th><th>Last signal</th></tr>",
            *(
                f"<tr><td>{x['mhz']:.4f} MHz</td><td>{x['tone_hz']:g} Hz</td><td"
                + (
                    " class=bad><b>Receiving now</b>"
                    if x["receiving"]
                    else f">{ago(x['last_heard'], now)}"
                )
                + "</td></tr>"
                for x in s["channels"]
            ),
            "</table></section>",
        ]
    out.append(
        f"</main><footer>{time.strftime('%Y-%m-%d %H:%M:%S %Z', time.localtime(now))}. "
        "Loads itself again every 10 seconds. <a href='/status.json'>The same as JSON</a></footer>"
        # 2.3: the same footer as on the server's pages, see about.py there.
        '<footer id="copyright">Copyright 2026-2027 Suffolk County Radio Club - '
        f'<a href="{e(CLUB_SITE)}" {NEW_TAB}>www.SuffolkCountyRadioClub.org</a> | '
        f'<a href="{e(CLUB_SHORT)}" {NEW_TAB}>SCRC.IO</a> | '
        f'<a href="{e(c["server"])}/about">About RINO</a> | '
        f'<a href="{e(REPOSITORY)}" {NEW_TAB}>Source code</a></footer>'
        "</body></html>"
    )
    return "".join(out)


# ---- 3.2: the trail of a mobile client ----


class Door:
    """The password of the trail page. After some wrong ones, nobody gets in for a while."""

    TRIES, PAUSE_S, STAY_S = 5, 300, 12 * 3600

    def __init__(self, stored):
        self.stored, self.lock = stored, threading.Lock()
        self.wrong, self.guests = [], {}  # when wrong ones came; {secret: until when it is good}

    def enter(self, password):
        """Checks a password.

        Args:
            password: As typed.

        Returns:
            The secret for a cookie, or None if it is wrong, or False if there were too many.
        """
        now = time.monotonic()
        with self.lock:  # one after the other, so that guessing in parallel gains nothing
            self.wrong = [t for t in self.wrong if now - t < self.PAUSE_S]
            if len(self.wrong) >= self.TRIES:
                return False
            if not gps.fits(password[:200], self.stored):
                self.wrong.append(now)
                log.warning("a wrong password for the trail")
                return None
            key = secrets.token_urlsafe(24)
            self.guests = {k: t for k, t in self.guests.items() if t > now}
            self.guests[key] = now + self.STAY_S
            return key

    def knows(self, key):
        """Says whether a cookie is good.

        Args:
            key: Its value.
        """
        return self.guests.get(key, 0) > time.monotonic()


def trail_page(site, uplink, inside, said=""):
    """Writes the page with the trail, or its login.

    Args:
        site: Site ID.
        uplink: The Uplink, which sends the trail.
        inside: Whether the password was right.
        said: A message.
    """
    out = [
        f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{html.escape(site)} trail - RINO</title>
<style>{STYLE}
input,button{{font:inherit;padding:9px 12px;margin:4px 8px 4px 0;border:1px solid #3f8fc4;background:#0a3557;
color:#fff}}button{{background:#f56a00;border-color:#f56a00;font-weight:700}}</style></head><body><header><b>RINO</b>
<h1>Trail of {html.escape(site)}</h1></header><main><section class=wide>"""
    ]
    if said:
        out.append(f"<p class=bad>{html.escape(said)}</p>")
    if not inside:
        out.append(
            "<form method=post action='/trail'><label>Password of this receiver<br>"
            "<input type=password name=password required autocomplete=current-password></label>"
            "<button>Open</button></form></section></main></body></html>"
        )
        return "".join(out)
    here = gps.HERE.now()
    if here:
        lat, lon, speed, age = here
        words = "typed in" if age is None else f"{age:.0f} seconds ago"
        out.append(
            f"<h2>Position</h2><p class=big>{lat:.5f}, {lon:.5f}</p><p>{words}"
            + (f", {speed:.0f} km/h ({speed / 1.609344:.0f} mph)" if speed is not None else "")
            + f". <a {NEW_TAB} href='https://www.openstreetmap.org/?mlat={lat:.6f}&amp;mlon={lon:.6f}"
            f"#map=16/{lat:.6f}/{lon:.6f}'>Show it on a map</a></p>"
        )
    else:
        out.append(f"<h2>Position</h2><p>Unknown: {html.escape(gps.HERE.problem)}</p>")
    if gps.TRAIL.problem:
        out.append(
            f"<p class=bad>The trail cannot be written: {html.escape(gps.TRAIL.problem)}</p>"
        )
    days = gps.TRAIL.days()[::-1]
    out += [
        "</section><section class=wide><h2>Trail</h2>",
        f"<p>A point every {gps.EVERY_S:g} seconds, kept here for {gps.KEEP_S / 86400:g} days. "
        "Days are in UTC. The server gets nothing of it until somebody asks.</p>",
        "<form method=post action='/trail'><button name=upload value=1>Upload the trail to the server</button>"
        "</form>",
        f"<p>{html.escape(uplink.trail_said)}</p>" if uplink.trail_said else "",
        "<table><tr><th>Day</th><th>For map programs</th><th>As a table</th></tr>",
        *(
            f"<tr><td>{d}</td><td><a href='/trail/{d}.gpx'>GPX</a></td>"
            f"<td><a href='/trail/{d}.csv'>CSV</a></td></tr>"
            for d in days
        ),
        "</table>" if days else "</table><p>Nothing yet.</p>",
        "<p><a href='/trail'>Look again</a> | <a href='/'>Status</a></p></section></main></body></html>",
    ]
    return "".join(out)


# ---- the small web server ----


def certificate(folder):
    """Makes the page's own certificate, and a new one before it ends.

    Browsers warn about it once.
    """
    os.makedirs(folder, mode=0o700, exist_ok=True)
    cert, key = os.path.join(folder, "cert.pem"), os.path.join(folder, "key.pem")

    def run(*args):
        """Runs openssl.

        Args:
            args: Its arguments.

        Returns:
            The finished process.
        """
        return subprocess.run(
            ["openssl", *args], capture_output=True, text=True, timeout=60, check=False
        )

    if (
        os.path.exists(cert)
        and os.path.exists(key)
        and run("x509", "-in", cert, "-noout", "-checkend", str(60 * 86400)).returncode == 0
    ):
        return cert, key
    host = re.sub(r"[^A-Za-z0-9.-]", "", socket.gethostname())[:60] or "rino-client"
    names = [f"DNS:{host}", f"DNS:{host}.local"]
    try:
        found = subprocess.run(
            ["hostname", "-I"], capture_output=True, text=True, timeout=10, check=False
        ).stdout
        names += [f"IP:{ipaddress.ip_address(a)}" for a in found.split()]
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    made = run(
        "req",
        "-x509",
        "-newkey",
        "ec",
        "-pkeyopt",
        "ec_paramgen_curve:P-256",
        "-nodes",
        "-days",
        str(CERT_DAYS),
        "-subj",
        f"/CN={host}",
        "-addext",
        "subjectAltName=" + ",".join(names),
        "-keyout",
        key + ".new",
        "-out",
        cert + ".new",
    )
    if made.returncode:
        raise OSError("openssl could not make the certificate: " + made.stderr.strip()[-200:])
    os.chmod(key + ".new", 0o600)
    os.replace(key + ".new", key)
    os.replace(cert + ".new", cert)
    return cert, key


class Handler(BaseHTTPRequestHandler):
    """Answers the two addresses of the status page."""

    server_version, sys_version = "RINO", ""

    def do_GET(self):
        """Answers / with the page and /status.json with the same facts."""
        path = self.path.split("?")[0]
        if self.server.door and (path == "/trail" or path.startswith("/trail/")):
            return self.trail(path)
        if path not in ("/", "/status.json"):
            return self.answer(
                404, "text/plain; charset=utf-8", "There is only / and /status.json"
            )
        try:
            f = self.server.facts()
            text = page(f) if path == "/" else json.dumps(f, indent=1)
        except Exception:
            log.exception("the status page failed")
            return self.answer(
                500,
                "text/plain; charset=utf-8",
                "This page has a problem. See the log of rino-receiver.",
            )
        self.answer(200, "text/html; charset=utf-8" if path == "/" else "application/json", text)

    do_HEAD = do_GET

    def guest(self):
        """3.2: says whether this visitor has entered the password."""
        try:
            c = SimpleCookie(self.headers.get("Cookie", "")).get("rino_trail")
        except CookieError:
            return False
        return bool(c) and self.server.door.knows(c.value)

    def trail(self, path):
        """3.2: answers the page with the trail, and its files.

        Args:
            path: /trail or /trail/DAY.gpx or /trail/DAY.csv
        """
        cfg, inside = self.server.cfg, self.guest()
        kind = "text/html; charset=utf-8"
        if path == "/trail":
            return self.answer(200, kind, trail_page(cfg.site_id, self.server.uplink, inside))
        m = re.fullmatch(r"/trail/(\d{4}-\d\d-\d\d)\.(gpx|csv)", path)
        if not inside or not m:
            return self.answer(403 if m else 404, "text/plain; charset=utf-8", "Open /trail first")
        try:
            body = gps.TRAIL.read(m[1])
        except OSError:
            return self.answer(404, "text/plain; charset=utf-8", "There is no such day")
        if m[2] == "gpx":
            body = gps.gpx(cfg.site_id, m[1], body)
        else:
            body = b"unix_time,latitude,longitude,speed_kmh\n" + body
        name = f"{cfg.site_id}_{m[1]}.{m[2]}"
        self.answer(
            200,
            "application/gpx+xml" if m[2] == "gpx" else "text/csv",
            body,
            {"Content-Disposition": f'attachment; filename="{name}"'},
        )

    def do_POST(self):
        """3.2: takes the password, and the button for the upload."""
        self.close_connection = True
        size = self.headers.get("Content-Length", "")
        origin = self.headers.get("Origin")
        if not self.server.cfg.mobile:
            return self.answer(501, "text/plain; charset=utf-8", "There is nothing to change here")
        if self.path != "/trail" or not self.server.door or not size.isdigit() or int(size) > 2000:
            return self.answer(404, "text/plain; charset=utf-8", "There is nothing to change here")
        # Read it in any case: closing before that would cut off the answer.
        body = self.rfile.read(int(size)).decode("utf-8", "replace")
        if origin and urllib.parse.urlsplit(origin).netloc != self.headers.get("Host"):
            return self.answer(403, "text/plain; charset=utf-8", "This came from another website")
        form = urllib.parse.parse_qs(body)
        site, uplink, more = self.server.cfg.site_id, self.server.uplink, {}
        kind = "text/html; charset=utf-8"
        if "password" in form:
            key = self.server.door.enter(form["password"][0])
            if not key:
                said = (
                    "Too many wrong passwords. Wait 5 minutes."
                    if key is False
                    else "That is wrong."
                )
                return self.answer(403, kind, trail_page(site, uplink, False, said))
            more = {
                "Set-Cookie": f"rino_trail={key}; Path=/trail; Secure; HttpOnly; SameSite=Strict; "
                f"Max-Age={Door.STAY_S}"
            }
        elif not self.guest():
            return self.answer(403, kind, trail_page(site, uplink, False))
        elif "upload" in form:
            uplink.want_trail()
        self.answer(303, kind, "", {"Location": "/trail", **more})

    def answer(self, status, kind, text, more=None):
        """Sends an answer with its security headers.

        Args:
            status: HTTP status.
            kind: Content type.
            text: The body.
            more: More headers.
        """
        data = text if isinstance(text, bytes) else text.encode()
        self.send_response(status)
        for k, v in (
            ("Content-Type", kind),
            ("Content-Length", len(data)),
            ("Cache-Control", "no-store"),
            (
                "Content-Security-Policy",
                "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; form-action 'self'",
            ),
            ("X-Content-Type-Options", "nosniff"),
            # "no-referrer" would hide from do_POST() that a form comes from this page
            ("Referrer-Policy", "same-origin"),
            ("Cross-Origin-Resource-Policy", "same-origin"),
            *(more or {}).items(),
        ):
            self.send_header(k, str(v))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def log_message(self, form, *args):
        """Logs requests only when debugging.

        Args:
            form: Format of the message.
            args: Arguments passed on.
        """
        log.debug(form, *args)


class Web(ThreadingHTTPServer):
    """HTTPS server for a few visitors from the local network."""

    daemon_threads = True

    def __init__(self, port, networks, tls, make_facts, cfg=None, uplink=None):
        self.cfg, self.uplink = cfg, uplink
        # 3.2: without a password there is no page for the trail
        self.door = Door(cfg.trail_password) if cfg and cfg.mobile and cfg.trail_password else None
        self.networks, self.tls, self.facts = networks, tls, make_facts
        self.room = threading.Semaphore(VISITORS)
        try:
            self.address_family = socket.AF_INET6
            super().__init__(("::", port), Handler)
        except OSError:  # a computer without IPv6
            self.address_family = socket.AF_INET
            super().__init__(("0.0.0.0", port), Handler)

    def server_bind(self):
        """Binds to IPv6 and IPv4 at once."""
        if self.address_family == socket.AF_INET6:
            self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)  # IPv4 as well
        super().server_bind()

    def allowed(self, address):
        """Says whether an address may see the page.

        Args:
            address: The visitor's address.

        Returns:
            True or False.
        """
        ip = ipaddress.ip_address(address.split("%")[0])
        ip = getattr(ip, "ipv4_mapped", None) or ip
        return any(ip in n for n in self.networks if n.version == ip.version)

    def verify_request(self, request, client_address):
        """Refuses strangers, and more visitors than there is room for.

        Args:
            request: The connection.
            client_address: Address and port of the visitor.

        Returns:
            Whether to go on.
        """
        return self.allowed(client_address[0]) and self.room.acquire(blocking=False)

    def process_request_thread(self, request, client_address):
        """Serves one visitor, TLS included.

        Args:
            request: The connection.
            client_address: Address and port of the visitor.
        """
        # TLS begins here, in the visitor's own thread, so that a slow visitor holds up nobody
        # else.
        try:
            request.settimeout(10)
            with self.tls.wrap_socket(request, server_side=True) as secure:
                self.finish_request(secure, client_address)
        except (OSError, ValueError):  # went away, or does not speak TLS
            pass
        finally:
            self.shutdown_request(request)
            self.room.release()


def start(cfg, runner, uplink, remote):
    """Starts the page. If that fails, the receiver goes on without it."""
    if not cfg.status_page:
        return None
    try:
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.minimum_version = ssl.TLSVersion.TLSv1_2
        tls.load_cert_chain(*certificate(os.path.join(cfg.rec_dir, "status")))
        web = Web(
            cfg.status_port,
            cfg.status_allow or LOCAL,
            tls,
            lambda: facts(cfg, runner, uplink, remote),
            cfg,
            uplink,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        log.warning("there is no status page: %s", e)
        return None
    threading.Thread(target=web.serve_forever, daemon=True, name="status").start()
    log.info("status page for the local network: https port %d", cfg.status_port)
    return web
