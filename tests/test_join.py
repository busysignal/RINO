"""2.1: the setup assistant of a client, joining a server, tokens made on the website, and the server's status page."""

import asyncio, builtins, os, sys, time
import pytest
from test_accounts import SECRET, scenario
from rino_server import enroll, db as store, status as server_status

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "receiver"))
from rino_receiver import wizard
from rino_receiver.config import load

EXAMPLE = os.path.join(os.path.dirname(__file__), "..", "receiver", "receiver.conf.example")
HASH = "ab" * 32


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
            "",
            "",
            "y",
            "banana",
            "144.61, 144.63",
            "162.2",
            "n",
            "",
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
        answers=["", "", "", "", "", "", "", "", "", "", "", "", ""],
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
    assert run(monkeypatch, tmp_path, answers=["S-1", "", "1", "1", plug, "", "", "", "", ""]) == 0
    usb(tmp_path / "sys")
    assert run(monkeypatch, tmp_path, answers=["S-1", "", "1", "1", "skip", "", ""]) == 4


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
            "",
            "",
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
            "",
            "",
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
        assert (
            await guest("/api/admin/enrollment", {"action": "accept", "id": waiting[0]["id"]})
        )[0] == 403
        assert (
            await client("/api/admin/enrollment", {"action": "accept", "id": waiting[0]["id"]})
        )[0] == 401
        assert (await boss("/api/admin/enrollment", {"action": "accept", "id": waiting[0]["id"]}))[
            0
        ] == 200
        r = await client("/api/v1/hello", **me)
        assert r[0] == 200 and "deployment" in r[1]
        row = srv.db.execute("SELECT * FROM receivers WHERE site_id='NEW-1'").fetchone()
        assert (row["status"], row["appr_lat"]) == ("approved", 40.9)
        # only once
        assert (await boss("/api/admin/enrollment", {"action": "accept", "id": waiting[0]["id"]}))[
            0
        ] == 404
        # A known site: refused, its token stays; accepted, the new one takes over, and the approved position stays.
        old = store.new_receiver_token(srv.db, "A-1", "t")
        a1 = lambda x: client(
            "/api/v1/hello", **{"X-Site-ID": "A-1", "Authorization": "Bearer " + x}
        )
        assert (await boss("/api/admin/enrollment", {"action": "refuse", "id": waiting[1]["id"]}))[
            0
        ] == 200 and (await a1(old))[0] == 200
        await client("/api/v1/enroll", ask("A-1", store.hash_token("two")))
        w = (await boss("/api/admin"))[1]["waiting"]
        assert (
            (await boss("/api/admin/enrollment", {"action": "accept", "id": w[0]["id"]}))[0] == 200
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
        srv.cfg.join = False
        assert (await client("/api/v1/enroll", ask()))[0] == 403
        assert store.verify_log(srv.db)[1] is None

    scenario(tmp_path, t)


def test_token_from_the_website(tmp_path):
    async def t(srv, person):
        boss, guest, client = person(), person(), person()
        await boss.login("boss")
        await guest.login("guest")
        works = lambda site, x: client(
            "/api/v1/hello", **{"X-Site-ID": site, "Authorization": "Bearer " + x}
        )
        assert (await guest("/api/admin/token", {"site": "N-1"}))[0] == 403 and (
            await client("/api/admin/token", {"site": "N-1"})
        )[0] == 401
        r = await boss("/api/admin/token", {"site": "n-1"})
        assert (
            r[0] == 200
            and r[1]["new"]
            and r[1]["site"] == "N-1"
            and (await works("N-1", r[1]["token"]))[0] == 200
        )
        assert (
            (await boss("/api/admin/token", {"site": "N-1"}))[0] == 409
            and (await boss("/api/admin/token", {"site": "N-9", "known": True}))[0] == 404
            and (await boss("/api/admin/token", {"site": "a b"}))[0] == 400
        )
        two = (
            await boss("/api/admin/token", {"site": "N-1", "known": True, "overlap_hours": 24})
        )[1]["token"]
        assert (await works("N-1", r[1]["token"]))[0] == (await works("N-1", two))[0] == 200
        three = (await boss("/api/admin/token", {"site": "N-1", "known": True, "days": 90}))[1][
            "token"
        ]
        assert (await works("N-1", two))[0] == 401 and (await works("N-1", three))[0] == 200
        srv.db.execute(
            "UPDATE receiver_tokens SET expires=? WHERE expires>?", (time.time() - 1, time.time())
        )
        assert (await works("N-1", three))[0] == 401
        assert (await boss("/api/admin/token", {"site": "N-1", "known": True, "days": -1}))[
            0
        ] == 400
        # A login that is not fresh has to be confirmed. The token is nowhere in the database.
        srv.db.execute("UPDATE sessions SET verified=0")
        assert (await boss("/api/admin/token", {"site": "N-2"}))[1]["verify"]
        assert three not in "\n".join(srv.db.iterdump())

    scenario(tmp_path, t)


def test_real_client_joins(tmp_path, capsys, monkeypatch):
    """The assistant's own request, against a real server."""

    async def t(srv, person):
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
        assert (await boss("/api/admin/enrollment", {"action": "accept", "id": w[0]["id"]}))[
            0
        ] == 200 and await waits == 0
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
        assert r[0] == j[0] == 200 and "Release 2.7.0" in r[1] and "A-1" in r[1]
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
