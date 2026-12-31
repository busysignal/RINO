"""3.0, tickets S4 to S12: what a stranger, a stolen login or a lost receiver can still do."""

import asyncio
import json
import os
import re
import shutil
import sqlite3
import subprocess
import time

import pytest
from test_accounts import scenario
from test_join import HASH, ask, invite, yes_to
from test_server_hardening import G1, Site, report, rid

from rino_server import accounts, backup, config, enroll, maplink, watch
from rino_server import db as store

ROOT = os.path.join(os.path.dirname(__file__), "..")


async def raw(srv, text):
    """Sends bytes as they are, and returns the status."""
    host, port = srv.base.removeprefix("http://").split(":")
    r, w = await asyncio.open_connection(host, int(port))
    w.write(text.replace("\n", "\r\n").encode())
    line = await asyncio.wait_for(r.readline(), 5)
    w.close()
    return int(line.split()[1])


# ---- S4: the front door ----


def test_one_token_and_one_site(tmp_path):
    """CR-039. What is wrong at first sight never reaches the database."""

    async def t(srv, person):
        s = Site(srv)
        good = s.token
        asked = []
        real = srv.at_door

        async def door(work, *args):
            asked.append(work)
            return await real(work, *args)

        srv.at_door = door
        site, bearer = "X-Site-ID: A-1", f"Authorization: Bearer {good}"
        for lines in (
            [bearer],
            [site],
            [site, site, bearer],
            [site, bearer, bearer],
            [site, "Authorization: Basic abc"],
            [site, "Authorization: " + good],
            [site, "Authorization: Bearer"],
            [site, "Authorization: Bearer a b"],
            [site, "Authorization: Bearer " + "x" * 300],
            ["X-Site-ID: a-1", bearer],
            ["X-Site-ID: A-1' OR 1=1", bearer],
        ):
            text = "GET /api/v1/hello HTTP/1.1\nHost: x\n" + "\n".join(lines) + "\n\n"
            assert await raw(srv, text) == 401, lines
        assert asked == [] and srv.watch.summary()["malformed"]["hour"] == 11
        text = f"GET /api/v1/hello HTTP/1.1\nHost: x\n{site}\n{bearer}\n\n"
        assert await raw(srv, text) == 200 and len(asked) == 1

    scenario(tmp_path, t)


def test_json_has_one_meaning(tmp_path):
    """CR-047."""

    async def t(srv, person):
        boss, s = person(), Site(srv)
        await boss.login("boss")
        i = rid()
        body = json.dumps(report(i))
        js = {"Content-Type": "application/json"}

        async def send(text, **headers):
            return (await s("POST", "reception", text.encode(), headers={**js, **headers}))[0]

        assert await send(body.replace("{", '{"id": "x", ', 1)) == 400
        assert await send(re.sub(r'"snr_db": [0-9.]+', '"snr_db": NaN', body)) == 400
        assert await send(re.sub(r'"snr_db": [0-9.]+', '"snr_db": Infinity', body)) == 400
        assert await send("[" * 100000) == 400 and await send("5") == 400
        assert await send(body, **{"Content-Type": "text/plain"}) == 415
        assert not srv.db.execute("SELECT 1 FROM receptions WHERE id=?", (i,)).fetchone()
        assert await send(body) == 200
        assert await send(body, **{"Content-Type": "application/json; charset=utf-8"}) == 200

    scenario(tmp_path, t)


def test_other_websites_change_nothing(tmp_path):
    """CR-055. Every address that changes something, also those before the login."""

    async def t(srv, person):
        boss = person()
        await boss.login("boss")
        n = 0
        for r in srv.routes:
            path = r.resource.canonical if r.resource else ""
            if r.method != "POST" or path.startswith("/api/v1/"):
                continue
            n += 1
            url = path.replace("{id}", "1").replace("{action}", "verify").replace("{site}", "A-1")
            for h in (
                {"X-RINO": ""},
                {"Sec-Fetch-Site": "cross-site"},
                {"Sec-Fetch-Site": "same-site"},
                {"Origin": "https://evil.example"},
                {"Origin": "null"},
            ):
                got = await boss(url, {}, **h)
                assert got[0] == 403 and got[1] == "cross-site request", (url, h, got)
        assert n > 25
        assert (await boss("/api/active", {}, Origin=srv.base))[0] == 200

    scenario(tmp_path, t)


