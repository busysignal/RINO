"""Tests of the 1.8 changes on the server. Each test names the change request it covers."""

import asyncio, contextlib, hashlib, json, logging, os, sqlite3, stat, subprocess, sys, tarfile, io, time
import pytest
from test_accounts import EXAMPLE, F0, SECRET, Person, scenario
from rino_server import (
    accounts,
    app as application,
    audio,
    backup,
    ctl,
    db as store,
    storage,
    support,
)
from rino_server.config import load


def rid(site="A-1", n=0):
    return f"{site}_sdr1_{F0}_20260101T{n:09d}Z"


G1, G2 = "0f8fad5b-d9cb-469f-a165-70867728950e", "7c9e6679-7425-40de-944b-e07fc1f90ae7"


def report(i, **kw):
    now = time.time()
    r = dict(
        id=i,
        state="end",
        sdr="sdr1",
        frequency=F0,
        start=now - 9,
        end=now - 5,
        duration=4.0,
        iq_rate=24000,
        iq_samples=250,
        ctcss_ok=True,
        ctcss_expected=162.2,
        ctcss_measured=162.2,
        snr_db=20.0,
        snr_max_db=25.0,
        snr_avg_db=20.0,
        rssi_dbfs=-40.0,
        offset_hz=0.0,
        lost_ms=0,
        clock_synced=True,
        clock_error_ms=9.0,
        clock_jump=False,
        record_start=now - 9.5,
    )
    return {**r, **kw}


def sigmf(**about):
    """A description that fits report()."""
    about = {"core:datatype": "ci16_le", "core:sample_rate": 24000, **about}
    return {"global": about, "captures": [{"core:sample_start": 0}], "annotations": []}


class Site:
    """A receiver, as the server sees one."""

    def __init__(self, srv, name="A-1", position=(40.81234, -73.04321)):
        self.srv, self.name, self.position = srv, name, position
        if name != "A-1":
            store.add_receiver(srv.db, name, "test", position, name)
        self.token = store.new_receiver_token(srv.db, name, "test")

    async def __call__(self, method, path, data=None, token=None, **kw):
        h = {
            "X-Site-ID": self.name,
            "Authorization": "Bearer " + (token or self.token),
            **kw.pop("headers", {}),
        }
        async with self.srv.http.request(
            method, self.srv.base + "/api/v1/" + path, headers=h, data=data, **kw
        ) as r:
            return r.status, await r.text()

    async def beat(self, **kw):
        lat, lon = kw.pop("position", self.position)
        return await self(
            "POST",
            "heartbeat",
            json={
                "time": time.time(),
                "version": "2.0.1",
                "name": self.name,
                "lat": lat,
                "lon": lon,
                "sdrs": [
                    {
                        "name": "sdr1",
                        "driver": "sim",
                        "ok": True,
                        "error": None,
                        "noise_dbfs": -60,
                        "lost_ms": 0,
                        "channels": [{"frequency": F0, "ctcss": 162.2, "squelch_db": 8}],
                    }
                ],
                "health": {"queue_pending": 0},
                **kw,
            },
        )

    async def send(self, r):
        return await self("POST", "reception", json=r)

    async def iq(self, i, body, digest=None):
        return await self(
            "PUT",
            f"reception/{i}/iq",
            body,
            headers={"X-SHA256": digest or hashlib.sha256(body).hexdigest()},
        )


def one(srv, sql, *args):
    return srv.db.execute(sql, args).fetchone()


# ---- CR-001 and CR-010: identity, position, trust and doubts


def test_cr001_only_approved_positions_count(tmp_path):
    async def t(srv, person):
        boss = person()
        await boss.login("boss")
        a = Site(srv)
        assert (await a.beat())[0] == 200
        state = lambda: boss("/api/state")
        # A site that reports another position: the map does not follow, and its reports are marked.
        assert (await a.beat(position=(41.5, -72.0)))[0] == 200
        r = (await state())[1]["receivers"][0]
        assert (r["status"], round(r["lat"], 5), r["reported"]["lat"]) == (
            "moved",
            40.81234,
            41.5,
        ) and "miles" in r["reason"]
        i = rid(n=1)
        assert (await a.send(report(i, start=time.time() - 99, end=time.time() - 95)))[0] == 200
        row = one(srv, "SELECT * FROM receptions WHERE id=?", i)
        assert (row["trusted"], round(row["lat"], 5), row["reported_lat"]) == (0, 40.81234, 41.5)
        tx = [x for x in (await state())[1]["transmissions"] if x["receptions"][0]["id"] == i][0]
        assert "Not verified: A-1." in tx["doubts"]
        found = (await boss(f"/api/transmission/{tx['id']}/location"))[1]
        assert "reason" in found and "A-1" in found["left_out"][0]
        # back where it was
        await a.beat()
        assert (await state())[1]["receivers"][0]["status"] == "approved"
        # Quarantine holds until an administrator ends it. New sites wait for approval.
        act = lambda **b: boss("/api/admin/receiver", b)
        assert (await act(action="quarantine", site="A-1"))[0] == 400
        assert (await act(action="quarantine", site="A-1", reason="antenna replaced"))[0] == 200
        await a.beat()
        assert (await state())[1]["receivers"][0]["status"] == "quarantined"
        store.add_receiver(srv.db, "B-2", "test")
        b = Site.__new__(Site)
        b.srv, b.name, b.position, b.token = (
            srv,
            "B-2",
            (40.9, -73.1),
            store.new_receiver_token(srv.db, "B-2", "t"),
        )
        assert (await act(action="approve", site="B-2"))[0] == 409  # nothing reported yet
        await b.beat()
        assert (await state())[1]["receivers"][1]["status"] == "pending"
        assert (await act(action="approve", site="B-2"))[0] == 200
        assert (await state())[1]["receivers"][1]["status"] == "approved"
        log = [(e["actor"], e["action"]) for e in (await boss("/api/admin/audit"))[1]]
        assert ("boss", "position approved") in log and ("boss", "quarantined") in log
        # One site cannot speak for another.
        assert (await b.send(report(rid("A-1", 5))))[0] == 400
        assert (await b.iq(i, b"\0" * 1000))[0] == 404

    scenario(tmp_path, t)


