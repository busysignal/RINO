#!/bin/bash
# Installs or updates the RINO receiver on Ubuntu 26.04 or later, or Raspberry Pi OS (Debian 13 or later).
# People start it with one line, which gets the newest release and runs this file:
#   curl -fsSL https://raw.githubusercontent.com/busysignal/RINO/main/install-client.sh | sudo bash
# Options go after "-s --", or later:  sudo rino-update client OPTIONS.  Here they are, as this file takes them:
#
#   sudo bash install.sh                      install, asking for everything it needs; or update
#   sudo bash install.sh --setup              ask again: other SDRs, frequencies, server or name
#   sudo bash install.sh --soapy              the same, with SoapySDR for Airspy, SDRplay and others
#   sudo bash install.sh --lab 192.168.10.5   the same, for a server in lab mode at this IP address
#   sudo bash install.sh --server NAME        the same, for a server with a domain name: leaves lab mode
#   sudo bash install.sh --rollback           go back to the version before the update
#
#   Without questions, for scripts: all connected SDRs are used, the first for 441.625, the second for 144.610 MHz
#   sudo bash install.sh --yes --server rino.example.org --id NORTH-01 --position=40.949,-73.094
#       --name "Hilltop"   name on the map          --token TOKEN   instead of making one and asking to join
#       --channels 441.625:162.2,144.61:162.2   what to listen to: one frequency and tone for each SDR
#       --invite CODE      the invitation from a Super Admin, which the line of the website holds
#       --mobile           3.2: a client in a car, with a GPS. install-mobile.sh adds this by itself
#       --sim              pretend radios instead of SDRs
#
#   --fingerprint AA:BB:..   with --lab: the server's fingerprint, instead of comparing it by eye
#   --dry-run   only check this computer and show what would be done
#   --yes       do not ask for confirmation
set -euo pipefail

# -----------------------------------------------------------------------------
# 1. Names, folders and options
# -----------------------------------------------------------------------------

cd "$(dirname "$0")"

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
CONF=/etc/rino/receiver.conf
RELEASES=/opt/rino/releases
VERSION=$(sed -n 's/^__version__ = "\(.*\)"/\1/p' rino_receiver/__init__.py)
STAMP=$(date +%Y%m%dT%H%M%S)
SOAPY="" DRY="" YES="" ROLLBACK="" LAB="" SERVER="" PRINT=""
SETUP="" ID="" NAME="" POSITION="" MOBILE="" TOKEN="" INVITE="" CHANNELS="" SIM="" # 2.1: answers for the assistant, wizard.py
for f in rino_receiver/__init__.py receiver.conf.example mobile.conf.example rino-receiver.service; do
    [ -r "$f" ] || fail "$f is missing next to install.sh. Install with:  curl -fsSL https://raw.githubusercontent.com/busysignal/RINO/main/install-client.sh | sudo bash"
done
while [ $# -gt 0 ]; do
    case "$1" in
        --soapy) SOAPY=1 ;; --dry-run) DRY=1 ;; --yes) YES=1 ;; --rollback) ROLLBACK=1 ;;
        --lab)
            LAB="${2:-}"
            shift
            ;;
        --server)
            SERVER="${2:-}"
            shift
            ;;
        --fingerprint)
            PRINT="${2:-}"
            shift
            ;;
        --setup) SETUP=1 ;; --sim) SIM=1 ;; --mobile) MOBILE=1 ;;
        --id)
            ID="${2:-}"
            shift
            ;;
        --name)
            NAME="${2:-}"
            shift
            ;;
        --position)
            POSITION="${2:-}"
            shift
            ;;
        --position=*) POSITION="${1#*=}" ;;
        --invite) # 3.0: the invitation, from the line of the website
            INVITE="${2:-}"
            shift
            ;;
        --channels) # 2.8: what to listen to, from the line of the website: 441.625:162.2,144.61:162.2
            CHANNELS="${2:-}"
            shift
            ;;
        --token)
            TOKEN="${2:-}"
            shift
            ;;
        *) fail "unknown option $1" ;;
    esac
    shift || fail "a value is missing after the last option."
done

# 3.2: a mobile client stays one. It has another settings file to begin with.
if [ -z "$MOBILE" ] && [ -r $CONF ]; then
    IS=$(sed -n '/^\[gps\]/,/^\[/p' $CONF)
    if grep -Eqi '^enabled *= *(yes|on|true|1)' <<<"$IS"; then MOBILE=1; fi
fi
EXAMPLE=receiver.conf
[ -z "$MOBILE" ] || EXAMPLE=mobile.conf

# Checks an IPv4 address.
# Arguments: the address
# Returns: 0 if it is one
is_ipv4() {
    local part
    local -a parts
    [[ "$1" =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ ]] || return 1
    IFS=. read -r -a parts <<<"$1"
    for part in "${parts[@]}"; do [ "$((10#$part))" -le 255 ] || return 1; done
}

