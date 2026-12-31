"""2.1: the setup assistant of a client, joining a server, tokens made on the website, and the server's status page."""

import asyncio, builtins, os, shlex, sys, time
import pytest
from test_accounts import SECRET, scenario
from rino_server import enroll, db as store, status as server_status

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "receiver"))
from rino_receiver import wizard
from rino_receiver.config import load

EXAMPLE = os.path.join(os.path.dirname(__file__), "..", "receiver", "receiver.conf.example")
HASH = "ab" * 32


def invite(srv, site):
    """3.1: a known site is replaced only by a client with an invitation: gives the waiting one its own."""
    srv.db.execute(
        "UPDATE enrollments SET invitation=1 WHERE site_id=? AND state='waiting'", (site,)
    )


def yes_to(w, **more):
    """What the Admin page sends after the box beside the code was ticked."""
    a = {"action": "accept", "id": w["id"], "compared": True, "code": w["code"], "replace": True}
    return {**a, **more}


def usb(root, *devices):
    """Devices as the Linux kernel shows them: (port, vendor, product, serial, name)."""
    base = root / "bus/usb/devices"
    if base.exists():
        for d in base.iterdir():
            for f in d.iterdir():
                f.unlink()
            d.rmdir()
    for port, vendor, product, serial, name in devices:
        d = base / port
        d.mkdir(parents=True)
        for k, v in {
            "idVendor": vendor,
            "idProduct": product,
            "serial": serial,
            "product": name,
            "manufacturer": "Maker",
        }.items():
            if v:
                (d / k).write_text(v + "\n")


HUB = ("usb1", "1d6b", "0002", "0000:00:14.0", "Host Controller")
ONE, TWO = (
    ("1-1.2", "0bda", "2838", "70CM0001", "NESDR SMArt"),
    ("1-1.3", "0bda", "2838", "2M000001", "NESDR SMArt"),
)
HACK = ("1-1.4", "1d50", "6089", "0000000000000000457863c82f1f4b5f", "HackRF One")
AIR = ("2-1", "1d50", "60a1", "AIRSPY SN:1", "AIRSPY")


def run(monkeypatch, tmp_path, *args, answers=(), conf="receiver.conf"):
    todo = list(answers)

    def answer(prompt=""):
        assert todo, "one question too many: " + prompt
        a = todo.pop(0)
        return a() or "" if callable(a) else a

    monkeypatch.setattr(builtins, "input", answer)
    r = wizard.main(
        [
            "ask",
            "--conf",
            str(tmp_path / conf),
            "--example",
            EXAMPLE,
            "--out",
            str(tmp_path / "new.conf"),
            "--notes",
            str(tmp_path / "notes"),
            "--sys",
            str(tmp_path / "sys"),
            "--url",
            "https://rino.w2dq.org",
            *args,
        ]
    )
    assert not todo, todo
    return r


def test_finds_sdrs(tmp_path):
    usb(tmp_path, HUB, TWO, ONE, HACK, AIR, ("1-9", "046d", "c52b", "", "Mouse"))
    found = wizard.detect(str(tmp_path))
    assert [(s["kind"], s["driver"], s["serial"]) for s in found] == [
        ("RTL-SDR", "rtlsdr", "70CM0001"),
        ("RTL-SDR", "rtlsdr", "2M000001"),
        ("HackRF", "hackrf", HACK[3]),
        ("Airspy", None, "AIRSPY SN:1"),
    ]
    assert (
        "NESDR SMArt" in wizard.describe(found[0]) and wizard.detect(str(tmp_path / "none")) == []
    )