def test_cr010_doubtful_groups_give_no_area(tmp_path):
    async def t(srv, person):
        boss = person()
        await boss.login("boss")
        now = time.time()
        sites = [
            Site(srv, n, p)
            for n, p in (("B-1", (40.8, -73.0)), ("B-2", (40.9, -73.0)), ("B-3", (40.85, -73.1)))
        ]
        for k, s in enumerate(sites):
            await s.beat()
            assert (
                await s.send(report(rid(s.name), start=now - 20, end=now - 10, duration=10.0))
            )[0] == 200
        tx = one(srv, "SELECT tx_id FROM receptions WHERE id=?", rid("B-1"))[0]
        got = (await boss(f"/api/transmission/{tx}/location"))[1]
        assert got["heard"] == 3 and got["left_out"] == []
        assert {
            x["id"]: x["grouping"] for x in (await boss("/api/state"))[1]["transmissions"]
        } == {tx: "tentative", srv.tx: "single site"}
        # The same, but one site heard something that went on much longer.
        for k, s in enumerate(sites):
            end = now - (2 if k == 2 else 40)
            await s.send(report(rid(s.name, 7), start=now - 50, end=end, duration=end - now + 50))
        tx = one(srv, "SELECT tx_id FROM receptions WHERE id=?", rid("B-1", 7))[0]
        t = [x for x in (await boss("/api/state"))[1]["transmissions"] if x["id"] == tx][0]
        assert any("more than one transmission" in d for d in t["doubts"])
        got = (await boss(f"/api/transmission/{tx}/location"))[1]
        assert "reason" in got and got["left_out"] == [
            "B-3: heard it begin or end at another time"
        ]
        # A weak site that lost the signal for a moment, and heard it in two pieces, is no reason for doubt.
        for s, pieces in zip(sites, ([(80, 60)], [(80, 60)], [(80, 74), (70, 60)])):
            for n, (a, b) in enumerate(pieces):
                await s.send(
                    report(rid(s.name, 20 + n), start=now - a, end=now - b, duration=float(a - b))
                )
        tx = one(srv, "SELECT tx_id FROM receptions WHERE id=?", rid("B-3", 21))[0]
        assert (await boss(f"/api/transmission/{tx}/location"))[1]["heard"] == 3

    scenario(tmp_path, t)


# ---- CR-002 and CR-004: storage limits, unchangeable observations, crashes


def test_cr002_limits_hold_with_parallel_uploads(tmp_path, monkeypatch):
    async def t(srv, person):
        a, b = Site(srv), Site(srv, "B-1", (40.8, -73.0))
        await a.beat()
        await b.beat()
        srv.storage.budget, srv.storage.site_budget, srv.storage.min_free = 10_000, 5_000, 0
        body = b"\1" * 1000
        ids = [rid(n=k) for k in range(12)]
        for k, i in enumerate(ids):
            assert (
                await a.send(
                    report(i, start=time.time() - 500 + 20 * k, end=time.time() - 496 + 20 * k)
                )
            )[0] == 200
        assert (await b.send(report(rid("B-1"), start=time.time() - 900, end=time.time() - 896)))[
            0
        ] == 200
        assert (await b.iq(rid("B-1"), body))[0] == 200

        async def put(i):
            for _ in range(40):
                s = (await a.iq(i, body))[0]
                if s != 503:
                    return s
                await asyncio.sleep(0.05)

        assert set(await asyncio.gather(*map(put, ids))) == {200}
        # A busy site makes room among its own recordings only: its oldest ones go to the archive.
        used, _, archive = srv.storage.usage(srv.db)
        assert used == {"A-1": 5000, "B-1": 1000} and archive == 7000
        files = lambda: sum(
            f.endswith(".sigmf-data") for _, _, fs in os.walk(srv.storage.dir) for f in fs
        )
        assert files() == 13 and srv.storage.reserved == {"A-1": 0, "B-1": 0}
        # 2.6: the archive is limited as well. What leaves it is deleted, and not taken again.
        srv.storage.archive_budget = 3000
        new = rid(n=99)
        assert (await a.send(report(new)))[0] == 200 and (await a.iq(new, body))[0] == 200
        used, _, archive = srv.storage.usage(srv.db)
        assert used == {"A-1": 5000, "B-1": 1000} and archive == 3000 and files() == 9
        gone = [
            i
            for i in ids
            if one(srv, "SELECT iq_state FROM receptions WHERE id=?", i)[0] == "deleted"
        ]
        assert len(gone) == 5 and (await a.iq(gone[0], body))[1] == '{"ok": true, "iq": "deleted"}'
        # A disk without room refuses, whatever the budget says.
        srv.storage.min_free = 1e18
        await a.send(report(rid(n=98)))
        assert (await a.iq(rid(n=98), body))[0] == 507
        assert srv.storage.counts["refused"] == 1

    scenario(tmp_path, t)


