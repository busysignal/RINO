# Dependencies, supported systems and known advisories

The full list with versions and checksums is in the release's `SBOM.json`. Make it with `python3 tools/sbom.py`.

## Supported systems

| System | Server | Receiver | State |
|---|---|---|---|
| Ubuntu 24.04, x86-64 | Yes | Yes | All tests run with its library versions |
| Ubuntu 26.04, x86-64 | Yes | Yes | All tests run with Python 3.14. The installers were run with 26.04's own packages, but with a stand-in for systemd |
| Ubuntu 24.04, 64-bit ARM (Raspberry Pi) | Expected | Yes | Same packages, but **not run on ARM hardware** |
| Ubuntu 22.04, x86-64 or 64-bit ARM | No | Yes | Receiver tests run with Python 3.10 |
| Newer Ubuntu versions | Expected | Expected | Tests also pass with Python 3.13, aiohttp 3.14.5, NumPy 2.5.3 and Requests 2.34.2 |
| Debian 13, x86-64 | No | Yes | Since 3.2. The installer is run on it with each release |
| Raspberry Pi OS of 2025 or later (built on Debian 13), 64-bit | No | Yes, expected | Since 3.2. Its packages are those of Debian 13, but it was **not run on a Raspberry Pi** |
| 32-bit systems, others | No | No | May work. The installers warn |

New in 3.2, only on mobile clients: `gpsd`, which reads the GPS receiver, and `chrony`, which sets the clock from the internet or the GPS and takes the place of `systemd-timesyncd`. Both listen only on the computer itself.

New in 2.0.2: `openssl` on clients, for the certificate of the status page, and `git`, only when installing from GitHub. New in 2.0: no new dependency. The glow on the map was written for RINO; Esri's ArcGIS software is not used.

Browsers: the versions of Chrome, Edge, Firefox and Safari of the last two years.

| Radio | State |
|---|---|
| RTL-SDR, Nooelec NESDR, HackRF One | Driver programs replaced by stand-ins in the tests. **Not yet tested with real radios** |
| SoapySDR (Airspy, SDRplay and others) | Not tested |

## Ubuntu Pro is recommended for the server

`python3-aiohttp`, the web framework, is in the part of Ubuntu called *universe*. Ubuntu publishes many of its security corrections only through Ubuntu Pro. Notices USN-7642-1 (July 2025) and USN-8591-1 correct it for 24.04 in versions ending in `+esm1` and `+esm3`, which only Pro delivers. Ubuntu Pro is free for personal use on up to 5 machines:

1. Get a token at <https://ubuntu.com/pro>.
2. `sudo pro attach TOKEN`
3. `sudo apt update && sudo apt upgrade`, then `sudo systemctl restart rino-server`

## Scan of 2026-12-28

`pip-audit` compares version numbers with the advisories of the Python project. It does not know about corrections that Ubuntu adds to its own versions, so it lists all of them for 3.9.1.

| Package | Advisories listed | Assessment |
|---|---|---|
| aiohttp 3.9.1 (server) | 55 | See below |
| requests 2.31.0 (receiver) | 3 | `.netrc` files, `verify=False` and `extract_zipped_paths`: RINO uses none of them |
| numpy 1.26.4 | 0 | |
| leaflet 1.9.4, qrcode-generator 1.4.4 (`npm audit`) | 0 | |

**aiohttp.** These are grouped by their summaries. They were not tried out one by one against RINO.

| Kind | Why it matters less here |
|---|---|
| aiohttp as a client, its cookie store, digest logins, WebSocket, multipart forms, folder listings, `follow_symlinks`, Windows | RINO's server does not use them |
| Ambiguous requests ("request smuggling"), too many or too long headers, pipelining | The application listens only on 127.0.0.1. nginx takes each request apart and writes it anew |
| Compressed requests that unpack to something huge | nginx and the application refuse compressed requests |
| Memory or processor use by large request bodies | nginx allows 1 MB, and more only on the receivers' path, which is protected by tokens. The application takes 256 kB outside of uploads |

What remains is the risk that nginx passes on something that aiohttp 3.9.1 handles badly. Ubuntu Pro is the answer to that. **The maintainer should confirm this assessment.**

`bandit` reports no severe problem. Its notes on SQL texts are about column names from RINO's own code; values from outside are always passed separately.

## Keeping up to date

- Ubuntu installs security updates by itself (`unattended-upgrades`). Check with `systemctl status unattended-upgrades`. Restart the server's services after updates of Python packages.
- The weekly run of the checks lists new advisories. Assess new ones within 14 days, and severe ones that can be reached from the internet within 2 days.
- Leaflet, the QR library and the font are part of the package: a new version means a new RINO version.