def test_every_address_of_receivers_needs_its_own_token(tmp_path):
    """CR-061. Allowed and refused, for each address of the API for receivers."""

    async def t(srv, person):
        a, boss = Site(srv), person()
        await boss.login("boss")
        store.add_receiver(srv.db, "B-1", "t", (1, 2))
        b = store.new_receiver_token(srv.db, "B-1", "t")
        seen = set()
        for r in srv.routes:
            path = r.resource.canonical if r.resource else ""
            if not path.startswith("/api/v1/") or r.method == "HEAD":
                continue
            if path == "/api/v1/enroll":
                continue
            seen.add(path)
            url = srv.base + path.replace("{id}", rid()).replace("{kind}", "iq")
            for h in (
                {},
                {"Cookie": boss.cookie},
                {"X-Site-ID": "A-1", "Authorization": "Bearer wrong"},
                {"X-Site-ID": "A-1", "Authorization": "Bearer " + b},
            ):
                async with srv.http.request(r.method, url, headers=h, json={}) as x:
                    assert x.status == 401, (path, h)
            good = {"X-Site-ID": "A-1", "Authorization": "Bearer " + a.token}
            async with srv.http.request(r.method, url, headers=good, json={}) as x:
                assert x.status not in (401, 403), path
            srv.watch.buckets.clear()
        assert len(seen) == 8
        # And a receiver's token opens no page.
        for path in ("/api/state", "/api/admin", "/api/history"):
            async with srv.http.get(srv.base + path, headers=good) as x:
                assert x.status == 401

    scenario(tmp_path, t)


# ---- S5: invitations ----


def test_only_invited_receivers_may_ask(tmp_path):
    """CR-045."""

    async def t(srv, person):
        boss, x = person(), person()
        srv.cfg.join = "invited"
        await boss.login("boss")
        r = await x("/api/v1/enroll", ask("N-1"))
        assert r[0] == 403 and enroll.waiting(srv.db) == []
        inv = (await boss("/api/admin/invite", {"site": "N-1"}))[1]
        assert inv["days"] == 7
        code = inv["line"].split("--invite ")[1]
        listed = (await boss("/api/admin"))[1]["invitations"]
        assert [v["site_id"] for v in listed] == ["N-1"] and code not in str(listed)
        assert code not in "\n".join(srv.db.iterdump())
        # For another site, or mistyped: refused.
        assert (await x("/api/v1/enroll", {**ask("N-2"), "invite": code}))[0] == 403
        assert (await x("/api/v1/enroll", {**ask("N-1"), "invite": "AAAA" + code[4:]}))[0] == 403
        # Strangers have filled the list. The invited one still gets in.
        srv.cfg.join = "open"
        srv.db.executemany(
            """INSERT INTO enrollments(created,site_id,name,lat,lon,token,version,sdrs,address)
            VALUES(?,?,'x',1,1,?,'','[]','x')""",
            [(time.time(), f"X-{i}", f"{i:064x}") for i in range(enroll.MOST_WAITING)],
        )
        assert (await x("/api/v1/enroll", ask("N-9", "9" * 64)))[0] == 429
        srv.cfg.join = "invited"
        assert (await x("/api/v1/enroll", {**ask("N-1"), "invite": code.lower()}))[0] == 202
        assert (await x("/api/v1/enroll", {**ask("N-1"), "invite": code}))[0] == 202  # lost answer
        assert (await x("/api/v1/enroll", {**ask("N-1", "cd" * 32), "invite": code}))[0] == 403
        w = [w for w in enroll.waiting(srv.db) if w["site_id"] == "N-1"]
        assert len(w) == 1 and w[0]["invited"]
        # One that has ended, by hand or by its time.
        two = (await boss("/api/admin/invite", {"site": "N-3", "days": 1}))[1]
        number = (await boss("/api/admin"))[1]["invitations"][0]["id"]
        assert (await boss("/api/admin/invite", {"action": "end", "id": number}))[0] == 200
        code = two["line"].split("--invite ")[1]
        assert (await x("/api/v1/enroll", {**ask("N-3", "ef" * 32), "invite": code}))[0] == 403
        code = (await boss("/api/admin/invite", {"site": "N-3"}))[1]["line"].split("--invite ")[1]
        srv.db.execute("UPDATE invitations SET expires=? WHERE used IS NULL", (time.time() - 1,))
        assert (await x("/api/v1/enroll", {**ask("N-3", "ef" * 32), "invite": code}))[0] == 403
        # A known receiver: only after a second question.
        assert (await boss("/api/admin/invite", {"site": "A-1"}))[1]["known"] is True
        assert (await boss("/api/admin/invite", {"site": "A-1", "again": True}))[0] == 200

    scenario(tmp_path, t)


