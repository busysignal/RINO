# GitHub: releases, installing and updating

The source is https://github.com/busysignal/RINO. Servers and clients install and update from there.

The repository is public: no key and no GitHub account are needed. `sudo rino-update` updates every server and client.

## 1. Install

```
curl -fsSL https://raw.githubusercontent.com/busysignal/RINO/main/install-server.sh | sudo bash
curl -fsSL https://raw.githubusercontent.com/busysignal/RINO/main/install-client.sh | sudo bash
curl -fsSL https://raw.githubusercontent.com/busysignal/RINO/main/install-mobile.sh | sudo bash
```

The first line is for the server, the second for each client, the third for a client in a car ([MOBILE.md](MOBILE.md)). Step by step: [INSTALL-SERVER.md](INSTALL-SERVER.md) and [INSTALL-CLIENT.md](INSTALL-CLIENT.md).

## 2. Computers that still have a key

Before 2026-12-29 the repository was private, and each computer had a key to read it. Those computers go on working. To change one to the way without a key:

1. On the computer: `sudo rino-update --setup`
2. On GitHub, under **Settings, Deploy keys**: delete the key of that computer.

**Your own copy of RINO is private?** `rino-update.sh` can still make such a key: `sudo bash rino-update.sh server` (or `client`) shows it, and names the GitHub page where you add it. Leave **Allow write access** off. The key is in `/etc/rino/github_key`, readable only for root.

## 3. Update

```
sudo rino-update             # the newest release: shows what will happen, and asks
sudo rino-update --check     # only look
```

All commands, step by step: [UPDATE.md](UPDATE.md).

The settings files get all options of the new version, commented out; yours stay ([OPERATIONS.md](OPERATIONS.md), section 7). If server and client are on one computer, it updates both, the server first. **Update the server before the clients.** Settings, users, tokens and recordings stay. If the new version does not start, the old one returns.

| Option | |
|---|---|
| `--yes` | Do not ask |
| `--release v3.4.1` | Exactly this release |
| `client --setup` | Run the client's installer with an option. The same with `server`: `server --name W2DQ` |
| `--setup` | Connect again, without a key if the repository is public |

Several clients from one computer: `for h in north south; do ssh -t $h sudo rino-update; done`

## 4. Publish a new version

0. An option or its explanation changed: `python3 tools/confknown.py`, in a clone with all tags. The tests stop a release in which an option is missing from the settings files.
1. The change is on the branch `main`, with the new number in `server/rino_server/__init__.py`, `receiver/rino_receiver/__init__.py`, README.md and CHANGELOG.md. Claude can upload it there, or you do, with `git push`.
   Last of all: `python3 tools/manifest.py`. Once there are release keys, sign MANIFEST now: [SIGNING.md](SIGNING.md).
2. Wait until the checks under **Actions** are green.
3. Open https://github.com/busysignal/RINO/releases/new, enter the version as a new tag, such as `v3.4.1`, with **Target: main**, and click **Publish release**.

**Until step 3, no server or client takes the new version.** A published release never changes: a correction gets a new number. GitHub then adds the packages and their checksums to the release by itself. The date in their names is the date in New York.

## 5. Good to know

- **Whoever can publish a release decides what everybody installs next.** Signed releases ([SIGNING.md](SIGNING.md)) change that, as soon as there are keys. Turn on two-factor login for all with write access, and invite few.
- GitHub runs the checks in `.github/workflows` after each upload to a branch, not once more when you publish a release. The installation is tested in an Ubuntu system of its own, so other programs on GitHub's machine do not matter. In a public repository they cost nothing.
- Never upload settings, tokens, keys, databases or recordings. `.gitignore` keeps them out. If a secret was uploaded all the same, make a new one at once: the history keeps the old one.