def test_cr004_finished_observations_never_change(tmp_path):
    async def t(srv, person):
        a = Site(srv)
        await a.beat()
        i, body = rid(), bytes(range(250)) * 4
        assert (await a.iq(i, body))[0] == 404  # unknown reception
        assert json.loads((await a.send(report(i, state="start", end=None)))[1])["iq"] == "wanted"
        assert (await a.iq(i, body))[0] == 409  # not finished
        final = report(i)
        assert (await a.send(final))[0] == 200
        before = dict(one(srv, "SELECT * FROM receptions WHERE id=?", i))
        assert (await a.send(final))[0] == 200  # a repeat changes nothing
        # neither does a late live message
        assert (await a.send({**final, "state": "update"}))[0] == 200
        for change in (
            {"snr_avg_db": 60.0},
            {"start": final["start"] - 2},
            {"frequency": F0 + 5000},
            {"iq_samples": 999},
        ):
            assert (await a.send({**final, **change}))[0] in (400, 409), change
        assert dict(one(srv, "SELECT * FROM receptions WHERE id=?", i)) == before
        assert one(srv, "SELECT COUNT(*) FROM conflicts")[0] >= 3
        assert (await a.iq(i, body[:-4]))[0] == 400  # not the announced size
        assert (await a.iq(i, body, "0" * 64))[0] == 422  # damaged on the way
        assert (await a.iq(i, body, "xyz"))[0] == 400
        assert (
            (await a.iq(i, body)) == (200, '{"ok": true, "iq": "stored"}') == (await a.iq(i, body))
        )
        assert (await a.iq(i, body[::-1]))[0] == 409  # another recording
        meta, other = json.dumps(sigmf()), json.dumps(sigmf(x=1))
        assert (
            (await a("PUT", f"reception/{i}/meta", meta))[0]
            == 200
            == (await a("PUT", f"reception/{i}/meta", meta))[0]
        )
        assert (await a("PUT", f"reception/{i}/meta", other))[0] == 409 and (
            await a("PUT", f"reception/{i}/meta", "no")
        )[0] == 400
        with open(srv.storage.path(i) + ".sigmf-data", "rb") as fh:
            assert fh.read() == body
        # The download is a tar that holds exactly this, and needs no temporary copy.
        boss = person()
        await boss.login("boss")
        async with srv.http.get(
            srv.base + f"/api/reception/{i}/iq", headers={"Cookie": boss.cookie}
        ) as r:
            data = await r.read()
            assert len(data) == int(r.headers["Content-Length"])
        with tarfile.open(fileobj=io.BytesIO(data)) as tar:
            assert (
                tar.extractfile(f"{i}/{i}.sigmf-data").read() == body and len(tar.getnames()) == 2
            )

    scenario(tmp_path, t)


@pytest.mark.parametrize(
    "crash", ["before rename", "after rename", "other content", "file lost", "file left"]
)
def test_cr004_crashes_are_finished_or_undone(tmp_path, crash):
    cfg = _config(tmp_path)
    s = storage.Storage(cfg)
    db = store.connect(cfg.db_path)
    store.add_receiver(db, "A-1", "t", (1, 1))
    i, body = rid(), b"\7" * 1000
    store.save_reception(db, "A-1", report(i), 1.5)
    path = s.path(i) + ".sigmf-data"
    os.makedirs(os.path.dirname(path))
    (tmp_path / "iq" / ".upload-abc").write_bytes(body)
    state = {"file lost": "stored", "file left": "deleted"}.get(crash, "committing")
    db.execute(
        "UPDATE receptions SET iq_state=?, iq_sha256=?, iq_bytes=?",
        (state, hashlib.sha256(body).hexdigest(), 1000 * (state == "stored")),
    )
    if crash in ("after rename", "other content", "file left"):
        open(path, "wb").write(body if crash != "other content" else b"x" * 1000)
    s.reconcile(db)
    row = db.execute("SELECT * FROM receptions").fetchone()
    want = {
        "before rename": ("", 0),
        "after rename": ("stored", 1000),
        "other content": ("", 0),
        "file lost": ("missing", 0),
        "file left": ("deleted", 0),
    }
    assert (row["iq_state"], row["iq_bytes"]) == want[crash]
    assert (
        os.path.exists(path) == (crash == "after rename")
        and not (tmp_path / "iq" / ".upload-abc").exists()
    )


