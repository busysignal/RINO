# Remote receivers: installing, updating and managing

"Device" and "receiver" mean the same: a computer with SDRs at a site. Everything in sections 3 to 7 needs RINO 2.0 or later at the site and on the server.

## 1. Who may do what

| | Read only and shared password | Super User | Super Admin |
|---|---|---|---|
| Map, listen, download IQ, estimated areas | Yes | Yes | Yes |
| See that a receiver's frequencies changed | Yes | Yes | Yes |
| Flag transmissions, write notes | No | Yes | Yes |
| Devices page: uptime, events, revisions, reports, alerts, CSV of all receivers | No | Yes | Yes |
| Mobile receivers, what they recorded and where | No | Yes | Yes |
| Trail of a mobile receiver: download | No | Yes | Yes |
| Trail of a mobile receiver: ask for it | No | No | Yes |
| Network addresses | No | No | Yes |
| **Change settings of a receiver** | No | No | **Yes** |
| Users, sites, tokens, clients that ask to join, access, shared password, link to the map, clearing the list, offline time, log | No | No | Yes |

Super Admins and Super Users need an authenticator app (not in lab mode). A change of settings also needs a login, or a password-and-code check, from the last 15 minutes. The server checks all this for each request; hiding a button is not the protection.

## 2. Install and update a device

**New device**

1. On the Admin page, **Add a receiver** makes a line for the operator. The operator plugs in the SDRs, logs in to the device, and runs it.
2. It finds the SDRs, asks for the position, makes its own token, and shows a code. The client now waits for approval.
3. On the Admin page, click **Accept**, compare the code, and check the position on the map. From now on its settings can be changed from the dashboard.

[INSTALL-CLIENT.md](INSTALL-CLIENT.md) explains each question. README.md, section 4, has the details, also for the serial numbers of the SDRs.

**A receiver in a car** has another installer, and its trail can be asked for here: [MOBILE.md](MOBILE.md).

**Update a device.** Update the server first. Then at each site, or over SSH: `sudo rino-update`. All commands: [UPDATE.md](UPDATE.md). A receiver in lab mode stays in it. The old version returns by itself if the new one does not run, and `sudo rino-update client --rollback` goes back later. Settings from the dashboard, waiting recordings and logs are kept.

RINO does not install software on devices from the dashboard, and cannot restart the computer there. That is on purpose: somebody who takes over the server must not be able to run programs at every site. Use SSH for it.

**Point a device at another server:** `sudo rino-update client --server rino.example.org`, or `--lab SERVER-IP`. The rest of its settings stays. Since 3.0 it needs an invitation of the new server: `--invite CODE`. Then accept it on the new server's Admin page.

**Length of recordings since 2.5:** 5 minutes instead of 3. The update changes `max_seconds = 180` in `receiver.conf` to 300; any other value stays. **If the settings of a client were ever changed from the dashboard, those count, still with 180 seconds.** Then open the client on the Devices page, set **Longest recording in seconds** to 300, and send it.

**Remove a device:** `sudo rino-ctl receiver remove NORTH-01`. Its recordings and the record of its settings stay. A new device that later gets the same ID does not receive the old settings.

**Look at a device on site:** its status page, `https://IP-OF-THE-CLIENT:8443`, shows temperature, connection, SDRs and settings, without a login, on the local network only: [INSTALL-CLIENT.md](INSTALL-CLIENT.md), section 4.

## 3. Change what a receiver listens to

Open the receiver: click its dot on the map and then **Open and change settings**, or use the **Devices** page. Change the values, write the reason, and click **Send to the receiver**.

| Can be changed from the dashboard | Only in `receiver.conf` at the site |
|---|---|
| Frequencies and their tones, up to 20 for each radio | Site ID, name, position |
| Squelch, gain, ppm | Token, server address |
| Reporting signals without the right tone | Folders and storage limits |
| Length of recordings, seconds before a signal | Kind, serial number and sample rate of each SDR; gains of a HackRF |

Frequencies of one radio must lie close together: about 190 kHz with an RTL-SDR. RINO refuses others and says so.

### The four steps, and the double check

| Step | What it means |
|---|---|
| **Ordered** | Saved as a new revision with your name, network address, reason and a SHA-256 checksum. It can never be edited. Until the receiver has it, you can cancel it |
| **Sent** | The receiver fetched it with its heartbeat, normally at most 15 seconds later |
| **First check** | The receiver tested the settings, restarted its radios, and reported what they are *really running*. The server compared that value by value, and the checksum |
| **Confirmed** | At least 10 seconds later, a second report matched again and every radio works |

This takes 15 to 40 seconds. The radios stop for a few seconds, and a recording under way is finished first.

**If something is wrong, the receiver keeps or returns to the settings it had:** a wrong value, a damaged message, a radio that does not work within 45 seconds, or a power cut during the change. The dashboard then shows "Failed" with the reason, and an alert. If a site is offline, the change waits until it is back.

**Going back:** open **Revisions**, click **Put these settings in the form** or **Put the settings before it in the form**, and send. That is a new revision with its own entry.

**At the map:** every change of the last 14 days is listed beside the map for all users, with its state, but without the name of who did it.

### At the site

The dashboard never rewrites `receiver.conf`. Settings from the dashboard are kept in `remote/` inside the recordings folder, and are used instead of the values in the file.

| Command | |
|---|---|
| `sudo rino-receiver --show-config` | What is in use, and where it comes from |
| `sudo rino-receiver --remote-log` | Every order: when, by whom, why, what, and the result. Also checks that no line was altered |
| `sudo rino-receiver --remote-reset` | Uses `receiver.conf` again after a restart. The dashboard then shows "Changed at the site" |
| `[remote] allow = no` in `receiver.conf` | This site accepts no changes. After a restart it uses only its own file |

