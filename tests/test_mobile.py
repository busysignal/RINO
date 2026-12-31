"""Tests of 3.2: mobile clients. Who sees them, where a recording was made, the trail, and the GPS."""

import asyncio, configparser, getpass, hashlib, importlib.util, json, os, re, socketserver, ssl, subprocess, sys, threading
import time, types, urllib.error, urllib.parse, urllib.request
import pytest
import test_receiver  # finds the receiver's code
from test_accounts import SECRET, scenario
from test_devices import Device
from test_server_hardening import report, rid
from rino_server import accounts, checks, db as store, enroll, maplink
from rino_receiver import config as rconfig, gps, monitor, status, uplink, wizard

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
F1 = 441625000
#       s   latitude longitude  dB  age
WAY = [[0, 40.80, -73.00, 9.0, 0.4], [2, 40.81, -73.01, 21.0, 0.5], [4, 40.82, -73.02, 12.0, 0.6]]
DRIVE = b"1798600000.0,40.800000,-73.000000,50.0\n1798600002.5,40.801000,-73.001000,\n"


class Car(Device):
    """A mobile receiver, as the server sees one."""

    async def beat(self, **kw):
        kw = {"position": (None, None), "mobile": True, "gps": "ok", **kw}
        return await super().beat(**kw)


async def send(who, rec):
    """Reports a reception.

    Returns the status and the answer.
    """
    return await who(
        "POST",
        "reception",
        json={**rec, "record_start": rec["start"] - 0.5, "duration": rec["end"] - rec["start"]},
    )


def add_car(srv, site="CAR-1"):
    """Adds an accepted mobile receiver."""
    car = Car(srv, site, None)
    srv.db.execute("UPDATE receivers SET mobile=1 WHERE site_id=?", (site,))
    store.approve_receiver(srv.db, site, "t")
    return car


# ---- the server: where a recording was made ----


def test_the_diamond_is_where_the_signal_was_strongest():
    got = store.spot(WAY, False)
    assert (got["lat"], got["lon"], got["place"]) == (40.81, -73.01, "gps")
    # A strong reading with an old place does not count, unless there is nothing else.
    late = [[*WAY[0][:3], 40.0, 11.0], *WAY[1:]]
    assert store.spot(late, False)["lat"] == 40.81
    lost = [[*p[:4], 30.0 + p[0]] for p in WAY]
    got = store.spot(lost, False)
    assert (got["lat"], got["place"]) == (40.80, "old")
    typed = [[*p[:4], None] for p in WAY]
    assert store.spot(typed, True)["place"] == "typed"
    assert store.spot(None, False) == {"lat": None, "lon": None, "place": "none", "path": None}
    # A later report without points takes nothing away.
    assert store.spot(None, False, {"lat": 1, "lon": 2, "place": "gps", "path": "[]"})["lat"] == 1


@pytest.mark.parametrize(
    "bad",
    [
        "x",
        [[0, 91, 0, 1, 1]],
        [[0, 1, 1, 1]],
        [[0, 1, 1, "a", 1]],
        [[0, 1, 1, 1, float("nan")]],
        [[0, 1, 1, 1, 1]] * 3001,
        [[True, 1, 1, 1, 1]],
    ],
)
def test_a_wrong_way_is_refused(bad):
    with pytest.raises(Exception) as e:
        checks.path(bad)
    assert getattr(e.value, "status", 400) == 400


# ---- who sees it ----


