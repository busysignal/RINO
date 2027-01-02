# Changes

Versions follow [VERSIONING.md](VERSIONING.md). Numbers such as CR-001 are the change requests of the independent code review RINO-DEV-REM-001.

## 3.4.1 - 2027-01-01

Only the server has new functions. Clients can stay on 3.4.0.

### New

- **Server status in the menu,** for everybody who can log in, also Read only and the shared password.
- **The same menu at the top of every page:** Map, Signal Analysis, Devices, Server status, Admin, Account, About, and Log out. Each user gets only the pages that his account may open, as before; the others are not named. The open page is marked. Visitors with the secret link to the map still have no menu.
- **Where the links do not fit,** the button **Menu** opens them, now also on tablets and small laptops.
- **[docs/UPDATE.md](docs/UPDATE.md):** how to update clients and server, step by step, with all commands.

### Changed

- The server's status page renews itself without closing the menu, and logs out by itself like the other pages.

## 3.4.0 - 2026-12-31

**Update the server first, then every receiver:** the new functions are in the receivers.

### New: a lost SDR comes back without a person

- **With one SDR, or when none works any more:** the receiver resets the USB port, restarts its service up to 7 times in about an hour, and then restarts the computer. If that does not help, again after 1 hour, 6 hours, then once a day.
- **When another SDR still works:** one restart, between two signals, then an alert. The other SDR goes on.
- **Restarts are counted,** also across restarts of the computer, until an SDR has worked for an hour. After 7 restarts, or 7 losses in a row, an alert that begins with URGENT stands first in the Health section. The Devices page and the client's status page show the counts of the last 30 days.
- **On for all receivers after the update, also restarting the computer.** `reboot = no` or `enabled = no` under the new `[recovery]` in `receiver.conf` turns it off. All times and numbers are options.
- [docs/DEVICES.md](docs/DEVICES.md), section 7, explains it.

### Corrected

- **A dongle that hung in the USB driver was shown as working, and was never opened again.** The receiver waited for its program without end. This could be a reason why only a restart of the computer helped.
- An SDR that hangs and goes on sending one and the same value is now noticed, too.

## 3.3.0 - 2026-12-31

**Which systems are supported has changed.** The programs work as in 3.2.0.

### Changed

- **Server and clients: Ubuntu 26.04 or later. Clients also: Raspberry Pi OS from Debian 13 on.** All 64-bit.
- **Ubuntu 24.04 and 22.04 are no longer supported.** A new installation there stops before it changes anything. An existing one can still be updated to this version, with a warning. How to bring such a computer up to date: [docs/DEPENDENCIES.md](docs/DEPENDENCIES.md).
- All tests and installations now run on Ubuntu 26.04, and those of clients also on ARM, the kind of processor in a Raspberry Pi.
- The list of software and the assessment of known advisories are those of Ubuntu 26.04.

### Corrected

- The guide said that an RTL-SDR Blog V4 needs another driver. It works with that of the supported systems. The newer **V4L (Lite)** does not: README.md, section 9.

## 3.2.0 - 2026-12-30

**Update the server first.** Fixed receivers need no update. Nothing changes for them.

### New

- **A mobile client,** for a car with a USB GPS and mobile data, with an installer (`install-mobile.sh`), a settings file and a guide of its own: [docs/MOBILE.md](docs/MOBILE.md). Program and updates are shared with the fixed client.
- **The map shows recordings, not the car:** an orange diamond where each signal was strongest, in real time. Opening one shows the way during the recording with the signal strength.
- **Only Super Admins and Super Users see any of it.** For others, mobile receivers and what only they heard do not exist.
- **The position is sent only with signals.** The trail (every 2.5 seconds, 30 days) stays in the car until a Super Admin asks for it on the Devices page, or somebody with the password sends it from the client's page. Downloads as GPX or CSV are logged.
- **GPS through gpsd,** found by itself, or with port and speed by hand. A position can be entered by hand, too. The clock is set from the GPS when there is no internet.
- **Made for power that goes without warning:** recordings of mobile clients are saved every 2 seconds, and the way of an interrupted one is completed from the trail.
- **Raspberry Pi OS** (built on Debian 13) is allowed for fixed and mobile clients.
- New options: `[gps]` and `[trail]` in the settings of a mobile client, `[receivers] trail_keep_days` on the server, `rino-ctl receiver add` and `invite` with `--mobile`.
- The demo has a car, with a pretend GPS.

