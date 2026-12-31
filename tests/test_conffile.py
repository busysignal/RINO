"""2.7: settings files stay complete, and nothing that somebody set is ever lost."""

import importlib
import json
import os
import re
import subprocess
import sys

import pytest

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path[:0] = [os.path.join(ROOT, "receiver"), os.path.join(ROOT, "server")]
from rino_receiver import config as client  # noqa: E402
from rino_receiver import conffile  # noqa: E402

try:
    from rino_server import config as server
except ImportError:  # Ubuntu 22.04 is only for receivers
    server = None

# 3.2: "mobile" is the settings file of a mobile client. The program is the same.
SIDES = [("receiver", client), ("mobile", client)] + ([("server", server)] if server else [])


def text_of(side, end="example"):
    """Reads one of the files that come with a side."""
    folder = "receiver" if side == "mobile" else side
    with open(os.path.join(ROOT, folder, f"{side}.conf.{end}"), encoding="utf-8") as fh:
        return fh.read()


def usable(side, text):
    """Fills in what every site must set, so that the file can be loaded."""
    if side != "server":
        text = re.sub(r"^latitude = .*", "latitude = 41.5", text, flags=re.M)
        text = re.sub(r"^longitude = .*", "longitude = -72.5", text, flags=re.M)
        if text.count("\ndevice =\n") > 1:
            text = text.replace("\ndevice =\n", "\ndevice = A1\n", 1)
    return text


def settings(module, tmp_path, text):
    """Loads a text, and returns all settings that count."""
    found = conffile.state(module.load, str(tmp_path / "x.conf"), text)
    assert not found[1], found[0]
    return found[0]


def merged(side, module, old, **more):
    """Merges an old file into the example of now."""
    return conffile.merge(
        text_of(side), old, json.loads(text_of(side, "known")), module.MISSING, **more
    )


def options(text):
    """Returns {(section, name): (whether it is turned off, value)}."""
    out, section = {}, ""
    for line in text.splitlines():
        head, option = conffile.HEAD.match(line), conffile.LINE.match(line)
        if head:
            section = head[1]
        elif option and section:
            assert (section, option[2]) not in out, f"twice: [{section}] {option[2]}"
            out[section, option[2]] = bool(option[1]), option[3].strip()
    return out


def test_both_sides_have_the_same_program():
    with open(conffile.__file__) as a:
        with open(os.path.join(ROOT, "server/rino_server/conffile.py")) as b:
            assert a.read() == b.read()


@pytest.mark.parametrize("side,module", SIDES)
def test_every_option_is_in_the_file_with_an_explanation(side, module):
    """An option that the program knows and the file does not show must stop a release."""
    text = text_of(side)
    shown = {conffile.sample(*key) for key in options(text)}
    known = {f"{s}.{n}" for s, names in module.KNOWN.items() for n in names.split()}
    # Up to 1.8 one could turn the login off. The program only still says that it does not count.
    elsewhere = {"access.login_required"}
    if side == "receiver":  # 3.2: a fixed client has no GPS, and says where these are explained
        assert "mobile.conf.example" in text
        elsewhere |= {k for k in known if k.startswith(("gps.", "trail."))}
    if side == "mobile":
        elsewhere |= {"site.latitude", "site.longitude"}
    assert known - shown <= elsewhere
    assert shown <= known
    # Something is said about each: right above it, or above the group that it belongs to.
    section, said = "", ""
    for line in text.splitlines():
        option = conffile.LINE.match(line)
        if conffile.HEAD.match(line):
            section, said = line, ""
        elif option:
            assert said or section in ("[sdr2]", "[sdr3]"), f"{section} {line}"
        elif line.startswith("# ") and "----" not in line:
            said = line