def test_the_update_turns_open_joining_off(tmp_path):
    text = open(os.path.join(ROOT, "server/server.conf.example")).read()
    for line, mode, said in (
        ("join = yes", "invited", True),
        ("join = invited", "invited", False),
        ("join = open", "open", False),
        ("join = queue", "queue", False),
        ("join = no", "no", False),
        ("#join = no", "invited", False),
    ):
        p = tmp_path / "server.conf"
        p.write_text(text.replace("\njoin = queue\n", f"\n{line}\n"))
        c = config.load(str(p))
        assert c.join == mode and any("join = open" in w for w in c.warnings) == said


def test_the_server_compares_the_code_too(tmp_path):
    """CR-044."""

    async def t(srv, person):
        boss, x = person(), person()
        await boss.login("boss")
        srv.cfg.join = "open"
        await x("/api/v1/enroll", ask("A-1", HASH))
        invite(srv, "A-1")
        w = enroll.waiting(srv.db)[0]
        for wrong, status in (
            ({"compared": False}, 400),
            ({"compared": "yes"}, 400),
            ({"code": ""}, 400),
            ({"code": "AAAA-AAAA"}, 409),
            ({"replace": False}, 409),
        ):
            assert (await boss("/api/admin/enrollment", yes_to(w, **wrong)))[0] == status, wrong
        assert enroll.waiting(srv.db)
        assert (await boss("/api/admin/enrollment", yes_to(w)))[0] == 200

    scenario(tmp_path, t)


def test_an_invitation_reaches_the_settings(tmp_path):
    """The command rino-receiver writes it as root, and then goes on as the service's user."""
    from rino_receiver import wizard
    from rino_receiver.config import load

    p, good = tmp_path / "receiver.conf", "K7QF-2MXA-LQ4T-WBCD"
    text = open(os.path.join(ROOT, "receiver/receiver.conf.example")).read()
    text = text.replace("PASTE-TOKEN-HERE", "t" * 43).replace("latitude = 0.0", "latitude = 40.9")
    text = text.replace("longitude = 0.0", "longitude = -73.1")
    p.write_text(wizard.put(text, "sdr2", {"enabled": "no"}))
    p.chmod(0o640)
    assert wizard.main(["invite", str(p), "nonsense"]) == 1 and load(str(p)).invite == ""
    assert not wizard.main(["invite", str(p), good.lower()])
    assert load(str(p)).invite == good and p.stat().st_mode & 0o777 == 0o640
    # The command itself, with stand-ins for the programs that it starts.
    text = open(os.path.join(ROOT, "receiver/install.sh")).read()
    a = text.index("#!/bin/sh")
    script = text[a : text.index("\nEOF\n", a)].replace('"$(id -u)" = 0', "1 = 1")
    script = script.replace("/usr/bin/python3 -m rino_receiver.wizard", "echo ROOT")
    script = script.replace("exec runuser", "echo runuser")
    for args, code in (
        (["--join", "--invite", good], good),
        (["--invite", good, "--join"], good),
        (["--join", f"--invite={good}"], good),
        (["--join"], None),
    ):
        script_ = script.replace("[ 1 = 1 ] || exec", "true || exec")
        r = subprocess.run(["sh", "-c", script_, "x", *args], capture_output=True, text=True)
        assert ("ROOT invite /etc/rino/receiver.conf " + str(code) in r.stdout) == bool(code), r
        assert "runuser -u rino" in r.stdout


def test_answers_may_begin_with_a_dash():
    """One token in 64 does. The setup assistant took it for an option."""
    text = open(os.path.join(ROOT, "receiver/install.sh")).read()
    a = text.index("wizard ask --conf")
    call = text[a : text.index("||", a)]
    assert '--token="$TOKEN"' in call and '--name="$NAME"' in call and '--invite="$INVITE"' in call