# Checks a full domain name.
# Arguments: the name
# Returns: 0 if it is one
is_fqdn() { [[ "$1" =~ ^([A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?\.)+[A-Za-z][A-Za-z0-9-]*[A-Za-z0-9]$ ]]; }
[ -z "$LAB" ] || is_ipv4 "$LAB" || fail "--lab needs the server's IPv4 address, such as 192.168.10.5."
[ -z "$SERVER" ] || is_fqdn "$SERVER" \
    || fail "--server needs the server's full domain name, such as rino.example.org. For an IP address use --lab."
[ -z "$LAB" ] || [ -z "$SERVER" ] || fail "use either --lab or --server."

# Looks for 6 seconds whether the service keeps running.
# Returns: 0 if it does, else 1
running() {
    for _ in 1 2 3 4 5 6; do
        sleep 1
        systemctl is-active -q rino-receiver || return 1
    done
}

# 2.7: an earlier version may refuse options that it does not know. Then the settings file comes back that it
# had until it was replaced. The present one is kept, too.
# Globals: CONF
# Arguments: the folder of the program that will run
fit_settings() {
    local old was
    (cd / && runuser -u rino -- env PYTHONPATH="$1" PYTHONDONTWRITEBYTECODE=1 /usr/bin/python3 -m rino_receiver --check-config >/dev/null 2>&1) && return
    old=$(sed -n 's/^__version__ = "\(.*\)"/\1/p' "$1/rino_receiver/__init__.py")
    was=$(find /etc/rino/old -name "receiver_${old}_*.conf" 2>/dev/null | sort | tail -n 1)
    [ -n "$was" ] || return 0
    cp -p $CONF "/etc/rino/old/receiver_replaced_$(date +%Y%m%d%H%M%S).conf"
    cp -p "$was" $CONF
    # 2.8: a token that was renewed since then must not be lost.
    TOKEN_LINE=$(grep -hm 1 '^token *=' "$(find /etc/rino/old -name 'receiver_replaced_*.conf' | sort | tail -n 1)") python3 - "$CONF" <<'EOF'
import os, re, sys
text, line = open(sys.argv[1]).read(), os.environ["TOKEN_LINE"]
if line:
    text = re.sub(r"(?m)^token *=.*$", lambda _: line, text, count=1)
    with open(sys.argv[1], "r+") as fh:
        fh.write(text)
        fh.truncate()
EOF
    echo "Version $old does not know all options of the present settings, so its own settings file is back: $was"
}

# Puts another version in place. The program only: settings and recordings stay as they are. receiver-last is
# what ran until this update, receiver-before is the last other version.
# Globals: RELEASES
# Arguments: last or before
# Returns: 1 if there is none
go_back() {
    local before
    before=$(readlink "$RELEASES/receiver-$1" 2>/dev/null) || true
    [ -n "$before" ] && [ -d "$before" ] || return 1
    ln -sfn "$before" /opt/rino/receiver.new && mv -T /opt/rino/receiver.new /opt/rino/receiver
    if [ -e "$before/rino-receiver.service" ]; then
        install -m 644 "$before/rino-receiver.service" /etc/systemd/system/rino-receiver.service
    fi
    fit_settings "$before"
    systemctl daemon-reload
    systemctl restart rino-receiver || true
}
# --rollback needs nothing else.
if [ -n "$ROLLBACK" ]; then
    NOW=$(readlink /opt/rino/receiver) || true
    go_back before || fail "there is no earlier version in $RELEASES to go back to."
    ln -sfn "$NOW" "$RELEASES/receiver-before"
    running || fail "the earlier version does not run. See: journalctl -u rino-receiver"
    echo "Now running: $(readlink /opt/rino/receiver). Recordings were not touched."
    exit 0
fi

OLD_VERSION=$(sed -n 's/^__version__ = "\(.*\)"/\1/p' /opt/rino/receiver/rino_receiver/__init__.py 2>/dev/null || true)
# 3.3: supported are Ubuntu 26.04 or later, and Raspberry Pi OS from Debian 13 on. A new installation elsewhere
# stops here, before anything is asked or changed. One that exists may still be updated, so that nobody is left
# without corrections.
OS="an unknown system" SUPPORTED="" ARCH=$(uname -m)
if [ -r /etc/os-release ]; then
    # shellcheck source=/dev/null
    OS=$(
        . /etc/os-release
        echo "$ID ${VERSION_ID:-}"
    )
fi
case "$OS" in
    "ubuntu 2"[6-9].* | "ubuntu "[3-9][0-9].*) SUPPORTED=1 ;;
    # Raspberry Pi OS calls itself Debian. Its images have the file rpi-issue.
    "debian 1"[3-9]*) [ ! -e /etc/rpi-issue ] || SUPPORTED=1 ;;