def test_only_super_admins_and_super_users_know_of_a_car(tmp_path):
    async def t(srv, person):
        store.add_user(srv.db, "sue", store.hash_password("password-1234"), "superuser")
        srv.db.execute("UPDATE users SET mfa_secret=? WHERE name='sue'", (SECRET,))
        plain, key = (
            accounts.new_access_password(srv.db, "t", 30),
            maplink.new_link(srv.db, "t"),
        )
        boss, sue, guest, shared, viewer = (person() for _ in range(5))
        await boss.login("boss")
        await sue.login("sue")
        await guest.login("guest")
        await shared("/login/shared", {"password": plain})
        await viewer("/login/map", {"key": key})
        car, fixed = add_car(srv), Device(srv)
        await fixed.beat()
        assert (await car.beat())["ok"]
        now = time.time()
        # One that only the car hears, and one that both hear.
        alone, both = rid("CAR-1", 701), rid("CAR-1", 702)
        assert (
            await send(car, report(alone, start=now - 60, state="end", end=now - 50, path=WAY))
        )[0] == 200
        r = report(both, start=now - 20, frequency=144610000, state="end", end=now - 10, path=WAY)
        assert (await send(car, r))[0] == 200
        r = report(rid("A-1", 703), start=now - 18, frequency=144610000, state="end", end=now - 12)
        assert (await send(fixed, r))[0] == 200
        for who in (boss, sue):
            s = (await who("/api/state"))[1]
            mine = next(x for x in s["receivers"] if x["site_id"] == "CAR-1")
            assert mine["mobile"] and mine["lat"] is None and mine["lon"] is None
            found = {x["id"]: x for t in s["transmissions"] for x in t["receptions"]}
            assert found[alone]["lat"] == 40.81 and found[alone]["points"] == 3
            assert found[alone]["place"] == "gps" and "path" not in found[alone]
            st, way = await who(f"/api/reception/{alone}/path")
            assert st == 200 and way["points"] == WAY
        for who in (guest, shared, viewer):
            s = (await who("/api/state"))[1]
            text = json.dumps(s)
            assert "CAR-1" not in text and "mobile" not in text and "-73.01" not in text
            assert (
                alone not in text
                and both not in text
                and (who is viewer or rid("A-1", 703) in text)
            )
            if who is viewer:  # gets no list
                continue
            t = next(x for x in s["transmissions"] if x["frequency"] == 144610000)
            assert abs(t["start"] - (now - 18)) < 0.01 and abs(t["end"] - (now - 12)) < 0.01
        for who in (guest, shared):
            text = json.dumps((await who("/api/history"))[1])
            assert "CAR-1" not in text and alone not in text
            for path in ("path", "iq", "audio.wav"):
                assert (await who(f"/api/reception/{alone}/{path}"))[0] == 404
            tx = srv.db.execute("SELECT tx_id FROM receptions WHERE id=?", (both,)).fetchone()[0]
            assert "CAR-1" not in json.dumps((await who(f"/api/transmission/{tx}/location"))[1])
        # Its readings are not used for estimates yet.
        assert "CAR-1" in json.dumps((await boss(f"/api/transmission/{tx}/location"))[1])

    scenario(tmp_path, t)


def test_a_car_never_says_where_it_is_between_signals(tmp_path):
    async def t(srv, person):
        car = add_car(srv)
        await car.beat()
        await car.beat(lat=40.5, lon=-73.5)  # whatever it sends, nothing is kept
        r = srv.db.execute("SELECT * FROM receivers WHERE site_id='CAR-1'").fetchone()
        assert (r["lat"], r["lon"], r["appr_lat"], r["status"]) == (None, None, None, "approved")
        assert "40.5" not in " ".join(str(v) for v in dict(r).values())
        # A client cannot make itself mobile. It was accepted as a fixed one.
        d = Device(srv)
        got = await d.beat(mobile=True, gps="ok")
        assert got[0] == 409 and "Invite it again" in got[1]

    scenario(tmp_path, t)


def test_news_reach_only_those_who_may_see_a_car(tmp_path):
    async def t(srv, person):
        app, car = srv, add_car(srv)
        await car.beat()
        every, some = asyncio.Queue(), asyncio.Queue()
        app.listeners[every] = ("1", "a", False, True)
        app.listeners[some] = ("2", "b", False, False)
        now = time.time()
        await send(car, report(rid("CAR-1", 710), start=now - 5, end=now, path=WAY[:1]))
        got = "".join(str(every.get_nowait()) for _ in range(every.qsize()))
        rest = "".join(str(some.get_nowait()) for _ in range(some.qsize()))
        assert rid("CAR-1", 710) in got and "CAR-1" in got
        assert rid("CAR-1", 710) not in rest and "CAR-1" not in rest
        await car.beat()
        rest = "".join(str(some.get_nowait()) for _ in range(some.qsize()))
        assert "CAR-1" not in rest
        app.listeners.clear()

    scenario(tmp_path, t)


