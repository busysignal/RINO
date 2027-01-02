# Install a mobile client

A mobile client is a receiver in a car: a computer with 1 to 3 SDRs, a USB GPS receiver, and mobile data. It works like a fixed client ([INSTALL-CLIENT.md](INSTALL-CLIENT.md)), except for what is on this page. New in 3.2.

**The server must have 3.2.0 or later.** An earlier one refuses mobile clients.

## 1. What is shown, sent and kept

| | |
|---|---|
| **On the map** | One small orange diamond for each recording, where the signal was strongest. It pulses while the signal is on the air. The diamonds are those of the list beside the map and follow its filters. Without a filter: the last 24 hours |
| **When a recording is opened** | The way during the recording, with a point about every 2 seconds. Big and dark points: strong signal |
| **Never on the map** | Where the car is or was between recordings |
| **Sent to the server** | With each report of a signal: position and signal strength, in real time, while it lasts. Between signals the client only says that it is online and whether its GPS works, **not where it is** |
| **Kept in the car** | A trail: time, position and speed every 2.5 seconds, for 30 days |
| **The trail goes to the server** | Only when somebody presses a button: section 5 |

![The way during a recording](../demo/demo-12-mobile.png)

**Who sees it:** only Super Admins and Super Users. For everybody else (Read only, the shared password, the link to the map) mobile receivers do not exist: no diamond, no name in a list, no recording, and no transmission that only the car heard.

**Not used yet:** readings of mobile clients do not count for the estimated area. That is planned for a later version, after tests with real drives.

## 2. What you need

- **Computer:** a laptop with Ubuntu 26.04 or later, or a Raspberry Pi 4 or 5 with that or Raspberry Pi OS from Debian 13 on (64-bit). For a HackRF: a laptop, not a Raspberry Pi.
- **GPS:** a USB GPS receiver that Linux shows as a serial port. Nearly all do, for example those with a u-blox chip. It needs a view of the sky: on the roof or behind the windshield.
- **SDRs** with antennas for the car, as at a fixed site.
- **Mobile data.** There is no upload limit in the settings of a mobile client.
- **Power that lasts.** RINO expects the power to go without warning: recordings are saved every 2 seconds, each point of the trail at once, and what was interrupted is finished and uploaded after the next start. A memory card can still be damaged by it. An SSD, or a power supply that shuts the computer down properly, is safer.

## 3. Install

1. **Super Admin:** on the **Admin** page, under **Add a receiver**, choose **Mobile, in a car with a GPS**, fill in the rest, and send the line to the operator.
2. **Operator:** plug in SDRs and GPS, and run the line. If you have none yet:

```
curl -fsSL https://raw.githubusercontent.com/busysignal/RINO/main/install-mobile.sh | sudo bash
```

3. **Super Admin:** compare the code and click **Accept**, as for every receiver. There is no position to check.

Besides what every client gets, the installer sets up **gpsd**, which reads the GPS, and **chrony**, which sets the clock.

It asks the same as for a fixed client, except:

| Question | |
|---|---|
| **GPS receiver** | It lists the serial ports on USB and says which one is a GPS. If it cannot tell, choose one. **Not plugged in?** Plug it in and press Enter, or type `manual` and enter port and speed, such as `/dev/ttyUSB0` and `9600`, or `skip` |
| **A position by hand?** | For as long as the GPS gives none. Recordings made with it are marked as such |
| **Password** | For the page with position and trail, at least 8 characters. Without one there is no such page |

Nothing is asked about mobile data and a position. The options are the same, too. `--position` is then the position by hand.

**A fixed client becomes a mobile one:** run the mobile installer on it, with a new invitation for a mobile receiver. The settings of the SDRs stay. The server treats it as mobile only after somebody has accepted it again.

**Update:** `sudo rino-update`, as always ([UPDATE.md](UPDATE.md)). A mobile client stays one.

## 4. In the car

Nothing has to be operated: RINO starts with the computer. To look, open the client's own page on a phone that is in the same network, such as the phone's or router's Wi-Fi:

```
https://IP-OF-THE-CLIENT:8443
```

Without a password it shows whether GPS, connection and SDRs work. The position is behind **Position and trail**, with the password. After several wrong passwords the page makes you wait.

| GPS shows | Meaning |
|---|---|
| **Working** | Recordings get their position |
| **Lost for now** | The last reading is more than 10 seconds old, for example in a tunnel. Recording and upload go on. The recording is shown at the last place that is known, with a white diamond and a note how old it is |
| **Typed position** | The GPS has not given a position since the start. The one from the settings is used |
| **None** | Neither. Recordings are uploaded, but have no place on the map |

**Do not operate the page while you drive.**

**Without mobile data** everything is recorded and waits. It is uploaded as soon as there is a connection.

**The clock** is set from the internet, and without internet from the GPS. That is good to some tenths of a second, which is enough to match recordings with those of other sites.

## 5. The trail

| Where | How | Who |
|---|---|---|
| On the client's page, **Position and trail** | Download each day as GPX (for map programs) or CSV, or **Upload the trail to the server** | Whoever has the password |
| On the website, **Devices**, open the receiver | **Ask for the trail.** It comes when the car is online the next time | Super Admins |
| On the website, **Devices**, open the receiver | Download what was uploaded, as GPX or CSV | Super Admins and Super Users. Each download is in the log |

The server deletes a trail 30 days after it came. Trails are not part of the server's backup. Days are counted in UTC.

**A trail shows where a person was.** Tell the drivers that it is kept, and who can ask for it.

## 6. Settings

In `/etc/rino/receiver.conf`, each with its explanation. After a change: `sudo systemctl restart rino-receiver`.

| Setting | |
|---|---|
| `[gps] device`, `speed` | Port and speed, or `auto`. These two are for gpsd: after a change run `sudo rino-update client` instead |
| `[gps] host`, `port` | Where gpsd listens |
| `[gps] latitude`, `longitude` | The position by hand |
| `[gps] old_seconds` | From when on a reading counts as lost: 10 |
| `[trail] password` | Set it with `sudo rino-update client --setup`: then the file does not hold it in readable form |
| `[trail] every_seconds`, `keep_days` | 2.5 and 30 |
| `[upload] cellular`, `daily_limit_gb` | `yes` and `0`, which means no limit |

On the server: `[receivers] trail_keep_days` in `/etc/rino/server.conf`.

## 7. When something does not work

| What | Do this |
|---|---|
| "gpsd does not answer" | `systemctl status gpsd` |
| "no GPS receiver is connected" | `ls /dev/ttyACM* /dev/ttyUSB*`. If the port is there, enter it as `device`, then `sudo rino-update client` |
| "no position: the antenna needs a clear view of the sky" | Wait some minutes outdoors. After weeks without use it takes longer |
| Test everything | `sudo systemctl stop rino-receiver`, `sudo rino-receiver --check`, then start it again. `cgps` shows what gpsd receives, after `sudo apt install gpsd-clients` |
| Does the clock follow the GPS? | `chronyc sources` shows a line with `GPS` |
| "this receiver was accepted as a fixed one" | It needs an invitation for a mobile receiver, and to be accepted again |

**Not tested yet:** real GPS receivers, a real car, a Raspberry Pi, and setting the clock from a GPS. The tests use the real gpsd with a pretend GPS, from which gpsd gives no time to chrony.
