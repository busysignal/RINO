#!/bin/bash
# RINO - Repeater Input Network Observatory: installs and updates from GitHub, also from a private repository.
#
#   sudo rino-update                 update what is installed here to the newest release
#   sudo rino-update --check         only say whether there is a newer release
#   sudo rino-update --release v3.4.0     exactly this release
#   sudo rino-update --unsigned "why"      also if the signature is missing or wrong. This is logged
#   sudo rino-update --setup         connect this computer with GitHub (again)
#   sudo rino-update --yes           do not ask
#   sudo rino-update client --setup  give options to the installer of the client, or of the server: ask again,
#                                    another address, --rollback and so on
#
# On a new computer, without RINO on it, this one file is enough. What follows "server" or "client"
# goes to that installer:
#   sudo bash rino-update.sh server
#   sudo bash rino-update.sh client
#
# A private repository needs a login. This makes a key of its own for this computer. You add its public half to the
# repository as a deploy key: it can only read, and only this repository, and you can remove it at any time.
set -euo pipefail

# 3.0: the keys that sign releases. The same as in the file release-keys.
RELEASE_KEYS=""

# Everything, from the options to the installer. It is called on the last line, because updating replaces this
# file while it runs.
# Globals: RINO_REPO, RINO_URL (for tests)
# Arguments: those of the command line
main() {
    local REPO=${RINO_REPO:-busysignal/RINO} SRC=/usr/local/src/rino KEY=/etc/rino/github_key HOSTS=/etc/rino/github_known_hosts
    local SETUP="" CHECK="" YES="" WANT="" UNSIGNED="" ROLE="" ARGS=() URL="" U NEWEST TODO=() HAVE part WHY="" ASKED=""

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

    # ---- 0. Options, and the programs that this needs ----
    [ "$(id -u)" = 0 ] || fail "please run it with sudo."
    while [ $# -gt 0 ]; do
        case "$1" in
            --setup) SETUP=1 ;;
            --check) CHECK=1 ;;
            --yes) YES=1 ;;
            --release)
                WANT="${2:-}"
                [[ "$WANT" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]] || fail "--release needs a release such as v3.4.0."
                shift
                ;;
            --unsigned)
                UNSIGNED="${2:-}"
                [ -n "$UNSIGNED" ] || fail "--unsigned needs a reason, for the log."
                shift
                ;;
            --repository)
                REPO="${2:-}"
                [[ "$REPO" =~ ^[A-Za-z0-9-]+/[A-Za-z0-9._-]+$ ]] || fail "--repository needs ACCOUNT/NAME."
                shift
                ;;
            --install)
                ROLE="${2:-}"
                [[ "$ROLE" =~ ^(server|client)$ ]] || fail "--install needs server or client."
                shift 2
                ARGS=("$@")
                break
                ;;
            server | client)
                ROLE=$1
                shift
                ARGS=("$@")
                break
                ;;
            *) fail "unknown option $1" ;;
        esac
        shift
    done
    umask 022
    if ! command -v git >/dev/null || ! command -v ssh-keygen >/dev/null; then
        echo "== Installing git"
        apt-get update -q && apt-get install -y -q git openssh-client ca-certificates
    fi
    export GIT_TERMINAL_PROMPT=0
    # Only this key, and only the real GitHub: its server key is the one published at docs.github.com.
    local SSH="ssh -i $KEY -o IdentitiesOnly=yes -o UserKnownHostsFile=$HOSTS -o StrictHostKeyChecking=yes -o BatchMode=yes -o ConnectTimeout=10"

    # Tries to read a repository.
    # Globals: SSH; sets WHY
    # Arguments: its address
    # Returns: 0 if it can be read, else 1 with git's answer in WHY
    reach() { WHY=$(GIT_SSH_COMMAND=$SSH git ls-remote -q "$1" 2>&1 >/dev/null) || return 1; }

    # Puts git's last answer into plain words.
    # Globals: WHY, REPO
    # Outputs: the reason
    reason() {
        case "$WHY" in
            *"Host key verification failed"* | *"HOST IDENTIFICATION HAS CHANGED"*) echo "the server that answers is NOT GitHub. Something in this network is in between" ;;
            *"Permission denied"*) echo "GitHub does not accept the key of this computer. Check that the whole line was pasted and \"Add key\" clicked" ;;
            *"not found"*) echo "GitHub knows the key, but not for $REPO. Check that it was added to that repository" ;;
            *"resolve"* | *"timed out"* | *"unreachable"* | *"refused"*) echo "GitHub cannot be reached on port 22 or 443. Check the network and its firewall" ;;
            *) printf '%s\n' "${WHY##*$'\n'}" ;;
        esac
    }

    # ---- 1. Connect with the repository, once
    if [ -n "$SETUP" ] || [ ! -d "$SRC/.git" ]; then
        if [ -n "${RINO_URL:-}" ]; then
            URL=$RINO_URL
        elif reach "https://github.com/$REPO.git"; then
            URL=https://github.com/$REPO.git # public
        else
            # GitHub's own key, so that nobody in between can pose as GitHub.
            install -d -m 755 /etc/rino
            local K="ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl"
            printf 'github.com %s\n[ssh.github.com]:443 %s\n' "$K" "$K" >$HOSTS
            [ -e $KEY ] || ssh-keygen -q -t ed25519 -N "" -f $KEY -C "rino $(hostname -s)"
            while :; do
                for U in "ssh://git@github.com/$REPO.git" "ssh://git@ssh.github.com:443/$REPO.git"; do
                    if reach "$U"; then
                        URL=$U
                        break 2
                    fi
                    # What GitHub says counts, not that the other port is closed.
                    case "$WHY" in *"Permission denied"* | *"not found"* | *"verification failed"* | *"IDENTIFICATION"*) break ;; esac
                done
                [ -z "$ASKED" ] || {
                    echo
                    echo "Not connected yet: $(reason)."
                }
                ASKED=1
                cat <<EOF

