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

```
curl -fsSL https://raw.githubusercontent.com/busysignal/RINO/main/install-server.sh | sudo bash
```

It gets the newest release, and asks:

| Question | |
|---|---|
| **How will people reach this server?** | `1` in a lab, by IP address. `2` on the internet, by a domain name; it must exist in DNS already |
| **Name** of the deployment | Such as `W2DQ` |
| **Go on?** | After it has shown everything it will do |

**Options** answer in advance. They go after `-s --`:

```
curl -fsSL https://raw.githubusercontent.com/busysignal/RINO/main/install-server.sh | sudo bash -s -- rino.example.org --name W2DQ
curl -fsSL https://raw.githubusercontent.com/busysignal/RINO/main/install-server.sh | sudo bash -s -- --lab --name W2DQ
```

| Option | |
|---|---|
| `NAME you@example.org` | Domain name, and a contact address for Let's Encrypt |
| `--cert FILE --key FILE` | Your own certificate instead of Let's Encrypt |
| `--lab [ADDRESS ...]` | Test network without a domain name: [LAB.md](LAB.md) |
| `--with-app`, `--without-app` | With `--lab`: whether an authenticator app is required. Without at first |
| `--name W2DQ` | Name of the deployment. Without it the installer asks |
| `--club "Example Radio Club"` | Your club, named on the About page that everybody can read. A new installation asks |
| `--release v2.7.1` | This release, not the newest |
| `--dry-run`, `--yes` | Only show what would be done; do not ask |
| `--rollback` | Go back to the version before the update |

## 3. After installing

```
sudo rino-ctl user add YOURNAME --admin        # your login, as Super Admin
```

Log in at the server's address. Then install each client: [INSTALL-CLIENT.md](INSTALL-CLIENT.md). It asks to join, and you accept it on the **Admin** page, under **Clients that ask to join**, after comparing the code.

**No token has to be sent to an operator.** Each client makes its own, and the server gets only a hash of it. Tell the operator the server's address and a site ID, nothing more. On the command line: `sudo rino-ctl receiver waiting`, `receiver accept SITE CODE`.

**Only for special cases,** such as many computers that are set up by a script, a Super Admin can make a token by hand on the Admin page: **Make a token for a new client**, or **New token** in the row of a known one. For a known client, the present token can go on working for 24 hours or 7 days, so that nothing is lost while you change it. A token is shown only once. Never send it by email or chat. On the command line: `receiver add SITE`, `receiver new-token SITE`.

To refuse all requests to join, set `join = no` under `[receivers]` in `/etc/rino/server.conf`. Then every client needs a token made by hand, so better leave it on: a request changes nothing until you accept it. Set up backups: [OPERATIONS.md](OPERATIONS.md), section 3.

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

All options are in `/etc/rino/server.conf`, each with its explanation. An update adds new ones and keeps yours: [OPERATIONS.md](OPERATIONS.md), section 7.

| | |
|---|---|
| Update | `sudo rino-update` ([GITHUB.md](GITHUB.md)), or the same `curl` line again. The name, address and settings stay |
| Give the deployment another name | `sudo rino-update server --name NEW`, or `name` under `[website]` in `/etc/rino/server.conf`, then `sudo systemctl restart rino-server` |
| New name in the authenticator apps too | An app never changes an entry by itself. Remove the app of a user (`sudo rino-ctl user mfa-reset NAME`); they set it up again at the next login |
