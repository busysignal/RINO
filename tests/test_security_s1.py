"""3.0, ticket S1: a receiver never locks itself out, and never loses something silently (CR-042, 054, 058, 064)."""

import http.server
import json
import os
import sys
import threading
import time
from types import SimpleNamespace

import pytest

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path[:0] = [os.path.join(ROOT, "receiver"), os.path.join(ROOT, "server")]
from rino_receiver import joining, uplink, wizard  # noqa: E402

try:
    from rino_server import db as store
except ImportError:  # Ubuntu 22.04 is only for receivers
    store = None

FIRST = "first-token-0123456789-0123456789-abcd"


class Web:
    """A small web server. `answer` gets each request, and returns (status, body, headers)."""

    def __init__(self, answer):
        web, self.seen = self, []

        class Handler(http.server.BaseHTTPRequestHandler):
            """Notes each request."""

            def log_message(self, *args):
                pass

            def handle_all(self):
                data = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                web.seen.append((self.command, self.path, dict(self.headers)))
                found = answer(self.command, self.path, self.headers, data)
                if found is None:  # the line breaks before the answer arrives
                    self.connection.close()
                    return
                status, body, headers = (*found, {})[:3]
                body = json.dumps(body).encode()
                self.send_response(status)
                for k, v in {"Content-Length": str(len(body)), **headers}.items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            do_GET = do_POST = do_PUT = handle_all

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://localhost:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


@pytest.fixture(autouse=True)
def no_proxy(monkeypatch):
    monkeypatch.setenv("NO_PROXY", "localhost")


def client(folder, url, token=FIRST):
    """A receiver after a (re)start: it reads its token as the real one does."""
    os.makedirs(folder / "recordings", exist_ok=True)
    cfg = SimpleNamespace(
        rec_dir=str(folder),
        site_id="N-1",
        site_name="n",
        lat=1.0,
        lon=1.0,
        url=url,
        ca_file="",
        token=joining.present(str(folder), token),
        token_in_file=token,
        max_s=5,
        pre_s=0.5,
        sdrs=[SimpleNamespace(iq_rate=24000)],
        cellular=False,
        mobile=False,
        daily_limit_gb=0,
        local_keep_days=7,
        rejected_keep_days=30,
        local_max_gb=10,
    )
    return uplink.Uplink(cfg, lambda: [])


class PowerCut(BaseException):
    """The computer stops at this moment."""


@pytest.mark.skipif(store is None, reason="needs the server's libraries")
@pytest.mark.parametrize(
    "trouble", ["none", "request lost", "answer lost", "cut before", "cut after", "cut at write"]
)
def test_a_token_change_survives_everything(tmp_path, monkeypatch, trouble):
    """At each point the line breaks or the power fails. Afterwards, also after 24 hours, the receiver is in."""
    db = store.connect(str(tmp_path / "server.db"))
    store.add_receiver(db, "N-1", "test", (1, 1))
    store.set_receiver_token(db, "N-1", "test", store.hash_token(FIRST))
    db.execute("UPDATE receivers SET renew=1")
    db.commit()
    once, lock = [trouble], threading.Lock()

    def answer(method, path, headers, data):
        token = headers["Authorization"].removeprefix("Bearer ")
        with lock:
            here = store.sqlite3.connect(str(tmp_path / "server.db"), isolation_level=None)
            here.row_factory = store.sqlite3.Row
            if not store.receiver_token_ok(here, "N-1", token):
                return 401, {"state": "revoked"}
            if path.endswith("/token"):
                if once == ["request lost"]:
                    once[0] = ""
                    return None
                assert store.offer_token(here, "N-1", json.loads(data)["token_sha256"])
                if once == ["answer lost"]:
                    once[0] = ""
                    return None
                return 200, {"ok": True}
            store.finish_token(here, "N-1", store.hash_token(token), 3600)
            r = here.execute("SELECT renew FROM receivers").fetchone()
            return 200, {"ok": True, **({"new_token": True} if r["renew"] else {})}

    web, folder = Web(answer), tmp_path / "client"

    def beat(up):
        """One round of the heartbeat thread."""
        s = up.session()
        try:
            found = up.heartbeat(s)
            up.settle()
            if found.get("new_token"):
                up.renew(s)
        except uplink.requests.HTTPError:
            up.not_accepted(s)
        except uplink.requests.RequestException:
            pass

    up, real = client(folder, web.url), joining.write
    if trouble.startswith("cut"):
        count = []

        def write(*args):
            """The power fails before, in the middle of, or right after the server has answered."""
            count.append(1)
            if (
                trouble == "cut before"
                and len(count) == 1
                or trouble == "cut at write"
                and len(count) == 2
            ):
                raise PowerCut
            real(*args)
            if trouble == "cut after" and len(count) == 2:
                raise PowerCut

        monkeypatch.setattr(joining, "write", write)
        with pytest.raises(PowerCut):
            beat(up)
        monkeypatch.setattr(joining, "write", real)
        up = client(folder, web.url)  # it starts again
    for _ in range(4):
        beat(up)
    assert up.cfg.token != FIRST and store.receivers(db)[0]["site_id"] == "N-1"
    assert db.execute("SELECT renew, next_token FROM receivers").fetchone()[:] == (None, None)
    # A day later the old token is worth nothing, and the receiver is still in, also after a restart.
    db.execute("UPDATE receiver_tokens SET expires=1 WHERE expires IS NOT NULL")
    db.commit()
    for again in (up, client(folder, web.url)):
        assert again.heartbeat(again.session()) == {}
    assert not store.receiver_token_ok(db, "N-1", FIRST)
    # Only one token is left that works.
    assert (
        db.execute(
            "SELECT COUNT(*) FROM receiver_tokens WHERE revoked=0 AND expires IS NULL"
        ).fetchone()[0]
        == 1
    )