def test_asks_and_writes_the_settings(tmp_path, monkeypatch, capsys):
    usb(tmp_path / "sys", HUB, TWO, ONE, HACK)
    # Wrong answers are asked again. The HackRF is not proposed, because both bands are taken.
    r = run(
        monkeypatch,
        tmp_path,
        answers=[
            "no good!",
            "north-01",
            "Hilltop",
            "999",
            "40 56.940 N",
            "73.094 W",
            "",
            "c",
            "banana",
            "144.61, 144.63",
            "162.2",
            "n",
            "y",  # mobile data
            "lots",
            "2,5",
        ],
    )
    c = load(str(tmp_path / "new.conf"))
    assert c.cellular and c.daily_limit_gb == 2.5
    text, c = (tmp_path / "new.conf").read_text(), load(str(tmp_path / "new.conf"))
    assert (
        r == 0
        and (c.site_id, c.site_name, c.url) == ("NORTH-01", "Hilltop", "https://rino.w2dq.org")
        and abs(c.lat - 40.949) < 1e-6
        and c.lon < 0
    )
    assert [(s.name, s.driver, s.device, [f for f, _ in s.channels]) for s in c.sdrs] == [
        ("sdr1", "rtlsdr", "70CM0001", [441625000]),
        ("sdr2", "rtlsdr", "2M000001", [144610000, 144630000]),
    ]
    assert len(c.token) == 43 and c.token != wizard.token_text("") and c.warnings == []
    assert text.count("\n#") == open(EXAMPLE).read().count("\n#")  # every comment is still there
    out, notes = capsys.readouterr().out, (tmp_path / "notes").read_text()
    assert (
        "SDRs found: 3" in out
        and "70CM0001" in notes
        and HACK[3] in notes
        and c.token not in out + notes
    )
    assert os.stat(tmp_path / "new.conf").st_mode & 0o77 == 0
    # Again, with the HackRF instead of a dongle: what was measured for the others stays, also in another place.
    (tmp_path / "receiver.conf").write_text(
        wizard.put(text, "sdr2", {"ppm": "7.5", "squelch_db": "11"})
    )
    usb(tmp_path / "sys", TWO, HACK)
    r = run(
        monkeypatch,
        tmp_path,
        "--id",
        "NORTH-01",
        answers=[""] * 7,
    )
    assert load(str(tmp_path / "new.conf")).token == c.token  # and nobody has to accept it again
    c = load(str(tmp_path / "new.conf"))
    assert [(s.driver, s.device, s.ppm, s.squelch_db) for s in c.sdrs] == [
        ("rtlsdr", "2M000001", 7.5, 11),
        ("hackrf", HACK[3], 0, 8),
    ]
    assert (
        [f for f, _ in c.sdrs[0].channels] == [144610000, 144630000]
        and c.site_name == "Hilltop"
        and "sdr3" not in [s.name for s in c.sdrs]
    )


def test_without_questions(tmp_path, monkeypatch, capsys):
    usb(tmp_path / "sys", ONE, TWO)
    token = "T" * 43
    assert (
        run(
            monkeypatch,
            tmp_path,
            "--auto",
            "--id",
            "lab-1",
            "--position=40.9,-73.1",
            "--token",
            token,
        )
        == 0
    )
    c = load(str(tmp_path / "new.conf"))
    assert (c.site_id, c.token, len(c.sdrs), c.lon) == ("LAB-1", token, 2, -73.1)
    assert run(monkeypatch, tmp_path, "--auto", "--id", "lab-1") == 1  # no position
    usb(tmp_path / "sys")
    assert run(monkeypatch, tmp_path, "--auto", "--id", "L-1", "--position=1,1") == 1
    assert run(monkeypatch, tmp_path, "--auto", "--sim", "--id", "L-1", "--position=1,1") == 0
    assert [s.driver for s in load(str(tmp_path / "new.conf")).sdrs] == ["sim", "sim"]
    usb(tmp_path / "sys", ONE, ("1-2", *ONE[1:]))
    assert run(monkeypatch, tmp_path, "--auto", "--id", "L-1", "--position=1,1") == 1
    assert "same serial number" in capsys.readouterr().err


def test_no_sdr_then_one_is_plugged_in(tmp_path, monkeypatch):
    plug = lambda: usb(tmp_path / "sys", ONE)
    assert run(monkeypatch, tmp_path, answers=["S-1", "", "1", "1", plug, "", ""]) == 0
    usb(tmp_path / "sys")
    assert run(monkeypatch, tmp_path, answers=["S-1", "", "1", "1", "skip", ""]) == 4


def test_twins_get_serial_numbers(tmp_path, monkeypatch):
    """Two dongles with the factory's serial number. rtl_eeprom is replaced by one that notes its calls."""
    a, b = ("1-1", "0bda", "2838", "00000001", "x"), ("1-2", "0bda", "2838", "00000001", "x")
    root, calls = tmp_path / "sys", []
    said = "Configuration successfully written.\nPlease replug the device"
    usb(root, a, b)

    def fake(cmd, **kw):
        if cmd[0] == "rtl_eeprom":
            calls.append((cmd[-1], kw["input"]))
        return type("R", (), {"returncode": 0, "stdout": "", "stderr": said})()

    monkeypatch.setattr(wizard.subprocess, "run", fake)
    monkeypatch.setattr(wizard.shutil, "which", lambda _: "/usr/bin/rtl_eeprom")
    r = run(
        monkeypatch,
        tmp_path,
        "--id",
        "S-1",
        "--position=1,1",
        answers=[
            "",
            "y",
            lambda: None,
            lambda: usb(root, a),
            "3f2504e0-4f89-41d3-9a0c-0305e82c3301",  # 2.6.1: does not fit, so it asks again
            "70CM0009",
            lambda: usb(root, b),
            "",
            lambda: usb(root, (*a[:3], "70CM0009", "x"), (*b[:3], "RINO0002", "x")),
            "",
            "",
            "",
        ],
    )
    assert r == 0 and calls == [("70CM0009", "y\n"), ("RINO0002", "y\n")]
    assert [s.device for s in load(str(tmp_path / "new.conf")).sdrs] == ["70CM0009", "RINO0002"]


