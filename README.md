# RINO 3.4.1 - Repeater Input Network Observatory

Remote SDR receivers listen on amateur repeater input frequencies. When a signal with the right CTCSS tone appears, each receiver that hears it records the IQ and tells a central server, which shows it on a live map about a second later. The purpose is to track jamming and unauthorized transmissions.

**2 m and 70 cm at the same time.** Every SDR on a receiver runs independently, so a site with 2 or 3 SDRs listens on both bands all the time. If both are active at once, the site detects, records and reports both at once, and its popup lists both frequencies.

![Main page: about this page, and the login](demo/demo-0-main-page.png)

**Manage the receivers from the dashboard.** A Super Admin can change the frequencies and other radio settings of each remote receiver. The receiver checks them, reports back what it really runs, and the server confirms it twice. Uptime, reboots and every change are recorded, on the server and at the site.

![Demo with five sample locations](demo/demo-2-both-bands-live.png)

```
 Receiver (Ubuntu PC, 1 to 3 SDRs)                  Server (Ubuntu)        
 SDR -> squelch -> CTCSS check -> IQ file  --TLS->  nginx -> RINO application -> database, IQ files
                        |                                    |
                        +--------- live report --TLS->       +--TLS-> map in the browser
```

Contents: 1. Settings | 2. What you need | 3. Install the server | 4. Install a receiver | 5. Test | 6. Use the map | 7. IQ files | 8. Maintenance | 9. Troubleshooting | 10. Security | 11. Limits | 12. Files

More: [CHANGELOG.md](CHANGELOG.md) (read it before an update) | **[docs/INSTALL-SERVER.md](docs/INSTALL-SERVER.md) (server, step by step)** | **[docs/ADD-A-RECEIVER.md](docs/ADD-A-RECEIVER.md) (adding a receiver, on one page)** | **[docs/INSTALL-CLIENT.md](docs/INSTALL-CLIENT.md) (client, step by step, and its status page)** | **[docs/MOBILE.md](docs/MOBILE.md) (client in a car, with a GPS)** | **[docs/UPDATE.md](docs/UPDATE.md) (update clients and server: all commands)** | [docs/GITHUB.md](docs/GITHUB.md) (put it on GitHub, and install from there) | **[docs/LAB.md](docs/LAB.md) (test network without a domain name)** | **[docs/DEVICES.md](docs/DEVICES.md) (install, update and manage remote receivers)** | **[docs/ANALYSIS.md](docs/ANALYSIS.md) (which recordings come from the same transmitter?)** | [docs/LOGGING.md](docs/LOGGING.md) (log, network addresses, NIST and ISO) | [docs/OPERATIONS.md](docs/OPERATIONS.md) (alerts, backups, tokens, getting help) | [docs/DEPENDENCIES.md](docs/DEPENDENCIES.md) (supported systems, known advisories) | [VERSIONING.md](VERSIONING.md) | [docs/API.md](docs/API.md) | [CONTRIBUTING.md](CONTRIBUTING.md)

## 1. Settings

These are the values the software is set up with.

| Setting | Value | Where |
|---|---|---|
| 70 cm repeater input | 441.625 MHz | `[sdr1] frequency` |
| 2 m repeater input | 144.610 MHz | `[sdr2] frequency` |
| CTCSS tone | 162.2 Hz, within 1.0 Hz | `ctcss`, `ctcss_tolerance` |
| Signals without that tone | Ignored | `report_without_tone` |
| Squelch | 8 dB above noise | `squelch_db` |
| SDRs per receiver | 2 enabled, up to 3 | `[sdr1]` to `[sdr3]` |
| Circle around every receiver | 10 miles, the same for all | Admin page, or `server.conf [map]` |
| Main page | "About this page" and the login. Your own text is possible | `server.conf [website] about` |
| About page | `/about`, for everybody: whose server this is, what RINO does, where the idea came from | `server.conf [website] club` |
| Login needed for the map and all data | Always | Cannot be turned off |
| Authenticator app codes (MFA) | Required for Super Admins and Super Users, optional for read only. In lab mode not required | Admin page, or `server.conf [access]` |
| Shared password without a user name | None, until a Super Admin makes one. Read only, ends after 30 days | Admin page |
| Lost SDR | The receiver resets the USB port, restarts its service 7 times in an hour, then the computer | `receiver.conf [recovery]` |
| Receivers' settings from the dashboard | Allowed. Each site can refuse | `receiver.conf [remote]` |
| Uptime and heartbeats | Kept for 30 days | `server.conf [receivers]` |
| Log with network addresses | Kept for 400 days | `server.conf [logging]` |
| Glow of a dot that receives or was clicked | On | `server.conf [map] bloom` |
| Password resets by email | Off, until you enter a mail account | `server.conf [email]` |
| IQ recording | 24 kHz, 0.5 s before the signal, at most 300 s (5 minutes) | `[recording]`, `iq_rate` |
| Local copies | 7 days or 10 GB | `[recording]` |
| Estimated areas (phase 2) | On, from 3 sites that heard the signal | `server.conf [location]` |
| Map | Standard street map | `server.conf [map] style` |
| Page colors | Blue, bright orange, white text | `server.conf [colors]` |
| Server storage | 25 GB, then an archive of 5 GB for 7 days; at most half for one site | `server.conf [storage]` |
| Login lasts | 12 hours | `server.conf [website]` |
| Web server and TLS | nginx, TLS 1.2 and 1.3, for the server's FQDN only | `/etc/nginx/sites-available/rino` |

Receiver settings are in `/etc/rino/receiver.conf` on each receiver. Server settings are in `/etc/rino/server.conf`. **Every setting is in the file, with its explanation.** Those that you do not use are commented out. Updates add new ones and never change yours: [docs/OPERATIONS.md](docs/OPERATIONS.md), section 7.

**Each site needs:** `id`, `name`, `latitude`, `longitude`, `url`, and the `device` serial number of each SDR. The client's installer asks for them and enters them. It also makes the `token` itself: nobody has to send one.

### Supported SDRs

| SDR | `driver` | Notes |
|---|---|---|
| RTL-SDR dongles | `rtlsdr` | Recommended for this job. |
| Nooelec NESDR series | `rtlsdr` or `nooelec` | These are RTL-SDR dongles. |
| HackRF One, also sold by Nooelec | `hackrf` | **Use a PC, not a Raspberry Pi.** Calibrate it. It has no input filter, so near strong transmitters add a band-pass filter for the band you monitor. Only receiving is ever used. |
| Airspy, SDRplay, LimeSDR and others | `soapy` | Install the receiver with `--soapy`. |

## 2. What you need

- **Server:** any computer or virtual server with 64-bit Ubuntu 26.04 or later: rented, or your own. Recommended: 2 GB of memory and 50 GB of disk. See 2.4.
- **A fully qualified domain name (FQDN)** for the server, such as `rino.example.org`. The TLS certificate is issued for this name, and the web server answers only to it. **For a test network without a domain name, only with IP addresses, use lab mode: [docs/LAB.md](docs/LAB.md).**
- **Each receiver:** a PC with 64-bit Ubuntu 26.04 or later, or a Raspberry Pi 3B or newer with that or 64-bit Raspberry Pi OS from Debian 13 on (see 2.5), internet access, and 1 to 3 SDRs, each with an antenna for its band. **For a HackRF, use a PC.**
- **GPS position** of each antenna.
- Nothing to download by hand: section 2.6 has the one line that installs each computer.