# ---- the trail ----


def test_the_trail_comes_only_when_somebody_asks(tmp_path):
    async def t(srv, person):
        boss, sue, guest = person(), person(), person()
        store.add_user(srv.db, "sue", store.hash_password("password-1234"), "superuser")
        srv.db.execute("UPDATE users SET mfa_secret=? WHERE name='sue'", (SECRET,))
        await boss.login("boss")
        await sue.login("sue")
        await guest.login("guest")
        car = add_car(srv)
        assert "trail" not in await car.beat()
        ask = "/api/admin/device/CAR-1/trail"
        assert (await sue(ask, {}))[0] == 403 and (await guest(ask, {}))[0] == 403
        assert (await boss("/api/admin/device/A-1/trail", {}))[0] == 404  # a fixed one
        assert (await boss(ask, {}))[0] == 200
        assert (await car.beat())["trail"] is True
        day = time.strftime("%Y-%m-%d", time.gmtime())
        h = {"Authorization": f"Bearer {car.token}", "X-Site-ID": "CAR-1"}
        sha = hashlib.sha256(DRIVE).hexdigest()

        async def days():
            async with srv.http.post(
                srv.base + "/api/v1/trail", json={"days": {day: sha}}, headers=h
            ) as r:
                return (await r.json())["want"]

        async def put(body, sha, name=day):
            async with srv.http.put(
                srv.base + f"/api/v1/trail/{name}", data=body, headers={**h, "X-SHA256": sha}
            ) as r:
                return r.status

        assert await days() == [day]
        assert await put(DRIVE + b"x", sha) in (400, 422)
        evil = b"1798600000.0,40.8,<b>,1\n"
        assert await put(evil, hashlib.sha256(evil).hexdigest()) == 400
        assert await put(DRIVE, sha, "..%2F..%2Fx") in (400, 404)
        assert await put(DRIVE, sha) == 200
        assert await days() == [] and "trail" not in await car.beat()
        a = (await sue("/api/device/CAR-1"))[1]
        assert a["trails"][0]["points"] == 2 and not a["trail_wanted"]
        assert "trails" not in (await sue("/api/device/A-1"))[1]
        # A shorter one never takes the place of a longer one.
        short = DRIVE[: DRIVE.index(b"\n") + 1]
        assert await put(short, hashlib.sha256(short).hexdigest()) == 409
        for form, part in (("gpx", '<trkpt lat="40.801000"'), ("csv", "40.801000")):
            path = f"/api/device/CAR-1/trail/{day}?format={form}"
            st, text = await sue(path)
            assert st == 200 and part in str(text)
            assert (await guest(path))[0] == 403
        log = [r[0] for r in srv.db.execute("SELECT action FROM audit")]
        assert log.count("trail downloaded") == 2 and "trail requested" in log
        # After 30 days it is forgotten, the file too.
        srv.db.execute("UPDATE trails SET came=came-31*86400")
        gone = srv.old_trails(srv.db)
        assert len(gone) == 1 and os.path.exists(gone[0])
        srv.remove_trails(gone)
        assert not os.path.exists(gone[0])

    scenario(tmp_path, t)