# ---- CR-003 and CR-017: what visitors may fetch, and headers everywhere


def test_cr003_cr017_every_route(tmp_path):
    async def t(srv, person):
        boss, anon = person(), person()
        await boss.login("boss")
        want = {
            "Content-Security-Policy",
            "X-Content-Type-Options",
            "X-Frame-Options",
            "Referrer-Policy",
            "Cache-Control",
            "Permissions-Policy",
        }
        open_to_all, seen = set(), 0
        for r in srv.routes:
            path = r.resource.canonical if r.resource else ""
            url = path.replace("{id}", "1").replace("{action}", "x").replace("{kind}", "iq")
            if r.method == "HEAD" or not path or path == "/api/stream":
                continue
            url = url + "/style.css" if path == "/static" else url
            async with srv.http.request(
                r.method,
                srv.base + url,
                allow_redirects=False,
                json={} if r.method == "POST" else None,
            ) as a:
                seen += 1
                assert want <= set(a.headers), (r.method, url, a.status)
                if a.status == 200:
                    open_to_all.add(path)
        assert seen > 30
        assert open_to_all == {
            "/",
            "/about",
            "/forgot",
            "/reset",
            "/login/info",
            "/logout",
            "/theme.css",
            "/static",
            "/healthz",
        }
        for url, status in (
            ("/nothing", 302),
            ("/map", 302),
            ("/api/nothing", 401),
            ("/static/none.js", 302),
            ("/static/app.js", 302),
            ("/static/leaflet/leaflet.js", 302),
            ("/static/", 302),
        ):
            async with srv.http.get(srv.base + url, allow_redirects=False) as a:
                assert a.status == status and want <= set(a.headers)
        async with srv.http.get(srv.base + "/api/stream", headers={"Cookie": boss.cookie}) as a:
            assert want <= set(a.headers) and a.headers["Cache-Control"] == "no-store"
        assert (await anon("/healthz"))[1] == {"ok": True}

    scenario(tmp_path, t)


# ---- CR-005: backups


def _config(tmp_path, extra=""):
    p = tmp_path / "server.conf"
    p.write_text(f"[storage]\ndirectory = {tmp_path}\nmin_free_gb = 0.5\n" + extra)
    return load(str(p))


@pytest.mark.skipif(
    not any(os.access(d + "/gpg", os.X_OK) for d in os.environ["PATH"].split(":")),
    reason="gpg is missing",
)
def test_cr005_backup_and_restore(tmp_path):
    live = tmp_path / "live"
    live.mkdir()
    cfg = _config(live)
    s, db = storage.Storage(cfg), store.connect(cfg.db_path)
    store.add_user(db, "boss", store.hash_password("password-1234"), "admin")
    store.add_receiver(db, "A-1", "t", (40.8, -73))
    db.execute("INSERT INTO sessions(token,user,expires) VALUES('t','boss',9e9)")
    body, i = os.urandom(200_000), rid()
    store.save_reception(db, "A-1", report(i, iq_samples=50_000), 1.5)
    os.makedirs(os.path.dirname(s.path(i)))
    open(s.path(i) + ".sigmf-data", "wb").write(body)
    open(s.path(i) + ".sigmf-meta", "w").write("{}")
    db.execute(
        "UPDATE receptions SET iq_state='stored',iq_bytes=200000,iq_sha256=?",
        (hashlib.sha256(body).hexdigest(),),
    )
    key = tmp_path / "pass"
    key.write_text("correct horse battery")
    key.chmod(0o644)
    with pytest.raises(backup.BackupError, match="read by others"):
        backup.create(cfg, str(live / "server.conf"), str(tmp_path / "b"), str(key))
    key.chmod(0o600)
    f, m = backup.create(cfg, str(live / "server.conf"), str(tmp_path / "b"), str(key))
    assert (
        os.path.basename(f).startswith("RINO_20")
        and "_v3.0.0_backup_" in f
        and stat.S_IMODE(os.stat(f).st_mode) == 0o600
    )
    raw = open(f, "rb").read()
    assert (
        b"boss" not in raw
        and b"rino.db" not in raw
        and os.listdir(tmp_path / "b") == [os.path.basename(f)]
    )
    assert len(backup.verify(f, str(key))["iq"]) == 2
    bad = tmp_path / "bad"
    bad.write_text("the wrong passphrase")
    bad.chmod(0o600)
    with pytest.raises(backup.BackupError):
        backup.verify(f, str(bad))
    for damaged in (raw[:-2000], raw[:5000] + bytes([raw[5000] ^ 1]) + raw[5001:]):
        (tmp_path / "d.gpg").write_bytes(damaged)
        with pytest.raises(backup.BackupError):
            backup.restore(str(tmp_path / "d.gpg"), str(live), str(live / "server.conf"), str(key))
    # a failed restore touches nothing
    assert one_of(cfg.db_path, "SELECT COUNT(*) FROM users") == 1
    db.execute("DELETE FROM receptions")
    db.execute("DELETE FROM users")
    db.close()
    _, kept = backup.restore(
        f, str(live), str(tmp_path / "server.conf"), str(key), with_config=True
    )
    assert (
        one_of(cfg.db_path, "SELECT name FROM users") == "boss"
        and one_of(cfg.db_path, "SELECT COUNT(*) FROM sessions") == 0
    )
    assert open(s.path(i) + ".sigmf-data", "rb").read() == body and len(kept) == 1
    # the replaced data is still there
    assert one_of(kept[0] + "/rino.db", "SELECT COUNT(*) FROM users") == 0
    assert storage.Storage(cfg).reconcile(store.connect(cfg.db_path))["missing"] == 0