### 2.1 The web server: nginx

The website runs on **nginx**, one of the most widely used open-source web servers. It is in Ubuntu's main archive, so it gets Ubuntu's standard security updates. nginx handles all TLS and passes everything to the RINO application, which can be reached only from the server itself. The application decides who may have which page and file.

### 2.2 Server dependencies

`server/install.sh` installs all of these from Ubuntu's own archive. The versions are those in Ubuntu 26.04 in December 2026.

| Package | Version | What it does | Licence |
|---|---|---|---|
| `nginx` | 1.28.3 | Web server and TLS | BSD 2-Clause |
| `certbot` | 4.0.0 | Gets and renews the Let's Encrypt certificate. Not installed if you bring your own certificate | Apache 2.0 |
| `openssl` | 3.5.5 | Checks certificates | Apache 2.0 |
| `gnupg` | 2.4.8 | Encrypts backups | GPL 3.0 |
| `curl` | 8.18.0 | The installer's check that the server answers | curl |
| `python3` | 3.14.3 | Runs the RINO application, with its built-in SQLite database | PSF |
| `python3-aiohttp` | 3.13.3 | The application's web framework | Apache 2.0 |
| `python3-numpy` | 2.3.5 | Turns IQ into audio | BSD 3-Clause |

**Recommended: Ubuntu Pro on the server,** free for personal use on up to 5 machines. Many security updates for `python3-aiohttp` come only with it. See [docs/DEPENDENCIES.md](docs/DEPENDENCIES.md).

apt adds the packages that these need in turn. Already part of Ubuntu and also used: `systemd` (runs the service, renews the certificate, keeps the clock right).

Included in the package, so nothing is loaded from other sites for them: the Leaflet 1.9.4 map library (BSD 2-Clause), the qrcode-generator 1.4.4 library (MIT) and the Chakra Petch font (SIL Open Font License).

Outside services: **Let's Encrypt** issues the certificate, and **OpenStreetMap** supplies the map images, which each viewer's browser loads directly.

### 2.3 Ports

**Connections the server receives.** Open these in the firewall of your hosting provider or router, and in ufw if you use it:

| Port | From | Used for |
|---|---|---|
| **443/TCP** | Anywhere | HTTPS: the website, **and** all reports and IQ uploads from the SDR receivers |
| **80/TCP** | Anywhere | Let's Encrypt's certificate checks, at installation and at each renewal. All other requests are redirected to port 443 |
| 22/TCP | Your own address, if possible | SSH, for administration |

No UDP port is needed. Port **8080/TCP** is the RINO application. It listens only on 127.0.0.1, so it cannot be reached from outside; do not open it.

**Connections the server makes:** the port of your mail provider (587, 465 or 2525/TCP), only if you turn on email; 443/TCP to Let's Encrypt, 80/TCP and 443/TCP to Ubuntu's update servers, 53/UDP and TCP for DNS, and 123/UDP for network time.

**Receiver sites** accept no connections from the internet, so nothing needs to be opened there. Each has a status page for its own local network, on 8443/TCP ([docs/INSTALL-CLIENT.md](docs/INSTALL-CLIENT.md), section 4). They connect out to the server on 443/TCP, and use 53 (DNS), 123/UDP (time) and 80/443 (Ubuntu updates).

**Viewers' browsers** connect to the server on 443/TCP, and to `tile.openstreetmap.org` on 443/TCP for map images.

### 2.4 Server size

Measured with 10 sites sending on both bands without a pause, and 20 people watching: 4% of one processor core and 88 MB of memory. Playing two 3-minute recordings at once raises that to about 320 MB for a moment. Disk space for IQ is what decides the size.

| | Minimum | Recommended | Long history |
|---|---|---|---|
| Processor | 1 core | 1 core | 2 cores |
| Memory | 1 GB | 2 GB | 4 GB |
| Disk | 25 GB | 50 GB | 80 GB |
| Set `max_gb` to | 12 | 25 (default) | 50 |
| Suits | Testing, up to about 5 sites | 6 to 10 sites | More sites, or weeks of IQ |

IQ needs about **5.8 MB per minute, for each site that hears the signal** (346 MB per hour). How long recordings are kept, if 8 sites hear everything:

| Traffic per day, both bands together | IQ per day | 12 GB | 35 GB | 60 GB |
|---|---|---|---|---|
| 30 minutes | 1.4 GB | 9 days | 25 days | 43 days |
| 2 hours | 5.5 GB | 2 days | 6 days | 11 days |

When the space is used up, the oldest recordings go to an archive of 5 GB, and are deleted there after 7 days: first those of the site that sends, if it has used up its own share (`site_max_gb`, half of `max_gb` unless you set it). Recordings marked as possible interference on the Signal Analysis page go last. Leave room for the archive on top of `max_gb`. What is known about each recording stays for good.

### 2.5 Receiver hardware

**These board figures are estimates.** RINO was measured on a 2.1 GHz Intel Xeon server core and scaled to each board; it has not yet run on a Raspberry Pi. Check your own board, without any SDR or settings, after installing:

```
sudo rino-receiver --benchmark
```

Measured on the Xeon core: 1, 2 and 3 RTL-SDRs use 3%, 6% and 8% of one core; one HackRF 9%; two RTL-SDRs with one HackRF 15%. Memory use is 46 to 56 MB, and stays the same however long a transmission lasts.

| Board | 1 RTL-SDR | 2 RTL-SDR | 3 RTL-SDR | HackRF |
|---|---|---|---|---|
| Raspberry Pi 3B or 3B+ (1 GB) | Yes | **Yes, expected** | Marginal: test it | No: use a PC |
| Raspberry Pi 4 or 400 (2 GB) | Yes | Yes | Yes | No: use a PC |
| Raspberry Pi 5 (2 GB) | Yes | Yes | Yes | No: use a PC |
| Small PC, Intel N100 or similar | Yes | Yes | Yes | Yes, with 2 RTL-SDR |

"RTL-SDR" includes the Nooelec NESDR series. **A HackRF, alone or with other SDRs, is not recommended on any Raspberry Pi:** it sends 10 times as many samples as an RTL-SDR. RINO does not forbid it.

| Receiver | Minimum | Recommended |
|---|---|---|
| Processor | 4 cores, 64-bit ARM Cortex-A53 at 1.2 GHz (Pi 3B) | Cortex-A72 at 1.5 GHz (Pi 4) or better |
| Memory | 1 GB | 2 GB |
| Storage | 16 GB card, with `local_max_gb = 4` | 32 GB high-endurance card, or an SSD |
| System | Ubuntu 26.04 or Raspberry Pi OS (Debian 13), 64-bit | The same or later, without a desktop: Ubuntu Server or Raspberry Pi OS Lite |
| Internet, upload | 1 Mbit/s | 3 Mbit/s or more |
| Power | The board's official supply | Also a powered USB hub for 3 SDRs |

**Practical points for a Raspberry Pi**

- Each dongle draws about 0.3 A. Two are within what a Pi 3 can supply with a good 2.5 A power supply; weak supplies cause dropped samples and disconnections. Check with `vcgencmd get_throttled` if that command is installed: it should show `0x0`.
- Use short USB extension cables. Two dongles side by side do not fit well, and they are quieter away from the board.
- Use wired Ethernet where you can, and a case with a heatsink, or a fan for warm places.
- A Pi has no clock battery. It needs internet time after each start; the installer turns that on.
- **Mobile data:** a site that hears 2 hours of traffic a day uploads about 0.7 GB a day, or 21 GB a month.