### Not in this version

- Readings of mobile clients do not count for estimated areas yet.

### Before you go back to an earlier version

- An earlier server shows stored mobile recordings to everybody who may open the map. See VERSIONING.md.

## 3.1.0 - 2026-12-30

**Update the server. Receivers need no update:** the ones with 3.0.0 or earlier ask again by themselves.

### New

- **Clients without an invitation can wait in a list of their own,** so that an operator who installs before you have made a line is not turned away unseen. Such a client can do nothing but wait. You compare the code and accept it as always. The list holds 10, at most 2 for one address, for 7 days; all three are options (`uninvited_waiting`, `uninvited_per_address`, `uninvited_wait_days`).
- **On by default only in new installations.** An update keeps your present choice. To turn it on: Admin page, **Access**, "Those with an invitation; others wait in a separate list", or `join = queue`.
- **A site ID that exists already always needs an invitation,** also with `join = open`. The list shows such a client with a button that prepares the invitation.
- **[docs/ADD-A-RECEIVER.md](docs/ADD-A-RECEIVER.md):** the whole way of adding a receiver on one page, with a flow chart: who does what, and what is shared.

### Changed

- The guides no longer name a hosting provider or its plans. The server's size is given as processor, memory and disk.
- A HackRF is no longer recommended on any Raspberry Pi, alone or with other SDRs. RINO does not forbid it.

### Corrected

- A client that waited without an invitation and then got one kept waiting as uninvited.

## 3.0.0 - 2026-12-30

A security review by an independent reviewer (CR-039 to CR-070), and a review of resource use.

Each point with its test: [docs/SECURITY-REVIEW-3.0.md](docs/SECURITY-REVIEW-3.0.md).

### Read this before you update

- **Update the server first.** Receivers from 2.5 on go on working, and the Health section reminds you to update them.
- **New receivers need an invitation.** "Add a receiver" puts it into the line for the operator. This also counts if `server.conf` says `join = yes`. To let everybody ask, as before: Admin page, **Access**, or `join = open`.
- **Important changes need a code of the authenticator app once after each login,** also in a browser that is trusted for 30 days. The first such change after the update asks for it.
- **Your map link goes on working,** with a reminder that it has no end date.
- Only the 3 newest settings files are kept in `/etc/rino/old`. Older ones hold tokens and passwords, so the update deletes them.

### New

- **CR-045, 044: invitations.** They work once, for one site ID, for 7 days or as chosen, and can be ended. The server checks the box and the code when a receiver is accepted. Strangers cannot take the place of invited receivers.
- **The line for the operator** names the release, and the installer runs only if its checksum fits.
- **CR-068: Isolate,** a button that shuts a receiver out at once and until you end it. It keeps its token and its recordings.
- **CR-056: a code once after each login** for users, receivers, tokens, the map link, the shared password, the rules for logging in, and radio settings.
- **CR-059: the map link** gets an end date and shows the names of the sites or not, as chosen each time.
- **CR-057: signed releases.** `rino-update` and the installers check a release before anything of it runs. **There are no keys yet, so nothing is checked in 3.0.0.** docs/SIGNING.md says how to make them on Windows.
- **CR-053: every fingerprint is kept,** with the version of the method, the checksum of the recording and the software. An earlier one can be used again, and recordings that were put with a transmitter before a change are marked.
- **CR-060, 069: counters** of what was refused, and alerts, in the Health section. By email too, if you turn it on: `[logging] alert_email`.
- New options: `invite_days`, `requests_per_second`, `requests_at_once`, `wrong_tokens_minute`, `wrong_tokens_minute_address`, `read_queue`, `door_queue`, `alert_email`, and `invite` in `receiver.conf`.

### Corrected

- **CR-042: a receiver could lock itself out** when the server's answer was lost while it changed its token. The change is now finished only when the server has seen the new token in use.
- **CR-064: a malformed answer of the server ended the heartbeat,** and the site was offline until a restart. Such parts are ignored and logged now, and no error can end a thread.
- **CR-054: a missing file counted as delivered.** It is noted in the journal of losses now. A missing description no longer stops the uploads behind it.
- **CR-058: redirects are not followed,** so the token cannot reach another server.
- **CR-050: the first original stays,** also with two uploads at the same moment. No file is ever replaced.
- **CR-051: descriptions are read completely and checked.** The same for results files of an analysis, which were refused if they arrived in pieces.
- **CR-049: uploads have time limits,** and there is a limit for all sites together (`uploads_all`, `upload_idle_seconds`, `upload_min_kb`).
- **CR-052: an upload makes room only when it is complete and good.**
- **CR-043: nothing is stored for a token that was revoked while the request was running.**

