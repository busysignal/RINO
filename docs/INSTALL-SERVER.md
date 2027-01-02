# Install the server

One computer with Ubuntu 26.04 or later: the website with the map, and the place where all clients report. **The computers with SDRs are installed separately: [INSTALL-CLIENT.md](INSTALL-CLIENT.md).**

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
| `--release v3.4.1` | This release, not the newest |
| `--dry-run`, `--yes` | Only show what would be done; do not ask |
| `--rollback` | Go back to the version before the update |

## 3. After installing

```
sudo rino-ctl user add YOURNAME --admin        # your login, as Super Admin
```

Log in at the server's address. Then, for each receiver, open the **Admin** page:

1. **Add a receiver:** enter site ID, name and frequencies. Choose how many days the invitation works (7 unless you change it). Copy the line, and send it to the operator. The invitation works once and only for this site ID; you still compare a code before the receiver is let in.
2. The operator runs it and answers two or three questions: [INSTALL-CLIENT.md](INSTALL-CLIENT.md).
3. The receiver appears under **Clients that ask to join**. One that was installed without your line appears under **Clients without an invitation**: accept it only if you know who is installing it. If email is set up, all Super Admins with an email address are told.
4. **Accept:** compare the code with the one that the operator reads out, and check the position on the map. Drag the marker if it is wrong.

**No token is ever shown on the website or sent to anybody.** Each client makes its own, and the server gets only a hash. **New token** in the row of a receiver makes the client change it by itself, without a gap. **Revoke token** ends its token for good: to come back it needs a new invitation. **Isolate** shuts a receiver out at once and only until you end it: nothing that it sends is accepted, but its token and its recordings stay.

On the command line: `sudo rino-ctl receiver waiting`, `receiver accept SITE CODE`, `receiver invite SITE --days 7`, `receiver revoke SITE`, `receiver isolate SITE --reason WHY`, `receiver release SITE`. Only for scripts that set up many computers without anybody to accept them: `receiver add SITE` and `receiver new-token SITE` print a token for `--token`. Never send it by email or chat.

**Who may ask to join** is set on the Admin page, **Access**, or as `join` under `[receivers]` in `/etc/rino/server.conf`: `invited` (only with an invitation), `queue` (since 3.1: clients without one wait in a separate list), `open` (everybody, as before 3.0), or `no`. New installations begin with `queue`. An update keeps what you have, and treats `join = yes` from before 3.0 as `invited`. How long clients without an invitation wait (7 days), and how many (10, and 2 for each address), are the options `uninvited_wait_days`, `uninvited_waiting` and `uninvited_per_address`. Set up backups: [OPERATIONS.md](OPERATIONS.md), section 3.

## 4. The status page

**Server status** in the menu, or `https://YOUR-SERVER/status`, shows the release and build that runs, temperature, load, memory and disk, and for each client whether it is online, how many SDRs work, and its release. `/status.json` gives the same to other programs.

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
| Update | `sudo rino-update` ([UPDATE.md](UPDATE.md)), or the same `curl` line again. The name, address and settings stay |
| Give the deployment another name | `sudo rino-update server --name NEW`, or `name` under `[website]` in `/etc/rino/server.conf`, then `sudo systemctl restart rino-server` |
| New name in the authenticator apps too | An app never changes an entry by itself. Remove the app of a user (`sudo rino-ctl user mfa-reset NAME`); they set it up again at the next login |
