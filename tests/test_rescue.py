"""Tests of 3.4: a lost SDR comes back without a person."""

import json, os, sys, threading, time, types
import pytest
import test_receiver  # finds the receiver's code
from rino_receiver import config, monitor, rescue, sources, status
from test_server_hardening import Site  # noqa: F401 - finds the server's code
from rino_server import checks, health


class World:
    """Pretend SDRs, a pretend clock, and a service that can be started again."""

    def __init__(self, path, n=1, monkeypatch=None):
        self.path, self.t, self.runs, self.asked = path, 1000.0, 0, []
        self.sdrs = [
            types.SimpleNamespace(name=f"sdr{i}", driver="rtlsdr", device=f"S{i}")
            for i in range(n)
        ]
        self.cfg = types.SimpleNamespace(
            rec_dir=str(path), recover=True, recover_reboot=True, recover_pauses=(1.0, 6.0, 24.0)
        )
        self.ok = [True] * n
        self.start()

    def start(self):
        """Starts the service, or starts it again."""
        self.workers = [
            types.SimpleNamespace(sdr=s, status={"ok": False}, on_air=False) for s in self.sdrs
        ]
        self.r = rescue.Rescue(
            self.cfg,
            types.SimpleNamespace(workers=self.workers),
            lambda: self.done.append("restart"),
            lambda: self.t,
            lambda: self.t + 1.8e9,
        )
        self.done = []
        self.r.ask = lambda wish: (
            self.asked.append((self.t, wish["what"])),
            self.done.append(wish["what"]),
        )

    def go(self, seconds, step=5):
        """Lets time pass. Returns what was done, with the time since the beginning."""
        out, end, begin = [], self.t + seconds, self.t
        while self.t < end:
            self.t += step
            for w, ok in zip(self.workers, self.ok):
                w.status["ok"] = ok
            self.r.step()
            for what in self.done:
                out.append((what, round((self.t - begin) / 60, 1)))
            again = "restart" in self.done or "reboot" in self.done
            self.done.clear()
            if again:
                self.start()
        return out


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(rescue, "place", lambda sdr, root="/sys": "1-1." + sdr.name[-1:])
    return lambda n=1: World(tmp_path, n)


def test_one_sdr_restarts_then_reboots_with_growing_pauses(world):
    w = world()
    assert w.go(600) == []
    w.ok = [False]
    done = w.go(3 * 86400, 10)
    restarts = [t for what, t in done if what == "restart"]
    reboots = [t / 60 for what, t in done if what == "reboot"]
    assert len(restarts) == 7 and 1.9 < restarts[0] < 3 and 50 < restarts[-1] < 65
    assert 1 < reboots[0] < 1.4  # hours
    gaps = [b - a for a, b in zip(reboots, reboots[1:])]
    assert 1 <= gaps[0] < 1.3 and 6 <= gaps[1] < 6.3 and all(24 <= g < 24.3 for g in gaps[2:])
    assert done[0][0] == "usb" and done[0][1] < 1  # the USB port comes first
    i = w.r.info()
    assert i["recovery_whole"] and i["recovery_restarts"] == 7 and i["recovery_month"] == 7
    assert "still no SDR works" in rescue.words(i)


def test_counting_goes_on_until_it_worked_for_an_hour(world):
    w = world()
    w.go(60)
    w.ok = [False]
    w.go(700)
    assert w.r.info()["recovery_restarts"] == 2
    w.ok = [True]
    w.go(3000)
    assert w.r.info()["recovery_restarts"] == 2 and not w.r.info()["recovery_whole"]
    w.go(900)
    i = w.r.info()
    assert i["recovery_restarts"] == 0 and i["recovery_month"] == 2 and rescue.words(i) == ""


def test_an_sdr_that_keeps_dropping_off_is_reported(world):
    w = world()
    w.go(60)
    for _ in range(7):  # it comes back each time before a restart
        w.ok = [False]
        w.go(60)
        w.ok = [True]
        w.go(300)
    i = w.r.info()
    assert i["recovery_losses"] == 7 and i["recovery_restarts"] == 0
    assert "lost 7 times" in rescue.words(i)