- **CR-046: a revoked token stays revoked** after its site was removed, and after an older backup was restored. The same for ended links, shared passwords, isolated receivers and disabled users.
- **CR-039, 047: strict requests.** One site ID, one token, the right media type, no name twice, no NaN.
- **CR-055: changes are accepted only from the server's own pages.**
- **CR-040, 048: limits** for each receiver and for wrong tokens, and a line of their own for receivers, so that neither pages nor attacks hold up heartbeats.
- **CR-070:** the server's program has fewer rights in the system, and open joining is shown as an alert.
- **A token or name that began with a dash stopped the client's installer.**
- **An installer that was started from a file did not ask its questions.** Only `curl | sudo bash` did.

### Less load

- The receiver has a second way to compute its channel filter, and uses the faster one of the two on each computer. The results are the same. With a HackRF the installer adds the package `libopenblas0-pthread` (44 MB), with which filtering needs about 1 % of a processor core instead of 4 to 6 %.

## 2.8.0 - 2026-12-30

### New: adding a receiver

- **Add a receiver,** on the Admin page, makes one line for the operator, with server, site ID, name and frequencies. It holds no secret.
- **Fewer questions in the client's installer.** What the line says is not asked again, nothing is asked about tokens, and each SDR needs one answer instead of three.
- **Clients register by themselves,** also if the server could not be reached during the installation.
- **Waiting for approval** is shown on the client's own status page, with the code to compare. Super Admins get an email when a client asks, if email is set up (`[receivers] join_email`).
- **Accepting a client** shows the code and a map. The code must be confirmed, and the position can be corrected before accepting. `receiver.conf` shows the correction as a note.
- **New token** by a button: the client makes it by itself, without a gap, and without anything to do at the site.
- **Tokens can no longer be made on the website.** For scripts: `sudo rino-ctl receiver add` and `new-token`.

### Corrected

- **A client that was refused, that nobody answered for 7 days, or whose token was revoked could not ask again:** it showed a code, but the Admin page did not list it. Now it does. A revoked token is never accepted again: the client makes a new one.

## 2.7.1 - 2026-12-30

Only documents and the explanations in `receiver.conf` changed. The programs work as in 2.7.0.

- **No token has to be sent to an operator.** Clients have made their own since 2.1, and wait for approval on the Admin page, but several guides still described the old way. The guides now show who does what, step by step. Setting up by hand, changing a token, a revoked token and moving to another server also work without sending one.
- What to do when a request to join was refused, or nobody answered it for 7 days.
- The Raspberry Pi Zero is no longer listed. The smallest board is a Raspberry Pi 3B.

## 2.7.0 - 2026-12-30

### Read this before you update

- **Updates no longer change any value in your settings files.** Until now, two updates replaced old default values (`max_gb`, `max_seconds`). From now on, new default values are only offered.
- The file from before the update is kept in `/etc/rino/old`.

### New: settings files that are always complete

- **Every option is in `server.conf` and `receiver.conf`, with its explanation.** Each update writes the file in the new layout, keeps all your values and comments, and adds what is new, commented out. The update offers new options and new default values, to accept or to keep yours.
- **Settings changed on the website are noted in the file,** above the line that they replace, on the server and on the clients.
- **71 values that were fixed in the programs are options now.** Server: protection against guessing passwords, times for links and codes, heartbeat, warnings, limits, matching, estimated areas, the links to source code and club, and the backup. Client: detection of signals and tones, key-up, analysis, memory, number of SDRs, status page. All have limits, and without a change everything works as before.
- `sudo rino-ctl conf` and `sudo rino-receiver --options` list every option, its value, and where it comes from.
- `antenna` and the options of the pretend radio, which existed but were not in the file, are explained there.
- A release in which an option is missing from the files is stopped by the tests. GitHub now also updates real installations of 2.2.0, 2.5.0 and 2.6.1 to the new version, back, and forward again.

### Corrected

- **The rule for a single dongle from 2.6.1 did not work after a normal installation,** because the unused `[sdr2]` in the file was counted. It does now.
- That rule did not know that `driver = nooelec` is an RTL-SDR too, and could have used the wrong one of two dongles.
- `--rollback` to a client that refuses newer sections of the settings file brings its own settings file back.