esac
case "$ARCH" in x86_64 | aarch64) ;; *) SUPPORTED="" ;; esac
if [ -z "$SUPPORTED" ]; then
    WHY="this computer has $OS ($ARCH). RINO supports 64-bit Ubuntu 26.04 or later, and 64-bit Raspberry Pi OS (Debian 13 or later)."
    [ -n "$OLD_VERSION" ] || [ -n "$DRY" ] || fail "$WHY"
    echo "WARNING: $WHY"
    echo "This is no longer tested. Bring the system up to date soon: a later version of RINO may refuse it."
fi

# -----------------------------------------------------------------------------
# 2. The assistant (2.1)
# -----------------------------------------------------------------------------

# It runs before anything is installed, and only if the settings are not complete yet.
command -v python3 >/dev/null || fail "python3 is missing. Install it first: sudo apt install python3"

# Runs the assistant, wizard.py.
# Arguments: ready, match, ask or join, with its options
# Returns: the status of the assistant
wizard() { PYTHONPATH="$PWD" PYTHONDONTWRITEBYTECODE=1 python3 -m rino_receiver.wizard "$@"; }
READY="" ASK="" DRAFT="" NO_SDR=""
if [ -e /etc/repeater-input-recon/receiver.conf ] || [ -e /etc/repeater-watch/receiver.conf ] || wizard ready $CONF; then READY=1; fi
if [ -n "$SETUP$ID" ] || { [ -z "$READY$YES$DRY" ] && [ -t 0 ]; }; then ASK=1; fi
# 2.1.1: settings that name other SDRs than those connected, such as the examples of earlier versions.
OTHER=""
if [ -n "$READY" ] && [ -z "$ASK" ] && [ -e $CONF ]; then
    OTHER=$(wizard match $CONF --sys "${RINO_SYS:-/sys}") || true
    if [ -n "$OTHER" ]; then
        echo
        echo "$OTHER"
        if [ -z "$YES$DRY" ] && [ -t 0 ]; then
            read -r -p "Choose the SDRs now? The other settings stay as they are, if you press Enter at each. [Y/n] " ANSWER
            case "${ANSWER,,}" in "" | y | yes) ASK=1 OTHER="" ;; esac
        fi
    fi