@pytest.mark.parametrize("side,module", SIDES)
def test_what_is_shown_as_default_is_the_default(side, module, tmp_path):
    """The value after a # is what the program uses without the line."""
    text = usable(side, text_of(side))
    before = settings(module, tmp_path, text)
    every = "\n".join(
        line[1:] if conffile.LINE.match(line) and line[0] == "#" else line
        for line in text.splitlines()
    )
    after = settings(module, tmp_path, every)
    for s in [*(before.get("sdrs") or []), *(after.get("sdrs") or [])]:
        s.options = {}
    assert before == after and before["tuned"] == {}
    # And the other way round: nearly all lines can be left out.
    for (section, name), (off, value) in options(text).items():
        key = conffile.sample(section, name)
        needed = ("site.id", "site.latitude", "site.longitude", "server.url", "server.token")
        needed += ("sdr.frequency", "sdr.ctcss", "sdr.device", "sdr.enabled", "sdr.driver")
        if side == "mobile":  # what makes it a mobile one
            needed += ("gps.enabled", "upload.cellular", "upload.daily_limit_gb")
        if off or key in needed or key in module.MISSING:
            continue
        less = re.sub(rf"(?ms)(^\[{section}\]$.*?)^{name} *=[^\n]*\n", r"\1", text, count=1)
        assert less != text, key
        found = settings(module, tmp_path, less)
        for s in found.get("sdrs") or []:
            s.options = {}
        assert found == before, key


@pytest.mark.parametrize("side,module", SIDES)
def test_each_option_reaches_the_program(side, module, monkeypatch):
    """The table names real constants, with their real values."""
    package = "rino_server" if side == "server" else "rino_receiver"
    for (section, name), (mod, constant, default, lo, hi, factor) in module.TUNED.items():
        where = importlib.import_module(f"{package}.{mod}")
        real = default if factor is None else default * factor
        assert getattr(where, constant) == real, constant
        monkeypatch.setattr(where, constant, real)  # so that it is put back afterwards
        new = "https://example.org/x" if factor is None else str(type(default)(hi))
        ask = lambda s, n, new=new, key=(section, name): new if (s, n) == key else ""
        values = conffile.tuned(ask, module.TUNED)
        conffile.use(package, values)
        assert getattr(where, constant) == (new if factor is None else type(factor)(hi * factor))
        assert values, name
        for wrong in ("x", "nan", str(hi + 1), str(lo - 1)):
            with pytest.raises(ValueError, match=name):
                conffile.tuned(
                    lambda s, n, w=wrong, k=(section, name): w if (s, n) == k else "", module.TUNED
                )


def versions():
    """All released versions, if this clone has their tags."""
    out = subprocess.run(["git", "tag"], cwd=ROOT, capture_output=True, text=True).stdout.split()
    return [t for t in out if re.fullmatch(r"v\d+\.\d+\.\d+(-phase1)?", t)]


