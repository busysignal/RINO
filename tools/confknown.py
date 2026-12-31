"""Writes the files *.conf.known: what the settings files of all versions looked like.

Use: python3 tools/confknown.py [--check]

The installers need it to tell RINO's own comments from those that people wrote, to say since when an
option exists, and to offer default values that have changed. It reads the example files of all release
tags, so run it in a clone that has the tags, before each release. --check only says whether it is needed.
"""

import json
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))
from rino_server.conffile import HEAD, LINE, digest, sample  # noqa: E402

# Placeholders, and what is different at each site: a new default there means nothing.
PLACES = r"site\.(id|name|latitude|longitude)|server\.\w+|sdr\.(device|enabled|driver|frequency|ctcss)|email\..*"


def options(text):
    """Returns {"section.option": value} of an example file.

    Args:
        text: The file.
    """
    out, section = {}, ""
    for line in text.splitlines():
        head, option = HEAD.match(line), LINE.match(line)
        if head:
            section = head[1]
        elif option and section:
            out.setdefault(sample(section, option[2]), option[3].strip())
    return out


def git(*args):
    """Runs git, and returns what it says, or nothing if it fails.

    Args:
        args: Its arguments.
    """
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True).stdout


def number(version):
    """Turns 2.10.0 into (2, 10, 0).

    Args:
        version: The version as text.
    """
    return tuple(int(x) for x in version.split("."))


def at(version, example):
    """Returns an example file as it was in a version, or nothing.

    Args:
        version: The version.
        example: Path of the file.
    """
    return git("show", f"v{version}:{example}") or git("show", f"v{version}-phase1:{example}")


def history(example, version, tags):
    """Goes through all versions of one example file.

    Args:
        example: Its path in the repository.
        version: The version that is being made.
        tags: The versions that were released.
    """
    with open(os.path.join(ROOT, example), encoding="utf-8") as fh:
        now = fh.read()
    texts = [(t, at(t, example)) for t in tags if number(t) < number(version)]
    lines, since, defaults, last = set(), {}, {}, None
    for t, text in [*texts, (version, now)]:
        if not text:
            continue
        for line in text.splitlines():
            if line.startswith("#"):
                lines.add(digest(line))
            elif LINE.match(line):
                lines.add(digest("#" + line))
        found = options(text)
        for key, value in found.items():
            if last is not None and key not in last and key not in since:
                since[key] = t
            if last and key in last and last[key] != value and not re.fullmatch(PLACES, key):
                defaults.setdefault(key, []).append([t, last[key], value])
        last = {**(last or {}), **found}
    return {"defaults": defaults, "since": since, "lines": sorted(lines)}


def main():
    """Writes the files, or checks them."""
    with open(os.path.join(ROOT, "server/rino_server/__init__.py")) as fh:
        version = re.search(r'"([0-9.]+)"', fh.read())[1]
    tags = {m[1] for t in git("tag").split() if (m := re.fullmatch(r"v([0-9.]+)(-phase1)?", t))}
    old = False
    for name in ("server/server.conf", "receiver/receiver.conf", "receiver/mobile.conf"):
        text = json.dumps(history(name + ".example", version, sorted(tags, key=number)), indent=0)
        path = os.path.join(ROOT, name + ".known")
        if "--check" in sys.argv:
            with open(path) as fh:
                old |= fh.read() != text + "\n"
            continue
        with open(path, "w") as fh:
            fh.write(text + "\n")
    if old:
        sys.exit("The files *.conf.known are out of date: python3 tools/confknown.py")


if __name__ == "__main__":
    main()
