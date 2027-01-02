# Running RINO

## 1. Is everything all right?

- **Admin page, "Health"**: lists problems in plain words. It refreshes by itself.
- **From outside**: `https://YOUR-SERVER/healthz` answers `{"ok": true}` while the application and its database work. Point an uptime monitor at it.
- **At a site**: `sudo rino-receiver --check` tests settings, clock, radios, limits and the server connection. Stop the service first for the radio test.

## 2. Alerts and what to do

| Alert | Do this |
|---|---|
| "is not trusted: its position is waiting for approval" | Compare the reported position with where the antenna is, and approve it on the Admin page |
| "is not trusted: reports a position N miles from the approved one" | Ask the site's operator. If the antenna was moved, approve the new position. If not, quarantine the site and replace its token |
| "has been offline for N minutes" (from 2.5 minutes on, see the Devices page) | Power, internet, then `systemctl status rino-receiver` at the site. Its recordings wait there |
| "GPS ..." of a mobile receiver | At the car: [MOBILE.md](MOBILE.md), section 7. A mobile receiver that is switched off gives no alert |
| "no SDR works ... It recovers by itself" | Nothing yet. [DEVICES.md](DEVICES.md), section 7, says what the receiver does |
| "URGENT: ... still no SDR works" | Somebody has to go there: power supply, USB cable, dongle. [DEVICES.md](DEVICES.md), section 7 |
| "URGENT: ... its SDR works again, but was lost N times" | The same, before it fails for good |
| "one restart did not bring back the lost SDR" | The other SDR goes on. The same, when there is time |
| "the clock is not reliable" | At the site: `timedatectl`. Turn on network time, or allow 123/UDP outward |
| "recordings wait for upload" | Slow or broken internet at the site, or the server refuses: see the log there |
| "uploads were rejected and need attention" | At the site: `grep -h '"text"' /var/lib/rino-receiver/recordings/*.rejected`. Correct the cause, then `sudo rino-receiver --requeue` |
| "recordings were lost before they could be uploaded" | See `/var/lib/rino-receiver/losses.log`. Raise `local_max_gb`, or repair the connection |
| "damaged queue entries were set aside" | Look at the `.corrupt` files. Several point to a failing SD card |
| "samples were dropped" | The computer is too slow, too hot or short of power: `sudo rino-receiver --benchmark` |
| "Recordings marked as possible interference use ..." | Remove marks that are no longer needed, download what you want to keep, or raise `max_gb` |
| "... of recordings are in the archive" | Download them within 7 days if you want to keep them: [ANALYSIS.md](ANALYSIS.md), section 4 |
| "The disk is nearly full" | Lower `max_gb`, delete old folders named `before-restore-...`, or use a larger disk |
| "uploads were refused for lack of room" | As above. The receivers try again by themselves |
| "recordings are missing from the disk" | Files were deleted by hand, or the disk is failing. Restore a backup if you need them |
| "contradicted finished observations" | `sudo rino-ctl conflicts`. One site twice with the same ID? A copied SD card? If you cannot explain it, quarantine the site |
| "rebooted once in the last 24 hours" | Planned? Otherwise look at the power supply, and at the site: `last -x reboot`, `journalctl -b -1 -e` |
| "the RINO program was started again N times" | At the site: `journalctl -u rino-receiver` |
| "settings revision N failed" | The reason is in the alert. The site kept its earlier settings. See docs/DEVICES.md, section 7 |
| "settings revision N is no longer what the receiver runs" | Somebody changed it at the site. Ask them. Nobody did? Then quarantine the site and look at `--remote-log` there |
| "has been queued / delivered for ..., and is not confirmed" | The site is offline, or one of its radios does not work |
| "The shared password ends in N days" | Renew it on the Admin page, and tell those who need it |
| "THE LOG WAS TAMPERED WITH OR DAMAGED" | Treat it as a break-in, see section 6. Compare with the journal: `journalctl -u rino-server -g audit` |
| "asks to join, with the code ..." | Are you installing that client now, and does its installer show this code? Then accept it on the Admin page. Otherwise refuse it. Many such requests from strangers: choose "Only those with an invitation" under **Access** |
| "asks to join, with the code ..., without an invitation" | Somebody ran the installer without your line. If you know who, compare the code and accept it on the Admin page. If the site ID exists already, make an invitation for it. Otherwise refuse it |
| "is isolated" | You or another Super Admin shut it out. **End isolation** on the Admin page when the reason is gone |
| "The map link has no end date" | It was made before 3.0, or without an end. Make a new one if it is not meant to work for ever |
| "SECURITY: ..." | Much more than usual was refused in the last hour. The log and `journalctl -u nginx` show the addresses. "goes on trying with a token that was revoked": is that computer still yours? Then invite it again. Otherwise it changes nothing |
| "runs 2.x. Update it" | Receivers from 2.5 on go on working. Update them all the same: `sudo rino-update` ([UPDATE.md](UPDATE.md)) |
| "the computer is hot" | From 80 °C. Improve the cooling, or move it out of the sun. The temperature is on the Devices page and on the client's own status page |
| "Lab mode: authenticator apps are not required" | Right for a test network. For real operation, install with a domain name |
| "unexpected errors since the start" | `journalctl -u rino-server`, then report it with a support bundle |