def one_of(path, sql):
    with contextlib.closing(sqlite3.connect(path)) as db:
        return db.execute(sql).fetchone()[0]


# ---- CR-006 and CR-018: accounts


def test_cr006_changes_need_a_fresh_check(tmp_path):
    async def t(srv, person):
        boss, guest = person(), person()
        await boss.login("boss")
        await guest.login("guest")
        user = lambda: boss(
            "/api/admin/user", {"action": "email", "name": "guest", "email": "g@example.org"}
        )
        assert (await user())[0] == 200
        srv.db.execute("UPDATE sessions SET verified=?", (time.time() - 1000,))
        for path, body in (("user", {}), ("settings", {}), ("receiver", {}), ("email-test", {})):
            status, a = await boss("/api/admin/" + path, body)
            assert status == 403 and a["verify"] is True
        assert (await boss("/api/state"))[0] == 200  # looking still works
        v = lambda **b: boss("/api/account/verify", b)
        assert (await v(current="wrong", code=boss.code()))[0] == 403 and (
            await v(current="password-1234")
        )[0] == 403
        code = boss.code()
        assert (await v(current="password-1234", code=code))[0] == 200 and (await user())[0] == 200
        # The password alone changes nothing in an account with an app, and no code works twice.
        for action, extra in (
            ("password", {"password": "brand-new-one"}),
            ("email", {"email": "x@y.org"}),
            ("mfa-codes", {}),
        ):
            assert (
                await boss(
                    "/api/account/" + action, {"current": "password-1234", "code": code, **extra}
                )
            )[0] == 403
            assert (await boss("/api/account/" + action, {"current": "password-1234", **extra}))[
                0
            ] == 403
        srv.db.execute("DELETE FROM throttle")
        assert (
            await boss(
                "/api/account/password",
                {"current": "password-1234", "password": "brand-new-one", "code": boss.code()},
            )
        )[0] == 200
        assert (
            await boss("/api/account/mfa-off", {"current": "brand-new-one", "code": boss.code()})
        )[0] == 403
        # A user without an app is not asked for a code. After a change of role, an app is needed at once.
        assert (
            await guest("/api/account/email", {"current": "password-1234", "email": "a@b.org"})
        )[0] == 200
        srv.db.execute("UPDATE sessions SET verified=?", (time.time(),))
        assert (
            await boss("/api/admin/user", {"action": "role", "name": "guest", "role": "admin"})
        )[0] == 200
        assert (await guest("/api/state"))[0] == 403 and (await guest("/api/account"))[1][
            "stage"
        ] == "enroll"

    scenario(tmp_path, t)


def test_cr018_guessing_and_disabled_users(tmp_path):
    async def t(srv, person):
        frm = lambda ip: {"X-Forwarded-For": "6.6.6.6, " + ip}  # nginx adds the last one
        bad = lambda ip, name="guest": person()(
            "/login", {"user": name, "password": "nope"}, **frm(ip)
        )
        good = lambda ip: person()(
            "/login", {"user": "guest", "password": "password-1234"}, **frm(ip)
        )
        assert (await good("10.0.0.1"))[0] == 200
        # one address, one account
        assert [(await bad("10.0.0.2"))[0] for _ in range(11)][-2:] == [401, 429]
        assert (await bad("10.0.0.2", "other"))[0] == 401
        srv.db.execute(
            "INSERT INTO throttle SELECT 'account guest', ? FROM (SELECT 1 UNION ALL SELECT 2)",
            (time.time(),),
        )
        for k in range(18):  # many addresses, one account
            await bad(f"10.0.1.{k}")
        assert (await good("10.9.9.9"))[0] == 429
        assert (await good("10.0.0.1"))[0] == 200  # its owner is not locked out
        assert (await bad("2001:db8:1:2::1"))[0] == 429  # and IPv6 counts by network:
        assert (
            srv.client_address(type("R", (), {"remote": "2001:db8:1:2:3::9", "headers": {}}))
            == "2001:db8:1:2::/64"
        )
        assert (
            srv.client_address(
                type("R", (), {"remote": "8.8.8.8", "headers": {"X-Forwarded-For": "1.1.1.1"}})
            )
            == "8.8.8.8"
        )
        # A restart does not give new attempts.
        assert one(srv, "SELECT COUNT(*) FROM throttle")[0] > 20
        srv.db.execute("DELETE FROM throttle")
        # Disabled: logged out at once, no login, no reset, and the last administrator is protected.
        boss, guest = person(), person()
        await boss.login("boss")
        await guest.login("guest")
        do = lambda action, name: boss("/api/admin/user", {"action": action, "name": name})
        assert (await do("disable", "boss"))[0] == 409 and (await do("disable", "guest"))[0] == 200
        assert (await guest("/api/state"))[0] == 401 and (await good("10.0.0.1"))[0] == 401
        n = len(srv.mail_got)
        await person()("/forgot", {"who": "guest"})
        await asyncio.sleep(0.2)
        assert len(srv.mail_got) == n
        assert (await do("enable", "guest"))[0] == 200 and (await good("10.0.0.1"))[0] == 200
        # The password was changed while a login with the old one was being checked: no session.
        real = srv.hashing

        async def slow(f, *a):
            ok = await real(f, *a)
            srv.db.execute(
                "UPDATE users SET password=? WHERE name='guest'",
                (store.hash_password("something-else"),),
            )
            return ok

        srv.hashing = slow
        assert (await good("10.0.0.1"))[0] == 401

    scenario(tmp_path, t)