fi
[ -z "$ASK" ] || [ -n "$YES" ] || [ -t 0 ] || fail "nobody can answer here. Add --yes with --id, --position and the server."
# Where is the server?
if [ -n "$ASK" ] && [ -z "$YES$LAB$SERVER" ]; then
    echo
    echo "RINO $VERSION: setting up this client. Nothing is changed before you confirm at the end."
    NOW=$(sed -n '/^\[server\]/,/^\[/s/^url *= *\(https[^ ]*\).*/\1/p' $CONF 2>/dev/null | head -n 1 || true)
    KEEP=""
    if [ -n "$READY" ] && [ -n "$NOW" ]; then
        read -r -p "This client reports to $NOW. Keep that? [Y/n] " ANSWER
        case "${ANSWER,,}" in "" | y | yes) KEEP=1 ;; esac
    fi
    if [ -z "$KEEP" ]; then
        echo
        echo "Where is the RINO server?"
        echo "  1  In a lab or test network. You reach it by its IP address"
        echo "  2  On the internet. You reach it by its domain name (FQDN)"
        while read -r -p "1 or 2: " ANSWER; do
            case "$ANSWER" in 1 | 2) break ;; *) echo "  Please enter 1 or 2." ;; esac
        done
        if [ "$ANSWER" = 1 ]; then
            while read -r -p "IP address of the server, such as 192.168.10.5: " LAB; do
                is_ipv4 "$LAB" && break
                echo "  That is not an IPv4 address. In a lab, only an IP address works."
            done
        else
            while read -r -p "Domain name of the server, such as rino.example.org: " SERVER; do
                SERVER=${SERVER#https://} SERVER=${SERVER%%/*} SERVER=${SERVER,,}
                if ! is_fqdn "$SERVER"; then
                    echo "  That is not a full domain name. On the internet, an IP address does not work."
                elif ! getent ahosts "$SERVER" >/dev/null; then
                    echo "  $SERVER is not known in DNS. Check the spelling, and the connection of this computer."
                else
                    break
                fi
            done
        fi
        [ -n "$LAB$SERVER" ] || fail "nobody can answer here."
    fi
fi

# -----------------------------------------------------------------------------
# 3. Lab mode, and the questions
# -----------------------------------------------------------------------------

# In lab mode, the server's own certificate authority is fetched, and a person compares its
# fingerprint with the one on the server. Without that, somebody in between could pose as the server.
CA_FILE=/etc/rino/server-ca.pem NEW_CA="" NOTES=""
trap 'rm -f "$NEW_CA" "$DRAFT" "$NOTES"' EXIT
if [ -n "$LAB" ]; then
    NEW_CA=$(mktemp)
    FOUND=$(
        python3 - "$LAB" "$NEW_CA" <<'EOF'
import hashlib, ssl, sys, urllib.request
try:
    get = urllib.request.build_opener(urllib.request.ProxyHandler({}))      # the lab is never behind a proxy
    pem = get.open(f"http://{sys.argv[1]}/rino-lab-ca.crt", timeout=10).read(20000).decode("ascii")
    der = ssl.PEM_cert_to_DER_cert(pem)
    open(sys.argv[2], "w").write(ssl.DER_cert_to_PEM_cert(der))
    print(hashlib.sha256(der).hexdigest().upper())
except Exception as e:
    print(e, file=sys.stderr)
    sys.exit(1)
EOF
    ) || fail "no RINO server in lab mode answers at http://$LAB. Is it installed with --lab, and is TCP port 80 open from this network to it?"
    SHOWN=$(sed 's/../&:/g; s/:$//' <<<"$FOUND")
    if [ -n "$PRINT" ]; then
        [ "$(tr -d ': ' <<<"${PRINT^^}")" = "$FOUND" ] \
            || fail "the fingerprint is wrong. This server has $SHOWN. Do not go on unless you know why."
    elif [ -n "$YES" ]; then
        fail "with --yes nobody compares the fingerprint. Add --fingerprint with the value that the server's installer showed."
    fi
fi

# The assistant asks the rest, and writes the new settings into a draft.
if [ -n "$ASK" ]; then
    DRAFT=$(mktemp) NOTES=$(mktemp)
    MORE=()
    [ -z "$LAB$SERVER" ] || MORE+=(--url "https://$LAB$SERVER")
    [ -z "$LAB" ] || MORE+=(--ca "$CA_FILE")
    [ -z "$YES" ] || MORE+=(--auto)
    [ -z "$SIM" ] || MORE+=(--sim)
    [ -z "$MOBILE" ] || MORE+=(--mobile)
    wizard ask --conf $CONF --example $EXAMPLE.example --out "$DRAFT" --notes "$NOTES" --id="$ID" --name="$NAME" --invite="$INVITE" \
        --position="$POSITION" --token="$TOKEN" --channels="$CHANNELS" --sys "${RINO_SYS:-/sys}" ${MORE[@]+"${MORE[@]}"} \
        || { [ $? = 4 ] && NO_SDR=1; } || exit 1
fi

# -----------------------------------------------------------------------------
# 4. What will happen. Nothing was changed up to here
# -----------------------------------------------------------------------------
[ "$(df -Pk /opt | awk 'NR == 2 {print $4}')" -gt 500000 ] || fail "less than 500 MB is free on the disk with /opt."
WHAT="install RINO $VERSION"
[ -z "$OLD_VERSION" ] || WHAT="update RINO from $OLD_VERSION to $VERSION"
[ "$OLD_VERSION" != "$VERSION" ] || WHAT="set up RINO $VERSION again"
cat <<EOF

This will $WHAT on this receiver:
  - packages of the system: python3, numpy, requests, openssl, rtl-sdr, hackrf${MOBILE:+, gpsd, chrony}${SOAPY:+, SoapySDR with its modules}
  - system user rino, program in $RELEASES, settings in /etc/rino, command rino-receiver
  - service rino-receiver, started at each boot; automatic time turned on
  - a status page without a login, only for the local network, on TCP port 8443
    (to turn it off: status_page = no in $CONF)
  - Ubuntu's TV driver for RTL-SDR dongles (dvb_usb_rtl28xxu) is blocked: dongles in this computer
    can then no longer be used for watching TV. To undo: delete /etc/modprobe.d/rino-rtlsdr.conf
EOF
if [ -n "$MOBILE" ]; then
    echo "  - MOBILE: gpsd reads the GPS receiver (/etc/default/gpsd), and chrony sets the clock from the internet or"
    echo "    from the GPS. A trail with time and place is kept on this computer for 30 days"
fi
[ -z "$OLD_VERSION" ] || echo "  - if the new version does not run, the old one returns"
[ -z "$SERVER" ] || echo "  - this receiver reports to https://$SERVER"
if [ -n "$LAB" ]; then
    echo "  - LAB MODE, for testing only: this receiver reports to https://$LAB, and trusts the certificate authority with"
    echo "    this fingerprint. It must be the same as the one shown on the server:"
    echo "    $SHOWN"
fi
if [ -n "$DRY" ]; then
    echo
    echo "Dry run: nothing was changed."
    exit 0
fi
if [ -z "$YES" ]; then
    [ -t 0 ] || fail "nobody can answer here. Add --yes to go on without a question."
    if [ -n "$LAB" ] && [ -z "$PRINT" ]; then
        read -r -p "Is the fingerprint the same as on the server? [y/N] " ANSWER
        case "${ANSWER,,}" in y | yes) ;; *)
            echo "Nothing was changed. On the server, 'sudo rino-update server' shows it again."
            exit 0
            ;;
        esac
    fi
    read -r -p "Go on? [Y/n] " ANSWER
    case "${ANSWER,,}" in "" | y | yes) ;; *)
        echo "Nothing was changed."
        exit 0
        ;;
    esac
