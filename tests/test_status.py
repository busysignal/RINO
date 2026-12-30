"""2.0.2: the status page of a client."""

import json, os, ssl, threading, urllib.error, urllib.request
import pytest
import test_receiver  # noqa: F401 - finds the receiver's code
from rino_receiver import config, status
from rino_receiver.config import ConfigError
from rino_receiver.remote import Remote, Runner
from rino_receiver.uplink import Uplink

CONF = """[site]
id = SECRET-7
name = <b>Hill & Co</b>
latitude = 40.81234
longitude = -73.04321
status_port = {port}
{more}
[server]
url = https://rino.example.org
token = the-secret-token
[recording]
directory = {dir}
[sdr1]
driver = sim
frequency = 441.625, 441.700
ctcss = 162.2
squelch_db = 9
[sdr2]
driver = sim
frequency = 144.610
ctcss = 100
"""


class Radio:
    """Stands in for a running SDR."""

    def __init__(self, cfg, sdr):
        self.status = {
            "name": sdr.name,
            "driver": sdr.driver,
            "ok": sdr.name == "sdr1",
            "noise_dbfs": -50.1,
            "error": None if sdr.name == "sdr1" else "unplugged <script>",
            "lost_ms": 0,
        }

    start = stop = lambda self: None

    def join(self, timeout=None):
        pass


def client(tmp_path, port=0, more=""):
    path = tmp_path / "receiver.conf"
    path.write_text(CONF.format(port=port or 18443, dir=tmp_path, more=more))
    os.makedirs(tmp_path / "recordings", exist_ok=True)
    remote = Remote(str(path))
    cfg = remote.cfg
    cfg.status_port = port
    runner = Runner(Radio)
    runner.start(cfg)
    uplink = Uplink(cfg, runner.status, remote)
    return cfg, runner, uplink, remote


@pytest.fixture
def site(tmp_path):
    parts = client(tmp_path)
    web = status.start(*parts)
    yield web, parts, f"https://127.0.0.1:{web.server_port}"
    web.shutdown()
    web.server_close()


def fetch(url, method="GET"):
    trust = ssl.create_default_context()
    trust.check_hostname, trust.verify_mode = False, ssl.CERT_NONE
    get = urllib.request.build_opener(
        urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=trust)
    )
    with get.open(urllib.request.Request(url, method=method), timeout=10) as r:
        return r.status, r.headers, r.read().decode()


def test_shows_settings_and_nothing_secret(site):
    web, (cfg, runner, uplink, remote), url = site
    uplink._set_online(True)
    uplink.deployment = "RINO W2DQ"
    uplink.send({"sdr": "sdr1", "frequency": 441625000, "state": "start"})
    code, headers, text = fetch(url + "/")
    assert code == 200 and "default-src 'none'" in headers["Content-Security-Policy"]
    for part in (
        "Connected",
        "<i>W2DQ</i>",
        "Copyright 2026-2027 Suffolk County Radio Club",
        '/about">About RINO</a>',
        "1 of 2 working",
        "441.6250 MHz",
        "441.7000 MHz",
        "144.6100 MHz",
        "162.2 Hz",
        "9 dB above noise",
        "Receiving now",
        "Temperature",
        "&lt;b&gt;Hill &amp; Co",
        "unplugged &lt;script&gt;",
    ):
        assert part in text, part
    data = json.loads(fetch(url + "/status.json")[2])
    assert (data["sdrs_set_up"], data["sdrs_working"], data["connection"]["connected"]) == (
        2,
        1,
        True,
    )
    assert (
        data["sdrs"][0]["channels"][0]["receiving"]
        and not data["sdrs"][0]["channels"][1]["receiving"]
    )
    for t in (text, json.dumps(data)):
        for private in ("the-secret-token", "40.8123", "73.0432"):
            assert private not in t, private
    assert "<script" not in text
    uplink.send({"sdr": "sdr1", "frequency": 441625000, "state": "end", "end": 1.0})
    uplink._set_online(False, "no route")
    text = fetch(url + "/")[2]
    assert "Receiving now" not in text and "Not connected" in text and "no route" in text


def test_only_reading(site):
    for path, method, code in (
        ("/etc/passwd", "GET", 404),
        ("/../receiver.conf", "GET", 404),
        ("/", "POST", 501),
    ):
        with pytest.raises(urllib.error.HTTPError) as e:
            fetch(site[2] + path, method)
        assert e.value.code == code
    assert fetch(site[2] + "/", "HEAD")[2] == ""
    with pytest.raises((urllib.error.URLError, OSError)):  # never without TLS
        urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
            site[2].replace("https", "http"), timeout=5
        )
    assert fetch(site[2] + "/")[0] == 200


def test_only_local_visitors(tmp_path, site):
    web = site[0]
    for a, ok in (
        ("127.0.0.1", 1),
        ("::1", 1),
        ("::ffff:192.168.7.9", 1),
        ("10.1.2.3", 1),
        ("172.31.0.1", 1),
        ("fe80::1%eth0", 1),
        ("172.32.0.1", 0),
        ("8.8.8.8", 0),
        ("::ffff:8.8.8.8", 0),
        ("2600::1", 0),
        ("100.64.0.1", 0),
    ):
        assert web.allowed(a) == bool(ok), a
    path = tmp_path / "c.conf"

    def load(more):
        path.write_text(CONF.format(port=8443, dir=tmp_path, more=more))
        return config.load(str(path))

    web.networks = load("status_allow = 192.168.10.0/24, 10.0.0.5").status_allow
    assert web.allowed("192.168.10.9") and web.allowed("10.0.0.5") and not web.allowed("127.0.0.1")
    with pytest.raises((urllib.error.URLError, OSError)):
        fetch(site[2] + "/")
    for wrong in ("0.0.0.0/0", "8.8.8.0/24", "2000::/3", "everybody"):
        with pytest.raises(ConfigError):
            load("status_allow = " + wrong)
    assert not load("status_page = no").status_page


def test_room_is_given_back(site):
    threads = [threading.Thread(target=lambda: fetch(site[2] + "/status.json")) for _ in range(8)]
    for _ in range(5):
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        threads = [
            threading.Thread(target=lambda: fetch(site[2] + "/status.json")) for _ in range(8)
        ]
    assert fetch(site[2] + "/")[0] == 200


def test_a_port_in_use_does_not_stop_the_receiver(tmp_path, site):
    (tmp_path / "2").mkdir()
    assert status.start(*client(tmp_path / "2", site[0].server_port)) is None


def test_temperature(tmp_path):
    def sensor(folder, name, kind, value, file="temp"):
        d = tmp_path / "class" / folder / name
        d.mkdir(parents=True)
        (d / ("type" if folder == "thermal" else "name")).write_text(kind + "\n")
        (d / file).write_text(value)

    assert status.temperature(str(tmp_path)) is None
    sensor("hwmon", "hwmon0", "nvme", "71000", "temp1_input")
    assert status.temperature(str(tmp_path)) == 71.0
    sensor("thermal", "thermal_zone0", "cpu-thermal", "48312")
    assert status.temperature(str(tmp_path)) == 48.3  # the processor, not the hotter disk
