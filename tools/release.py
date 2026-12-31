"""Builds the files of a release from the last commit.

Use: python3 tools/release.py FOLDER [YYYY-MM-DD]

    RINO_DATE_vX.Y.Z.zip             the whole package
    RINO_DATE_vX.Y.Z_Server.zip      only what a server needs
    RINO_DATE_vX.Y.Z_Client.zip      only what a client (receiver) needs
    RINO_DATE_vX.Y.Z_Complete.md     guide and source code in one document
    RINO_DATE_vX.Y.Z_SBOM.json       bill of materials
    RINO_DATE_vX.Y.Z_SHA256SUMS.txt  checksums of every RINO_DATE_vX.Y.Z file in FOLDER

Put the change report and register into FOLDER first, so that they get a checksum too.
"""

import datetime
import glob
import hashlib
import json
import os
import re
import subprocess
import sys

from sbom import ROOT, sbom

LANG = {
    "py": "python",
    "sh": "bash",
    "js": "javascript",
    "css": "css",
    "html": "html",
    "example": "ini",
    "service": "ini",
    "timer": "ini",
    "template": "nginx",
    "toml": "toml",
    "yml": "yaml",
    "md": "markdown",
}
FIRST = (
    "CHANGELOG.md",
    "VERSIONING.md",
    "docs/INSTALL-SERVER.md",
    "docs/INSTALL-CLIENT.md",
    "docs/LAB.md",
    "docs/GITHUB.md",
    "docs/SIGNING.md",
    "docs/ADD-A-RECEIVER.md",
    "docs/SECURITY-REVIEW-3.0.md",
    "docs/DEVICES.md",
    "docs/ANALYSIS.md",
    "docs/LOGGING.md",
    "docs/OPERATIONS.md",
    "docs/DEPENDENCIES.md",
    "docs/API.md",
    "docs/STYLE.md",
    "docs/RELEASE-CHECKLIST.md",
    "CONTRIBUTING.md",
    "SECURITY.md",
)
THIRD = """Three third-party parts are not printed here: the Leaflet 1.9.4 map library, the qrcode-generator
1.4.4 library and the Chakra Petch font. The zip includes them."""


def git(*args):
    """Runs git in this folder.

    Args:
        args: Its arguments.

    Returns:
        What it printed.
    """
    return subprocess.run(
        ["git", "-C", ROOT, *args], check=True, capture_output=True, text=True
    ).stdout


def read(name):
    """Reads a file of this project.

    Args:
        name: Its path below the project's folder.

    Returns:
        The text.
    """
    with open(os.path.join(ROOT, name), encoding="utf-8") as fh:
        return fh.read()


def complete(version):
    """One document: part A is the guide, part B the other documents, part C the source code."""
    files = [
        f
        for f in git("ls-files").splitlines()
        if not f.endswith((".png", ".gitignore", ".gitattributes"))
        and not re.search(r"/(leaflet|qrcode|fonts)/", f)
        and f != "README.md"
    ]
    folders = ("receiver/", "server/", "demo/", "tests/", "tools/", ".github/", "")
    code = sorted(
        (f for f in files if f not in FIRST),
        key=lambda f: (
            next(i for i, d in enumerate(folders) if f.startswith(d)),
            "/static/" in f,
            f,
        ),
    )
    guide = re.sub(r"\n!\[.*?\)\n", "", read("README.md")).split("\n", 1)[1]
    out = [
        f"# RINO {version} (Repeater Input Network Observatory): complete documentation and source code\n",
        "**Part A** is the installation and user guide, **Part B** the other documents, and **Part C** every "
        "source file.\n\nTo install, use the zip package, which holds the same files ready to run.\n",
        "\n---\n\n# Part A: Installation and user guide\n",
        guide,
        "\n---\n\n# Part B: Other documents\n",
    ]
    out += [f"\n---\n\n<!-- {f} -->\n\n{read(f)}" for f in FIRST]
    out.append(
        "\n---\n\n# Part C: Source code\n\nEach heading is the file's path inside the `rino` folder. "
        + THIRD
        + "\n"
    )
    for f in code:
        text = read(f)
        assert "~~~~" not in text or f == "tools/release.py", f
        fence = "~" * (6 if "~~~~" in text else 4)
        out.append(f"\n## `{f}`\n\n{fence}{LANG.get(f.rsplit('.')[-1], '')}\n{text}{fence}\n")
    return "\n".join(out)


def main():
    """Checks that everything fits together, then builds all files of a release."""
    folder, day = (
        sys.argv[1],
        sys.argv[2] if len(sys.argv) > 2 else datetime.date.today().isoformat(),
    )
    versions = {
        re.search(r'__version__ = "(.*)"', read(f))[1]
        for f in ("server/rino_server/__init__.py", "receiver/rino_receiver/__init__.py")
    }
    # Nothing is built from a state that nobody could find again.
    if len(versions) != 1:
        sys.exit(f"The server and the receiver have different versions: {versions}")
    if git("status", "--porcelain"):
        sys.exit("There are changes that are not committed.")
    version = versions.pop()
    if f"## {version} - " not in read("CHANGELOG.md") or f"# RINO {version} " not in read(
        "README.md"
    ):
        sys.exit(f"README.md or CHANGELOG.md does not mention {version}.")
    # The archives: everything, only the server, only the client.
    base = os.path.join(folder, f"RINO_{day}_v{version}")
    os.makedirs(folder, exist_ok=True)
    git("archive", "--format=zip", "--prefix=rino/", "-o", os.path.abspath(base + ".zip"), "HEAD")
    common = (
        "docs",
        "README.md",
        "CHANGELOG.md",
        "VERSIONING.md",
        "SECURITY.md",
        "LICENSE",
        "rino-update.sh",
    )
    for part, own in (
        ("Server", ("server", "install-server.sh")),
        ("Client", ("receiver", "install-client.sh", "install-mobile.sh")),
    ):
        git(
            "archive",
            "--format=zip",
            "--prefix=rino/",
            "-o",
            os.path.abspath(f"{base}_{part}.zip"),
            "HEAD",
            "--",
            *own,
            *common,
        )
    # The documents, the parts list, and the checksums of it all.
    with open(base + "_Complete.md", "w", encoding="utf-8") as fh:
        fh.write(complete(version))
    with open(base + "_SBOM.json", "w") as fh:
        json.dump(sbom(), fh, indent=1)
    sums = base + "_SHA256SUMS.txt"
    names = sorted(f for f in glob.glob(glob.escape(base) + "*") if f != sums)
    with open(sums, "w") as out:
        for name in names:
            with open(name, "rb") as fh:
                out.write(f"{hashlib.sha256(fh.read()).hexdigest()}  {os.path.basename(name)}\n")
    print("\n".join([*names, sums]), "\ncommit", git("rev-parse", "HEAD").strip())

    # Asked for on 2026-12-29: remind of this at every build until it is done.
    if "github.com/busysignal/" in read("server/rino_server/about.py"):
        places = git("grep", "-lI", "busysignal/RINO").split()
        print(
            "\nREMINDER: the links still lead to github.com/busysignal/RINO. Change them to the "
            f"Suffolk County Radio Club GitHub once the repository is there. {len(places)} files: "
            + ", ".join(places)
        )


if __name__ == "__main__":
    main()