@pytest.mark.parametrize("side,module", SIDES)
def test_files_of_all_earlier_versions(side, module, tmp_path):
    """The example of each version, with some values changed, becomes complete and means the same."""
    if not versions():
        pytest.skip("no tags in this clone")
    now = options(text_of(side))
    for tag in versions():
        if side == "mobile" and tuple(int(x) for x in tag[1:].split("-")[0].split(".")) < (
            3,
            2,
            0,
        ):
            continue  # there were none
        old = subprocess.run(
            [
                "git",
                "show",
                f"{tag}:{'server' if side == 'server' else 'receiver'}/{side}.conf.example",
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
        ).stdout
        old = usable(side, old)
        for a, b in (
            ("circle_miles = 10", "circle_miles = 4"),
            ("squelch_db = 8", "squelch_db = 9.5  # hill"),
        ):
            old = old.replace(a, "# Bob: do not touch\n" + b)
        new, news = merged(side, module, old)
        before, after = settings(module, tmp_path, old), settings(module, tmp_path, new)
        assert before == after, tag
        have = options(new)
        assert set(now) <= set(have), tag
        for key, (off, value) in options(old).items():
            if not off:
                assert have[key] == (False, value), (tag, key)
        assert new.count("# Bob: do not touch") == old.count("# Bob: do not touch"), tag
        # RINO's own explanations of earlier versions do not pile up.
        own = [line for line in new.splitlines() if not line.startswith(conffile.NOTE)]
        assert len(own) < len(text_of(side).splitlines()) + 25, tag
        # What is new was not there before, and is turned off.
        for n in news:
            key = n["section"], n["name"]
            assert have[key][0] is (n["kind"] == "new"), (tag, key)
        # The second time there is nothing left to do or to ask.
        again, more = merged(side, module, new)
        assert again == new and more == [], tag


def test_own_things_stay(tmp_path):
    old = """; my file
# Installed by Alice
[site]
id = N-1
name = Hill   # the old name was Hut
latitude = 41 30 N
longitude = 72 30 W
[server]
# ask Carol for a new one
token = abc=def=%x
url: https://x.example
[sdr4]
driver = hackrf
frequency = 441.625, 441.7
ctcss = 162.2
lna_gain = 16
favourite = 1
# the attic
"""
    new, news = merged("receiver", client, old)
    a, b = settings(client, tmp_path, old), settings(client, tmp_path, new)
    assert a == b and [s.name for s in b["sdrs"]] == ["sdr4"]
    for line in ("; my file", "# Installed by Alice", "# ask Carol for a new one", "# the attic"):
        assert new.count(line) == 1
    for line in ("token = abc=def=%x", "name = Hill   # the old name was Hut", "favourite = 1"):
        assert f"\n{line}\n" in new
    # SDRs that this site never had are turned off, and nobody is asked about them.
    assert options(new)["sdr1", "enabled"] == (False, "no")
    assert not [n for n in news if n["section"].startswith("sdr")]
    assert merged("receiver", client, new) == (new, [])


def test_a_missing_line_is_not_given_another_meaning(tmp_path):
    """The example says gain = 32.8, but without the line the program uses auto."""
    old = usable("receiver", text_of("receiver")).replace("gain = 32.8\n", "", 1)
    assert settings(client, tmp_path, old)["sdrs"][0].gain is None
    new, news = merged("receiver", client, old)
    assert settings(client, tmp_path, new)["sdrs"][0].gain is None
    assert "#~ Without this line RINO uses: auto\n#gain = 32.8\n" in new
    assert [(n["name"], n["now"], n["value"]) for n in news] == [("gain", "auto", "32.8")]


def run(monkeypatch, path, side, module, answers):
    """Runs the update as the installer does, with somebody who answers."""
    given = iter(answers or ())
    monkeypatch.setattr("builtins.input", lambda _: next(given))
    base = os.path.join(ROOT, side, f"{side}.conf.")
    args = [
        "update",
        "--conf",
        str(path),
        "--example",
        base + "example",
        "--known",
        base + "known",
    ]
    monkeypatch.setattr(sys, "argv", ["x", *args, *(["--ask"] if answers is not None else [])])
    code = conffile.main(f"rino_{side}", module.load, module.MISSING)
    assert next(given, None) is None, "not everything was asked"
    return code


def test_new_defaults_are_offered_once(tmp_path, monkeypatch, capsys):
    path = tmp_path / "receiver.conf"
    old = usable("receiver", text_of("receiver")).replace("max_seconds = 300", "max_seconds = 180")
    old = old.replace("cellular = no\n", "")
    # Without anybody to ask, and after "keep", the value stays. Then nobody is asked again.
    path.write_text(old)
    path.chmod(0o640)
    assert run(monkeypatch, path, "receiver", client, None) == 0
    assert (
        "The default is 300 since 2.5.0. Yours was kept.\nmax_seconds = 180\n" in path.read_text()
    )
    assert "New default: [recording] max_seconds = 300" in capsys.readouterr().out
    path.write_text(old)
    assert run(monkeypatch, path, "receiver", client, ["", ""]) == 0
    kept = path.read_text()
    assert client.load(str(path)).max_s == 180 and path.stat().st_mode & 0o777 == 0o640
    assert run(monkeypatch, path, "receiver", client, []) == 0 and path.read_text() == kept
    # Accepted, with one of the new options, after a wrong value.
    path.write_text(old)
    answers = ["y", "y", "perhaps", "y", "y", "yes"]
    assert run(monkeypatch, path, "receiver", client, answers) == 0
    c = client.load(str(path))
    assert (c.max_s, c.cellular) == (300, True) and "That does not work" in capsys.readouterr().out
    assert "The default is" not in path.read_text()


def test_a_wrong_file_is_not_lost(tmp_path, monkeypatch):
    path = tmp_path / "receiver.conf"
    for wrong in ("[site]\nid = A-1\nid = A-2\n", "no section\n", ""):
        path.write_text(wrong)
        run(monkeypatch, path, "receiver", client, None)
        assert wrong in path.read_text()


def test_the_website_is_noted(tmp_path, monkeypatch):
    text = usable("receiver", text_of("receiver"))
    website = {"sdr1.frequency": "446.625", "sdr1.ctcss": "162.20", "recording.max_seconds": "60"}
    noted = conffile.annotate(text, website)
    assert (
        "WEBSITE: 446.625 is used. It was set there, and replaces this line.\nfrequency = 441.625"
        in noted
    )
    assert noted.count("WEBSITE:") == 2  # the same tone is worth no note
    assert settings(client, tmp_path, noted) == settings(client, tmp_path, text)
    assert conffile.annotate(noted, website) == noted and conffile.annotate(noted, {}) == text
    listed = "\n".join(conffile.listing(noted, website))
    assert re.search(r"max_seconds +60 +from the website", listed)
    assert re.search(r"token +\(set, not shown\)", listed) and "PASTE" not in listed
    # The service writes that file, and root reads it: nothing in it may do harm.
    path = tmp_path / "w.json"
    conffile.tell(str(path), website)
    assert conffile.from_website(str(path)) == website
    path.write_text(
        json.dumps({"a.b": "1\nallow = no", "x": "1", "c.d": 5, "e.f": "ok", "[g].h": "1"})
    )
    assert conffile.from_website(str(path)) == {"e.f": "ok"}
    for bad in ("[]", "{", ""):
        path.write_text(bad)
        assert conffile.from_website(str(path)) == {}
    (tmp_path / "link").symlink_to(path)
    assert conffile.from_website(str(tmp_path / "link")) == {}
    os.mkfifo(tmp_path / "pipe")
    assert conffile.from_website(str(tmp_path / "pipe")) == {}


def test_setting_one_option():
    put = conffile.put
    assert put("[a]\nx = 1\n", "a", "x", "2") == "[a]\nx = 2\n"
    assert put("[a]\n# x\n#x = 1\n[b]\nx = 5\n", "a", "x", "2") == "[a]\n# x\nx = 2\n[b]\nx = 5\n"
    assert put("[a]\n#x = 1\nx = 3\n", "a", "x", "") == "[a]\n#x = 1\nx =\n"
    assert put("[a]\ny = 1\n", "a", "x", "2") == "[a]\nx = 2\ny = 1\n"
    assert put("[a]\n", "b", "x", "2") == "[a]\n\n\n[b]\nx = 2\n"


def test_a_single_dongle_after_a_normal_installation(tmp_path):
    """2.6.1 did not count right: the installer leaves an unused [sdr2] in the file."""
    from rino_receiver import wizard

    site = dict(
        id="N-1", name="x", lat="1", lon="1", url="https://x.example", ca="", token="t" * 43
    )
    dongle = dict(driver="rtlsdr", device="70CM0001", frequency="441.625", ctcss="162.2")
    second = {**dongle, "device": "2M", "frequency": "144.61"}

    def alone(text):
        """Whether the rule for a single dongle counts, for each SDR."""
        (tmp_path / "c").write_text(merged("receiver", client, text)[0])
        return [s.alone for s in client.load(str(tmp_path / "c")).sdrs]

    one = wizard.write(text_of("receiver"), site, [dongle])
    two = wizard.write(text_of("receiver"), site, [dongle, second])
    assert alone(one) == [True] and alone(two) == [False, False]
    # Turned off, but it exists: what is connected could be that one.
    assert alone(wizard.write(two, site, [dongle])) == [False]
    assert (
        alone(two.replace("driver = rtlsdr\ndevice = 2M", "driver = nooelec\ndevice = 2M"))
        == [False] * 2
    )
    assert alone(
        one.replace("driver = rtlsdr\ndevice = 70CM0001", "driver = nooelec\ndevice = 7")
    ) == [True]


@pytest.mark.parametrize("side,module", SIDES)
def test_the_file_of_this_version_is_in_the_history(side, module):
    """Needs no tags, so it is checked everywhere."""
    lines = set(json.loads(text_of(side, "known"))["lines"])
    for line in text_of(side).splitlines():
        option = conffile.LINE.match(line)
        if line.startswith("#") or option:
            line = "#" + line if option and not option[1] else line
            assert conffile.digest(line) in lines, "run python3 tools/confknown.py: " + line


@pytest.mark.skipif("v1.7.0" not in versions(), reason="needs the tags of all versions")
def test_the_history_is_up_to_date():
    tool = os.path.join(ROOT, "tools", "confknown.py")
    subprocess.run([sys.executable, tool, "--check"], check=True)
