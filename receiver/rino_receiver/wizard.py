"""2.1: sets up a client by asking.

Run by install.sh as root, before anything is installed, so it uses only what Python brings itself.
It finds the SDRs, asks what each shall listen to, makes the token, and writes receiver.conf.

    python3 -m rino_receiver.wizard ready CONF          is this settings file complete?
    python3 -m rino_receiver.wizard ask ...             asks, and writes a new settings file
    python3 -m rino_receiver.wizard join CONF           asks the server to accept this client, and waits
    python3 -m rino_receiver.wizard list                shows the SDRs that are connected
"""

import argparse
import configparser
import getpass
import glob
import json
import os
import re
import shutil
import socket
import ssl
import stat
import subprocess
import sys
import time
import urllib.error
import urllib.request

from . import __version__
from . import gps, joining
from .config import MAX_SDRS, SPEEDS, ConfigError, coordinate, load
from .joining import code, token_hash

# USB numbers of RTL2832U receivers, as in the rtl-sdr library.
RTL = {
    "0bda": "2832 2838",
    "0413": "6680 6f0f",
    "0458": "707f",
    "0ccd": "00a9 00b3 00b4 00b5 00b7 00b8 00b9 00c0 00c6 00d3 00d7 00e0",
    "1554": "5020",
    "15f4": "0131 0133",
    "185b": "0620 0650 0680",
    "1b80": "d393 d394 d395 d397 d398 d39d d3a4 d3a8 d3af d3b0",
    "1d19": "1101 1102 1103 1104",
    "1f4d": "a803 b803 c803 d286 d803",
}
HACKRF = {("1d50", "6089"), ("1d50", "604b"), ("1d50", "cc15")}
OTHERS = {
    ("1d50", "60a1"): "Airspy",
    ("03eb", "800c"): "Airspy HF+",
    ("0403", "601f"): "LimeSDR",
    ("1d50", "6108"): "LimeSDR",
    ("0456", "b673"): "PlutoSDR",
}
# what the first two SDRs listen to, unless something else is entered
FIRST = ("441.625", "144.610")
TONE = "162.2"
FQDN = r"([A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z][A-Za-z0-9-]*[A-Za-z0-9]"


class Stop(Exception):
    """Ends the installation with a reason."""


# ---- finding SDRs ----


def detect(root="/sys"):
    """The SDRs on USB: [{kind, driver, serial, name, port}].

    Read from the kernel, so no driver is needed.
    """
    found = []
    for path in sorted(glob.glob(root + "/bus/usb/devices/*")):

        def word(name, path=path):
            """Reads one property of a USB device.

            Args:
                name: Name of the file in its folder.
                path: Path of the file.

            Returns:
                The text, or nothing if there is no such property.
            """
            try:
                with open(os.path.join(path, name), errors="replace") as fh:
                    return fh.read().strip()
            except OSError:
                return ""

        usb = (word("idVendor").lower(), word("idProduct").lower())
        if usb[1] and usb[1] in RTL.get(usb[0], "").split():
            kind, driver = "RTL-SDR", "rtlsdr"
        elif usb in HACKRF:
            kind, driver = "HackRF", "hackrf"
        elif usb in OTHERS or usb[0] == "1df7":
            kind, driver = OTHERS.get(usb, "SDRplay"), None  # needs SoapySDR and settings by hand
        else:
            continue
        # 2.6.1: maker, product and serial number share a small memory in an RTL-SDR: 32 characters.
        room = 32 - len(word("manufacturer")) - len(word("product"))
        name = " ".join(dict.fromkeys(f"{word('manufacturer')} {word('product')}".split()))
        found.append(
            {
                "kind": kind,
                "driver": driver,
                "serial": word("serial"),
                "name": name,
                "port": os.path.basename(path),
                "room": max(min(room, 30), 1),
            }
        )
    return found


def describe(s):
    """Describes an SDR in one line.

    Args:
        s: The SDR, as a dictionary.

    Returns:
        The text.
    """
    return (
        f"{s['kind']}"
        + (f" ({s['name']})" if s["name"] else "")
        + f", serial {s['serial'] or 'none'}, USB port {s['port']}"
    )


def twins(sdrs):
    """RTL-SDRs that cannot be told apart, because they share a serial number or have none."""
    rtl = [s for s in sdrs if s["driver"] == "rtlsdr"]
    same = [s for s in rtl if sum(t["serial"] == s["serial"] for t in rtl) > 1]
    return same or [s for s in rtl if not s["serial"] and len(rtl) > 1]


# ---- asking ----


def ask(question, default="", check=None):
    """Asks until the answer passes check, which returns the value to use or raises ValueError."""
    while True:
        try:
            answer = input(f"{question}{f' [{default}]' if default else ''}: ").strip() or default
        except EOFError:
            raise Stop("nobody can answer here") from None
        try:
            return check(answer) if check else answer
        except (ValueError, ConfigError) as e:
            print(f"  {e}")


def yes(question, default=True):
    """Asks a question that is answered with yes or no.

    Args:
        question: The question.
        default: What Enter means.

    Returns:
        True or False.
    """

    def check(a):
        """Accepts y, yes, n and no.

        Args:
            a: The answer as typed.

        Returns:
            True or False.
        """
        if a.lower() in ("y", "yes", "n", "no"):
            return a.lower().startswith("y")
        raise ValueError("Please answer y or n.")

    return ask(
        f"{question} [{'Y/n' if default else 'y/N'}]",
        "",
        lambda a: check(a or ("y" if default else "n")),
    )


