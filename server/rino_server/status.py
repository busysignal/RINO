"""2.1: the status page of this server, at /status, and the same as JSON at /status.json.

With a domain name it needs a login, because nothing may be seen without one. In lab mode it opens
without a login, like that of the clients, but only for private addresses: see [website]
status_page.
"""

import glob
import html
import ipaddress
import json
import os
import re
import shutil
import time

from aiohttp import web

from . import __version__, about, build, menu
from . import db as store
from .config import private_address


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
    """The processor's temperature in degrees Celsius, or None.

    The same as in the client's status.py.
    """
    found = {}
    for zone in glob.glob(root + "/class/thermal/thermal_zone*"):
        found.setdefault(_word(zone + "/type").lower(), []).append(_word(zone + "/temp"))
    for chip in glob.glob(root + "/class/hwmon/hwmon*"):
        found.setdefault(_word(chip + "/name").lower(), []).extend(
            _word(p) for p in glob.glob(chip + "/temp*_input")
        )
    cpu = [k for k in found if re.search(r"cpu|x86_pkg|coretemp|k10temp|soc", k)]
    values = [
        int(v) / 1000
        for k in cpu or found
        for v in found[k]
        if re.fullmatch(r"\d{1,6}", v) and 0 < int(v) < 150000
    ]
    return round(max(values), 1) if values else None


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


REFRESH = '<meta http-equiv="refresh" content="10">'


class Status:
    """Mixed into Server."""

    def status_routes(self):
        """Lists the addresses that this part answers."""
        return [web.get("/status", self.status), web.get("/status.json", self.status)]

    def may_see_status(self, request):
        """Decides whether this visitor may see the status page.

        Logged in users always may. Others only from private addresses, and only if the
        settings say so.

        Args:
            request: The HTTP request.

        Returns:
            True or False.
        """
        s = request["session"]
        if s and s["stage"] == "full" and s["role"] != "viewer":
            return True
        open_to_lan = self.cfg.status_page == "local" or (
            self.cfg.status_page == "auto" and private_address(self.cfg.public_url)
        )
        if not open_to_lan:
            return False
        try:
            ip = ipaddress.ip_address(store.ADDRESS.get())
        except ValueError:
            return False
        ip = getattr(ip, "ipv4_mapped", None) or ip
        return ip.is_private and not ip.is_unspecified

    async def status(self, request):
        """Answers /status with the page, and /status.json with the same facts.

        Args:
            request: The HTTP request.
        """
        as_json = request.path.endswith(".json")
        if not self.may_see_status(request):
            if as_json:
                raise web.HTTPUnauthorized(text="please log in")
            raise web.HTTPFound("/")
        from .app import sees_mobile

        f = await self.status_facts(sees_mobile(request["session"]))
        if as_json:
            return web.json_response(f, dumps=lambda x: json.dumps(x, indent=1))
        text, s = page(f), request["session"]
        if menu.user(s):  # 3.4.1: the menu, and no loading again that would close it
            text = menu.sub_header(text.replace(REFRESH, ""), s, "/status")
            text = text.replace("</body>", '<script src="/static/status.js"></script></body>')
        return web.Response(text=text, content_type="text/html")

    async def status_facts(self, mobile=False):
        """Collects everything that the page shows.

        Args:
            mobile: 3.2: whether to list mobile receivers, too.

        Returns:
            A dictionary without positions, frequencies or addresses.
        """
        now, disk = time.time(), shutil.disk_usage(self.cfg.data_dir)
        memory = dict(re.findall(r"^(\w+): +(\d+) kB", _word("/proc/meminfo"), re.M))
        total, free = int(memory.get("MemTotal", 0)), int(memory.get("MemAvailable", 0))
        up = _word("/proc/uptime").split()
        sites = [s for s in await self.read(store.receivers) if mobile or not s["mobile"]]
        return {
            "deployment": self.mark(),
            "brand": self.cfg.brand,
            "version": __version__,
            "build": build.COMMIT,
            "built": build.DATE,
            "release": build.release(__version__),
            "time": now,
            "running_since": self.metrics["started"],
            "computer": {
                "temperature_c": temperature(),
                "load": os.getloadavg()[0],
                "cores": os.cpu_count(),
                "memory_used_percent": round(100 * (1 - free / total)) if total else None,
                "disk_free_gb": round(disk.free / 1e9, 1),
                "up_s": round(float(up[0])) if up else None,
            },
            # No positions and no addresses: people without a login may read this in a lab.
            "clients_online": sum(online(s, now, self.offline_s()) for s in sites),
            "clients": [
                {
                    "site": s["site_id"],
                    "online": online(s, now, self.offline_s()),
                    "last_contact": s["last_seen"],
                    "version": s["version"],
                    "sdrs_working": sum(bool(d.get("ok")) for d in s["sdrs"]),
                    "sdrs_set_up": len(s["sdrs"]),
                }
                for s in sites
            ],
        }