def test_an_invitation_for_a_car(tmp_path):
    async def t(srv, person):
        boss = person()
        await boss.login("boss")
        st, a = await boss(
            "/api/admin/invite", {"site": "CAR-9", "name": "", "days": 7, "mobile": True}
        )
        assert st == 200 and "install-mobile.sh" in a["line"] and "install-client" not in a["line"]
        invite = re.search(r"--invite (\S+)", a["line"])[1]
        token = "a" * 64
        ask = {
            "site": "CAR-9", "name": "Car", "mobile": True, "token_sha256": token,
            "version": "3.2.0", "sdrs": ["x"], "invite": invite,
        }  # fmt: skip
        async with srv.http.post(srv.base + "/api/v1/enroll", json=ask) as r:
            assert r.status in (200, 202), await r.text()
        w = (await boss("/api/admin"))[1]["waiting"][0]
        assert w["mobile"] and w["invited"]
        st, a = await boss(
            "/api/admin/enrollment",
            {
                "action": "accept",
                "id": w["id"],
                "compared": True,
                "code": w["code"],
                "replace": False,
            },
        )
        assert st == 200, a
        r = srv.db.execute("SELECT * FROM receivers WHERE site_id='CAR-9'").fetchone()
        assert r["mobile"] and r["status"] == "approved" and r["appr_lat"] is None

    scenario(tmp_path, t)


def test_the_line_names_the_checksum_of_the_right_installer():
    line = enroll.installer_line(enroll.INSTALLER, ["--id", "C-1"], True)
    with open(os.path.join(ROOT, "install-mobile.sh"), "rb") as fh:
        assert hashlib.sha256(fh.read()).hexdigest() in line


# ---- the client ----


@pytest.fixture
def fake_gpsd():
    """The pretend gpsd of the demo, on any free port."""
    spec = importlib.util.spec_from_file_location("fake", os.path.join(ROOT, "demo/fake-gpsd.py"))
    fake = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fake)
    srv = fake.Server(("127.0.0.1", 0), fake.Car)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_address[1]
    srv.shutdown()
    srv.server_close()


CONF = """[site]
id = CAR-1
name = Car
status_page = yes
[gps]
enabled = yes
port = {port}
{gps}
[trail]
password = {password}
[server]
url = https://127.0.0.1:1
token = the-secret-token
[recording]
directory = {folder}
[sdr1]
driver = sim
frequency = 441.625
ctcss = 162.2
"""


def settings(tmp_path, port=1, more="", password="a-password"):
    path = tmp_path / "receiver.conf"
    path.write_text(CONF.format(port=port, gps=more, folder=tmp_path / "rec", password=password))
    return rconfig.load(str(path))


def wait_for(what, seconds=10):
    end = time.time() + seconds
    while time.time() < end:
        if what():
            return True
        time.sleep(0.05)
    return False


def test_the_position_comes_from_gpsd(tmp_path, fake_gpsd):
    cfg = settings(tmp_path, fake_gpsd)
    assert cfg.mobile and cfg.lat is None
    g = gps.Gps(cfg)
    assert g.state() == "none" and g.now() is None
    g.start()
    try:
        assert wait_for(lambda: g.last and g.satellites)
        assert g.state() == "ok" and abs(g.now()[0] - 40.87) < 0.1 and g.satellites == 9
        assert g.now()[2] == pytest.approx(80.6, abs=0.1) and g.now()[3] < 3
        g.last = (*g.last[:3], time.monotonic() - 60)
        assert g.state() == "lost" and g.now()[3] > 59 or g.state() == "ok"  # the next one came
    finally:
        g.stopping.set()


def test_strange_answers_of_gpsd_do_no_harm(tmp_path):
    g = gps.Gps(settings(tmp_path))
    for m in (
        {"class": "TPV", "mode": 1, "lat": 1, "lon": 1},
        {"class": "TPV", "mode": 3, "lat": "x", "lon": 1},
        {"class": "TPV", "mode": 3, "lat": float("nan"), "lon": 1},
        {"class": "TPV", "mode": 3, "lat": 95, "lon": 1},
        {"class": "SKY", "satellites": "many"},
        {"class": "OTHER"},
    ):
        g.take(m)
    assert g.last is None and "clear view" in g.problem


def test_a_typed_position_counts_until_there_is_a_gps(tmp_path):
    g = gps.Gps(settings(tmp_path, more="latitude = 40 48.0 N\nlongitude = 73 0.0 W"))
    assert g.now() == (40.8, -73.0, None, None) and g.state() == "typed"
    g.take({"class": "TPV", "mode": 3, "lat": 41.0, "lon": -72.0})
    assert g.now()[0] == 41.0 and g.state() == "ok"