## 2.6.1 - 2026-12-30

Only the client changed. The server works as in 2.6.0.

### Corrected

- **A dongle whose serial number was changed after the installation was not found,** because the settings still named the old one, or a new one that the dongle never stored. A site with a single RTL-SDR now uses it all the same, and says so in the log. With several dongles, RINO does not guess: the message says what to do.
- **A GUID does not fit into an RTL-SDR.** It has room for about 11 to 15 characters. `rtl_eeprom` refuses more, and the dongle keeps its old number. RINO's guide did not say so, and its installer accepted up to 30 characters. It now asks for no more than fit, and checks that the number was really written.
- `sudo rino-receiver --list-sdrs` compares the connected SDRs with the settings, and shows how long a serial number can be.

There are no fixed serial numbers in the program. `70CM0001` and `2M000001` are only examples in the guide. Names that begin with 70CM or 2M are offered their band during the installation; any other name works in the same way.

## 2.6.0 - 2026-12-30

### Read this before you update

- **Update the server first, then the clients.**
- **The flag on the map no longer protects a recording from deletion.** Only the mark "Possible interference" on the new page does.
- **Recordings may use 25 GB, and an archive 5 GB more.** The update changes `max_gb = 20` to 25 if the disk has 40 GB or more. Any other value stays. There is no limit in days any more, except for recordings from before 2.5.
- **Recordings from before 2.5 are not listed on the new page,** because they have no GUID.
- **If you go back to an earlier version and then forward again:** signals received by a server before 2.5 never get a GUID and are not listed, those received by a server before 2.6 have no key-up, and the older server deletes transmissions older than 90 days, with GUIDs, fingerprints and marks. Make a backup first. Details: VERSIONING.md.

### New: Signal Analysis

Only for Super Admins and Super Users. Guide: docs/ANALYSIS.md.

- **Key-up at full width:** clients also record the 2 seconds around the beginning of each signal at 240 kHz.
- **Fingerprints:** clients measure carrier error, exact tone, deviation, steady oscillations and the key-up curve. Recording always comes first: the analysis stands still while a signal is on the air or the processor is hot.
- **Suggested matches** with a score and reasons. The server allows for the frequency error of each SDR. Nothing is put together until somebody confirms it.
- **Transmitters** with short IDs such as TX-7F3A, which can be named, merged and corrected.
- **Marks** "Known OK" and "Possible interference", and a label for test radios, for several recordings at once. They apply only to the ticked recordings.
- **Heard again:** a notice on the page when something new looks like a transmitter with marked interference.
- **Export** for an analysis elsewhere, **a skill for Claude** in the folder `skill/`, and **upload of its results**, which people accept or reject group by group.
- **Archive:** the oldest recordings wait 7 days for a last download.

### New: other

- **Authenticator app: no code for 30 days** in a browser that you trust. Tick the box when you enter the code. The password is still needed. `[access] trust_days`, 0 = never.
- **Sites on mobile data:** a daily limit for uploads, 5 GB unless you change it. Beyond it only reports, key-ups and fingerprints are sent. The installer asks for it.
- `sudo rino-receiver --benchmark` also says how much signal this computer can analyze.

### Corrected

- Since 2.5.0 the GUIDs of recordings were also in the data of the map that read only users get. They no longer are.

### Not tested

- With real SDRs and real radios. How often the matching is right is known only for pretend radios.
- On a Raspberry Pi. Please run the benchmark.

## 2.5.0 - 2026-12-29

### Read this before you update

- **Recordings are up to 5 minutes long, no longer 3.** The update of a client changes `max_seconds = 180` in `receiver.conf` to 300. Any other value stays. The former file is kept as `receiver.conf.before`.
- **Clients whose settings were ever changed from the dashboard keep their 180 seconds.** Open them on the Devices page, set **Longest recording in seconds** to 300, and send it.
- Update the server first, then the clients.

### New

- **Each recording has a GUID**, a unique identifier that the client makes when the signal begins. It is in the SigMF file, in the report and in the server's database, and never changes. It is the first step towards comparing recordings.
- The server refuses a GUID that another recording has, and a description whose GUID is not that of the report.

### Not changed

- Recordings from before this version stay as they are, without a GUID.
- When a signal lasts longer than the limit, the map goes on showing it, and its whole duration is reported.

