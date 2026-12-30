"""3.0, ticket S2: one original, complete, in time (CR-043, 049, 050, 051, 052)."""

import asyncio
import hashlib
import json
import os
import time

import pytest
from test_accounts import scenario
from test_server_hardening import G1, G2, Site, one, report, rid, sigmf

from rino_server import app as application
from rino_server import db as store
from rino_server.storage import Storage

DATA = ".sigmf-data"


def sha(body):
    return hashlib.sha256(body).hexdigest()


async def pieces(body, n, pause):
    """A body that arrives in n pieces, as over a slow line."""
    step = -(-len(body) // n)
    for i in range(0, len(body), step):
        yield body[i : i + step]
        await asyncio.sleep(pause)


async def slowly(site, path, body, n=2, pause=0.2, **headers):
    h = {"Content-Length": str(len(body)), **headers}
    return await site("PUT", path, pieces(body, n, pause), headers=h)


def test_only_one_original(tmp_path):
    """CR-050. Until 2.8 the second of two uploads at the same time replaced the first."""

    async def t(srv, person):
        s = Site(srv)
        a, b = b"A" * 1000, b"B" * 1000
        for n, gap in enumerate((0, 0.05, 0.25, 0.5)):
            i = rid(n=n)
            await s.send(report(i))

            async def put(body, wait, i=i):
                await asyncio.sleep(wait)
                return (await slowly(s, f"reception/{i}/iq", body, **{"X-SHA256": sha(body)}))[0]

            codes = await asyncio.gather(put(a, 0), put(b, gap))
            # The other one is told to come back, or that the original was kept.
            assert sorted(codes) in ([200, 409], [200, 503]) and (codes[0] == 200 or not gap)
            first, later = (a, b) if codes[0] == 200 else (b, a)
            assert open(srv.storage.path(i) + DATA, "rb").read() == first
            row = one(srv, "SELECT iq_state, iq_sha256, iq_bytes FROM receptions WHERE id=?", i)
            assert row[:] == ("stored", sha(first), 1000)
            assert (await s.iq(i, later))[0] == 409 and (await s.iq(i, first))[0] == 200
            assert open(srv.storage.path(i) + DATA, "rb").read() == first
        assert srv.receiving == set() and srv.storage.reserved == {"A-1": 0}
        assert not [f for f in os.listdir(srv.storage.dir) if f.startswith(".upload")]

    scenario(tmp_path, t)


def test_a_file_is_never_replaced(tmp_path):
    s = Storage.__new__(Storage)
    old, new, same = tmp_path / "a", tmp_path / "b", tmp_path / "c"
    old.write_bytes(b"original")
    new.write_bytes(b"other")
    same.write_bytes(b"original")
    with pytest.raises(FileExistsError):
        s.commit(str(new), str(old))
    s.commit(str(same), str(old))
    assert old.read_bytes() == b"original" and new.exists() and not same.exists()
    # What the database knows nothing of is set aside, and not lost.
    s.take(str(new), str(old))
    aside = [p for p in tmp_path.iterdir() if ".unowned-" in p.name]
    assert old.read_bytes() == b"other" and [p.read_bytes() for p in aside] == [b"original"]


def test_whole_bodies(tmp_path):
    """CR-051. Until 2.8 only the first piece of a description or of a results file was read."""

    async def t(srv, person):
        s, boss = Site(srv), person()
        await boss.login("boss")
        i = rid(n=1)
        path = f"reception/{i}/meta"
        await s.send(report(i, guid=G1))
        good = json.dumps(sigmf(**{"rino:guid": G1, "x": "y" * 40000})).encode()
        for bad, code in (
            (b'"just a text"', 400),
            (b"[" * 60000, 400),
            (json.dumps({"global": {}}).encode(), 400),
            (json.dumps(sigmf(**{"core:sample_rate": 48000})).encode(), 400),
            (json.dumps(sigmf(**{"core:datatype": "cf32_le"})).encode(), 400),
            (json.dumps(sigmf(**{"rino:guid": G2})).encode(), 400),
            (json.dumps({**sigmf(), "captures": [1]}).encode(), 400),
            (b" " * 70000, 413),
        ):
            assert (await s("PUT", path, bad))[0] == code, bad[:40]
        assert not os.path.exists(srv.storage.path(i) + ".sigmf-meta")
        assert (await slowly(s, path, good, 5, 0.05))[0] == 200
        assert (await s("PUT", path, good))[0] == 200  # once more is fine
        other = json.dumps(sigmf(**{"rino:guid": G1})).encode()
        assert (await s("PUT", path, other))[0] == 409
        assert open(srv.storage.path(i) + ".sigmf-meta", "rb").read() == good
        # Not before the signal has ended, and nothing for a recording that was deleted.
        live = rid(n=2)
        now = time.time()
        await s.send(report(live, state="start", start=now - 2, end=None, duration=2.0))
        assert one(srv, "SELECT COUNT(*) FROM receptions WHERE id=?", live)[0] == 1
        assert (await s("PUT", f"reception/{live}/meta", good))[0] == 409
        gone = rid(n=3)
        await s.send(report(gone))
        srv.db.execute("UPDATE receptions SET iq_state='deleted' WHERE id=?", (gone,))
        r = await s("PUT", f"reception/{gone}/meta", json.dumps(sigmf()).encode())
        assert json.loads(r[1])["meta"] == "deleted"
        assert not os.path.exists(srv.storage.path(gone) + ".sigmf-meta")
        # A large file of results, in several pieces: the answer is about its content now.
        body = json.dumps({"pad": "z" * 300000}).encode()
        async with srv.http.post(
            srv.base + "/api/analysis/import",
            data=pieces(body, 6, 0.05),
            headers={"Cookie": boss.cookie, "Content-Length": str(len(body))},
        ) as r:
            assert r.status == 400 and "not JSON" not in await r.text()

    scenario(tmp_path, t)


def test_a_revoked_token_stores_nothing_more(tmp_path):
    """CR-043. The request began while the token was good."""

    async def t(srv, person):
        s, i = Site(srv), rid(n=1)
        await s.send(report(i))
        body = b"A" * 1000
        job = asyncio.ensure_future(
            slowly(s, f"reception/{i}/iq", body, 2, 0.4, **{"X-SHA256": sha(body)})
        )
        await asyncio.sleep(0.2)
        store.revoke_receiver(srv.db, "A-1", "test")
        assert (await job)[0] == 401
        assert one(srv, "SELECT iq_state FROM receptions WHERE id=?", i)[0] == ""
        assert not os.path.exists(srv.storage.path(i) + DATA)
        assert srv.storage.reserved == {"A-1": 0}

    scenario(tmp_path, t)


def test_a_damaged_upload_costs_nothing(tmp_path):
    """CR-052. Until 2.8 room was made first, and the upload checked afterwards."""

    async def t(srv, person):
        s = Site(srv)
        srv.storage.budget = srv.storage.site_budget = 6000
        srv.storage.archive_budget = srv.storage.min_free = 0
        ids = [rid(n=n) for n in range(6)]
        for i in ids:
            await s.send(report(i))
            assert (await s.iq(i, b"A" * 1000))[0] == 200
        stored = lambda: one(srv, "SELECT COUNT(*) FROM receptions WHERE iq_state='stored'")[0]
        big = rid(n=20)
        await s.send(report(big, iq_samples=1000))
        assert (await s.iq(big, b"B" * 4000, "0" * 64))[0] == 422 and stored() == 6
        # One that can never fit is refused at once, and costs nothing either.
        huge = rid(n=21)
        await s.send(report(huge, iq_samples=2000))
        assert (await s.iq(huge, b"B" * 8000))[0] == 507 and stored() == 6
        assert all(os.path.exists(srv.storage.path(i) + DATA) for i in ids)
        # The good one makes room, and the log says so.
        assert (await s.iq(big, b"B" * 4000))[0] == 200 and stored() == 3
        assert sum(os.path.exists(srv.storage.path(i) + DATA) for i in ids) == 2
        assert "archived" in [r["action"] for r in srv.db.execute("SELECT action FROM audit")]

    scenario(tmp_path, t)


def test_slow_and_many_uploads(tmp_path, monkeypatch):
    """CR-049."""
    monkeypatch.setattr(application, "UPLOAD_IDLE_S", 0.5)
    monkeypatch.setattr(application, "UPLOADS_ALL", 4)

    async def t(srv, person):
        sites = [Site(srv, n, (40.8, -73)) for n in ("A-1", "B-1", "C-1")]
        port = int(srv.base.rsplit(":", 1)[1])
        lines = []
        for s in sites:
            await s.beat()
        # Two sites open uploads and then send nothing.
        for s in sites[:2]:
            for n in range(2):
                i = rid(s.name, n)
                await s.send(report(i))
                r, w = await asyncio.open_connection("127.0.0.1", port)
                w.write(
                    f"PUT /api/v1/reception/{i}/iq HTTP/1.1\r\nHost: x\r\nX-Site-ID: {s.name}\r\n"
                    f"Authorization: Bearer {s.token}\r\nX-SHA256: {'a' * 64}\r\nContent-Length: 1000\r\n\r\nx".encode()
                )
                lines.append((r, w))
        await asyncio.sleep(0.2)
        i = rid("C-1", 9)
        await sites[2].send(report(i))
        assert (await sites[2].iq(i, b"A" * 1000))[0] == 503  # no place at the moment
        assert (await sites[2].beat())[0] == 200  # the rest goes on
        for r, w in lines:
            assert b"408" in await asyncio.wait_for(r.readline(), 5)
            w.close()
        assert (await sites[2].iq(i, b"A" * 1000))[0] == 200
        assert set(srv.storage.reserved.values()) == {0} and set(srv.uploading.values()) == {0}
        assert srv.receiving == set() and srv.metrics["uploads_too_slow"] == 4
        # One byte now and then does not keep it open for ever either.
        monkeypatch.setattr(application, "UPLOAD_RATE", 1e9)
        clock = asyncio.get_running_loop()
        real = clock.time
        i = rid(n=30)
        await sites[0].send(report(i))
        job = asyncio.ensure_future(
            slowly(sites[0], f"reception/{i}/iq", b"A" * 1000, 50, 0.1, **{"X-SHA256": "a" * 64})
        )
        await asyncio.sleep(0.5)
        monkeypatch.setattr(clock, "time", lambda: real() + 61)
        try:
            await asyncio.wait_for(asyncio.shield(job), 3)
        except Exception as e:
            assert not isinstance(e, TimeoutError)  # the server has closed the line
        monkeypatch.setattr(clock, "time", real)
        await asyncio.sleep(0.2)
        assert srv.metrics["uploads_too_slow"] == 5

    scenario(tmp_path, t)


def test_the_client_goes_away_at_the_last_moment(tmp_path):
    """Once the file is complete, it is stored, whether or not somebody waits for the answer."""

    async def t(srv, person):
        s, i = Site(srv), rid(n=1)
        await s.send(report(i))
        body, real = b"A" * 1000, srv.storage.take

        def take(tmp, path):
            time.sleep(0.4)
            real(tmp, path)

        srv.storage.take = take
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(s.iq(i, body), 0.2)
        await asyncio.sleep(0.8)
        assert one(srv, "SELECT iq_state FROM receptions WHERE id=?", i)[0] == "stored"
        assert open(srv.storage.path(i) + DATA, "rb").read() == body
        # If the disk refuses, it can be sent again.

        def full(tmp, path):
            raise OSError(28, "No space left on device")

        srv.storage.take, j = full, rid(n=2)
        await s.send(report(j))
        assert (await s.iq(j, body))[0] == 507
        srv.storage.take = real
        assert (await s.iq(j, body))[0] == 200

    scenario(tmp_path, t)