fi

# -----------------------------------------------------------------------------
# 5. Packages, and what earlier versions left
# -----------------------------------------------------------------------------
echo "== Installing packages"
apt-get update -q
apt-get install -y -q python3 python3-numpy python3-requests openssl rtl-sdr hackrf
# 3.0: a HackRF brings 4 to 5 times as many samples. With OpenBLAS (44 MB) filtering them needs about a quarter.
# Sections of SDRs that are turned off do not count.
USED=${DRAFT:-$CONF}
if [ -r "$USED" ] && awk '
    /^\[/ { if (hack && on) found = 1; hack = 0; on = 1 }
    /^driver *= *hackrf/ { hack = 1 }
    /^enabled *= *(no|off|false|0)/ { on = 0 }
    END { exit !(found || hack && on) }' "$USED"; then
    apt-get install -y -q libopenblas0-pthread
fi
[ -z "$MOBILE" ] || apt-get install -y -q gpsd chrony
[ -z "$SOAPY" ] || apt-get install -y -q python3-soapysdr soapysdr-tools soapysdr-module-all
# Site clocks must agree, so that reports of one transmission can be matched up.
timedatectl set-ntp true || echo "Note: could not turn on automatic time. Check 'timedatectl'."

# Earlier versions had other names. Carry over an installation made under one of them.
for OLD in repeater-input-recon repeater-watch; do
    [ -e "/etc/$OLD/receiver.conf" ] && [ ! -e /etc/rino/receiver.conf ] || continue
    echo "== Moving the settings and recordings of $OLD to RINO"
    systemctl disable -q --now "$OLD-receiver" || true
    install -d /etc/rino
    mv "/etc/$OLD/receiver.conf" /etc/rino/
    # Update names in the settings, but never in values such as the server address.
    sed -i -E -e "/^(url|name|id|token|directory) *=/!{s/repeater-(input-recon|watch)/rino/g; s/Repeater (Input Recon|Watch)/RINO - Repeater Input Network Observatory/g}" \
        -e "s#^(directory *= */var/lib/)$OLD#\1rino#" /etc/rino/receiver.conf
    if [ -d "/var/lib/$OLD-receiver" ] && [ ! -e /var/lib/rino-receiver ]; then
        mv "/var/lib/$OLD-receiver" /var/lib/rino-receiver
    fi
    rm -rf "/opt/$OLD/receiver" "/etc/systemd/system/$OLD-receiver.service" \
        "/usr/local/bin/$OLD-receiver" "/etc/modprobe.d/$OLD-rtlsdr.conf"
    MOVED=1
done

# -----------------------------------------------------------------------------
# 6. The program, in a folder of its own beside the running one
# -----------------------------------------------------------------------------
echo "== Installing the receiver"
id rino >/dev/null 2>&1 || useradd --system --home /nonexistent --shell /usr/sbin/nologin rino
usermod -aG plugdev rino
if [ -n "${MOVED:-}" ]; then
    chgrp rino /etc/rino/receiver.conf
    if [ -d /var/lib/rino-receiver ]; then chown -R rino:rino /var/lib/rino-receiver; fi
fi
install -d "$RELEASES" /etc/rino
NEW=$RELEASES/receiver-$VERSION-$STAMP
install -d "$NEW"
cp -R rino_receiver rino-receiver.service receiver.conf.example mobile.conf.example "$NEW/"
# 2.1: after "git clone" the build is written here. Packages have it already.
if grep -q '"\$Format' "$NEW/rino_receiver/build.py" && BUILD=$(git log -1 --format='%h %cs' 2>/dev/null); then
    sed -i "s/\"\$Format:%h\$\"/\"${BUILD% *}\"/; s/\"\$Format:%cs\$\"/\"${BUILD#* }\"/" "$NEW/rino_receiver/build.py"
fi
rm -rf "$NEW/rino_receiver/__pycache__"
chown -R root:root "$NEW"
chmod -R a+rX,go-w /opt/rino

# -----------------------------------------------------------------------------
# 7. Settings
# -----------------------------------------------------------------------------
if [ ! -e /etc/rino/receiver.conf ]; then
    install -m 640 -g rino $EXAMPLE.example /etc/rino/receiver.conf
fi
# The settings as they were are kept, for a look and for --rollback.
if [ -n "$OLD_VERSION" ] && [ -e $CONF ]; then
    install -d -o root -g rino -m 750 /etc/rino/old
    cp -p $CONF "/etc/rino/old/receiver_${OLD_VERSION}_$STAMP.conf"
    find /etc/rino/old -name 'receiver_*.conf' -printf '%T@ %p\n' | sort -n | head -n -3 | cut -d' ' -f2- | xargs -r -d '\n' rm -f
fi

# Runs the program that writes settings files.
# Globals: NEW
# Arguments: update, set or note, with its options
# Returns: the status of that program
settings() { PYTHONPATH="$NEW" PYTHONDONTWRITEBYTECODE=1 python3 -m rino_receiver.settings "$@"; }
# Where to report to. The settings file as it was is kept beside it.
if [ -n "$LAB$SERVER$DRAFT" ]; then cp -p $CONF $CONF.before; fi
if [ -n "$LAB" ]; then
    install -m 644 "$NEW_CA" $CA_FILE
    TRUST=" $CA_FILE"
else TRUST=""; fi
[ -z "$SERVER" ] || rm -f $CA_FILE
if [ -n "$DRAFT" ]; then # 2.1: written by the assistant
    install -m 640 -g rino "$DRAFT" $CONF
    # Who set up what, and with which SDRs. Never the token.
    {
        echo "$(date -Is)  RINO $VERSION set up by ${SUDO_USER:-root}"
        sed 's/^/    /' "$NOTES"
    } >>/var/log/rino-install.log
    chmod 640 /var/log/rino-install.log
elif [ -n "$LAB$SERVER" ]; then
    sed -i -e "/^\[server\]/,/^\[/ { s#^url *=.*#url = https://$LAB$SERVER#; /^ca_file *=/d }" $CONF
    sed -i -e "/^\[server\]/,/^\[/ s#^url = .*#&\nca_file =$TRUST#" $CONF
fi

# Runs Python with the new program as the service's own user.
# Globals: NEW
# Arguments: those of python3
# Returns: the status of python3
as_rino() { (cd / && runuser -u rino -- env PYTHONPATH="$NEW" PYTHONDONTWRITEBYTECODE=1 /usr/bin/python3 "$@"); }
# A new settings file still lacks its position and token. One in use must be right.
FOLDER=$(awk -F= '$1 ~ /^directory *$/ {sub("[ \t]#.*", "", $2); gsub("^ +| +$", "", $2); print $2; exit}' $CONF)
FOLDER=${FOLDER:-/var/lib/rino-receiver}
if [ -z "$NO_SDR" ] && [ -n "$OLD_VERSION" ] && systemctl is-active -q rino-receiver; then
    as_rino -m rino_receiver --check-config || {
        rm -rf "$NEW"
        fail "please correct $CONF. The receiver was not changed."
    }
fi
# Recordings elsewhere: the service gets access to that folder, and waits until its disk is there.
DROPIN=/etc/systemd/system/rino-receiver.service.d
if [ "$FOLDER" != /var/lib/rino-receiver ]; then
    case "$FOLDER" in /home/* | /root/* | /tmp/*)
        rm -rf "$NEW"
        fail "the service cannot use $FOLDER. Choose a folder outside /home, /root and /tmp."
        ;;
    esac
    install -d -o rino -g rino -m 750 "$FOLDER"
    install -d "$DROPIN"
    printf '# Written by install.sh for [recording] directory\n[Unit]\nRequiresMountsFor=%s\n[Service]\nReadWritePaths=%s\n' "$FOLDER" "$FOLDER" >"$DROPIN/recordings.conf"
else
    rm -f "$DROPIN/recordings.conf"
    install -d -o rino -g rino -m 755 /var/lib/rino-receiver
fi

# 2.7: the settings file is written anew, with every option of this version and its explanation. What is set
# stays. New options are commented out, and offered together with new default values.
ASKING=()
if [ -z "$YES" ] && [ -t 0 ]; then ASKING=(--ask); fi
settings update --conf $CONF --example $EXAMPLE.example --known $EXAMPLE.known --website "$FOLDER/remote/website-settings.json" ${ASKING[@]+"${ASKING[@]}"} \
    || echo "The settings file stays as it was. The new options are in $NEW/$EXAMPLE.example"
# What is changed on the dashboard is noted in the settings file, by a small program with the right to do so.
install -d -o rino -g rino -m 755 "$FOLDER/remote" "$FOLDER/rescue"
sed "s#@WEBSITE@#$FOLDER/remote/website-settings.json#; s#@TOKEN@#$FOLDER/remote/token.json#" rino-conf-receiver.path >/etc/systemd/system/rino-conf-receiver.path
sed "s#@WEBSITE@#$FOLDER/remote/website-settings.json#" rino-conf-receiver.service >/etc/systemd/system/rino-conf-receiver.service
# 3.4: brings back a lost SDR, by resetting its USB port or restarting this computer.
sed "s#@RESCUE@#$FOLDER/rescue/ask.json#" rino-rescue.path >/etc/systemd/system/rino-rescue.path
install -m 644 rino-rescue.service /etc/systemd/system/

# 3.2: a mobile client: gpsd gets port and speed from [gps], and chrony the time from gpsd.
if [ -n "$MOBILE" ]; then
    # Reads an option of the section [gps].
    # Arguments: its name
    # Outputs: its value
    gps_option() { sed -n '/^\[gps\]/,/^\[/p' $CONF | sed -n "s/^$1 *= *\([^ #]*\).*/\1/p" | head -n 1; }
    DEVICE=$(gps_option device) SPEED=$(gps_option speed)
    [ "$DEVICE" != auto ] || DEVICE=""
    if [ -e /etc/default/gpsd ] && ! grep -q RINO /etc/default/gpsd; then cp -p /etc/default/gpsd /etc/default/gpsd.before-rino; fi
    cat >/etc/default/gpsd <<EOF
# Written by RINO's installer from [gps] in $CONF. Change it there, then: sudo rino-update client
# Without a device, gpsd takes GPS receivers that are plugged in, if it knows their USB chip.
START_DAEMON="true"
USBAUTO="true"
DEVICES="$DEVICE"
# -n: read the GPS always, also when nobody asks. The clock needs that.
GPSD_OPTIONS="-n$([ -z "$SPEED" ] || [ "$SPEED" = auto ] || echo " -s $SPEED")"
EOF
    install -d /etc/chrony/conf.d
    cat >/etc/chrony/conf.d/rino-gps.conf <<'EOF'
# Written by RINO. The time of the GPS, through gpsd. It is good to some tenths of a second, so servers on the
# internet count more, whenever they can be reached.
refclock SHM 0 refid GPS offset 0.2 delay 0.5
# After a start without the right time, the clock may jump to it.
makestep 1 10
EOF
    systemctl enable -q gpsd.socket gpsd.service || true
    systemctl restart gpsd.socket gpsd.service || echo "Note: gpsd did not start. See: journalctl -u gpsd"
    systemctl restart chrony || echo "Note: chrony did not start. See: journalctl -u chrony"
fi

# -----------------------------------------------------------------------------
# 8. Switch over, and the commands
# -----------------------------------------------------------------------------
if [ -d /opt/rino/receiver ] && [ ! -L /opt/rino/receiver ]; then # up to version 1.7
    mv /opt/rino/receiver "$RELEASES/receiver-${OLD_VERSION:-old}"
    ln -sfn "$RELEASES/receiver-${OLD_VERSION:-old}" /opt/rino/receiver
    cp /etc/systemd/system/rino-receiver.service "$RELEASES/receiver-${OLD_VERSION:-old}/" 2>/dev/null || true
fi
if [ -L /opt/rino/receiver ]; then
    ln -sfn "$(readlink /opt/rino/receiver)" "$RELEASES/receiver-last"
fi
ln -sfn "$NEW" /opt/rino/receiver.new && mv -T /opt/rino/receiver.new /opt/rino/receiver
install -m 644 rino-receiver.service /etc/systemd/system/
# Runs as the service's own user, so that root never leaves files the service cannot change.
cat >/usr/local/bin/rino-receiver <<'EOF'
#!/bin/sh
export PYTHONPATH=/opt/rino/receiver PYTHONDONTWRITEBYTECODE=1
[ "$(id -u)" = 0 ] || exec /usr/bin/python3 -m rino_receiver "$@"
case " $* " in
    *" --support-bundle "*)        # only root can read the log
        journalctl -u rino-receiver -n 500 --no-pager -o short-iso 2>/dev/null \
            | RINO_LOG=stdin runuser -u rino -- /usr/bin/python3 -m rino_receiver "$@" ;;
    *" --invite"[=\ ]*)            # 3.0: only root can write receiver.conf
        last=""
        for word; do
            case "$last$word" in
                --invite=*) code=${word#--invite=} ;;
                "--invite "*) code=$word ;;
            esac
            if [ "$word" = --invite ]; then last="--invite "; else last=""; fi
        done
        /usr/bin/python3 -m rino_receiver.wizard invite /etc/rino/receiver.conf "${code:-}" || exit 1
        exec runuser -u rino -- /usr/bin/python3 -m rino_receiver "$@" ;;
    *) exec runuser -u rino -- /usr/bin/python3 -m rino_receiver "$@" ;;