# ---- CR-007 and CR-016: busy with media, or with a locked database


def test_cr007_media_cannot_block_the_rest(tmp_path, monkeypatch):
    async def t(srv, person):
        a = Site(srv)
        await a.beat()
        i = rid()
        body = b"\0" * 1000
        await a.send(report(i))
        await a.iq(i, body)
        boss = person()
        await boss.login("boss")
        monkeypatch.setattr(application, "iq_to_wav", lambda p, r: time.sleep(1.5) or b"RIFF")
        jobs = [asyncio.create_task(boss(f"/api/reception/{i}/audio.wav")) for _ in range(12)]
        await asyncio.sleep(0.3)
        began = time.monotonic()
        assert (await person().login("guest"))[0] == 200 and (await boss("/api/state"))[0] == 200
        assert time.monotonic() - began < 1.2
        got = [s for s, _ in await asyncio.gather(*jobs)]
        assert got.count(503) == 6 and got.count(200) == 6
        srv.db.execute("UPDATE receptions SET iq_bytes=90000000 WHERE id=?", (i,))
        assert (await boss(f"/api/reception/{i}/audio.wav"))[0] == 413
        monkeypatch.setattr(application, "STREAMS_PER_ADDRESS", 2)
        async with (
            srv.http.get(srv.base + "/api/stream", headers={"Cookie": boss.cookie}) as x,
            srv.http.get(srv.base + "/api/stream", headers={"Cookie": boss.cookie}) as y,
        ):
            await x.content.readline()
            await y.content.readline()
            assert (await boss("/api/stream"))[0] == 503

    scenario(tmp_path, t)


def test_cr016_locked_database_does_not_stop_reading(tmp_path):
    async def t(srv, person):
        boss = person()
        await boss.login("boss")
        a = Site(srv)
        await a.beat()
        other = sqlite3.connect(srv.cfg.db_path, isolation_level=None)
        other.execute("BEGIN IMMEDIATE")
        beat = asyncio.create_task(a.beat())  # has to wait
        await asyncio.sleep(0.1)
        srv.metrics["loop_delay_max_ms"] = 0
        for _ in range(15):
            began = time.monotonic()
            assert (await boss("/api/state"))[0] == 200 and time.monotonic() - began < 0.5
            await asyncio.sleep(0.05)
        assert not beat.done()
        other.execute("ROLLBACK")
        assert (await beat)[0] == 200 and srv.metrics["loop_delay_max_ms"] < 400

        # A change that fails half-way leaves nothing behind.
        def half(db):
            db.execute("DELETE FROM users")
            raise RuntimeError

        with pytest.raises(RuntimeError):
            await srv.write(half)
        assert one(srv, "SELECT COUNT(*) FROM users")[0] == 2
        srv.waiting = application.WRITE_QUEUE
        assert (await a.beat())[0] == 503
        srv.waiting = 0

    scenario(tmp_path, t)


# ---- CR-008: tokens


def test_cr008_tokens(tmp_path):
    async def t(srv, person):
        a = Site(srv)
        old = a.token
        assert (await a.beat())[0] == 200
        a.token = store.new_receiver_token(srv.db, "A-1", "t", overlap_s=60)
        # both work
        assert (await a.beat())[0] == 200 and (await a("POST", "heartbeat", token=old, json={}))[
            0
        ] == 400
        srv.db.execute(
            "UPDATE receiver_tokens SET expires=1 WHERE token=?", (store.hash_token(old),)
        )
        assert (await a("POST", "heartbeat", token=old, json={}))[0] == 401
        short = store.new_receiver_token(srv.db, "A-1", "t", expires=time.time() - 1)
        assert (
            (await a("POST", "heartbeat", token=short, json={}))[0] == 401 == (await a.beat())[0]
        )
        a.token = store.new_receiver_token(srv.db, "A-1", "t")
        assert (await a.beat())[0] == 200
        store.revoke_receiver(srv.db, "A-1", "t")
        assert (await a.beat())[0] == 401
        assert a.token not in str(
            [tuple(r) for r in srv.db.execute("SELECT * FROM receiver_tokens")]
        )
        # another site's token
        b = Site(srv, "B-1", (1, 1))
        b.name = "A-1"
        assert (await b.beat())[0] == 401

    scenario(tmp_path, t)


# ---- CR-009: malformed input


