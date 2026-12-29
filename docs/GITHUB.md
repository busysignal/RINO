# GitHub: uploading RINO, and updating from there

The repository is https://github.com/busysignal/RINO. It is **private**: only people you invite, and computers you give a key, can read it. No zip files have to be copied to servers and clients any more: they update with `sudo rino-update`.

## 1. Upload a release

Do this on one computer of yours with Ubuntu, not on the servers and clients. The first time and for each new release it is the same.

**Once:** install the tools and log in. The login opens a page in the browser and asks for a code.

```
sudo apt update && sudo apt install -y git gh unzip
git config --global user.name "Your Name"
git config --global user.email you@example.org
gh auth login -h github.com -p https -w -s workflow
gh auth setup-git
```

**For each release:** unpack the **whole** package in your home folder, not the Server or Client zip, and run one command. It shows what it will do, and asks before it uploads.

```
unzip -q RINO_DATE_vX.Y.Z.zip -d RINO_vX.Y.Z
cd RINO_vX.Y.Z/rino
bash tools/github.sh
```

It adds the release as one commit to what is in the repository already, and as a tag such as `v2.1.2`. Servers and clients take the newest **tag**. A release that is on GitHub never changes: a correction needs a new number.

**If Claude uploads for you:** Claude can update the branch `main`, but not make tags. So you release each version yourself: open https://github.com/busysignal/RINO/releases/new, choose **Tag: Create new tag**, enter the version, such as `v2.1.2`, with **Target: main**, and click **Publish release**. Until then, no server or client takes it.

## 2. Connect a server or client, once

**With RINO 2.1.2 or later already on it:**

```
sudo rino-update --setup
```

**Without RINO, or with an earlier version:** copy the single file `rino-update.sh` to it, and run

```
sudo bash rino-update.sh --setup                                          # if RINO is there already
sudo bash rino-update.sh --install server rino.example.org --name W2DQ    # a new server
sudo bash rino-update.sh --install server --lab --name W2DQ               # a new server in a lab
sudo bash rino-update.sh --install client                                 # a new client: it asks for the rest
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
| `--release v2.1.2` | Exactly this release |
| `--setup` | Connect again, for example with a new key |

Several clients from one computer: `for h in north south; do ssh -t $h sudo rino-update; done`

## 4. Good to know

- **Whoever can push a tag decides what your servers install next.** Turn on two-factor login for everybody with write access, and invite few.
- GitHub runs the checks in `.github/workflows` after each upload, and makes a page with the packages for each tag. In a private repository this uses the free minutes of your account. To do without: **Settings, Actions, General, Disable actions**.
- Never upload settings, tokens, keys, databases or recordings. `.gitignore` keeps them out, and `tools/github.sh` looks once more. If a secret was uploaded all the same, make a new one at once: the history keeps the old one.
- **Making it public later:** nothing in the package is secret. It contains the five sample locations of the demo. Then no keys are needed, and one line installs from anywhere:

```
curl -fsSL https://raw.githubusercontent.com/busysignal/RINO/main/install-server.sh | sudo bash -s -- rino.example.org --name W2DQ
curl -fsSL https://raw.githubusercontent.com/busysignal/RINO/main/install-client.sh | sudo bash
```
