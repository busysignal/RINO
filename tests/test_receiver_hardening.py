"""Tests of the 1.8 changes on the receiver. Each test names the change request it covers."""

import http.server, io, json, os, subprocess, sys, tarfile, threading, time, types
import numpy as np
import pytest
from test_receiver import F0, FS, NOISE
from rino_receiver import clock, config, monitor, sources, tools, uplink
from rino_receiver.config import SDR, Config, ConfigError
from rino_receiver.dsp import noise_density
from rino_receiver.sources import BufferedSource, synth_fm


class Fake(http.server.BaseHTTPRequestHandler):
    """A server that answers as told: server.plan maps 'report', 'iq', 'meta' to a function of the id."""

    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _do(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n)
        kind = self.path.rsplit("/", 1)[1]
        kind = "report" if kind == "reception" else kind
        rx = json.loads(body)["id"] if kind == "report" else self.path.split("/")[-2]
        self.server.seen.append((kind, rx))
        status, answer = self.server.plan.get(kind, lambda i: (200, {"ok": True, "iq": "wanted"}))(
            rx
        )
        data = json.dumps(answer).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        if status == 503:
            self.send_header("Retry-After", "77")
        self.end_headers()
        self.wfile.write(data)

    do_POST = do_PUT = _do


@pytest.fixture
def server():
    s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Fake)
    s.seen, s.plan = [], {}
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield s
    s.shutdown()


def conf(tmp_path, url="http://localhost:9", **kw):
    os.makedirs(tmp_path / "recordings", exist_ok=True)
    sdr = SDR("sdr1", "sim", "", [(F0, 162.2)], FS, 24000, None, 0, 8.0, 1.0, False)
    c = Config(
        "T-1",
        "Secret Hill",
        40.81234,
        -73.04321,
        url,
        "tok" * 15,
        "",
        str(tmp_path),
        0.5,
        180,
        7,
        10,
        [sdr],
    )
    for k, v in kw.items():
        setattr(c, k, v)
    return c


