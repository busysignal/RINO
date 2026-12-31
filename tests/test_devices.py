"""Tests of version 2.0: remote settings, uptime, the log, the three roles and the shared password."""

import asyncio, contextlib, json, os, sqlite3, subprocess, sys, threading, time, types
import pytest
import test_receiver  # finds the receiver's code
from test_accounts import SECRET, scenario
from test_server_hardening import Site, report, rid
from rino_server import accounts, app as application, ctl, db as store, devices, maplink
from rino_server.config import load as load_server
from rino_receiver import config as rconfig, remote as rremote

F1, F2, F3 = 441625000, 144610000, 441700000


def settings(*channels, squelch=8.0, **kw):
    return {
        "sdrs": {
            "sdr1": {
                "channels": [list(c) for c in channels or [(F1, 162.2)]],
                "squelch_db": squelch,
                "gain": None,
                "ppm": 0.0,
                "report_without_tone": False,
                **kw,
            }
        },
        "recording": {"pre_s": 0.5, "max_s": 180.0},
    }


class Device(Site):
    """A 2.0 receiver, as the server sees one."""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.running, self.rev, self.result, self.allow, self.boot, self.started = (
            settings(),
            0,
            None,
            True,
            "b1",
            1000.0,
        )

    async def beat(self, ok=True, sha=None, **kw):
        s = devices.canonical(self.running)
        status, text = await super().beat(
            system={"boot_id": self.boot, "booted": time.time() - 500, "started": self.started},
            remote={
                "allow": self.allow,
                "revision": self.rev,
                "sha256": sha if sha is not None else (devices.digest(s) if self.rev else ""),
                "source": "dashboard",
                "settings": s,
                "result": self.result,
                "limits": {"sdr1": {"driver": "sim", "sample_rate": 240000, "iq_rate": 24000}},
            },
            **kw,
        )
        return json.loads(text) if status == 200 else (status, text)

    def obey(self, answer):
        self.running, self.rev = answer["settings"]["settings"], answer["settings"]["revision"]


def rev(srv, n, site="A-1"):
    return srv.db.execute(
        "SELECT * FROM config_revisions WHERE site_id=? AND rev=?", (site, n)
    ).fetchone()


def kinds(srv, site="A-1"):
    return [
        r[0]
        for r in srv.db.execute(
            "SELECT kind FROM device_events WHERE site_id=? ORDER BY id", (site,)
        )
    ]


# ---- settings from the dashboard ----