@pytest.mark.parametrize(
    "more",
    [
        "latitude = 40.8",
        "speed = 1234",
        "device = ttyUSB0; reboot",
        "latitude = 99\nlongitude = 1",
    ],
)
def test_wrong_gps_settings_are_named(tmp_path, more):
    with pytest.raises(rconfig.ConfigError):
        settings(tmp_path, more=more)


def test_the_trail_survives_a_power_cut(tmp_path):
    here = types.SimpleNamespace(now=lambda: (40.8, -73.0, 50.0, 0.3))
    t = gps.Trail(str(tmp_path), here)
    start = 1798600000.0
    t.point(start)
    path = tmp_path / "trail" / (t.days()[0] + ".csv")
    with open(path, "ab") as fh:
        fh.write(b"1798600002.5,40.8")  # the power went here
    t.point(start + 5)
    lines = t.read(t.days()[0]).decode().splitlines()
    assert lines == [
        "1798600000.0,40.800000,-73.000000,50.0",
        "1798600005.0,40.800000,-73.000000,50.0",
    ]
    assert [p[0] for p in t.between(start - 1, start + 9)] == [1.0, 6.0]
    # Old places leave a gap, and old days go.
    here.now = lambda: (40.8, -73.0, 50.0, 30.0)
    t.point(start + 10)
    assert len(t.read(t.days()[0]).splitlines()) == 2
    (tmp_path / "trail" / "2020-01-01.csv").write_text("x\n")
    t.clean()
    assert "2020-01-01" not in t.days()
    with pytest.raises(FileNotFoundError):
        t.read("../../etc/passwd")


def test_a_long_recording_keeps_a_way_of_limited_size(tmp_path):
    here = types.SimpleNamespace(now=lambda: (40.8, -73.0, None, 0.1))
    p = gps.Path(here, 0)
    for i in range(20000):
        p.add(i * 2.0, 10.0)
    assert 900 < len(p.points) <= gps.POINTS and p.points[-1][0] > 39900
    assert checks.path(p.points)


def test_an_interrupted_recording_gets_the_way_from_the_trail(tmp_path):
    cfg = settings(tmp_path)
    folder = tmp_path / "rec" / "recordings"
    folder.mkdir(parents=True)
    start = time.time() - 100
    t = gps.Trail(cfg.rec_dir, types.SimpleNamespace(now=lambda: (40.8, -73.0, None, 0.1)))
    for i in range(8):
        t.point(start + i * 2.5)
    base = str(folder / "CAR-1_sdr1_441625000_20261230T000000000Z")
    rec = dict(
        id=os.path.basename(base), state="update", sdr="sdr1", frequency=F1, record_start=start,
        start=start, end=None, duration=2.0, iq_rate=24000, iq_samples=0, ctcss_measured=162.2,
        path=[[0.0, 40.8, -73.0, 12.0, 0.1], [2.0, 40.8, -73.0, 14.0, 0.1]], typed=False,
    )  # fmt: skip
    with open(base + ".sigmf-data", "wb") as fh:
        fh.write(b"\0" * 4 * 24000 * 9)
    with open(base + ".recording", "w") as fh:
        json.dump(rec, fh)
    monitor.recover(cfg)
    with open(base + ".pending") as fh:
        got = json.load(fh)
    assert [p[0] for p in got["path"]] == [0.0, 2.0, 2.5, 5.0, 7.5]
    assert checks.path(got["path"])


def test_the_button_on_the_website_reaches_the_car():
    assert uplink.sound({"trail": True})["trail"] is True
    assert "trail" not in uplink.sound({"trail": "yes"})


def test_passwords_are_stored_scrambled():
    kept = gps.scramble("a-password")
    assert "a-password" not in kept and gps.fits("a-password", kept)
    assert not gps.fits("another", kept) and not gps.fits("", "")
    assert gps.fits("by-hand-in-the-file", "by-hand-in-the-file")