https://github.com/$REPO is private, or does not exist. Give this computer the right to read it:

  1. Log in to GitHub in a browser, and open
         https://github.com/$REPO/settings/keys/new
  2. Title:  $(hostname -s)
  3. Key:    copy this whole line

$(cat $KEY.pub)

  4. Leave "Allow write access" OFF, and click "Add key".

EOF
                [ -t 0 ] || fail "after that, run this again."
                read -r -p "Press Enter when that is done (Ctrl+C to stop). " _
            done
            echo "Connected with $REPO."
        fi
        if [ -d "$SRC/.git" ]; then
            git -C $SRC remote set-url origin "$URL"
            git -C $SRC config core.sshCommand "$SSH"
        else
            [ ! -e $SRC ] || fail "$SRC exists, but did not come from GitHub. Move it away: sudo mv $SRC $SRC.old"
            echo "== Getting RINO from $URL"
            git clone -q --no-checkout -c core.sshCommand="$SSH" "$URL" $SRC || fail "cannot get $URL."
        fi
    fi

    # ---- 2. Which release?
    WHY=$(git -C $SRC fetch -q --tags origin 2>&1) || fail "$(reason). To connect again: sudo rino-update --setup"
    NEWEST=$(git -C $SRC tag -l 'v*' --sort=-v:refname | sed -n 's/^\(v[0-9]*\.[0-9]*\.[0-9]*\)$/\1/p' | awk 'NR == 1')
    [ -n "$NEWEST" ] || fail "the repository has no release yet, that is, no tag such as v3.4.0."
    [ -z "$WANT" ] || git -C $SRC rev-parse -q --verify "refs/tags/$WANT" >/dev/null || fail "there is no release $WANT. The newest is $NEWEST."

    # Finds out what is installed.
    # Arguments: folder of the program below /opt/rino
    # Outputs: its version, or nothing
    version() { sed -n 's/^__version__ = "\(.*\)"/\1/p' "/opt/rino/$1/__init__.py" 2>/dev/null || true; }
    for part in server client; do
        if [ $part = server ]; then HAVE=$(version server/rino_server); else HAVE=$(version receiver/rino_receiver); fi
        if [ -n "$ROLE" ]; then
            [ "$ROLE" != $part ] || TODO+=("$part")
        elif [ -n "$HAVE" ]; then
            if [ -n "$WANT" ]; then
                echo "The $part here is $HAVE. Chosen: ${WANT#v}"
                TODO+=("$part")
            elif [ "$(printf '%s\n' "$HAVE" "${NEWEST#v}" | sort -V | tail -n 1)" = "$HAVE" ]; then
                echo "The $part here is $HAVE. That is up to date: the newest release is ${NEWEST#v}."
            else
                echo "The $part here is $HAVE. The newest release is ${NEWEST#v}."
                TODO+=("$part")
            fi
        fi
    done
    # Nothing to do, or only asked.
    if [ ${#TODO[@]} = 0 ]; then
        [ -n "$(version server/rino_server)$(version receiver/rino_receiver)" ] \
            || echo "Nothing is installed here yet:  sudo rino-update server   or   sudo rino-update client"
        exit 0
    fi
    [ -z "$CHECK" ] || {
        echo "To update:  sudo rino-update"
        exit 0
    }

    # ---- 3. Get it, and let its own installer do the rest: it asks, copies the database, and goes back if it fails
    WANT=${WANT:-$NEWEST}
    git -C $SRC -c advice.detachedHead=false checkout -q -f "$WANT" || fail "cannot unpack $WANT."
    git -C $SRC clean -ffdxq
    check_release "$SRC" "$WANT"
    [ -z "$YES" ] || ARGS+=(--yes)
    for part in "${TODO[@]}"; do # the server first
        echo
        echo "== RINO ${WANT#v}: $part"
        bash "$SRC/install-$part.sh" ${ARGS[@]+"${ARGS[@]}"}
    done
}

main "$@"
