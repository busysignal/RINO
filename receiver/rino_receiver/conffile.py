"""2.7: keeps a settings file complete: every option of this version, with its explanation.

An update writes the file anew in the layout of the example file. What is set stays exactly as it is and
always wins. Options that are not in the file yet are added, commented out, with a note. The update then
offers them, and new default values, to a person. Settings that were changed on the website are noted
beside the line that they replace.

The server and the receiver have the same copy of this file; a test compares them. It uses only Python's
own library, because the installers run it before anything is installed.

An option that is turned off is written as #name = value, without a space after the #. Notes that this
program writes begin with #~ and are made anew each time. Everything else after a # is text.
"""

import argparse
import hashlib
import importlib
import json
import math
import os
import re
import stat
import sys
import tempfile

HEAD = re.compile(r"^\[([^\]]+)\]")
LINE = re.compile(r"^(#?)([a-z][a-z0-9_]*) *[=:](.*)$", re.I)
NOTE = "#~ "
SECRET = ("token", "password", "invite")
# Options that only one kind of SDR has. For others they are in the file, but nobody is asked about them.
ONLY = {"lna_gain": "hackrf", "vga_gain": "hackrf", "amp": "hackrf", "antenna": "soapy"}


# ---- values that used to be fixed in the program ----


def tuned(get, table):
    """Reads and checks the options that replace fixed values of the program.

    Args:
        get: Function (section, name) that returns the text from the file, or nothing.
        table: {(section, name): (module, constant, default, lowest, highest, factor)}. A whole number as
            default allows only whole numbers. With a text as default it is a web address.

    Returns:
        {(module, constant): value}, only for those that differ from the default.

    Raises:
        ValueError: If one is wrong.
    """
    out = {}
    for (section, name), (module, constant, default, lo, hi, factor) in table.items():
        text = get(section, name)
        if not text:
            continue
        if isinstance(default, str):
            if not re.fullmatch(r"https://[A-Za-z0-9._~:/?#@!$&*+,;=%-]{3,200}", text):
                raise ValueError(
                    f"[{section}] {name} must be an address that starts with https://"
                )
            value = text
        else:
            try:
                value = type(default)(text)
            except ValueError:
                kind = "whole number" if isinstance(default, int) else "number"
                raise ValueError(f"[{section}] {name} = {text} is not a {kind}") from None
            if not math.isfinite(value) or not lo <= value <= hi:
                raise ValueError(f"[{section}] {name} = {text} must be from {lo:g} to {hi:g}")
        if value != default:
            out[module, constant] = value if factor is None else type(factor)(value * factor)
    return out


def use(package, values):
    """Puts the values from tuned() in place. Called once, when the program starts.

    Args:
        package: Name of the package, such as rino_server.
        values: What tuned() returned.
    """
    for (module, constant), value in values.items():
        setattr(importlib.import_module(f"{package}.{module}"), constant, value)


# ---- reading a settings file, with its comments ----


def digest(line):
    """Returns a short fingerprint of a line, to tell RINO's own text from what people wrote.

    Args:
        line: The line.
    """
    return hashlib.sha256(" ".join(line.split()).encode()).hexdigest()[:10]


class Item:
    """One option of the file, with the lines that belong to it."""

    def __init__(self, name, off, value, line):
        self.name, self.off, self.value, self.lines = name, off, value.strip(), [line]
        self.above = []  # comments that people wrote above it
        self.asked = False  # whether the note about a new default is there already


