# Install the server

One computer with Ubuntu 24.04 or 26.04: the website with the map, and the place where all clients report. **The computers with SDRs are installed separately: [INSTALL-CLIENT.md](INSTALL-CLIENT.md).**

## 1. Before you begin

| | On the internet | In a lab |
|---|---|---|
| Address | A domain name whose A record points to this server | A fixed IP address |
| Open ports | 80/TCP and 443/TCP from everywhere | 80/TCP and 443/TCP from the clients' and viewers' networks |
| Authenticator app | Required for Super Admins and Super Users | Not required, unless you want it |

**Choose a name for this deployment:** your club, its callsign or a place, such as `W2DQ`. The website is then called "RINO W2DQ", and so is the entry in people's authenticator apps. Somebody who manages several deployments can tell them apart there. Set it before the first login: an app keeps the name it was given.

## 2. Install

Choose one way. Both do the same.

**A. From GitHub.** Copy the single file `rino-update.sh` from the package to this computer, and run it. The first time, it shows a key that you add to the repository, because that is private: [GITHUB.md](GITHUB.md), section 2.

```
sudo bash rino-update.sh --install server rino.example.org --name W2DQ     # on the internet
sudo bash rino-update.sh --install server --lab --name W2DQ                # in a lab, by IP address
```

It fetches the newest release and starts the installer. Later, `sudo rino-update` updates.

**B. From the zip file.** Copy `RINO_DATE_vX.Y.Z_Server.zip`, or the whole package, to the server, and unpack it there:

```
sudo apt update && sudo apt install -y unzip
sudo unzip -q -o ~/RINO_*_Server.zip -d /usr/local/src/RINO_server
cd /usr/local/src/RINO_server/rino
sudo bash install-server.sh rino.example.org --name W2DQ
```

| Option | |
|---|---|
| `NAME you@example.org` | Domain name, and a contact address for Let's Encrypt |
| `--cert FILE --key FILE` | Your own certificate instead of Let's Encrypt |
| `--lab [ADDRESS ...]` | Test network without a domain name: [LAB.md](LAB.md) |
| `--with-app`, `--without-app` | With `--lab`: whether an authenticator app is required. Without at first |
| `--name W2DQ` | Name of the deployment. Without it the installer asks |
| `--dry-run`, `--yes` | Only show what would be done; do not ask |
| `--rollback` | Go back to the version before the update |

## 3. After installing

```
sudo rino-ctl user add YOURNAME --admin        # your login, as Super Admin
```

Log in at the server's address. Then install each client: [INSTALL-CLIENT.md](INSTALL-CLIENT.md). It asks to join, and you accept it on the **Admin** page, under **Clients that ask to join**, after comparing the code.

**Tokens on the website.** A Super Admin can also make a token by hand on the Admin page: **Make a token for a new client**, or **New token** in the row of a known one. For a known client, the present token can go on working for 24 hours or 7 days, so that nothing is lost while you change it. A token is shown only once. On the command line: `sudo rino-ctl receiver waiting`, `receiver accept SITE CODE`, `receiver add SITE`, `receiver new-token SITE`.

To allow only tokens made by hand, set `join = no` under `[receivers]` in `/etc/rino/server.conf`. Set up backups: [OPERATIONS.md](OPERATIONS.md), section 3.

## 4. The status page

`https://YOUR-SERVER/status` shows the release and build that runs, temperature, load, memory and disk, and for each client whether it is online, how many SDRs work, and its release. `/status.json` gives the same to other programs.

![Status page of the server](../demo/demo-10-server-status.png)

| `status_page` under `[website]` in `/etc/rino/server.conf` | |
|---|---|
| `auto`, the default | With a domain name it needs a login. **In a lab** it opens without one, for private addresses only |
| `login` | Always needs a login |
| `local` | Private addresses never need one, also with a domain name. Not at a provider where other customers share your private network |

It shows no positions, addresses or names of users.

## 5. Later

| | |
|---|---|
| Update | `sudo rino-update` ([GITHUB.md](GITHUB.md)), or unpack the new zip file and run `sudo bash install-server.sh`. The name, address and settings stay |
| Give the deployment another name | `sudo bash install-server.sh --name NEW`, or `name` under `[website]` in `/etc/rino/server.conf`, then `sudo systemctl restart rino-server` |
| New name in the authenticator apps too | An app never changes an entry by itself. Remove the app of a user (`sudo rino-ctl user mfa-reset NAME`); they set it up again at the next login |