### 2.6 How to install

**One line on each computer.** It gets the newest release, asks for everything it needs, shows what it will do, and changes nothing before you confirm.

On the server, first:

```
curl -fsSL https://raw.githubusercontent.com/busysignal/RINO/main/install-server.sh | sudo bash
```

Then on each client (receiver), with its SDRs plugged in:

```
curl -fsSL https://raw.githubusercontent.com/busysignal/RINO/main/install-client.sh | sudo bash
```

For a client in a car, with a USB GPS: [docs/MOBILE.md](docs/MOBILE.md)

```
curl -fsSL https://raw.githubusercontent.com/busysignal/RINO/main/install-mobile.sh | sudo bash
```

To update any of them later: `sudo rino-update`, the server first. All commands: [docs/UPDATE.md](docs/UPDATE.md)

- Options are possible, but not needed. They go after `-s --`: `curl ... | sudo bash -s -- --yes`. All of them: [docs/INSTALL-SERVER.md](docs/INSTALL-SERVER.md) and [docs/INSTALL-CLIENT.md](docs/INSTALL-CLIENT.md).
- **To read it before you run it:** `curl -fsSLO https://raw.githubusercontent.com/busysignal/RINO/main/install-client.sh`, look at the file, then `sudo bash install-client.sh`.
- `curl` is missing? `sudo apt update && sudo apt install -y curl`
- Nothing has to be copied or unpacked. The installer puts everything in its place, and sets owners and permissions:

| Folder | Holds | Owner, and who can read it |
|---|---|---|
| `/opt/rino` | The program | root; everybody |
| `/etc/rino` | Settings, tokens | root; settings only for the service `rino` |
| `/var/lib/rino` | Server: database and recordings | `rino`; nobody else |
| `/var/lib/rino-receiver` | Receiver: recordings that wait, history of settings | `rino` |

## 3. Install the server

**A test network without a domain name?** Follow [docs/LAB.md](docs/LAB.md) instead of sections 3.1 to 3.4.


### 3.1 Point the FQDN at the server

1. Set up the server with Ubuntu 26.04 or later and note its public IPv4 address.
2. At your domain's DNS provider, add an **A record**: name `rino.example.org`, value the server's IPv4 address. Add an **AAAA record** only if you also want IPv6, with the server's own IPv6 address. A wrong AAAA record makes the certificate request fail.
3. In the firewall of your hosting provider or router, if there is one, allow inbound TCP 22, 80 and 443.
4. Wait until the name works. This must print your server's address:

   ```
   getent ahosts rino.example.org
   ```

### 3.2 Prepare the server

Log in, and bring it up to date:

```
ssh root@rino.example.org
sudo apt update && sudo apt upgrade -y
sudo apt install -y curl
sudo hostnamectl set-hostname rino.example.org
```

If you use Ubuntu's own firewall:

```
sudo ufw allow 22/tcp
sudo ufw allow 80/tcp
sudo ufw allow 443/tcp
sudo ufw enable
```

### 3.3 Install, with TLS for the FQDN

```
curl -fsSL https://raw.githubusercontent.com/busysignal/RINO/main/install-server.sh | sudo bash
```