def test_settings_travel_and_are_checked_twice(tmp_path):
    async def t(srv, person):
        boss = person()
        await boss.login("boss")
        d = Device(srv)
        assert "settings" not in await d.beat()
        order = lambda s, base, reason="move to the new input", who=boss: who(
            "/api/admin/device/A-1/settings", {"settings": s, "base": base, "reason": reason}
        )
        new = settings((F2, 162.2), (F2 + 25000, 100.0))
        # no reason; nothing new
        assert (await order(new, 0, reason=" "))[0] == 400 and (await order(settings(), 0))[
            0
        ] == 400
        assert (await order(new, 0)) == (200, {"ok": True, "revision": 1}) and rev(srv, 1)[
            "state"
        ] == "queued"
        assert (await order(new, 0))[0] == 409  # base is old
        # Delivered with the next heartbeat, and again until the receiver has it.
        a = await d.beat()
        assert (
            a["settings"]["settings"] == new and a["again"] == 5 and a["settings"]["by"] == "boss"
        )
        assert rev(srv, 1)["state"] == "delivered" and "settings" in await d.beat()
        d.obey(a)
        await d.beat()
        assert rev(srv, 1)["state"] == "applied"  # first check
        await d.beat()
        assert rev(srv, 1)["state"] == "applied"  # too early for the second
        srv.db.execute("UPDATE config_revisions SET applied=applied-20")
        # a radio is down
        await d.beat(ok=True, sdrs=[{"name": "sdr1", "ok": False, "channels": []}])
        assert rev(srv, 1)["state"] == "applied"
        await d.beat()
        r = rev(srv, 1)
        assert r["state"] == "confirmed" and r["delivered"] and r["applied"] and r["confirmed"]
        # Everybody on the map learns what changed, but not who did it.
        guest = person()
        await guest.login("guest")
        n = (await guest("/api/state"))[1]["notices"]
        assert (
            n[0]["state"] == "confirmed"
            and n[0]["frequencies"]
            and "144.6100" in n[0]["summary"]
            and "boss" not in str(n)
        )
        # The chain of custody: who, from where, why, exactly what, and every step.
        assert (r["author"], r["author_role"], r["ip"], r["reason"]) == (
            "boss",
            "admin",
            "127.0.0.1",
            "move to the new input",
        )
        steps = [
            e["action"]
            for e in srv.db.execute(
                "SELECT action FROM audit WHERE subject='A-1 revision 1' ORDER BY id"
            )
        ]
        assert steps == [
            "settings ordered",
            "settings delivered",
            "settings applied",
            "settings confirmed",
        ]
        assert store.verify_log(srv.db)[1] is None
        for sql in (
            "UPDATE config_revisions SET settings='{}'",
            "UPDATE config_revisions SET author='x'",
            "DELETE FROM config_revisions",
        ):
            with pytest.raises(sqlite3.IntegrityError):
                srv.db.execute(sql)
        # Somebody changes it at the site; and back.
        d.running = settings()
        await d.beat()
        assert rev(srv, 1)["state"] == "changed at site"
        assert any(
            "changed it at the site" in x for x in (await boss("/api/devices"))[1]["alerts"]
        )
        d.running = new
        await d.beat()
        assert rev(srv, 1)["state"] == "confirmed"
        # A new SD card: the site comes back without the settings, and gets them again.
        d.running, d.rev = settings(), 0
        a = await d.beat()
        assert a["settings"]["revision"] == 1
        d.obey(a)
        await d.beat()
        # The site refuses.
        d.allow = False
        await d.beat()
        assert (await order(settings(), 1))[0] == 409

    scenario(tmp_path, t)


def test_settings_that_go_wrong(tmp_path):
    async def t(srv, person):
        boss = person()
        await boss.login("boss")
        d = Device(srv)
        await d.beat()
        order = lambda s, base: boss(
            "/api/admin/device/A-1/settings", {"settings": s, "base": base, "reason": "a test"}
        )
        for bad in (
            settings((F1, 162.2), (F2, 162.2)),
            settings((F1, 162.2), (F1, 100.0)),
            settings((F1, 20)),
            settings((5, 162.2)),
            settings(squelch=0),
            settings(squelch="8"),
            settings(gain=True),
            settings(ppm=900),
            {},
            {"sdrs": {}},
            [],
            {"sdrs": {"sdr9": settings()["sdrs"]["sdr1"]}, "recording": {"pre_s": 0, "max_s": 9}},
            {**settings((F2, 100)), "recording": {"pre_s": 0, "max_s": 30000}},
        ):
            status, a = await order(bad, 0)
            assert status == 400, bad
        # The receiver says no: it keeps what it had, and the alert says why.
        assert (await order(settings((F2, 100)), 0))[0] == 200
        await d.beat()
        d.result = {"revision": 1, "state": "failed", "detail": "the radio did not work with it"}
        a = await d.beat()
        assert rev(srv, 1)["state"] == "failed" and "settings" not in a
        assert any(
            "the radio did not work" in x for x in (await boss("/api/admin/health"))[1]["alerts"]
        )
        # It claims the revision, but runs something else: the first check finds that.
        d.result = None
        assert (await order(settings((F2, 110)), 1))[0] == 200
        await d.beat()
        d.rev = 2
        await d.beat()
        assert rev(srv, 2)["state"] == "failed"
        # Cancelled in time, and replaced by a newer one.
        d.rev = 0
        assert (await order(settings((F3, 110)), 2))[0] == 200 and (
            await boss("/api/admin/device/A-1/cancel", {})
        )[0] == 200
        assert (
            rev(srv, 3)["state"] == "cancelled"
            and "settings" not in await d.beat()
            and (await boss("/api/admin/device/A-1/cancel", {}))[0] == 409
        )
        await order(settings((F3, 110)), 3)
        await order(settings((F3, 120)), 4)
        assert rev(srv, 4)["state"] == "superseded"
        assert (await d.beat())["settings"]["revision"] == 5
        # A fresh check is needed, as for users. And a receiver before 2.0 cannot be set.
        srv.db.execute("UPDATE sessions SET verified=1")
        assert (await order(settings((F2, 99)), 5))[1]["verify"] is True
        srv.db.execute("UPDATE sessions SET verified=?", (time.time(),))
        await Site.beat(d)
        assert "2.0" in (await order(settings((F2, 99)), 5))[1]["error"]
        # A removed site: its successor with the same ID does not get the old settings.
        store.remove_receiver(srv.db, "A-1", "t")
        store.add_receiver(srv.db, "A-1", "t", (40.8, -73))
        d.token = store.new_receiver_token(srv.db, "A-1", "t")
        assert "settings" not in await d.beat()

    scenario(tmp_path, t)