def online(site, now, offline_s):
    """Returns whether a site is online.

    Args:
        site: The receiver, from db.receivers().
        now: The present time, in Unix seconds.
        offline_s: Seconds without a heartbeat after which it is offline.
    """
    return bool(site["last_seen"] and now - site["last_seen"] < offline_s)


def page(f):
    """Writes the status page as HTML. Everything from outside is escaped.

    Args:
        f: The facts from status_facts().

    Returns:
        The whole page.
    """
    e, now, pc, warm = (
        (lambda x: html.escape(str(x))),
        f["time"],
        f["computer"],
        f["computer"]["temperature_c"],
    )

    def rows(*pairs):
        """Writes a list of names and values.

        Args:
            pairs: (name, value).
        """
        return "<dl>" + "".join(f"<dt>{e(a)}</dt><dd>{e(b)}</dd>" for a, b in pairs) + "</dl>"

    clients = (
        "".join(
            f"<tr><td data-label='Site'><b>{e(c['site'])}</b></td>"
            f"<td data-label='State'><span class='dot {'idle' if c['online'] else 'off'}'></span> "
            f"{'Online' if c['online'] else 'Offline'}</td>"
            f"<td data-label='Last contact'>{ago(c['last_contact'], now)}</td>"
            f"<td data-label='SDRs working'>{c['sdrs_working']} of {c['sdrs_set_up']}</td>"
            f"<td data-label='Release'>{e(c['version'] or 'unknown')}"
            + (" (another release)" if c["version"] and c["version"] != f["version"] else "")
            + "</td></tr>"
            for c in f["clients"]
        )
        or "<tr><td colspan=5>None yet</td></tr>"
    )
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">{REFRESH}
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover"><title>Status - {
        e(f["deployment"])
    }</title>
<link rel="icon" href="data:,"><link rel="stylesheet" href="/theme.css"><link rel="stylesheet" href="/static/style.css">
</head><body class="page statuspage"><header><h1><span id="mark">{e(f["brand"]["mark"])}</span>
<span id="title">{e(f["brand"]["title"])}</span><span id="server">{e(f["brand"]["name"])}</span>
<span id="page">Status of the server</span></h1><span class="spacer"></span>
<a class="button" href="/">Main page</a></header><div class="content">
<section><h2>{e(f["release"])}</h2>{
        rows(
            (
                "RINO running since",
                time.strftime("%Y-%m-%d %H:%M %Z", time.localtime(f["running_since"])),
            ),
            (
                "Computer running for",
                ago(now - pc["up_s"], now).replace(" ago", "") if pc["up_s"] else "unknown",
            ),
            (
                "Temperature",
                f"{warm:g} °C, {warm * 1.8 + 32:.0f} °F"
                if warm is not None
                else "no sensor found",
            ),
            ("Load", f"{pc['load']:.2f} on {pc['cores']} cores"),
            ("Memory used", f"{pc['memory_used_percent']}%"),
            ("Disk free", f"{pc['disk_free_gb']} GB"),
        )
    }</section>
<section><h2>Clients: {f["clients_online"]} of {
        len(f["clients"])
    } online</h2><div class="scroll"><table><thead><tr>
<th>Site</th><th>State</th><th>Last contact</th><th>SDRs working</th><th>Release</th></tr></thead>
<tbody>{clients}</tbody></table></div></section>
<p class="small">{time.strftime("%Y-%m-%d %H:%M:%S %Z", time.localtime(now))}. Loads itself
again every 10 seconds. <a href="/status.json">The same as JSON</a></p></div>{
        about.footer()
    }</body></html>"""