def test_uninvited_clients_wait_apart(tmp_path):
    """3.1. They can knock, and nothing else."""

    async def t(srv, person):
        boss, x, s = person(), person(), Site(srv)
        await boss.login("boss")
        srv.cfg.join = "queue"
        for i, status in ((1, 202), (2, 202), (3, 429)):  # 2 for one address
            assert (await x("/api/v1/enroll", ask(f"N-{i}", f"{i}" * 64)))[0] == status, i
        assert (await x("/api/v1/enroll", ask("N-1", "1" * 64)))[0] == 202  # asks again
        w = (await boss("/api/admin"))[1]["waiting"]
        assert [(v["site_id"], v["invited"]) for v in w] == [("N-1", False), ("N-2", False)]
        # Its token opens nothing.
        h = {"X-Site-ID": "N-1", "Authorization": "Bearer " + "1" * 64}
        assert (await x("/api/v1/hello", **h))[0] == 401
        assert not srv.db.execute("SELECT 1 FROM receivers WHERE site_id='N-1'").fetchone()
        assert any("without an invitation" in a for a in srv.access_alerts(srv.db))
        # Refused: it does not come back by itself. Accepted: as always, with box and code.
        a = {"action": "refuse", "id": w[1]["id"]}
        assert (await boss("/api/admin/enrollment", a))[0] == 200
        assert (await boss("/api/admin/enrollment", yes_to(w[0], compared=False)))[0] == 400
        assert (await boss("/api/admin/enrollment", yes_to(w[0])))[0] == 200
        # A known site: the same answer to the client, but it needs an invitation, whatever the setting.
        for mode in ("queue", "open"):
            srv.cfg.join = mode
            r = await x("/api/v1/enroll", ask("A-1", "a" * 64))
            assert r[0] == 202 and "exists" not in str(r)
            w = [v for v in enroll.waiting(srv.db) if v["site_id"] == "A-1"][0]
            r = await boss("/api/admin/enrollment", yes_to(w))
            assert r[0] == 409 and "invitation" in r[1]["error"]
        assert (await s("GET", "hello"))[0] == 200  # the known one works on
        # It gets an invitation while it waits.
        inv = (await boss("/api/admin/invite", {"site": "A-1", "again": True}))[1]["line"]
        good = {**ask("A-1", "a" * 64), "invite": inv.split("--invite ")[1]}
        assert (await x("/api/v1/enroll", good))[0] == 202
        w = [v for v in enroll.waiting(srv.db) if v["site_id"] == "A-1"][0]
        assert w["invited"] and enroll.invitations(srv.db) == []
        assert (await x("/api/v1/enroll", {**good, "token_sha256": "b" * 64}))[0] in (202, 429)
        assert not [v for v in enroll.waiting(srv.db) if v["invited"] and v["id"] != w["id"]]

    scenario(tmp_path, t)


def test_the_uninvited_list_is_short_and_ends(tmp_path, monkeypatch):
    async def t(srv, person):
        db = srv.db
        body = lambda i: {**ask(f"Q-{i}"), "site_id": f"Q-{i}", "token": f"{i:064x}"}
        for i in range(enroll.QUEUE_WAITING):
            assert enroll.ask(db, body(i), f"10.0.0.{i}", None, True)
        with pytest.raises(accounts.Problem):
            enroll.ask(db, body(99), "10.0.0.99", None, True)
        n = db.execute(
            "INSERT INTO invitations(hash,site_id,created,created_by,expires) VALUES('h','Q-98',1,'t',9e9)"
        ).lastrowid
        assert enroll.ask(db, body(98), "10.0.0.98", n, True)  # invited ones always get in
        monkeypatch.setattr(enroll, "QUEUE_DAYS", 1)
        db.execute("UPDATE enrollments SET created=?", (time.time() - 2 * 86400,))
        assert [w["site_id"] for w in enroll.waiting(db)] == ["Q-98"]
        assert enroll.state(db, "Q-1", f"{1:064x}") == "unknown"  # and it asks again by itself
        assert enroll.ask(db, body(1), "10.0.0.1", None, True)

    scenario(tmp_path, t)


def test_only_new_installations_begin_with_the_list(tmp_path):
    text = open(os.path.join(ROOT, "server/server.conf.example")).read()
    p = tmp_path / "server.conf"
    p.write_text(text)
    assert config.load(str(p)).join == "queue"
    p.write_text(text.replace("\njoin = queue\n", "\n"))  # a file from before 2.1
    assert config.load(str(p)).join == "invited"


# ---- S6: a code once in each login ----


