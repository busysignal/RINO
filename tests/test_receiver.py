"""Tests with simulated radio signals. Run with: pytest tests"""

import json, os, re, sys, time, uuid
import numpy as np
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "receiver"))
from rino_receiver.config import SDR, Config, ConfigError, coordinate, load
from rino_receiver.dsp import noise_density
from rino_receiver.monitor import BLOCK_S, ChannelMonitor
from rino_receiver.sources import synth_fm

FS, F0, NOISE = 240000, 441_625_000, 0.01


def run(tmp_path, tone=162.2, snr=20, secs=3.0, no_tone=False, other=0.0, seed=1, offset=0, **kw):
    """Feeds noise, then a transmission, then noise. Returns the messages sent."""
    os.makedirs(tmp_path / "recordings", exist_ok=True)
    sdr = SDR("sdr1", "sim", "", [(F0, 162.2)], FS, 24000, None, 0, 8.0, 1.0, no_tone)
    cfg = Config("T-1", "t", 1, 1, "", "", "", str(tmp_path), 0.5, 180, 7, 10, [sdr])
    out, n = [], int(FS * BLOCK_S)
    mon = ChannelMonitor(cfg, sdr, F0, 162.2, n, lambda m: out.append((mon.now, m)), lambda: None)
    rng, t0 = np.random.default_rng(seed), 1.8e9
    amp = np.sqrt(NOISE**2 * mon.chan.noise_bw / FS * 10 ** (snr / 10))
    for i in range(int((secs + 3) / BLOCK_S)):
        x = (rng.standard_normal(2 * n) * NOISE / 2**0.5).astype(np.float32).view(np.complex64)
        if other:  # strong neighbour 25 kHz away
            x = x + synth_fm(
                n, FS, F0 + 25000 - sdr.center_hz, i * n, ctcss=162.2, amplitude=other
            )
        if 1.0 <= i * BLOCK_S < 1.0 + secs:
            x = x + synth_fm(
                n, FS, F0 + offset - sdr.center_hz, i * n, ctcss=tone, amplitude=amp, **kw
            )
        mon.now = t0 + (i + 1) * BLOCK_S
        mon.process(x, mon.now, noise_density(x, FS))
    return out, t0 + 1.0


@pytest.mark.parametrize("snr", [10, 12, 20, 45])
def test_detects_tone(tmp_path, snr):
    out, t_on = run(tmp_path, snr=snr)
    states = [m["state"] for _, m in out]
    assert states[0] == "start" and states[-1] == "end" and states.count("start") == 1
    assert out[0][0] - t_on < 1.0  # on its way within a second
    end = out[-1][1]
    assert end["ctcss_ok"] and abs(end["ctcss_measured"] - 162.2) < 0.5
    assert abs(end["duration"] - 3.0) < 0.2 and abs(end["start"] - t_on) < 0.1
    assert abs(end["snr_db"] - snr) < 2
    data = np.fromfile(tmp_path / "recordings" / (end["id"] + ".sigmf-data"), "<i2")
    assert len(data) == 2 * end["iq_samples"] > 2 * 24000 * 3
    meta = json.load(open(tmp_path / "recordings" / (end["id"] + ".sigmf-meta")))
    assert meta["captures"][0]["core:frequency"] == F0
    # 2.5: one GUID, the same in all reports and in the file.
    assert {m["guid"] for _, m in out} == {meta["global"]["rino:guid"]}
    assert str(uuid.UUID(end["guid"])) == end["guid"]


@pytest.mark.parametrize("tone", [0, 156.7, 159.8, 165.5, 167.9, 100.0])
@pytest.mark.parametrize("snr", [10, 25])
def test_ignores_other_tones(tmp_path, tone, snr):
    assert run(tmp_path, tone=tone, snr=snr)[0] == []


def test_noise_only(tmp_path):
    assert run(tmp_path, snr=-60, secs=60, no_tone=True)[0] == []


def test_strong_neighbour_channel(tmp_path):
    assert run(tmp_path, snr=-60, other=0.3, no_tone=True)[0] == []


def test_mistuned_transmitter(tmp_path):
    out, _ = run(tmp_path, offset=1500)
    assert abs(out[-1][1]["offset_hz"] - 1500) < 60


def test_report_without_tone(tmp_path):
    out, _ = run(tmp_path, tone=100.0, no_tone=True)
    assert out[-1][1]["ctcss_ok"] is False and abs(out[-1][1]["ctcss_measured"] - 100) < 0.5
    out, _ = run(tmp_path, tone=0, no_tone=True)
    assert out[-1][1]["ctcss_ok"] is False