## 2.4.1 - 2026-12-29

Only the server's pages changed. Clients work as in 2.4.0.

### New

- **All other pages fit phones:** main page, About, login, Account, Devices, Admin and the status page of the server. They have the same menu as the map.
- **Tables** no longer scroll sideways on phones: each row is an entry of its own, with the name of the column before the value.
- Buttons and fields are large enough for a finger, and iPhones no longer enlarge the page when a field is touched.

### Not yet

- Tested with Chrome at the sizes of phones, not on real phones, and not with Safari or Firefox.

## 2.4.0 - 2026-12-29

Only the server's map page changed. Clients work as in 2.3.2.

### New

- **The live map is made for phones.** The map fills the screen. The lists are in a panel at the bottom edge that is pulled up over it, with tabs for transmissions, receivers and changes. Its handle says how many sites receive a signal now.
- **A menu** holds the buttons of the heading, so they no longer need a second row.
- Buttons, fields and links in the lists are large enough for a finger, and long names wrap.
- When you open a transmission, the map shows all sites that heard it above the panel.
- With the phone on its side, the lists are beside the map.
- **The map of the secret link** fits phones as well.

### Changed

- On small screens the boxes on the map are shorter. Tap a dot to see everything.
- The page on computers is as before.

### Not yet

- Devices, Admin and the other pages follow in the next version.
- It was tested with Chrome at the sizes of phones, not on real phones, and not with Safari or Firefox.

## 2.3.2 - 2026-12-29

Server and client work as in 2.3.1.

### Corrected

- **The guides no longer say that the `curl` lines answer "404".** That was so only while the repository was private.
- **The packages of a release are named with the date in New York.** GitHub used world time (UTC), so a release published in the evening got the date of the next day.

## 2.3.1 - 2026-12-29

Server and client work as in 2.3.0. This release records changes to how RINO is checked and released.

### Changed

- **The installation is tested in an Ubuntu system of its own.** GitHub's machine sometimes has another program on port 443. The installer then rightly refused, and the check failed although nothing was wrong with RINO.
- **Publishing a release no longer repeats the checks.** The same commit was checked on its branch already.
- **Every change gets a version of its own**, also when it concerns only documents or checks: see VERSIONING.md.

## 2.3.0 - 2026-12-29

### New

- **About page** at `/about`, which everybody can read: whose server this is, what RINO does, where the idea came from, and how other clubs can use it. It shows nothing about receivers, places or signals. The main page has a short version and a link to it.
- **The club's name** in its first sentence is a setting: `sudo rino-update server --club "Example Radio Club"`, or `[website] club` in server.conf. A new installation asks for it. Without it, no club is named.
- **Footer on all pages**, also on the status pages: copyright of the Suffolk County Radio Club, links to the club, to the About page and to the source code.

### Changed

- The licence stays MIT. It now names the Suffolk County Radio Club as the holder of the copyright.
- Every build reminds that the links to GitHub still lead to `busysignal/RINO`, until they are changed to the club's own GitHub.

## 2.2.0 - 2026-12-29

### Read this before you update

- **People are now logged out after 60 minutes without activity.** An open map does not count as activity. Change the time, or turn it off with 0, on the Admin page under Access. For a screen that always shows the map, use the new link to the map.
- **Offline receivers are no longer on the map.** Tick "Offline ones on the map" to see them. Offline now means 2.5 minutes without a heartbeat, everywhere. Before, it was 45 seconds, 60 seconds or 5 minutes, depending on the page.
- The server's installer rewrites the nginx site, as at every update. If you changed that file by hand, note that `/static/` must now go to the application.

### New

- **Heading:** RINO in white on orange, "Repeater Input Network Observatory" in white on blue, then the name of the server in orange on blue. The same on all pages, also on the status pages.
- **Side panel:** drag its edge to change the width, or fold it away with the arrow at the edge of the map. The browser remembers it.
- **Receiver list:** name and ID one above the other, with an orange dot: filled = online, glowing = receiving, a ring = offline.
- **When a receiver is offline** is one setting for all receivers, on the Devices page.
- **CSV file with the details of all receivers**, on the Devices page.
- **Automatic logout** with a question one minute before, for all tabs together. The server ends the session, too.
- **Link to the map without a login**, made and ended on the Admin page or with `rino-ctl map-link`. It shows online sites with rounded positions and what they receive now, and nothing else. Every network address that opens it is logged and listed.
- **Filter transmissions by days and time of day**, also across midnight.
- **Clear the list of transmissions**, on the Admin page. Nothing is deleted, and it can be brought back.
- A wide scroll bar for the transmissions. Only the list scrolls now, the filters stay in place.

