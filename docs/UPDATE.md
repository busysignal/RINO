# Update clients and server

For every computer with RINO: fixed clients, mobile clients, and the server. Settings, tokens, waiting recordings and logs stay.

## 1. In short

**First the server, then the clients.** On each computer, or over SSH:

```
sudo rino-update
```

It says which version is there and which is the newest, shows what it will do, and asks. A client then needs no new approval.

## 2. Update a client, step by step

| Step | Command | What you should see |
|---|---|---|
| 1. Is there something new? Changes nothing | `sudo rino-update --check` | "The client here is 3.2.0. The newest release is 3.4.1." |
| 2. Update | `sudo rino-update` | What will be done, and a question. Answer `y` |
| 3. New options? | The installer names them and asks whether to go through them | Enter leaves everything as it is |
| 4. Does it run? | `sudo rino-receiver --version` and `systemctl is-active rino-receiver` | The new version, and `active` |
| 5. Does the server see it? | On the website: **Server status** | The client is online, with the new release |

**While it updates,** the client does not listen for some seconds, and the packages of the system may take some minutes. A recording that is running then ends early, and is uploaded afterwards.

**A mobile client** is updated with the same command and stays a mobile one.

## 3. All commands

| To do this | Command |
|---|---|
| Update to the newest release | `sudo rino-update` |
| Only look | `sudo rino-update --check` |
| Update without questions | `sudo rino-update --yes` |
| Exactly this release | `sudo rino-update --release v3.4.1` |
| Only the client, where a server is installed, too | `sudo rino-update client` |
| See what would happen, without doing it | `sudo rino-update client --dry-run` |
| Answer the installer's questions again: SDRs, server, name | `sudo rino-update client --setup` |
| **Go back to the version before the update** | `sudo rino-update client --rollback` |
| Connect with GitHub again, when it cannot be reached | `sudo rino-update --setup` |
| Which version is here? | `sudo rino-receiver --version` |
| Log of the last update | `less /var/log/rino-install.log` |
| Watch the client work | `journalctl -fu rino-receiver` |

**Several clients from your own computer,** one after the other. Put in the names or addresses that you use for SSH:

```
for h in north.example.net south.example.net; do ssh -t "$h" sudo rino-update --yes; done
```

Try one client first. Do the others when it works.

**"rino-update: command not found"?** The client is from before 2.1.2. The installer updates it, too:

```
curl -fsSL https://raw.githubusercontent.com/busysignal/RINO/main/install-client.sh | sudo bash
```

## 4. Update the server

```
sudo rino-backup create      # if backups are set up: OPERATIONS.md, section 3
sudo rino-update
```

It copies the database first. The website is away for some seconds, and clients keep their recordings until the server is back. To go back: `sudo rino-update server --rollback`. More: [OPERATIONS.md](OPERATIONS.md), section 8.

## 5. Which versions work together?

- Clients from 2.5 on go on working with a newer server. What is new in a client needs the update there.
- A client can be newer than the server only for a short time: update the server first.
- **Before an update, read [CHANGELOG.md](../CHANGELOG.md)** from your version on.

**Since 3.4, every client restarts itself, and in the end its computer, when its only SDR is lost.** If a client comes from an earlier version and something else runs on that computer, read [DEVICES.md](DEVICES.md), section 7, first.

## 6. The system below RINO

Security updates of the system are separate from RINO:

```
sudo apt update && sudo apt upgrade
```

**Ubuntu 22.04 or 24.04?** No longer supported. RINO can still be updated there, with a warning. How to bring the computer up to date: [DEPENDENCIES.md](DEPENDENCIES.md).

## 7. When an update does not work

| What it says | Do this |
|---|---|
| "version N does not run, so M is running again" | Nothing is lost: the old version works. Look at `/var/log/rino-install.log` and ask for help: [OPERATIONS.md](OPERATIONS.md), section 6 |
| "GitHub cannot be reached" | Check the network, then run it again. With a key from before 2026-12-29: `sudo rino-update --setup` |
| "That is up to date" but a newer version exists | It was not published yet: https://github.com/busysignal/RINO/releases |
| The client is offline after the update | `journalctl -u rino-receiver -n 50`, then `sudo rino-receiver --check` with the service stopped: `sudo systemctl stop rino-receiver`, and start it again afterwards |
| An SDR is not found after the update | `sudo rino-receiver --list-sdrs`, then `sudo rino-update client --setup` |