def test_config(tmp_path):
    src = open(
        os.path.join(os.path.dirname(__file__), "..", "receiver", "receiver.conf.example")
    ).read()
    src = src.replace("\ndevice =\n", "\ndevice = 00000001\n", 1).replace(
        "\ndevice =\n", "\ndevice = 00000002\n", 1
    )
    p = tmp_path / "r.conf"
    p.write_text(src)
    with pytest.raises(ConfigError, match="latitude"):
        load(p)
    good = src.replace("\nlatitude = 0.0", "\nlatitude = 41.5").replace(
        "\nlongitude = 0.0", "\nlongitude = -72.1"
    )
    p.write_text(good)
    c = load(p)
    assert [s.channels for s in c.sdrs] == [[(441625000, 162.2)], [(144610000, 162.2)]]
    p.write_text(good.replace("enabled = no", "enabled = yes"))
    assert len(load(p).sdrs) == 3
    p.write_text(good.replace("https://", "http://"))
    with pytest.raises(ConfigError, match="https"):
        load(p)
    p.write_text(good.replace("frequency = 441.625", "frequency = 441.625, 441.700", 1))
    s = load(p).sdrs[0]
    assert all(abs(f - s.center_hz) >= 20000 for f, _ in s.channels)
    p.write_text(good.replace("frequency = 441.625", "frequency = 441.625, 446.625"))
    with pytest.raises(ConfigError, match="too far apart"):
        load(p)


FAKE = """#!{py}
# Stand-in for rtl_sdr / hackrf_transfer: 1 s noise, 2 s signal, 1 s noise, then an error.
import sys; sys.path.insert(0, {rx!r})
import numpy as np
from rino_receiver.sources import synth_fm
a = sys.argv; open({log!r}, 'w').write(' '.join(a[1:]))
f, fs = int(a[a.index('-f')+1]), int(a[a.index('-s')+1])
lo = f * (1 + {crystal} / 1e6)          # where an imperfect crystal really tunes to
rng = np.random.default_rng(0)
for i in range(40):
    n = fs // 10
    x = rng.standard_normal(2*n).astype('f4').view('c8') * 0.02
    if 10 <= i < 30:
        x = x + synth_fm(n, fs, {f0} - lo, i * n, amplitude=0.05)
    v = x.view('f4') * 128
    v = np.clip(np.round(v), -128, 127).astype('i1') if {signed} else np.clip(np.round(v + 127.4), 0, 255).astype('u1')
    sys.stdout.buffer.write(v.tobytes())
sys.stdout.flush(); sys.stderr.write({err!r} + chr(10)); sys.exit(1)
"""


def fake_sdr(tmp_path, monkeypatch, driver, crystal=0.0, ppm=0.0, err="failed: gone"):
    rx = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "receiver"))
    p = tmp_path / {"rtlsdr": "rtl_sdr", "hackrf": "hackrf_transfer"}[driver]
    p.write_text(
        FAKE.format(
            py=sys.executable,
            rx=rx,
            log=str(tmp_path / "args"),
            f0=F0,
            crystal=crystal,
            signed=driver == "hackrf",
            err=err,
        )
    )
    p.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    return SDR(
        "sdr1",
        driver,
        "SER1",
        [(F0, 162.2)],
        2400000 if driver == "hackrf" else FS,
        24000,
        32.8,
        ppm,
        8.0,
        1.0,
        False,
    )


@pytest.mark.parametrize("driver", ["rtlsdr", "hackrf"])
def test_hardware_paths(tmp_path, monkeypatch, driver):
    """Runs each driver against a stand-in for its command-line program."""
    import threading
    from rino_receiver.monitor import SdrWorker

    sdr = fake_sdr(tmp_path, monkeypatch, driver, err="usb_claim_interface error -6")
    os.makedirs(tmp_path / "recordings")
    cfg = Config("T-1", "t", 1, 1, "", "", "", str(tmp_path), 0.5, 180, 7, 10, [sdr])
    out, done = [], threading.Event()
    w = SdrWorker(cfg, sdr, out.append, done.set)
    w.start()
    assert done.wait(30)
    time.sleep(1)
    w.stop()
    w.join(5)
    assert out[0]["state"] == "start" and any(m["state"] == "end" for m in out)
    end = next(m for m in out if m["state"] == "end")
    assert abs(end["ctcss_measured"] - 162.2) < 0.3 and abs(end["offset_hz"]) < 60
    assert "in use" in w.status["error"] and not w.status["ok"]
    assert "-d SER1" in (tmp_path / "args").read_text()