def test_ready(tmp_path, monkeypatch):
    assert (
        wizard.main(["ready", EXAMPLE]) == 1
        and wizard.main(["ready", str(tmp_path / "none")]) == 1
    )
    usb(tmp_path / "sys", ONE)
    run(monkeypatch, tmp_path, "--auto", "--id", "L-1", "--position=1,1")
    assert wizard.main(["ready", str(tmp_path / "new.conf")]) == 0


@pytest.mark.parametrize(
    "serial",
    [
        "00000001",
        "00000002",
        "1",
        "77771111153705700",
        "NESDR SMArt 7",
        "abc-_./:,=%()",
        "RTL #7",
        "é1",
    ],
)
def test_every_serial_number_reaches_the_settings(tmp_path, monkeypatch, serial):
    usb(tmp_path / "sys", (*ONE[:3], serial, "x"))
    assert run(monkeypatch, tmp_path, "--auto", "--id", "L-1", "--position=1,1") == 0
    got = load(str(tmp_path / "new.conf")).sdrs[0].device
    assert got and serial.startswith(got) and (got == serial or " #" in serial)


def test_example_serials_are_noticed(tmp_path, monkeypatch, capsys):
    """2.1.1: settings from before 2.1 still named the dongles of the example, and the installer took that for finished."""
    a, b = (*ONE[:3], "00000001", "x"), (*TWO[:3], "00000002", "x")
    usb(tmp_path / "sys", ONE, TWO)
    assert run(monkeypatch, tmp_path, "--auto", "--id", "L-1", "--position=1,1") == 0
    text = wizard.put(
        (tmp_path / "new.conf").read_text(), "sdr1", {"frequency": "446.625", "ctcss": "100.0"}
    )
    (tmp_path / "receiver.conf").write_text(text)
    match = lambda: wizard.main(
        ["match", str(tmp_path / "receiver.conf"), "--sys", str(tmp_path / "sys")]
    )
    assert match() == 0  # all there
    usb(tmp_path / "sys", ONE)
    assert match() == 0  # one is unplugged, and no other is there
    usb(tmp_path / "sys", ONE, TWO, HACK)
    assert match() == 0  # one more
    usb(tmp_path / "sys", a, b)
    assert match() == 5 and "70CM0001, 2M000001" in capsys.readouterr().out
    # The new ones are offered what the missing ones did.
    assert run(monkeypatch, tmp_path, "--auto", "--id", "L-1", "--position=1,1") == 0
    c = load(str(tmp_path / "new.conf"))
    assert [(s.device, s.channels) for s in c.sdrs] == [
        ("00000001", [(446625000, 100.0)]),
        ("00000002", [(144610000, 162.2)]),
    ]


# ---- the server ----


def ask(site="NEW-1", token=HASH, **kw):
    return {
        "site": site,
        "name": "New <b>",
        "lat": 40.9,
        "lon": -73.1,
        "token_sha256": token,
        "version": "2.1.0",
        "sdrs": ["rtlsdr 1: 441.625 MHz"],
        **kw,
    }


def test_same_code_on_both_sides():
    assert enroll.code("NORTH-01", HASH) == wizard.code("NORTH-01", HASH) and enroll.code(
        "NORTH-02", HASH
    ) != enroll.code("NORTH-01", HASH)
    assert wizard.token_hash("x") == store.hash_token("x")