esac
EOF
chmod 755 /usr/local/bin/rino-receiver

# 2.1.2: the command that updates from GitHub
if [ -r ../rino-update.sh ]; then install -m 755 ../rino-update.sh /usr/local/bin/rino-update; fi
# 3.0: the keys that must have signed the next release. This one was checked already.
if grep -qs '^rino-release ssh-' ../release-keys; then install -m 644 ../release-keys /etc/rino/release-keys; fi

# Ubuntu's TV driver grabs RTL-SDR dongles unless it is blocked.
echo "blacklist dvb_usb_rtl28xxu" >/etc/modprobe.d/rino-rtlsdr.conf
modprobe -r dvb_usb_rtl28xxu 2>/dev/null || true
systemctl daemon-reload
systemctl enable -q rino-receiver
systemctl enable -q --now rino-conf-receiver.path || true
systemctl enable -q rino-rescue.path || true
systemctl restart rino-rescue.path || true

# -----------------------------------------------------------------------------
# 9. Start it. What to say depends on how it was installed
# -----------------------------------------------------------------------------
if [ -n "$NO_SDR" ]; then
    systemctl stop rino-receiver || true
    echo
    echo "Installed, but no SDR is set up. Connect one, and run:  sudo rino-update client --setup"
elif [ -n "$DRAFT" ]; then
    # 2.1: the values just entered count, not those that the dashboard once sent for the SDRs before.
    rino-receiver --remote-reset >/dev/null || true
    systemctl stop rino-receiver || true
    echo "== Joining the server"
    trap ':' INT # Ctrl+C ends the waiting, not the installation
    WAIT=900
    [ -z "$YES" ] || WAIT=0
    JOINED=0
    as_rino -m rino_receiver.wizard join $CONF --wait $WAIT || JOINED=$?
    trap - INT
    systemctl restart rino-receiver || true
    running || {
        journalctl -u rino-receiver -n 15 --no-pager 2>/dev/null || true
        fail "the receiver does not run. See: journalctl -u rino-receiver"
    }
    echo
    case $JOINED in
        0) echo "Done. This client is running and reports to the server." ;;
        3) echo "Done. This client is running. It reports as soon as a Super Admin has accepted it." ;;
        *)
            echo "Installed and running, but it could not ask to join. The reason is above."
            echo "  When that is solved:  sudo rino-receiver --join"
            echo "  With an invitation from a Super Admin:  sudo rino-receiver --join --invite CODE"
            ;;
    esac
    if [ -n "$MOBILE" ]; then
        echo "  Looking for the GPS, for up to 30 seconds:"
        PYTHONPATH="$NEW" PYTHONDONTWRITEBYTECODE=1 python3 -m rino_receiver.wizard gps $CONF || true
    fi
    echo "  Settings:             $CONF"
    echo "  Log of this setup:    /var/log/rino-install.log"
    echo "  Watch it work:        journalctl -fu rino-receiver"
    echo "  Change the answers:   sudo rino-update client --setup"
    echo "  If an SDR does not work, restart this computer once: Ubuntu's TV driver may still hold it."
    echo "  Calibrate each SDR:   sudo systemctl stop rino-receiver; sudo rino-receiver --calibrate sdr1; sudo systemctl start rino-receiver"