def site_id(a):
    """Checks a site ID.

    Args:
        a: The answer as typed.

    Returns:
        It in capital letters.

    Raises:
        ValueError: If it cannot be one.
    """
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9-]{1,31}", a.upper()):
        raise ValueError("2 to 32 letters, digits and dashes, please, such as NORTH-01.")
    return a.upper()


def plain(a):
    """Checks a name.

    Args:
        a: The answer as typed.

    Returns:
        The name.

    Raises:
        ValueError: If it is empty, too long, or has characters that a settings file cannot hold.
    """
    if not a or len(a) > 80 or re.search(r"[#\r\n]", a):
        raise ValueError("1 to 80 characters without #, please.")
    return a


def place(letters, limit, what):
    """Makes a check for a latitude or longitude.

    Args:
        letters: The two letters allowed, such as NS.
        limit: Largest number of degrees.
        what: Its name, for the message.

    Returns:
        A function that returns the text if it is a coordinate.
    """

    def check(a):
        """Checks one coordinate.

        Args:
            a: The answer as typed.

        Returns:
            The text as typed.

        Raises:
            ConfigError: If it is not a coordinate.
        """
        coordinate(a, what, limit, letters)
        return a

    return check


def frequencies(a):
    """Checks frequencies in MHz.

    Args:
        a: The answer as typed.

    Returns:
        Them, separated by commas.

    Raises:
        ValueError: If one is wrong.
    """
    values = [v for v in a.replace(",", " ").split()]
    if not values or any(
        not re.fullmatch(r"\d{1,4}(\.\d{1,6})?", v) or not 1 <= float(v) <= 6000 for v in values
    ):
        raise ValueError("Frequencies are in MHz, such as 441.625, or several with commas.")
    return ", ".join(values)


def tones(a):
    """Checks CTCSS tones in Hz.

    Args:
        a: The answer as typed.

    Returns:
        Them, separated by commas.

    Raises:
        ValueError: If one is wrong.
    """
    values = [v for v in a.replace(",", " ").split()]
    if not values or any(
        not re.fullmatch(r"\d{2,3}(\.\d)?", v) or not 60 <= float(v) <= 260 for v in values
    ):
        raise ValueError("A tone is in Hz, from 60 to 260, such as 162.2.")
    return ", ".join(values)


def gigabytes(a):
    """Checks the daily limit for uploads.

    Args:
        a: The answer.

    Returns:
        The number, as text.

    Raises:
        ValueError: With what to enter instead.
    """
    try:
        n = float(a.replace(",", "."))
    except ValueError:
        n = -1
    if n != 0 and not 0.05 <= n <= 10000:
        raise ValueError("enter a number such as 5, or 0 for no limit")
    return f"{n:g}"


def token_text(a):
    """Checks a token. Nothing is right, too: then one is made.

    Args:
        a: The answer as typed.

    Returns:
        The token, or nothing.

    Raises:
        ValueError: If it cannot be a token.
    """
    if a and not re.fullmatch(r"[A-Za-z0-9_-]{30,100}", a):
        raise ValueError(
            "That is not a token. Copy it again, or press Enter to have one made here."
        )
    return a


# ---- dongles that share a serial number ----