def test_join(tmp_path):
    async def t(srv, person):
        srv.cfg.join = "open"
        boss, guest, client = person(), person(), person()
        await boss.login("boss")
        await guest.login("guest")
        token = "secret-token-of-the-client"
        me = {"X-Site-ID": "NEW-1", "Authorization": "Bearer " + token}
        r = await client("/api/v1/enroll", ask(token=store.hash_token(token)))
        assert r[0] == 202 and r[1]["code"] == enroll.code("NEW-1", store.hash_token(token))
        # By itself this changes nothing, and tells nothing: a known site gets the same kind of answer.
        assert (await client("/api/v1/hello", **me))[0] == 401 and not srv.db.execute(
            "SELECT 1 FROM receivers WHERE site_id='NEW-1'"
        ).fetchone()
        assert set((await client("/api/v1/enroll", ask("A-1", "cd" * 32)))[1]) == set(r[1])
        for bad in (
            ask(site="../x"),
            ask(token="short"),
            ask(lat=400),
            ask(sdrs=["x"] * 9),
            ask(lat=None),
            {"site": "X-1"},
        ):
            assert (await client("/api/v1/enroll", bad))[0] == 400, bad
        waiting = (await boss("/api/admin"))[1]["waiting"]
        assert [(w["site_id"], w["known"]) for w in waiting] == [("NEW-1", False), ("A-1", True)]
        assert not any("token" in w for w in waiting) and any(
            "asks to join" in a for a in (await boss("/api/admin/health"))[1]["alerts"]
        )
        assert (await guest("/api/admin/enrollment", yes_to(waiting[0])))[0] == 403
        assert (await client("/api/admin/enrollment", yes_to(waiting[0])))[0] == 401
        assert (await boss("/api/admin/enrollment", yes_to(waiting[0])))[0] == 200
        r = await client("/api/v1/hello", **me)
        assert r[0] == 200 and "deployment" in r[1]
        row = srv.db.execute("SELECT * FROM receivers WHERE site_id='NEW-1'").fetchone()
        assert (row["status"], row["appr_lat"]) == ("approved", 40.9)
        # only once
        assert (await boss("/api/admin/enrollment", yes_to(waiting[0])))[0] == 404
        # A known site: refused, its token stays; accepted, the new one takes over, and the approved position stays.
        old = store.new_receiver_token(srv.db, "A-1", "t")
        a1 = lambda x: client(
            "/api/v1/hello", **{"X-Site-ID": "A-1", "Authorization": "Bearer " + x}
        )
        assert (await boss("/api/admin/enrollment", {"action": "refuse", "id": waiting[1]["id"]}))[
            0
        ] == 200 and (await a1(old))[0] == 200
        await client("/api/v1/enroll", ask("A-1", store.hash_token("two")))
        invite(srv, "A-1")
        w = (await boss("/api/admin"))[1]["waiting"]
        assert (
            (await boss("/api/admin/enrollment", yes_to(w[0])))[0] == 200
            and (await a1(old))[0] == 401
            and (await a1("two"))[0] == 200
        )
        assert (
            srv.db.execute("SELECT appr_lat FROM receivers WHERE site_id='A-1'").fetchone()[0]
            == 40.81234
        )
        # Asked twice is one request. A new one from the same place replaces it. It ends after a week.
        for h in (HASH, HASH, "ef" * 32):
            await client("/api/v1/enroll", ask("B-1", h))
        w = enroll.waiting(srv.db)
        assert [x["code"] for x in w] == [enroll.code("B-1", "ef" * 32)]
        srv.db.execute("UPDATE enrollments SET created=created-8*86400")
        assert enroll.waiting(srv.db) == []
        log = " ".join(r["action"] + r["detail"] for r in srv.db.execute("SELECT * FROM audit"))
        assert "client asks to join" in log and "client accepted" in log and token not in log
        # Limits, and the switch.
        assert 429 in [
            (await client("/api/v1/enroll", ask(f"C-{i}", f"{i:064x}")))[0] for i in range(25)
        ]
        srv.cfg.join = "no"
        assert (await client("/api/v1/enroll", ask()))[0] == 403
        assert store.verify_log(srv.db)[1] is None

    scenario(tmp_path, t)


