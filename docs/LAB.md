# Lab mode: testing without a domain name

For a test network where the server is reached only by its IP address, with receivers on the same network or on another VLAN. Everything works as in normal use: map, recordings, users, settings from the dashboard. Only the certificate differs, and nobody has to use an authenticator app.

**Do not use it on the internet.** For a server with a public address, use a domain name (README.md, section 3).

## 1. How it differs

| | Normal | Lab |
|---|---|---|
| Address | `https://rino.example.org` | `https://192.168.10.5`, IPv4 only |
| Certificate | Let's Encrypt, or your own | Made by the installer, with a certificate authority (CA) of its own |
| Encryption | TLS 1.2 or later | The same |
| Authenticator app | Required for Super Admins and Super Users | **Not required.** A password is enough. `--with-app` requires it |
| Receivers check the server | Yes | Yes, against the lab's CA |
| Browsers | No warning | A warning, until you add the CA (section 5) |
| Internet needed | Yes | Only to install Ubuntu's packages, for map images, and for time (section 6) |

## 2. The network

Give the server a **fixed address**: a static one, or a reservation in your router's DHCP. If receivers are on another VLAN, your router must let these through:

| From | To | Port | For |
|---|---|---|---|
| Receivers | Server | **443/TCP** | Reports and recordings |
| Receivers | Server | **80/TCP** | Fetching the CA, only while installing |
| Viewers | Server | **443/TCP** | The website |
| You | Server and receivers | 22/TCP | SSH |

Nothing has to be opened toward the receivers. A server with a network port, or a VLAN interface, in each network can be reached at each of its addresses.

If the server uses ufw: `sudo ufw allow 22/tcp && sudo ufw allow 80/tcp && sudo ufw allow 443/tcp`

## 3. The server

Copy the package to the server, and unpack it **there**, in `/usr/local/src`:

```
scp RINO_2026-12-29_v2.1.2.zip YOU@192.168.10.5:
ssh YOU@192.168.10.5
sudo apt update && sudo apt install -y unzip
sudo unzip -q -o RINO_2026-12-29_v2.1.2.zip -d /usr/local/src/RINO_2026-12-29_v2.1.2
cd /usr/local/src/RINO_2026-12-29_v2.1.2/rino/server
```

Then install. Choose one:

```
sudo bash install.sh --lab                              # all IPv4 addresses of this computer
sudo bash install.sh --lab 192.168.10.5 10.20.0.5       # only these; the first is used in links
```

Add `--name W2DQ` to give the deployment a name; otherwise the installer asks. From GitHub: `sudo bash rino-update.sh --install server --lab --name W2DQ` ([GITHUB.md](GITHUB.md)).

### Without an authenticator app

In lab mode, Super Admins and Super Users log in with their password alone. Changes to receivers and users still ask for the password again after 15 minutes. The Admin page reminds you of it, and the log notes it at each start.

| | |
|---|---|
| Require the app in the lab too | `sudo bash install.sh --lab --with-app` |
| No longer require it | `sudo bash install.sh --lab --without-app` |
| Somebody has set up an app already, and does not want it | They click **Turn off** on their Account page, or: `sudo rino-ctl user mfa-reset NAME` |

This works only with a **private** IP address (10.x, 172.16 to 172.31, 192.168.x, 100.64 to 100.127). With a public IP address, or a domain name, the server requires the app whatever the settings say. When you leave lab mode, everybody with rights must set it up before they can go on.

`--lab` without addresses keeps those of an existing lab. If the server's addresses have changed, name them.

At the end the installer shows the **fingerprint** of the lab's CA. Keep it for the next section. Running `sudo bash install.sh` again shows it again.

Make your login:

```
sudo rino-ctl user add YOURNAME --admin
```

## 4. Each receiver

Unpack the package in the same way, on the receiver. Use the server address that this receiver can reach:

```
cd /usr/local/src/RINO_2026-12-29_v2.1.2/rino/receiver
sudo bash install.sh
```

Answer `1` to "Where is the RINO server?" and enter its IP address. (`sudo bash install.sh --lab 192.168.10.5` skips that question.) It fetches the CA from the server and shows its fingerprint. **Compare it with the one on the server** and answer. It also asks for site ID, position and SDRs, makes the token, and asks to join. **Accept the client on the server's Admin page.** Each question is explained in [INSTALL-CLIENT.md](INSTALL-CLIENT.md), section 3.

Each client has a status page for the local network, `https://IP-OF-THE-CLIENT:8443`: see [INSTALL-CLIENT.md](INSTALL-CLIENT.md), section 4.

**Without an SDR:** type `sim` when the installer finds none. A pretend radio then pretends to hear an 8-second transmission every 30 seconds.

**Many receivers, or a script:** give the fingerprint instead of comparing it:

```
sudo bash install.sh --lab 192.168.10.5 --fingerprint AA:BB:CC:... --yes --id LAB-01 --position=40.949,-73.094
```

The server and a receiver can also run on one computer.

## 5. The browser's warning

Open `https://192.168.10.5`. The browser warns, because it does not know the lab's CA. You can click through the warning in the lab. To get rid of it, download `http://192.168.10.5/rino-lab-ca.crt`, compare its SHA-256 fingerprint, and add it to the browser or system as a trusted authority. This CA can only vouch for IP addresses, not for the names of websites. Remove it after the tests all the same.

## 6. A lab without internet

- **Packages:** connect each computer to the internet once for the installer. Afterwards it is not needed.
- **Map images** come from OpenStreetMap to the viewer's browser. Without internet the map stays empty, but sites, circles and popups are shown. If you have a map server of your own, set it with `tile_url` in `/etc/rino/server.conf`.
- **Time:** without internet time, sites are marked "clock is not synchronized", and their signals are not used for estimated areas. Point all computers at a time server in the lab, such as your router: set `NTP=192.168.10.1` in `/etc/systemd/timesyncd.conf` and run `sudo systemctl restart systemd-timesyncd`. A clock that is far off also makes the certificate look invalid.

## 7. Changes later

| | On the server | At each receiver |
|---|---|---|
| New version | `sudo bash install.sh`: stays in lab mode | `sudo bash install.sh` |
| The server got another address | `sudo bash install.sh --lab NEW-ADDRESS` | `sudo bash install.sh --lab NEW-ADDRESS`. The CA and its fingerprint stay the same |
| **From the lab to real use** | `sudo bash install.sh rino.example.org` | `sudo bash install.sh --server rino.example.org` |
| From real use to the lab | `sudo bash install.sh --lab` | `sudo bash install.sh --lab ADDRESS` |

Users, sites, recordings and settings are kept in each case. The receiver's earlier settings are in `/etc/rino/receiver.conf.before`. When you leave lab mode, the server deletes the lab's CA.

The certificate lasts 820 days. An installer run in its last 180 days renews it.

## 8. When something does not work

| What you see | What to do |
|---|---|
| "no RINO server in lab mode answers" | Test from the receiver: `curl -I http://192.168.10.5`. No answer: a firewall or the routing between the VLANs. "Empty reply": the server is not in lab mode |
| "the fingerprint is wrong" | Another server answers at this address, or it was set up anew after its CA was deleted. Look at the server's own output |
| `--check`: "certificate is not trusted" | Use exactly an address that the server was installed for. Otherwise run `--lab` again on the server with all its addresses, then at the receiver |
| "another website of nginx on this computer answers" | Lab mode needs a computer, or a virtual machine, without another website |

Files: `/etc/rino/lab/` on the server (`ca.key` is secret), `/etc/rino/server-ca.pem` at a receiver. They are not in RINO's backup. After restoring on a new computer, run the `--lab` commands again.
