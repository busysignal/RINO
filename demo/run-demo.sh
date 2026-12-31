#!/bin/bash
# RINO demo: the server and five receivers with simulated radios, on this PC.
# No SDR, domain name or installation is needed.   Run:  ./run-demo.sh   (Ctrl+C stops it)
set -euo pipefail
cd "$(dirname "$0")/.."

# ---- Folder, certificate and settings, all of them temporary ----
ROOT=$PWD
PORT=${PORT:-8443}
PY=${PYTHON:-python3}
$PY -c "import numpy, aiohttp, requests" 2>/dev/null || {
    echo "First run: sudo apt install python3-numpy python3-aiohttp python3-requests openssl"
    exit 1
}
DIR=$(mktemp -d)
trap 'trap - EXIT; kill $(jobs -p) 2>/dev/null || true; wait; rm -rf "$DIR"' EXIT
trap 'exit 0' INT TERM
export PYTHONDONTWRITEBYTECODE=1
openssl req -x509 -newkey rsa:2048 -nodes -keyout "$DIR/key.pem" -out "$DIR/cert.pem" -days 30 \
    -subj /CN=localhost -addext "subjectAltName=DNS:localhost" 2>/dev/null
cat >"$DIR/server.conf" <<EOF
[website]
name = DEMO
title = RINO - Repeater Input Network Observatory
[network]
listen = 127.0.0.1
port = $PORT
tls_cert = $DIR/cert.pem
tls_key = $DIR/key.pem
[storage]
directory = $DIR
min_free_gb = 0.5
max_gb = 2
[map]
circle_miles = 2
EOF

# Runs rino-ctl for the demo's server.
# Globals: ROOT, PY, DIR
# Arguments: those of rino-ctl
ctl() { PYTHONPATH=$ROOT/server $PY -m rino_server.ctl -c "$DIR/server.conf" "$@"; }

# ---- Users ----
echo "demo-password" | ctl user add demo --admin >/dev/null
echo "demo-password" | ctl user add super --superuser >/dev/null
# Super Admins and Super Users always need an authenticator app. So that you can start at once, the demo's
# users already have one: this prints its codes instead of a phone.
KEY=GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ
$PY - "$DIR/rino.db" "$KEY" <<'PYTHON'
import sqlite3, sys
db = sqlite3.connect(sys.argv[1])
db.execute("UPDATE users SET mfa_secret=? WHERE name IN ('demo', 'super')", (sys.argv[2],))
db.commit()
PYTHON

# Computes the code that an authenticator app would show now.
# Globals: ROOT, PY, KEY
# Outputs: six digits
code() { PYTHONPATH=$ROOT/server $PY -c "import sys,time; from rino_server.accounts import totp; print(totp(sys.argv[1], int(time.time()//30)))" "$KEY"; }
echo "demo-password" | ctl user add viewer >/dev/null

# ---- The server ----
(PYTHONPATH=$ROOT/server exec $PY -m rino_server.ctl -c "$DIR/server.conf" serve) &
SERVER=$!
sleep 2

