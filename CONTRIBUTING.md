# Working on RINO

## Rules

1. One issue and one branch for each change. Put the issue's number in the commit and the pull request.
2. Every corrected fault gets a test that fails without the correction.
3. All checks must pass, and somebody other than the author reviews the change, before it is merged.
4. No unrelated clean-ups in the same change.
5. No secrets, real tokens or real receiver positions in code, tests, pictures or issues.
6. A change to the messages between receiver and server goes into [docs/API.md](docs/API.md). New fields are optional, so that older receivers keep working.
7. Changes to the database only add tables and columns: see [VERSIONING.md](VERSIONING.md).
8. Every change gets a new version and an entry in [CHANGELOG.md](CHANGELOG.md), also when it concerns only documents or checks.

## Run the checks

```
sudo apt install python3-numpy python3-aiohttp python3-requests python3-pytest gnupg openssl shellcheck
pip install ruff==0.16.9 shfmt-py==3.7.0.1
ruff format --check . && ruff check .
shfmt -i 4 -bn -ci -d *.sh server/install.sh receiver/install.sh demo/run-demo.sh tools/github.sh
npx prettier@3.10.3 --check "server/rino_server/static/*.js" server/rino_server/static/style.css
shellcheck -S warning *.sh server/install.sh receiver/install.sh demo/run-demo.sh tools/github.sh
python3 -m pytest tests
bash demo/run-demo.sh          # the whole system with five simulated sites
```

`.github/workflows/ci.yml` runs the same on GitHub, and also a real installation. Make its jobs required for the main branch.

## Style

[docs/STYLE.md](docs/STYLE.md) says how the code looks and how it is commented: a description for every function, and a comment for every step. These rules come on top:

- Python 3.13 (Raspberry Pi OS) for the receiver and 3.14 (Ubuntu 26.04) for the server. Only packages that Ubuntu ships: a new dependency needs a reason in the pull request, and a line in `tools/sbom.py`.
- Short functions, plain English, comments that say *why*.
- Nothing that waits for a disk or computes for long runs on the server's event loop. Use `self.read`, `self.write` or `self.media`.
- One `self.write(work)` is one transaction. Files are removed only after it has been committed.
- New rights go into `allowed()` in `accounts.py`, the only place that decides them. A test tries every address with every role.
- Whatever changes something calls `store.audit` in the same transaction: no change without its entry.
- `canonical()` and `digest()` in `devices.py` (server) and `remote.py` (receiver) must stay the same.
- Text for users says what happened and what to do.
- Visitors without a login get only the addresses listed in `OPEN` in `accounts.py`, and none of them may hold data. A test goes through every address.

## Exceptions

If a check has to be skipped, write the reason and an end date in the pull request, and have the maintainer approve it there.

## Making a release

Follow [docs/RELEASE-CHECKLIST.md](docs/RELEASE-CHECKLIST.md). `python3 tools/release.py FOLDER` builds the files.
