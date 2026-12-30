# Release checklist

Copy this for each release, fill it in, and keep it with the release files.

**Version:** ____ **Date:** ____ **Commit:** ____ **Prepared by:** ____

| Done | Step | Evidence |
|---|---|---|
| | Every change has an issue, a test and an independent review | |
| | Version in both `__init__.py` files and README, entry in CHANGELOG.md | |
| | `python3 tools/confknown.py` was run, and every new option is explained in the example file | |
| | `python3 tools/manifest.py` was the last change. Checksum of MANIFEST in the change report. Signed, once there are keys | |
| | All checks pass (`ci.yml`) | |
| | New advisories assessed in docs/DEPENDENCIES.md | |
| | Staging server: fresh installation and update from the version before | |
| | Staging: `--rollback` and back, a site with the version before | |
| | `sudo rino-update` on a server and a client, from the public repository | |
| | Installer of a client with real SDRs: found, right serial numbers, joined by code | |
| | Two dongles with the same serial number get different ones | |
| | Status page of a client: opens on the local network, and not from the internet | |
| | Lab mode: install server and receiver by IP, update, leave it for a domain name | |
| | Staging: change the frequency of a real receiver, see it confirmed, and hear it on the new one | |
| | Staging: a change that the radio cannot do goes back by itself | |
| | `rino-ctl audit --verify` is good | |
| | Staging: backup, `verify`, restore on an empty server. Time needed: ____ | |
| | At least one real receiver, with each kind of SDR in use, for 24 hours | |
| | Someone keyed a radio with and without the tone, and the map was right | |
| | Load as agreed: ____ sites, ____ viewers. Slowest answer: ____ | |
| | Files built with `tools/release.py`, checksums compared after copying | |
| | When to go back, and who decides: ____ | |

**Independent reviewer:** ____ **Approved by:** ____ **Date:** ____

After the release: Health section checked after 1 hour and after 1 day by ____
