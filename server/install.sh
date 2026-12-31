#!/bin/bash
# Installs or updates the RINO server on Ubuntu 26.04 or later.
# People start it with one line, which gets the newest release and runs this file:
#   curl -fsSL https://raw.githubusercontent.com/busysignal/RINO/main/install-server.sh | sudo bash
# Options go after "-s --", or later:  sudo rino-update server OPTIONS.  Here they are, as this file takes them:
#
#   sudo bash install.sh                                       asks whether this is a lab, and for the address
#   sudo bash install.sh rino.example.org                      Let's Encrypt certificate (free)
#   sudo bash install.sh rino.example.org you@example.org      the same, with a contact address
#   sudo bash install.sh rino.example.org --cert FULLCHAIN.pem --key KEY.pem      your own certificate
#   sudo bash install.sh --lab                                 test network without a domain name: all
#                                                              IPv4 addresses of this computer
#   sudo bash install.sh --lab 192.168.10.5 10.20.0.5          the same, only for these addresses
#   sudo bash install.sh                                       update an existing installation
#   sudo bash install.sh --rollback                            go back to the version before the update
#
#   --name W2DQ     name of this deployment: it is shown as "RINO W2DQ" on the website and in authenticator apps.
#                   Without it, the installer asks, or takes the name of this computer
#   --club "Example Radio Club"     2.3: whose server this is, for the About page that everybody can read
#   --with-app      with --lab: authenticator apps are required, as in normal use
#   --without-app   with --lab: nobody has to use one. This is how lab mode starts
#   --dry-run   only check this computer and show what would be done
#   --yes       do not ask for confirmation
#
# The first form accepts the Let's Encrypt terms: https://letsencrypt.org/repository/
set -euo pipefail

# -----------------------------------------------------------------------------
# 1. Names, folders and functions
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

SITE=/etc/nginx/sites-available/rino
LE=/etc/letsencrypt/live
CONF=/etc/rino/server.conf
VERSION=$(sed -n 's/^__version__ = "\(.*\)"/\1/p' rino_server/__init__.py)
STAMP=$(date +%Y%m%dT%H%M%S)
RELEASES=/opt/rino/releases
FQDN="" EMAIL="" CERT="" KEY="" DRY="" YES="" ROLLBACK=""
# 2.0.1: lab mode. Its certificate authority, certificate and list of addresses are kept here.
LAB="" ADDRS="" APP="" NAME="" CLUB="" LABDIR=/etc/rino/lab
for f in rino_server/__init__.py server.conf.example nginx-rino.conf.template rino-server.service; do
    [ -r "$f" ] || fail "$f is missing next to install.sh. Install with:  curl -fsSL https://raw.githubusercontent.com/busysignal/RINO/main/install-server.sh | sudo bash"
done

# Waits for the service to answer: 40 tries, half a second apart. Versions before 1.8 have no /healthz.
# Globals: CONF
# Returns: 0 if it answers, else 1
healthy() {
    local port
    port=$(awk -F= '/^\[/ {in_net = ($0 ~ /^\[network\]/)} in_net && $1 ~ /^port *$/ {sub("#.*", "", $2); gsub(" ", "", $2); print $2; exit}' $CONF)
    for _ in $(seq 1 40); do
        sleep 0.5
        for page in healthz login/info; do
            if curl -fs --noproxy '*' -m 3 -o /dev/null "http://127.0.0.1:${port:-8080}/$page"; then return 0; fi
        done
    done
    return 1
}

# 2.7: an earlier version may refuse options that it does not know. Then the settings file comes back that it
# had until it was replaced. The present one is kept, too.
# Globals: CONF
# Arguments: the folder of the program that will run
fit_settings() {
    local old was
    (cd / && runuser -u rino -- env PYTHONPATH="$1" PYTHONDONTWRITEBYTECODE=1 /usr/bin/python3 -m rino_server.ctl check-config >/dev/null 2>&1) && return
    old=$(sed -n 's/^__version__ = "\(.*\)"/\1/p' "$1/rino_server/__init__.py")
    was=$(find /etc/rino/old -name "server_${old}_*.conf" 2>/dev/null | sort | tail -n 1)
    [ -n "$was" ] || return 0
    cp -p $CONF "/etc/rino/old/server_replaced_$(date +%Y%m%d%H%M%S).conf"
    cp -p "$was" $CONF
    echo "Version $old does not know all options of the present settings, so its own settings file is back: $was"
}

# Puts another version in place. The program only: new data stays, and every version can read the present
# database. server-last is what ran until this update, server-before is the last other version.
# Globals: RELEASES
# Arguments: last or before
# Returns: 1 if there is none
go_back() {
    local before
    before=$(readlink "$RELEASES/server-$1" 2>/dev/null) || true
    [ -n "$before" ] && [ -d "$before" ] || return 1
    ln -sfn "$before" /opt/rino/server.new && mv -T /opt/rino/server.new /opt/rino/server
    if [ -e "$before/rino-server.service" ]; then
        install -m 644 "$before/rino-server.service" /etc/systemd/system/rino-server.service
    fi
    fit_settings "$before"
    systemctl daemon-reload
    systemctl restart rino-server || true
}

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