def test_28_asking_again_always_works(tmp_path):
    """Until 2.7 a request that was refused or too old was never listed again, and nobody was told."""

    async def t(srv, person):
        srv.cfg.join = "open"
        boss, client = person(), person()
        await boss.login("boss")
        me = {"X-Site-ID": "N-1", "Authorization": "Bearer one"}
        one, two = store.hash_token("one"), store.hash_token("two")

        async def why(**headers):
            return (await client("/api/v1/hello", **(headers or me)))[1]["state"]

        async def decide(action, **more):
            invite(srv, "N-1")
            w = enroll.waiting(srv.db)
            assert len(w) == 1
            r = await boss("/api/admin/enrollment", {**yes_to(w[0], **more), "action": action})
            assert r[0] == 200, r
            return w[0]

        assert await why() == "unknown"
        await client("/api/v1/enroll", ask("N-1", one))
        assert await why() == "waiting"
        # Only who has the token learns anything.
        assert await why(**{**me, "Authorization": "Bearer other"}) == "unknown"
        await decide("refuse")
        assert await why() == "refused" and enroll.waiting(srv.db) == []
        assert (await client("/api/v1/enroll", ask("N-1", one, name="Again")))[0] == 202
        assert enroll.waiting(srv.db)[0]["name"] == "Again" and await why() == "waiting"
        srv.db.execute("UPDATE enrollments SET created=created-8*86400")
        assert await why() == "unknown"
        await client("/api/v1/enroll", ask("N-1", one))
        # The position is corrected on the map before the client is accepted.
        for wrong in ({"lat": 95, "lon": 1}, {"lat": 40}, {"lat": "x", "lon": 2}):
            r = await boss("/api/admin/enrollment", yes_to(enroll.waiting(srv.db)[0], **wrong))
            assert r[0] == 400, wrong
        await decide("accept", lat=41.5, lon=-72.5)
        assert (await client("/api/v1/hello", **me))[0] == 200
        # A token that was revoked never comes back: the client is told to make a new one.
        store.revoke_receiver(srv.db, "N-1", "boss")
        assert await why() == "revoked"
        r = await client("/api/v1/enroll", ask("N-1", one))
        assert r[0] == 409 and r[1]["new_token"] and enroll.waiting(srv.db) == []
        assert (await client("/api/v1/enroll", ask("N-1", two)))[0] == 202
        await decide("accept")
        row = srv.db.execute("SELECT * FROM receivers WHERE site_id='N-1'").fetchone()
        assert (row["appr_lat"], row["said_lat"]) == (41.5, 40.9)

    scenario(tmp_path, t)


def test_28_a_corrected_position(tmp_path):
    db = store.connect(str(tmp_path / "x.db"))
    enroll.ask(
        db,
        {
            "site_id": "N-1",
            "name": "n",
            "lat": 40.9,
            "lon": -73.1,
            "token": HASH,
            "version": "3.4.0",
            "sdrs": [],
        },
        "1.1.1.1",
    )
    enroll.decide(db, enroll.waiting(db)[0]["id"], True, "boss", (41.5, -72.5))
    beat = dict(name="n", received=time.time(), clock_error=0, version="3.4.0", sdrs=[], health={})

    def after(lat, lon):
        store.save_heartbeat(db, "N-1", {**beat, "lat": lat, "lon": lon}, 100)
        r = store.receivers(db)[0]
        return r["status"], r["lat"], r["reported"]["lat"]

    # The client goes on saying what its file says, and that is known to be wrong.
    assert after(40.9, -73.1) == ("approved", 41.5, 41.5)
    assert after(41.5, -72.5) == ("approved", 41.5, 41.5)  # somebody corrected the file, too
    assert after(42.0, -72.5) == ("moved", 41.5, 42.0)  # it really moved
    assert not {"said_lat", "said_lon", "renew"} & set(store.receivers(db)[0])
    store.approve_receiver(db, "N-1", "boss")
    assert after(40.9, -73.1)[0] == "moved"


def test_28_a_line_for_a_new_receiver(tmp_path, monkeypatch):
    async def t(srv, person):
        boss, guest = person(), person()
        await boss.login("boss")
        await guest.login("guest")
        srv.cfg.public_url = "https://rino.example.org"
        line = lambda **b: boss("/api/admin/invite", b)
        r = await line(
            site="n-7", name="Bob's $(reboot) hill", channels="441.625:162.2, 144.61:100"
        )
        assert r[0] == 200 and "token" not in r[1]["line"]
        words = shlex.split(r[1]["line"].partition(" --release v")[2])[1:]
        assert wizard.re.fullmatch(r"([A-Z2-7]{4}-){3}[A-Z2-7]{4}", words.pop())
        assert words.pop() == "--invite"
        assert words == [
            "--server",
            "rino.example.org",
            "--id",
            "N-7",
            "--name",
            "Bob's $(reboot) hill",
            "--channels",
            "441.625:162.2,144.61:100",
        ]
        for bad in (
            dict(site="a b"),
            dict(site="N-7", name="a\nb"),
            dict(site="N-7", channels="x"),
            dict(site="N-7", channels="441.625"),
            dict(site="N-7", channels="441.625:5"),
        ):
            assert (await line(**bad))[0] == 400, bad
        assert (await line(site="A-1"))[0] == 409
        assert (await guest("/api/admin/invite", {"site": "N-7"}))[0] == 403
        srv.cfg.public_url = "https://192.168.10.5"
        monkeypatch.setattr(enroll, "lab_fingerprint", lambda: "AB" * 32)
        assert (
            f"--lab 192.168.10.5 --fingerprint {'AB' * 32} --id N-7"
            in (await line(site="N-7"))[1]["line"]
        )
        # It can be used as it is.
        assert wizard.channels("441.625:162.2,144.61:100") == [
            ("441.625", "162.2"),
            ("144.61", "100"),
        ]

    scenario(tmp_path, t)