### Security

- **Pages, scripts and page names behind the login are no longer served without one.** Before, nginx sent the scripts of all pages to anybody. They held no data, but showed which pages exist. Every address but those of the main page now gives the same answer, whether it exists or not.

### Fixed

- CSV files had an apostrophe in empty cells.
- An error in the browser if news arrived before the map was ready.

## 2.1.3 - 2026-12-29

The programs work as in 2.1.2. This release changes how they are installed, and how the code is written down.

### New

- **Installing is one line**, `curl -fsSL .../install-server.sh | sudo bash` or `.../install-client.sh | sudo bash`. The guide, all documents and the messages of the installers now say so. Nobody has to download or unpack a zip file. While the repository is private, a new computer needs `rino-update.sh` instead: docs/GITHUB.md, section 2.
- The server's installer asks what the client's asks already: is this a lab with IP addresses, or a server on the internet with a domain name? Options on the command line still work.
- `sudo rino-update server OPTIONS` and `sudo rino-update client OPTIONS` hand options to the installers, such as `--setup` or `--rollback`.

### Changed

- **The code follows the standard style of its languages, and is commented throughout**: a description for every function and class, a comment for every step of the longer ones, and headings for the sections. docs/STYLE.md holds the rules, and GitHub checks them for every change.

## 2.1.2 - 2026-12-29

### New

- **`sudo rino-update`** updates a server or client from GitHub, also from a private repository. Each computer gets a key of its own that can only read. See docs/GITHUB.md.
- `rino-update.sh --install server` or `client` installs a new computer; only this one file has to be copied to it.
- `tools/github.sh` uploads a release with one command, the first as well as each later one.

The programs of server and client did not change since 2.1.1.

## 2.1.1 - 2026-12-29

### Fixed

- **Clients work with every serial number of an SDR.** Two faults kept them from it:
  - Settings from before 2.1 still named the dongles of the example, `70CM0001` and `2M000001`. The installer took them for finished. Now it notices that other SDRs are connected, and offers to choose them.
  - `rtl_sdr` takes a serial number of digits, such as the usual `00000001`, for a place in its list, and could open another dongle, or the same one twice. RINO now finds the place that belongs to the serial number.
- If the SDR in the settings is not connected, the message names those that are.
- The example settings no longer contain serial numbers.
- A new SDR is offered the frequency and tone of the one that it replaces.

**On a client that does not work with your SDRs:** install 2.1.1 and answer the questions, or run `sudo bash install-client.sh --setup`. The server does not need this update.

## 2.1.0 - 2026-12-29

Installing a client without editing a file.

### Read this before you update

- **Update the server first.** A client that is installed with 2.1.0 asks to join, and a server before 2.1.0 does not know that.
- **Clients can now ask to join without a login.** Nothing happens until a Super Admin accepts them. `join = no` under `[receivers]` in `server.conf` turns it off.
- Clients that already work are updated without questions, and keep their token and settings.

### New

- The client's installer finds the SDRs that are connected, shows them with serial number and USB port, asks which to use and for what, and writes the serial numbers into the settings. Dongles that share a serial number can be given different ones.
- It asks whether the server is in a lab (only an IP address is accepted) or on the internet (only a domain name is accepted), and writes that into the settings.
- It makes the client's token. The client asks to join, and a Super Admin compares a short code and accepts it on the Admin page. The token is never sent or shown.
- `--setup` asks again later. `--id`, `--name`, `--position`, `--token` and `--sim` answer in advance, for scripts. What was found and chosen is noted in `/var/log/rino-install.log`.
- Super Admins can make tokens on the Admin page, for new clients and for known ones, also with an end date, or with the old token working for some time more.
- Status page of the server at `/status`: release, build, temperature, and all clients. It needs a login; only in a lab it does not.
- Status pages of server and clients show the release and the build.
- Commands: `rino-ctl receiver waiting`, `accept`, `refuse`; `rino-receiver --join`, `--list-sdrs`.

## 2.0.2 - 2026-12-29

### Read this before you update