elif [ -n "${MOVED:-}" ] || systemctl is-active -q rino-receiver; then
    systemctl restart rino-receiver || true
    if ! running; then
        journalctl -u rino-receiver -n 15 --no-pager 2>/dev/null || true
        if [ -n "$OLD_VERSION" ] && go_back last && running; then
            fail "version $VERSION does not run, so $OLD_VERSION is running again."
        fi
        fail "the receiver does not run. See: journalctl -u rino-receiver"
    fi
    if [ -n "$LAB$SERVER" ]; then
        echo "Now $VERSION, restarted. It reports to https://$LAB$SERVER. The settings before are in $CONF.before"
    else
        echo "Updated to $VERSION and restarted. Your settings were not changed."
    fi
else
    cat <<'EOF'

Installed. Next:
  1. sudo rino-update client --setup        (asks for site ID, position, server and SDRs)
     or by hand: sudo nano /etc/rino/receiver.conf
  2. sudo rino-receiver --calibrate sdr1    (repeat for each SDR; see README.md)
  3. sudo rino-receiver --check
  4. sudo systemctl start rino-receiver
Watch it work:  journalctl -fu rino-receiver
EOF
fi

# -----------------------------------------------------------------------------
# 10. What to know, and cleaning up
# -----------------------------------------------------------------------------
[ -z "$OTHER" ] || printf '\nIMPORTANT: %s\nTo use them:  sudo rino-update client --setup\n\n' "$OTHER"
# 2.0.2: where the status page is
if ! grep -qE '^status_page *= *(no|off|false|0)' $CONF; then
    WEB=$(sed -n 's/^status_port *= *\([0-9]*\).*/\1/p' $CONF | head -n 1)
    echo "Status page of this computer, once it runs, for the local network:"
    for a in $(hostname -I); do case "$a" in *:*) ;; *) echo "  https://$a:${WEB:-8443}" ;; esac done
fi
# For --rollback. Also if the receiver was stopped during the update.
if [ -n "$OLD_VERSION" ] && [ "$OLD_VERSION" != "$VERSION" ] && [ -L "$RELEASES/receiver-last" ]; then
    ln -sfn "$(readlink "$RELEASES/receiver-last")" "$RELEASES/receiver-before"
fi
# Keep this version, the one before it, and one more.
find "$RELEASES" -maxdepth 1 -name 'receiver-[0-9o]*' -printf '%T@ %p\n' | sort -n | head -n -3 | cut -d' ' -f2- | while read -r d; do
    [ "$d" = "$(readlink /opt/rino/receiver)" ] || [ "$d" = "$(readlink "$RELEASES/receiver-before")" ] || [ "$d" = "$(readlink "$RELEASES/receiver-last")" ] || rm -rf "$d"
done