def test_cr009_malformed_input_changes_nothing(tmp_path):
    async def t(srv, person):
        a = Site(srv)
        await a.beat()
        snap = lambda: [
            tuple(r)
            for x in ("receivers", "receptions", "transmissions")
            for r in srv.db.execute(f"SELECT * FROM {x}")
        ]
        before, good = snap(), report(rid())
        for k, vals in {
            "id": (None, 5, "x", rid("B-1")),
            "guid": (5, "x", "0F8FAD5B-D9CB-469F-A165-70867728950E", G1 + "0", G1[:-1], [G1]),
            "state": (None, "gone", []),
            "frequency": ("4", None, True, 0, 1e300, 1.5),
            "start": (None, "now", -1),
            "end": (None, "x", 5),
            "duration": (None, -1, 99, [1]),
            "sdr": (None, {}),
            "iq_rate": (0, None),
            "iq_samples": (-1, "9", 1.5),
            "ctcss_ok": (1, None),
            "snr_db": ("9", [], 1e9),
            "lost_ms": (-1, "x"),
            "clock_synced": ("yes",),
            "incomplete": (1,),
        }.items():
            for v in vals:
                assert (await a.send({**good, k: v}))[0] == 400, (k, v)
        for body in (b"", b"[]", b"{", b"null", b"\xff", b'{"id": NaN}', b"[" * 5000):
            assert (
                (await a("POST", "reception", body))[0]
                == (await a("POST", "heartbeat", body))[0]
                == 415
            ), body[:9]
        for extra in (
            {"position": (91, 0)},
            {"position": (None, 0)},
            {"position": (0, "x")},
            {"sdrs": {}},
            {"sdrs": [1]},
            {"sdrs": [{}] * 4},
            {"sdrs": [{"name": "a", "ok": 1}]},
            {"sdrs": [{"name": "a", "ok": True, "channels": [{"frequency": "x"}]}]},
            {"time": "x"},
            {"health": []},
            {"health": {"queue_pending": "9"}},
            {"name": 5},
        ):
            assert (await a.beat(**extra))[0] == 400, extra
        assert (await a("POST", "reception", b"x", headers={"Content-Encoding": "gzip"}))[0] in (
            400,
            415,
        )
        assert snap() == before
        boss = person()
        await boss.login("boss")
        for path in (
            "/api/admin/user",
            "/api/admin/settings",
            "/api/admin/receiver",
            f"/api/transmission/{srv.tx}",
        ):
            assert (await boss(path, []))[0] == 400
        assert (await boss(f"/api/transmission/{srv.tx}", {"flagged": "yes"}))[0] == 400
        assert (await boss("/api/history?before=x"))[0] == 400 and srv.metrics["errors"] == 0

    scenario(tmp_path, t)


@pytest.mark.parametrize(
    "text",
    [
        "[storage]\nmax_gb = nan",
        "[storage]\nmax_gb = -1",
        "[storage]\nmax_gb = x",
        "[storage]\nkeep_days = 0",
        "[storage]\nmax_upload_mb = 90\nmax_gb = 0.1",
        "[network]\nport = 70000",
        "[network]\nlog_format = xml",
        "[access]\nlogin_required = maybe",
        "[website]\nsession_hours = inf",
        "[location]\nmin_sites = 2",
        "[receivers]\nposition_tolerance_m = 0",
        "no section",
    ],
)
def test_cr009_settings_are_checked(tmp_path, text):
    p = tmp_path / "s"
    p.write_text(text)
    with pytest.raises(ValueError):
        load(str(p))


def test_cr009_unknown_settings_are_named(tmp_path):
    p = tmp_path / "s"
    p.write_text("[storage]\nmaxgb = 5\n[extra]\na = 1\n[access]\nmfa = off\n")
    c = load(str(p))
    assert len(c.warnings) == 3 and c.mfa == "admins" and load(EXAMPLE).warnings == []


# ---- CR-011: times


def test_cr011_uncertain_times_stay_apart(tmp_path):
    db = store.connect(str(tmp_path / "x.db"))
    now = time.time()
    for s in "ABCDE":
        store.add_receiver(db, s * 2, "t", (40.8, -73))
        db.execute(
            "UPDATE receivers SET lat=40.8,lon=-73,last_seen=?,clock_error=0,sdrs='[]' WHERE site_id=?",
            (now, s * 2),
        )
    r = lambda **k: report("x" + str(len(k)) + str(sorted(k)), start=now - 9, end=now - 5, **k)
    _, good = store.save_reception(db, "AA", r(), 1.5)
    assert store.save_reception(db, "BB", r(sdr="sdr2"), 1.5)[1] == good
    for site, bad in (
        ("CC", dict(clock_synced=False)),
        ("DD", dict(clock_jump=True)),
        ("EE", dict(clock_error_ms=9000.0)),
    ):
        _, tx = store.save_reception(db, site, r(**bad), 1.5)
        assert tx != good and any(
            "Time uncertain" in d for d in store.transmissions(db, "id=?", (tx,))[0]["doubts"]
        )
        assert store.location_data(db, tx)[0] == []
    future = report("f", start=now + 60, end=now + 64)
    _, tx = store.save_reception(db, "AA", future, 1.5)
    assert "future" in store.transmissions(db, "id=?", (tx,))[0]["receptions"][0]["time_reason"]