def test_28_super_admins_are_told_by_email(tmp_path):
    async def t(srv, person):
        srv.cfg.join = "open"
        client, sent = person(), []

        async def mail(to, subject, text):
            sent.append((to, subject, text))

        srv.mail, srv.cfg.mail_enabled = mail, True
        srv.db.execute("UPDATE users SET email='b@x.org' WHERE name='boss'")
        srv.db.execute("UPDATE users SET email='g@x.org' WHERE name='guest'")
        for i in range(8):
            await client("/api/v1/enroll", ask(f"N-{i}", f"{i:064x}"))
            await client("/api/v1/enroll", ask(f"N-{i}", f"{i:064x}"))  # a lost answer is no news
        await asyncio.sleep(0.3)
        assert [s[0] for s in sent] == ["b@x.org"] * enroll.MAILS
        assert "N-0" in sent[0][1] and enroll.code("N-0", "0" * 64) not in sent[0][2]
        srv.cfg.join_email = False
        srv.db.execute("DELETE FROM throttle")
        await client("/api/v1/enroll", ask("N-9", "9" * 64))
        await asyncio.sleep(0.1)
        assert len(sent) == enroll.MAILS

    scenario(tmp_path, t)


class Quiet:
    """Stands for the radios."""

    @staticmethod
    def status():
        return [{"name": "sdr1", "ok": True}]


def test_28_a_client_registers_waits_and_renews_its_token(tmp_path, monkeypatch):
    """The real service of the client against a real server, from the first contact on."""
    from rino_receiver import joining, settings as receiver_settings, status, uplink
    from rino_receiver.remote import Remote

    monkeypatch.setenv("NO_PROXY", "localhost")
    monkeypatch.setattr(uplink, "HEARTBEAT_S", 0.2)

    async def t(srv, person):
        srv.cfg.join = "open"
        boss = person()
        await boss.login("boss")
        monkeypatch.setattr("rino_server.devices.TICK_S", 0.2)
        first, path = "first-token-of-this-client-0123456789", tmp_path / "r.conf"
        path.write_text(
            f"[site]\nid = N-1\nlatitude = 40.9\nlongitude = -73.1\n[server]\nurl = "
            f"{srv.base.replace('127.0.0.1', 'localhost')}\ntoken = {first}\n[recording]\ndirectory = {tmp_path}\n"
            "[sdr1]\ndriver = sim\nfrequency = 441.625\nctcss = 162.2\n"
        )
        loop = asyncio.get_running_loop()
        made = []

        def start():
            remote = Remote(str(path))
            remote.begin(Quiet)
            up = uplink.Uplink(remote.cfg, Quiet.status, remote)
            monkeypatch.setattr(up.beat, "wait", lambda s, w=up.beat.wait: w(min(s, 0.2)))
            up.start()
            made.append(up)
            return up, remote

        async def until(what):
            for _ in range(150):
                if what():
                    return
                await asyncio.sleep(0.1)
            raise AssertionError("it did not happen")

        def page(up, remote):
            f = status.facts(remote.cfg, Quiet, up, remote)
            return status.page(f)

        async def accept(**more):
            await until(lambda: enroll.waiting(srv.db))
            invite(srv, "N-1")
            w = enroll.waiting(srv.db)[0]
            r = await boss("/api/admin/enrollment", yes_to(w, **more))
            assert r[0] == 200, r

        try:
            # Nobody ran the installer's "join": the service asks by itself, and shows the code.
            up, remote = await loop.run_in_executor(None, start)
            await until(lambda: up.joining and up.joining["state"] == "waiting")
            code = enroll.waiting(srv.db)[0]["code"]
            text = page(up, remote)
            assert "Waiting for approval" in text and code in text and first not in text
            await accept(lat=41.0, lon=-73.0)
            await until(lambda: up.online)
            assert up.joining is None and "Waiting for approval" not in page(up, remote)
            # The corrected position reaches the notes for receiver.conf.
            site = tmp_path / "remote" / "website-settings.json"
            await until(lambda: site.exists() and "41.000000" in site.read_text())
            # A new token, by a button on the website.
            n1 = [r for r in store.receivers(srv.db) if r["site_id"] == "N-1"]
            assert n1[0]["status"] == "approved"
            assert (await boss("/api/admin/token", {"site": "N-1"}))[0] == 200
            await until(lambda: up.cfg.token != first)
            second = up.cfg.token
            await until(lambda: not enroll.renewal(srv.db, "N-1"))
            assert store.receiver_token_ok(srv.db, "N-1", second)
            assert store.receiver_token_ok(srv.db, "N-1", first)  # for a day, in case of trouble
            assert second not in "\n".join(srv.db.iterdump())
            assert os.stat(joining.path(str(tmp_path))).st_mode & 0o77 == 0
            # The settings file gets it from the program that runs as root. It works before and after that.
            assert f"token = {first}" in path.read_text() and load(str(path)).token == second
            monkeypatch.setattr(receiver_settings, "CONF", str(path), raising=False)
            path.write_text(receiver_settings.with_token(path.read_text()))
            assert f"token = {second}" in path.read_text() and load(str(path)).token == second
            # Revoked: the site is locked out at once, and does not come back by itself.
            assert (await boss("/api/admin/receiver", {"action": "revoke", "site": "N-1"}))[
                0
            ] == 200
            await until(lambda: up.joining and up.joining["state"] == "revoked")
            assert "rino-receiver --join" in page(up, remote) and enroll.waiting(srv.db) == []
            # The operator asks again: a new token, and the running service takes it over.
            assert await loop.run_in_executor(None, wizard.join, str(path), 0) == 3
            await accept()
            await until(lambda: up.online)
            assert up.cfg.token not in (first, second)
            # A token that somebody enters by hand afterwards counts.
            path.write_text(wizard.put(path.read_text(), "server", {"token": "h" * 40}))
            assert load(str(path)).token == "h" * 40
        finally:
            for up in made:
                await loop.run_in_executor(None, up.stop)

    scenario(tmp_path, t)