def test_a_trusted_browser_needs_a_code_for_high_risk_changes(tmp_path):
    """CR-056. A browser that is trusted for 30 days logs in without a code."""

    async def t(srv, person):
        boss = person()
        await boss("/login", {"user": "boss", "password": "password-1234"})
        await boss("/login/mfa", {"code": boss.code(), "trust": True})
        assert boss.trusted
        assert (await boss("/api/admin/receiver", {"action": "revoke", "site": "X"}))[0] == 404
        await boss("/logout", {})
        r = await boss("/login", {"user": "boss", "password": "password-1234"})
        assert r[1] == {"next": "/map"}  # no code
        for path, body in (
            ("receiver", {"action": "revoke", "site": "A-1"}),
            ("user", {"action": "disable", "name": "guest"}),
            ("map-link", {"action": "new", "days": 1}),
            ("shared", {"action": "new"}),
            ("invite", {"site": "N-1"}),
            ("token", {"site": "A-1"}),
            ("enrollment", {"action": "accept", "id": 1}),
            ("settings", {"mfa": "admins"}),
            ("settings", {"logout_minutes": 5}),
            ("settings", {"join": "open"}),
            ("settings", {"restore": True}),
            ("device/A-1/settings", {}),
        ):
            r = await boss("/api/admin/" + path, body)
            assert r[0] == 403 and r[1]["verify"] and r[1]["app"], (path, r)
        # What is no risk goes on as before.
        assert (await boss("/api/admin/settings", {"circle_miles": 5}))[0] == 200
        # The password alone is not enough, also not because the browser is trusted.
        v = {"current": "password-1234"}
        assert (await boss("/api/account/verify", v))[0] == 200
        assert (await boss("/api/admin/token", {"site": "A-1"}))[0] == 403
        assert (await boss("/api/account/verify", {**v, "code": "000000"}))[0] == 403
        assert (await boss("/api/account/verify", {**v, "code": boss.code()}))[0] == 200
        # Once in this login. The rule of 15 minutes stays as it was, and there the password is enough.
        srv.db.execute("UPDATE sessions SET verified=0")
        r = await boss("/api/admin/map-link", {"action": "new", "days": 1})
        assert r[0] == 403 and r[1]["app"] is False
        assert (await boss("/api/account/verify", v))[0] == 200
        assert (await boss("/api/admin/map-link", {"action": "new", "days": 1}))[0] == 200

    scenario(tmp_path, t)


# ---- S7: shut out for good ----


def test_isolated_receivers_change_nothing(tmp_path):
    """CR-068."""

    async def t(srv, person):
        boss, s = person(), Site(srv)
        await boss.login("boss")
        i = rid()
        assert (await s.send(report(i)))[0] == 200
        assert (await boss("/api/admin/receiver", {"action": "isolate", "site": "A-1"}))[0] == 400
        a = {"action": "isolate", "site": "A-1", "reason": "stolen"}
        assert (await boss("/api/admin/receiver", a))[0] == 200
        before = "\n".join(srv.db.iterdump())
        for method, path, body in (
            ("POST", "heartbeat", b"{}"),
            ("POST", "reception", json.dumps(report(rid(n=2))).encode()),
            ("PUT", f"reception/{i}/iq", b"x"),
            ("PUT", f"reception/{i}/print", b"{}"),
            ("POST", "token", b"{}"),
        ):
            h = {"Content-Type": "application/json"}
            assert (await s(method, path, body, headers=h))[0] == 401, path
        assert "\n".join(srv.db.iterdump()) == before
        assert any("isolated" in x for x in (await srv.health_data())["alerts"])
        assert '"isolated"' not in json.dumps((await boss("/api/state"))[1])
        a = {"action": "release", "site": "A-1"}
        assert (await boss("/api/admin/receiver", a))[0] == 200
        assert (await s.send(report(rid(n=2))))[0] == 200  # its token is still the same

    scenario(tmp_path, t)


def test_a_removed_receiver_cannot_come_back_with_its_token(tmp_path):
    """CR-046."""

    async def t(srv, person):
        x = person()
        srv.cfg.join = "open"
        token = store.hash_token(store.new_receiver_token(srv.db, "A-1", "t"))
        store.remove_receiver(srv.db, "A-1", "t")
        assert enroll.state(srv.db, "A-1", token) == "revoked"
        for site in ("A-1", "Z-1"):
            r = await x("/api/v1/enroll", ask(site, token))
            assert r[0] == 409 and r[1]["new_token"]

    scenario(tmp_path, t)