@pytest.mark.parametrize(
    "driver,crystal", [("rtlsdr", 55), ("rtlsdr", -70), ("hackrf", 18), ("hackrf", -20)]
)
def test_calibration(tmp_path, monkeypatch, capsys, driver, crystal):
    """The suggested ppm must match the crystal error, and must cure it when used."""
    from rino_receiver.tools import calibrate, measure_offset
    import types

    sdr = fake_sdr(tmp_path, monkeypatch, driver, crystal)
    calibrate(types.SimpleNamespace(sdrs=[sdr]), "sdr1")
    ppm = float(capsys.readouterr().out.split("ppm =")[1].split()[0])
    assert abs(ppm - crystal) < 0.6
    sdr.ppm = ppm
    assert abs(measure_offset(sdr)) < 250


@pytest.mark.parametrize(
    "text",
    [
        "-72.68045",
        "72.68045 W",
        "72 40.827 W",
        "72 40 49.62 W",
        "72\u00b040'49.62\"W",
        "W 72 40.827",
        "-72 40.827",
    ],
)
def test_gps_forms(text):
    assert abs(coordinate(text, "longitude", 180, "EW") + 72.68045) < 1e-5


@pytest.mark.parametrize(
    "text", ["72.68 N", "-72.68 W", "72 61 W", "181", "abc", "41.6 -72.7", "1 2 3 4"]
)
def test_bad_gps(text):
    with pytest.raises(ConfigError):
        coordinate(text, "longitude", 180, "EW")


def test_config_hackrf(tmp_path):
    src = open(
        os.path.join(os.path.dirname(__file__), "..", "receiver", "receiver.conf.example")
    ).read()
    src = src.replace("\ndevice =\n", "\ndevice = 00000001\n", 1).replace(
        "\ndevice =\n", "\ndevice = 00000002\n", 1
    )
    src = src.replace("\nlatitude = 0.0", "\nlatitude = 41 37.278 N").replace(
        "\nlongitude = 0.0", "\nlongitude = 72 40.827 W"
    )
    p = tmp_path / "r.conf"
    p.write_text(src.replace("enabled = no", "enabled = yes"))
    c = load(p)
    h = c.sdrs[2]
    assert abs(c.lat - 41.6213) < 1e-6 and c.lon < 0
    assert (h.driver, h.sample_rate, h.options["lna_gain"], h.options["amp"]) == (
        "hackrf",
        2400000,
        24,
        False,
    )
    p.write_text(src.replace("driver = rtlsdr", "driver = nooelec"))
    assert load(p).sdrs[0].driver == "rtlsdr"
    p.write_text(
        src.replace("enabled = no", "enabled = yes").replace("lna_gain = 24", "lna_gain = 20")
    )
    with pytest.raises(ConfigError, match="lna_gain"):
        load(p)


@pytest.mark.parametrize("count", [2, 3])
def test_all_sdrs_at_once(tmp_path, count):
    """2 or 3 SDRs on one receiver hear 70 cm and 2 m at the same moment: each is reported
    while the others are still receiving, and each gets its own complete IQ recording."""
    import threading
    from rino_receiver.monitor import SdrWorker

    os.makedirs(tmp_path / "recordings")
    plan = [("sdr1", 441_625_000, FS), ("sdr2", 144_610_000, FS), ("sdr3", 441_625_000, 2400000)][
        :count
    ]
    # The pretend signal must not lie across the edge of its period.
    while 990 < time.time() % 1000:
        time.sleep(0.5)
    now = time.time()
    opts = {
        "sim_period": "1000",
        "sim_length": "4",
        "sim_delay": str((now + 2) % 1000),
        "sim_snr": "20",
    }
    sdrs = [
        SDR(n, "sim", "", [(f, 162.2)], fs, 24000, None, 0, 8.0, 1.0, False, dict(opts))
        for n, f, fs in plan
    ]
    cfg = Config("T-1", "t", 1, 1, "", "", "", str(tmp_path), 0.5, 180, 7, 10, sdrs)
    out, lock = [], threading.Lock()

    def emit(m):
        with lock:
            out.append((time.time(), m))

    workers = [SdrWorker(cfg, s, emit, lambda: None) for s in sdrs]
    for w in workers:
        w.start()
    time.sleep(9)
    for w in workers:
        w.stop()
    for w in workers:
        w.join(5)
    starts = {m["sdr"]: t for t, m in out if m["state"] == "start"}
    ends = {m["sdr"]: (t, m) for t, m in out if m["state"] == "end"}
    assert set(starts) == set(ends) == {n for n, _, _ in plan}
    assert max(starts.values()) < min(t for t, _ in ends.values()) - 2  # truly at the same time
    for name, freq, _ in plan:
        m = ends[name][1]
        assert m["frequency"] == freq and m["ctcss_ok"] and abs(m["duration"] - 4) < 0.3
        size = os.path.getsize(tmp_path / "recordings" / (m["id"] + ".sigmf-data"))
        assert size == 4 * m["iq_samples"] and m["iq_samples"] > 24000 * 4
    assert not any(w.status["error"] and "slow" in w.status["error"] for w in workers)


