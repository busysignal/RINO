"""Tests of version 2.2: the map link, files before the login, automatic logout, the list and its filter."""

import os
import asyncio, csv, dataclasses, glob, io, json, os, time

import pytest

from rino_server import about, accounts, config, db as store, maplink
from test_accounts import F0, scenario

DAY = 86400


def reception(srv, name, start, **more):
    """Adds a finished reception of the site A-1."""
    rec = dict(
        id=name, state="end", sdr="sdr1", frequency=F0, start=start, end=start + 4, duration=4,
        iq_rate=24000, ctcss_ok=1, ctcss_expected=162.2, ctcss_measured=162.2, snr_db=20,
        snr_max_db=25, snr_avg_db=20, rssi_dbfs=-40, offset_hz=0,
    )  # fmt: skip
    return store.save_reception(srv.db, "A-1", {**rec, **more}, 1.5)[1]


def test_map_link_shows_the_map_and_nothing_else(tmp_path):
    async def t(srv, person):
        boss, eve, anon = person(), person(), person()
        await boss.login("boss")
        assert (await anon("/login/map", {"key": ""}))[0] == 401  # there is no link yet
        key = (await boss("/api/admin/map-link", {"action": "new", "days": 0}))[1]["key"]
        assert key not in str([tuple(r) for r in srv.db.execute("SELECT * FROM map_links")])
        assert (await anon("/login/map", {"key": key + "x"}))[0] == 401
        assert (await eve("/login/map", {"key": key})) == (200, {"next": "/map"})
        # Its page is one of its own, which names nothing else.
        status, page = await eve("/map")
        assert status == 200 and "view.js" in page
        for word in ("/admin", "/devices", "/account", "app.js", "log"):
            assert word not in page.replace("login", ""), word
        reception(srv, "live", time.time() - 3, state="start", end=None)
        status, s = await eve("/api/state")
        (site,) = s["receivers"]
        assert site["lat"] == 40.81 and site["lon"] == -73.04  # and not 40.81234, -73.04321
        assert site["hears"][0]["frequency"] == F0
        assert set(site) == {"site_id", "name", "lat", "lon", "hears"}
        for private in ("secret note", "40.812", "private error", "boss", "162.2", "127.0"):
            assert private not in json.dumps(s), private
        # No audio, no IQ, no list, no other files, no other pages.
        for path in (
            "/api/history", "/api/reception/r/audio.wav", "/api/reception/r/iq", "/api/devices",
            f"/api/transmission/{srv.tx}/location", "/api/device/A-1", "/api/admin", "/api/account",
        ):  # fmt: skip
            assert (await eve(path))[0] == 403, path
        for path in ("/admin", "/devices", "/account", "/status", "/static/app.js", "/nothing"):
            assert (await eve(path)) == (302, "/"), path
        assert (await eve("/api/active", {}))[0] == 403
        # Changes reach an open map without saying what changed, and it closes with the link.
        async with srv.http.get(srv.base + "/api/stream", headers={"Cookie": eve.cookie}) as r:
            await r.content.readuntil(b"\n\n")
            await srv.publish_tx(srv.tx)
            assert await asyncio.wait_for(r.content.readuntil(b"\n\n"), 3) == (
                b"event: change\ndata: {}\n\n"
            )
            assert (await boss("/api/admin/map-link", {"action": "end"}))[0] == 200
            assert await asyncio.wait_for(r.content.read(), 3) == b""
        assert (await eve("/api/state"))[0] == 401 and (await eve("/map")) == (302, "/")
        assert (await anon("/login/map", {"key": key}))[0] == 401
        assert (await boss("/api/admin/map-link", {"action": "end"}))[0] == 409

    scenario(tmp_path, t)


