# Install a client

A client, also called a receiver, is a computer with 1 to 3 SDRs at a site: a PC or a Raspberry Pi with Ubuntu 22.04, 24.04 or 26.04. Repeat this at each site. **The server comes first, and is installed separately: [INSTALL-SERVER.md](INSTALL-SERVER.md).**

**In short:** the operator runs one line and answers the questions. The client makes its own token and registers at the server, where it **waits for approval.** A Super Admin compares a short code and clicks **Accept**. **Nobody sends a token to anybody.**

| | Operator, at the site | Super Admin, on the website |
|---|---|---|
| 1 | Gets the server's address, and agrees on a site ID | Tells the operator both. Neither is a secret |
| 2 | Runs the line in section 2, and answers the questions | |
| 3 | Reads out the code that the installer shows, such as `K7J5-XRBC` | Sees the client on the **Admin** page, under **Clients that ask to join** |
| 4 | Is done. The client connects by itself | Compares the code, looks at the position on the map, and clicks **Accept** |

## 1. Before you begin

- The **server** is installed and runs 2.1.0 or later. You know its address: a domain name on the internet, or an IP address in a lab.
- The **SDRs** are plugged in, each with its antenna. The installer finds RTL-SDR, Nooelec and HackRF by itself.
- You know the **position** of the antenna.
- A **Super Admin** can be reached, to compare the code and accept the client. That takes one click. It need not be at once: a request waits for 7 days.
- Nothing needs to be opened toward the client from the internet. It connects to the server on 443/TCP.

## 2. Install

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
| `--id`, `--name`, `--position`, `--token`, `--sim` | Answers in advance: see section 3 |
| `--soapy` | Also for Airspy, SDRplay and others |
| `--release v2.7.1` | This release, not the newest |
| `--dry-run`, `--yes`, `--rollback` | As on the server |

## 3. What the installer asks

It asks before it changes anything, checks each answer, and shows everything once more before you confirm.

| Question | |
|---|---|
| **Where is the server?** | `1` for a lab: only an IP address is accepted. `2` for the internet: only a domain name (FQDN) is accepted, and it must exist |
| **Site ID and name** | Short and unique, such as `NORTH-01`, and a name for the map |
| **Position** | Of the antenna: `40.94900` or `40 56.940 N` |
| **Which SDRs?** | It lists what it found, with serial numbers and USB ports. For each: use it or not, frequency, tone. It proposes 441.625 and 144.610 MHz with 162.2 Hz. Answer `?` to find out which dongle is which: unplug one, and it tells you |
| **Token** | Just press Enter: the client makes its token itself. You need none from anybody |
| **In a lab: the fingerprint** | Compare it with the one that the server's installer showed |

It then writes `/etc/rino/receiver.conf` with the serial numbers, the token and the server, starts the client, and **asks the server to let it join.** It shows a code such as `K7J5-XRBC`:

![Clients that ask to join](../demo/demo-11-join.png)

A Super Admin opens the **Admin** page, compares the code, and clicks **Accept**. The installer sees that and finishes. You can also press Ctrl+C: the client connects by itself as soon as it is accepted. A request waits for 7 days.

**Ask again.** If the server could not be reached: `sudo rino-receiver --join`. If the request was refused, or nobody answered it for 7 days, the same token is not listed a second time. Then make a new one: `sudo rino-update client --setup`, press Enter at each question, and answer `n` to "Keep the present token?".

**Accept only what you are installing yourself.** Anybody who reaches the server can send a request, but its code is then another one. The token itself is never sent or shown; the server gets only its hash.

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

**Change the answers later:** `sudo rino-update client --setup`. It proposes the present values, and what was measured for each SDR stays. The token stays too, if site ID and server are the same.

### Without questions

For scripts. All connected SDRs are used: serial numbers that begin with 70CM and 2M get their band, others the first free one.

```
curl -fsSL https://raw.githubusercontent.com/busysignal/RINO/main/install-client.sh | sudo bash -s -- --yes --server rino.example.org --id NORTH-01 --name "Hilltop" --position=40.949,-73.094
```

Then accept the client on the Admin page. `--sim` sets up pretend radios. Only for many computers that are set up by a script, without anybody to accept them: `--token TOKEN` uses a token that was made on the Admin page. It can then be read in the command line and its history.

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

`sudo rino-update` ([GITHUB.md](GITHUB.md)), or the same `curl` line again. Server, settings and recordings stay. New options are added to `receiver.conf`, commented out, and offered ([OPERATIONS.md](OPERATIONS.md), section 7). If other SDRs are connected, it offers to choose them. Clients from before 2.0.2 have the status page after the update; to refuse it, set `status_page = no` first.