def test_server_colors(tmp_path):
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "server"))
    from rino_server.config import COLORS, load as load_server

    src = open(
        os.path.join(os.path.dirname(__file__), "..", "server", "server.conf.example")
    ).read()
    p = tmp_path / "s.conf"
    p.write_text(src)
    c = load_server(p)
    assert c.colors == COLORS and c.map_style == "street"  # the file shows the true defaults
    p.write_text(
        src.replace("accent = #f56a00", "accent = #FF0000  # red")
        .replace("panel = #0b4672", "panel =")
        .replace("port = 8080", "port = 9000 # changed")
    )
    c = load_server(p)
    assert (c.colors["accent"], c.colors["panel"], c.port) == ("#ff0000", COLORS["panel"], 9000)
    for bad in ("accent = orange", "accent = #12", "accent = #fff;}", "acent = #f56a00"):
        p.write_text(src.replace("accent = #f56a00", bad))
        with pytest.raises(ValueError, match="colors"):
            load_server(p)
    p.write_text(src[: src.index("# ---", src.index("#  WEBSITE"))] + "\n[website]\ntitle = Old\n")
    assert load_server(p).colors == COLORS


# ---- phase 2: estimated areas

SITES = [
    (40.949, -73.094),
    (40.877, -72.946),
    (40.851, -73.010),
    (40.856, -73.089),
    (40.808, -73.049),
    (40.93, -72.95),
    (40.80, -72.93),
    (40.90, -73.16),
]


def _server():
    path = os.path.join(os.path.dirname(__file__), "..", "server")
    if path not in sys.path:
        sys.path.insert(0, path)


def test_areas_hold_the_transmitter():
    """The 50% and 90% areas must be about as reliable as they claim, with uneven sites."""
    _server()
    from rino_server import locate as L

    r, hits = np.random.default_rng(5), []
    while len(hits) < 120:
        d, a = 11 * np.sqrt(r.random()), 6.283 * r.random()
        la, lo = 40.87 + d * np.cos(a) / 111.2, -73.02 + d * np.sin(a) / 84.1
        lv = (
            [r.normal(45, 8) for _ in "x"][0]
            + r.normal(0, 8.5, 8)
            - 35
            * np.log10(
                np.maximum(
                    [float(L._distance_km(np.array(la), np.array(lo), *s)) for s in SITES], 0.5
                )
            )
        )
        heard = [(*s, v) for s, v in zip(SITES, lv) if v >= 8]
        if len(heard) < 3:
            continue
        e = L.estimate(heard, [(*s, 8) for s, v in zip(SITES, lv) if v < 8], 3.5, 8, 8)
        assert 0 < e["area50"] < e["area90"] and e["heard"] + e["silent"] == 8
        y = (L._merc(e["north"]) - L._merc(la)) / (L._merc(e["north"]) - L._merc(e["south"]))
        x = (lo - e["west"]) / (e["east"] - e["west"])
        inside = 0 <= x < 1 and 0 <= y < 1
        hits.append(
            int(e["rows"][int(y * len(e["rows"]))][int(x * len(e["rows"][0]))]) if inside else 0
        )
    hits = np.array(hits)
    assert np.mean(hits == 2) >= 0.5 and np.mean(hits >= 1) >= 0.9


def _reception(site, start, state="end", **kw):
    r = dict(
        id=f"{site}_{start}",
        state=state,
        sdr="sdr1",
        frequency=F0,
        start=start,
        end=start + 3,
        duration=3,
        iq_rate=24000,
        ctcss_ok=True,
        ctcss_expected=162.2,
        ctcss_measured=162.2,
        snr_db=20,
        snr_max_db=30,
        snr_avg_db=21,
        rssi_dbfs=-40,
        offset_hz=0,
        iq_samples=72000,
        lost_ms=0,
        incomplete=False,
        clock_synced=True,
        clock_error_ms=5,
        clock_jump=False,
    )
    return {**r, **kw}


