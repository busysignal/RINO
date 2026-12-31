# Signed releases

Since 3.0 a server or receiver can check, before anything runs, that a release is exactly what the project has signed. Whoever takes over the GitHub account can then not install anything on the clients: the signature is made on another computer.

**State in 3.0.0: the check is built in, but there are no keys yet, so nothing is refused.** It starts with the first release that has your public keys in the file `release-keys`. Each computer keeps the keys of that release. From then on it takes only signed releases.

## 1. Make the two keys, once

On your Windows computer:

1. Download `tools/sign-release.ps1` from this repository into your Downloads folder.
2. Open PowerShell and run
   ```
   cd $HOME\Downloads
   powershell -ExecutionPolicy Bypass -File sign-release.ps1 -NewKeys
   ```
3. Choose a long passphrase for each key.
4. Copy the two lines that begin with `rino-release ssh-ed25519`. They are public. They go into the file `release-keys`, and into `RELEASE_KEYS` in `install-client.sh`, `install-mobile.sh`, `install-server.sh` and `rino-update.sh`. Whoever prepares the next release does that.
5. Move the file `rino-spare` to a USB stick and keep it in another place. If the first key is lost or stolen, the spare one signs the release that replaces both.

**Never send anybody a file without `.pub`, and never upload one.**

## 2. Sign a release

The release is on `main`, its checks are green, and `python3 tools/manifest.py` was the last change. Then:

1. `powershell -ExecutionPolicy Bypass -File sign-release.ps1 -Version 3.0.1`
2. Compare the checksum that it shows with the one in the change report, and type `yes`.
3. Upload `MANIFEST.sig` at https://github.com/busysignal/RINO/upload/main.
4. Publish the release as in [GITHUB.md](GITHUB.md), section 4.

No other file may change between 1 and 4. Otherwise the signature does not fit, and no computer takes the release.

## 3. What a computer checks

`rino-update` and the installers compare the signature with the keys, the version in the list with the tag, the list of files with the files that are there, and the SHA-256 of each. If anything differs, they stop and run nothing of it.

If you know why, and want it all the same: `sudo rino-update --unsigned "your reason"`. That is written to `/var/log/rino-unsigned.log` and the system log.

## 4. If a key is lost or stolen

Sign the next release with the spare key: `-Key rino-spare`. Put two new public keys into that release. Every computer that installs it then knows only the new ones.
