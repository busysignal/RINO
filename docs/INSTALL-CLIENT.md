# Install a client

A client, also called a receiver, is a computer with 1 to 3 SDRs at a site: a PC with Ubuntu 26.04 or later, or a Raspberry Pi with that or Raspberry Pi OS from Debian 13 on, all 64-bit (for a HackRF: a PC). Repeat this at each site. **The server comes first, and is installed separately: [INSTALL-SERVER.md](INSTALL-SERVER.md).**

**A receiver in a car, with a GPS, has an installer and a guide of its own: [MOBILE.md](MOBILE.md).**

**On one page, to send to an operator: [ADD-A-RECEIVER.md](ADD-A-RECEIVER.md).**

**In short:** the operator runs one line and answers the questions. The client makes its own token and registers at the server, where it **waits for approval.** A Super Admin compares a short code and clicks **Accept**. **Nobody sends a token to anybody.**

| | Super Admin, on the website | Operator, at the site |
|---|---|---|
| 1 | **Admin** page, **Add a receiver:** enters site ID, name and frequencies, and sends the line that appears to the operator. It holds an invitation, which works once and for 7 days | |
| 2 | | Runs the line, confirms position and SDRs. Two or three questions |
| 3 | Gets an email, if email is set up. Sees the client under **Clients that ask to join** | Reads out the code, such as `K7J5-XRBC`. It is in the installer and on the client's status page |
| 4 | Clicks **Accept**, compares the code, checks the position on the map and corrects it if needed | Is done. The client connects by itself |

**Use the line.** Without it a client has no invitation. What then happens is set on the Admin page, **Access**: on servers installed with 3.1 or later it waits under **Clients without an invitation** and can be accepted in the same way; on servers updated from an earlier version it is refused, unless you change that. A site ID that exists already always needs an invitation. The client asks again by itself every 10 minutes. It also makes sure that the installer is the right one: it names the release, and the installer runs only if its checksum fits.

## 1. Before you begin

- The **server** is installed and runs 3.0.0 or later. You know its address: a domain name on the internet, or an IP address in a lab.
- The **SDRs** are plugged in, each with its antenna. The installer finds RTL-SDR, Nooelec and HackRF by itself.
- You know the **position** of the antenna.
- A **Super Admin** can be reached, to compare the code and accept the client. That takes one click. It need not be at once: a request waits for 7 days.
- Nothing needs to be opened toward the client from the internet. It connects to the server on 443/TCP.

## 2. Install

**Paste the line from the Admin page.** If you have none yet:

```
curl -fsSL https://raw.githubusercontent.com/busysignal/RINO/main/install-client.sh | sudo bash
```

It gets the newest release, and asks for everything it needs: section 3.

**Options** answer in advance. They go after `-s --`:

```
curl -fsSL https://raw.githubusercontent.com/busysignal/RINO/main/install-client.sh | sudo bash -s -- --server rino.example.org
curl -fsSL https://raw.githubusercontent.com/busysignal/RINO/main/install-client.sh | sudo bash -s -- --lab 192.168.10.5
```

| Option | |
|---|---|
| `--server NAME` | The server's domain name |
| `--lab ADDRESS` | A server in lab mode. `--fingerprint AA:BB:...` replaces comparing by eye |
| `--setup` | Ask everything again |
| `--id`, `--name`, `--position`, `--sim` | Answers in advance: they are not asked again |
| `--channels 441.625:162.2,144.61:162.2` | What to listen to: one frequency and tone for each SDR |
| `--soapy` | Also for Airspy, SDRplay and others |
| `--release v3.4.1` | This release, not the newest |
| `--dry-run`, `--yes`, `--rollback` | As on the server |

## 3. What the installer asks

It asks before it changes anything, checks each answer, and shows everything once more before you confirm.

| Question | |
|---|---|
| **Where is the server?** | `1` for a lab: only an IP address is accepted. `2` for the internet: only a domain name (FQDN) is accepted, and it must exist |
| **Site ID and name** | Short and unique, such as `NORTH-01`, and a name for the map |
| **Position** | Of the antenna: `40.94900` or `40 56.940 N` |
| **Which SDRs?** | It lists what it found, with serial numbers and USB ports, and proposes a frequency and tone for each. Enter = yes, `n` = do not use it, `c` = change frequency or tone, `?` = find out which dongle is which: unplug one, and it tells you |
| **Mobile data?** | Whether the site is connected by LTE or 5G, and the daily limit |
| **In a lab: the fingerprint** | Compare it with the one that the server's installer showed |

Nothing is asked about a token: the client makes its own. It then writes `/etc/rino/receiver.conf` with the serial numbers, the token and the server, starts the client, and **asks the server to let it join.** It shows a code such as `K7J5-XRBC`:

![Clients that ask to join](../demo/demo-11-join.png)

A Super Admin opens the **Admin** page and clicks **Accept**. The page shows the code and a map: compare the code with the operator's, and drag the marker if the position is wrong. The installer sees that and finishes. You can also press Ctrl+C: the client connects by itself as soon as it is accepted. Until then, its status page (section 4) shows **Waiting for approval** and the code.