def parse(text, known=()):
    """Takes a settings file apart.

    Args:
        text: The file.
        known: Fingerprints of all lines that RINO itself ever wrote.

    Returns:
        {section: {"head": line, "items": {name: Item}, "rest": [own comments at the end]}}. What stands
        before the first section is under an empty name.
    """
    out = {"": {"head": "", "items": {}, "rest": []}}
    here, last, notes, asked = out[""], None, [], False
    for line in text.splitlines():
        head, option = HEAD.match(line), LINE.match(line)
        if head:
            here["rest"] += notes
            here = out.setdefault(head[1], {"head": line, "items": {}, "rest": []})
            last, notes, asked = None, [], False
        elif last and line[:1] in " \t" and line.strip():  # a value of several lines goes on
            last.lines.append(line)
            last.value += "\n" + line.strip()
        elif option and not option[1]:
            last = Item(option[2].lower(), False, option[3], line)
            last.above, last.asked = notes, asked
            here["items"][last.name] = last
            notes, asked = [], False
        elif line.startswith(NOTE):
            asked = asked or "The default is" in line
        elif option and digest(line) in known:
            item = Item(option[2].lower(), True, option[3], line)
            item.above = notes
            here["items"].setdefault(item.name, item)
            last, notes, asked = None, [], False
        elif line[:1] in "#;" and line.strip("#;-= ") and digest(line) not in known:
            notes.append(line)  # somebody's own comment
            last = None
        elif line.startswith("#"):
            last = None
    here["rest"] += notes
    return out


def sample(section, name):
    """Returns under which name an option is known: all SDRs have the same options.

    Args:
        section: Section of the file.
        name: Name of the option.
    """
    return ("sdr" if re.fullmatch(r"sdr\d+", section) else section) + "." + name


# ---- writing it anew ----


def merge(example, old, history, missing=None, accepted=None):
    """Writes a settings file anew, in the layout of the example, with everything that is set in the old.

    Args:
        example: Text of the example file of this version.
        old: Text of the file in use.
        history: From the file *.conf.known: "lines", "since" and "defaults".
        missing: {"section.option": what RINO uses without that line}, where it is not the example's value.
        accepted: {(section, option): value} that a person has just chosen.

    Returns:
        (the new text, the news). News are dictionaries with kind "new" or "default", section, name,
        value, now, since and text.
    """
    known, missing, accepted = set(history["lines"]), missing or {}, accepted or {}
    was = parse(old, known)
    for here in was.values():
        driver = here["items"].get("driver")
        here["driver"] = driver.value.split("#")[0].strip().lower() if driver else ""
    lines, news = example.splitlines(), []
    # Where each section of the example has its last option: what is left over goes there.
    final, section = {}, ""
    for i, line in enumerate(lines):
        if HEAD.match(line):
            section = HEAD.match(line)[1]
            final[section] = i
        elif LINE.match(line) and section:
            final[section] = i
    out, section, block = list(was[""]["rest"]), "", []
    if out:
        out.append("")
    for i, line in enumerate(lines):
        head, option = HEAD.match(line), LINE.match(line)
        if head:
            section, block = head[1], []
            out.append(line)
        elif not option or not section:
            out.append(line)
            block = block + [line[1:].strip()] if line.startswith("#") else []
        else:
            name = option[2].lower()
            # An SDR that this site never had: it stays turned off, and nobody is asked about it.
            absent = section not in was and sample(section, "") == "sdr."
            item = was.get(section, {"items": {}})["items"].pop(name, None)
            key, choice = sample(section, name), accepted.get((section, name))
            value, since = option[3].strip(), history["since"].get(sample(section, name), "")
            if item:
                out += item.above
            change = next((c for c in history["defaults"].get(key, ()) if c[2] == value), None)
            if choice is not None:
                out.append(f"{name} = {choice}".rstrip())
            elif item and not item.off:
                # An old default value that somebody still has: say so, and offer the new one.
                text = re.split(r"\s#", item.value)[0].strip()
                if change and text == change[1] and text != value:
                    out.append(f"{NOTE}The default is {value} since {change[0]}. Yours was kept.")
                    if not item.asked:
                        news.append(
                            dict(
                                kind="default",
                                section=section,
                                name=name,
                                value=value,
                                now=text,
                                since=change[0],
                                text=block,
                            )
                        )
                out += item.lines
            elif absent and name == "enabled":
                out.append("enabled = no")
            else:
                now = missing.get(key, value)
                if now != value:
                    out.append(f"{NOTE}Without this line RINO uses: {now or '(nothing)'}")
                if since:
                    out.append(f"{NOTE}Since {since}.")
                out.append(f"#{name} = {value}".rstrip())
                kind = was.get(section, {}).get("driver", "")
                other = ONLY.get(name, "sim" if name.startswith("sim_") else kind) != kind
                if not item and not absent and not other:
                    news.append(
                        dict(
                            kind="new",
                            section=section,
                            name=name,
                            value=value,
                            now=now,
                            since=since,
                            text=block,
                        )
                    )
            block = []
        if section and i == final.get(section) and section in was:
            here = was.pop(section)
            for item in here["items"].values():
                if not item.off:
                    out += item.above + item.lines
            if here["rest"]:
                out += ["", *here["rest"]]
    # Sections that the example does not have, such as a fourth SDR.
    for name, here in was.items():
        if name:
            out += ["", "", here["head"]]
            for item in here["items"].values():
                out += item.above + item.lines
            out += here["rest"]
    return "\n".join(out).rstrip() + "\n", news


