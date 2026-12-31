# Dependencies, supported systems and known advisories

The full list with versions and checksums is in the release's `SBOM.json`. Make it with `python3 tools/sbom.py`.

## Supported systems

| System, 64-bit | Server | Receiver | State |
|---|---|---|---|
| Ubuntu 26.04 or later, PC or virtual server | Yes | Yes | 26.04: all tests and installations run with each release |
| Ubuntu 26.04 or later, ARM (Raspberry Pi) | Expected | Yes | 26.04: all tests, and the installation of a receiver, run on ARM with each release, but **not on a Raspberry Pi** |
| Raspberry Pi OS from Debian 13 on | No | Yes | The installation runs on ARM with Debian 13, on which it is built. **Not run on a Raspberry Pi** |
| Ubuntu 24.04 and 22.04, Debian, 32-bit systems, others | No | No | Since 3.3 |

**On other systems** the installers stop before they change anything. A RINO that is installed there already can still be updated to this version, with a warning. **This is no longer tested, and a later version may refuse it.** Bring such a computer up to date: on Ubuntu 24.04 with `sudo do-release-upgrade`, which goes to 26.04, then `sudo rino-update`. From 22.04 it takes two steps, by way of 24.04: a new installation is simpler. Make a backup of a server first ([OPERATIONS.md](OPERATIONS.md), section 3). RINO's developer has not tried these upgrades.

New in 3.2, only on mobile clients: `gpsd`, which reads the GPS receiver, and `chrony`, which sets the clock from the internet or the GPS and takes the place of `systemd-timesyncd`. Both listen only on the computer itself.

New in 2.0.2: `openssl` on clients, for the certificate of the status page, and `git`, only when installing from GitHub. New in 2.0: no new dependency. The glow on the map was written for RINO; Esri's ArcGIS software is not used.

Browsers: the versions of Chrome, Edge, Firefox and Safari of the last two years.

| Radio | State |
|---|---|
| RTL-SDR, Nooelec NESDR, HackRF One | Driver programs replaced by stand-ins in the tests. **Not yet tested with real radios** |
| SoapySDR (Airspy, SDRplay and others) | Not tested |

## Ubuntu Pro is recommended for the server

`python3-aiohttp`, the web framework, is in the part of Ubuntu called *universe*. Ubuntu promises security corrections for that part only with Ubuntu Pro. On 2026-12-31, Ubuntu 26.04 had no correction for it in the public archive. Whether Pro has one was not checked. Ubuntu Pro is free for personal use on up to 5 machines:

1. Get a token at <https://ubuntu.com/pro>.
2. `sudo pro attach TOKEN`
3. `sudo apt update && sudo apt upgrade`, then `sudo systemctl restart rino-server`

## Scan of 2026-12-31

`pip-audit` compares version numbers with the advisories of the Python project. It does not know about corrections that Ubuntu adds to its own versions. These are the versions of Ubuntu 26.04.

| Package | Advisories listed | Assessment |
|---|---|---|
| aiohttp 3.13.3 (server) | 41 | See below |
| requests 2.32.5 (receiver) | 1 | `extract_zipped_paths`: RINO does not use it |
| numpy 2.3.5 | 0 | |

**aiohttp.** These are grouped by their summaries. They were not tried out one by one against RINO.

| Kind | Why it matters less here |
|---|---|
| aiohttp as a client, its cookie store, digest logins, WebSocket, form bodies (`Request.post()`), multipart, `add_domain()`, `Request.scheme`, Windows | RINO's server does not use them |
| Ambiguous requests ("request smuggling"), several `Host` lines, too many or too long headers, pipelining, idle connections, data behind an upgrade request | The application listens only on 127.0.0.1. nginx takes each request apart, writes it anew, and does not pass on upgrades |
| Compressed requests that unpack to something huge | nginx and the application refuse compressed requests |
| Text from outside in `reason` or `content_type` of an answer | RINO's are fixed |

What remains is the risk that nginx passes on something that aiohttp 3.13.3 handles badly. **The maintainer should confirm this assessment.**

`bandit` reports no severe problem. Its notes on SQL texts are about column names from RINO's own code; values from outside are always passed separately.

## Keeping up to date

- Ubuntu installs security updates by itself (`unattended-upgrades`). Check with `systemctl status unattended-upgrades`. Restart the server's services after updates of Python packages.
- The weekly run of the checks lists new advisories. Assess new ones within 14 days, and severe ones that can be reached from the internet within 2 days.
- Leaflet, the QR library and the font are part of the package: a new version means a new RINO version.