def test_restoring_a_backup_brings_nobody_back(tmp_path):
    """CR-046. What was shut out after the backup stays shut out."""
    old, new = str(tmp_path / "backup.db"), str(tmp_path / "now.db")
    db = store.connect(new)
    for site in ("A-1", "B-1", "C-1", "D-1"):
        store.add_receiver(db, site, "t", (1, 2))
    tokens = {s: store.new_receiver_token(db, s, "t") for s in ("A-1", "B-1", "C-1", "D-1")}
    key = maplink.new_link(db, "t")
    plain = accounts.new_access_password(db, "t", 30)
    for name in ("eve", "bob", "ann"):
        store.add_user(db, name, "x", "admin")
    db.commit()
    copy = sqlite3.connect(old)
    db.backup(copy)
    copy.close()
    store.revoke_receiver(db, "A-1", "t")
    store.remove_receiver(db, "B-1", "t")
    store.isolate_receiver(db, "C-1", "t", "x")
    maplink.end_link(db, "t")
    accounts.end_access_password(db, "t")
    db.execute("UPDATE users SET disabled=1 WHERE name='eve'")
    db.execute("DELETE FROM users WHERE name='bob'")
    db.commit()
    db.close()
    said = "\n".join(backup.keep_locked(new, old))
    db = store.connect(old)
    ok = {s: store.access(db, s, store.hash_token(t)) for s, t in tokens.items()}
    assert ok == {"A-1": "", "B-1": "", "C-1": "isolated", "D-1": "ok"}
    assert maplink.present_link(db) is None and accounts.access_password(db) is None
    users = {r["name"]: r["disabled"] for r in db.execute("SELECT * FROM users")}
    assert users == {"eve": 1, "bob": 0, "ann": 0} and "CHECK: the user bob" in said
    assert store.verify_log(db)[1] is None and key and plain
    assert backup.keep_locked(str(tmp_path / "none"), old)[0].startswith("There is no present")


# ---- S9: the map link ----


def test_a_map_link_ends_and_can_hide_names(tmp_path):
    """CR-059."""

    async def t(srv, person):
        boss, v, late = person(), person(), person()
        await boss.login("boss")
        new = lambda **b: boss("/api/admin/map-link", {"action": "new", **b})
        for bad in ({}, {"days": -1}, {"days": "x"}, {"days": True}, {"days": 1, "names": "no"}):
            assert (await new(**bad))[0] == 400, bad
        key = (await new(days=2, names=False))[1]["key"]
        assert (await v("/login/map", {"key": key}))[0] == 200
        text = json.dumps((await v("/api/state"))[1])
        assert "Site 1" in text and "A-1" not in text and "Hill" not in text
        ends = srv.db.execute("SELECT expires FROM sessions WHERE user LIKE 'viewer%'").fetchone()
        assert abs(ends[0] - time.time() - 2 * 86400) < 60
        srv.db.execute("UPDATE map_links SET expires=?", (time.time() - 1,))
        assert (await v("/api/state"))[0] == 401
        assert (await late("/login/map", {"key": key}))[0] == 401
        assert maplink.map_ended(srv.db)
        # One without an end goes on working, with a reminder.
        key = (await new(days=0, names=True))[1]["key"]
        assert (await v("/login/map", {"key": key}))[0] == 200
        assert "A-1" in json.dumps((await v("/api/state"))[1])
        assert any("no end date" in a for a in (await srv.health_data())["alerts"])

    scenario(tmp_path, t)


# ---- S10: fingerprints ----


def test_every_fingerprint_is_kept(tmp_path):
    """CR-053."""

    async def t(srv, person):
        boss, s, i = person(), Site(srv), rid()
        await boss.login("boss")
        await s.send(report(i, guid=G1))

        async def put(offset, v=1):
            b = {"guid": G1, "print": {"v": v, "offset_hz": offset}}
            h = {"Content-Type": "application/json"}
            return (await s("PUT", f"reception/{i}/print", json.dumps(b).encode(), headers=h))[0]

        # One from before 3.0 has no history yet.
        srv.db.execute(
            "UPDATE receptions SET print=?, print_at=5 WHERE id=?",
            ('{"v":1,"offset_hz":10.0,"lines":[]}', i),
        )
        from rino_server.analysis import add_members

        n = srv.db.execute(
            "INSERT INTO transmitters(code,created,created_by) VALUES('T-1',1,'t')"
        ).lastrowid
        add_members(srv.db, "t", n, [i])
        look = lambda: boss("/api/analysis")
        assert await put(20, 2) == 200 and await put(20, 2) == 200  # the same twice is one
        r = (await boss(f"/api/analysis/prints/{i}"))[1]["prints"]
        assert [(p["n"], p["v"], p["used"]) for p in r] == [(2, 2, 1), (1, 1, 0)]
        row = [x for x in (await look())[1]["recordings"] if x["id"] == i][0]
        assert row["outdated"] and row["versions"] == 2 and row["print"]["offset_hz"] == 20
        use = lambda n: boss("/api/analysis/prints", {"id": i, "n": n})
        assert (await use(1))[0] == 200 and (await use(9))[0] == 404 and (await use(3))[0] == 409
        row = [x for x in (await look())[1]["recordings"] if x["id"] == i][0]
        assert row["print"]["offset_hz"] == 10 and row["versions"] == 3

    scenario(tmp_path, t)