Answer `2` for the internet, enter the domain name, and give the deployment a name, such as your club's callsign. The certificate comes from Let's Encrypt, free of charge. This accepts the [Let's Encrypt terms](https://letsencrypt.org/repository/).

The same without these questions, and with a contact address for Let's Encrypt:

```
curl -fsSL https://raw.githubusercontent.com/busysignal/RINO/main/install-server.sh | sudo bash -s -- rino.example.org you@example.org --name W2DQ
```

**With your own certificate** for that name, for example from your organization. Give the full chain and its private key:

```
curl -fsSL https://raw.githubusercontent.com/busysignal/RINO/main/install-server.sh | sudo bash -s -- rino.example.org --cert /etc/ssl/rino/fullchain.pem --key /etc/ssl/rino/privkey.pem
```

The script shows what it will do and asks before it changes anything. `--dry-run` only shows it, and `--yes` does not ask. These are the steps; it stops with an explanation if one fails:

1. Checks that the name is a complete FQDN and exists in DNS, or that your own certificate is for that name and has not expired.
2. Installs the packages listed in 2.2, and the RINO application.
3. Sets up nginx on port 80 and gets the certificate for the FQDN.
4. Sets up nginx on port 443 with that certificate, TLS 1.2 and 1.3 only, and sends all plain HTTP to HTTPS.
5. Refuses requests that use the IP address or any other name.

Let's Encrypt certificates last a limited time. Ubuntu's `certbot.timer` renews them by itself, and nginx loads each new one. **If you use your own certificate, you must renew it yourself:** replace the two files and run `sudo systemctl reload nginx`.

### 3.4 Check TLS

```
curl -I http://rino.example.org          # 301, with "Location: https://rino.example.org/"
curl -I https://rino.example.org         # 200, with no certificate error
sudo certbot certificates                # shows the name and the expiry date
sudo certbot renew --dry-run             # tests the renewal
sudo ss -tlnp                            # nginx on 80 and 443; python3 only on 127.0.0.1:8080
```

### 3.5 Add people and receivers

**First check the name of the deployment** (`name` under `[website]` in `/etc/rino/server.conf`, or `sudo rino-update server --name W2DQ`). It is shown as "RINO W2DQ", also in authenticator apps, which keep the name they were given.

Install an authenticator app on your phone, such as Google Authenticator, Microsoft Authenticator, Aegis or 1Password. Super Admins need one.

Add yourself as Super Admin. It asks for a password of at least 10 characters:

```
sudo rino-ctl user add alice --admin --email alice@example.org
```

Log in at `https://rino.example.org`, scan the QR code, enter the code, and save the recovery codes. Then click **Admin**, and add everybody else there. See section 6, "Users and access".

Then add the receivers. On the **Admin** page, **Add a receiver** makes one line for the operator, who runs it and confirms position and SDRs (section 4). The receiver then waits under **Clients that ask to join**. Click **Accept**, compare the code with the one that the operator sees, and check the position on the map. The line holds an invitation, which works once and for 7 days. **You never have to send a token to an operator.** Details: [docs/INSTALL-SERVER.md](docs/INSTALL-SERVER.md), section 3.

**Set up backups now:** see [docs/OPERATIONS.md](docs/OPERATIONS.md), section 3.

## 4. Install a receiver

Repeat this at every site.

### 4.1 Install the software

Plug in the SDRs, log in to the receiver, and run:

```
curl -fsSL https://raw.githubusercontent.com/busysignal/RINO/main/install-client.sh | sudo bash
```

**It asks for everything it needs:** lab or internet and the server's address, site ID, position, and what each SDR that it finds shall listen to. It writes their serial numbers into the settings, makes the token, and asks the server to let it join; a Super Admin accepts it on the Admin page. [docs/INSTALL-CLIENT.md](docs/INSTALL-CLIENT.md), section 3, explains each question. **You can then go on with section 4.4.** Sections 4.2 and 4.3 are for doing it by hand.

One effect to know: it blocks Ubuntu's TV driver, so an RTL-SDR dongle in this computer can no longer be used for watching TV.

For SDRs other than RTL-SDR, Nooelec and HackRF, add `-s -- --soapy` at the end of the line. If an SDR does not work afterwards, **restart the computer once**, so that Ubuntu's TV driver lets go of the dongles.

### 4.2 Identify each SDR, by hand

**RTL-SDR and Nooelec NESDR.** RINO works with any serial number, also the `00000001` that many dongles have from the factory. List them with `sudo rino-receiver --list-sdrs`. **Only if two of them have the same number,** give each its own; the installer can do that for you. By hand, plug in **one dongle at a time**. The numbers here are only examples:

```
sudo rtl_eeprom -s 70CM0001      # the dongle on the 70 cm antenna
```

Unplug it, plug in the next, and:

```
sudo rtl_eeprom -s 2M000001      # the dongle on the 2 m antenna
```

Unplug and reconnect them all, label them, and list them with `sudo rino-receiver --list-sdrs`. **Then enter the new numbers in the settings:** run `sudo rino-update client --setup`, or change `device =` in `receiver.conf` and restart with `sudo systemctl restart rino-receiver`.

**Any name works, but it must be short.** Maker, product and serial number share a memory of 32 characters in the dongle. With "Realtek RTL2838UHIDIR", 12 are left for the serial number. **A GUID has 36 characters and does not fit:** `rtl_eeprom` then says "string too long, truncated!", and the dongle keeps its old number. `--list-sdrs` shows how many characters fit. A short part of a GUID, such as `3F2504E0`, works.

**HackRF.** Run `hackrf_info` and copy the "Serial number". With a single HackRF, `device` can stay empty.

### 4.3 Enter the settings, by hand

```
sudo nano /etc/rino/receiver.conf
```

**First make a token, on this computer:** `openssl rand -hex 32`. It is this client's password at the server. Nobody else needs it, so do not send it to anybody.

Set at least these. The rest of the file can stay as it is. **After `device =`, enter the serial numbers of your own SDRs,** as `sudo rino-receiver --list-sdrs` shows them:

```
[site]
id = NORTH-01
name = Hilltop
latitude = 41 37.278 N
longitude = 72 40.827 W

[server]
url = https://rino.example.org
token = THE-TOKEN-THAT-YOU-JUST-MADE

[sdr1]
driver = rtlsdr
device = 00000001
frequency = 441.625

[sdr2]
driver = rtlsdr
device = 00000002
frequency = 144.610
```

**GPS position.** All of these mean the same place: `41.62130`, `41.62130 N`, `41 37.278 N`, `41 37 16.7 N`. Without a letter, west and south are negative: `-72.68045`.

**Using a HackRF** for a band, on a PC: change that section to

```
driver = hackrf
device =
lna_gain = 24
vga_gain = 30
amp = no
```

**Only one SDR?** Set `enabled = no` in the other sections.

### 4.4 Calibrate each SDR

An SDR's crystal may be several kHz off at 441 MHz, enough to miss a signal. This matters most for HackRF and for dongles without a TCXO. For each SDR:

```
sudo rino-receiver --calibrate sdr1
```

When asked, transmit on that frequency for about 5 seconds, from a radio nearby at low power. Follow your licence rules, and choose a quiet moment, because you will key the repeater. The command prints a line such as `ppm = 12.4`. Put it in that SDR's section. The result is only as accurate as the radio you use.

### 4.5 Check everything

```
sudo rino-receiver --check
```

It should show the position with a link to confirm it on a map, `radio OK` for each SDR, `Clock OK` and `Server OK`. It uses the service's own user, so it also proves that the service may use the radios. Open the link and make sure the marker is at your antenna.

### 4.6 Start it

```
sudo systemctl start rino-receiver
journalctl -fu rino-receiver
```

The client asks the server by itself to let it join, and waits until a Super Admin has accepted it. The code to compare is on its status page, and `sudo rino-receiver --join` shows it, too.

It also starts by itself whenever the PC starts. On the website, the site moves up among the online ones in the receiver list within 15 seconds, its dot there is filled, and it appears on the map with its circle.

## 5. Test

1. With the map open, key a radio on the repeater input, with the 162.2 Hz tone, for 5 seconds.
2. Each site that hears it shows a popup on the map, and its dot glows in the receiver list.
3. A few seconds after you stop, **Listen** and **IQ** appear when you open that line in the list.
4. Key the radio with another tone. Nothing should appear.

**Try it without any hardware:** on any Ubuntu PC, run

```
sudo apt install -y python3-numpy python3-aiohttp python3-requests openssl
sudo apt install -y git
git clone --depth 1 https://github.com/busysignal/RINO.git
bash RINO/demo/run-demo.sh
```

and open the address it prints. It runs a private server and five simulated receivers at the sample locations, with 70 cm and 2 m transmissions that overlap. It also prints the codes of the Super Admin and the Super User, so no phone is needed. Nothing is installed, and Ctrl+C removes it.

**Simulate one SDR on a real receiver:** set `driver = sim` for an SDR. It pretends to hear an 8-second transmission every 30 seconds. Optional extra settings: `sim_period`, `sim_length`, `sim_delay`, `sim_snr`, `sim_tone`.

## 6. Use the map

- **The map reports which sites heard a signal.** Every receiver has the same dot and the same circle, whatever it is doing. The circle only marks the receiver: it does not show range, signal strength or where a transmitter is.
- **A popup** means that site is hearing a signal. If it hears 2 m and 70 cm together, the popup lists both. It stays for 10 seconds after the signal ends. Opening an older transmission shows popups at the sites that heard it.
- **The receiver list** shows the name of each site with its ID below, and an orange dot: filled while the site is online, glowing while it receives, a ring while it is offline. Offline sites come last, with the time since when.
- **Offline sites are not on the map.** Tick **Offline ones on the map** to see them, with a gray dot. Your browser remembers the choice. An opened transmission always shows the sites that heard it. A site is offline after 2.5 minutes without a heartbeat; a Super Admin changes that on the Devices page.
- **The panel** gets wider or narrower when you drag its edge; a double-click brings back the normal width. The arrow at the edge of the map folds it away and brings it back, and so does dragging it nearly shut. Your browser remembers this, too.
- **Choose days and times** above the list of transmissions: today, yesterday, the last 7 or 30 days, or dates of your own, and with them a time of day, such as 22:00 to 06:00. The times are those of your own computer. **Show all** ends every filter. The map stays live whatever you choose.
- **Signal** is dB above that site's own noise.
- **Offset** is how far off frequency the transmitter was, as seen by that SDR. Compare readings from the same SDR only. A similar offset and tone on different days suggests, but does not prove, the same radio.
- **Click a transmission** to see which sites heard it, listen, download the IQ, add a note, or use **Flag as possible Interference**. Normal users send the same tone, so all repeater traffic is listed; flags mark the ones that matter and protect them from automatic deletion.
- **Back to live view** closes an opened transmission.
- **Glow:** a dot glows orange while its site receives, and light blue when you click it. The glow is the same for every site: it does not show how strong a signal is. It follows the idea of the bloom effect in ArcGIS, but RINO draws it itself, without Esri's software. Set its strength with `[map] bloom`; it is brightest with `style = dark`.
- **Click a dot** to see the site. Super Users can open the device from there, and Super Admins can change its settings.
- **Changes to receivers** lists every change of settings in the last 14 days, with its state.
- **"Uncertain"** in the list means that something about a transmission is in doubt. Click it to read what: a site that is not verified, an uncertain clock, lost samples, a recording that was cut short, or sites that heard it begin or end at different times.
- **Which reports belong together** is decided by time and frequency alone. Two stations that transmit together can look like one, so treat the list of sites as a good guess, not as proof.
- **Sites that heard nothing** are named only if they were certainly listening. The others are listed as "not known".

### Recordings of mobile receivers

Only Super Admins and Super Users see them: an orange diamond for each recording of a receiver in a car, where the signal was strongest. Open it, or the transmission in the list, to see the way during the recording. The map does not show where the car is. A white diamond: the place is uncertain, and the opened transmission says why. More: [docs/MOBILE.md](docs/MOBILE.md).

### The menu

Since 3.4.1 every page has the same menu at the top. It shows the pages that your account may open, and marks the one that is open. On small screens the button **Menu** opens it.

| | Super Admin | Super User | Read only | Shared password |
|---|---|---|---|---|
| Map, Server status, About | Yes | Yes | Yes | Yes |
| Account | Yes | Yes | Yes | No |
| Devices, Signal Analysis | Yes | Yes | No | No |
| Admin | Yes | No | No | No |

Visitors with the secret link to the map have no menu, and see only the map.

### On a phone

- **The map fills the screen.** The bar at the bottom says how many sites receive a signal now, and how many are online.
- **Tap the bar, or pull it up,** for the lists: Transmissions, Receivers, and Changes if there are any. It stops halfway, with the map above it, and at the top. Tap it again, or pull it down, to close it.
- **Tap a transmission** to listen to it or to flag it. The map moves so that you see all sites that heard it.
- **The boxes on the map are short.** Tap a dot to see everything about that site.
- **Menu** has the other pages and **Log out**. The small square beside the name of the server is light blue while the connection works, and orange when it is lost.
- **On its side,** the phone shows the lists beside the map.
- **Devices, Admin, Account and the status pages** fit phones, too. Each row of a table is an entry of its own there, with the name of the column before the value.

It is made for the present versions of Safari on iPhone and iPad, and of Chrome and Firefox on Android. It needs at least iOS 16.4.

### Estimated area of the transmitter (phase 2)

Click a transmission that has ended. If at least 3 sites heard it, the map shows in orange where the transmitter probably was:

- **Darker orange:** the most likely area, meant to hold the transmitter at least half of the time.
- **Lighter orange:** the wider area, meant to hold it about 9 times out of 10.

**Zoom to area** closes the popups and shows the whole area. The live view, and the circles and dots of the sites, stay as they are.

**How it works.** RINO compares how strongly each site heard the signal, and also uses the sites that were listening but heard nothing. It needs no extra hardware and no calibration. The transmitter's power is unknown, so all plausible powers are considered.

**How accurate it is.** Expect a search area, never an address. These are results from 1,600 simulated transmissions, with random terrain and uneven sites:

| Sites, and where the transmitter was | Typical darker area | Typical lighter area | It was inside: darker / lighter |
|---|---|---|---|
| 8 sites, transmitter within 7 miles | 19 sq mi | 112 sq mi | 76% / 98% |
| 8 sites, within 15 miles | 39 sq mi | 208 sq mi | 52% / 96% |
| 5 sites, within 7 miles | 35 sq mi | 211 sq mi | 76% / 98% |
| 5 sites, within 15 miles | 58 sq mi | 351 sq mi | 53% / 94% |

These are simulations. Real terrain can be harsher, so test it with transmissions whose position you know, and adjust `[location]` in `server.conf`: raise `spread_db` if areas are often wrong.

**To get smaller areas:** more sites, spread around the repeater and not in a line; similar antennas at similar heights; fixed gain (not `auto`) that does not overload; working SDRs at every site.

**What to keep in mind**

- An estimate is not proof of who transmitted. Use it to decide where to go listening with a directional antenna. Do not confront anyone or enter private property; pass your evidence to your club's repeater committee, the ARRL Volunteer Monitor program, or the FCC.
- Two stations transmitting at once, or one that is moving, give a wrong area.
- A fixed transmitter gives nearly the same readings, and the same error, each time. Many recordings from one place do not make the area more accurate.
- Only sites with an approved position, a good clock and a complete recording are used. The text under the map says which were left out and why.
- Water is not excluded: part of an area may lie over the bay or the Sound.
- Transmissions recorded before version 1.7 get an area too, but without the sites that heard nothing.

**Settings.** In `server.conf`, section `[location]`: `enabled`, `min_sites`, `distance_exponent`, `spread_db` and `reach_miles`. Each is explained there. The color is `search_area` under `[colors]`. Restart the server after a change.

### Users and access

There are three roles, a shared password, and a link that shows only the map:

| | Read only | Super User | Super Admin |
|---|---|---|---|
| See the map, listen, download IQ | Yes | Yes | Yes |
| Flag transmissions, write notes | No | Yes | Yes |
| Devices page: uptime, events, reports, alerts | No | Yes | Yes |
| Change frequencies and settings of receivers | No | No | Yes |
| Users, sites, access, log with network addresses | No | No | Yes |

**The shared password** gives read only access to anybody who has it, without a user name. A Super Admin makes it on the Admin page; it is shown only once. It ends after 30 days at the latest, and everybody who used it is then logged out. **Renew** makes a new one and ends the old one at once. On the main page, people click "I have a shared password without a user name". The log shows when and from which address it was used, but it cannot show by whom: for people who come regularly, make an account.

**The link to the map** is for people who shall see the map without any login. A Super Admin makes it on the Admin page, or with `sudo rino-ctl map-link new`. It looks like `https://YOUR-SERVER/#map=KEY`, and is shown only once. **You choose each time how long it works, and whether visitors see the names of the sites** or only "Site 1", "Site 2". It can also be ended or replaced at any time; all maps opened with it then close. A link from before 3.0 has no end, and the Health section reminds you of it. Such a visitor sees the sites that are online, which frequency each of them receives at the moment, and nothing else: no recordings, no list of transmissions, no signal strength, no notes, no other page. **The positions are rounded to about half a mile,** so that nobody finds the antenna's house with them. The Admin page lists every network address that opened the map, how often and when, and each opening is in the log (loading the page again within 10 minutes makes no new entry). Whoever gets the link can pass it on, so make a new one from time to time.

**Automatic logout.** People are logged out after 60 minutes without a click, key or touch, in all their tabs together. One minute before, the page asks whether they are still there. A Super Admin changes the time on the Admin page under **Access**: up to 1440 minutes, or 0 for never. An open map alone does not count as activity. For a screen that always shows the map, use the link to the map: it is never logged out by this.

**Clear the list.** On the Admin page, a Super Admin can take all finished transmissions out of the list, for everybody. Flagged ones stay unless you say otherwise. Nothing is deleted: the reports and recordings stay on the server as long as the settings say, and **Bring back what was cleared** shows them again.

**The Admin page** shows health, the log and the receivers, approves or quarantines sites, adds, disables and removes users, changes roles, email addresses and passwords, and removes a lost authenticator app. The last Super Admin cannot be removed, disabled or given another role. Every 15 minutes, a change there asks for your password and a new code.

**The Devices page** and changing receivers are described in [docs/DEVICES.md](docs/DEVICES.md).

![The Devices page](demo/demo-6-devices.png)

![Changing the settings of a receiver](demo/demo-7-change-settings.png)

![A confirmed change, shown beside the map](demo/demo-8-change-confirmed.png)

**The main page** shows "About this page" and the login box. Together with the About page, it is all that people without a login can see: no map, no sites, no frequencies, no signals, no recordings. After the login you go to the map, at `/map`. This cannot be turned off. Whoever asks for any other page or file without a login is sent back to the main page, and gets the same answer for pages that exist and for those that do not.

**The About page**, at `/about`, is the second page that needs no login. Its first sentence names your club, once you have run `sudo rino-update server --club "Example Radio Club"`. The rest is about RINO itself, and the same on every server. The footer of all pages leads to it.

Write your own text for "About this page" in `server.conf`, under `[website] about`, and restart the server. Everybody on the internet can read it, so do not put anything private in it.

**Authenticator app codes (MFA).** Super Admins and Super Users always need an app; read only users decide for themselves, unless you choose "Required for everyone" on the Admin page. Users set it up on their Account page: scan the QR code, enter the code shown, and save the 10 recovery codes. After that, each login asks for a code, and so do changes of the password, email address or recovery codes. Each code works once. **Important changes on the Admin page need a code once after each login,** also in a browser that is trusted for 30 days: users, receivers and tokens, map link, shared password, the rules for logging in, and the radio settings of receivers. Users who must have an app but do not yet are taken to the setup first. It needs a correct clock on the server and the phone.

**In lab mode** ([docs/LAB.md](docs/LAB.md)) nobody has to use an app, unless you install with `--with-app` or choose "Required for everyone". As soon as the server gets a domain name, the app is required again, also for people who are logged in.

**Several deployments, one phone:** each entry in the app carries the name of its deployment, such as "RINO W2DQ", and its own code.

**Lost phone:** use a recovery code, or ask a Super Admin to remove the authenticator app. If the only Super Admin is locked out, run this on the server: `sudo rino-ctl user mfa-reset NAME`.

### Password resets by email

This is off until you enter a mail account. RINO sends mail through a provider; it is not a mail server.

1. Get SMTP details (server, port, user name, password) from a mail provider.
2. Some hosting providers block outgoing mail on ports 25, 465 and 587 for new accounts. Ask their support to open them, or use a provider that also offers port 2525.
3. Edit `/etc/rino/server.conf`:

   ```
   [email]
   enabled = yes
   host = smtp.your-provider.example
   port = 587
   security = starttls
   username = your-user
   password = your-password
   from = RINO <rino@example.org>
   ```

   Check that `public_url` under `[access]` is the address of your website. The installer sets it.

4. Test it, then restart:

   ```
   sudo rino-ctl email-test you@example.org
   sudo systemctl restart rino-server
   ```

The login page then shows **Forgot your password?** The emailed link works once, for 30 minutes. An authenticator code is still needed afterwards. Super Admins can also add a user without a password: RINO emails them a link, valid for 48 hours, to choose their own. Users are told by email about changes to their password, address or authenticator app.

### Circles around the receivers

On the Admin page, under "Circles on the map", you can turn the circles on or off and set the radius, color, line thickness and fill. Open maps change as soon as you save. All receivers always get the same circle.

The starting values are in `server.conf`, section `[map]`: `circle_show`, `circle_miles`, `circle_color`, `circle_width` and `circle_fill`. What is chosen on the Admin page is used instead, until you click **Go back to the values in server.conf**.

### Colors and map style

All page colors are settings on the server. Edit `/etc/rino/server.conf`, restart the server, and reload the page:

```
sudo nano /etc/rino/server.conf
sudo systemctl restart rino-server
```

| `[colors]` setting | Original | Used for |
|---|---|---|
| `page` | `#0a3557` | Behind everything, and the login page |
| `panel` | `#0b4672` | Header, side panel, popups |
| `field` | `#083050` | Buttons, menus, boxes to type in, the opened transmission |
| `line` | `#3f8fc4` | Thin lines and borders |
| `accent` | `#f56a00` | Bright orange: name plate, main buttons, header line |
| `accent_text` | `#ff9a3d` | Orange text on blue |
| `text` | `#ffffff` | Text on blue |
| `on_accent` | `#ffffff` | Text on orange |
| `listening`, `receiving`, `offline` | `#7cc7f5`, `#ff7a00`, `#8fa6b5` | State squares on the Devices and status pages; `receiving` also marks live transmissions, `offline` also offline sites on the map. The dots in the receiver list have the color `accent` |
| `map_marker` | `#0b5fa5` | Dots and circles on the map, the same for every site |
| `search_area` | `#f56a00` | Estimated area of a transmitter |

A color is `#` and six hexadecimal digits. To return to an original color, leave the setting empty. If a color is mistyped, the server does not start, and `journalctl -u rino-server` names the setting. Keep enough contrast: white text needs a fairly dark blue behind it.

The map's own colors are those of the standard OpenStreetMap street map. `style = dark` under `[map]` darkens it.

## 7. IQ files

Recordings are in [SigMF](https://sigmf.org), an open format: 16-bit complex samples at 24 kHz, plus a text file with frequency, time and position. The **IQ** link downloads both in one `.sigmf` file, which is a plain tar archive (`tar xf FILE.sigmf`). Inspectrum and GNU Radio can read the data.

**GUID.** Since 2.5, the client gives each recording an identifier of its own, such as `0f8fad5b-d9cb-469f-a165-70867728950e`. It is in the text file (`rino:guid`), in the report and in the server's database, and never changes. If three sites hear one transmission, there are three recordings with three GUIDs. Recordings from before 2.5 have none. The GUIDs are used on the Signal Analysis page: [docs/ANALYSIS.md](docs/ANALYSIS.md).

**Length.** A recording ends after 5 minutes, about 29 MB, even if the signal goes on. The map still shows the signal, and its whole duration is reported. A Super Admin changes the limit for each client on the Devices page.

They are filed by site: `/var/lib/rino/iq/SITE-ID/DATE/` on the server. The file name holds the site ID, SDR, frequency and UTC time. If the internet is down, a receiver keeps recording and uploads when it returns.

## 8. Maintenance

| Task | Command |
|---|---|
| Users, without the website | `sudo rino-ctl user list`, `user add NAME --admin`, `user role NAME superadmin`, `superuser` or `readonly`, `user passwd NAME`, `user email NAME ADDRESS`, `user mfa-reset NAME`, `user disable NAME`, `user enable NAME`, `user remove NAME` |
| Settings made on the Admin page | `sudo rino-ctl settings list`, `settings reset` |
| Test email | `sudo rino-ctl email-test ADDRESS` |
| Sites | `sudo rino-ctl receiver list`, `receiver approve ID`, `receiver quarantine ID --reason TEXT`, `receiver remove ID` |
| Clients that ask to join | `sudo rino-ctl receiver waiting`, `receiver accept ID CODE` |
| Shut a site out for a while, and let it back in | `sudo rino-ctl receiver isolate ID --reason WHY`, `receiver release ID` |
| Invite a receiver | `sudo rino-ctl receiver invite ID --days 7` |
| Lock a site out for good | `sudo rino-ctl receiver revoke ID`. A new token: docs/OPERATIONS.md, section 5 |
| The log: who did what, from where | `sudo rino-ctl audit`, `audit --verify`, `audit --json` |
| Uptime, events and settings of receivers | `sudo rino-ctl device list`, `device events ID`, `device settings ID` |
| Shared password | `sudo rino-ctl shared-password new`, `status`, `end` |
| Link to the map without a login, and who opened it | `sudo rino-ctl map-link new --days 30 --no-names`, `status`, `end` |
| At a site: settings in use, their history, back to the file | `sudo rino-receiver --show-config`, `--remote-log`, `--remote-reset` |
| Check settings before a restart | `sudo rino-ctl check-config`, `sudo rino-receiver --check-config` |
| Back up, check and restore | `sudo rino-backup create`, `verify FILE`, `restore FILE`: see docs/OPERATIONS.md |
| Files for asking for help | `sudo rino-ctl support-bundle > FILE`, `sudo rino-receiver --support-bundle > FILE` |
| Update from GitHub | `sudo rino-update`; `--check` only looks |
| Restart after changing settings | `sudo systemctl restart rino-server` or `rino-receiver` |
| Logs | `journalctl -fu rino-server` or `rino-receiver`; for nginx, `/var/log/nginx/error.log` and `access.log` |
| Change nginx settings | Edit `/etc/nginx/sites-available/rino`, then `sudo nginx -t && sudo systemctl reload nginx` |
| Ask the installer's questions again, on a client | `sudo rino-update client --setup` |
| SDRs connected to a client | `sudo rino-receiver --list-sdrs` |
| Clients that ask to join, without the website | `sudo rino-ctl receiver waiting`, `receiver accept SITE CODE`, `receiver refuse SITE CODE` |
| State and release of the server | **Server status** in the menu of every page, or `https://YOUR-SERVER/status`; in a lab also without a login |
| State of a client, on its local network | `https://IP-OF-THE-CLIENT:8443` |
| Club named on the About page | `sudo rino-update server --club "Example Radio Club"`, or `club` under `[website]` in `server.conf` |
| Name of the deployment | `sudo rino-update server --name W2DQ`, or `name` under `[website]` in `server.conf` |
| Certificate status and renewal | `sudo certbot certificates`, `sudo certbot renew --dry-run` |
| Change the server's name | Point the new name at the server, run `sudo rino-update server NEW-FQDN`, then at every client `sudo rino-update client --server NEW-FQDN` |

**Back up** the server every night, encrypted and while it runs. Make a passphrase once, keep a copy of it elsewhere, and turn the timer on:

```
sudo sh -c 'umask 077; head -c 24 /dev/urandom | base64 > /etc/rino/backup.passphrase'
sudo cat /etc/rino/backup.passphrase
sudo systemctl enable --now rino-backup.timer
```

The backups are in `/var/backups/rino`. Copy them to another computer. Restoring is described in [docs/OPERATIONS.md](docs/OPERATIONS.md).

**Update** the server first, then each client: `sudo rino-update`. A version before 2.1.2 does not have that command yet: run the line of section 2.6 there once more. That also works for versions called Repeater Watch or Repeater Input Recon; the installers move its settings, users and recordings to RINO. The name and address stay. Settings, users and recordings are kept. The database is copied first, and if the new version does not start, the old one returns. `sudo rino-update server --rollback` or `client --rollback` goes back later. **Read the top of [CHANGELOG.md](CHANGELOG.md) first.** Update the server first; it also works with receivers that still run an earlier version. Update those too, because they then send a better average signal level. Versions before 1.5 used the Caddy web server: the installer replaces it with nginx, gets a new certificate, and switches Caddy off. If the certificate cannot be issued, it goes back to Caddy. **From 1.6 or earlier: all existing users become read only.** Make yourself Super Admin with `sudo rino-ctl user role NAME superadmin`. The circles are now set once for all sites, on the Admin page. A `circle_miles` line in an older `receiver.conf` is ignored.

**Uninstall:** `sudo systemctl disable --now rino-server` (or `-receiver`), and on the server `sudo rm /etc/nginx/sites-enabled/rino && sudo systemctl reload nginx`. Then delete `/opt/rino`, `/etc/rino`, `/var/lib/rino*`, `/usr/local/bin/rino-*`, `/etc/systemd/system/rino-*` and, on a receiver, `/etc/modprobe.d/rino-rtlsdr.conf`.

## 9. Troubleshooting

| Problem | What to do |
|---|---|
| `curl: (22) ... 404` | The address has a typing error. It must be exactly as in the guides. |
| The installer cannot get a certificate | The FQDN must point to this server (`getent ahosts NAME`), and port 80 must be open to everyone in your provider's firewall and ufw. Remove a wrong AAAA record. Then run `sudo rino-update server`. Details: `/var/log/letsencrypt/letsencrypt.log`. |
| The browser shows a certificate error or no answer | Use the exact FQDN, not the IP address (in lab mode: [docs/LAB.md](docs/LAB.md), section 5). Check the expiry date with `sudo certbot certificates`. |
| "502 Bad Gateway" | The application is not running: `sudo systemctl status rino-server`, then `journalctl -u rino-server`. |
| Nobody can flag or open the Admin page | There is no Super Admin: `sudo rino-ctl user role NAME superadmin`. |
| Authenticator codes are refused | Set the phone's time to automatic, and check the server with `timedatectl`. Each code works only once. |
| No email arrives | Run `sudo rino-ctl email-test ADDRESS`. A time-out usually means that the hosting provider blocks the port. Look in the spam folder, and use a sender address that your provider accepts. |
| `--check` says that recordings are too large for the server | Lower `max_seconds` in `receiver.conf`, or raise `max_upload_mb` in `server.conf` and run `sudo rino-update server`: it adjusts nginx. |
| A new site is "Not verified" | Approve its position on the Admin page. |
| "Clock FAILED", or "Time uncertain" | At the site: `sudo timedatectl set-ntp true`, and allow 123/UDP outward. With a GPS clock, set `clock = trusted` in `receiver.conf`. |
| Uploads are refused with "507" | The server's storage is full. See the Health section of the Admin page. |
| Files named `.rejected` at a site | The server refused them. See docs/OPERATIONS.md, section 2. |
| The service does not start after a change of the settings | `sudo rino-ctl check-config` or `sudo rino-receiver --check-config` names the line. |
| A recording folder on another disk is refused | Set `directory`, then run `sudo rino-update client`: it gives the service access. |
| "does not accept this site id and token" | The client is not accepted yet, or its token was revoked. The client's status page says which, and shows the code. If it was refused: `sudo rino-receiver --join` at the site. If it was revoked, or needs an invitation: a Super Admin makes one under **Add a receiver**, then `sudo rino-receiver --join --invite CODE`. Then a Super Admin accepts it. |
| "No supported devices found" | Check the USB cable and port, and restart the PC once after installing. |
| "no RTL-SDR with the serial number ... is connected" | The message names the dongles that are connected. Often the serial number was changed after the installation, or the new one was too long for the dongle: section 4.2. Run `sudo rino-update client --setup` and choose them, or enter the number after `device =` in `receiver.conf`. |
| "in use by another program" | Stop the service before `--check` or `--calibrate`: `sudo systemctl stop rino-receiver`. |
| Nothing is reported | Calibrate the SDR. Then set `report_without_tone = yes` for a while: if the signal appears, look at its tone. |
| Too many or false reports | Raise `squelch_db` to 10 or 12. |
| "The gain is too high" | Lower `gain`, or `lna_gain` and `vga_gain`. |
| "samples were dropped" | The PC or board is too slow, too hot or short of power. Run `sudo rino-receiver --benchmark`. Use RTL-SDR instead of HackRF, or a faster PC. |
| "clock is off by" on the map | Run `timedatectl` at the site and turn on network time. |
| An SDR drops off now and then | The receiver brings it back by itself, up to restarting the computer, and reports it: [docs/DEVICES.md](docs/DEVICES.md), section 7. Look at power supply and cable all the same. |
| An RTL-SDR Blog V4L (Lite) does not work | It needs the driver 2.0.3 or later. Ubuntu 26.04 and Raspberry Pi OS have 2.0.2, which knows the V4 but not the V4L. Use another dongle, or follow the V4L instructions at rtl-sdr.com: that driver then gets no updates from the system. |

## 10. Security

- All traffic uses TLS 1.2 or 1.3, with a certificate for the server's FQDN. nginx refuses other names and the bare IP address. Only in lab mode, for test networks, does it answer to IP addresses, with a certificate authority of its own that the receivers check. Receivers refuse a plain `http://` server and check the certificate.
- Each person has their own password, stored only as a salted scrypt hash. Ten wrong passwords for an account from one address, or 30 from everywhere, block further attempts for 15 minutes; the account's owner can still log in from an address used before. Eight wrong authenticator codes block that user's codes. The counts survive a restart.
- Session, reset and recovery secrets are stored only as hashes. A reset link points to the address in `server.conf`, works once, and ends all sessions of that user. The secret keys of authenticator apps, and the mail password, are stored readable for the server, so protect the server and its backups.
- Super Admins and Super Users need an authenticator app, and changes need a fresh check. Only lab mode, with a private IP address, can do without the app.
- A client asks to join with an invitation. One without can at most wait in a separate, short list, if you allow it, and can never take the place of a known receiver. An invitation works once, for one site ID, for 7 days unless you choose otherwise. It changes nothing until a Super Admin accepts the client, after comparing a code, which the server checks too. The server gets only a hash of the token. A token that was revoked, or whose site was removed, never works again, also not after restoring a backup.
- Releases can be signed, and are then checked before anything of them runs: [docs/SIGNING.md](docs/SIGNING.md). **In 3.4.1 there are no keys yet, so nothing is checked.**
- Changes are accepted only from the server's own pages. Receivers and addresses have limits, and a receiver that behaves can always get through. The Health section counts what was refused.
- The status page of a client has no login. It answers only private addresses, can only be read, and shows no token, position or recording.
- Logins, changes and network addresses are logged in a chain that shows any alteration: [docs/LOGGING.md](docs/LOGGING.md).
- Receivers fetch their settings over the connection they open themselves. No port is open at a site. Only the radio settings can be changed, never the software, the server address or the token. **Whoever takes over a Super Admin's account can still make sites deaf,** so keep these accounts few. The change would be in the log, beside the map, and at the site.
- Each site has its own token, and can only report as itself. A site cannot move itself on the map: a Super Admin approves positions.
- A finished report and its recording never change. The SHA-256 of each recording is stored.
- Without a login nothing can be seen but the main page and the About page. The pages, scripts and page names behind it are not served either. The only exception is the link to the map, if a Super Admin made one: it has its own small page, gets rounded positions, and hears of a change only that there was one. Its key is a random number of 192 bits after the `#`, which browsers never send by themselves, so it is in no log of a web server. Only its hash is stored.
- After 60 minutes without activity a session ends on the server, not only in the browser. Everyone who is logged in sees the exact receiver positions.
- The operator of the server can change everything. The records show what the system received; they are not sealed against its own administrators.

## 11. Limits

- Monitoring 2 m and 70 cm at the same time needs at least 2 SDRs. One SDR covers only one band: frequencies up to about 190 kHz apart with an RTL-SDR, or 1.9 MHz with a HackRF.
- It needs about 0.6 s of steady tone before it reports, so very short key-ups are missed.
- Jamming without the CTCSS tone is ignored unless `report_without_tone = yes`.
- Samples that are lost inside the USB driver of an RTL-SDR or HackRF cannot be seen, because their programs do not report them. Losses inside RINO are marked.
- After a power cut, up to about 30 seconds of the recording under way may be missing.
- Estimated areas are rough: see section 6. They need at least 3 sites that heard the signal.

## 12. Files

```
receiver/  install.sh, receiver.conf.example, mobile.conf.example, rino-receiver.service, rino-rescue.service
receiver/rino_receiver/
    config.py     reads and checks receiver.conf
    sources.py    RTL-SDR, HackRF, SoapySDR and simulated radios
    dsp.py        channel filter, FM demodulator, CTCSS measurement
    monitor.py    detects, records and reports signals; recovery after a power cut
    clock.py      is the computer's clock right?
    uplink.py     live reports, the upload queue, heartbeats
    status.py     the status page for the local network
    wizard.py     the installer's questions: finds SDRs, makes the token, joins the server
    remote.py     settings from the dashboard: trying, going back, history
    tools.py      position check, radio test, calibration, support bundle
server/    install.sh, server.conf.example, nginx-rino.conf.template, rino-server.service,
           rino-backup.service, rino-backup.timer
server/rino_server/
    app.py        receiver API, website, live updates
    checks.py     strict checks of what is received
    accounts.py   logins, roles, authenticator codes, email resets, settings
    enroll.py     clients that ask to join, tokens made on the website
    status.py     the server's status page
    menu.py       the menu at the top of every page
    devices.py    settings of receivers, uptime, reboots, reports
    maplink.py    the link that shows the map without a login
    db.py         database, trust, grouping into transmissions, the log
    storage.py    IQ files: limits, safe storing, recovery
    health.py     health and alerts
    backup.py     the rino-backup command
    support.py    support bundle
    audio.py      turns IQ into audio
    locate.py     estimated area of a transmitter
    joining.py    (receiver) its token, and asking to join
    conffile.py   keeps the settings file complete (settings.py runs it; the receiver has the same)
    ctl.py        the rino-ctl command
    static/       web pages, the Leaflet and QR code libraries, and the font
install-server.sh, install-client.sh   start here
rino-update.sh   installs and updates from GitHub; becomes the command rino-update
docs/      installing, GitHub, remote receivers, logging, operations, messages, dependencies, release checklist
demo/      run-demo.sh: the whole system with five simulated sites; screenshots
tests/     run with: pytest tests (see CONTRIBUTING.md)
tools/     bill of materials, building a release
```

Copyright 2026-2027 [Suffolk County Radio Club](https://www.SuffolkCountyRadioClub.org) ([SCRC.IO](https://scrc.io)). This code is under the MIT licence: other clubs may use and change it, as long as the copyright notice stays with it. The project is inspired by the work of [Louis Giudice, NY2H](https://www.qrz.com/db/NY2H), and other members of [LIMARC](https://limarc.org). It uses Python, NumPy, Requests, aiohttp, SQLite, GnuPG, curl, rtl-sdr, hackrf, SoapySDR, nginx, Certbot, Leaflet, qrcode-generator, the Chakra Petch font and OpenStreetMap, all open source.