def test_28_only_who_was_asked_can_change_a_token(tmp_path):
    async def t(srv, person):
        boss, guest, client = person(), person(), person()
        await boss.login("boss")
        await guest.login("guest")
        old = store.new_receiver_token(srv.db, "A-1", "t")
        me = {"X-Site-ID": "A-1", "Authorization": "Bearer " + old}
        new = {"token_sha256": store.hash_token("n" * 43)}
        assert (await client("/api/v1/token", new, **me))[0] == 409
        assert (await client("/api/v1/token", new, **{**me, "X-Site-ID": "B-1"}))[0] == 401
        srv.db.execute("UPDATE receivers SET version='2.7.1' WHERE site_id='A-1'")
        r = await boss("/api/admin/token", {"site": "A-1"})
        assert r[0] == 409 and "update it first" in r[1]["error"]
        srv.db.execute("UPDATE receivers SET version='2.10.0' WHERE site_id='A-1'")
        assert (await guest("/api/admin/token", {"site": "A-1"}))[0] == 403
        assert (await boss("/api/admin/token", {"site": "Z-9"}))[0] == 404
        r = await boss("/api/admin/token", {"site": "A-1"})
        assert r[0] == 200 and "token" not in r[1]
        assert (await boss("/api/admin"))[1]["renew"] == ["A-1"]
        assert (await client("/api/v1/token", {"token_sha256": "x"}, **me))[0] == 400
        assert (await client("/api/v1/token", {"token_sha256": store.hash_token(old)}, **me))[
            0
        ] in (200, 409)
        for _ in range(2):  # the answer was lost, and the client asks again
            assert (await client("/api/v1/token", new, **me))[0] == 200
        # 3.0: the change is finished when the client uses the new one, not before.
        assert (await boss("/api/admin"))[1]["renew"] == ["A-1"]
        store.finish_token(srv.db, "A-1", store.hash_token("n" * 43), enroll.OVERLAP_S)
        assert (await boss("/api/admin"))[1]["renew"] == []
        # A login that is not fresh has to be confirmed.
        srv.db.execute("UPDATE sessions SET verified=0")
        assert (await boss("/api/admin/token", {"site": "A-1"}))[1]["verify"]
        assert store.verify_log(srv.db)[1] is None

    scenario(tmp_path, t)


