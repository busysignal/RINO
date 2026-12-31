#!/bin/bash
# Uploads this release to GitHub:  bash tools/github.sh [ACCOUNT/REPOSITORY]
#
# Run it in the unpacked whole package, for the first upload and for each new release. It takes over what is in the
# repository already, adds this version as one commit and its tag, shows what changes, and asks before it uploads.
# You must be logged in:  gh auth login -s workflow      See docs/GITHUB.md.
set -euo pipefail

# ---- 1. Which repository? ----
cd "$(dirname "$0")/.."

# Stops with a message.
# Arguments: the reason
# Outputs: the message, to STDERR
# Returns: never; ends with status 1
fail() {
    echo
    echo "STOPPED: $*" >&2
    exit 1
}
[ "$(id -u)" != 0 ] || [ -n "${RINO_URL:-}" ] || fail "please run it without sudo, in a folder of your own."
OLD=$(sed -n 's/.*RINO_REPO:-\([^}]*\)}.*/\1/p' rino-update.sh)
REPO=${1:-$OLD}
[[ "$REPO" =~ ^[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+$ ]] || fail "give the repository, such as: bash tools/github.sh W2DQ/rino"
URL=${RINO_URL:-https://github.com/$REPO.git}
command -v git >/dev/null || fail "git is missing: sudo apt install git"
git config user.name >/dev/null && git config user.email >/dev/null \
    || fail "git does not know you yet:
  git config --global user.name \"Your Name\"
  git config --global user.email you@example.org
Everybody who can see the repository sees that address. GitHub offers one that hides yours: Settings, Emails."

# ---- 2. Join this folder with the repository ----
VERSION=$(sed -n 's/^__version__ = "\(.*\)"/\1/p' server/rino_server/__init__.py)
BRANCH=$(git ls-remote --symref "$URL" HEAD 2>/dev/null | sed -n 's#^ref: refs/heads/\(.*\)\tHEAD$#\1#p') \
    || fail "cannot reach $URL. Are you logged in?  gh auth login -s workflow"
BRANCH=${BRANCH:-main}
if [ ! -e .git ]; then # its history, and its format: a repository can use SHA-1 or SHA-256
    PART=$(mktemp -d)
    git clone -q --no-checkout "$URL" "$PART/r" 2>/dev/null || fail "cannot read $URL."
    mv "$PART/r/.git" .git && rm -rf "$PART"
    git symbolic-ref HEAD "refs/heads/$BRANCH"
fi
git remote get-url origin >/dev/null 2>&1 || git remote add origin "$URL"
git remote set-url origin "$URL"
if git ls-remote --exit-code --heads origin "$BRANCH" >/dev/null; then # build on what is there
    git fetch -q --tags origin "$BRANCH"
    git reset -q --soft "origin/$BRANCH"
fi
if [ "$OLD" != "$REPO" ]; then
    grep -rlF --exclude-dir=.git "$OLD" . | while read -r f; do sed -i "s#$OLD#$REPO#g" "$f"; done
fi
# The package names the commit it was made from. On GitHub the build is the commit there, so that you can find it.
sed -i 's/^COMMIT, DATE = .*/COMMIT, DATE = "$Format:%h$", "$Format:%cs$"/' server/rino_server/build.py receiver/rino_receiver/build.py

# ---- 3. One commit and its tag ----
git add -A
git update-index --chmod=+x install-server.sh install-client.sh install-mobile.sh rino-update.sh server/install.sh receiver/install.sh demo/run-demo.sh tools/github.sh
# A last look: nothing secret may leave this computer.
BAD=$(git diff --cached --name-only --diff-filter=d | grep -E '(^|/)(server|receiver)\.conf$|\.(pem|key|db|gpg|passphrase)$|\.sigmf-' || true)
[ -z "$BAD" ] || fail "these files look private, so nothing was committed: $BAD"
if git rev-parse -q --verify "refs/tags/v$VERSION" >/dev/null; then
    git diff --cached --quiet "v$VERSION" || fail "v$VERSION is on GitHub already, and differs from this folder. A release never changes: give it a new version number."
    echo "v$VERSION is on GitHub already. Nothing to do."
    exit 0
fi
git diff --cached --quiet || git commit -q -m "RINO $VERSION"
git tag -a "v$VERSION" -m "RINO $VERSION"
echo

# ---- 4. Upload, after a question ----
echo "Ready to upload RINO $VERSION to $URL, branch $BRANCH:"
git show --stat --format= HEAD | tail -n 1
if [ -t 0 ]; then read -r -p "Upload now? [Y/n] " ANSWER; else ANSWER=${RINO_UPLOAD:-n}; fi
case "${ANSWER,,}" in
    "" | y | yes)
        git push -q --atomic -u origin "HEAD:$BRANCH" "v$VERSION" || fail "GitHub refused it. See the message above."
        echo "Uploaded. On each server and client:  sudo rino-update"
        ;;
    *) echo "Not uploaded. Later:  git push --atomic -u origin HEAD:$BRANCH v$VERSION" ;;
esac