# ---- uptime, reboots, addresses ----


def test_uptime_and_reboots(tmp_path):
    async def t(srv, person):
        boss, sue = person(), person()
        await boss.login("boss")
        d = Device(srv)
        await d.beat()
        assert kinds(srv) == ["online", "address"]
        d.boot = "b2"
        await d.beat()
        d.started = 2000.0
        await d.beat()
        assert kinds(srv)[2:] == ["reboot", "restart"]
        srv.db.execute("UPDATE receivers SET last_seen=last_seen-100")
        assert not devices.tick(srv.db, 150) and devices.tick(srv.db, 60)
        assert not devices.tick(srv.db, 60)
        await d.beat()
        assert kinds(srv)[4:] == ["offline", "online"]
        assert any("rebooted once" in x for x in (await boss("/api/devices"))[1]["alerts"])
        # 30 days: the site was there in 3 of 4 slots. One missed heartbeat does not count. When the server was off, nobody is blamed.
        srv.db.execute("DELETE FROM heartbeats")
        day0 = int(time.time() // 86400) * 288 - 288 * 2
        rows = (
            [("", day0 + k, 20) for k in range(200)]
            + [("A-1", day0 + k, 19 if k % 2 else 20) for k in range(200) if k % 4]
            + [("A-1", day0 + 250, 20)]
        )
        srv.db.executemany("INSERT INTO heartbeats VALUES(?,?,?)", rows)
        u = devices.uptime(srv.db, 30)["A-1"]
        assert 74.5 < u["pct"] < 75.5 and len(u["days"]) == 1
        devices.prune(srv.db, 1)
        assert devices.uptime(srv.db, 30) == {}
        # Reports, for Super Users too, but addresses only for Super Admins.
        store.add_user(srv.db, "sue", store.hash_password("password-1234"), "superuser")
        srv.db.execute("UPDATE users SET mfa_secret=? WHERE name='sue'", (SECRET,))
        await sue.login("sue")
        for k in ("uptime", "events", "settings"):
            assert (await sue(f"/api/device/A-1/report.csv?kind={k}"))[0] == 200
        assert "address" in str(
            (await boss("/api/device/A-1"))[1]["events"]
        ) and "127.0.0.1" not in str((await sue("/api/device/A-1"))[1]) + str(
            (await sue("/api/devices"))[1]
        )
        assert (await sue("/api/device/NONE"))[0] == 404 and (await sue("/api/device/A-1?days=x"))[
            0
        ] == 400
        assert devices.table("x", ["a"], [["=cmd()"], ["-73.1"], ["@x"]]).body.decode(
            "utf-8-sig"
        ).split() == ["a", "'=cmd()", "-73.1", "'@x"]

    scenario(tmp_path, t)


# ---- rights ----


def test_rights_of_every_role_on_every_route(tmp_path):
    async def t(srv, person):
        store.add_user(srv.db, "sue", store.hash_password("password-1234"), "superuser")
        srv.db.execute("UPDATE users SET mfa_secret=? WHERE name='sue'", (SECRET,))
        plain = accounts.new_access_password(srv.db, "t", 30)
        key = maplink.new_link(srv.db, "t")
        d = Device(srv)
        await d.beat()
        guest, sue, shared = person(), person(), person()
        await guest.login("guest")
        await sue.login("sue")
        assert (await shared("/login/shared", {"password": plain}))[0] == 200
        viewer = person()
        assert (await viewer("/login/map", {"key": key}))[0] == 200
        got = {"guest": set(), "sue": set(), "shared": set(), "viewer": set()}
        for r in srv.routes:
            path = r.resource.canonical if r.resource else ""
            if (
                r.method == "HEAD"
                or not path.startswith(("/api/", "/admin", "/devices", "/account", "/map"))
                or path in ("/api/stream",)
                or path.startswith("/api/v1")
            ):
                continue
            url = (
                path.replace("{id}", str(srv.tx))
                .replace("{action}", "verify")
                .replace("{site}", "A-1")
            )
            for name, who in (
                ("guest", guest),
                ("sue", sue),
                ("shared", shared),
                ("viewer", viewer),
            ):
                status, a = await who(url, {} if r.method == "POST" else None)
                if status not in (403, 302) and not (
                    # 3.2: the way of a recording exists only for Super Admins and Super Users
                    status == 404
                    and ("analysis" in path or path.endswith("/path"))
                    and name != "sue"
                ):
                    got[name].add((r.method, path))
        read = {
            ("GET", p)
            for p in (
                "/map",
                "/api/state",
                "/api/history",
                "/api/transmission/{id}/location",
                "/api/reception/{id}/audio.wav",
                "/api/reception/{id}/iq",
            )
        }
        own = {("GET", "/account"), ("GET", "/api/account"), ("POST", "/api/account/{action}")} - (
            {("POST", "/api/account/{action}")}
        )
        active = ("POST", "/api/active")
        assert got["viewer"] == {("GET", "/map"), ("GET", "/api/state")}
        assert got["shared"] == read | {active}
        own.add(active)
        assert got["guest"] - {("POST", "/api/account/{action}")} == read | own
        assert got["sue"] - {("POST", "/api/account/{action}")} == read | own | {
            ("POST", "/api/transmission/{id}"),
            ("GET", "/devices"),
            ("GET", "/api/devices"),
            ("GET", "/api/devices.csv"),
            ("GET", "/api/device/{site}"),
            ("GET", "/api/device/{site}/report.csv"),
            ("GET", "/api/device/{site}/trail/{day}"),
            ("GET", "/api/reception/{id}/path"),
        } | {x for x in got["sue"] if "/api/analysis" in x[1]}
        # 2.6: the Signal Analysis page exists only for Super Admins and Super Users.
        assert len({x for x in got["sue"] if "analysis" in x[1]}) == 11
        for who in (guest, shared):
            assert (await who("/api/analysis"))[0] == (await who("/api/nothing"))[0] == 404
            assert (await who("/analysis"))[0] == (await who("/nothing"))[0] == 404
        # Changing settings is refused to a Super User whatever is sent.
        assert (
            await sue(
                "/api/admin/device/A-1/settings",
                {"settings": settings((F2, 100)), "base": 0, "reason": "try"},
            )
        )[0] == 403
        assert (await sue(f"/api/transmission/{srv.tx}", {"flagged": True}))[0] == 200
        # needs the app
        srv.db.execute("UPDATE users SET mfa_secret=NULL WHERE name='sue'")
        assert (await sue("/api/devices"))[0] == 403
        s = str((await shared("/api/state"))[1])
        for private in ("last_ip", "boot_id", "127.0.0.1", "boss", "edited_by", "running"):
            assert private not in s

    scenario(tmp_path, t)


def test_shared_password(tmp_path):
    async def t(srv, person):
        boss, x, y = person(), person(), person()
        await boss.login("boss")
        make = lambda: boss("/api/admin/shared", {"action": "new"})
        first = (await make())[1]["password"]
        assert len(first) == 23 and first not in str(
            [tuple(r) for r in srv.db.execute("SELECT * FROM access_passwords")]
        )
        assert (await x("/login/shared", {"password": " " + first.upper().replace("-", " ")}))[
            0
        ] == 200 and (await x("/api/state"))[1]["shared"] is True
        assert (await x("/account"))[1] == "/map" and (await x("/"))[1] == "/map"
        second = (await make())[1]["password"]  # renewed: the old one ends, and its sessions
        assert (await x("/api/state"))[0] == 401 and (
            await y("/login/shared", {"password": first})
        )[0] == 401
        assert (await y("/login/shared", {"password": second}))[0] == 200
        srv.db.execute("UPDATE access_passwords SET expires=?", (time.time() + 3 * 86400,))
        assert any(
            "shared password ends in 3 days" in a
            for a in (await boss("/api/admin/health"))[1]["alerts"]
        )
        srv.db.execute("UPDATE access_passwords SET expires=1")
        assert (await y("/api/state"))[0] == 401 and (
            await y("/login/shared", {"password": second})
        )[0] == 401
        third = (await make())[1]["password"]
        await y("/login/shared", {"password": third})
        assert (await boss("/api/admin/shared", {"action": "end"}))[0] == 200
        assert (await y("/api/state"))[0] == 401
        assert [(await y("/login/shared", {"password": "guess"}))[0] for _ in range(12)][-1] == 429
        log = [(r["actor"], r["action"], r["ip"]) for r in srv.db.execute("SELECT * FROM audit")]
        assert ("Shared access 1", "logged in", "127.0.0.1") in log and (
            "boss",
            "shared password created",
            "127.0.0.1",
        ) in log

    scenario(tmp_path, t)
    p = tmp_path / "c"
    p.write_text("[access]\nshared_password_days = 31\n")
    with pytest.raises(ValueError):
        load_server(str(p))


# ---- the log ----


def test_log_notices_any_change(tmp_path):
    path = str(tmp_path / "x.db")
    db = store.connect(path)
    for k in range(6):
        store.audit(db, "a", "did", f"thing {k}", "ü", ip="198.51.100.4")
    assert store.verify_log(db) == (6, None)
    for sql in ("UPDATE audit SET actor='b' WHERE id=3", "DELETE FROM audit WHERE id=3"):
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(sql)
    # Somebody with full access to the file removes the locks first. The chain still shows it.
    for sql, word in (
        ("UPDATE audit SET ip='1.2.3.4' WHERE id=3", "number 3 was altered"),
        ("DELETE FROM audit WHERE id=3", "between number 2 and 4"),
        ("DELETE FROM audit WHERE id<3", "before number 3"),
    ):
        db.execute("BEGIN")
        db.execute("DROP TRIGGER audit_fixed")
        db.execute("DROP TRIGGER audit_kept")
        db.execute(sql)
        assert word in store.verify_log(db)[1]
        db.execute("ROLLBACK")
    # Entries of an earlier version are taken into the chain, and that is noted.
    db.execute("INSERT INTO audit(time,actor,action,subject,detail) VALUES(5,'old','did','x','')")
    db.close()
    db = store.connect(path)
    n, problem = store.verify_log(db)
    assert (
        problem is None
        and n == 8
        and db.execute("SELECT action FROM audit ORDER BY id DESC").fetchone()[0] == "log sealed"
    )
    # The end of the keeping time shortens the log, provably.
    db.execute("DROP TRIGGER audit_kept")
    db.execute("DELETE FROM audit")
    real = time.time
    try:
        for age in (500, 450, 200, 1):
            store.time = types.SimpleNamespace(time=lambda age=age: real() - age * 86400)
            store.audit(db, "a", "did", f"{age}")
    finally:
        store.time = time
    db.close()
    db = store.connect(path)
    store.shorten_log(db, 400)
    store.shorten_log(db, 400)
    assert [r[0] for r in db.execute("SELECT action FROM audit ORDER BY id")] == [
        "did",
        "did",
        "log shortened",
    ] and store.verify_log(db) == (3, None)
    # never under 90 days
    store.shorten_log(db, 1)
    assert db.execute("SELECT COUNT(*) FROM audit WHERE subject='1'").fetchone()[0] == 1


def test_addresses_are_logged(tmp_path):
    async def t(srv, person):
        ip = {"X-Forwarded-For": "6.6.6.6, 2001:db8::77"}
        await person()("/login", {"user": "my-secret-password", "password": "x"}, **ip)
        await person()("/login", {"user": "guest", "password": "wrong"}, **ip)
        g = person()
        await g("/login", {"user": "guest", "password": "password-1234"}, **ip)
        await g("/logout", {}, **ip)
        async with srv.http.post(
            srv.base + "/api/v1/heartbeat",
            json={},
            headers={"X-Site-ID": "NOPE", "Authorization": "Bearer x", **ip},
        ) as r:
            assert r.status == 401
        rows = [
            (r["actor"], r["action"], r["ip"])
            for r in srv.db.execute("SELECT * FROM audit WHERE ip LIKE '2001%' ORDER BY id")
        ]
        assert rows == [
            (a, b, "2001:db8::77")
            for a, b in (
                ("unknown", "login failed"),
                ("guest", "login failed"),
                ("guest", "logged in"),
                ("guest", "logged out"),
                ("unknown", "receiver refused"),
            )
        ]
        assert "my-secret-password" not in str(
            [tuple(r) for r in srv.db.execute("SELECT * FROM audit")]
        )
        assert (
            srv.db.execute("SELECT last_ip FROM users WHERE name='guest'").fetchone()[0]
            == "2001:db8::77"
        )
        boss = person()
        await boss.login("boss")
        got = (await boss("/api/admin/audit?q=refused"))[1]
        assert len(got) == 1 and got[0]["ip"] == "2001:db8::77"
        assert (await boss("/api/admin/audit?q=%25"))[1] == [] and (
            await boss("/api/admin/audit.csv")
        )[0] == 200

    scenario(tmp_path, t)


# ---- the receiver's side ----


class Radios:
    """Stands in for Runner. `bad` holds frequencies that the radio cannot use."""

    def __init__(self, bad=()):
        self.bad, self.used = set(bad), []

    def use(self, cfg, new):
        cfg.sdrs, cfg.pre_s, cfg.max_s = new.sdrs, new.pre_s, new.max_s
        self.used.append(new.sdrs[0].channels[0][0])
        self.cfg = cfg

    def working(self):
        return {"sdr1"}

    def wait(self, names, s):
        return self.cfg.sdrs[0].channels[0][0] not in self.bad

    def problems(self):
        return "sdr1: PLL not locked"


def site_conf(tmp_path, extra="", url="http://127.0.0.1:1", token="x"):
    p = tmp_path / "r.conf"
    p.write_text(
        f"[site]\nid=A-1\nlatitude=1\nlongitude=1\nclock=trusted\n[server]\nurl={url}\ntoken={token}\n[recording]\ndirectory={tmp_path}/rx\n[sdr1]\ndriver=sim\nfrequency=441.625\nctcss=162.2\nsim_period=1000\n{extra}"
    )
    os.makedirs(tmp_path / "rx", exist_ok=True)
    return str(p)


def order(n, s, **kw):
    s = rremote.canonical(s)
    return {
        "revision": n,
        "settings": s,
        "sha256": rremote.digest(s),
        "by": "boss",
        "role": "admin",
        "reason": "why",
        "issued": 1.0,
        **kw,
    }


def test_both_sides_agree_on_the_form():
    s = settings((F1, 162.2), (F3, 100))
    assert rremote.canonical(s) == devices.canonical(s)
    again = json.loads(json.dumps(devices.canonical(s)))
    assert rremote.digest(rremote.canonical(again)) == devices.digest(devices.canonical(s))


def test_receiver_applies_keeps_and_goes_back(tmp_path):
    p = site_conf(tmp_path)
    r = rremote.Remote(p)
    radios = Radios(bad=[F3])
    r.begin(radios)
    # The file names no limit, so it is the default of 5 minutes.
    own = rremote.canonical({**settings(), "recording": {"pre_s": 0.5, "max_s": 300.0}})
    assert r.report()["source"] == "receiver.conf" and r.report()["settings"] == own
    new = settings(
        (F2, 162.2), (F2 + 25000, 88.5), squelch=11, ppm=1.5, gain=20.7, report_without_tone=True
    )
    r.apply(order(1, new))
    rep = r.report()
    assert (
        rep["revision"] == 1
        and rep["settings"] == rremote.canonical(new)
        and rep["result"]["state"] == "applied"
    )
    assert "441.625" in open(p).read()  # the file of the site was not touched
    # after a restart
    r = rremote.Remote(p)
    r.begin(radios)
    assert r.report()["settings"] == rremote.canonical(new)
    # The radio cannot do it: back to revision 1.
    r.apply(order(2, settings((F3, 100))))
    rep = r.report()
    assert (
        rep["revision"] == 1
        and rep["settings"] == rremote.canonical(new)
        and rep["result"] == {"revision": 2, "state": "failed", "detail": rep["result"]["detail"]}
        and "PLL" in rep["result"]["detail"]
    )
    # Damaged on the way, impossible, or for other radios: nothing is touched.
    before = len(radios.used)
    for bad in (
        order(3, settings((F2, 100)), sha256="0" * 64),
        order(4, settings((F1, 100), (F2, 100))),
        order(
            5,
            {"sdrs": {"sdr2": settings()["sdrs"]["sdr1"]}, "recording": {"pre_s": 0, "max_s": 9}},
        ),
    ):
        r.apply(bad)
        assert r.report()["result"]["state"] == "failed" and r.report()["revision"] == 1
    assert len(radios.used) == before
    # A power cut while trying.
    json.dump(order(6, settings((F2, 100))), open(tmp_path / "rx/remote/trial.json", "w"))
    r = rremote.Remote(p)
    r.begin(radios)
    assert (
        r.report()["result"]["revision"] == 6
        and r.report()["result"]["state"] == "failed"
        and r.report()["revision"] == 1
        and not os.path.exists(tmp_path / "rx/remote/trial.json")
    )
    # An old order is not taken again.
    r.receive(order(1, settings()), lambda: None)
    assert r.report()["settings"] == rremote.canonical(new)
    # The history at the site: every step, by whom, and nothing can be altered unnoticed.
    log = [json.loads(x) for x in open(r.history.path)]
    assert (
        [e["event"] for e in log][:4] == ["received", "in use", "received", "failed"]
        and log[0]["by"] == "boss"
        and log[0]["reason"] == "why"
    )
    assert r.history.verify()[1] is None
    text = open(r.history.path).read()
    open(r.history.path, "w").write(text.replace('"by": "boss"', '"by": "eve"', 1))
    assert "line 2" in r.history.verify()[1]
    # Whoever is at the site can take receiver.conf back; or refuse everything.
    assert r.reset() and not rremote.Remote(p).reset()
    rep = rremote.Remote(p).report()
    assert rep["source"] == "receiver.conf" and rep["revision"] == 1 and rep["settings"] == own
    p = site_conf(tmp_path, "[remote]\nallow = no\n")
    r = rremote.Remote(p)
    r.begin(radios)
    r.apply(order(9, new))
    assert not r.report()["allow"] and "does not allow" in r.report()["result"]["detail"]


def test_settings_changed_on_the_disk_are_not_used(tmp_path):
    p = site_conf(tmp_path)
    r = rremote.Remote(p)
    r.begin(Radios())
    r.apply(order(1, settings((F2, 100))))
    f = tmp_path / "rx/remote/current.json"
    c = json.load(open(f))
    c["settings"]["sdrs"]["sdr1"]["channels"][0][0] = F3
    json.dump(c, open(f, "w"))
    rep = rremote.Remote(p).report()
    assert rep["source"] == "receiver.conf" and "changed on the disk" in rep["result"]["detail"]


def test_whole_way_with_the_real_programs(tmp_path):
    """A real receiver program and a real server: ordered on the website, confirmed, and still there after a crash."""

    async def t(srv, person):
        boss = person()
        await boss.login("boss")
        srv.db.execute("UPDATE receivers SET last_seen=NULL")
        token = store.new_receiver_token(srv.db, "A-1", "t")
        conf = site_conf(tmp_path, url=srv.base.replace("127.0.0.1", "localhost"), token=token)
        env = {
            **os.environ,
            "PYTHONPATH": os.path.join(os.path.dirname(__file__), "..", "receiver"),
            "NO_PROXY": "localhost,127.0.0.1",
        }
        run = lambda: subprocess.Popen(
            [sys.executable, "-m", "rino_receiver", "-c", conf],
            env=env,
            stderr=open(tmp_path / "r.log", "a"),
        )

        async def until(test, s=60):
            end = time.time() + s
            while time.time() < end:
                if test():
                    return
                await asyncio.sleep(0.3)
            raise AssertionError(open(tmp_path / "r.log").read()[-3000:])

        now = lambda k: srv.db.execute("SELECT * FROM receivers WHERE site_id='A-1'").fetchone()[k]
        p = run()
        try:
            await until(lambda: now("remote_ok") == 1)
            assert (
                await boss(
                    "/api/admin/device/A-1/settings",
                    {
                        "settings": settings((F2, 162.2), squelch=9),
                        "base": 0,
                        "reason": "end to end",
                    },
                )
            )[0] == 200
            await until(lambda: rev(srv, 1)["state"] == "confirmed")
            assert json.loads(now("sdrs"))[0]["channels"][0]["frequency"] == F2
            p.kill()
            p.wait()
            p = run()
            seen = now("last_seen")
            await until(lambda: now("last_seen") > seen)
            assert (
                now("config_rev") == 1
                and rev(srv, 1)["state"] == "confirmed"
                and "restart" in kinds(srv)
            )
        finally:
            p.kill()
            p.wait()
        show = lambda *a: subprocess.run(
            [sys.executable, "-m", "rino_receiver", "-c", conf, *a],
            env=env,
            capture_output=True,
            text=True,
        )
        assert (
            "revision 1" in show("--show-config").stdout
            and "none altered" in show("--remote-log").stdout
        )

    scenario(tmp_path, t)


@pytest.mark.parametrize(
    "address,shown", [("https://rino.example.org", True), ("https://192.168.10.5", False)]
)
def test_receiver_add_prints_what_to_enter(tmp_path, monkeypatch, capsys, address, shown):
    """2.0.1: with a domain name the lines hold the address. In a lab the receiver's installer enters it."""
    conf = tmp_path / "server.conf"
    conf.write_text(f"[storage]\ndirectory = {tmp_path}\n[access]\npublic_url = {address}\n")
    monkeypatch.setattr(
        "sys.argv",
        ["rino-ctl", "-c", str(conf), "receiver", "add", "LAB-01", "--position=40.8,-73"],
    )
    ctl.main()
    out = capsys.readouterr().out
    assert "id = LAB-01" in out and "token = " in out
    assert (f"url = {address}" in out) == shown and ("--lab ADDRESS" in out) != shown