def test_silent_sites(tmp_path):
    """Only sites that were really listening count as having heard nothing."""
    _server()
    from rino_server import db as store

    now = time.time()
    db = store.connect(str(tmp_path / "x.db"))

    def site(name, seen, freq=F0, ok=True, tone=162.2, lat=40.8):
        sdrs = [{"ok": ok, "channels": [{"frequency": freq, "ctcss": tone, "squelch_db": 9}]}]
        db.execute(
            "INSERT INTO receivers(site_id,token,created,name,lat,lon,last_seen,sdrs,status,appr_lat,"
            "appr_lon,appr_name) VALUES(?,?,?,?,?,?,?,?,'approved',?,?,?)",
            (name, "x", now, name, lat, -73, seen, json.dumps(sdrs), lat, -73, name),
        )

    site("HEARD", now)
    site("QUIET", now, lat=40.9)
    site("OFFLINE", now - 300)
    site("BROKEN", now, ok=False)
    site("OTHERBAND", now, freq=144_610_000)
    site("OTHERTONE", now, tone=100.0)
    site("DIED", now - 20)
    what, tx = store.save_reception(db, "HEARD", _reception("HEARD", now - 4), 1.5)
    assert what == "saved"
    heard, silent, _ = store.location_data(db, tx)
    assert heard == [(40.8, -73.0, 21)] and silent == []  # nobody has checked in since
    assert store.confirm_listener(db, "HEARD") == []  # it did hear it: nothing changes
    assert store.confirm_listener(db, "QUIET") == [tx]
    for name in ("OFFLINE", "BROKEN", "OTHERBAND", "OTHERTONE"):
        assert store.confirm_listener(db, name) == []  # was not listening
    assert store.location_data(db, tx)[1] == [(40.9, -73.0, 9)]  # DIED never checked in again
    t = store.transmissions(db)[0]
    assert t["silent"] == ["QUIET"] and t["unknown"] == ["DIED"]
    # A receiver before 1.7 sends no average, and a report hours late has no list of listeners.
    _, old = store.save_reception(
        db, "HEARD", _reception("HEARD", now - 7200, snr_avg_db=None), 1.5
    )
    assert store.location_data(db, old) == ([(40.8, -73.0, 20)], [], [])


def test_audio(tmp_path):
    """Speech band kept, CTCSS removed, pieces joined without clicks, and little memory used."""
    _server()
    import io, resource, wave
    from rino_server.audio import iq_to_wav

    for rate in (24000, 25000):
        x = synth_fm(rate * 60, rate, 300, ctcss=162.2, amplitude=0.5)
        raw = np.empty(2 * len(x), "<i2")
        raw[0::2] = x.real * 32767
        raw[1::2] = x.imag * 32767
        raw.tofile(tmp_path / "a")
        before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        w = wave.open(io.BytesIO(iq_to_wav(str(tmp_path / "a"), rate)))
        assert resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - before < 90_000
        a = np.frombuffer(w.readframes(10**9), "<i2").astype(float)
        fs = w.getframerate()
        assert abs(len(a) / fs - 60) < 0.1
        p = np.abs(np.fft.rfft(a * np.hanning(len(a)))) ** 2
        f = np.fft.rfftfreq(len(a), 1 / fs)
        assert abs(f[p.argmax()] - 1000) < 5
        assert (
            p[np.abs(f - 1000) < 60].sum() / p.sum() > 0.99 and p[f < 280].sum() / p.sum() < 1e-6
        )
    for small in (0, 1, 7):
        (tmp_path / "b").write_bytes(b"\0" * small)
        assert iq_to_wav(str(tmp_path / "b"), 24000)[:4] == b"RIFF"