**If the server cannot be reached during the installation,** nothing has to be done: the client registers by itself as soon as it can. A request waits for 7 days, and the client then asks again.

**If the request was refused, or the token was revoked:** the client's status page says so. It then does not ask by itself. On the client: `sudo rino-receiver --join`. After a revoked token, or if the page says **Needs an invitation**, a Super Admin makes an invitation under **Add a receiver**, with the same site ID. Then `sudo rino-receiver --join --invite CODE`. The client makes a new token by itself.

**A corrected position** counts on the server. `receiver.conf` keeps what the operator entered, with a note above it. Correct it there when you are at the site.

**Accept only what you are installing yourself.** Somebody else who has the invitation could use it before the operator does, but the code is then another one. The token itself is never sent or shown; the server gets only its hash.

What was found and chosen is noted in `/var/log/rino-install.log`, without the token.

| Special case | |
|---|---|
| Serial numbers | **Every number works,** as it is. You never have to change it if each dongle has a different one |
| Two dongles with the same serial number, often `00000001` | The installer offers to write different numbers into them, one dongle at a time |
| More than 3 SDRs | RINO uses at most 3 |
| Airspy, SDRplay, LimeSDR | They are listed, but have to be set up by hand: README.md, section 1 |
| No SDR yet | Type `sim` for pretend radios, or `skip` and later run `sudo rino-update client --setup` |
| An SDR does not work after installing | Restart the computer once: Ubuntu's TV driver may still hold the dongle |

**Afterwards, calibrate each SDR:** README.md, section 4.4.

**Change the answers later:** `sudo rino-update client --setup`. It proposes the present values, and what was measured for each SDR stays. The token stays too, if site ID and server are the same. Otherwise the client makes a new one and waits to be accepted.

### Without questions

For scripts. All connected SDRs are used: serial numbers that begin with 70CM and 2M get their band, others the first free one.

```
curl -fsSL https://raw.githubusercontent.com/busysignal/RINO/main/install-client.sh | sudo bash -s -- --yes --server rino.example.org --id NORTH-01 --name "Hilltop" --position=40.949,-73.094 --invite K7QF-2MXA-LQ4T-WBCD
```

The invitation comes from **Add a receiver**, or from `sudo rino-ctl receiver invite NORTH-01`. Then accept the client on the Admin page. `--sim` sets up pretend radios. Only for many computers that are set up by a script, without anybody to accept them: `--token TOKEN` uses a token that was made on the server with `sudo rino-ctl receiver add SITE`. It can then be read in the command line and its history.

## 4. The status page

Each client shows its own state in a browser, **without a login, only on the local network:**

```
https://IP-OF-THE-CLIENT:8443
```

![Status page of a client](../demo/demo-9-client-status.png)

- **Release and build** that runs, at the top right
- **Connection:** server, last contact, recordings that wait
- **Temperature** of the processor, load, memory, disk, clock
- **SDRs:** how many are set up and how many work. For each: frequencies, tones, squelch, gain, correction, noise, and the last signal
- **Recovery** (since 3.4): how often the client restarted itself because an SDR was lost: [DEVICES.md](DEVICES.md), section 7
- Where the settings come from: `receiver.conf` or the dashboard

It loads itself again every 10 seconds. `https://IP-OF-THE-CLIENT:8443/status.json` gives the same to other programs.

**Your browser warns once,** because the client makes its own certificate. The traffic is encrypted all the same.

**Who can open it:** only visitors with a private address (10.x, 172.16 to 172.31, 192.168.x, and their IPv6 counterparts). Others are cut off without an answer. The page shows no token, no position and no recordings, and nothing can be changed there. **Everybody on that network can see which frequencies you monitor.** Limit it in `/etc/rino/receiver.conf` under `[site]`, then `sudo systemctl restart rino-receiver`:

| Setting | |
|---|---|
| `status_allow = local` | All private addresses. The default |
| `status_allow = 192.168.10.0/24` | Only this network, or several, with commas |
| `status_allow = 127.0.0.1/32` | Only on the client itself |
| `status_port = 8443` | Another port, from 1024 |
| `status_page = no` | No page |

If the client uses ufw: `sudo ufw allow from 192.168.10.0/24 to any port 8443 proto tcp`. Some mobile networks give clients a private address that other customers may reach. There, limit the page to your own network.

**No temperature?** Virtual machines have no sensor. Otherwise look at `/sys/class/thermal`. From 80 °C, the page and the server's alerts say that it is too hot.

## 5. Update

`sudo rino-update`, or the same `curl` line again. **Step by step, with all commands: [UPDATE.md](UPDATE.md).** Server, settings and recordings stay. New options are added to `receiver.conf`, commented out, and offered ([OPERATIONS.md](OPERATIONS.md), section 7). If other SDRs are connected, it offers to choose them. Clients from before 2.0.2 have the status page after the update; to refuse it, set `status_page = no` first.