def test_position_and_trail_need_the_password(tmp_path, monkeypatch):
    cfg = settings(tmp_path)
    cfg.status_port = 0
    g = gps.Gps(cfg)
    g.take({"class": "TPV", "mode": 3, "lat": 40.8123, "lon": -73.0432, "speed": 10})
    monkeypatch.setattr(gps, "HERE", g)
    monkeypatch.setattr(gps, "TRAIL", gps.Trail(cfg.rec_dir, g))
    gps.TRAIL.point()
    day = gps.TRAIL.days()[0]
    up = uplink.Uplink(cfg, lambda: [])
    runner = types.SimpleNamespace(cfg=cfg, status=lambda: [], channels=lambda: [])
    monkeypatch.setattr(status, "facts", lambda *a: {}, raising=False)
    web = status.start(cfg, runner, up, None)
    trust = ssl.create_default_context()
    trust.check_hostname, trust.verify_mode = False, ssl.CERT_NONE
    base = f"https://127.0.0.1:{web.server_port}"

    class Stay(urllib.request.HTTPRedirectHandler):
        """Does not follow, so that the cookie can be read."""

        def redirect_request(self, *a):
            return None

    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=trust), Stay
    )

    def ask(path, form=None, cookie="", origin=base):
        data = form and urllib.parse.urlencode(form).encode()
        r = urllib.request.Request(base + path, data, {"Cookie": cookie, "Origin": origin})
        try:
            with opener.open(r, timeout=10) as a:
                return a.status, a.headers, a.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.headers, e.read().decode()

    try:
        code, headers, text = ask("/trail")
        assert code == 200 and "40.8123" not in text and day not in text
        # With "no-referrer" a browser sends the origin "null", and the form would never work.
        assert headers["Referrer-Policy"] == "same-origin"
        assert ask(f"/trail/{day}.gpx")[0] == 403
        assert ask("/trail", {"upload": "1"})[0] == 403 and not up.trail_wanted
        assert ask("/trail", {"password": "a-password"}, origin="https://evil.example")[0] == 403
        assert ask("/trail", {"password": "a-password"}, origin="null")[0] == 403
        assert ask("/trail", {"password": "wrong-one"})[0] == 403
        code, headers, _ = ask("/trail", {"password": "a-password"})
        cookie = headers["Set-Cookie"]
        assert (
            code == 303
            and "HttpOnly" in cookie
            and "SameSite=Strict" in cookie
            and "Secure" in cookie
        )
        cookie = cookie.split(";")[0]
        text = ask("/trail", cookie=cookie)[2]
        assert "40.8123" in text and day in text
        assert "<trkpt" in ask(f"/trail/{day}.gpx", cookie=cookie)[2]
        assert ask("/trail/2020-01-01.gpx", cookie=cookie)[0] == 404
        assert ask("/trail", {"upload": "1"}, cookie)[0] == 303 and up.trail_wanted
        for _ in range(12):
            last = ask("/trail", {"password": "wrong-one"})
        assert "Too many" in last[2]
        assert "Too many" in ask("/trail", {"password": "a-password"})[2]
    finally:
        web.shutdown()
        web.server_close()


def test_the_whole_way_of_a_trail(tmp_path, monkeypatch):
    """The client's part of the upload, against a small server."""
    cfg, got = settings(tmp_path), {}
    t = gps.Trail(cfg.rec_dir, types.SimpleNamespace(now=lambda: (40.8, -73.0, None, 0.1)))
    t.point()
    monkeypatch.setattr(gps, "TRAIL", t)
    up = uplink.Uplink(cfg, lambda: [])

    class Session:
        """Takes the place of requests."""

        def post(self, url, json, timeout):
            want = [d for d in json["days"] if d not in got]
            return types.SimpleNamespace(
                raise_for_status=lambda: None, json=lambda: {"want": want}
            )

        def put(self, url, data, headers, timeout):
            assert hashlib.sha256(data).hexdigest() == headers["X-SHA256"]
            got[url.rsplit("/", 1)[1]] = data
            return types.SimpleNamespace(raise_for_status=lambda: None)

    up.want_trail()
    assert up.trail_wanted
    up.send_trail(Session())
    assert list(got) == t.days() and "All 1 days" in up.trail_said and not up.trail_wanted