# ---- S11: limits ----


def test_wrong_tokens_do_not_hold_up_receivers(tmp_path):
    """CR-040, 048. The healthy receiver comes from the same address as the flood."""

    async def t(srv, person):
        s = Site(srv)
        assert (await s("GET", "hello"))[0] == 200
        looked = []
        real = srv.at_door

        async def door(work, *args):
            looked.append(args[0])
            return await real(work, *args)

        srv.at_door = door

        async def bad(n):
            h = {"X-Site-ID": f"X-{n % 40}", "Authorization": f"Bearer wrong{n}"}
            async with srv.http.get(srv.base + "/api/v1/hello", headers=h) as r:
                return r.status, r.headers.get("Retry-After")

        flood = asyncio.gather(*(bad(n) for n in range(1500)))
        times = []
        for _ in range(20):
            began = time.monotonic()
            assert (await s("GET", "hello"))[0] == 200
            times.append(time.monotonic() - began)
        got = await flood
        assert (429, "60") in got and len([a for a in looked if a != "A-1"]) < 1200
        assert max(times) < 2.5, times
        # One site ID with wrong tokens does not shut out others, and the good one stays good.
        assert (await s("GET", "hello"))[0] == 200

    scenario(tmp_path, t)


def test_one_receiver_cannot_take_everything(tmp_path):
    async def t(srv, person):
        s = Site(srv)
        codes = [(await s("GET", "hello"))[0] for _ in range(watch.SITE_BURST + 100)]
        assert codes[0] == 200 and 429 in codes
        srv.watch.buckets.clear()
        # Lines that are full are said to be full, at once.
        srv.at_the_door = 10**6
        assert (await s("GET", "hello"))[0] == 503
        srv.at_the_door, srv.reading = 0, 10**6
        assert (await s("GET", "hello"))[0] == 200  # pages do not hold up receivers
        async with srv.http.get(srv.base + "/api/state", headers={"Cookie": "rino=x"}) as r:
            assert r.status in (503, 401)
        srv.reading = 0

    scenario(tmp_path, t)


# ---- S12: counters and alerts ----


def test_counters_and_alerts(tmp_path):
    """CR-060, 069."""

    async def t(srv, person):
        boss, x = person(), person()
        await boss.login("boss")
        token = store.new_receiver_token(srv.db, "A-1", "t")
        store.revoke_receiver(srv.db, "A-1", "t")
        for _ in range(25):
            h = {"X-Site-ID": "A-1", "Authorization": "Bearer " + token}
            assert (await x("/api/v1/hello", **h))[0] == 401
        for _ in range(3):
            await x("/login", {"user": "boss", "password": "wrong-password"})
        d = await srv.health_data()
        assert d["security"]["revoked"]["hour"] == 25 and d["security"]["login_failed"]["day"] == 3
        assert any("A-1 goes on trying" in a for a in d["alerts"])
        assert any("25 requests with a token that was revoked" in a for a in d["alerts"])
        # They survive a restart, and hold nothing private.
        srv._write(srv.watch.store, srv.watch.take())
        w = watch.Watch()
        w.load(srv.db)
        assert w.summary()["revoked"]["hour"] == 25
        rows = [tuple(r) for r in srv.db.execute("SELECT * FROM security_counts")]
        assert all(isinstance(r[0], int) and r[1] in watch.KINDS for r in rows)
        # By email only if it is turned on, and once an hour.
        sent = []

        async def mail(to, subject, text):
            sent.append((to, subject, text))

        srv.mail, srv.cfg.mail_enabled = mail, True
        await srv.tell_alerts()
        await asyncio.sleep(0.05)
        assert sent == []
        srv.cfg.alert_email = True
        await srv.tell_alerts()
        await srv.tell_alerts()
        await asyncio.sleep(0.05)
        assert len(sent) == 1 and "revoked" in sent[0][2] and token not in str(sent)

    scenario(tmp_path, t)