# ---- CR-022: health and support


def test_cr022_health_and_support_bundle(tmp_path):
    async def t(srv, person):
        a = Site(srv)
        boss, guest = person(), person()
        await boss.login("boss")
        await guest.login("guest")
        await a.beat(
            health={
                "queue_pending": 4,
                "queue_oldest_s": 9000,
                "queue_rejected": 2,
                "clock_synced": False,
            },
            position=(41, -73),
        )
        h = (await boss("/api/admin/health"))[1]
        text = " ".join(h["alerts"])
        for part in (
            "not trusted",
            "4 recordings wait",
            "2 uploads were rejected",
            "clock is not reliable",
        ):
            assert part in text, part
        assert (await guest("/api/admin/health"))[0] == 403
        # 2.0: entries of the audit log name people. In both formats of the journal they are left out.
        entry = logging.LogRecord(
            "audit", logging.INFO, "", 0, '{"actor": "boss", "ip": "2001:db8::1"}', (), None
        )
        other = logging.LogRecord("storage", logging.INFO, "", 0, "ordinary line kept", (), None)
        plain = logging.Formatter("%(levelname)s %(name)s: %(message)s")
        journal = "\n".join(
            f"2026-12-28T23:00:00 host rino[1]: {f.format(r)}"
            for f in (plain, ctl.JsonLines())
            for r in (entry, other)
        )
        monkey = pytest.MonkeyPatch()
        monkey.setattr(support, "output", lambda *c: journal if c[0] == "journalctl" else "")
        try:
            name, data = support.bundle(srv.cfg, str(tmp_path / "server.conf"))
        finally:
            monkey.undo()
        assert name.startswith("RINO_20") and name.endswith("_v3.0.0_support_server.tar.gz")
        with tarfile.open(fileobj=io.BytesIO(data)) as tar:
            text = "".join(tar.extractfile(m).read().decode() for m in tar)
        for private in (
            a.token,
            store.hash_token(a.token),
            SECRET,
            "40.81",
            "Secret Hill",
            "A-1",
            "boss",
            "example.org",
            "rino@",
            "password-1234",
        ):
            assert private not in text, private
        assert text.count("ordinary line kept") == 2 and "2001:db8" not in text
        assert '"iq_states"' in text and "[storage] max_gb = 25" in text

    scenario(tmp_path, t)


# ---- 2.5: the GUID of a recording


def test_25_each_recording_keeps_its_own_guid(tmp_path):
    """Three sites that hear one transmission make three recordings, each with a GUID of its own."""

    async def t(srv, person):
        sites = [Site(srv), Site(srv, "B-1", (40.9, -73.1)), Site(srv, "C-1", (40.85, -73.0))]
        guids = [G1, G2, "9b2d1f0a-5a3c-4c55-8f2e-3f1f3c0d9a11"]
        when = time.time()
        for site, guid in zip(sites, guids):
            await site.beat()
            r = report(rid(site.name), guid=guid, start=when - 9, end=when - 5)
            assert (await site.send({**r, "state": "start", "end": None}))[0] == 200
            assert (await site.send(r))[0] == 200
            assert (await site.send(r))[0] == 200  # sent again after a lost answer
        rows = srv.db.execute(
            "SELECT guid, tx_id FROM receptions WHERE guid IS NOT NULL ORDER BY site_id"
        ).fetchall()
        assert [r["guid"] for r in rows] == guids and len({r["tx_id"] for r in rows}) == 1

    scenario(tmp_path, t)


def test_25_a_guid_cannot_move_to_another_recording(tmp_path):
    async def t(srv, person):
        a = Site(srv)
        await a.beat()
        first, second = report(rid(n=1), guid=G1), report(rid(n=2), guid=G1)
        assert (await a.send(first))[0] == 200
        status, text = (await a.send(second))[:2]
        assert status == 409 and "GUID" in str(text)
        # Neither can a recording change its own.
        assert (await a.send({**first, "guid": G2}))[0] == 409
        rows = srv.db.execute("SELECT id, guid FROM receptions WHERE guid IS NOT NULL").fetchall()
        assert [tuple(r) for r in rows] == [(first["id"], G1)]
        assert one(srv, "SELECT COUNT(*) FROM conflicts WHERE kind='guid'")[0] == 2
        # Clients before 2.5 send none, and any number of recordings can be without.
        assert (await a.send(report(rid(n=3))))[0] == (await a.send(report(rid(n=4))))[0] == 200

    scenario(tmp_path, t)


def test_25_the_file_must_have_the_guid_of_the_report(tmp_path):
    async def t(srv, person):
        a = Site(srv)
        await a.beat()
        r = report(rid(), guid=G1)
        assert (await a.send(r))[0] == 200

        async def meta(guid):
            body = json.dumps(sigmf(**{"rino:guid": guid})).encode()
            return (await a("PUT", f"reception/{r['id']}/meta", body))[0]

        assert await meta(G2) == 400
        assert await meta(G1) == 200

    scenario(tmp_path, t)