@pytest.mark.skipif(store is None, reason="needs the server's libraries")
def test_the_old_token_works_until_the_new_one_was_used(tmp_path):
    db = store.connect(str(tmp_path / "x.db"))
    store.add_receiver(db, "N-1", "test", (1, 1))
    old, a, b = (store.hash_token(x) for x in ("old", "a", "b"))
    store.set_receiver_token(db, "N-1", "test", old)
    assert store.offer_token(db, "N-1", a) and store.offer_token(db, "N-1", a)
    assert (
        db.execute("SELECT expires FROM receiver_tokens WHERE token=?", (old,)).fetchone()[0]
        is None
    )
    # The client lost it and offers another: the first can never be used.
    assert store.offer_token(db, "N-1", b)
    assert not store.receiver_token_ok(db, "N-1", "a") and not store.offer_token(db, "N-1", a)
    store.finish_token(db, "N-1", old, 3600)  # a heartbeat with the old one finishes nothing
    assert db.execute("SELECT next_token FROM receivers").fetchone()[0] == b
    # Revoking ends all of them, also the offered one.
    store.revoke_receiver(db, "N-1", "test")
    assert not any(store.receiver_token_ok(db, "N-1", x) for x in ("old", "a", "b"))
    assert db.execute("SELECT next_token FROM receivers").fetchone()[0] is None
    assert "next_token" not in store.receivers(db)[0]


def test_no_answer_can_stop_the_heartbeat(tmp_path, caplog):
    """CR-064. Until 2.8 each of these ended the thread, and the site was offline until a restart."""
    good = {"ok": True, "every": 5}
    bad = [
        [],
        "x",
        5,
        None,
        {"settings": {}},
        {"settings": {"revision": "7"}},
        {"settings": []},
        {"settings": {"revision": True, "sha256": "a" * 64, "settings": {}}},
        {"every": "soon"},
        {"every": -1},
        {"again": {}},
        {"position": [1]},
        {"position": "x"},
        {"max_upload_mb": "big"},
        {"new_token": "yes"},
        {"deployment": 5},
    ]
    left = list(bad)
    web = Web(lambda *a: (200, left.pop(0) if left else good))
    up = client(tmp_path, web.url)

    class Remote:
        """Must never see an order that has not the right form."""

        path = "/none"

        def report(self):
            return {}

        def placed(self, position):
            assert position is None or len(position) == 2

        def receive(self, order, tell):
            raise AssertionError(order)

    up.remote = Remote()
    up.beat.wait = lambda s: time.sleep(0.01)
    thread = up.threads[1]
    thread.start()
    for _ in range(3000):  # a busy test computer needs its time
        if len(web.seen) > len(bad) + 3:
            break
        time.sleep(0.02)
    assert thread.is_alive() and up.online and not left
    assert "is not right: settings" in caplog.text
    up.stopping.set()


def test_an_error_in_a_thread_is_not_its_end(tmp_path, monkeypatch):
    up, runs = client(tmp_path, "http://localhost:1"), []

    def work():
        runs.append(1)
        if len(runs) < 3:
            raise RuntimeError("something nobody thought of")

    monkeypatch.setattr(up.stopping, "wait", lambda s: None)
    up._steady(work)
    assert len(runs) == 3


def test_a_redirect_never_takes_the_token_along(tmp_path):
    """CR-058."""
    thief = Web(lambda *a: (200, {"ok": True}))
    for status in (301, 302, 303, 307, 308):
        web = Web(lambda *a, s=status: (s, {}, {"Location": thief.url + "/x"}))
        me = {"X-Site-ID": "N-1", "Authorization": "Bearer " + FIRST}
        assert wizard.call(web.url, "", "/api/v1/hello", headers=me)[0] == status
        assert wizard.call(web.url, "", "/api/v1/enroll", {"a": 1})[0] == status
        up = client(tmp_path, web.url)
        with pytest.raises(uplink.requests.TooManyRedirects) as e:
            up.heartbeat(up.session())
        assert "not followed" in uplink.explain(e.value)
    assert thief.seen == []


@pytest.mark.parametrize(
    "gone,words",
    [(".sigmf-data", "the IQ file"), (".sigmf-meta", "the description"), (".keyup", "the key-up")],
)
def test_what_is_missing_is_a_loss(tmp_path, gone, words):
    """CR-054. Until 2.8 a missing IQ counted as delivered. A missing description stopped all uploads."""
    web = Web(lambda method, path, *a: (200, {"iq": "wanted", "keyup": "wanted"}))
    up = client(tmp_path, web.url)
    for name in ("R1", "R2"):
        base = str(tmp_path / "recordings" / name)
        for ext, data in ((".sigmf-data", b"x" * 40), (".sigmf-meta", b"{}"), (".keyup", b"xy")):
            if (name, ext) != ("R1", gone):
                with open(base + ext, "wb") as fh:
                    fh.write(data)
        with open(base + ".pending", "w") as fh:
            json.dump({"id": name, "iq_samples": 10}, fh)
        os.utime(base + ".pending", (int(name[1]), int(name[1])))
    assert up.upload_all(up.session()) == 0
    journal = [json.loads(x) for x in (tmp_path / "losses.log").read_text().splitlines()]
    assert [j["id"] for j in journal] == ["R1"] and words in journal[0]["why"] and up.losses == 1
    # The other recording went through, with all its parts.
    sent = [path for method, path, _ in web.seen if "/R2/" in path]
    assert sorted(p.rsplit("/", 1)[1] for p in sent) == ["iq", "keyup", "meta"]
    assert not list((tmp_path / "recordings").glob("*.pending"))