# ---- what the website replaces ----


def same(a, b):
    """Are two values the same, whatever way they are written?

    Args:
        a: One value.
        b: The other.
    """

    def plain(v):
        """Brings a value into one form."""
        v = re.split(r"\s#", v)[0].strip().lower()
        v = {"true": "yes", "on": "yes", "false": "no", "off": "no"}.get(v, v)
        try:
            return [float(x) for x in v.replace(",", " ").split()]
        except ValueError:
            return v

    return plain(a) == plain(b)


def annotate(text, website):
    """Notes above each line that the website replaces which value is really used.

    Args:
        text: The settings file.
        website: {"section.option": value} from the website.

    Returns:
        The new text. Earlier notes of this kind are gone.
    """
    out, section = [], ""
    for line in text.splitlines():
        if line.startswith(NOTE + "WEBSITE:"):
            continue
        head, option = HEAD.match(line), LINE.match(line)
        if head:
            section = head[1]
        elif option and section:
            value = website.get(f"{section}.{option[2].lower()}")
            if value is not None and (option[1] or not same(option[3], value)):
                out.append(
                    f"{NOTE}WEBSITE: {value} is used. It was set there, and replaces this line."
                )
        out.append(line)
    return "\n".join(out).rstrip() + "\n"


def from_website(path):
    """Reads what the service wrote down about the website's settings.

    The service has fewer rights than this program, so nothing in that file is taken on trust.

    Args:
        path: Path of the JSON file.

    Returns:
        {"section.option": value}, empty if there is nothing.
    """
    try:
        with open(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)) as fh:
            if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
                return {}
            found = json.loads(fh.read(100_000))
    except (OSError, ValueError):
        return {}
    if not isinstance(found, dict):
        return {}
    return {
        k: v
        for k, v in found.items()
        if re.fullmatch(r"[a-z0-9]{1,20}\.[a-z0-9_]{1,40}", k)
        and isinstance(v, str)
        and re.fullmatch(r"[A-Za-z0-9#., -]{1,400}", v)
    }


def tell(path, values):
    """Writes down the website's settings for from_website(). Called by the service.

    Args:
        path: Path of the JSON file.
        values: {"section.option": value}.
    """
    text = json.dumps(values, indent=1, sort_keys=True)
    try:
        with open(path) as fh:
            if fh.read() == text:
                return
    except OSError:
        pass
    with open(path + ".tmp", "w") as fh:
        fh.write(text)
    os.replace(path + ".tmp", path)


# ---- files ----


