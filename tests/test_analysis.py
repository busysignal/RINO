"""Tests of version 2.6: marks, key-ups, fingerprints, matching, export, results, archive, trusted browsers."""

import asyncio
import io
import json
import os
import subprocess
import sys
import tarfile
import time

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "receiver"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "server"))
from rino_receiver import analysis as client_analysis, fingerprint
from rino_receiver.sources import RADIOS, synth_radio
from rino_receiver.uplink import Meter, Uplink
from rino_server import accounts, checks, match
from test_accounts import SECRET, scenario
from test_receiver_hardening import conf
from test_server_hardening import F0, Site, one, report, rid

FS = 240000


def guid(n):
    """Makes a GUID from a number."""
    return f"{n:08x}-0000-4000-8000-000000000000"


def key_up(radio, snr=25, seed=0):
    """Two seconds around the key-up of a pretend transmitter."""
    n, rng = 2 * FS, np.random.default_rng(seed)
    noise = rng.standard_normal(2 * n).astype(np.float32).view(np.complex64) * 0.01 / 2**0.5
    level = np.sqrt(0.01**2 * 18000 / FS * 10 ** (snr / 10))
    return noise + synth_radio(radio, n, FS, 0, -FS // 2, 162.2, F0, level)


def print_of(k, error_ppm=0.0, seed=0):
    """A fingerprint such as a client would measure, without computing it from a signal."""
    r, rng = RADIOS[k], np.random.default_rng(seed)
    t = np.arange(100) + 0.5
    curve = r["swing"] * np.exp(-t / r["calm"]) * np.cos(2 * np.pi * r["turns"] * t / 1000)
    return {
        "v": 1,
        "seconds": 5,
        "offset_hz": round((r["ppm"] + error_ppm + rng.normal(0, 0.05)) * F0 / 1e6, 1),
        "drift_hz": 1.0,
        "noise": 0.1,
        "voice_dev_hz": 2000,
        "tone_hz": round(162.2 + r["tone"] + rng.normal(0, 0.002), 4),
        "tone_error_hz": 0.002,
        "tone_dev_hz": round(r["dev"] * (1 + rng.normal(0, 0.005)), 1),
        "lines": [list(r["whine"])] if r["whine"][0] else [],
        "keyup": {
            "snr_db": 20.0,
            "rise_ms": r["rise"],
            "peak_hz": int(r["swing"]),
            "settle_ms": 20,
            "curve": [int(c + rng.normal(0, 30)) for c in curve],
        },
    }


async def heard(sites, k, n, ago=1000, prints=True):
    """One transmission of the pretend transmitter k, heard by some sites.

    Returns the IDs of its recordings. The SDRs of the sites are off by 0.5 ppm times their number.
    """
    ids, now = [], time.time()
    for i, s in enumerate(sites):
        r = report(
            rid(s.name, n),
            guid=guid(1000 * n + i),
            start=now - ago,
            end=now - ago + 5,
            duration=5.0,
        )
        assert (await s.send(r))[0] == 200
        if prints:
            body = {"guid": r["guid"], "print": print_of(k, 0.5 * i, 10 * n + i)}
            assert (await s("PUT", f"reception/{r['id']}/print", json=body))[0] == 200
        ids.append(r["id"])
    return ids


async def three(srv):
    """Three sites that are online."""
    sites = [Site(srv), Site(srv, "B-1", (40.9, -73.1)), Site(srv, "C-1", (40.85, -73.0))]
    for s in sites:
        await s.beat()
    return sites


# ---- the measurement ----


def test_key_up_is_measured_and_repeats():
    a = fingerprint.keyup(key_up(RADIOS[0]), FS, 162.2)
    b = fingerprint.keyup(key_up(RADIOS[0], seed=1), FS, 162.2)
    c = fingerprint.keyup(key_up(RADIOS[1]), FS, 162.2)
    assert 1 <= a["rise_ms"] <= 2.6 and a["peak_hz"] > 2500 and 15 <= a["settle_ms"] <= 27
    assert c["peak_hz"] < -1800
    off = lambda x, y: np.sqrt(np.mean((np.array(x["curve"]) - y["curve"]) ** 2))
    assert off(a, b) < 60 < 300 < off(a, c)
    # Noise, and a signal that was there before, have no beginning that can be measured.
    assert fingerprint.keyup(key_up(RADIOS[0], snr=-30), FS, 162.2) is None
    whole = synth_radio(RADIOS[0], 2 * FS, FS, 0, FS, 162.2, F0, 0.1)
    assert fingerprint.keyup(whole, FS, 162.2) is None
    checks.fingerprint({"v": 1, "keyup": json.loads(json.dumps(a))})


def test_the_receiver_records_the_key_up_and_makes_the_fingerprint(tmp_path):
    from rino_receiver.dsp import noise_density
    from rino_receiver.monitor import BLOCK_S, ChannelMonitor

    cfg = conf(tmp_path)
    sdr, out, n = cfg.sdrs[0], [], int(FS * BLOCK_S)
    mon = ChannelMonitor(cfg, sdr, F0, 162.2, n, out.append, lambda: None)
    rng, t0 = np.random.default_rng(3), 1.8e9
    level = np.sqrt(0.01**2 * mon.chan.noise_bw / FS * 10**2.5)
    for i in range(140):
        x = rng.standard_normal(2 * n).astype(np.float32).view(np.complex64) * 0.01 / 2**0.5
        if 20 <= i < 120:
            x = x + synth_radio(
                RADIOS[0], n, FS, F0 - sdr.center_hz, (i - 20) * n - 3000, 162.2, F0, level
            )
        mon.process(x, t0 + (i + 1) * BLOCK_S, noise_density(x, FS))
    end = out[-1]
    k = end["keyup"]
    base = str(tmp_path / "recordings" / end["id"])
    assert (
        k["rate"] == FS
        and k["samples"] == 39 * n
        and os.path.getsize(base + ".keyup") == 2 * k["samples"]
    )
    assert checks.keyup(k) == k and "keyup" not in out[0]
    assert json.load(open(base + ".sigmf-meta"))["global"]["rino:keyup"] == k
    # The program of its own makes the fingerprint, and takes the job out of the queue.
    a = client_analysis.Analyst(cfg.rec_dir + "/recordings", lambda: False, lambda: None)
    a.work()
    p = json.load(open(base + ".print"))
    assert a.made == 1 and not os.path.exists(base + ".analyze") and p["guid"] == end["guid"]
    found = checks.fingerprint(p["print"])
    assert abs(found["offset_hz"] - RADIOS[0]["ppm"] * F0 / 1e6) < 15
    assert abs(found["tone_hz"] - 162.22) < 0.02 and found["keyup"]["peak_hz"] > 2000


def test_analysis_waits_for_the_radio(tmp_path, monkeypatch):
    """While a signal is on the air, nothing is computed. A job that fails does not come back."""
    folder = tmp_path / "recordings"
    folder.mkdir()
    (folder / "x.analyze").write_text("{}")
    busy = [True]
    a = client_analysis.Analyst(str(folder), lambda: busy[0], lambda: None)
    a.start()
    time.sleep(1.5)
    assert (folder / "x.analyze").exists()
    busy[0] = False
    for _ in range(100):
        time.sleep(0.1)
        if not (folder / "x.analyze").exists():
            break
    assert (
        not (folder / "x.analyze").exists() and not (folder / "x.print").exists() and a.made == 0
    )
    monkeypatch.setattr(client_analysis, "temperature", lambda: 80)
    assert "hot" in a.waits()
    a.stop()


def test_daily_limit_of_a_cellular_site(tmp_path):
    cfg = conf(tmp_path)
    cfg.cellular, cfg.daily_limit_gb = True, 5e-6  # 5,000 bytes
    u = Uplink(cfg, lambda: [])
    assert not u.over_limit(4000)
    u.meter.add(4000)
    assert u.over_limit(4000) and Meter(cfg.rec_dir).today() == 4000  # also after a restart
    u.meter.day = "2020-01-01"
    assert not u.over_limit(4000)
    u.meter.add(9000)
    cfg.daily_limit_gb = 0
    assert not u.over_limit(10**12)
    cfg.daily_limit_gb, cfg.cellular = 5e-6, False
    assert not u.over_limit(10**12) and u.health()["upload_limit"] == 0


# ---- the server ----


def test_key_up_arrives_and_iq_can_stay_at_the_site(tmp_path):
    async def t(srv, person):
        a = Site(srv)
        await a.beat()
        k = {"rate": FS, "samples": 468000, "before_s": 0.45, "scale": 0.1}
        r = report(rid(), guid=guid(1), keyup=k)
        status, text = await a.send({**r, "iq_held": True})
        assert status == 200 and json.loads(text)["keyup"] == "wanted"
        body = bytes(936000)  # as large as a real one
        import hashlib

        head = {"X-SHA256": hashlib.sha256(body).hexdigest()}
        put = lambda b: a("PUT", f"reception/{r['id']}/keyup", b, headers=head)
        assert (await put(bytes(900)))[0] == 400
        assert (await put(body))[0] == 200 and (await put(body))[0] == 200
        row = one(srv, "SELECT * FROM receptions WHERE id=?", r["id"])
        assert (row["iq_state"], row["keyup_state"], row["keyup_bytes"]) == (
            "held",
            "stored",
            936000,
        )
        # Later the whole recording can still come.
        assert (await a.iq(r["id"], bytes(1000)))[0] == 200
        assert one(srv, "SELECT iq_state FROM receptions WHERE id=?", r["id"])[0] == "stored"
        boss = person()
        await boss.login("boss")
        got = await boss.raw(f"/api/analysis/recording/{r['id']}")
        names = tarfile.open(fileobj=io.BytesIO(got)).getnames()
        assert [n.split("/")[1].removeprefix(r["id"]) for n in names] == [
            ".sigmf-data",
            "-keyup.sigmf-data",
            "-keyup.sigmf-meta",
        ]

    scenario(tmp_path, t)


def test_fingerprints_are_checked(tmp_path):
    async def t(srv, person):
        a = Site(srv)
        await a.beat()
        r = report(rid(), guid=guid(1))
        await a.send(r)
        url, good = f"reception/{r['id']}/print", print_of(0)
        for g, p, want in (
            (guid(2), good, 409),
            (guid(1), {**good, "tone_hz": "x"}, 400),
            (guid(1), {**good, "lines": [[1]]}, 400),
            (guid(1), {**good, "keyup": {"curve": [1]}}, 400),
            (guid(1), None, 400),
            (guid(1), {**good, "secret": 1}, 200),
        ):
            assert (await a("PUT", url, json={"guid": g, "print": p}))[0] == want
        assert "secret" not in one(srv, "SELECT print FROM receptions WHERE id=?", r["id"])[0]
        assert (
            await a(
                "PUT", "reception/" + rid(n=7) + "/print", json={"guid": guid(1), "print": good}
            )
        )[0] == 404

    scenario(tmp_path, t)


def test_matching_from_suggestion_to_transmitter(tmp_path):
    async def t(srv, person):
        sites, boss = await three(srv), person()
        await boss.login("boss")
        a = [await heard(sites, 0, n, 9000 - 100 * n) for n in range(1, 5)]
        b = [await heard(sites, 1, n, 9000 - 100 * n) for n in range(5, 8)]
        g = (await boss("/api/analysis/groups"))[1]
        # The errors of the SDRs were 0, 0.5 and 1 ppm: only the differences can be known.
        e = {k: v["ppm"] for k, v in g["sdrs"].items()}
        assert abs(e["B-1/sdr1"] - e["A-1/sdr1"] - 0.5) < 0.1
        assert abs(e["C-1/sdr1"] - e["A-1/sdr1"] - 1.0) < 0.1
        sets = [sorted(i for x in y["transmissions"] for i in x["ids"]) for y in g["groups"]]
        assert sorted(sets) == sorted([sorted(sum(a, [])), sorted(sum(b, []))])
        # Nothing is put together before somebody says so.
        assert one(srv, "SELECT COUNT(*) FROM members")[0] == 0
        post = lambda **kw: boss("/api/analysis/transmitter", kw)
        code = (await post(action="create", ids=a[0]))[1]["code"]
        # One transmission, heard by three sites, is not enough for a name.
        assert (await post(action="describe", code=code, name="K2XYZ"))[0] == 400
        g = (await boss("/api/analysis/groups"))[1]["groups"]
        ours = next(x for x in g if x["transmitter"] == code)
        assert len(ours["transmissions"]) == 3 and ours["score"] > 0.8
        assert (await post(action="add", code=code, ids=a[1] + a[2]))[0] == 200
        assert (await post(action="describe", code=code, name="K2XYZ"))[0] == 200
        # "No" is remembered.
        assert (await post(action="separate", code=code, ids=a[3]))[0] == 200
        g = (await boss("/api/analysis/groups"))[1]["groups"]
        assert all(x["transmitter"] != code for x in g)
        # A transmitter with a mark of interference that is heard again is a notice on the page.
        await boss("/api/analysis/mark", {"ids": [a[0][0]], "mark": "interference"})
        new = await heard(sites, 0, 20, 100)
        n = (await boss("/api/analysis/groups"))[1]["notices"]
        assert [x["ids"] for x in n] and set(n[0]["ids"]) == set(new) and n[0]["name"] == "K2XYZ"
        # Merge, take out, and an empty transmitter ends.
        other = (await post(action="create", ids=b[0]))[1]["code"]
        assert (await post(action="merge", code=other, into=code))[0] == 200
        assert (await post(action="remove", ids=b[0]))[0] == 200
        listed = (await boss("/api/analysis"))[1]["transmitters"]
        assert [(x["code"], x["transmissions"]) for x in listed] == [(code, 3)]
        assert (await post(action="add", code=other, ids=b[0]))[0] == 400

    scenario(tmp_path, t)


def test_marks_only_these_and_nobody_else_sees_them(tmp_path):
    async def t(srv, person):
        sites, boss, guest = await three(srv), person(), person()
        await boss.login("boss")
        await guest.login("guest")
        ids = await heard(sites, 0, 1)
        old = report(rid(n=50))  # from before 2.5: no GUID
        await sites[0].send(old)
        r = (await boss("/api/analysis/mark", {"ids": ids[:2], "mark": "ok"}))[1]
        assert r["count"] == 2
        await boss("/api/analysis/mark", {"ids": ids[2:], "test_radio": " Radio A "})
        listed = (await boss("/api/analysis"))[1]
        assert old["id"] not in [x["id"] for x in listed["recordings"]] and listed["count"] == 3
        got = {x["id"]: (x["mark"], x["test_radio"]) for x in listed["recordings"]}
        assert got == {ids[0]: ("ok", ""), ids[1]: ("ok", ""), ids[2]: ("", "Radio A")}
        # The flag on the map is something else.
        assert (
            one(srv, "SELECT COUNT(*) FROM transmissions WHERE flagged=1 AND id<>?", srv.tx)[0]
            == 0
        )
        assert (await boss("/api/analysis?mark=test"))[1]["count"] == 1
        for bad in (
            {"ids": ids, "mark": "x"},
            {"ids": [], "mark": "ok"},
            {"ids": ["no"], "mark": "ok"},
        ):
            assert (await boss("/api/analysis/mark", bad))[0] == 400
        assert (await boss("/api/analysis?from=x"))[0] == 400
        log = [
            x[0]
            for x in srv.db.execute("SELECT detail FROM audit WHERE action='recording marked'")
        ]
        assert log == ["Known OK", "Known OK"]
        # Everybody else sees nothing of it, not even the page's name.
        s = str((await guest("/api/state"))[1]) + str((await guest("/api/history"))[1])
        for word in (
            "guid",
            "test_radio",
            "'archived'",
            "'print'",
            "keyup",
            "analysis",
            "Radio A",
            guid(1000),
        ):
            assert word not in s, word
        for path in (
            "/analysis",
            "/static/analysis.js",
            "/static/analysis.html",
            "/api/analysis/groups",
        ):
            assert (await guest(path))[0] == 404
        assert "/analysis" in str((await boss("/api/state"))[1]["pages"])

    scenario(tmp_path, t)


def test_export_and_results_go_round(tmp_path):
    async def t(srv, person):
        import hashlib

        sites, boss = await three(srv), person()
        await boss.login("boss")
        a, b = await heard(sites, 0, 1), await heard(sites, 0, 2, 900)
        body = bytes(range(250)) * 4
        assert (await sites[0].iq(a[0], body))[0] == 200
        about = {"core:datatype": "ci16_le", "core:sample_rate": 24000}
        about["core:geolocation"] = {"coordinates": [-73.04321, 40.81234]}
        meta = json.dumps({"global": about, "captures": [], "annotations": []})
        assert (await sites[0]("PUT", f"reception/{a[0]}/meta", meta.encode()))[0] == 200
        x = (
            await boss("/api/analysis/export", {"iq": "ticked", "iq_ids": [a[0]], "part_mb": 30})
        )[1]
        assert (x["recordings"], x["with_iq"], len(x["files"])) == (6, 1, 1)
        raw = await boss.raw(x["files"][0]["url"])
        for secret in (b"40.81234", b"-73.04321", b"boss", sites[0].token.encode(), b"127.0.0.1"):
            assert secret not in raw
        tar = tarfile.open(fileobj=io.BytesIO(raw))
        m = json.load(tar.extractfile("rino-export/manifest.json"))
        rec = {r["id"]: r for r in m["recordings"]}
        f = rec[a[0]]["files"][0]
        assert tar.extractfile("rino-export/" + f["name"]).read() == body
        assert f["sha256"] == hashlib.sha256(body).hexdigest()
        # The other way: groups from elsewhere, each accepted or rejected by a person.
        groups = [
            {
                "name": "One",
                "members": [rec[i]["guid"] for i in a + b],
                "score": 0.9,
                "why": "fits",
            },
            {"name": "Two", "members": [guid(99)]},
        ]
        good = {"format": "rino-results", "version": 1, "name": "Test", "groups": groups}
        for bad in (
            {},
            {**good, "version": 9},
            {**good, "groups": []},
            {**good, "groups": [{"members": ["x"]}]},
        ):
            assert (await boss("/api/analysis/import", bad))[0] == 400
        n = (await boss("/api/analysis/import", good))[1]["id"]
        assert one(srv, "SELECT COUNT(*) FROM members")[0] == 0
        r = (await boss("/api/analysis/decide", {"id": n, "group": "all", "action": "accept"}))[1]
        assert r["count"] == 1 and "Two" in r["problems"][0]
        assert one(srv, "SELECT COUNT(*) FROM members")[0] == 6
        assert (await boss("/api/analysis/decide", {"id": n, "group": 1, "action": "reject"}))[
            0
        ] == 200
        assert (await boss("/api/analysis/decide", {"id": n, "group": "all", "action": "undo"}))[
            0
        ] == 200
        assert one(srv, "SELECT COUNT(*) FROM members")[0] == 0
        assert one(srv, "SELECT COUNT(*) FROM transmitters")[0] == 0
        # Nobody else can fetch this export, and it does not stay for long.
        srv.exports[x["key"]]["user"] = "somebody"
        assert (await boss(x["files"][0]["url"]))[0] == 404

    scenario(tmp_path, t)


def test_interference_goes_last_and_knowledge_stays(tmp_path):
    async def t(srv, person):
        a = Site(srv)
        await a.beat()
        st, body, now = srv.storage, b"\1" * 1000, time.time()
        st.budget, st.site_budget, st.archive_budget, st.min_free = 3000, 3000, 2000, 0
        ids = [rid(n=k) for k in range(1, 8)]

        async def send(k):
            r = report(ids[k], guid=guid(k + 1), start=now - 900 + 20 * k, end=now - 896 + 20 * k)
            assert (await a.send(r))[0] == 200 and (await a.iq(ids[k], body))[0] == 200

        state = lambda: "".join(
            "-"
            if r["iq_state"] == "deleted"
            else "a"
            if r["archived"]
            else "I"
            if r["mark"]
            else "s"
            for r in srv.db.execute(
                "SELECT * FROM receptions WHERE guid IS NOT NULL ORDER BY start"
            )
        )
        for k in range(3):
            await send(k)
        srv.db.execute("UPDATE receptions SET mark='interference' WHERE id=?", (ids[0],))
        await send(3)
        assert state() == "Iass"  # the oldest one without the mark went
        await send(4)
        await send(5)
        assert state() == "I-aas" + "s"
        # Only marked ones are left: then the oldest of them goes to the archive, and nothing is refused.
        srv.db.execute("UPDATE receptions SET mark='interference' WHERE iq_state='stored'")
        await send(6)
        assert st.usage(srv.db)[0] == {"A-1": 3000} and st.counts["refused"] == 0
        # After a week the archive is emptied. GUIDs and fingerprints stay, however old they are.
        srv.db.execute("UPDATE receptions SET archived=archived-8*86400")
        srv.db.execute("UPDATE receptions SET received=received-900*86400")
        st.remove_files(st.expire(srv.db, time.time()))
        assert (
            "a" not in state()
            and one(srv, "SELECT COUNT(*) FROM receptions WHERE guid IS NOT NULL")[0] == 7
        )
        files = sum(f.endswith(".sigmf-data") for _, _, fs in os.walk(st.dir) for f in fs)
        assert files == 3

    scenario(tmp_path, t)


# ---- trusted browsers ----


def test_no_code_for_30_days_in_a_trusted_browser(tmp_path):
    async def t(srv, person):
        me, other = person(), person()
        word = {"user": "boss", "password": "password-" + "1234"}
        assert (await me("/login", word))[1] == {"next": "mfa"}
        assert (await me("/login/mfa", {"code": me.code(), "trust": True}))[0] == 200
        await me("/logout", {})
        # The password is still needed, and it is enough.
        assert (await me("/login", {**word, "password": "wrong"}))[0] == 401
        assert (await me("/login", word))[1] == {"next": "/map"}
        assert (await other("/login", word))[1] == {"next": "mfa"}
        # The check before changes needs no code either. A change of the own login still does.
        srv.db.execute("UPDATE sessions SET verified=0")
        r = await me("/api/admin/settings", {"offline_minutes": 3})
        assert r[0] == 403 and r[1]["verify"] and not r[1]["app"]
        assert (await me("/api/account/verify", {"current": word["password"]}))[0] == 200
        assert (await me("/api/admin/settings", {"offline_minutes": 3}))[0] == 200
        assert (await me("/api/account/mfa-codes", {"current": word["password"]}))[0] == 403
        # It ends after its time, for another user, on request, and with a new password.
        assert (await me("/api/account"))[1]["trusted"] == 1
        key = srv.db.execute("SELECT token, expires-created FROM trusted_browsers").fetchone()
        assert abs(key[1] - 30 * 86400) < 1 and len(key[0]) == 64
        srv.db.execute("UPDATE trusted_browsers SET expires=1")
        await me("/logout", {})
        assert (await me("/login", word))[1] == {"next": "mfa"}
        srv.db.execute("UPDATE trusted_browsers SET expires=9e9, user='guest'")
        assert (await me("/login", word))[1] == {"next": "mfa"}
        srv.db.execute("UPDATE trusted_browsers SET user='boss'")
        assert (await me("/login", word))[1] == {"next": "/map"}
        assert (await me("/api/account/trust-end", {}))[0] == 200
        await me("/logout", {})
        assert (await me("/login", word))[1] == {"next": "mfa"}
        srv.db.execute("INSERT INTO trusted_browsers VALUES('x','boss',1,9e9,'')")
        accounts.set_password(srv.db, "boss", "x")
        assert one(srv, "SELECT COUNT(*) FROM trusted_browsers")[0] == 0

    scenario(tmp_path, t)


# ---- the skill ----


def test_the_skill_has_the_same_programs_and_measures_its_own_accuracy(tmp_path):
    here = os.path.join(os.path.dirname(__file__), "..")
    scripts = os.path.join(here, "skill", "rino-signal-analysis", "scripts")
    for ours, name in (
        ("receiver/rino_receiver", "fingerprint.py"),
        ("server/rino_server", "match.py"),
    ):
        with open(os.path.join(here, ours, name)) as a, open(os.path.join(scripts, name)) as b:
            assert a.read() == b.read(), f"copy {ours}/{name} into the skill"
    recs = []
    for n in range(12):
        k = n % 3
        for i, site in enumerate(("A-1", "B-1")):
            recs.append(
                {
                    **{"guid": guid(10 * n + i), "tx_id": n, "site_id": site, "sdr": "sdr1"},
                    **{"frequency": F0, "start": 1.8e9 + 60 * n, "iq_rate": 24000, "keyup": None},
                    **{
                        "snr_avg_db": 20,
                        "transmitter": None,
                        "test_radio": f"Radio {k}",
                        "files": [],
                    },
                    "print": print_of(k, i, 10 * n + i),
                }
            )
    body = {"format": "rino-export", "version": 1, "export": "x", "parts": 1, "recordings": recs}
    with tarfile.open(tmp_path / "e.tar", "w") as tar:
        for name in ("rino-export/manifest.json", "../../evil.txt"):
            data = json.dumps(body).encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    subprocess.run(
        [sys.executable, os.path.join(scripts, "analyze.py"), "e.tar", "--out", "r"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )
    assert not (tmp_path.parent.parent / "evil.txt").exists()
    d = json.load(open(tmp_path / "r" / "details.json"))["accuracy"]
    assert (d["right"], d["wrong"], d["missed"]) == (18, 0, 0) and d["spreads"]["carrier"][
        "radios"
    ] == 3
    results = json.load(open(next((tmp_path / "r").glob("RINO_*_results.json"))))
    from rino_server.analysis import check_results

    assert len(check_results(results)["groups"]) == 3


# ---- the comparison itself ----


def test_scores_are_careful():
    e = {}
    item = lambda k, seed, **kw: match.combine(
        [{"sdr": "A", "frequency": F0, "snr": 20, "print": {**print_of(k, 0, seed), **kw}}], e
    )
    score, _ = match.compare([item(0, 1), item(0, 2), item(1, 3), item(3, 4)])
    assert score[0, 1] > 0.8 and score[0, 2] < 0.05 and score[0, 3] < 0.8
    # The same model on another carrier is another radio, however well its key-up fits.
    twin = item(0, 5, offset_hz=print_of(0)["offset_hz"] - 900)
    assert match.compare([item(0, 1), twin])[0][0, 1] < 0.1
    # One value alone says nothing, and other bands are not compared.
    lone = [
        match.combine([{"sdr": s, "frequency": F0, "snr": 9, "print": {"offset_hz": 100}}], e)
        for s in "AA"
    ]
    assert match.compare(lone)[0][0, 1] == 0
    far = match.combine([{"sdr": "A", "frequency": 144610000, "snr": 20, "print": print_of(0)}], e)
    assert match.compare([item(0, 1), far])[0][0, 1] == 0
    # SDRs that never heard the same transmission: their carriers are not compared.
    apart = match.sdr_errors([(1, "A", 1.0), (2, "B", 5.0)])
    assert apart["A"][2] != apart["B"][2]


def test_a_chain_does_not_join_strangers():
    s = np.array([[1, 0.9, 0.01], [0.9, 1, 0.9], [0.01, 0.9, 1]])
    assert match.groups(s) in ([[0, 1], [2]], [[0], [1, 2]], [[2], [0, 1]])
    assert sorted(match.groups(s, apart=[(0, 1)])) == [[0], [1, 2]]
    # Two known transmitters are never joined by themselves.
    assert sorted(match.groups(np.full((2, 2), 0.99), [7, 8])) == [[0], [1]]


assert SECRET and asyncio