# The part of the real rtl_sdr that chooses the dongle (convenience.c, verbose_device_search), without a radio.
CHOOSER = """#!{python}
import os, re, sys, time
serials = [s for s in open({list!r}).read().split("\\n") if s]
want = sys.argv[sys.argv.index("-d") + 1] if "-d" in sys.argv else "0"
if not serials:
    sys.exit("No supported devices found.")
print(f"Found {{len(serials)}} device(s):", file=sys.stderr)
for i, s in enumerate(serials):
    print(f"  {{i}}:  Realtek, RTL2838UHIDIR, SN: {{s}}", file=sys.stderr)
number = re.fullmatch(r"0[xX][0-9a-fA-F]+|0[0-7]*|[1-9][0-9]*", want)
n = int(want, 16 if want[:2].lower() == "0x" else 8 if want[0] == "0" else 10) if number else -1
if not 0 <= n < len(serials):
    n = next((i for i, s in enumerate(serials) if s == want), next((i for i, s in enumerate(serials) if s.startswith(want)), -1))
if n < 0:
    sys.exit("No matching devices found.")
while True:
    os.write(1, bytes([10 * (n + 1)]) * 48000); time.sleep(.05)
"""


@pytest.mark.parametrize(
    "serials",
    [
        ["00000001"],
        ["70CM0001", "2M000001"],
        ["00000001", "00000002"],
        ["00000002", "00000001"],
        ["00000003", "00000002", "00000001"],
        ["1", "0"],
        ["0x1", "2"],
        ["77771111153705700", "09022796"],
        ["NESDR 7", "NESDR 77", "7"],
        ["0", "00000000"],
        ["A-b_c.9", "00000001"],
        ["3f2504e0", "9b2d1f0a"],
        ["3f2504e0-4f89-41d3-9a0c-0305e82c3301", "3f2504e0-4f89-41d3-9a0c-0305e82c3302"],
    ],
)
def test_every_serial_number_opens_its_own_dongle(tmp_path, monkeypatch, serials):
    """2.1.1: rtl_sdr took serial numbers of digits for a place in its list, and opened another dongle."""
    from rino_receiver.sources import RtlSdr, SourceError

    (tmp_path / "list").write_text("\n".join(serials))
    p = tmp_path / "rtl_sdr"
    p.write_text(CHOOSER.format(python=sys.executable, list=str(tmp_path / "list")))
    p.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")

    def opened(serial):
        s = RtlSdr(
            SDR("sdr1", "rtlsdr", serial, [(F0, 162.2)], FS, 24000, None, 0, 8.0, 1.0, False), 2400
        )
        try:
            return serials[s.read()[0] // 10 - 1]
        finally:
            s.close()

    assert [opened(s) for s in serials] == serials
    with pytest.raises(
        SourceError,
        match="no RTL-SDR with the serial number 00000009 is connected. Connected: "
        + re.escape(serials[0]),
    ):
        opened("00000009")
    (tmp_path / "list").write_text("\n".join([*serials, serials[0]]))
    with pytest.raises(SourceError, match="2 RTL-SDRs have the serial number"):
        opened(serials[0])


def test_261_a_single_dongle_is_used_whatever_its_name(tmp_path, monkeypatch, caplog):
    """The settings still have the old serial number, or one that the dongle never stored."""
    from rino_receiver.sources import RtlSdr, SourceError

    here = [(0, "3f2504e0")]
    monkeypatch.setattr(RtlSdr, "connected", classmethod(lambda cls: here))
    guid = "9b2d1f0a-5a3c-4c55-8f2e-3f1f3c0d9a11"
    for old in ("70CM0001", guid, "00000001"):
        assert RtlSdr.find(old, True) == "0"
    assert "serial number 3f2504e0" in caplog.text and "--setup" in caplog.text
    # With several in the settings or connected, nothing is guessed: it could be the wrong antenna.
    with pytest.raises(SourceError, match="never stored"):
        RtlSdr.find(guid, False)
    here.append((1, "2M"))
    with pytest.raises(SourceError, match="3f2504e0, 2M"):
        RtlSdr.find("70CM0001", True)
    # The settings know whether there is one or more. One that is turned off counts too.
    from rino_receiver.config import load

    site = "[site]\nid = S-1\nlatitude = 1\nlongitude = 1\n[server]\nurl = https://x.example\ntoken = "
    site += "t" * 43 + f"\n[recording]\ndirectory = {tmp_path}\n"
    one = "[sdr{}]\ndriver = {}\ndevice = {}\nenabled = {}\nfrequency = 441.625\nctcss = 162.2\n"
    for more, alone in (
        ("", True),
        (one.format(2, "hackrf", "b", "yes"), True),
        (one.format(2, "rtlsdr", "b", "yes"), False),
        (one.format(2, "rtlsdr", "b", "no"), False),
    ):
        (tmp_path / "c.conf").write_text(site + one.format(1, "rtlsdr", guid, "yes") + more)
        first = load(str(tmp_path / "c.conf")).sdrs[0]
        assert (first.device, first.alone) == (guid, alone)