# -----------------------------------------------------------------------------
# 2. Options
# -----------------------------------------------------------------------------
while [ $# -gt 0 ]; do
    case "$1" in
        --cert)
            CERT="${2:-}"
            shift
            ;;
        --key)
            KEY="${2:-}"
            shift
            ;;
        --dry-run) DRY=1 ;;
        --yes) YES=1 ;;
        --rollback) ROLLBACK=1 ;;
        --lab) LAB=1 ;;
        --name)
            NAME="${2:-}"
            shift
            ;;
        --club)
            CLUB="${2:-}"
            shift
            ;;
        --with-app) APP=no ;;
        --without-app) APP=yes ;;
        *@*) EMAIL="$1" ;;
        -*) fail "unknown option $1" ;;
        *[!0-9.]*) FQDN="${1,,}" ;;
        *)
            is_ipv4 "$1" || fail "'$1' is not an IPv4 address."
            ADDRS="$ADDRS$1 "
            ;;
    esac
    shift || fail "a value is missing after --cert, --key or --name."
done
# --rollback needs nothing else.
if [ -n "$ROLLBACK" ]; then
    NOW=$(readlink /opt/rino/server) || true
    go_back before || fail "there is no earlier version in $RELEASES to go back to."
    ln -sfn "$NOW" "$RELEASES/server-before" # so that a second --rollback returns here
    healthy || fail "the earlier version does not answer. See: journalctl -u rino-server"
    echo "Now running: $(readlink /opt/rino/server). Users and recordings were not touched."
    exit 0
fi

OLD_VERSION=$(sed -n 's/^__version__ = "\(.*\)"/\1/p' /opt/rino/server/rino_server/__init__.py 2>/dev/null || true)
# 3.3: supported are Ubuntu 26.04 or later. A new installation elsewhere stops here, before
# anything is asked or changed. One that exists may still be updated, so that nobody is left without corrections.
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
esac
case "$ARCH" in x86_64 | aarch64) ;; *) SUPPORTED="" ;; esac
if [ -z "$SUPPORTED" ]; then
    WHY="this computer has $OS ($ARCH). RINO supports 64-bit Ubuntu 26.04 or later for the server."
    [ -n "$OLD_VERSION" ] || [ -n "$DRY" ] || fail "$WHY"
    echo "WARNING: $WHY"
    echo "This is no longer tested. Bring the system up to date soon: a later version of RINO may refuse it."
fi

# -----------------------------------------------------------------------------
# 3. Which address, which name, which certificate?
# -----------------------------------------------------------------------------

# An update takes the name (and your own certificate, if used) from the present configuration.
OLD_CADDY=""
if [ -e /etc/caddy/Caddyfile ] && grep -qE "RINO|Repeater (Input Recon|Watch)" /etc/caddy/Caddyfile; then
    OLD_CADDY=1 # versions before 1.5 used Caddy
fi
# ---- 2.1.3: without any option, a new server asks what the client's installer asks: lab or internet?