def item(tmp_path, name, size=400, age=0, state=".pending"):
    base = str(tmp_path / "recordings" / name)
    for ext, data in (
        (".sigmf-data", b"\1" * size),
        (".sigmf-meta", b"{}"),
        (state, json.dumps({"id": name, "iq_samples": size // 4}).encode()),
    ):
        if ext:
            open(base + ext, "wb").write(data)
            os.utime(base + ext, (time.time() - age,) * 2)
    return base


def files(tmp_path):
    out = {}
    for f in os.listdir(tmp_path / "recordings"):
        b, e = os.path.splitext(f)
        out.setdefault(b, set()).add(e)
    return out


def test_cr012_each_answer_has_its_own_outcome(tmp_path, server):
    u = uplink.Uplink(conf(tmp_path, f"http://127.0.0.1:{server.server_port}"), lambda: [])
    s = u.session()
    s.trust_env = False
    for k, n in enumerate(("bad", "conflict", "big", "damaged", "gone", "known", "good")):
        item(tmp_path, n, age=100 - k)
    (tmp_path / "recordings" / "torn.pending").write_text('{"id": ')
    code = {"bad": 400, "conflict": 409}
    server.plan = {
        "report": lambda i: (
            code.get(i, 200),
            {"iq": {"gone": "deleted", "known": "stored"}.get(i, "wanted")},
        ),
        "iq": lambda i: ({"big": 413, "damaged": 422}.get(i, 200), {}),
    }
    assert u.upload_all(s) == 0
    ext = lambda n: files(tmp_path)[n] - {".sigmf-data", ".sigmf-meta"}
    assert {
        n: ext(n) for n in ("bad", "conflict", "big", "damaged", "gone", "known", "good", "torn")
    } == {
        "bad": {".rejected"},
        "conflict": {".rejected"},
        "big": {".rejected"},
        "damaged": {".pending"},
        "gone": set(),
        "known": set(),
        "good": set(),
        "torn": {".corrupt"},
    }
    assert (
        ("iq", "gone") not in server.seen
        and ("iq", "known") not in server.seen
        and ("meta", "known") in server.seen
    )
    why = json.load(open(tmp_path / "recordings" / "bad.rejected"))["rejected"]
    assert why["status"] == 400
    # the damaged one waits its turn
    n = len(server.seen)
    u.upload_all(s)
    assert len(server.seen) == n
    h = u.health()
    assert (h["queue_pending"], h["queue_rejected"], h["queue_corrupt"], h["lost_recordings"]) == (
        1,
        3,
        1,
        0,
    )
    server.plan = {}
    assert u.requeue() == 3
    u.retry_at.clear()
    assert u.upload_all(s) == 0
    assert u.health()["queue_pending"] == u.health()["queue_rejected"] == 0


@pytest.mark.parametrize("status", [401, 403, 404, 429, 502, 503, 507])
def test_cr012_server_trouble_keeps_everything(tmp_path, server, status):
    u = uplink.Uplink(conf(tmp_path, f"http://127.0.0.1:{server.server_port}"), lambda: [])
    s = u.session()
    s.trust_env = False
    item(tmp_path, "a", age=5)
    item(tmp_path, "b")
    server.plan = {"report": lambda i: (status, {})}
    # stops at the first
    assert u.upload_all(s) == (77 if status == 503 else 30) and server.seen == [("report", "a")]
    assert all(".pending" in e for e in files(tmp_path).values())
    server.plan = {}
    assert u.upload_all(s) == 0 and all(".pending" not in e for e in files(tmp_path).values())
    u.cfg.url = "http://127.0.0.1:1"
    item(tmp_path, "c")
    assert u.upload_all(s) == 10 and ".pending" in files(tmp_path)["c"]


def test_cr012_space_and_age(tmp_path):
    day = 86400
    u = uplink.Uplink(
        conf(tmp_path, local_max_gb=1, local_keep_days=7, rejected_keep_days=30), lambda: []
    )
    item(tmp_path, "sent-old", age=8 * day, state="")
    item(tmp_path, "sent-new", age=day, state="")
    item(tmp_path, "rej-old", age=31 * day, state=".rejected")
    item(tmp_path, "rej-new", age=8 * day, state=".rejected")
    item(tmp_path, "wait-old", age=99 * day)
    u.clean()
    assert set(files(tmp_path)) == {"sent-new", "rej-new", "wait-old"}
    lost = lambda: [json.loads(x)["id"] for x in open(tmp_path / "losses.log")]
    assert lost() == ["rej-old"]
    # Over the limit: confirmed copies first, then rejected, and what still waits last.
    u.cfg.local_max_gb = 900 / 1e9
    u.clean()
    assert set(files(tmp_path)) == {"rej-new", "wait-old"}
    u.cfg.local_max_gb = 450 / 1e9
    u.clean()
    assert set(files(tmp_path)) == {"wait-old"}
    u.cfg.local_max_gb = 1 / 1e9
    u.clean()
    assert files(tmp_path) == {} and lost() == ["rej-old", "rej-new", "wait-old"]
    # remembered after a restart
    assert uplink.Uplink(u.cfg, lambda: []).health()["lost_recordings"] == 3


# ---- CR-013: power cuts


def feed(cfg, secs, lost_at=(), stop=False, tone=162.2, start=1.8e9):
    """Feeds noise and a transmission. With stop, ends in the middle, as a power cut does."""
    out, n, sdr = [], int(FS * monitor.BLOCK_S), cfg.sdrs[0]
    mon = monitor.ChannelMonitor(cfg, sdr, F0, 162.2, n, out.append, lambda: None)
    rng = np.random.default_rng(1)
    amp = np.sqrt(NOISE**2 * mon.chan.noise_bw / FS * 100)
    for i in range(int((secs + (0.5 if stop else 2)) / monitor.BLOCK_S)):
        x = (rng.standard_normal(2 * n) * NOISE / 2**0.5).astype(np.float32).view(np.complex64)
        if 0.5 <= i * monitor.BLOCK_S < 0.5 + secs:
            x = x + synth_fm(n, FS, F0 - sdr.center_hz, i * n, ctcss=tone, amplitude=amp)
        mon.process(
            x, start + (i + 1) * monitor.BLOCK_S, noise_density(x, FS), 3 if i in lost_at else 0
        )
    return out, mon


def test_cr013_power_cut(tmp_path):
    cfg = conf(tmp_path)
    folder = tmp_path / "recordings"
    out, mon = feed(cfg, 4, stop=True)
    mon.rx.fh.flush()
    name = mon.rx.id
    assert files(tmp_path)[name] == {".sigmf-data", ".recording"}
    with open(folder / (name + ".sigmf-data"), "ab") as fh:
        fh.write(b"\1\2\3")  # half a sample
    (folder / "x.tmp").write_text("{")
    (folder / "stray.sigmf-data").write_bytes(b"\0" * 8)
    (folder / "bad.recording").write_text("{")
    assert monitor.recover(cfg) == (1, 1)
    assert files(tmp_path) == {
        name: {".sigmf-data", ".sigmf-meta", ".pending", ".analyze"},
        "stray": {".orphan"},
        "bad": {".corrupt"},
    }
    rec = json.load(open(folder / (name + ".pending")))
    size = os.path.getsize(folder / (name + ".sigmf-data"))
    assert (
        rec["incomplete"]
        and rec["end"] is None
        and rec["state"] == "end"
        and size == 4 * rec["iq_samples"]
    )
    assert 3.5 < rec["duration"] < 4.6
    assert monitor.recover(cfg) == (0, 0)
    # The server takes it, and says what is missing.
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "server"))
    from rino_server import checks, db as store, storage

    db = store.connect(str(tmp_path / "x.db"))
    store.add_receiver(db, "T-1", "t", (1, 1))
    db.execute("UPDATE receivers SET lat=1, lon=1")
    r = checks.reception(rec, "T-1", storage.ID_RE)
    # 2.5: the GUID survives a power cut, too.
    meta = json.load(open(folder / (name + ".sigmf-meta")))
    assert r["guid"] and r["guid"] == meta["global"]["rino:guid"]
    what, tx = store.save_reception(db, "T-1", r, 1.5)
    assert what == "saved" and "Recording cut short: T-1." in store.transmissions(db)[0]["doubts"]
    assert store.save_reception(db, "T-1", r, 1.5) == ("same", tx)


def test_cr013_killed_for_real(tmp_path):
    """The whole program, killed without warning in the middle of a recording, and started again."""
    now = time.time()
    (tmp_path / "r.conf").write_text(
        f"[site]\nid=T-1\nlatitude=1\nlongitude=1\n[server]\nurl=http://127.0.0.1:1\ntoken=x\n[recording]\n"
        f"directory={tmp_path}\n[sdr1]\ndriver=sim\nfrequency=441.625\nctcss=162.2\nsim_period=1000\nsim_length=60\nsim_delay={(now + 2) % 1000}\n"
    )
    env = {**os.environ, "PYTHONPATH": os.path.join(os.path.dirname(__file__), "..", "receiver")}
    run = lambda: subprocess.Popen(
        [sys.executable, "-m", "rino_receiver", "-c", str(tmp_path / "r.conf")],
        env=env,
        stderr=subprocess.PIPE,
    )
    p = run()
    for _ in range(100):
        time.sleep(0.2)
        if os.path.isdir(tmp_path / "recordings") and any(
            ".recording" in e for e in files(tmp_path).values()
        ):
            break
    time.sleep(3)
    p.kill()
    p.wait()
    first = next(b for b, e in files(tmp_path).items() if ".recording" in e)
    p = run()
    time.sleep(3)
    p.terminate()
    p.wait()
    assert ".pending" in files(tmp_path)[first] and ".recording" not in files(tmp_path)[first]
    assert json.load(open(tmp_path / "recordings" / (first + ".pending")))["iq_samples"] > 24000


# ---- CR-014: memory and lost samples


def test_cr014_bounded_memory():
    r, s, rng = monitor.Running(), monitor.Sampled(), np.random.default_rng(0)
    v = rng.normal(20, 3, 200_000)
    for x in v:
        r.add(x)
        s.add(x)
    assert len(r.last) == 20 and len(s.values) < 1000
    assert (
        r.mean() == round(v.mean(), 1)
        and r.highest() == round(v.max(), 1)
        and abs(s.median() - 20) < 0.4
    )


def test_cr014_buffer_is_limited_and_loss_is_marked(tmp_path, monkeypatch):
    class Fast:
        made = 0

        def __init__(self, cfg, n):
            self.n = n

        def read(self):
            Fast.made += 1
            if Fast.made > 400:
                time.sleep(0.05)
            return b"\0" * (2 * self.n)

        convert = staticmethod(lambda raw: np.zeros(len(raw) // 2, np.complex64))

        def close(self):
            pass

    monkeypatch.setitem(sources.DRIVERS, "hackrf", Fast)
    src = BufferedSource(types.SimpleNamespace(driver="hackrf"), 120_000)
    time.sleep(1)
    assert src.q.qsize() * 240_000 <= sources.MAX_BUFFER  # HackRF needed 192 MB before
    lost = 0
    for _ in range(src.q.qsize() + 3):
        src.read()
        lost += src.lost
    assert lost == src.dropped > 100
    src.close()
    # A loss during a recording marks the observation, and the description of the file shows the gap.
    cfg = conf(tmp_path)
    out, _ = feed(cfg, 4, lost_at=(60,))
    end = out[-1]
    assert end["state"] == "end" and end["lost_ms"] == 150 and end["ctcss_ok"]
    meta = json.load(open(tmp_path / "recordings" / (end["id"] + ".sigmf-meta")))
    assert (
        len(meta["captures"]) == 2
        and 0 < meta["captures"][1]["core:sample_start"] < end["iq_samples"]
    )


def test_cr014_full_disk_keeps_the_report(tmp_path):
    cfg = conf(tmp_path)
    real = monitor.Reception._write

    class Full:
        def __init__(self, fh):
            self.fh, self.left = fh, 40

        def write(self, b):
            self.left -= 1
            if self.left < 0:
                self.fh.write(b[:11])
                raise OSError(28, "No space left on device")
            return self.fh.write(b)

        def __getattr__(self, k):
            return getattr(self.fh, k)

    def write(self, iq):
        if not isinstance(self.fh, Full):
            self.fh = Full(self.fh)
        real(self, iq)

    monitor.Reception._write = write
    try:
        out, mon = feed(cfg, 4)
    finally:
        monitor.Reception._write = real
    end = out[-1]
    assert end["iq_samples"] == 40 * 1200 and "No space" in mon.cfg_error
    assert (
        os.path.getsize(tmp_path / "recordings" / (end["id"] + ".sigmf-data"))
        == 4 * end["iq_samples"]
    )


# ---- CR-011 and CR-015: clock, and limits that must fit together


def test_cr011_clock(tmp_path, monkeypatch):
    monkeypatch.setattr(clock, "TRUSTED", True)
    clock._cached[1] = (None, None)
    assert clock.state() == (True, None)
    monkeypatch.setattr(clock, "TRUSTED", False)
    clock._cached[1] = (None, None)
    assert clock.state()[0] in (True, False, None)
    out, _ = feed(conf(tmp_path), 2)
    assert out[-1]["clock_jump"] is False
    base, calls = clock.offset(), []
    monkeypatch.setattr(
        clock, "offset", lambda: calls.append(1) or base + (5 if len(calls) > 3 else 0)
    )
    out, _ = feed(conf(tmp_path), 4, start=1.8e9 + 100)
    assert out[-1]["clock_jump"] is True
    monkeypatch.setattr(clock, "state", lambda: (False, 16000.0))
    assert "timedatectl" in tools.clock_report()[1]


def test_cr015_recordings_fit_the_server(tmp_path):
    u = uplink.Uplink(conf(tmp_path, max_s=1200), lambda: [])
    assert 115 < u.longest_mb() < 116
    u.fit_limit(200)
    assert u.cfg.max_s == 1200
    u.fit_limit(10)
    assert u.cfg.max_s * 24000 * 4 <= 10e6 and u.longest_mb() <= 10
    u.cfg.max_s = 2
    out, _ = feed(u.cfg, 5)
    assert out[-1]["iq_samples"] * 4 <= 2.1 * 96000 and out[-1]["duration"] > 4.8


def test_cr009_receiver_settings(tmp_path):
    src = open(
        os.path.join(os.path.dirname(__file__), "..", "receiver", "receiver.conf.example")
    ).read()
    src = src.replace("\ndevice =\n", "\ndevice = 00000001\n", 1).replace(
        "\ndevice =\n", "\ndevice = 00000002\n", 1
    )
    src = src.replace("\nlatitude = 0.0", "\nlatitude = 41.5").replace(
        "\nlongitude = 0.0", "\nlongitude = -72.1"
    )
    p = tmp_path / "r"
    p.write_text(src)
    assert config.load(p).warnings == []
    p.write_text(src.replace("pre_seconds = 0.5", "pre_secs = 0.5"))
    assert "pre_secs" in config.load(p).warnings[0]
    for a, b in (
        ("max_seconds = 300", "max_seconds = nan"),
        ("max_seconds = 300", "max_seconds = 0"),
        ("local_max_gb = 10", "local_max_gb = -1"),
        ("pre_seconds = 0.5", "pre_seconds = 99"),
        ("clock = auto", "clock = maybe"),
        ("squelch_db = 8", "squelch_db = 0"),
        ("ppm = 0", "ppm = nan"),
    ):
        p.write_text(src.replace(a, b, 1))
        with pytest.raises(ConfigError):
            config.load(p)


def test_cr022_support_bundle_has_no_secrets(tmp_path):
    cfg = conf(tmp_path, "https://rino.example.org")
    u = uplink.Uplink(cfg, lambda: [])
    name, data = tools.support_bundle(cfg, u.health())
    assert name.startswith("RINO_20") and name.endswith("_v2.6.1_support_receiver.tar.gz")
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        text = "".join(tar.extractfile(m).read().decode() for m in tar)
    for private in (cfg.token, "40.812", "Secret Hill", "example.org", "T-1"):
        assert private not in text
    assert "queue_pending" in text


def test_25_the_update_changes_only_the_old_default(tmp_path):
    """Runs the lines of the installer that make recordings longer, with several settings files."""
    here = os.path.join(os.path.dirname(__file__), "..", "receiver", "install.sh")
    with open(here) as fh:
        text = fh.read()
    look = text[text.index("LONGER=\n") : text.index('[ -z "$SERVER" ] || echo')]
    change = next(x for x in text.splitlines() if x.startswith('if [ -n "$LONGER" ]; then sed'))
    for old, before, after in (
        ("2.4.1", "max_seconds = 180", "max_seconds = 300"),
        ("1.8.1", "max_seconds=180  ", "max_seconds = 300"),
        ("2.4.1", "max_seconds = 600", "max_seconds = 600"),
        ("2.4.1", "max_seconds = 1800", "max_seconds = 1800"),
        ("2.5.0", "max_seconds = 180", "max_seconds = 180"),
        ("2.10.0", "max_seconds = 180", "max_seconds = 180"),
        ("", "max_seconds = 180", "max_seconds = 180"),
    ):
        conf_file = tmp_path / "receiver.conf"
        conf_file.write_text(f"[recording]\n{before}\nlocal_keep_days = 7\n")
        script = f"set -euo pipefail\nOLD_VERSION='{old}'\nCONF={conf_file}\n{look}\n{change}\n"
        subprocess.run(["bash", "-c", script], check=True, capture_output=True)
        assert conf_file.read_text() == f"[recording]\n{after}\nlocal_keep_days = 7\n", old