# ---- S8: signed releases ----


def _function(name):
    """Returns check_release() as it stands in a script."""
    text = open(os.path.join(ROOT, name)).read()
    a = text.index("    check_release() {")
    return text[a : text.index("\n    }\n", a) + 7]


def test_signatures_are_checked_alike():
    a = {
        _function(n)
        for n in ("rino-update.sh", "install-client.sh", "install-mobile.sh", "install-server.sh")
    }
    assert len(a) == 1
    keys = [x for x in open(os.path.join(ROOT, "release-keys")) if x.startswith("rino-release")]
    for n in ("rino-update.sh", "install-client.sh", "install-mobile.sh", "install-server.sh"):
        inside = re.search(
            r'^RELEASE_KEYS="(.*?)"', open(os.path.join(ROOT, n)).read(), re.M | re.S
        )
        assert inside[1].split("\n") == ([k.strip() for k in keys] or [""])


def test_the_checksum_of_the_installer_is_right():
    import hashlib

    from rino_server.installer import INSTALLER_SHA256

    body = open(os.path.join(ROOT, "install-client.sh"), "rb").read()
    assert INSTALLER_SHA256 == hashlib.sha256(body).hexdigest(), "run python3 tools/manifest.py"


@pytest.mark.skipif(not shutil.which("ssh-keygen"), reason="needs ssh-keygen")
def test_only_what_was_signed_is_installed(tmp_path):
    """CR-057."""
    import hashlib

    key, other, d = tmp_path / "k", tmp_path / "o", tmp_path / "release"
    for k in (key, other):
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", k], check=True)
    pub = " ".join((tmp_path / "k.pub").read_text().split()[:2])

    def fresh(by=key, tag="v3.0.1"):
        shutil.rmtree(d, ignore_errors=True)
        (d / "server").mkdir(parents=True)
        for n in ("install-server.sh", "server/a.py"):
            (d / n).write_text(n)
        lines = [
            f"{hashlib.sha256(n.encode()).hexdigest()}  {n}\n"
            for n in ("install-server.sh", "server/a.py")
        ]
        (d / "MANIFEST").write_text(f"RINO {tag}\n" + "".join(lines))
        subprocess.run(
            ["ssh-keygen", "-q", "-Y", "sign", "-f", by, "-n", "rino-release", d / "MANIFEST"],
            check=True, capture_output=True,
        )  # fmt: skip

    def check(keys=f"rino-release {pub}", reason=""):
        script = (
            'fail() { echo "STOPPED: $*"; exit 1; }\nlogger() { :; }\n'
            + _function("rino-update.sh")
            .replace("/var/log/", f"{tmp_path}/")
            .replace("/etc/rino/", f"{tmp_path}/none/")
            + f'\nset -euo pipefail\nRELEASE_KEYS="{keys}" UNSIGNED="{reason}"\ncheck_release {d} v3.0.1\necho GOES ON\n'
        )
        r = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
        return "GOES ON" in r.stdout, r.stdout + r.stderr

    fresh()
    assert check()[0]
    assert "no release keys yet" in check(keys="")[1]
    spare = " ".join((tmp_path / "o.pub").read_text().split()[:2])
    fresh(by=other)
    assert not check()[0] and check(keys=f"rino-release {pub}\nrino-release {spare}")[0]
    fresh(tag="v3.0.0")
    assert "signature is for RINO v3.0.0" in check()[1]
    for spoil in (
        lambda: (d / "server/a.py").write_text("evil"),
        lambda: (d / "server/new.py").write_text("evil"),
        lambda: (d / "server/a.py").unlink(),
        lambda: (d / "MANIFEST.sig").unlink(),
        lambda: (d / "MANIFEST").write_text((d / "MANIFEST").read_text() + "\n"),
        lambda: os.symlink("/etc/passwd", d / "link"),
    ):
        fresh()
        spoil()
        ok, text = check()
        assert not ok and "NOT installed" in text, text
    ok, text = check(reason="lab test")
    assert ok and "WARNING" in text and "lab test" in (tmp_path / "rino-unsigned.log").read_text()