# Adds a site to the server and starts its receiver, with two simulated radios. Every 40 s: 70 cm for 12 s,
# and 2 m for 12 s starting 3 s later, so they overlap.
# Globals: DIR, PORT, STATUS_PORT, ROOT, PY
# Arguments: number, latitude, longitude, SNR on 70 cm, SNR on 2 m, frequency error of its SDRs in ppm. An SNR of -40 means that it does not hear
#     it
site() {
    local id=SAMPLE-$1 token
    token=$(ctl receiver add "$id" "--position=$2,$3" | sed -n 's/^token = //p')
    cat >"$DIR/$id.conf" <<EOF
[site]
id = $id
name = Sample Location $1
latitude = $2
longitude = $3
clock = trusted
status_page = $([ "$1" = 3 ] && echo yes || echo no)
status_port = ${STATUS_PORT:-8453}
[server]
url = https://localhost:$PORT
token = $token
ca_file = $DIR/cert.pem
[recording]
directory = $DIR/$id
[sdr1]
driver = sim
frequency = 441.625
ctcss = 162.2
sim_period = 40
sim_delay = 5
sim_length = 12
sim_snr = $4
sim_radios = 4
sim_error = $6
[sdr2]
driver = sim
frequency = 144.610
ctcss = 162.2
sim_period = 40
sim_delay = 8
sim_length = 12
sim_snr = $5
sim_radios = 4
sim_error = $6
EOF
    (PYTHONPATH=$ROOT/receiver exec $PY -m rino_receiver -c "$DIR/$id.conf" >"$DIR/$id.log" 2>&1) &
}
# The levels are those of two imaginary transmitters, by the usual rule for distance plus
# random terrain: 70 cm at 40.828, -73.062 and 2 m at 40.893, -73.075.
site 1 40.949 -73.094 -40 19 0.4
site 2 40.877 -72.946 13 -40 -1.2
site 3 40.851 -73.010 22 13 0.9
site 4 40.856 -73.089 14 -40 2.1
site 5 40.808 -73.049 37 24 -0.6
# 3.2: a car with a mobile client. Its GPS is a pretend one, and it hears only the 70 cm transmitter.
GPS_PORT=${GPS_PORT:-29470}
(exec $PY demo/fake-gpsd.py "$GPS_PORT") &
TOKEN=$(ctl receiver add SAMPLE-CAR --mobile | sed -n 's/^token = //p')
cat >"$DIR/CAR.conf" <<EOF
[site]
id = SAMPLE-CAR
name = Sample Car
clock = trusted
status_page = yes
status_port = $((${STATUS_PORT:-8453} + 1))
[gps]
enabled = yes
port = $GPS_PORT
[trail]
password = demo-password
[server]
url = https://localhost:$PORT
token = $TOKEN
ca_file = $DIR/cert.pem
[recording]
directory = $DIR/CAR
[sdr1]
driver = sim
frequency = 441.625
ctcss = 162.2
sim_period = 40
sim_delay = 5
sim_length = 12
sim_snr = 34
sim_radios = 4
sim_drive = 18
EOF
(PYTHONPATH=$ROOT/receiver exec $PY -m rino_receiver -c "$DIR/CAR.conf" >"$DIR/CAR.log" 2>&1) &
# An invented past, so that the Devices page has something to show: 30 days of heartbeats, with two
# outages and a reboot.
$PY - "$DIR/rino.db" <<'PYTHON'
import sqlite3, sys, time
db, now = sqlite3.connect(sys.argv[1], timeout=20), int(time.time() // 300)
away = {("SAMPLE-2", 6): range(100, 190), ("SAMPLE-4", 17): range(0, 288), ("SAMPLE-4", 16): range(200, 288)}
for site in ("", "SAMPLE-1", "SAMPLE-2", "SAMPLE-3", "SAMPLE-4", "SAMPLE-5"):
    db.executemany("INSERT OR IGNORE INTO heartbeats VALUES(?,?,20)", [
        (site, s) for s in range((now // 288 - 29) * 288, now)
        if s % 288 not in away.get((site, now // 288 - s // 288), ())])
db.execute("INSERT INTO device_events(time,site_id,kind,detail) VALUES(?,'SAMPLE-2','reboot',"
           "'the computer was started again, 40 seconds ago')", (now * 300 - 7200,))
db.commit()
PYTHON

# ---- What to open, and the codes until Ctrl+C ----
cat <<EOF

The demo is running, with simulated radios and an invented past of 30 days. Open  https://localhost:$PORT
Your browser warns about the demo's own certificate: choose to continue.
    Read only:    viewer   password: demo-password
    Super User:   super    password: demo-password   and the newest code printed below
    Super Admin:  demo     password: demo-password   and the newest code printed below
Status page of the client SAMPLE-3, without a login:  https://localhost:${STATUS_PORT:-8453}
The one of the car, with its trail behind demo-password:  https://localhost:$((${STATUS_PORT:-8453} + 1))
A simulated transmission starts within 40 seconds. When it has ended, click it in the list
to see the estimated area. The imaginary transmitters are at 40.828, -73.062 (70 cm) and
40.893, -73.075 (2 m). Press Ctrl+C to stop.
EOF
while kill -0 "$SERVER" 2>/dev/null; do
    echo "Code for super and demo: $(code)"
    sleep $((31 - $(date +%-S) % 30)) &
    wait $!
done