# Checks a full domain name.
# Arguments: the name, in small letters
# Returns: 0 if it is one
is_fqdn() { [[ "$1" =~ ^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]*[a-z0-9]$ ]]; }
if [ -z "$FQDN$LAB$ADDRS$CERT$KEY$YES$DRY" ] && [ ! -e "$SITE" ] && [ -z "$OLD_CADDY" ] && [ -t 0 ]; then
    echo
    echo "RINO $VERSION: setting up the server. Nothing is changed before you confirm at the end."
    echo
    echo "How will people and clients reach this server?"
    echo "  1  In a lab or test network, by its IP address: $(hostname -I)"
    echo "  2  On the internet, by a domain name (FQDN) that points to it"
    while read -r -p "1 or 2: " ANSWER; do
        case "$ANSWER" in 1 | 2) break ;; *) echo "  Please enter 1 or 2." ;; esac
    done
    if [ "$ANSWER" = 1 ]; then
        LAB=1
    else
        while read -r -p "Domain name, such as rino.example.org: " ANSWER; do
            ANSWER=${ANSWER#https://} ANSWER=${ANSWER%%/*} ANSWER=${ANSWER,,}
            if ! is_fqdn "$ANSWER"; then
                echo "  That is not a full domain name. On the internet, an IP address does not work."
            elif ! getent ahosts "$ANSWER" >/dev/null; then
                echo "  $ANSWER is not known in DNS yet. Add an A record that points to this server, and wait a few minutes."
            else
                FQDN=$ANSWER
                break
            fi
        done
    fi
fi

# ---- 2.0.2: the name of this deployment.

# Checks the name of a deployment.
# Arguments: the name
# Returns: 0 if it can be used
good_name() { [[ "$1" =~ ^[A-Za-z0-9]([A-Za-z0-9\ .-]{0,28}[A-Za-z0-9])?$ ]]; }
NAME=${NAME#RINO }
[ -z "$NAME" ] || good_name "$NAME" || fail "a name has 1 to 30 letters, digits, spaces, dots and dashes, such as W2DQ."
OLD_NAME=$(sed -n '/^\[website\]/,/^\[[^w]/s/^name *= *\(.*[^ ]\) *$/\1/p' $CONF 2>/dev/null | head -n 1 || true)
if [ -z "$NAME$OLD_NAME$DRY" ]; then
    NAME=$(hostname -s | tr -cd 'A-Za-z0-9.-' | cut -c1-30)
    good_name "$NAME" || NAME=Server
    if [ -t 0 ] && [ -z "$YES" ]; then
        echo "Name of this deployment, such as your club's callsign. It is shown as \"RINO NAME\" on the"
        echo "website and in authenticator apps, so set it before the first login."
        while read -r -p "Name [$NAME]: " ANSWER; do
            if [ -z "$ANSWER" ]; then break; fi
            if good_name "${ANSWER#RINO }"; then
                NAME=${ANSWER#RINO }
                break
            fi
            echo "1 to 30 letters, digits, spaces, dots and dashes, please."
        done
    fi
fi
SHOWN_NAME=${NAME:-$OLD_NAME}

# 2.3: checks the name of the club for the About page, as club_name() in config.py does.
# Arguments: the name
# Returns: 0 if it can be used
good_club() { [[ "$1" =~ ^[A-Za-z0-9][A-Za-z0-9\ .,\'\(\)-]{0,59}$ ]]; }
[ -z "$CLUB" ] || good_club "$CLUB" || fail "the name of a club has 1 to 60 letters, digits, spaces and . , ' ( ) -"
# A new installation asks. Later, only --club changes it.
if [ -z "$CLUB$YES$DRY" ] && [ ! -e $CONF ] && [ -t 0 ]; then
    echo "Name of your club, for the About page, which everybody can read. Enter = name no club."
    while read -r -p "Club: " CLUB && [ -n "$CLUB" ] && ! good_club "$CLUB"; do
        echo "1 to 60 letters, digits, spaces and . , ' ( ) - please."
    done
fi

# ---- 2.0.1: lab mode. An update without a name stays in it.
if [ -z "$FQDN$LAB$ADDRS" ] && [ -r "$LABDIR/addresses" ] && grep -q "$LABDIR/server.pem" "$SITE" 2>/dev/null; then
    LAB=1 ADDRS=$(cat "$LABDIR/addresses")
fi
if [ -n "$LAB" ] && [ -z "$ADDRS" ] && [ -r "$LABDIR/addresses" ]; then # --lab again: the same addresses
    ADDRS=$(cat "$LABDIR/addresses")
fi
[ -z "$ADDRS" ] || [ -n "$LAB" ] \
    || fail "a certificate for the internet needs a domain name, not an IP address. For a test network:  curl -fsSL https://raw.githubusercontent.com/busysignal/RINO/main/install-server.sh | sudo bash -s -- --lab $ADDRS"
[ -z "$APP" ] || [ -n "$LAB" ] || fail "--with-app and --without-app are only for lab mode. With a domain name the app is always required."
if [ -n "$LAB" ]; then
    # 2.0.2: what was chosen before stays. A new lab starts without required apps.
    [ -n "$APP" ] || ! grep -q "$LABDIR/server.pem" "$SITE" 2>/dev/null \
        || APP=$(sed -n 's/^lab_without_app *= *\(yes\|no\).*/\1/p' $CONF 2>/dev/null | head -n 1)
    APP=${APP:-yes}
    [ -z "$FQDN$CERT$KEY$EMAIL" ] || fail "--lab takes only IPv4 addresses. It makes its own certificate."
    HERE=$(hostname -I | tr ' ' '\n' | grep -E '^[0-9.]+$' | tr '\n' ' ' || true)
    if [ -z "$ADDRS" ]; then # first the address that this computer uses toward its gateway
        FIRST=$(ip -4 route get 192.0.2.1 2>/dev/null | sed -n 's/.* src \([0-9.]*\).*/\1/p' | head -n 1 || true)
        ADDRS=$(printf '%s\n' $FIRST $HERE | awk 'NF && !seen[$0]++' | tr '\n' ' ')
        [ -n "$ADDRS" ] || fail "this computer has no IPv4 address yet."
    fi
    for a in $ADDRS; do
        [[ " $HERE " == *" $a "* ]] || echo "Warning: this computer does not have the address $a now. Receivers reach it there only if your network forwards it."
        case "$a" in
            10.* | 192.168.* | 172.1[6-9].* | 172.2[0-9].* | 172.3[01].* | 100.* | 169.254.* | 127.*) ;;
            *)
                echo "Warning: $a is an internet address. Lab mode is meant for a private network. Do not open its ports to the internet."
                [ "$a" != "${ADDRS%% *}" ] || APP=no
                ;; # passwords alone are too weak there
        esac
    done
    FQDN=${ADDRS%% *} # the address used in links
fi
# An update without options: address and certificate are those of the nginx site.
if [ -z "$FQDN" ] && [ -e "$SITE" ]; then
    FQDN=$(awk '$1 == "server_name" && $2 != "_;" {sub(";", "", $2); print $2; exit}' "$SITE")
    if [ -z "$CERT" ]; then
        CERT=$(awk '$1 == "ssl_certificate" {sub(";", "", $2); print $2; exit}' "$SITE")
        KEY=$(awk '$1 == "ssl_certificate_key" {sub(";", "", $2); print $2; exit}' "$SITE")
        case "$CERT" in "$LE"/*) CERT="" KEY="" ;; esac
    fi
elif [ -z "$FQDN" ] && [ -n "$OLD_CADDY" ]; then
    FQDN=$(awk '$2 == "{" {print tolower($1); exit}' /etc/caddy/Caddyfile)
fi
[ -n "$FQDN" ] || fail "give the server's full domain name:  curl -fsSL https://raw.githubusercontent.com/busysignal/RINO/main/install-server.sh | sudo bash -s -- rino.example.org
For a test network without a domain name:  curl -fsSL https://raw.githubusercontent.com/busysignal/RINO/main/install-server.sh | sudo bash -s -- --lab"
[ -n "$LAB" ] || is_fqdn "$FQDN" \
    || fail "'$FQDN' is not a fully qualified domain name (FQDN), such as rino.example.org. Leave out https:// and any slash."

# Can the certificate work? Each of the three kinds has its own checks.
if [ -n "$LAB" ]; then
    OTHERS=$(find /etc/nginx/conf.d /etc/nginx/sites-enabled -mindepth 1 ! -name rino ! -name default 2>/dev/null || true)
    # shellcheck disable=SC2086      # one name per word is meant here
    if [ -n "$OTHERS" ] && grep -qsE "^[^#]*default_server" $OTHERS; then
        fail "another website of nginx on this computer answers to its IP address. Lab mode needs a server of its own."
    fi
elif [ -n "$CERT$KEY" ]; then
    [ -r "$CERT" ] && [ -r "$KEY" ] || fail "--cert and --key must both name readable files."
    CERT=$(realpath -s "$CERT") KEY=$(realpath -s "$KEY")
    [[ "$(openssl x509 -in "$CERT" -noout -checkhost "$FQDN")" == *"does match"* ]] \
        || fail "the certificate $CERT is not for $FQDN."
    openssl x509 -in "$CERT" -noout -checkend 0 >/dev/null || fail "the certificate $CERT has expired."
else
    ADDR=$(getent ahosts "$FQDN" | awk '{print $1}' | sort -u | tr '\n' ' ') || true
    [ -n "$ADDR" ] || fail "$FQDN does not exist in DNS yet. Add an A record for it that points to this server, wait a few minutes, and try again."
    MATCH=""
    for a in $ADDR; do for b in $(hostname -I); do [ "$a" != "$b" ] || MATCH=1; done; done
    [ -n "$MATCH" ] || echo "Warning: $FQDN points to $ADDR- not to an address of this server. The certificate request will probably fail."
fi

# -----------------------------------------------------------------------------
# 4. What will happen. Nothing was changed up to here
# -----------------------------------------------------------------------------
[ "$(df -Pk /opt | awk 'NR == 2 {print $4}')" -gt 700000 ] || fail "less than 700 MB is free on the disk with /opt."
if command -v ss >/dev/null; then
    OTHER=$(ss -Hltnp '( sport = :80 or sport = :443 )' | grep -vE '"nginx"|"caddy"' || true)
    [ -z "$OTHER" ] || fail "another program uses port 80 or 443: $OTHER"
fi
WHAT="install RINO $VERSION"
[ -z "$OLD_VERSION" ] || WHAT="update RINO from $OLD_VERSION to $VERSION"
[ "$OLD_VERSION" != "$VERSION" ] || WHAT="set up RINO $VERSION again"
cat <<EOF

This will $WHAT for https://$FQDN$([ -z "$LAB" ] || echo " (LAB MODE, for testing only)"):
  - Ubuntu packages: python3, numpy, aiohttp, nginx, openssl, gnupg, curl${CERT:+ (your own certificate is used)}$([ -n "$CERT$LAB" ] || echo ", certbot")
  - name of this deployment: RINO ${SHOWN_NAME:-(asked for when installing)}${CLUB:+
  - club named on the About page: $CLUB}
  - system user rino, program in $RELEASES, settings in /etc/rino, commands rino-ctl and rino-backup
  - services rino-server and nginx, started now and at each boot; automatic time turned on
  - nginx: the site for $FQDN$([ ! -L /etc/nginx/sites-enabled/default ] || echo "; Ubuntu's welcome page is turned off")
EOF
if [ -n "$LAB" ]; then
    echo "  - a certificate made here, for: $ADDRS"
    if [ "$APP" = yes ]; then
        echo "  - nobody has to use an authenticator app: a password is enough. To require it, add --with-app"
    else
        echo "  - Super Admins and Super Users need an authenticator app"
    fi
elif [ -z "$CERT" ]; then
    echo "  - a certificate from Let's Encrypt, if there is none yet (this accepts their terms)"
fi
[ -z "$OLD_VERSION" ] || echo "  - first a copy of the database and settings. If the new version does not start, the old one returns"
if [ -n "$DRY" ]; then
    echo
    echo "Dry run: nothing was changed."
    exit 0
fi
if [ -z "$YES" ]; then
    [ -t 0 ] || fail "nobody can answer here. Add --yes to go on without a question."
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
echo "== Installing Ubuntu packages"
apt-get update -q
apt-get install -y -q python3 python3-numpy python3-aiohttp nginx openssl gnupg curl
[ -n "$CERT$LAB" ] || apt-get install -y -q certbot
timedatectl set-ntp true || echo "Note: could not turn on automatic time. Check 'timedatectl'."

# Earlier versions had other names. Carry over an installation made under one of them.
for OLD in repeater-input-recon repeater-watch; do
    [ -e "/etc/$OLD/server.conf" ] && [ ! -e /etc/rino/server.conf ] || continue
    echo "== Moving the settings, users and recordings of $OLD to RINO"
    systemctl disable -q --now "$OLD-server" || true
    install -d /etc/rino
    mv "/etc/$OLD/server.conf" /etc/rino/
    # Update names in the settings, but never in values such as the server address.
    sed -i -E -e "/^(url|name|id|token|directory) *=/!{s/repeater-(input-recon|watch)/rino/g; s/Repeater (Input Recon|Watch)/RINO - Repeater Input Network Observatory/g}" \
        -e "s#^(directory *= */var/lib/)$OLD#\1rino#" /etc/rino/server.conf
    if [ -d "/var/lib/$OLD" ] && [ ! -e /var/lib/rino ]; then
        mv "/var/lib/$OLD" /var/lib/rino
        for f in "/var/lib/rino/$OLD.db"*; do
            [ ! -e "$f" ] || mv "$f" "/var/lib/rino/rino.db${f#"/var/lib/rino/$OLD.db"}"
        done
    fi
    rm -rf "/opt/$OLD/server" "/etc/systemd/system/$OLD-server.service" "/usr/local/bin/$OLD-ctl"
    MOVED=1
done

# -----------------------------------------------------------------------------
# 6. The program, in a folder of its own beside the running one
# -----------------------------------------------------------------------------
echo "== Installing the server"
id rino >/dev/null 2>&1 || useradd --system --home /nonexistent --shell /usr/sbin/nologin rino
install -d "$RELEASES" /etc/rino
NEW=$RELEASES/server-$VERSION-$STAMP
install -d "$NEW"
cp -R rino_server rino-server.service server.conf.example "$NEW/"
# 2.1: after "git clone" the build is written here. Packages have it already.
if grep -q '"\$Format' "$NEW/rino_server/build.py" && BUILD=$(git log -1 --format='%h %cs' 2>/dev/null); then
    sed -i "s/\"\$Format:%h\$\"/\"${BUILD% *}\"/; s/\"\$Format:%cs\$\"/\"${BUILD#* }\"/" "$NEW/rino_server/build.py"
fi
rm -rf "$NEW/rino_server/__pycache__"
chown -R root:root "$NEW"
chmod -R a+rX,go-w /opt/rino
install -d -o rino -g rino -m 750 /var/lib/rino
if [ -n "${MOVED:-}" ]; then
    chown -R rino:rino /var/lib/rino
    chgrp rino /etc/rino/server.conf
fi

# -----------------------------------------------------------------------------
# 7. Settings: what is there stays, what is missing is added
# -----------------------------------------------------------------------------
if [ ! -e /etc/rino/server.conf ]; then
    install -m 640 -g rino server.conf.example /etc/rino/server.conf
fi
# The settings as they were are kept, for a look and for --rollback.
if [ -n "$OLD_VERSION" ] && [ -e $CONF ]; then
    install -d -o root -g rino -m 750 /etc/rino/old
    cp -p $CONF "/etc/rino/old/server_${OLD_VERSION}_$STAMP.conf"
    find /etc/rino/old -name 'server_*.conf' -printf '%T@ %p\n' | sort -n | head -n -3 | cut -d' ' -f2- | xargs -r -d '\n' rm -f
fi

# Runs the program that writes settings files.
# Globals: NEW
# Arguments: update, set or note, with its options
# Returns: the status of that program
settings() { PYTHONPATH="$NEW" PYTHONDONTWRITEBYTECODE=1 python3 -m rino_server.settings "$@"; }
settings set --conf $CONF access public_url "https://$FQDN"
[ -z "$NAME" ] || settings set --conf $CONF website name "$NAME"
[ -z "$CLUB" ] || settings set --conf $CONF website club "$CLUB"
# Outside a lab the app is required again. The program also checks this by itself.
settings set --conf $CONF access lab_without_app "${APP:-no}"

# The new version reads the settings before it replaces the old one.
# Up to version 1.7 administrators could go without an authenticator app.
sed -i -E 's/^mfa *= *(off|optional)( |$)/mfa = admins\2/' $CONF
# Since 1.8.1 a login is always required. "yes" keeps it so if you ever go back to an earlier version.
sed -i -E 's/^login_required *=.*/login_required = yes/' $CONF

# Runs Python with the new program as the service's own user.
# Globals: NEW
# Arguments: those of python3
# Returns: the status of python3
as_rino() { (cd / && runuser -u rino -- env PYTHONPATH="$NEW" PYTHONDONTWRITEBYTECODE=1 /usr/bin/python3 "$@"); }
as_rino -m rino_server.ctl check-config || {
    rm -rf "$NEW"
    fail "please correct $CONF. The server was not changed."
}
# What nginx and systemd must know, too.
read -r DATA PORT MAXBODY < <(as_rino -c '
import math; from rino_server.config import load
c = load("/etc/rino/server.conf"); print(c.data_dir, c.port, math.ceil(c.max_upload_mb * 1e6 / 2**20) + 1)')
# A data folder elsewhere: the service gets access to it, and waits until its disk is there.
DROPIN=/etc/systemd/system/rino-server.service.d
if [ "$DATA" != /var/lib/rino ]; then
    case "$DATA" in /home/* | /root/* | /tmp/*)
        rm -rf "$NEW"
        fail "the service cannot use $DATA. Choose a folder outside /home, /root and /tmp."
        ;;
    esac
    install -d -o rino -g rino -m 750 "$DATA"
    install -d "$DROPIN"
    printf '# Written by install.sh for [storage] directory\n[Unit]\nRequiresMountsFor=%s\n[Service]\nReadWritePaths=%s\n' "$DATA" "$DATA" >"$DROPIN/storage.conf"
else
    rm -f "$DROPIN/storage.conf"
fi

# -----------------------------------------------------------------------------
# 8. A copy of the database, and the commands
# -----------------------------------------------------------------------------
if [ -e "$DATA/rino.db" ]; then
    echo "== Copying the database before the update"
    install -d -o rino -g rino -m 700 "$DATA/before-update"
    as_rino -c '
import os, sqlite3, sys
os.umask(0o077)
a, b = sqlite3.connect(sys.argv[1]), sqlite3.connect(sys.argv[2])
a.backup(b)
assert b.execute("PRAGMA integrity_check").fetchone()[0] == "ok"' "$DATA/rino.db" "$DATA/before-update/rino_${OLD_VERSION:-0}_$STAMP.db" \
        || {
            rm -rf "$NEW"
            fail "the database could not be copied. The server was not changed."
        }
    cp -p $CONF "$DATA/before-update/server_${OLD_VERSION:-0}_$STAMP.conf"
    find "$DATA/before-update" -name 'rino_*.db' -printf '%T@ %p\n' | sort -n | head -n -3 | cut -d' ' -f2- | xargs -r -d '\n' rm -f
fi
# Runs as the service's own user, so the database always stays writable for it.
cat >/usr/local/bin/rino-ctl <<'EOF'
#!/bin/sh
export PYTHONPATH=/opt/rino/server PYTHONDONTWRITEBYTECODE=1
cd /
if [ "$(id -u)" = 0 ] && [ "$1" = support-bundle ]; then      # only root can read the log
    journalctl -u rino-server -n 500 --no-pager -o short-iso 2>/dev/null \
        | RINO_LOG=stdin runuser -u rino -- /usr/bin/python3 -m rino_server.ctl "$@"
    exit
elif [ "$(id -un)" = rino ]; then
    exec /usr/bin/python3 -m rino_server.ctl "$@"
elif [ "$(id -u)" = 0 ]; then
    exec runuser -u rino -- /usr/bin/python3 -m rino_server.ctl "$@"
fi
echo "Please run it with sudo." >&2
exit 1
EOF
cat >/usr/local/bin/rino-backup <<'EOF'
#!/bin/sh
[ "$(id -u)" = 0 ] || { echo "Please run it with sudo." >&2; exit 1; }
export PYTHONPATH=/opt/rino/server PYTHONDONTWRITEBYTECODE=1
exec /usr/bin/python3 -m rino_server.backup "$@"
EOF
chmod 755 /usr/local/bin/rino-ctl /usr/local/bin/rino-backup
# 2.1.2: the command that updates from GitHub
if [ -r ../rino-update.sh ]; then install -m 755 ../rino-update.sh /usr/local/bin/rino-update; fi
# 3.0: the keys that must have signed the next release. This one was checked already.
if grep -qs '^rino-release ssh-' ../release-keys; then install -m 644 ../release-keys /etc/rino/release-keys; fi
install -m 644 rino-backup.service rino-backup.timer /etc/systemd/system/

# 2.7: the settings file is written anew, with every option of this version and its explanation. What is set
# stays. New options are commented out, and offered together with new default values.
ASKING=()
if [ -z "$YES" ] && [ -t 0 ]; then ASKING=(--ask); fi
settings update --conf $CONF --example server.conf.example --known server.conf.known --website "$DATA/website-settings.json" ${ASKING[@]+"${ASKING[@]}"} \
    || echo "The settings file stays as it was. The new options are in $NEW/server.conf.example"
# What is changed on the website is noted in the settings file, by a small program with the right to do so.
sed "s#@WEBSITE@#$DATA/website-settings.json#" rino-conf-server.path >/etc/systemd/system/rino-conf-server.path
sed "s#@WEBSITE@#$DATA/website-settings.json#" rino-conf-server.service >/etc/systemd/system/rino-conf-server.service

# -----------------------------------------------------------------------------
# 9. Switch over. Until here the old version was running
# -----------------------------------------------------------------------------
if [ -d /opt/rino/server ] && [ ! -L /opt/rino/server ]; then # up to version 1.7
    mv /opt/rino/server "$RELEASES/server-${OLD_VERSION:-old}"
    ln -sfn "$RELEASES/server-${OLD_VERSION:-old}" /opt/rino/server
    cp /etc/systemd/system/rino-server.service "$RELEASES/server-${OLD_VERSION:-old}/" 2>/dev/null || true
fi
if [ -L /opt/rino/server ]; then
    ln -sfn "$(readlink /opt/rino/server)" "$RELEASES/server-last"
fi
ln -sfn "$NEW" /opt/rino/server.new && mv -T /opt/rino/server.new /opt/rino/server
install -m 644 rino-server.service /etc/systemd/system/

systemctl daemon-reload
systemctl enable -q rino-server
systemctl enable -q --now rino-conf-server.path || true
rino-backup timer >/dev/null || true
systemctl restart rino-server || true
# Does it answer? If not, the old version comes back.
if ! healthy; then
    journalctl -u rino-server -n 15 --no-pager 2>/dev/null || true
    if [ -n "$OLD_VERSION" ] && go_back last && healthy; then
        fail "version $VERSION does not answer, so $OLD_VERSION is running again. Your data was not changed."
    fi
    fail "the server does not answer. See: journalctl -u rino-server"
fi
if [ -n "$OLD_VERSION" ] && [ "$OLD_VERSION" != "$VERSION" ]; then
    ln -sfn "$(readlink "$RELEASES/server-last")" "$RELEASES/server-before"
fi
# Keep this version, the one before it, and one more.
find "$RELEASES" -maxdepth 1 -name 'server-[0-9o]*' -printf '%T@ %p\n' | sort -n | head -n -3 | cut -d' ' -f2- | while read -r d; do
    [ "$d" = "$(readlink /opt/rino/server)" ] || [ "$d" = "$(readlink "$RELEASES/server-before")" ] || [ "$d" = "$(readlink "$RELEASES/server-last")" ] || rm -rf "$d"
done

# -----------------------------------------------------------------------------
# 10. nginx and TLS
# -----------------------------------------------------------------------------
echo "== Setting up nginx and TLS for $FQDN"
if [ -n "$OLD_CADDY" ]; then
    systemctl disable -q --now caddy || true
fi

# Starts the web server of versions before 1.5 again, if nginx cannot take over.
# Globals: OLD_CADDY
back_to_caddy() { if [ -n "$OLD_CADDY" ]; then
    rm -f /etc/nginx/sites-enabled/rino
    systemctl stop nginx || true
    systemctl enable -q --now caddy || true
fi; }
# Ubuntu's welcome page would answer for names that are not ours.
if [ "$(readlink /etc/nginx/sites-enabled/default 2>/dev/null)" = /etc/nginx/sites-available/default ]; then
    rm /etc/nginx/sites-enabled/default
fi
install -d -m 755 /var/www/rino-acme

# Writes the nginx site from its template, checks it, and loads it. If nginx refuses it, the site before
# returns.
# Globals: FQDN, PORT, MAXBODY, LAB, ADDRS, SITE
# Arguments: certificate and key; without them, only port 80 is served
# Returns: never, if nginx refuses the site
write_site() {
    sed -e "s#@FQDN@#$FQDN#g" -e "s#@CERT@#${1:-}#g" -e "s#@KEY@#${2:-}#g" \
        -e "s#@PORT@#$PORT#g" -e "s#@MAXBODY@#$MAXBODY#g" nginx-rino.conf.template >"$SITE.new"
    if [ -n "$LAB" ]; then
        # Browsers do not name the server they want when its address is an IP address. So RINO itself must
        # answer such requests, instead of the part that turns them away.
        sed -i -e '/^#BEGIN-DEFAULT/,/^#END-DEFAULT/d' -e "s/^    server_name .*/    server_name ${ADDRS% };/" \
            -e 's/^\(    listen .*\);/\1 default_server;/' -e "s#https://$FQDN\\\$request_uri#https://\$host\$request_uri#" "$SITE.new"
    else
        sed -i '/^#BEGIN-LAB/,/^#END-LAB/d' "$SITE.new"
    fi
    sed -i '/^#BEGIN-LAB$/d; /^#END-LAB$/d' "$SITE.new"
    # From nginx 1.25.1 (Ubuntu 26.04), HTTP/2 is turned on by a line of its own.
    if [ "$(printf '1.25.1\n%s\n' "$(nginx -v 2>&1 | sed 's/.*nginx\/\([0-9.]*\).*/\1/')" | sort -V | head -n 1)" = 1.25.1 ]; then
        sed -i -e 's/^\(    listen .* ssl\) http2/\1/' -e 's/^    ssl_certificate  /    http2 on;\n&/' "$SITE.new"
    fi
    [ -e /proc/net/if_inet6 ] || sed -i '/listen \[::\]/d' "$SITE.new"
    # shellcheck disable=SC2046      # one name per word is meant here
    if grep -rqsE "^[^#]*default_server" /etc/nginx/conf.d $(find /etc/nginx/sites-enabled -mindepth 1 ! -name rino); then
        sed -i '/^#BEGIN-DEFAULT/,/^#END-DEFAULT/d' "$SITE.new" # another site already has this role
    fi
    # Without a certificate yet: only what Let's Encrypt has to see.
    if [ -z "${1:-}" ]; then
        sed -i -e '/^#BEGIN-DEFAULT/,/^#END-DEFAULT/d' -e '/^# Port 443/,$d' "$SITE.new"
    fi
    sed -i '/^#BEGIN-DEFAULT$/d; /^#END-DEFAULT$/d' "$SITE.new"
    if [ -e "$SITE" ]; then cp -p "$SITE" "$SITE.before"; fi
    mv "$SITE.new" "$SITE"
    ln -sfn "$SITE" /etc/nginx/sites-enabled/rino
    nginx -t -q || {
        mv "$SITE" "$SITE.failed"
        if [ -e "$SITE.before" ]; then mv "$SITE.before" "$SITE"; else rm -f /etc/nginx/sites-enabled/rino; fi
        back_to_caddy
        fail "nginx does not accept its configuration. See the message above."
    }
    systemctl enable -q nginx
    systemctl reload-or-restart nginx
}

# 2.0.1: makes the lab's own certificate authority (CA), and the server's certificate from it. Receivers trust
# the CA, so TLS stays on and is checked. The CA stays the same when the server gets other addresses. It can
# only vouch for IP addresses, never for the name of a website, in case somebody adds it to a browser.
# Globals: LABDIR, ADDRS
lab_certificate() {
    install -d -m 755 "$LABDIR"
    local san="" a work
    work=$(mktemp -d)
    for a in $ADDRS; do san="$san${san:+,}IP:$a"; done
    if [ ! -e "$LABDIR/ca.key" ] || [ ! -e "$LABDIR/ca.pem" ]; then
        printf '%s\n' '[req]' 'distinguished_name=dn' 'x509_extensions=ca' 'prompt=no' '[dn]' "CN=RINO lab CA $(date +%F)" '[ca]' \
            'basicConstraints=critical,CA:TRUE,pathlen:0' 'keyUsage=critical,keyCertSign,cRLSign' 'subjectKeyIdentifier=hash' \
            'nameConstraints=critical,permitted;IP:0.0.0.0/0.0.0.0,permitted;DNS:rino-lab.invalid' >"$work/ca.cnf"
        (
            umask 077
            openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -days 3650 -sha256 \
                -config "$work/ca.cnf" -keyout "$LABDIR/ca.key" -out "$LABDIR/ca.pem" 2>/dev/null
        )
    fi
    if [ ! -e "$LABDIR/server.pem" ] || [ "$(cat "$LABDIR/addresses" 2>/dev/null)" != "$ADDRS" ] \
        || ! openssl x509 -in "$LABDIR/server.pem" -noout -checkend $((180 * 86400)) >/dev/null; then
        printf '%s\n' 'basicConstraints=critical,CA:FALSE' 'keyUsage=critical,digitalSignature' 'extendedKeyUsage=serverAuth' \
            'subjectKeyIdentifier=hash' 'authorityKeyIdentifier=keyid' "subjectAltName=$san" >"$work/server.ext"
        (
            umask 077
            openssl req -new -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -subj "/CN=RINO lab server" \
                -keyout "$work/server.key" -out "$work/server.csr" 2>/dev/null
        )
        openssl x509 -req -in "$work/server.csr" -CA "$LABDIR/ca.pem" -CAkey "$LABDIR/ca.key" -set_serial "0x$(openssl rand -hex 16)" \
            -days 820 -sha256 -extfile "$work/server.ext" -out "$work/server.pem" 2>/dev/null
        openssl verify -CAfile "$LABDIR/ca.pem" "$work/server.pem" >/dev/null || fail "the lab certificate could not be made."
        install -m 600 "$work/server.key" "$LABDIR/server.key"
        install -m 644 "$work/server.pem" "$LABDIR/server.pem"
        printf '%s' "$ADDRS" >"$LABDIR/addresses"
    fi
    chmod 600 "$LABDIR/ca.key"
    chmod 644 "$LABDIR/ca.pem" "$LABDIR/addresses"
    install -m 644 "$LABDIR/ca.pem" /var/www/rino-acme/rino-lab-ca.crt # only the public half, for the receivers
    rm -rf "$work"
}

# The three kinds of certificate: made here, from Let's Encrypt, or your own.
if [ -n "$LAB" ]; then
    lab_certificate
    CERT=$LABDIR/server.pem KEY=$LABDIR/server.key
elif [ -z "$CERT" ]; then
    CERT="$LE/$FQDN/fullchain.pem" KEY="$LE/$FQDN/privkey.pem"
    if [ ! -e "$CERT" ]; then
        write_site
        if [ -n "$EMAIL" ]; then CONTACT=(--email "$EMAIL"); else CONTACT=(--register-unsafely-without-email); fi
        # The deploy hook is remembered, so nginx also loads each renewed certificate.
        certbot certonly --webroot -w /var/www/rino-acme -d "$FQDN" --cert-name "$FQDN" \
            --non-interactive --agree-tos "${CONTACT[@]}" --deploy-hook "systemctl reload nginx" || {
            back_to_caddy
            fail "no certificate for $FQDN. Check that its DNS record points to this server and that TCP port 80 is open in your provider's firewall and in ufw. Then run it again.
For a test network without a domain name:  sudo rino-update server --lab"
        }
    fi
fi
write_site "$CERT" "$KEY"
if [ -z "$LAB" ] && [ -d "$LABDIR" ]; then # no longer a lab: its CA must not be left lying around
    rm -rf "$LABDIR" /var/www/rino-acme/rino-lab-ca.crt
    echo "Lab mode is over. At each client:  sudo rino-update client --server $FQDN"
fi

# -----------------------------------------------------------------------------
# 11. What comes next
# -----------------------------------------------------------------------------
echo "Certificate: $(openssl x509 -in "$CERT" -noout -enddate | sed 's/notAfter=/valid until /')"

cat <<EOF

RINO $SHOWN_NAME is installed and running at  https://$FQDN
Next:
  sudo rino-ctl user add NAME --admin   (yourself, as Super Admin$([ "$APP" = yes ] || echo "; have an authenticator app ready"))
Then on each client:
  curl -fsSL https://raw.githubusercontent.com/busysignal/RINO/main/install-client.sh | sudo bash
Use the line that "Add a receiver" on the Admin page makes: it holds the invitation. The client then asks to join, and you accept it there.
Add other people there, too. Status page of this server:  https://$FQDN/status
Backups: see "Backups" in README.md.
EOF
if [ -n "$LAB" ]; then
    PRINT=$(openssl x509 -in "$LABDIR/ca.pem" -noout -fingerprint -sha256 | sed 's/.*=//')
    echo "TCP ports 80 and 443 must be open from the networks of the receivers and viewers (VLAN, ufw)."
    echo
    echo "LAB MODE. The browser warns about the certificate: see docs/LAB.md. On each client:"
    for a in $ADDRS; do echo "  curl -fsSL https://raw.githubusercontent.com/busysignal/RINO/main/install-client.sh | sudo bash -s -- --lab $a"; done
    [ "$(wc -w <<<"$ADDRS")" -lt 2 ] || echo "  (use the one address that this receiver can reach)"
    echo "and compare the fingerprint it shows with this one:"
    echo "  $PRINT"
else
    echo "TCP ports 80 and 443 must be open in your provider's firewall and in ufw, if used."
fi
if [ "$(rino-ctl user list | grep -c ' Super Admin ')" = 0 ] && [ -n "$(rino-ctl user list)" ]; then
    echo
    echo "IMPORTANT: users are now Super Admin, Super User or Read only, and nobody is a Super Admin yet."
    echo "Until then nobody can flag, write notes or manage users. Make yourself one:"
    echo "  sudo rino-ctl user role NAME superadmin"
fi
if [[ "$(pro status 2>/dev/null || true)" != *"esm-apps"*"yes"*"enabled"* ]]; then
    echo
    echo "RECOMMENDED: Ubuntu gives many security updates for python3-aiohttp only with Ubuntu Pro,"
    echo "which is free for personal use on up to 5 machines. See docs/DEPENDENCIES.md."
fi