def test_real_client_joins(tmp_path, capsys, monkeypatch):
    """The assistant's own request, against a real server."""

    async def t(srv, person):
        srv.cfg.join = "open"
        boss = person()
        await boss.login("boss")
        usb(tmp_path / "sys", ONE)
        assert run(monkeypatch, tmp_path, "--auto", "--id", "REAL-1", "--position=40.9,-73.1") == 0
        p = tmp_path / "new.conf"
        p.write_text(
            wizard.put(
                p.read_text(), "server", {"url": srv.base.replace("127.0.0.1", "localhost")}
            )
        )
        monkeypatch.setenv("NO_PROXY", "localhost")
        loop = asyncio.get_running_loop()
        waits = loop.run_in_executor(None, wizard.join, str(p), 30)
        for _ in range(100):
            await asyncio.sleep(0.1)
            if w := enroll.waiting(srv.db):
                break
        assert w[0]["sdrs"] == ["rtlsdr 70CM0001: 441.625 MHz"]
        assert (await boss("/api/admin/enrollment", yes_to(w[0])))[0] == 200 and await waits == 0
        assert (
            w[0]["code"] in capsys.readouterr().out
            and await loop.run_in_executor(None, wizard.join, str(p), 0) == 0
        )

    scenario(tmp_path, t)


@pytest.mark.parametrize(
    "url,setting,address,open_",
    [
        ("https://rino.example.org", "auto", "192.168.1.9", False),
        ("https://192.168.10.5", "auto", "192.168.1.9", True),
        ("https://192.168.10.5", "auto", "8.8.8.8", False),
        ("https://192.168.10.5", "login", "192.168.1.9", False),
        ("https://rino.example.org", "local", "10.1.1.1", True),
        ("https://rino.example.org", "local", "8.8.8.8", False),
        ("https://192.168.10.5", "auto", "nonsense", False),
    ],
)
def test_status_page_of_the_server(tmp_path, url, setting, address, open_):
    async def t(srv, person):
        anon, guest = person(), person()
        await guest.login("guest")
        r = await anon("/status", **{"X-Forwarded-For": address})
        j = await anon("/status.json", **{"X-Forwarded-For": address})
        assert (r[0], j[0]) == ((200, 200) if open_ else (302, 401))
        r, j = await guest("/status"), await guest("/status.json")
        assert r[0] == j[0] == 200 and "Release 3.4.0" in r[1] and "A-1" in r[1]
        assert j[1]["clients"][0]["site"] == "A-1" and j[1]["clients_online"] == 1
        for private in ("40.8123", "73.0432", "Secret Hill", "private error", SECRET, "boss"):
            assert private not in r[1] + str(j[1]), private

    scenario(
        tmp_path,
        t,
        **{
            "public_url =\n": f"public_url = {url}\n",
            "status_page = auto": f"status_page = {setting}",
        },
    )


def test_temperature_is_read_alike(tmp_path):
    from rino_receiver.status import temperature

    d = tmp_path / "class/thermal/thermal_zone0"
    d.mkdir(parents=True)
    (d / "type").write_text("cpu-thermal\n")
    (d / "temp").write_text("51230\n")
    assert temperature(str(tmp_path)) == server_status.temperature(str(tmp_path)) == 51.2


def test_261_a_number_that_was_not_written_is_noticed(tmp_path, monkeypatch, capsys):
    """rtl_eeprom refuses what is too long, but its exit status can be 0 all the same."""
    a, b = ("1-1", "0bda", "2838", "00000001", "x"), ("1-2", "0bda", "2838", "00000001", "x")
    root = tmp_path / "sys"
    usb(root, a, b)
    said = "Error: string too long, truncated!"
    answer = type("R", (), {"returncode": 0, "stdout": "", "stderr": said})()
    monkeypatch.setattr(wizard.subprocess, "run", lambda *x, **kw: answer)
    monkeypatch.setattr(wizard.shutil, "which", lambda _: "/usr/bin/rtl_eeprom")
    answers = ["", "", "", "", "y", lambda: usb(root, a), "NORTH70"]
    r = run(monkeypatch, tmp_path, "--id", "S-1", "--position=1,1", answers=answers)
    assert r == 1 and "too long" in capsys.readouterr().err


def test_261_room_for_a_serial_number(tmp_path):
    """The limit of the real rtl_eeprom: maker, product and serial number have 32 characters together."""
    usb(tmp_path / "sys", ONE)
    folder = next((tmp_path / "sys" / "bus" / "usb" / "devices").iterdir())
    for maker, product, room in (
        ("Realtek", "RTL2838UHIDIR", 12),
        ("RTLSDRBlog", "Blog V4", 15),
        ("Nooelec", "NESDR SMArt v5", 11),
        ("x" * 20, "y" * 20, 1),
    ):
        (folder / "manufacturer").write_text(maker + "\n")
        (folder / "product").write_text(product + "\n")
        assert wizard.detect(str(tmp_path / "sys"))[0]["room"] == room
        assert wizard.serial_text(room)("A" * room)
        with pytest.raises(ValueError):
            wizard.serial_text(room)("A" * (room + 1))