## 3. Backups

Suggested targets, for you to confirm: lose at most one day, and be running again within 4 hours.

**Once:** make a passphrase, and keep a copy of it away from the server. Without it a backup is worthless.

```
sudo sh -c 'umask 077; head -c 24 /dev/urandom | base64 > /etc/rino/backup.passphrase'
sudo cat /etc/rino/backup.passphrase
```

**Every night at about 03:20,** keeping the last 7. Folder, number, time and whether recordings are included are set in `server.conf` under `[backup]`; after changing the time, run `sudo rino-backup timer`. To turn it on:

```
sudo systemctl enable --now rino-backup.timer
```

**By hand:** `sudo rino-backup create`. With `--no-iq` it leaves out the recordings, and with `--to FOLDER` it writes elsewhere. The server keeps running. A backup with recordings needs as much space as `iq/`.

Backups are in `/var/backups/rino`, or in `[backup] folder`. **Copy them to another computer:** a backup on the same disk is lost with it. They hold the database, the recordings and `server.conf`, encrypted with AES-256. Logins are left out. TLS certificates are not in it: the installer gets a new one.

**Test it** every few months: `sudo rino-backup verify FILE` decrypts it, and checks every file and the database.

**After restoring (since 3.0)** whatever was shut out since the backup stays shut out: revoked tokens, isolated and removed receivers, ended links and shared passwords, disabled users. The command lists them, and names users who were removed since then and are back. Without the present database, for example on a new computer, it cannot know: check the Admin page.

## 4. Restore

On the same server:

```
sudo systemctl stop rino-server
sudo rino-backup restore /var/backups/rino/RINO_..._backup_....tar.gpg
sudo systemctl start rino-server
```

On a new server: install RINO, put the passphrase in `/etc/rino/backup.passphrase` with `chmod 600`, and do the same with `--with-config`. The present data is renamed to `....before-restore-DATE`, not deleted. Delete it when you are sure. Receivers send again what they still have.

## 5. Tokens of the receivers

A token is the password of one client. The client makes it itself; the server keeps only a hash. **No token has to be sent to anybody,** also not when it is changed.

| Situation | What to do |
|---|---|
| Change a token | **Admin page, New token.** The client makes a new one with its next heartbeat. The one before works for another 24 hours, so nothing is lost. The client needs 2.8 or later |
| A computer was stolen, or a token became known | **Admin page, Revoke token,** or `sudo rino-ctl receiver revoke SITE`. It cannot report from that moment, and its status page says so. If the computer is still yours: make an invitation with **Add a receiver**, and run `sudo rino-receiver --join --invite CODE` on it |
| Something is odd, and you want to look first | **Admin page, Isolate.** Nothing that it sends is accepted until you end it. It keeps its token and its recordings, and sends them afterwards |
| An operator leaves | The same: revoke, then join again if the site goes on |
| A guest site for a month | Accept it as always, and revoke its token at the end |

