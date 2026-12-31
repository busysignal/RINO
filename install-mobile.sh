#!/bin/bash
# RINO - Repeater Input Network Observatory: installs or updates a MOBILE CLIENT, a receiver in a car.
# It has SDRs and a USB GPS. Fixed clients and the server have installers of their own: install-client.sh and
# install-server.sh
#
# This is how people install it:
#   curl -fsSL https://raw.githubusercontent.com/busysignal/RINO/main/install-mobile.sh | sudo bash
# It asks for everything it needs. Answers in advance go after "-s --":
#   curl -fsSL https://raw.githubusercontent.com/busysignal/RINO/main/install-mobile.sh | sudo bash -s -- --server rino.example.org
#
#   --release v3.2.0    this release instead of the newest one
#   --unsigned "why"    also if its signature is missing or wrong. This is logged
# All other options go to receiver/install.sh, which explains them, with --mobile. To update:  sudo rino-update
#
# install-server.sh and install-client.sh are the same program for two purposes. Change both together.
set -euo pipefail

# 3.0: the keys that sign releases. The same as in the file release-keys.
RELEASE_KEYS=""

# Gets a release and runs the installer in it. It is called on the last line, so that half a download does
# nothing.
# Globals: RINO_REPO, RINO_URL (for tests)
# Arguments: those of the command line
main() {
    local ROLE=receiver
    local REPO=${RINO_REPO:-busysignal/RINO} HERE WANT="" UNSIGNED="" ARGS=() URL TAG DEST PART

    # Stops with a message.
    # Arguments: the reason
    # Outputs: the message, to STDERR
    # Returns: never; ends with status 1
    fail() {
        echo
        echo "STOPPED: $*" >&2
        exit 1
    }
    # 3.0: looks whether a release is what the project has signed, before anything of it runs. The same in
    # rino-update.sh, install-client.sh and install-server.sh; a test compares them.
    # Globals: RELEASE_KEYS, the keys that this program came with; UNSIGNED, the reason to go on all the same
    # Arguments: folder of the release, its tag
    # Outputs: what was found
    # Returns: 0 if it may be installed, else ends the program
    check_release() {
        local KEYS PROBLEM="" NAMES
        # The keys of the first installation count. Only a release that they accept can change them.
        KEYS=$(grep -hs '^rino-release ssh-' /etc/rino/release-keys || printf '%s\n' "$RELEASE_KEYS" | grep '^rino-release ssh-' || true)
        if [ -z "$KEYS" ]; then
            echo "Note: this release has no signature to check, because the project has no release keys yet."
            return 0
        fi
        command -v ssh-keygen >/dev/null || { apt-get update -q && apt-get install -y -q openssh-client; }
        NAMES=$(cd "$1" && find . -path ./.git -prune -o ! -type d -print | sed 's#^\./##' | grep -vx -e MANIFEST -e MANIFEST.sig | LC_ALL=C sort)
        if [ ! -f "$1/MANIFEST" ] || [ ! -f "$1/MANIFEST.sig" ]; then
            PROBLEM="it is not signed"
        elif ! ssh-keygen -Y verify -f <(printf '%s\n' "$KEYS") -I rino-release -n rino-release -s "$1/MANIFEST.sig" <"$1/MANIFEST" >/dev/null 2>&1; then
            PROBLEM="its signature is not from RINO's release keys"
        elif [ "$(head -n 1 "$1/MANIFEST")" != "RINO $2" ]; then
            PROBLEM="its signature is for $(head -n 1 "$1/MANIFEST")"
        elif [ "$NAMES" != "$(sed '1d; s/^[0-9a-f]*  //' "$1/MANIFEST" | LC_ALL=C sort)" ]; then
            PROBLEM="files were added or are missing"
        elif ! (cd "$1" && sed 1d MANIFEST | sha256sum -c --quiet --strict >/dev/null 2>&1); then
            PROBLEM="files were changed"
        fi
        if [ -z "$PROBLEM" ]; then
            echo "The signature of $2 is right, and so are all its files."
        elif [ -n "$UNSIGNED" ]; then
            echo "WARNING: $2 is installed although $PROBLEM. Reason given: $UNSIGNED"
            logger -t rino-update -p auth.warning "$2 installed by ${SUDO_USER:-root} although $PROBLEM. Reason: $UNSIGNED" || true
            printf '%s %s %s, by %s: %s\n' "$(date -Is)" "$2" "$PROBLEM" "${SUDO_USER:-root}" "$UNSIGNED" >>/var/log/rino-unsigned.log
        else
            fail "$2 is NOT installed: $PROBLEM. Nothing of it was run. Ask the project. If you know why, and still want it:  --unsigned \"your reason\""
        fi
    }

    [ "$(id -u)" = 0 ] || fail "please run it with sudo."
    while [ $# -gt 0 ]; do
        case "$1" in
            --release)
                WANT="${2:-}"
                [[ "$WANT" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]] || fail "--release needs a release such as v3.2.0."
                shift 2
                ;;
            --unsigned)
                UNSIGNED="${2:-}"
                [ -n "$UNSIGNED" ] || fail "--unsigned needs a reason, for the log."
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
        exec bash "$HERE/$ROLE/install.sh" --mobile ${ARGS[@]+"${ARGS[@]}"}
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
    check_release "$DEST" "$TAG"
    # With "curl | bash" the input is this script, so questions are asked at the terminal, if there is one.
    if { : </dev/tty; } 2>/dev/null; then
        exec bash "$DEST/$ROLE/install.sh" --mobile ${ARGS[@]+"${ARGS[@]}"} </dev/tty
    fi
    exec bash "$DEST/$ROLE/install.sh" --mobile ${ARGS[@]+"${ARGS[@]}"} </dev/null
}

main "$@"