def test_every_visitor_of_the_link_is_logged(tmp_path):
    async def t(srv, person):
        boss = person()
        await boss.login("boss")
        key = maplink.new_link(srv.db, "t")
        for address in ("198.51.100.7", "198.51.100.7", "203.0.113.9"):
            v = person()
            head = {"X-Forwarded-For": address}
            assert (await v("/login/map", {"key": key}, **head))[0] == 200
            assert (await v("/map", **head))[0] == 200
        a = (await boss("/api/admin"))[1]
        assert {x["address"] for x in a["map_visitors"]} == {"198.51.100.7", "203.0.113.9"}
        assert a["map_link"]["uses"] == 2 and key not in json.dumps(a)
        log = (await boss("/api/admin/audit?q=opened"))[1]
        assert {x["ip"] for x in log} == {"198.51.100.7", "203.0.113.9"}

    scenario(tmp_path, t)


def test_nothing_can_be_told_apart_before_the_login(tmp_path):
    async def t(srv, person):
        anon, guest = person(), person()
        await guest.login("guest")
        for path in (
            "/map", "/admin", "/devices", "/account", "/nothing", "/static/", "/static/app.js",
            "/static/admin.js", "/static/session.js", "/static/view.js", "/static/sheet.js",
            "/static/index.html",
            "/static/none.js", "/static/fonts/", "/static/leaflet/leaflet.js", "/static/../app.py",
        ):  # fmt: skip
            assert (await anon(path)) == (302, "/"), path
        for path in ("/api/state", "/api/devices.csv", "/api/nothing"):
            assert (await anon(path)) == (401, "please log in"), path
        for name in accounts.OPEN_FILES:
            assert (await anon("/static/" + name))[0] == 200 if "woff" not in name else True
        # What visitors do get names none of the pages.
        for path in ("/", "/static/login.js", "/static/common.js", "/static/style.css"):
            text = (await anon(path))[1]
            for word in ("/map", "/admin", "/devices", "/account", "/api/state", "app.js"):
                assert word not in text.replace("/login/map", ""), (path, word)
        assert (await guest("/static/app.js"))[0] == 200
        assert (await guest("/static/sheet.js"))[0] == 200
        assert (await guest("/static/none.js"))[0] == 404

    scenario(tmp_path, t)


def test_automatic_logout(tmp_path):
    async def t(srv, person):
        boss, guest, shared, viewer = person(), person(), person(), person()
        await boss.login("boss")
        await guest.login("guest")
        await shared("/login/shared", {"password": accounts.new_access_password(srv.db, "t", 30)})
        await viewer("/login/map", {"key": maplink.new_link(srv.db, "t")})
        assert (await guest("/api/active", {}))[1] == {"logout_minutes": 60}

        def age(minutes):
            srv.db.execute(
                "UPDATE sessions SET created=created-?, active=MAX(active-?,0)",
                (minutes * 60, minutes * 60),
            )

        age(59)
        assert (await guest("/api/state"))[0] == (await shared("/api/state"))[0] == 200
        # Loading data is not activity. Only what the user does is.
        assert (await boss("/api/active", {}))[0] == 200
        age(2)
        assert (await guest("/api/state"))[0] == (await shared("/api/state"))[0] == 401
        assert (await boss("/api/state"))[0] == (await viewer("/api/state"))[0] == 200
        # It can be changed, and turned off.
        srv.db.execute("UPDATE sessions SET verified=?", (time.time(),))
        for wrong in (-1, 1441, "60", None):
            assert (await boss("/api/admin/settings", {"logout_minutes": wrong}))[0] == 400
        assert (await boss("/api/admin/settings", {"logout_minutes": 0}))[0] == 200
        age(600)
        assert (await boss("/api/state"))[0] == 200
        await boss("/logout?idle=1", {})
        last = srv.db.execute("SELECT * FROM audit ORDER BY id DESC LIMIT 1").fetchone()
        assert last["action"] == "logged out" and "without activity" in last["detail"]

    scenario(tmp_path, t)