def save(path, text):
    """Replaces a file, complete or not at all. Owner and rights stay.

    Args:
        path: Path of the file.
        text: Its new content.
    """
    s = os.stat(path)
    fd, new = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(path)), prefix=".conf-")
    try:
        with open(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        if os.geteuid() == 0:
            os.chown(new, s.st_uid, s.st_gid)
        os.chmod(new, stat.S_IMODE(s.st_mode))
        os.replace(new, path)
    except BaseException:
        os.unlink(new)
        raise


def read(path):
    """Returns the text of a file.

    Args:
        path: Its path.
    """
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def state(load, path, text):
    """Loads a text as the service would, to compare two files.

    Args:
        load: The function that loads a settings file.
        path: Path of the real file: the trial is made beside it.
        text: The text to try.

    Returns:
        (the settings without warnings, or the error as text, whether it is an error).
    """
    fd, trial = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(path)), prefix=".try-")
    try:
        with open(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        try:
            found = load(trial)
        except Exception as e:  # the same check as the service's, whatever it raises
            return str(e).replace(trial, path), True
        found = dict(vars(found), warnings=[])
        for s in found.get("sdrs") or []:
            s.options = {k: v for k, v in s.options.items() if v != ""}
        return found, False
    finally:
        os.unlink(trial)


# ---- asking ----


def ask(question):
    """Asks one question. Nobody there counts as Enter.

    Args:
        question: The question.
    """
    try:
        return input(question).strip()
    except EOFError:
        return ""


def offer(news, asking):
    """Shows what is new, and lets a person accept or keep it.

    Args:
        news: From merge().
        asking: Whether somebody can answer.

    Returns:
        {(section, option): value} of what was accepted.
    """
    out = {}
    changed = [n for n in news if n["kind"] == "default"]
    new = [n for n in news if n["kind"] == "new"]
    for n in changed:
        print(f"\nNew default: [{n['section']}] {n['name']} = {n['value']} (since {n['since']})")
        print(f"  Yours: {n['now']}")
        for line in n["text"]:
            print("  | " + line)
        if asking and ask("  Accept the new value? Enter keeps yours. [y/N] ").lower() in (
            "y",
            "yes",
        ):
            out[n["section"], n["name"]] = n["value"]
        else:
            print("  Yours was kept.")
    if new:
        print(
            f"\n{len(new)} options are new in your settings file. They are commented out, so nothing changes:"
        )
        for n in new:
            print(f"  [{n['section']}] {n['name']} = {n['value']}")
        if asking and ask("Go through them now, to accept or change them? [y/N] ").lower() in (
            "y",
            "yes",
        ):
            print(
                "For each: Enter leaves it commented out, y writes it as shown, or type another value."
            )
            for n in new:
                print(f"\n[{n['section']}] {n['name']} = {n['value']}")
                for line in n["text"]:
                    print("  | " + line)
                if n["now"] != n["value"]:
                    print(f"  Without it RINO uses: {n['now'] or '(nothing)'}")
                a = ask("  > ")
                if a and a.lower() != "n":
                    out[n["section"], n["name"]] = n["value"] if a.lower() == "y" else a
    return out


def update(a, load, missing):
    """Brings a settings file up to date. The installer has kept a copy of it.

    Args:
        a: The command line.
        load: The function that loads a settings file.
        missing: See merge().

    Returns:
        0 if the file is complete now, 3 if it was left as it was.
    """
    old, example, history = read(a.conf), read(a.example), json.loads(read(a.known))
    website = from_website(a.website) if a.website else {}
    before, wrong = state(load, a.conf, old)
    text, news = merge(example, old, history, missing)
    after, _ = state(load, a.conf, text)
    if before != after:
        # Never expected. The settings matter more than the comments.
        print(
            f"Note: {a.conf} was left as it is, because the new layout would have changed a setting."
        )
        if not wrong and isinstance(after, dict):
            print("  Different: " + ", ".join(k for k in before if before[k] != after.get(k)))
        return 3
    accepted = offer(news, a.ask)
    while accepted:
        new, _ = merge(example, old, history, missing, accepted)
        found, bad = state(load, a.conf, new)
        if not bad or wrong:
            text = new
            break
        print(f"\nThat does not work: {found}")
        accepted = offer(news, True) if a.ask else {}
    text = annotate(text, website)
    if text == old:
        print(f"{a.conf} is complete.")
        return 0
    save(a.conf, text)
    for (section, name), value in accepted.items():
        print(f"Written: [{section}] {name} = " + ("(not shown)" if name in SECRET else value))
    print(f"{a.conf} now has every option of this version.")
    return 0


def put(text, section, name, value):
    """Sets one option, also if it is turned off or missing.

    Args:
        text: The settings file.
        section: Section of the option.
        name: Name of the option.
        value: Its new value.

    Returns:
        The new text.
    """
    out, here, head, off = [], "", None, None
    new = f"{name} = {value}".rstrip()
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if HEAD.match(line):
            here = HEAD.match(line)[1]
            head = i if here == section and head is None else head
        option = LINE.match(line)
        if here == section and option and option[2].lower() == name:
            if not option[1]:
                return "\n".join([*lines[:i], new, *lines[i + 1 :]]) + "\n"
            off = i if off is None else off
    if off is not None:
        out = [*lines[:off], new, *lines[off + 1 :]]
    elif head is not None:
        out = [*lines[: head + 1], new, *lines[head + 1 :]]
    else:
        out = [*lines, "", "", f"[{section}]", new]
    return "\n".join(out) + "\n"


def listing(text, website, hidden=SECRET):
    """Lists every option with its value and where it comes from.

    Args:
        text: The settings file.
        website: {"section.option": value} from the website.
        hidden: Names of options whose value is not shown.

    Returns:
        Lines of text.
    """
    out, section = [], ""
    for line in text.splitlines():
        head, option = HEAD.match(line), LINE.match(line)
        if head:
            section = head[1]
            out += ["", f"[{section}]"]
        elif option and section:
            name = option[2].lower()
            value = re.split(r"\s#", option[3])[0].strip()
            where = "not set: this is the default" if option[1] else "from the file"
            if f"{section}.{name}" in website:
                value, where = website[f"{section}.{name}"], "from the website"
            if name in hidden:
                value = "(set, not shown)" if value else ""
            out.append(f"  {name:<26} {value or '(empty)':<34} {where}")
    return out[1:]


def main(package, load, missing, more=None):
    """Runs the command line. Called by each package with its own loader.

    Args:
        package: Name of the package.
        load: The function that loads a settings file.
        missing: See merge().
        more: What else "note" does with the text of the file, or None.
    """
    ap = argparse.ArgumentParser(prog=f"python3 -m {package}.settings")
    sub = ap.add_subparsers(dest="what", required=True)
    u = sub.add_parser(
        "update", help="write the settings file anew, with every option of this version"
    )
    u.add_argument("--example", required=True)
    u.add_argument("--known", required=True)
    u.add_argument("--ask", action="store_true", help="somebody can answer")
    n = sub.add_parser("note", help="note what the website replaces")
    w = sub.add_parser("set", help="set one option")
    for name in ("section", "name", "value"):
        w.add_argument(name)
    for p in (u, n, w):
        p.add_argument("--conf", required=True)
        p.add_argument("--website", help="file in which the service wrote the website's settings")
    a = ap.parse_args()
    if a.what == "update":
        return update(a, load, missing)
    old = read(a.conf)
    if a.what == "set":
        save(a.conf, put(old, a.section, a.name, a.value))
        return 0
    new = annotate(old, from_website(a.website))
    if more:
        new = more(new)
    if new != old:
        save(a.conf, new)
        print(f"{a.conf}: the notes about the website's settings are up to date.")
    return 0


if __name__ == "__main__":
    sys.exit("Use the module settings of the server or the receiver.")