# ---- the installer ----


def usb(root, name, vendor, product, words):
    """Makes a serial port on USB, as Linux shows it."""
    device = root / "devices" / name
    (device / "1.0" / "tty").mkdir(parents=True)
    for k, v in (
        ("idVendor", vendor),
        ("idProduct", product),
        ("product", words),
        ("manufacturer", ""),
    ):
        (device / k).write_text(v + "\n")
    port = root / "class" / "tty" / name
    port.mkdir(parents=True)
    os.symlink(device / "1.0", port / "device")


def test_the_gps_is_found_among_other_ports(tmp_path):
    usb(tmp_path, "ttyUSB0", "1a86", "7523", "USB Serial")
    usb(tmp_path, "ttyACM0", "1546", "01a7", "u-blox 7 - GPS/GNSS Receiver")
    assert gps.ports(str(tmp_path)) == [
        ("/dev/ttyACM0", "u-blox 7 - GPS/GNSS Receiver", True),
        ("/dev/ttyUSB0", "USB Serial", False),
    ]


def ask_wizard(tmp_path, *more, conf="new.conf"):
    out = tmp_path / "out.conf"
    code = wizard.main(
        ["ask", "--conf", str(tmp_path / conf), "--example", os.path.join(ROOT, "receiver/mobile.conf.example"),
         "--out", str(out), "--mobile", "--url", "https://rino.example.net", "--sys", str(tmp_path / "sys"), *more]
    )  # fmt: skip
    return code, out.read_text() if out.exists() else ""


def test_an_installation_without_questions(tmp_path):
    usb(tmp_path / "sys", "ttyACM0", "1546", "01a7", "u-blox 7")
    code, text = ask_wizard(tmp_path, "--auto", "--sim", "--id", "CAR-7", "--name", "Car")
    assert code == 0
    cp = configparser.ConfigParser(inline_comment_prefixes=("#",), interpolation=None)
    cp.read_string(text)
    assert cp["gps"]["enabled"] == "yes" and cp["gps"]["device"] == "/dev/ttyACM0"
    assert "latitude" not in cp["site"] and cp["site"]["id"] == "CAR-7"
    (tmp_path / "out.conf").write_text(text)
    assert rconfig.load(str(tmp_path / "out.conf")).mobile


def test_an_installation_with_questions(tmp_path, monkeypatch, capsys):
    said = iter(["manual", "/dev/ttyUSB3", "9600", "y", "40.8", "-73.1", "sim", "n", "n", "n"])
    monkeypatch.setattr("builtins.input", lambda *a: next(said))
    secret = iter(["short", "long-enough", "different", "long-enough", "long-enough"])
    monkeypatch.setattr(getpass, "getpass", lambda *a: next(secret))
    code, text = ask_wizard(tmp_path, "--id", "CAR-8", "--name", "Car")
    assert code == 0, capsys.readouterr().out
    out = capsys.readouterr().out
    assert "long-enough" not in text and "long-enough" not in out and "mobile data" not in out
    (tmp_path / "x.conf").write_text(text)
    cfg = rconfig.load(str(tmp_path / "x.conf"))
    assert cfg.gps_typed == (40.8, -73.1) and gps.fits("long-enough", cfg.trail_password)
    assert "device = /dev/ttyUSB3" in text and "speed = 9600" in text


def test_a_fixed_client_becomes_a_mobile_one(tmp_path):
    with open(os.path.join(ROOT, "receiver/receiver.conf.example"), encoding="utf-8") as fh:
        old = fh.read().replace("id = SITE-01", "id = OLD-1")
    (tmp_path / "old.conf").write_text(old)
    code, text = ask_wizard(tmp_path, "--auto", "--sim", conf="old.conf")
    assert (
        code == 0 and "id = OLD-1" in text and "[gps]" in text and "\nlatitude = 0.0" not in text
    )


def test_the_mobile_file_fits_the_fixed_one():
    subprocess.run(
        [sys.executable, os.path.join(ROOT, "tools/mobileconf.py"), "--check"], check=True
    )