def test_offline_time_is_one_setting_for_everything(tmp_path):
    async def t(srv, person):
        boss, guest = person(), person()
        await boss.login("boss")
        await guest.login("guest")
        srv.db.execute("UPDATE receivers SET last_seen=?, online=1", (time.time() - 100,))
        assert (await guest("/api/state"))[1]["offline_s"] == 150
        assert (await boss("/status.json"))[1]["clients_online"] == 1
        assert not any("offline" in a for a in (await boss("/api/devices"))[1]["alerts"])
        assert (await guest("/api/admin/settings", {"offline_minutes": 1}))[0] == 403
        assert (await boss("/api/admin/settings", {"offline_minutes": 0.1}))[0] == 400
        assert (await boss("/api/admin/settings", {"offline_minutes": 1}))[0] == 200
        assert (await guest("/api/state"))[1]["offline_s"] == 60
        assert (await boss("/api/device/A-1"))[1]["offline_s"] == 60
        assert (await boss("/status.json"))[1]["clients_online"] == 0
        assert any("offline" in a for a in (await boss("/api/devices"))[1]["alerts"])
        # An offline site is not on the map of the link either.
        viewer = person()
        await viewer("/login/map", {"key": maplink.new_link(srv.db, "t")})
        assert (await viewer("/api/state"))[1]["receivers"] == []

    scenario(tmp_path, t)


def test_receivers_as_csv(tmp_path):
    async def t(srv, person):
        boss, sue = person(), person()
        store.add_user(srv.db, "sue", store.hash_password("password-1234"), "superuser")
        srv.db.execute(
            "UPDATE users SET mfa_secret=(SELECT mfa_secret FROM users WHERE name='boss')"
        )
        srv.db.execute("UPDATE receivers SET last_ip='192.0.2.44'")
        store.add_receiver(srv.db, "NEW-1", "t")
        await boss.login("boss")
        await sue.login("sue")
        rows = list(
            csv.DictReader(io.StringIO((await boss("/api/devices.csv"))[1].lstrip("\ufeff")))
        )
        assert [r["site ID"] for r in rows] == ["A-1", "NEW-1"]
        assert rows[0]["state"] == "online" and rows[1]["state"] == "never connected"
        assert rows[0]["latitude"] == "40.81234" and rows[0]["network address"] == "192.0.2.44"
        text = (await sue("/api/devices.csv"))[1]
        assert "Secret Hill" in text and "192.0.2.44" not in text and "network address" not in text
        assert (
            srv.db.execute(
                "SELECT COUNT(*) FROM audit WHERE action='report downloaded'"
            ).fetchone()[0]
            == 2
        )

    scenario(tmp_path, t)


def test_clearing_the_list_deletes_nothing(tmp_path):
    async def t(srv, person):
        boss, guest = person(), person()
        await boss.login("boss")
        await guest.login("guest")
        now = time.time()
        flagged, live = reception(srv, "f", now - 100), None
        srv.db.execute("UPDATE transmissions SET flagged=1 WHERE id=?", (flagged,))
        live = reception(srv, "l", now - 2, state="start", end=None, frequency=F0 + 100000)
        listed = lambda s: {x["id"] for x in s}
        everything = {srv.tx, flagged, live}
        assert listed((await guest("/api/history"))[1]) == everything
        url = "/api/admin/transmissions"
        assert (await guest(url, {"action": "clear"}))[0] == 403
        assert (await boss(url, {"action": "clear"}))[1]["count"] == 1
        for path in ("/api/history", "/api/state"):
            a = (await guest(path))[1]
            assert listed(a["transmissions"] if path == "/api/state" else a) == {flagged, live}
        assert (await boss(url, {"action": "clear", "flagged": True}))[1]["count"] == 1
        assert listed((await guest("/api/history"))[1]) == {live}
        assert srv.db.execute("SELECT COUNT(*) FROM receptions").fetchone()[0] == 3
        a = (await boss("/api/admin"))[1]
        assert (a["listed"], a["cleared"]) == (1, 2)
        assert (await boss(url, {"action": "restore"}))[1]["count"] == 2
        assert listed((await guest("/api/history"))[1]) == everything
        assert (await boss(url, {"action": "delete"}))[0] == 400

    scenario(tmp_path, t)


