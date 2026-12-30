# GitHub: releases, installing and updating

The source is https://github.com/busysignal/RINO. Servers and clients install and update from there.

| The repository is | To install | Key needed |
|---|---|---|
| **Public** | One `curl` line: section 1 | No, and no GitHub account |
| **Private**, as now | `rino-update.sh` and a key: section 2 | Yes, one for each computer |

`sudo rino-update` updates in both cases.

## 1. Install from the public repository

```
curl -fsSL https://raw.githubusercontent.com/busysignal/RINO/main/install-server.sh | sudo bash
curl -fsSL https://raw.githubusercontent.com/busysignal/RINO/main/install-client.sh | sudo bash
```

The first line is for the server, the second for each client. Step by step: [INSTALL-SERVER.md](INSTALL-SERVER.md) and [INSTALL-CLIENT.md](INSTALL-CLIENT.md).

## 2. Connect a server or client, once

Only while the repository is private.

**With RINO 2.1.2 or later already on it:**

```
sudo rino-update --setup
```

**Without RINO, or with an earlier version:** copy the single file `rino-update.sh` to it, and run

```
sudo bash rino-update.sh --setup                                          # if RINO is there already
sudo bash rino-update.sh server                                           # a new server: it asks for the rest
sudo bash rino-update.sh client                                           # a new client: it asks for the rest
```

The first time, it makes a key for this computer and shows it. Open the page it names, **https://github.com/busysignal/RINO/settings/keys/new**, enter a title such as `NORTH-01`, paste the key, leave **Allow write access** off, and click **Add key**. Then press Enter.

- Each computer has a key of its own. It can only read, and only this repository.
- **A computer is lost or sold?** Delete its key under **Settings, Deploy keys**. The others are not affected.
- The key is in `/etc/rino/github_key`, readable only for root. No GitHub password or account is on the computer.
- It needs 22/TCP or 443/TCP outward to GitHub.

## 3. Update

```
sudo rino-update             # the newest release: shows what will happen, and asks
sudo rino-update --check     # only look
```

If server and client are on one computer, it updates both, the server first. **Update the server before the clients.** Settings, users, tokens and recordings stay. If the new version does not start, the old one returns.

| Option | |
|---|---|
| `--yes` | Do not ask |
| `--release v2.3.1` | Exactly this release |
| `client --setup` | Run the client's installer with an option. The same with `server`: `server --name W2DQ` |
| `--setup` | Connect again: with a new key, or without one after the repository became public |

Several clients from one computer: `for h in north south; do ssh -t $h sudo rino-update; done`

## 4. Publish a new version

1. The change is on the branch `main`, with the new number in `server/rino_server/__init__.py`, `receiver/rino_receiver/__init__.py`, README.md and CHANGELOG.md. Claude can upload it there, or you do, with `git push`.
2. Wait until the checks under **Actions** are green.
3. Open https://github.com/busysignal/RINO/releases/new, enter the version as a new tag, such as `v2.3.1`, with **Target: main**, and click **Publish release**.

**Until step 3, no server or client takes the new version.** A published release never changes: a correction gets a new number. GitHub then adds the packages and their checksums to the release by itself.

## 5. Make the repository public

1. Look through the files and the history: everything becomes visible, for good. There are no passwords, tokens or addresses of servers in it, but the five sample locations of the demo, and pictures of them.
2. The license is MIT: everybody may use, change and sell it.
3. Under **Settings, Advanced Security**, turn on private vulnerability reporting and secret scanning.
4. **Settings, General, Danger Zone, Change visibility.**
5. Try both `curl` lines on fresh computers. Then remove the notes about the private repository from the guides.

Computers that have a key go on working. `sudo rino-update --setup` changes them to the way without one; then delete their keys under **Settings, Deploy keys**.

## 6. Good to know

- **Whoever can publish a release decides what everybody installs next.** Turn on two-factor login for all with write access, and invite few.
- GitHub runs the checks in `.github/workflows` after each upload to a branch, not once more when you publish a release. The installation is tested in an Ubuntu system of its own, so other programs on GitHub's machine do not matter. In a private repository this uses the free minutes of your account.
- Never upload settings, tokens, keys, databases or recordings. `.gitignore` keeps them out. If a secret was uploaded all the same, make a new one at once: the history keeps the old one.