## 4. Chain of custody of a change

Two independent records are kept, one on the server and one at the site. They hold the same revision number and SHA-256, so they can be compared.

| | Server | Site |
|---|---|---|
| Where | Database: `config_revisions` and the log `audit`; also the system journal | `/var/lib/rino-receiver/remote/history.log` and `revisions/` |
| Who | User name, role, network address | User name and role, as sent by the server |
| What | All settings before and after, SHA-256 | The same |
| Why | The reason that was typed | The same |
| When | Ordered, sent, first check, confirmed | Received, in use or failed |
| Protected by | Database locks against changing or deleting; a hash chain | A hash chain |
| Show it | Device, **Revisions**; `sudo rino-ctl device settings SITE` | `sudo rino-receiver --remote-log` |
| Check it | `sudo rino-ctl audit --verify` | The same command |
| Export | CSV links in the device; `sudo rino-ctl audit --last 100000 --json` | Copy the file |

## 5. Uptime, heartbeats and reboots

Each receiver checks in every 15 seconds (`[receivers] heartbeat_seconds`, 5 to 60; receivers before 2.7 stay at 15, and their uptime is then shown wrongly). The server counts these heartbeats in slots of 5 minutes and keeps them for 30 days (`[receivers] heartbeat_keep_days`, up to 400).

- **Uptime** is the share of heartbeats that arrived. One missed heartbeat in 5 minutes is not counted. Only time during which the server itself was running is measured, so a server that was off lowers nobody's uptime. Days are UTC days.
- **Offline** is a receiver after 2.5 minutes without a heartbeat. A Super Admin changes this for all receivers at the bottom of the Devices page (0.5 to 60 minutes), or in `server.conf` under `[receivers] offline_minutes`; the page wins. It decides everywhere: on the map, in the lists, on the status page, in the alerts and in the events.
- **Reboots** are recognized by Linux's boot number. They are noted as an event and shown as an alert for 24 hours. A restart of only the RINO program is an event too, and an alert from the third in a day.
- **Events** also hold: online again and after how long, new version, new network address, and each step of a change of settings. They are kept as long as the log (400 days).

## 6. Reports

**All receivers:** above the table, **Download the details of all receivers (CSV)** gives one line for each: ID, name, state, last contact, trust, approved and reported position, version, SDRs, frequencies and tones, problems, uptime and reboots of 30 days, running times, temperature, disk space, clock, waiting recordings, and the state of its settings. Super Admins also get the network addresses. **The file holds exact positions, so store it with care.**

In each device: **uptime by day**, **events** and **all revisions** as CSV files for a spreadsheet, for the last 30 days. For another period, change `days=30` in the address of the download, up to the time that is kept. Each download is noted in the log. On the server:

```
sudo rino-ctl device list
sudo rino-ctl device events NORTH-01 --days 30
sudo rino-ctl device settings NORTH-01
```

## 7. When something is not right

### An SDR is lost (since 3.4)

An SDR can hang, or vanish from USB. The receiver then helps itself, step by step. Only an SDR that has worked there before counts as lost.

| After | No SDR works any more | Another SDR still works |
|---|---|---|
| At once | It opens the SDR again and again | The same |
| 30 seconds | It turns the SDR's USB port off and on, and again every 9 minutes | The same |
| 2 minutes | It restarts its service, then every 9 minutes, **7 times in about an hour** | It restarts its service **once**, between two signals |
| 7 restarts | It restarts **the computer**. If that does not help: again after 1 hour, after 6 hours, then once a day | Nothing more. The other SDR goes on, and an alert stays |

**The count goes back to 0** when an SDR has worked for an hour. It survives restarts. The totals of the last 30 days are on the Devices page and on the client's status page.

**Alerts** are in the Health section, on the Devices page and on the client's status page: at once "no SDR works, it recovers by itself: 2 of 7 restarts so far", and after 7 restarts one that begins with **URGENT** and stands first. The same if an SDR was lost 7 times and came back each time: it works, but something is wrong.

**What to look at,** when it does not stay: the power supply (a Raspberry Pi: `vcgencmd get_throttled` should show `0x0`), a powered USB hub, a shorter or better cable, another USB port, then the dongle. To see whether the dongle is there at all: `lsusb`.

**What was done:** `journalctl -u rino-receiver -g rescue` and `journalctl -u rino-rescue`.

**Limits:** RINO restarts the computer only if nothing is being installed, and not within 10 minutes of its start. **Something else runs on that computer, and must not be interrupted?** `reboot = no` under `[recovery]` in `receiver.conf`. All times and numbers are options there. **You took an SDR away for good?** Turn it off in the settings (`enabled = no` in its section), or the receiver goes on looking for it.

**Not known yet:** whether resetting the USB port brings back a hung dongle depends on the dongle, and on the computer's USB ports. It was not tested with real ones.

### Other faults

| What you see | What to do |
|---|---|
| "cannot be set from here" | The site runs a version before 2.0, or has never connected |
| "This site does not allow changes from here" | `[remote] allow = no` in its `receiver.conf` |
| Stays at "Waiting for the receiver to check in" | The site is offline |
| Failed: "the radio did not work with it" | The SDR refused the frequency or gain, or came loose. The earlier settings are in use |
| Failed: "the settings are for sdr1, and this receiver has ..." | A radio was added or removed in `receiver.conf`. Open the device again and send again |
| "Changed at the site" | Somebody there used `--remote-reset`, set `allow = no`, or changed the radios. Ask them, or send the settings again |
| "Somebody else has changed these settings meanwhile" | Close the device, open it, and look at the newest revision |