def test_filter_by_days_and_times(tmp_path):
    async def t(srv, person):
        guest = person()
        await guest.login("guest")
        srv.db.execute("DELETE FROM receptions")
        srv.db.execute("DELETE FROM transmissions")
        # 2026-10-31 and 2026-11-02 at 23:30 in New York: the clocks change in between.
        before, after = 1793503800, 1793680200
        ids = {
            "before": reception(srv, "a", before),
            "after": reception(srv, "b", after),
            "noon": reception(srv, "c", after - 11.5 * 3600),
        }

        async def got(query):
            status, a = await guest("/api/history?" + query)
            return (
                {k for k, v in ids.items() if v in {x["id"] for x in a}}
                if status == 200
                else status
            )

        zone = "&zone=America/New_York&offset=-300"
        assert await got("") == {"before", "after", "noon"}
        assert await got("minutes=1410-1410" + zone) == {"before", "after"}
        assert await got("minutes=1320-360" + zone) == {"before", "after"}  # across midnight
        assert await got("minutes=700-730" + zone) == {"noon"}
        assert await got(f"from={after - DAY}&to={after}") == {"noon"}
        assert await got("minutes=720-720&zone=Not/AZone&offset=-300") == {"noon"}
        for wrong in (
            "minutes=1",
            "minutes=0-1440",
            "minutes=a-b",
            "from=x",
            "minutes=1-2&offset=z",
        ):
            assert await got(wrong) == 400, wrong

    scenario(tmp_path, t)


def test_about_page_and_footer(tmp_path):
    async def t(srv, person):
        anon = person()
        status, text = await anon("/about")
        assert status == 200 and about.footer() in text and "<script" not in text
        for link in (
            about.REPOSITORY,
            "https://www.qrz.com/db/NY2H",
            "https://limarc.org",
            "https://scrc.io",
        ):
            assert f'href="{link}"' in text, link
        assert "Suffolk County Radio Club deployment" not in text  # nobody else's server says so
        for private in ("A-1", "Secret Hill", "40.8123", "441.6"):
            assert private not in text
        info = (await anon("/login/info"))[1]
        assert info["about"] == about.summary("")
        srv.cfg = dataclasses.replace(srv.cfg, club="St. John's Radio Club")
        assert "This is the St. John&#x27;s Radio Club deployment" in (await anon("/about"))[1]
        assert (
            "This is the St. John's Radio Club deployment"
            in (await anon("/login/info"))[1]["about"]
        )

    scenario(tmp_path, t)
    for name in glob.glob(os.path.join(accounts.STATIC, "*.html")):
        with open(name) as fh:
            assert about.footer() in fh.read(), name
    for wrong in ("<b>", "a\nb", "x" * 61, " a", "A & B"):
        with pytest.raises(ValueError):
            config.club_name(wrong)


def test_the_phone_layout_has_the_same_sizes_in_both_files():
    """The script moves the panel, and the style sheet draws it: they must agree on what a phone is."""
    import re

    static = os.path.join(os.path.dirname(accounts.__file__), "static")
    with open(os.path.join(static, "sheet.js")) as fh:
        sizes = re.findall(r'matchMedia\("(.*?)"\)', fh.read())
    with open(os.path.join(static, "style.css")) as fh:
        rules = re.findall(r"@media ([^{]*?)\s*{", fh.read())
    rules = [re.sub(r"\s+", " ", x) for x in rules]
    assert len(sizes) == 2 and all(x in rules for x in sizes)
    assert ", ".join(sizes) in rules


def test_every_page_with_a_login_has_the_menu_for_phones():
    """session.js opens the menu, so each page that loads it needs the button and the list."""
    static = os.path.join(os.path.dirname(accounts.__file__), "static")
    for name in ("index", "devices", "admin", "account", "analysis"):
        with open(os.path.join(static, name + ".html")) as fh:
            page = fh.read()
        assert page.index('id="menu"') < page.index('<nav id="nav"') < page.index('id="logout"')
        assert "viewport-fit=cover" in page and "/static/session.js" in page