- **Each client gets a status page without a login,** for its local network, at `https://IP-OF-THE-CLIENT:8443`. Everybody on that network can see the frequencies it monitors. `status_page = no` under `[site]` in `receiver.conf` turns it off, `status_allow` limits it.
- **A lab no longer requires an authenticator app** after the update. `--with-app` requires it again. Servers with a domain name are not affected.
- **The deployment gets a name.** The installer asks for it, or takes the computer's name with `--yes`. Authenticator apps that were set up before keep the old entry, and go on working.

### New

- Name of the deployment: "RINO W2DQ" on every page, in emails, on the clients' status pages and in authenticator apps, so that one person can manage several deployments.
- Lab mode without an authenticator app. It works only with a private IP address, and ends by itself when the server gets a domain name.
- Status page of each client: temperature, connection, SDRs and their settings; also as JSON. The temperature is on the Devices page too, with an alert from 80 °C.
- Separate installers and packages for server and client: `install-server.sh` and `install-client.sh`. Both can be run straight from GitHub with `curl`, or after `git clone`.
- Ready for GitHub: `tools/github.sh`, automatic releases, .gitignore, .gitattributes, SECURITY.md. See docs/GITHUB.md.
- New guides: docs/INSTALL-SERVER.md, docs/INSTALL-CLIENT.md, docs/GITHUB.md.

2.0.0, 2.0.1 and 2.0.2 work together in any mix. The database did not change.

## 2.0.1 - 2026-12-29

### New

- **Lab mode** for test networks without a domain name: `sudo bash install.sh --lab` on the server, `--lab SERVER-IP` at the receivers. It works by IP address, also over several VLANs. TLS stays on: the server makes a certificate authority of its own, and the receivers check it. See docs/LAB.md.
- `sudo bash install.sh --server NAME` at a receiver points it at another server, and ends lab mode there.
- `rino-ctl receiver add` also prints the server's address.

### Fixed

- The guides now say where to unpack the package and how to start the installer: `sudo bash install.sh`, from `/usr/local/src`. `sudo ./install.sh` failed with "Permission denied" when the package had been unpacked on another computer.
- Ubuntu 26.04: no more warning about `listen ... http2`.
- The server's installer said "nobody is a Super Admin yet" although there was one.
- The installers say so if files of the package are missing.

Nothing changed in the database, or in what receivers and server send. 2.0.0 and 2.0.1 work together in any mix.

## 2.0.0 - 2026-12-28

Managing remote receivers from the dashboard.

### Read this before you update

- **Three roles.** Administrators are now called **Super Admin** and keep all rights. **Super User** is new: sees devices, uptime and reports, flags transmissions and writes notes, but changes no settings. **Read only** stays as it was. Nobody's rights change by the update.
- **Update the server first, then the receivers.** A receiver before 2.0 goes on working, but cannot be set from the dashboard, and its reboots are not noticed.
- **Each site accepts changes from the dashboard** once it runs 2.0. To refuse that at a site, set `allow = no` under `[remote]` in its `receiver.conf`.
- **Network addresses of users and receivers are now logged** and kept for 400 days. The login page says so. See docs/LOGGING.md.

### New

- Super Admins change frequencies, tones, squelch, gain, ppm and recording lengths of each receiver, from the map or the new Devices page. Each change is a numbered revision with a reason. The receiver tries it, goes back by itself if a radio does not work, and the server compares twice what is really running before it says "Confirmed".
- The history of these changes is kept on the server and at the site, each protected by a chain of checksums. The map lists the changes of the last 14 days.
- Devices page: uptime over 30 days with a bar for each day, reboots, restarts, outages, versions, network addresses, settings, and CSV reports. Reboots and failed changes appear as alerts.
- A shared password for read only access without a user name. It ends after at most 30 days.
- The log is chained and locked against changes, holds network addresses, logins and downloads, and can be searched, checked and exported.
- Dots on the map glow while their site receives, and when they are clicked. A click opens the site.
- Commands: `rino-ctl device`, `shared-password`, `audit --verify` and `--json`; `rino-receiver --show-config`, `--remote-log`, `--remote-reset`.

### About the number

A test build that was also called 2.0.0 was handed out on 2026-12-28 before 1.7.0, and was renamed to 1.7.0 the same day. Delete it if you still have it. This is the only valid 2.0.0.

## 1.8.1 - 2026-12-28

