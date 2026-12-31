# Adding a receiver, on one page

Two people do it together: a **Super Admin** of the website, and the **operator** at the site. A phone call at the end helps.

![Flow chart: who does what, and what is shared](add-a-receiver.svg)

## What you share

| What | From, to | How |
|---|---|---|
| **Site name and channels** (frequencies with tones) | Operator to Super Admin | Any way |
| **The line** | Super Admin to operator | Email or text, only to that person. It works once, for one site ID, for 7 days unless chosen otherwise |
| **The code** | Operator to Super Admin | Best by phone, so that you know who is speaking |

**Never share** a token, a password or a code of an authenticator app. Nobody needs them for this: the receiver makes its own token, and it never leaves that computer.

## What you need

- **Super Admin:** a login, and the authenticator app.
- **Operator:** a computer with Ubuntu 26.04 or later, or a Raspberry Pi with that or Raspberry Pi OS (Debian 13 or later), and `sudo` rights, internet access, the SDRs with their antennas, and the position of the antenna. For a HackRF: a PC, not a Raspberry Pi. No login for the website is needed.

**A receiver in a car:** the same way, but choose **Mobile** under **Add a receiver**. The operator plugs in a USB GPS, too, and there is no position to check: [MOBILE.md](MOBILE.md).

## If something goes wrong

| What | Who | Do this |
|---|---|---|
| The operator installed before there was a line | Super Admin | Look under **Clients without an invitation**, compare the code, accept. If that list is turned off (**Access**), make an invitation |
| The invitation was used, has ended, or is for another site ID | Super Admin | Make a new one with **Add a receiver** |
| RINO is installed already, and there is a new invitation | Operator | `sudo rino-receiver --join --invite CODE` |
| "Exists already: needs an invitation" | Super Admin | A known site is only replaced with an invitation: click **Invite** |
| The codes differ | Super Admin | **Refuse.** Ask the operator what the receiver shows |
| It was refused by mistake | Operator | `sudo rino-receiver --join` |
| The server could not be reached | Nobody | The receiver asks again by itself |

More: [INSTALL-CLIENT.md](INSTALL-CLIENT.md), [INSTALL-SERVER.md](INSTALL-SERVER.md).
