# Versions and compatibility

RINO uses numbers of three parts, **X.Y.Z**. The server and the receivers of one package have the same number.

| Part | Changes when |
|---|---|
| X | Older receivers or databases can no longer be used without a conversion, or the rules of access change so that people have to do something in another way |
| Y | Functions are added or behavior changes. The notes in CHANGELOG.md say what to do |
| Z | Corrections, and changes to documents, installers or checks |

**Every change gets a new version**, however small, with an entry in CHANGELOG.md and a change report. Version numbers cost nothing. What is released is never changed, and nothing stays on `main` without a version of its own.

## Files of a release

All are named `RINO_YYYY-MM-DD_vX.Y.Z...`:

| File | What it is |
|---|---|
| `RINO_..._vX.Y.Z.zip` | The package to install |
| `..._Complete.md` | The guide and every source file in one document |
| `..._Change_Report.md`, `..._Change_Register.csv` | What was changed, for which request, with the evidence |
| `..._SBOM.json` | Software bill of materials, CycloneDX 1.5 |
| `..._SHA256SUMS.txt` | Checksums: `sha256sum -c RINO_..._SHA256SUMS.txt` |

A frozen version is never changed again. A correction gets a new number.

## Which versions work together

| Server | Receiver 1.6.1 | Receiver 1.7.x | Receiver 1.8.x | Receiver 2.0 |
|---|---|---|---|---|
| 2.0 | Expected, not tested | Expected, not tested | Yes, tested with 1.8.1. No remote settings | Yes |
| 1.8.x | Yes, tested with 1.6.1 | Yes, tested with 1.7.2 | Yes | Yes, tested with 1.8.1 |
| 1.7.x | Yes | Yes | Tested with 1.7.2 for normal reports. A recording cut short by a power cut is refused, and stays at the site as `.rejected` | Not tested |

**Update the server first, then the receivers.** The receivers may follow days later.

Receivers before 1.8 do not report their clock, lost samples or queue. Their reports are treated as before.

1.8.1 changed only the server. Receivers with 1.8.0 can stay as they are.

## The database

- Changes only add tables and columns, inside one transaction. The version before can therefore still open the database: 1.7.2 was tested with a database that 1.8.0 had changed, and 1.8.0 again after that.
- The installer copies the database to `before-update/` first, and keeps the last three copies. **Do not put such a copy back only because the program was rolled back:** you would lose everything reported since. `--rollback` changes the program and leaves the data alone.
- 3.4.1 changes no data and no settings.
- 3.4.0 changes no data on the server. A receiver before 3.4 refuses the new section `[recovery]`: `--rollback` brings back the settings file from before the update. Any mix of server and receiver 3.x works; the alerts about recovery need 3.4 on both sides.
- 3.3.0 changes no data. It drops Ubuntu 24.04 and 22.04: docs/DEPENDENCIES.md.
- 3.2.0 adds one table and some columns. Fixed receivers from 2.5 on work with it without an update. **Mobile receivers need a server 3.2.** Going back with `--rollback` works, but an earlier server does not know who may see mobile recordings: **it shows those that are stored, with their place, to everybody who may open the map.** If you have any, clear the list first (Admin page), or do not go back.
- 2.8.0 adds three columns, which earlier versions ignore. Going back with `--rollback` works. A client that has made a new token keeps it. An earlier server knows nothing of corrected positions: such a site is then shown as "Position changed" until `receiver.conf` is corrected. Clients before 2.8 work with a server 2.8, but cannot change their token by themselves; clients 2.8 work with a server 2.7.
- 2.7.1 changes only documents and explanations.
- 2.7.0 changes no data. The settings files get all options, new ones commented out. Clients up to 2.5 refuse sections that they do not know: `--rollback` then brings back the settings file from before the update, from `/etc/rino/old`, so changes made to it since must be entered again. Any mix of server and client 2.6 and 2.7 works. A changed `heartbeat_seconds`, and more than 3 SDRs, need 2.7 on both sides.
- 2.6.1 changes only the client. Going back with `--rollback` works.
- 2.6.0 adds tables and columns, which earlier versions ignore. `--rollback` works, but **going back and then forward again loses information:**
  - Signals that a server before 2.6 receives have no key-up on the server. Their fingerprints wait at the clients for up to 30 days, and arrive after the server is at 2.6 again.
  - Signals that a server before 2.5 receives get no GUID there. They are never listed on the Signal Analysis page, also not after an update.
  - A server before 2.6 knows neither the archive nor the marks: it deletes the oldest recordings that are not flagged on the map, and **transmissions older than `keep_days` (90 days) with their GUIDs, fingerprints and marks**. Make a backup before you go back.
- 2.5.0 adds one column (`receptions.guid`), which earlier versions ignore. Going back with `--rollback` works; recordings that arrive meanwhile get no GUID on the server, but it stays in their SigMF file. Clients before 2.5 work with a server 2.5, without GUIDs. **Update the server first:** a server before 2.5 does not store the GUID of a client 2.5.
- 2.4.1 changes only the pages of the server. Going back with `--rollback` works.
- 2.4.0 changes only the pages of the map. Going back with `--rollback` works.
- 2.3.2 changes only documents and how releases are named.
- 2.3.1 changes nothing in the programs.
- 2.3.0 changes no data. The new setting `[website] club` is reported as unknown and ignored by earlier versions.
- 2.2.0 adds one table (`map_links`) and two columns, which earlier versions ignore. Going back with `--rollback` works: cleared transmissions are then listed again, the link to the map and the automatic logout do not work, and the new settings are reported as unknown and ignored. Clients 2.0 to 2.1.3 work with a server 2.2.0 and the other way round; in a client, only the heading of its status page changed.
- 2.1.3 changes only the installers. The programs work as in 2.1.2.
- 2.1.2 adds only `rino-update`.
- 2.1.1 changes only the client. Any mix with 2.1.0 works.
- 2.1.0 adds one table (`enrollments`), which earlier versions ignore. Going back with `--rollback` keeps all clients and tokens; requests to join are then not shown. Clients before 2.1.0 work with a server 2.1.0. A client 2.1.0 works with a server before 2.1.0 if it has a token from that server.
- 2.0.2: going back to an earlier version with `--rollback` works; the new settings are then reported as unknown and ignored. In a lab, 2.0.1 requires the authenticator app again.
- 2.0.1 changes only the installers and `rino-ctl receiver add`. Going back from lab mode to 2.0.0 with `--rollback` keeps the lab's address working; do not run the installer of 2.0.0 then, it knows no lab mode.
- 2.0 was tested the same way with 1.8.1: forward, back, and forward again. After going back to 1.8.1, receivers keep the settings they last got from the dashboard. Super Users can only read, the shared password does not work, and new log entries have no address. The next update takes those entries into the chain and says so.
- After going back to 1.7.2: administrators without an app can log in without one again, tokens that were made with an overlap or an expiry count only as the newest one, and trust, approval and storage shares are not applied. Everything returns with the next update to 1.8.

## What a new version must bring

A line in CHANGELOG.md for each change, tests for each corrected fault, a passed run of all checks, and the filled in [release checklist](docs/RELEASE-CHECKLIST.md).