- **The main page no longer shows a map.** It shows "About this page" and the login box. The map is at `/map`, after the login.
- **Nothing that was received or entered can be seen without a login.** The reduced public view of 1.8.0 is gone, and the setting `login_required` with it. `login_required = no` in an older `server.conf` is ignored with a note, the installer changes it to `yes`, and a choice made on the Admin page is deleted, so that going back to an earlier version does not open the map either.
- The text of "About this page" can be changed: `about` under `[website]` in `server.conf`.
- Open maps close at once when their user logs out.

Receivers did not change. A 1.8.0 receiver needs no update.

## 1.8.0 - 2026-12-28

A hardening release: it implements the review's 24 change requests. Nothing new was added to the radio side.

### Read this before you update

- **Administrators need an authenticator app** (CR-006). Each administrator without one is asked to set it up at the next login. The settings `mfa = off` and `optional` are read as `admins`.
- **New sites wait for approval** (CR-001). Until an administrator approves its position on the Admin page, a new site's reports are shown and recorded but not used for estimated areas. Sites that exist at the update keep their present position as the approved one.
- **Without a login much less is visible** (CR-003), if you turned the login requirement off: site IDs, positions rounded to about a mile, and the signals of the last hour.
- **One site may use at most half of the storage** (CR-002), unless you set `site_max_gb`.
- **Update the server first**, then the receivers.

### Security and accounts

- Changes to users, sites and settings need a login or a password-and-code check from the last 15 minutes. Password, email and recovery-code changes need a code as well (CR-006).
- Login limits survive a restart and count per address, per account and per pair, without locking out an owner who logs in from a known address. Users can be disabled. A login that is being checked while the account changes gets no session (CR-018).
- Receiver tokens can be replaced with an overlap, expire, and be revoked (CR-008).
- Security headers on every answer, including errors, downloads and the live stream (CR-017).
- An audit list of who changed users, sites and settings: `sudo rino-ctl audit`.
- Compressed requests are refused.

### Observations

- A finished report never changes. A repeat is accepted, a contradiction is refused, and both are kept apart: `sudo rino-ctl conflicts` (CR-004).
- Every recording is checked against its SHA-256 and announced size, and a crash at any point is finished or undone at the next start (CR-004).
- Reports are marked when the site is not verified, its clock is uncertain, samples were lost, or the recording was cut short. Such readings are not used for estimated areas (CR-001, CR-010, CR-011, CR-014).
- Transmissions say when they are grouped only by time and frequency, and when sites heard them begin or end at different times (CR-010).

### Server

- Storage room is reserved before an upload is accepted. Flagged recordings are never deleted, and a full server refuses uploads instead (CR-002).
- The database works outside the event loop, so a slow disk does not stop other requests (CR-016).
- Audio, downloads, estimates and open maps have limits (CR-007).
- `rino-backup`: encrypted, consistent backups while the server runs, with `verify` and `restore` (CR-005).
- Health and alerts on the Admin page, `/healthz`, support bundles without secrets (CR-022).
- Strict checks of everything that receivers and browsers send, and of the settings (CR-009).

### Receiver

- An upload queue with separate outcomes: waiting, rejected, damaged. Nothing is deleted without a line in `losses.log` (CR-012).
- A recording interrupted by a power cut is finished at the next start and marked as cut short (CR-013).
- Memory no longer grows during a long transmission, and is limited for HackRF (CR-014).
- `--check` also tests the clock and whether recordings fit the server's limit. Recordings that would not fit are stopped in time (CR-011, CR-015).

### Installation

- The installers show what they will do and ask. `--dry-run`, `--yes` and `--rollback` are new. If a new version does not start, the previous one returns by itself (CR-019).
- Folders on other disks and another port are set up in systemd and nginx (CR-020).

### Fixed

- A recording that hit a full disk was reported as longer than it was, so its upload could never succeed.
- Recordings deleted for lack of space were uploaded again by receivers that had not yet had an answer.
- nginx's own error pages had no security headers.

## 1.7.2 - 2026-12-28 (frozen)

Packages are named with project, date and version.

## 1.7.1 - 2026-12-28

Much less memory for playing recordings. The free disk space is watched. `--benchmark` and hardware requirements.

## 1.7.0 - 2026-12-28

Phase 2: estimated areas from signal strength. Users with roles, authenticator apps, password resets by email, circle settings on the Admin page.

## 1.6.1 - 2026-12-28 (frozen)

Phase 1: reporting which sites heard a signal.