def give_serials(sdrs, root):
    """Writes different serial numbers into RTL-SDR dongles.

    One dongle at a time is connected, so that nothing can be mixed up.
    """
    same = twins(sdrs)
    print(
        f"\n{len(same)} RTL-SDR dongles have the same serial number ({same[0]['serial'] or 'none'}), so RINO cannot\n"
        "tell them apart. RINO can write a new number into the memory of each dongle. That is harmless and stays."
    )
    if not yes("Do that now?"):
        raise Stop(
            "give each dongle its own serial number first: README.md, section 4.2. Then run the installer again"
        )
    if not shutil.which("rtl_eeprom"):
        print("== Installing Ubuntu's package rtl-sdr, which can write serial numbers")
        subprocess.run(
            ["apt-get", "install", "-y", "-q", "rtl-sdr"], check=True, stdin=subprocess.DEVNULL
        )
    subprocess.run(["modprobe", "-r", "dvb_usb_rtl28xxu"], capture_output=True, check=False)
    rtl = [s for s in sdrs if s["driver"] == "rtlsdr"]
    for i in range(1, len(rtl) + 1):
        while True:
            input(
                f"\nDongle {i} of {len(rtl)}: unplug all RTL-SDR dongles but this one, wait 2 seconds, "
                "and press Enter. "
            )
            now = [s for s in detect(root) if s["driver"] == "rtlsdr"]
            if len(now) == 1:
                break
            print(f"  I see {len(now)} RTL-SDR dongles now, not 1.")
        serial = ask(
            "  Its new serial number. Write it on the dongle, too",
            f"RINO{i:04d}",
            serial_text(now[0]["room"]),
        )
        r = subprocess.run(
            ["rtl_eeprom", "-d", "0", "-s", serial],
            input="y\n",
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        # Its exit status says nothing: it is 0 or 1 whether the number was written or not.
        if "successfully written" not in (r.stdout + r.stderr).lower():
            reason = (r.stderr.strip().splitlines() or ["no reason given"])[-1]
            raise Stop("the serial number could not be written: " + reason)
        print("  Written.")
    while True:
        input(
            "\nNow unplug the last one too, then plug in all of them, wait 5 seconds, and press Enter. "
        )
        now = detect(root)
        if len([s for s in now if s["driver"] == "rtlsdr"]) == len(rtl) and not twins(now):
            return now
        print("  I see:", *[f"\n    {describe(s)}" for s in now] or ["nothing"])
        if not yes("  That is not right yet. Look again?"):
            raise Stop("the dongles still cannot be told apart")


def serial_text(room):
    """Makes a check for a new serial number.

    Args:
        room: How many characters this dongle can store.

    Returns:
        A function that returns the serial number, or raises ValueError.
    """

    def check(a):
        """Checks one serial number.

        Args:
            a: The answer as typed.

        Returns:
            The serial number.

        Raises:
            ValueError: If the dongle could not store it.
        """
        if not re.fullmatch(rf"[A-Za-z0-9_-]{{1,{room}}}", a):
            raise ValueError(
                f"1 to {room} letters, digits and dashes, please. This dongle has no room for more, so a "
                "whole GUID does not fit."
            )
        return a

    return check


# ---- choosing SDRs ----


def missing(sdrs, old):
    """Serial numbers in the settings file that are not connected, although other SDRs are."""
    here = {(s["driver"], s["serial"]) for s in sdrs}
    gone = [
        (d, serial)
        for d, serial in old
        if serial
        and d in ("rtlsdr", "hackrf")
        and (d, serial) not in here
        and not any(h[0] == d and h[1].startswith(serial) for h in here)
    ]
    return (
        gone if [s for s in sdrs if s["driver"] and (s["driver"], s["serial"]) not in old] else []
    )


def usual(sdrs, old, wanted=()):
    """Finds what to propose for each SDR.

    That is what it did before, or by its serial number, or the first free band. A new SDR
    is offered what one that is no longer connected did. 2.8: what the line from the website says comes
    before all that.

    Args:
        sdrs: What is connected.
        old: The present settings, from old_sdrs().
        wanted: [(frequency, tone), ...] from --channels.

    Returns:
        {USB port: (frequency, tone)}.
    """
    first = list(wanted) or [(f, TONE) for f in FIRST]
    if wanted:
        old = {k: v for k, v in old.items() if (v["frequency"], v["ctcss"]) in wanted}
    free = [(old[k]["frequency"], old[k]["ctcss"]) for k in missing(sdrs, old)]
    free, out = free + [x for x in first if x[0] not in [y[0] for y in free]], {}
    for s in sdrs:
        o = old.get((s["driver"], s["serial"]))
        name = s["serial"].upper()
        band = FIRST[0] if name.startswith("70CM") else FIRST[1] if name.startswith("2M") else None
        out[s["port"]] = (
            (o["frequency"], o["ctcss"])
            if o
            else (band, TONE)
            if (band, TONE) in free
            else (None, TONE)
        )
        free = [x for x in free if x[0] != out[s["port"]][0]]
    for port, (f, t) in out.items():
        if f is None:
            out[port] = free.pop(0) if free else ("", t)
    return out


def choose(sdrs, old, auto, most=MAX_SDRS, wanted=()):
    """Which SDRs are used, and for what.

    Returns [{driver, device, frequency, ctcss, ...}], at most as many as [site] max_sdrs says.
    """
    ready, by_hand = [s for s in sdrs if s["driver"]], [s for s in sdrs if not s["driver"]]
    print(f"\nSDRs found: {len(sdrs) or 'none'}")
    for i, s in enumerate(ready, 1):
        print(f"  {i}. {describe(s)}")
    for s in by_hand:
        print(
            f"  -  {describe(s)}: works through SoapySDR, and must be set up by hand (README.md, section 1)"
        )
    known, out = usual(ready, old, wanted), []
    if ready and not auto:
        print(
            "\nIs that right? Enter = yes, n = do not use this SDR, c = change frequency or tone,\n"
            "? = find out which dongle is which."
        )
    for i, s in enumerate(ready, 1):
        f, t = known[s["port"]]
        if len(out) == most:
            print(f"  RINO uses at most {most} SDRs, so number {i} is left out.")
            continue
        if auto:
            if not f:
                print(f"  Number {i} is left out: there is no frequency for it.")
                continue
        else:
            what = f"\n{i}. {s['kind']}, serial {s['serial'] or 'none'}: "
            while True:
                a = ask(
                    f"{what}{f} MHz, tone {t} Hz [Y/n/c/?]" if f else f"{what}use it? [y/N/?]"
                ).lower()
                if a != "?":
                    break
                which()
            if a[:1] == "n" or not (a or f):
                continue
            if a[:1] == "c" or not f:
                f = ask(
                    "   Frequency in MHz: the repeater's INPUT. Several with commas",
                    f,
                    frequencies,
                )
                t = ask("   CTCSS tone in Hz", t, tones)
        out.append(
            {
                "driver": s["driver"],
                "device": s["serial"],
                "frequency": f,
                "ctcss": t,
                "kind": s["kind"],
                "port": s["port"],
                **{
                    k: v
                    for k, v in old.get((s["driver"], s["serial"]), {}).items()
                    if k
                    in (
                        "ppm",
                        "gain",
                        "squelch_db",
                        "lna_gain",
                        "vga_gain",
                        "amp",
                        "sample_rate",
                        "iq_rate",
                    )
                },
            }
        )
    return out


def channels(text):
    """2.8: reads --channels, such as 441.625:162.2,144.61:162.2.

    Args:
        text: The text, or nothing.

    Returns:
        [(frequency, tone), ...], as text for the settings file.

    Raises:
        Stop: If it is something else.
    """
    out = []
    for part in filter(None, (p.strip() for p in text.split(","))):
        f, _, t = part.partition(":")
        try:
            out.append((frequencies(f), tones(t or TONE)))
        except (ValueError, ConfigError) as e:
            raise Stop(f"{e} (--channels)") from None
    return out


def which(root="/sys"):
    """Finds out which dongle is which: a person unplugs one, and the program names it.

    Args:
        root: Where to look, for tests.
    """
    before = {s["port"]: s for s in detect(root)}
    input("  Unplug ONE dongle, wait 2 seconds, and press Enter. ")
    gone = [s for p, s in before.items() if p not in {x["port"] for x in detect(root)}]
    print("  You unplugged: " + (", ".join(describe(s) for s in gone) or "none that I know"))
    input("  Plug it in again at the same place, wait 2 seconds, and press Enter. ")


# ---- the settings file ----


def put(text, section, values):
    """Sets keys in one section, and leaves all comments as they are.

    A key that is missing goes to the top.
    """
    head = re.search(rf"^\[{section}\][^\n]*\n", text, re.M)
    if not head:
        text = text.rstrip("\n") + f"\n\n\n[{section}]\n"
        head = re.search(rf"^\[{section}\][^\n]*\n", text, re.M)
    end = re.compile(r"^\[", re.M).search(text, head.end())
    body, rest = (
        text[head.end() : end.start() if end else len(text)],
        text[end.start() :] if end else "",
    )
    new = ""
    for k, v in values.items():
        line = f"{k} = {v}".rstrip()
        body, n = re.subn(rf"^{k} *=.*$", lambda _, line=line: line, body, count=1, flags=re.M)
        new += "" if n else line + "\n"
    return text[: head.end()] + new + body + rest


def old_sdrs(path):
    """What each SDR did in the present settings file, by driver and serial number."""
    cp = configparser.ConfigParser(inline_comment_prefixes=("#",), interpolation=None)
    try:
        cp.read(path, encoding="utf-8")
    except (configparser.Error, OSError, UnicodeDecodeError):
        return {}
    out = {}
    for s in cp.sections():
        if (
            re.fullmatch(r"sdr\d+", s)
            and cp[s].get("frequency")
            and cp[s].get("driver")
            and cp[s].get("enabled", "yes").strip().lower() not in ("no", "off", "false", "0")
        ):
            driver = {"nooelec": "rtlsdr", "rtl-sdr": "rtlsdr"}.get(
                cp[s]["driver"].lower(), cp[s]["driver"].lower()
            )
            out[(driver, cp[s].get("device", "").strip())] = {"ctcss": TONE, **dict(cp[s])}
    return out


def write(text, a, sdrs):
    """Puts the answers into the text of a settings file.

    Args:
        text: The settings file so far.
        a: The answers about site and server.
        sdrs: The chosen SDRs.

    Returns:
        The new text. All comments stay.
    """
    site = {"id": a["id"], "name": a["name"]}
    if a.get("gps"):  # 3.2: a mobile client
        text = put(text, "gps", {"enabled": "yes", **a["gps"]})
        if a.get("password") is not None:
            text = put(text, "trail", {"password": a["password"]})
    else:
        site.update(latitude=a["lat"], longitude=a["lon"])
    text = put(text, "site", site)
    text = put(text, "server", {"url": a["url"], "ca_file": a["ca"], "token": a["token"]})
    if a.get("invite"):  # 3.0
        text = put(text, "server", {"invite": a["invite"]})
    if a.get("upload"):
        text = put(text, "upload", a["upload"])
    # The chosen SDRs become [sdr1], [sdr2] and so on.
    for i, s in enumerate(sdrs, 1):
        keys = {
            "enabled": "yes",
            **{k: s[k] for k in ("driver", "device", "frequency", "ctcss")},
            "ppm": s.get("ppm", "0"),
            "squelch_db": s.get("squelch_db", "8"),
            "sample_rate": s.get("sample_rate", "auto"),
            "iq_rate": s.get("iq_rate", "24000"),
        }
        if s["driver"] == "hackrf":
            keys.update(
                lna_gain=s.get("lna_gain", "24"),
                vga_gain=s.get("vga_gain", "30"),
                amp=s.get("amp", "no"),
            )
        elif s["driver"] == "rtlsdr":
            keys["gain"] = s.get("gain", "32.8")
        text = put(text, f"sdr{i}", keys)
    # Sections that are left over are turned off.
    for name in re.findall(r"^\[(sdr\d+)\]", text, re.M):
        if int(name[3:]) > len(sdrs):
            text = put(text, name, {"enabled": "no"})
    return text


# ---- joining the server ----


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """3.0: a redirect would take the token along to another server."""

    def redirect_request(self, *args):
        """Follows none. The answer then counts as a refusal.

        Args:
            args: Not used.
        """
        return None


def call(url, ca, path, body=None, headers=None):
    """Returns (status, answer). A server that cannot be reached raises OSError."""
    trust = ssl.create_default_context(cafile=ca or None)
    hands = [urllib.request.HTTPSHandler(context=trust), NoRedirect] + (
        [urllib.request.ProxyHandler({})] if ca else []
    )
    r = urllib.request.Request(
        url + path,
        data=body and json.dumps(body).encode(),
        headers={
            "Content-Type": "application/json",
            "User-Agent": "rino/" + __version__,
            **(headers or {}),
        },
    )
    try:
        with urllib.request.build_opener(*hands).open(r, timeout=15) as answer:
            return answer.status, json.loads(answer.read(100000) or b"{}")
    except urllib.error.HTTPError as e:
        text = e.read(2000).decode(errors="replace")
        try:
            found = json.loads(text)
            return e.code, {"error": found["error"], "new_token": found.get("new_token") is True}
        except (ValueError, KeyError, TypeError, AttributeError):
            return e.code, {"error": text}


def invitation(text):
    """3.0: checks an invitation as typed.

    Args:
        text: The text.

    Returns:
        The invitation, in capitals.

    Raises:
        Stop: If it cannot be one.
    """
    text = text.strip().upper()
    if not re.fullmatch(r"[A-Z2-7]{4}(-[A-Z2-7]{4}){3}", text):
        raise Stop(
            "an invitation has four groups of four letters or digits, such as K7QF-2MXA-LQ4T-WBCD"
        )
    return text


def remember(path, invite):
    """3.0: writes an invitation into the settings file, so that the service can use it, too.

    Args:
        path: Path of receiver.conf.
        invite: The invitation as typed.

    Raises:
        Stop: If it is not one, or the file cannot be written.
    """
    invite = invitation(invite)
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
            was = os.fstat(fh.fileno())
        new = path + ".new"
        with open(
            os.open(new, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8"
        ) as fh:
            fh.write(put(text, "server", {"invite": invite}))
            fh.flush()
            os.fchown(fh.fileno(), was.st_uid, was.st_gid)
            os.fchmod(fh.fileno(), stat.S_IMODE(was.st_mode))
            os.fsync(fh.fileno())
        os.replace(new, path)
    except OSError as e:
        raise Stop(f"{path} cannot be written: {e.strerror}. Run it with sudo") from None


def join(path, wait_s, invite=""):
    """Asks the server to accept this client, unless its token works already.

    2.8: if the token was revoked or used before, a new one is made. The service takes it over by itself.

    Args:
        path: Path of receiver.conf.
        wait_s: How long to wait for a Super Admin.
        invite: 3.0: an invitation, instead of the one in the settings file.

    Returns:
        0 = accepted, 3 = still waiting.

    Raises:
        Stop: If the server cannot be reached or does not take the request.
    """
    cfg = load(path)
    if invite:  # as root, rino-receiver has written it into the settings file already
        cfg.invite = invitation(invite)

    def accepted():
        """Returns whether the server accepts the token now."""
        mine = {"X-Site-ID": cfg.site_id, "Authorization": "Bearer " + cfg.token}
        return call(cfg.url, cfg.ca_file, "/api/v1/hello", headers=mine)[0] == 200

    try:
        if accepted():
            print(f"The server accepts {cfg.site_id}.")
            return 0
        status, answer = call(cfg.url, cfg.ca_file, "/api/v1/enroll", joining.request(cfg))
        if status == 409 and answer.get("new_token"):
            cfg.token = joining.new_token()
            joining.write(cfg.rec_dir, cfg.token, "", cfg.token_in_file)
            print("The token of this client does not work any more, so it has made a new one.")
            status, answer = call(cfg.url, cfg.ca_file, "/api/v1/enroll", joining.request(cfg))
    except OSError as e:
        raise Stop(
            f"the server {cfg.url} cannot be reached, or this command may not write: "
            f"{getattr(e, 'reason', e)}"
        ) from None
    if status != 202:
        raise Stop(
            f"the server did not take the request: {str(answer.get('error', status)).rstrip('.')}"
            + (". It runs a version before 2.1: update it first" if status in (401, 404) else "")
        )
    print(
        f"\n   {cfg.site_id} has asked to join, and waits for approval. Its code is\n\n"
        f"          {code(cfg.site_id, token_hash(cfg.token))}\n\n"
        f"   Tell it to a Super Admin, who opens {cfg.url}/admin, compares it, and clicks Accept.\n"
    )
    if wait_s:
        print(
            "   Waiting. You can also press Ctrl+C: the client connects by itself once it is accepted. Until\n"
            "   then its status page shows the code.",
            flush=True,
        )
    until = time.monotonic() + wait_s
    try:
        while time.monotonic() < until:
            time.sleep(3)
            try:
                if accepted():
                    print("   Accepted.")
                    return 0
            except OSError:
                pass
    except KeyboardInterrupt:
        print()
    return 3


# ---- the whole conversation ----


def find_gps(root):
    """3.2: asks which GPS receiver to use, or how to go on without one.

    Args:
        root: Where to look for devices, for tests.

    Returns:
        {"device": ..., "speed": ...}, and whether one was found.
    """
    while True:
        found = gps.ports(root)
        for i, (port, what, sure) in enumerate(found, 1):
            print(f"  {i}. {port}: {what}" + (", a GPS receiver" if sure else ""))
        if len(found) == 1 and found[0][2] and yes("Use this GPS?"):
            return {"device": steady(found[0][0]), "speed": "auto"}, True
        if found:
            pick = ask(
                "Number of the GPS. Or: Enter = look again, manual = enter port and speed, skip = none now"
            ).lower()
            if pick.isdigit() and 1 <= int(pick) <= len(found):
                return {"device": steady(found[int(pick) - 1][0]), "speed": "auto"}, True
        else:
            print("  No GPS receiver is connected to USB.")
            pick = ask(
                "Plug it in and press Enter to look again. Or: manual = enter port and speed, skip = none now"
            ).lower()
        if pick == "manual":

            def port(v):
                """Checks a port.

                Args:
                    v: As typed.
                """
                if not re.fullmatch(r"/dev/[A-Za-z0-9._/-]{1,100}", v):
                    raise ValueError("A port looks like /dev/ttyUSB0 or /dev/ttyACM0.")
                return v

            def speed(v):
                """Checks a speed.

                Args:
                    v: As typed.
                """
                if v != "auto" and v not in SPEEDS:
                    raise ValueError(f"One of these: auto, {', '.join(SPEEDS)}.")
                return v

            return {
                "device": ask("Port of the GPS", "/dev/ttyUSB0", port),
                "speed": ask("Its speed in baud, or auto", "auto", speed),
            }, True
        if pick == "skip":
            return {"device": "auto", "speed": "auto"}, False


def test_gps(path, wait_s):
    """3.2: says whether the GPS works.

    Args:
        path: Path of receiver.conf.
        wait_s: How long to wait for a position.

    Returns:
        0 if there is a position, else 1.
    """
    here = gps.Gps(load(path))
    here.start()
    end = time.monotonic() + wait_s
    while time.monotonic() < end and not here.last:
        time.sleep(0.5)
    here.stopping.set()
    if here.last:
        print(f"  The GPS works: {here.last[0]:.5f}, {here.last[1]:.5f}")
        return 0
    print(f"  The GPS gives no position yet: {here.problem}.")
    print(
        "  That can take some minutes outdoors. RINO goes on looking. To test: sudo rino-receiver --check"
    )
    return 1


def steady(port):
    """3.2: returns a name for a port that stays the same when other devices are plugged in.

    Args:
        port: Such as /dev/ttyUSB0.
    """
    for name in sorted(glob.glob("/dev/serial/by-id/*")):
        if os.path.realpath(name) == port and re.fullmatch(r"[A-Za-z0-9._/-]{1,100}", name):
            return name
    return port


def ask_password(present):
    """3.2: asks for the password of the page with the trail.

    Args:
        present: Whether there is one already.

    Returns:
        What the settings file shall hold, or None to leave it as it is.
    """
    print(
        "\nThe page of this computer shows position and trail only with a password, at least 8 characters."
        + (" Enter = keep the present one." if present else " Enter = no such page.")
    )
    while True:
        try:
            one = getpass.getpass("Password: ")
            if not one:
                return None if present else ""
            if len(one) < 8:
                print("  At least 8 characters, please.")
            elif getpass.getpass("Once more: ") == one:
                return gps.scramble(one)
            else:
                print("  These were not the same.")
        except EOFError:
            raise Stop("nobody can answer here") from None


def converse(a):
    """Holds the whole conversation, and writes the new settings file.

    Args:
        a: The command line.

    Returns:
        0, or 4 if no SDR was chosen.

    Raises:
        Stop: If it cannot go on.
    """
    auto = a.auto
    with open(a.conf if os.path.exists(a.conf) else a.example, encoding="utf-8") as fh:
        # What is there already becomes the proposal.
        text = there = fh.read()
    if a.mobile and not re.search(
        r"^\[gps\]", text, re.M
    ):  # 3.2: a fixed client becomes a mobile one
        with open(a.example, encoding="utf-8") as fh:
            text = fh.read()
    old = old_sdrs(a.conf) if os.path.exists(a.conf) else {}
    cp = configparser.ConfigParser(inline_comment_prefixes=("#",), interpolation=None)
    try:
        cp.read_string(there)
    except configparser.Error as e:
        raise Stop(f"{a.conf} cannot be read: {e}") from None

    def present(section, key, *examples):
        """Reads a value of the present settings file.

        Args:
            section: Name of the section.
            key: Name of the setting.
            examples: Values of the example file, which count as empty.

        Returns:
            The value, or nothing.
        """
        value = cp.get(section, key, fallback="").strip()
        return "" if value in examples else value

    host = re.sub(r"[^A-Z0-9-]", "", socket.gethostname().split(".")[0].upper()).strip("-")[:32]
    default = {
        "id": a.id
        or present("site", "id", "SITE-01", "CAR-01")
        or (host if len(host) > 1 else "SITE-01"),
        "name": a.name or present("site", "name", "Example Hilltop", "Example Car"),
        "lat": present("site", "latitude", "0.0", "0"),
        "lon": present("site", "longitude", "0.0", "0"),
        "token": a.token or "",
    }
    if a.position:
        parts = a.position.split(",")
        if len(parts) != 2:
            raise Stop(
                "--position needs latitude and longitude with a comma, such as 40.949,-73.094"
            )
        default["lat"], default["lon"] = (p.strip() for p in parts)
    out = {
        "url": a.url or present("server", "url", "https://rino.example.org"),
        "ca": a.ca if a.url else present("server", "ca_file"),
    }
    if not out["url"]:
        raise Stop("the server's address is missing")
    if a.invite:
        out["invite"] = invitation(a.invite)
    most = int(present("site", "max_sdrs") or MAX_SDRS)
    wanted = channels(a.channels)
    # Site and position.
    lat, lon = place("NS", 90, "latitude"), place("EW", 180, "longitude")
    if auto:
        try:
            out.update(
                id=site_id(default["id"]),
                name=plain(default["name"] or default["id"]),
                lat="" if a.mobile else lat(default["lat"] or "-"),
                lon="" if a.mobile else lon(default["lon"] or "-"),
                token=token_text(default["token"]),
            )
        except (ValueError, ConfigError) as e:
            raise Stop(f"{e} (--id, --name, --position, --token)") from None
    else:
        print("\nThis site")
        # 2.8: what was given on the command line, as in the line from the website, is not asked again.
        try:
            out["id"] = site_id(a.id) if a.id else ""
            out["name"] = plain(a.name) if a.name else ""
        except (ValueError, ConfigError) as e:
            raise Stop(f"{e} (--id, --name)") from None
        out["id"] = out["id"] or ask(
            "Site ID, short and unique: letters, digits, dashes", default["id"], site_id
        )
        out["name"] = out["name"] or ask("Name on the map", default["name"] or out["id"], plain)
        print(f"  {out['id']}, {out['name']}")
        if not a.mobile:
            print(
                "Position of the ANTENNA, such as 40.94900 or 40 56.940 N. Without a letter, west and south are\n"
                "negative."
            )
            given = a.position and (default["lat"], default["lon"])
            out["lat"] = lat(given[0]) if given else ask("Latitude", default["lat"], lat)
            out["lon"] = lon(given[1]) if given else ask("Longitude", default["lon"], lon)
    if a.mobile:  # 3.2: the GPS, a position for as long as there is none, and the password
        typed = [present("gps", k) for k in ("latitude", "longitude")]
        if a.position:
            typed = [lat(default["lat"]), lon(default["lon"])]
        out["gps"] = {k: present("gps", k) or "auto" for k in ("device", "speed")}
        if not auto:
            print("\nGPS receiver")
            now = out["gps"]["device"]
            if now == "auto" or not yes(f"Keep the GPS at {now}?"):
                out["gps"], got = find_gps(a.sys)
                if not got:
                    print("  RINO uses a GPS as soon as one is plugged in.")
            if yes("Enter a position by hand, for as long as the GPS gives none?", bool(typed[0])):
                typed = [ask("Latitude", typed[0], lat), ask("Longitude", typed[1], lon)]
            else:
                typed = ["", ""]
            out["password"] = ask_password(bool(present("trail", "password")))
        elif out["gps"]["device"] == "auto":
            sure = [p for p, _, s in gps.ports(a.sys) if s]
            if len(sure) == 1:
                out["gps"]["device"] = steady(sure[0])
        out["gps"].update(latitude=typed[0], longitude=typed[1])
    # The SDRs.
    while True:
        found = detect(a.sys)
        if auto or [s for s in found if s["driver"]]:
            break
        print(
            "\nNo RTL-SDR or HackRF is connected to this computer."
            + "".join(f"\n  Found: {describe(s)}" for s in found)
        )
        pick = ask(
            "Plug one in and press Enter to look again, or type  sim  for pretend radios, or  skip"
        )
        if pick.lower() in ("sim", "skip"):
            found = pick.lower()
            break
    if found == "sim" or (auto and a.sim):
        sdrs = [
            {"driver": "sim", "device": "", "frequency": f, "ctcss": TONE, "kind": "Pretend radio"}
            for f in FIRST
        ]
    elif found == "skip":
        sdrs = []
    else:
        if twins([s for s in found if s["driver"]]):
            if auto:
                raise Stop(
                    "two dongles have the same serial number. Without --yes the installer can change that"
                )
            found = give_serials(found, a.sys)
        while True:
            sdrs = choose(found, old, auto, most, wanted)
            if (
                sdrs
                or auto
                or yes("No SDR was chosen. Go on without? The client cannot start then", False)
            ):
                break
    if not sdrs and auto:
        raise Stop("no SDR was found. Connect one, or add --sim for pretend radios")
    # The same site at the same server: its token goes on working, so nobody has to accept it
    # again.
    # The token: kept, pasted, or made at the end.
    present_token = present("server", "token", "PASTE-TOKEN-HERE")
    if present_token:
        folder = present("recording", "directory") or "/var/lib/rino-receiver"
        present_token = joining.present(folder, present_token)
    keep = (
        bool(present_token)
        and not a.token
        and out["id"] == present("site", "id").upper()
        and out["url"] == present("server", "url").rstrip("/")
    )
    # 2.8: nobody is asked about it. The client makes it, and waits until it is accepted.
    if keep:
        out["token"] = present_token
    elif a.token:
        try:
            out["token"] = token_text(a.token)
        except (ValueError, ConfigError) as e:
            raise Stop(f"{e} (--token)") from None
    # 2.6: mobile data. An update without questions leaves this as it is.
    out["upload"] = None
    if a.mobile:  # 3.2: decided by the project: no limit in a car
        pass
    elif not auto:
        now = present("upload", "cellular").lower() in ("yes", "on", "true", "1")
        if yes("\nDoes this site use mobile data (LTE, 5G)?", now):
            limit = ask(
                "Most to upload in one day, in GB (0 = no limit)",
                present("upload", "daily_limit_gb") or "5",
                gigabytes,
            )
            out["upload"] = {"cellular": "yes", "daily_limit_gb": limit}
        else:
            out["upload"] = {"cellular": "no"}
    # Write the file, and read it back with all the checks of the service.
    made = not out.get("token")
    out["token"] = out.get("token") or joining.new_token()
    new = write(text, out, sdrs)
    with open(a.out, "w", encoding="utf-8") as fh:
        os.fchmod(fh.fileno(), 0o600)
        fh.write(new)
    if sdrs:
        try:
            made_of = load(a.out)
        except ConfigError as e:
            raise Stop(f"these settings do not fit together: {e}") from None
        for s, r in zip(sdrs, made_of.sdrs):  # 2.1.1: every serial number must arrive as it is
            if s["device"] and not (r.device and s["device"].startswith(r.device)):
                raise Stop(
                    f"the serial number {s['device']!r} cannot be written into a settings file. Give this SDR "
                    "another one: README.md, section 4.2"
                )
    # Show everything once more. The installer then asks whether to go on.
    summary = [
        f"Site:      {out['id']}, {out['name']}, "
        + ("mobile" if a.mobile else f"at {out['lat']}, {out['lon']}"),
        *(
            [
                f"GPS:       {out['gps']['device']}, speed {out['gps']['speed']}"
                + (
                    f", until then {out['gps']['latitude']}, {out['gps']['longitude']}"
                    if out["gps"]["latitude"]
                    else ""
                )
            ]
            if a.mobile
            else []
        ),
        f"Server:    {out['url']}",
        "Token:     "
        + (
            "made here. This client then waits until a Super Admin accepts it"
            if made
            else "the present one"
            if out["token"] == present_token
            else "as entered"
        ),
    ]
    if out["upload"]:
        u = out["upload"]
        summary.append(
            "Uploads:   "
            + (
                "no limit"
                if u.get("daily_limit_gb", "0") == "0"
                else f"at most {u['daily_limit_gb']} GB a day, on mobile data"
            )
        )
    summary += [
        f"{f'sdr{i}:':<10} {s['kind']}, serial {s['device'] or 'none'}: {s['frequency']} MHz, "
        f"tone {s['ctcss']} Hz"
        for i, s in enumerate(sdrs, 1)
    ] or ["SDRs:      none. The client cannot start yet"]
    print("\nThese settings will be written to /etc/rino/receiver.conf:")
    print("\n".join("  " + s for s in summary))
    if a.notes:  # for the installation log: never the token
        with open(a.notes, "w", encoding="utf-8") as fh:
            seen = [] if isinstance(found, str) else [f"found:     {describe(s)}" for s in found]
            fh.write("\n".join([*seen, *summary]) + "\n")
    return 0 if sdrs else 4


def ready(path):
    """Says whether a settings file is complete.

    Args:
        path: Path of the file.

    Returns:
        0 if it is, 1 if not, as an exit status.
    """
    try:
        cfg = load(path)
    except (ConfigError, OSError):
        return 1
    return 1 if cfg.token.startswith("PASTE") or cfg.url == "https://rino.example.org" else 0


def main(argv=None):
    """Runs one of the commands. install.sh calls this.

    Args:
        argv: Arguments, or None for those of the command line.

    Returns:
        The exit status.
    """
    ap = argparse.ArgumentParser(prog="wizard")
    sub = ap.add_subparsers(dest="what", required=True)
    sub.add_parser("ready").add_argument("conf")
    p = sub.add_parser("match")
    p.add_argument("conf")
    p.add_argument("--sys", default="/sys")
    p = sub.add_parser("invite")
    p.add_argument("conf")
    p.add_argument("code")
    p = sub.add_parser("gps")
    p.add_argument("conf")
    p.add_argument("--wait", type=float, default=30)
    p = sub.add_parser("join")
    p.add_argument("conf")
    p.add_argument("--wait", type=float, default=900)
    sub.add_parser("list").add_argument("--sys", default="/sys")
    p = sub.add_parser("ask")
    for name in ("conf", "example", "out"):
        p.add_argument("--" + name, required=True)
    for name in ("url", "ca", "id", "name", "position", "token", "notes", "channels", "invite"):
        p.add_argument("--" + name, default="")
    p.add_argument("--sys", default="/sys")
    p.add_argument("--auto", action="store_true")
    p.add_argument("--mobile", action="store_true")
    p.add_argument("--sim", action="store_true")
    a = ap.parse_args(argv)
    try:
        if a.what == "ready":
            return ready(a.conf)
        if a.what == "match":
            found, old = detect(a.sys), old_sdrs(a.conf)
            if not (gone := missing(found, old)):
                return 0
            print(
                "receiver.conf names SDRs that are not connected: "
                + ", ".join(serial for _, serial in gone)
                + "\nConnected are:"
                + "".join(f"\n  {describe(s)}" for s in found)
            )
            return 5
        if a.what == "invite":
            return remember(a.conf, a.code)
        if a.what == "gps":
            return test_gps(a.conf, a.wait)
        if a.what == "join":
            return join(a.conf, a.wait)
        if a.what == "list":
            found = detect(a.sys)
            print("\n".join(describe(s) for s in found) or "No SDR is connected.")
            return 0
        return converse(a)
    except (Stop, ConfigError) as e:
        print(f"\nSTOPPED: {e}.", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nNothing was changed.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
