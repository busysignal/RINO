#!/bin/bash
# RINO - Repeater Input Network Observatory: installs or updates the CLIENT, the receiver.
# A client is a computer with SDRs at a site. The server has an installer of its own: install-server.sh
#
# This is how people install it:
#   curl -fsSL https://raw.githubusercontent.com/busysignal/RINO/main/install-client.sh | sudo bash
# It asks for everything it needs. Answers in advance go after "-s --":
#   curl -fsSL https://raw.githubusercontent.com/busysignal/RINO/main/install-client.sh | sudo bash -s -- --server rino.example.org
#
#   --release v2.3.0    this release instead of the newest one
# All other options go to receiver/install.sh, which explains them. To update:  sudo rino-update
#
# install-server.sh and install-client.sh are the same program for two purposes. Change both together.
set -euo pipefail

# Gets a release and runs the installer in it. It is called on the last line, so that half a download does
# nothing.
# Globals: RINO_REPO, RINO_URL (for tests)
# Arguments: those of the command line
main() {
    local ROLE=receiver
    local REPO=${RINO_REPO:-busysignal/RINO} HERE WANT="" ARGS=() URL TAG DEST PART

    # Stops with a message.
    # Arguments: the reason
    # Outputs: the message, to STDERR
    # Returns: never; ends with status 1
    fail() {
        echo
        echo "STOPPED: $*" >&2
        exit 1
    }
    [ "$(id -u)" = 0 ] || fail "please run it with sudo."
    while [ $# -gt 0 ]; do
        case "$1" in
            --release)
                WANT="${2:-}"
                [[ "$WANT" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]] || fail "--release needs a release such as v2.3.0."
                shift 2
                ;;
            *)
                ARGS+=("$1")
                shift
                ;;
        esac
    done

    # 1. This file is part of a package or a clone: use what lies beside it.
    HERE=$(dirname "${BASH_SOURCE[0]:-/dev/stdin}")
    if [ -z "$WANT" ] && [ -f "${BASH_SOURCE[0]:-}" ] && [ -f "$HERE/$ROLE/install.sh" ]; then
        exec bash "$HERE/$ROLE/install.sh" ${ARGS[@]+"${ARGS[@]}"}
    fi

    # 2. From the internet: get a release from GitHub into /usr/local/src, which only root can change.
    URL=${RINO_URL:-https://github.com/$REPO.git}
    case "$URL" in *YOUR-ACCOUNT/*) fail "this copy does not know its GitHub address yet. See docs/GITHUB.md." ;; esac
    if ! command -v git >/dev/null; then
        echo "== Installing git"
        apt-get update -q && apt-get install -y -q git ca-certificates
    fi
    export GIT_TERMINAL_PROMPT=0
    # The newest tag of the form vX.Y.Z, unless a release was named.
    TAG=$WANT
    if [ -z "$TAG" ]; then
        TAG=$(git ls-remote --tags --refs --sort=-v:refname "$URL" 'v*' \
            | sed -n 's#.*refs/tags/\(v[0-9]*\.[0-9]*\.[0-9]*\)$#\1#p' | awk 'NR == 1') \
            || fail "cannot read $URL. Is this computer connected to the internet, and is the repository public?"
        [ -n "$TAG" ] || fail "$URL has no release yet."
    fi
    # Into a folder of its own, by way of a temporary one: a broken download leaves nothing half done.
    DEST=/usr/local/src/RINO_$TAG
    if [ -d "$DEST/.git" ] && [ "$(git -C "$DEST" rev-parse HEAD)" = "$(git -C "$DEST" rev-parse "$TAG^{commit}" 2>/dev/null)" ] \
        && [ -z "$(git -C "$DEST" status --porcelain)" ]; then
        echo "== $TAG is already in $DEST"
    else
        [ ! -e "$DEST" ] || fail "$DEST exists and was changed. Move it away and try again."
        echo "== Getting RINO $TAG from $URL"
        umask 022
        PART=$(mktemp -d /usr/local/src/.rino.XXXXXX)
        git -c advice.detachedHead=false clone -q --depth 1 --branch "$TAG" "$URL" "$PART/rino" || {
            rm -rf "$PART"
            fail "cannot get $TAG from $URL."
        }
        mv "$PART/rino" "$DEST"
        rmdir "$PART"
    fi
    # With "curl | bash" the input is this script, so questions are asked at the terminal, if there is one.
    if [ ! -t 0 ] && { : </dev/tty; } 2>/dev/null; then
        exec bash "$DEST/$ROLE/install.sh" ${ARGS[@]+"${ARGS[@]}"} </dev/tty
    fi
    exec bash "$DEST/$ROLE/install.sh" ${ARGS[@]+"${ARGS[@]}"} </dev/null
}

main "$@"
