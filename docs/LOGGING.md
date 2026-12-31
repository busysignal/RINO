# Logging and handling of data

## 1. What this is, and what it is not

RINO's log follows the technical parts of these documents:

- **NIST SP 800-53 Rev. 5**, families AU (audit and accountability), AC (access), IA (identification)
- **NIST SP 800-92**, Guide to Computer Security Log Management (2006). A revision from 2023 is still a draft
- **ISO/IEC 27001:2022**, Annex A: 8.15 logging, 8.16 monitoring, 8.17 clock synchronization

**RINO is not certified, and software alone cannot make an organization compliant.** Both NIST and ISO also ask for things that only you can do: written policies, named responsible people, regular reviews, training, and for ISO an external audit. Section 5 lists them. The table below was made by RINO's developer and was not checked by an auditor.

## 2. What is logged

| Event | Who, and from where |
|---|---|
| Login, failed login, wrong authenticator code, logout | User and network address. A name that does not exist is not written down, because people sometimes type their password there |
| Login with the shared password | "Shared access N" and network address |
| Map opened with the link that needs no login | "Map link N" and network address. Loading the page again within 10 minutes makes no new entry |
| Automatic logout | User and network address, "after a time without activity", if the browser was still open |
| Users added, removed, disabled, changed; password, email address and app changes | Who did it, for whom, network address |
| Settings of the website, shared password or map link made or ended, list of transmissions cleared or brought back | Who, what, network address |
| Settings of a receiver: ordered, sent, checked, confirmed, failed, cancelled | Who, reason, exact change, SHA-256, network address |
| Receiver connects from a new address, reboots, is refused | Site and network address |
| Client asks to join, is accepted or refused | Site, code, network address, and who decided |
| Position approved, quarantine, tokens made or revoked | Who, what. Never the token itself |
| IQ recordings, reports and the log itself downloaded | Who, which, network address |
| Trail of a mobile receiver: asked for, received, downloaded | Who, which day, network address |
| Server started, log shortened, entries of an earlier version taken over | The server |

Each entry has a number, the time (UTC, to the millisecond), who, network address, action, subject, detail, and two checksums. Passwords, codes, tokens and keys are never logged. nginx keeps its own access log with the network address of each request in `/var/log/nginx/` (Ubuntu deletes it after 14 days). Opening the map as a user, and playing audio, is only in that one.

**Two addresses in one entry of nginx or a proxy:** RINO trusts only the address that nginx on the same computer reports. A visitor cannot invent one.

## 3. How it is protected

- **Chain.** Each entry holds the SHA-256 of itself and of the entry before it. An altered, inserted or removed entry breaks the chain. The server checks it at the start, each hour, and when the Admin page is open. By hand: `sudo rino-ctl audit --verify`.
- **Locks.** The database refuses to change entries, and to delete any that are younger than 90 days.
- **Second copy.** Each entry also goes to the system journal: `journalctl -u rino-server -g audit`. Send the journal to another computer (`systemd-journal-remote`, rsyslog, or a log service) and set `log_format = json`. **Do this if the log must stand up against the server's own administrators:** whoever has root there could remove both copies, or cut off the newest entries, which a chain alone does not show. Noting down the newest hash from `audit --verify` now and then also helps.
- **Access.** Only Super Admins can read it.
- **Backup.** It is part of the encrypted backup.

## 4. How long data is kept

| Data | Kept for | Setting |
|---|---|---|
| Log, and events of receivers | 400 days | `[logging] keep_days`, at least 90 |
| GUIDs, fingerprints, marks and transmitters | For good | |
| Heartbeats | 30 days | `[receivers] heartbeat_keep_days` |
| Revisions of settings | For good | They cannot be deleted |
| Recordings and reports | 90 days or 20 GB; flagged ones for good | `[storage]` |
| Trails of mobile receivers, at the car and on the server | 30 days | `[trail] keep_days`, `[receivers] trail_keep_days` |
| Way during a mobile recording | As long as the report | |
| Log at a receiver | For good | |
| Known network addresses of users (for the login limits) | 90 days | |

When the log is shortened, an entry says up to which number and with which last hash, so the rest can still be proven.

**Trails and ways show where a person drove.** Only Super Admins and Super Users can see them. Tell the drivers.

**Network addresses can be personal data.** RINO tells visitors on the login page that they are recorded. Decide whether 400 days is right for you, and what the law at your place asks for.

## 5. The controls, one by one

| Control | What RINO does | What you must do |
|---|---|---|
| AU-2, AU-12, ISO 8.15: which events | Section 2 | Decide whether that is enough, and write it down |
| AU-3: content | Time, who, where from, what, result | |
| AU-4, AU-5: space and failures | A free-disk alert. If an entry cannot be written, the action itself is not done either | Watch the alerts |
| AU-6, ISO 8.16: review | Search, CSV, alerts | **Look at the log regularly**, for example each month, and note that you did |
| AU-7: reports | CSV and JSON | |
| AU-8, ISO 8.17: time | UTC. The installers turn on network time; receivers report the state of their clock | Keep 123/UDP open |
| AU-9: protection | Section 3 | A copy on another computer |
| AU-10: non-repudiation | Chain, reason, revisions, authenticator app | One account for each person |
| AU-11: keeping | Section 4 | Decide the time |
| AC-2: accounts | Three roles, disabling, removal | Remove people who leave; review the list each quarter |
| AC-3, AC-6: least rights | A table of rights in one place; a test tries every address with every role | Few Super Admins |
| AC-7: failed logins | Limits for address and account | |
| AC-8: notice before use | The login page says that logins are recorded | Adapt the "About" text |
| IA-2: strong login | Authenticator app for Super Admins and Super Users. **Not in lab mode** | Do not use lab mode for real operation |
| CM-3, CM-5, CM-6: changes of settings | Revisions with reason, double check, going back | Agree who may order changes |
| SC-8, SC-28: encryption | TLS 1.2 or later; encrypted backups | Turn on disk encryption at your hosting provider, or on the computer, if you need it: the database itself is not encrypted |

### The shared password and the link to the map are exceptions

NIST and ISO want each person to be identified (AC-2, IA-2). With one password for many people, the log shows *that* somebody was there, when and from which address, but **not who**. RINO therefore gives it read only rights, ends it after at most 30 days, shows it only once, and logs each use. Better is an account for each person. If you use it, write down who received it, and renew it early when somebody should no longer have it.

The link to the map (since 2.2) is weaker still: whoever gets it can pass it on. Since 3.0 you choose an end date, and whether it shows the names of the sites. That is why it shows so little: which sites are online, about where they are, and what they hear at the moment. Without need, do not make one. `sudo rino-ctl map-link end` ends it at once.

## Trusted browsers (since 2.6)

After a valid code, people can choose that this browser asks for no code for 30 days (`[access] trust_days`, 0 = never). The password is always needed. Both the choice and each login without a code are in the log. The trust ends for all browsers of a user with a new password, a new or removed authenticator app, when a Super Admin logs the user out, or with the button on the Account page. Changes to the own login always need a code. Since 3.0 important changes on the Admin page need one, too, once after each login. Logins from before the update to 3.0 count as logins without a code. A stolen computer with a saved password is then no longer stopped by the app: use this only on devices of your own.