Change tokens once a year. A receiver that is not accepted keeps its recordings, and sends them when it is.

**Without a gap, or with an end date,** a token can still be made on the server, but then somebody has to carry it to the site: `sudo rino-ctl receiver new-token SITE --overlap 72` (the old one works for another 72 hours) or `--expires 30` (days). Enter it at the site as `token` in `/etc/rino/receiver.conf`, and run `sudo systemctl restart rino-receiver`. Do not send it by email or chat.

**Client certificates instead of tokens** were considered. They would tie a site to a key on its computer, but somebody has to run a certificate authority and renew each certificate, and a stolen computer still holds its key. For 6 to 10 sites, tokens over TLS that can be revoked in seconds are the simpler choice. Look at this again if strangers run sites.

## 6. Asking for help

```
sudo rino-ctl support-bundle > RINO_support_server.tar.gz
sudo rino-receiver --support-bundle > RINO_support_receiver.tar.gz
```

A bundle holds versions, settings without secrets, counts and the last 500 log lines. Passwords, tokens, authenticator keys, email and network addresses, positions and site names are removed. Look through it before you send it.

| Who | Name and how to reach them |
|---|---|
| Server operator | *to be filled in* |
| Operators of the sites | *to be filled in* |
| RINO maintainer | *to be filled in* |

| How bad | Example | Aim, for you to confirm |
|---|---|---|
| 1 | The server is down, or somebody got in who should not | Same day |
| 2 | A site is down, or uploads are refused | 3 days |
| 3 | A function fails, with a way around it | Next version |

**If somebody got in:** disable the user (Admin page) or revoke the token, end the shared password, look at the revisions of all receivers, save `sudo rino-ctl audit --last 100000 --json` and `journalctl -u rino-server -u nginx` elsewhere, make a backup, and only then repair.

## 7. The settings files

**`/etc/rino/server.conf` and `/etc/rino/receiver.conf` always show every option, with its explanation.** Since 2.7, each update writes the file anew:

- **What you have set stays exactly as it is.** It always wins over new default values. Your own comments stay too.
- **New options are added, commented out:** `#name = value`. RINO works with its default until you remove the `#`. The note `#~ Since 2.7.0.` says when an option came.
- **The update offers the new options and new default values,** to accept or to keep yours. With `--yes`, or without a terminal, nothing is asked and yours are kept.
- **Settings changed on the website** are noted above the line that they replace: `#~ WEBSITE: 5 is used. It was set there, and replaces this line.` The note appears within seconds of the change, and goes away with it. If you have the file open in an editor at that moment, load it again.
- The file from before each update is in `/etc/rino/old`. The last 3 are kept. They hold the token or the email password, so only root and RINO can read them.

| | Server | Client |
|---|---|---|
| Every option, its value, and where it comes from | `sudo rino-ctl conf` | `sudo rino-receiver --options` |
| Check the file | `sudo rino-ctl check-config` | `sudo rino-receiver --check-config` |

**Fixed on purpose:** log entries younger than 90 days cannot be deleted; the arithmetic of the fingerprints is the same at all sites, because otherwise they could not be compared; and what server and clients have agreed on for their messages.

## 8. Updating and going back

Clients and all commands: [UPDATE.md](UPDATE.md). On the server:

`sudo rino-update server --dry-run` shows what would happen. An update copies the database first, and returns to the old version by itself if the new one does not start. To go back later: `sudo rino-update server --rollback`. **Go back when** people cannot log in, reports do not arrive, or the Health section shows errors that were not there before. Data stays as it is: see VERSIONING.md.