def test_with_two_sdrs_one_restart_between_two_signals(world):
    w = world(2)
    w.go(60)
    w.ok = [True, False]
    w.workers[0].on_air = True
    assert [d for d, _ in w.go(1200)] == ["usb", "usb", "usb"][: 1 + 1200 // 540]
    w.workers[0].on_air = False
    done = [d for d, _ in w.go(86400, 10)]
    assert done.count("restart") == 1 and "reboot" not in done
    i = w.r.info()
    assert not i["recovery_whole"] and i["recovery_tried"] == 1 and i["recovery_restarts"] == 0
    # Both lost: now it counts as with one.
    w.ok = [False, False]
    done = [d for d, _ in w.go(2 * 3600, 10)]
    assert done.count("restart") == 7 and "reboot" in done


def test_what_never_worked_or_only_starts_is_no_loss(world):
    w = world()
    w.ok = [False]
    assert w.go(86400, 30) == []
    w = world()
    w.go(60)
    w.start()
    w.ok = [False]
    w.go(10)
    assert not w.r.info()["recovery_whole"]


def test_nothing_restarts_if_it_cannot_be_counted(world, monkeypatch):
    w = world()
    w.go(60)
    w.ok = [False]

    def full(path, obj):
        raise OSError("no space")

    monkeypatch.setattr(rescue, "write", full)
    assert {d for d, _ in w.go(86400, 30)} <= {"usb"}


def test_it_can_be_turned_off(world):
    w = world()
    w.go(60)
    w.cfg.recover_reboot = False
    w.ok = [False]
    done = [d for d, _ in w.go(86400, 30)]
    assert done.count("restart") == 7 and "reboot" not in done
    w.cfg.recover = False
    w.start()
    assert w.go(86400, 30) == [] and "turned off" in rescue.words(
        {**w.r.info(), "recovery_whole": True}
    )


def test_a_refused_reboot_is_not_counted(world, monkeypatch):
    w = world()
    w.go(60)
    w.ok = [False]
    w.r.notes["restarts"] = 7
    real = w.start
    w.start = lambda: None  # the computer goes on running
    w.go(200)
    assert w.r.info()["recovery_reboots"] == 1
    w.go(600)
    assert w.r.info()["recovery_reboots"] == 1  # asked again, and only one is counted
    assert [what for _, what in w.asked].count("reboot") == 2
    w.start = real


def test_damaged_notes_do_no_harm(world, tmp_path):
    w = world()
    for bad in ("", "[]", '{"restarts": "x", "log": 5, "worked": null}'):
        (tmp_path / "rescue").mkdir(exist_ok=True)
        (tmp_path / "rescue" / "state.json").write_text(bad)
        w.start()
        w.go(30)
        assert w.r.info()["recovery_restarts"] == 0


# ---- as root ----


def kernel(root, port="1-1.2", vendor="0bda", product="2838"):
    """Makes the files by which Linux shows a USB device and its port."""
    d = root / "bus/usb/devices"
    (d / port).mkdir(parents=True)
    for k, v in (
        ("idVendor", vendor),
        ("idProduct", product),
        ("serial", "S0"),
        ("authorized", "1"),
    ):
        (d / port / k).write_text(v)
    hub, _, n = port.rpartition(".")
    p = d / f"{hub}:1.0/{hub}-port{n}" if hub else d / f"1-0:1.0/usb1-port{port[2:]}"
    p.mkdir(parents=True)
    (p / "disable").write_text("0")
    return p


@pytest.mark.parametrize("port", ["1-1.2", "1-2"])
def test_a_usb_port_is_turned_off_and_on(tmp_path, monkeypatch, port):
    p = kernel(tmp_path, port)
    seen = []
    monkeypatch.setattr(rescue.time, "sleep", lambda s: seen.append((p / "disable").read_text()))
    assert "off and on" in rescue.switch(port, str(tmp_path))
    assert seen == ["1"] and (p / "disable").read_text() == "0"
    # Older kernels
    monkeypatch.setattr(rescue.time, "sleep", lambda s: None)
    (p / "disable").unlink()
    assert "connected it again" in rescue.switch(port, str(tmp_path))
    assert rescue.place(types.SimpleNamespace(driver="rtlsdr", device="S0"), str(tmp_path)) == port


def test_only_the_port_of_an_sdr_can_be_reset(tmp_path):
    kernel(tmp_path, "1-1.3", "0951", "1666")  # a USB stick
    for bad in ("1-1.3", "../../x", "1-1.3/../1-1.2", "", None, 5, "usb1", "1-9.9"):
        with pytest.raises(ValueError):
            rescue.switch(bad, str(tmp_path))


def wish(**kw):
    return {"up": time.monotonic(), **kw}


def test_root_decides_by_the_settings(monkeypatch):
    ran = []
    monkeypatch.setattr(rescue.subprocess, "run", lambda *a, **k: ran.append(a[0]))
    monkeypatch.setattr(rescue, "BOOT_S", 0)
    monkeypatch.setattr(rescue, "installing", lambda: False)
    cfg = types.SimpleNamespace(recover=True, recover_reboot=True)
    assert "restarting" in rescue.carry_out(cfg, wish(what="reboot"))
    assert ran == [["systemctl", "reboot"]]
    for c, w in (
        ((True, False), wish(what="reboot")),
        ((False, True), wish(what="reboot")),
        ((True, True), {"what": "reboot", "up": time.monotonic() - 500}),
        ((True, True), {"what": "reboot", "up": time.monotonic() + 500}),
        ((True, True), wish(what="rm -rf")),
    ):
        with pytest.raises(ValueError):
            rescue.carry_out(types.SimpleNamespace(recover=c[0], recover_reboot=c[1]), w)
    monkeypatch.setattr(rescue, "installing", lambda: True)
    with pytest.raises(ValueError, match="installed"):
        rescue.carry_out(cfg, wish(what="reboot"))
    monkeypatch.setattr(rescue, "installing", lambda: False)
    monkeypatch.setattr(rescue, "BOOT_S", 1e12)
    with pytest.raises(ValueError, match="started only"):
        rescue.carry_out(cfg, wish(what="reboot"))
    assert len(ran) == 1


def test_a_link_instead_of_the_wish_is_not_followed(tmp_path, capsys):
    conf = tmp_path / "receiver.conf"
    conf.write_text(
        "[site]\nid = A-1\nlatitude = 40\nlongitude = -73\n[server]\nurl = https://x.example\ntoken = t\n"
        f"[recording]\ndirectory = {tmp_path}\n[recovery]\nreboot = no\n"
        "[sdr1]\ndriver = sim\nfrequency = 441.625\nctcss = 162.2\n"
    )
    (tmp_path / "rescue").mkdir()
    (tmp_path / "secret").write_text('{"up": 1, "what": "TOP-SECRET"}')
    os.symlink(tmp_path / "secret", tmp_path / "rescue" / "ask.json")
    assert rescue.main(["--conf", str(conf)]) == 1 and "SECRET" not in capsys.readouterr().out
    os.unlink(tmp_path / "rescue" / "ask.json")
    rescue.write(str(tmp_path / "rescue" / "ask.json"), wish(what="reboot"))
    assert rescue.main(["--conf", str(conf)]) == 1 and "reboot = no" in capsys.readouterr().out


@pytest.mark.parametrize("pauses", ["0", "x", "1, 9999"])
def test_wrong_pauses_are_named(tmp_path, pauses):
    conf = tmp_path / "receiver.conf"
    conf.write_text(
        "[site]\nid = A-1\nlatitude = 40\nlongitude = -73\n[server]\nurl = https://x.example\ntoken = t\n"
        f"[recovery]\nreboot_pause_hours = {pauses}\n[sdr1]\ndriver = sim\nfrequency = 441.625\nctcss = 162.2\n"
    )
    with pytest.raises(config.ConfigError, match="reboot_pause_hours"):
        config.load(str(conf))


# ---- faults that were hidden ----


def worker(tmp_path, monkeypatch, source):
    conf = tmp_path / "receiver.conf"
    conf.write_text(
        "[site]\nid = A-1\nlatitude = 40\nlongitude = -73\n[server]\nurl = https://x.example\ntoken = t\n"
        f"[recording]\ndirectory = {tmp_path}\n[sdr1]\ndriver = sim\nfrequency = 441.625\nctcss = 162.2\n"
    )
    cfg = config.load(str(conf))
    monkeypatch.setattr(monitor, "BufferedSource", source)
    return monitor.SdrWorker(cfg, cfg.sdrs[0], lambda r: None, lambda: None)


def test_an_sdr_that_sends_one_value_counts_as_lost(tmp_path, monkeypatch):
    class Dead:
        """Goes on sending the same value."""

        lost = dropped = 0

        def __init__(self, cfg, n):
            self.n, self.t = n, 0.0

        def read(self):
            self.t += 0.5
            return self.t, test_receiver.np.full(self.n, 0j, test_receiver.np.complex64)

        def close(self):
            pass

    w = worker(tmp_path, monkeypatch, Dead)
    with pytest.raises(sources.SourceError, match="same value"):
        w._receive()
    assert not w.status["ok"]


def test_an_sdr_that_hangs_while_closing_is_shown_as_lost(tmp_path, monkeypatch):
    shut = threading.Event()

    class Hangs:
        """Stops sending, and cannot be closed."""

        lost = dropped = 0

        def __init__(self, cfg, n):
            pass

        def read(self):
            raise sources.SourceError("no samples from the SDR for 10 seconds")

        def close(self):
            shut.wait(5)

    w = worker(tmp_path, monkeypatch, Hangs)
    w.status["ok"] = True
    w.start()
    end = time.time() + 3
    while w.status["ok"] and time.time() < end:
        time.sleep(0.02)
    assert not w.status["ok"] and "no samples" in w.status["error"]
    w.stop()
    shut.set()


def test_a_program_that_cannot_be_ended_does_not_stop_everything(monkeypatch):
    class Stuck:
        """A process in the USB driver."""

        stdout = types.SimpleNamespace(read=lambda n: b"")

        def terminate(self):
            pass

        kill = terminate

        def wait(self, timeout=None):
            assert timeout, "this would wait for ever"
            raise sources.subprocess.TimeoutExpired("rtl_sdr", timeout)

    s = sources.RtlSdr.__new__(sources.RtlSdr)
    s.proc = Stuck()
    s.close()


# ---- what people see ----


def test_the_alerts(world):
    h = {
        "recovery": True, "recovery_whole": True, "recovery_since": time.time() - 600, "recovery_restarts": 2,
        "recovery_limit": 7, "recovery_losses": 1, "recovery_month": 3, "recovery_reboots": 1,
        "recovery_resets": 4, "recovery_tried": 0,
    }  # fmt: skip
    bad = {"name": "sdr1", "ok": False, "error": "gone"}
    good = {"name": "sdr2", "ok": True, "error": None}
    a = health.sdr_alerts("A-1", [bad], h)
    assert "2 of 7 restarts" in a[0] and "10 minutes" in a[0] and not a[0].startswith("URGENT")
    a = health.sdr_alerts("A-1", [bad], {**h, "recovery_restarts": 7})
    assert a[0].startswith("URGENT: A-1") and "restarted 7 times" in a[0]
    a = health.sdr_alerts("A-1", [good], {**h, "recovery_whole": False, "recovery_losses": 8})
    assert a[0].startswith("URGENT") and "works again" in a[0]
    a = health.sdr_alerts("A-1", [bad, good], {**h, "recovery_whole": False, "recovery_tried": 1})
    assert len(a) == 2 and "1 of 2 go on" in a[1]
    assert (
        health.sdr_alerts("A-1", [good], {**h, "recovery_whole": False, "recovery_restarts": 0})
        == []
    )
    assert health.sdr_alerts("A-1", [bad], {}) == ["A-1 sdr1: gone."]  # a receiver before 3.4
    # The server takes exactly what the client says.
    w = world()
    w.go(60)
    beat = {"time": time.time(), "lat": 40.0, "lon": -73.0, "sdrs": [], "health": w.r.info()}
    kept = checks.heartbeat(beat, "A-1", time.time())["health"]
    assert {k: kept[k] for k in w.r.info()} == w.r.info()
    assert "of 7" in "".join(status.recovery(h)) and status.recovery({}) == []
