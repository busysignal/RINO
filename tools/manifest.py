"""3.0: writes MANIFEST, the list of all files of a release with their checksums, which is then signed.

Use: python3 tools/manifest.py           writes server/rino_server/installer.py and MANIFEST
     python3 tools/manifest.py --check   ends with 1 if they do not fit the files

Run it as the last step before a release. The signature, MANIFEST.sig, is made on another computer: see
docs/SIGNING.md. rino-update and the installers compare every file with this list before they run any of it.
"""

import hashlib
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OWN = ("MANIFEST", "MANIFEST.sig")
INSTALLER = "server/rino_server/installer.py"


def digest(name):
    """Returns the SHA-256 of a file.

    Args:
        name: Its path below the project's folder.
    """
    with open(os.path.join(ROOT, name), "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def installer():
    """Returns the text of installer.py for the present install-client.sh."""
    return (
        '"""3.0: the checksums of the installers for clients of this release. Written by tools/manifest.py."""\n\n'
        f'INSTALLER_SHA256 = "{digest("install-client.sh")}"\n'
        f'MOBILE_SHA256 = "{digest("install-mobile.sh")}"\n'
    )


def manifest():
    """Returns the text of MANIFEST for the files that git knows."""
    with open(os.path.join(ROOT, "server/rino_server/__init__.py"), encoding="utf-8") as fh:
        version = re.search(r'__version__ = "(.*)"', fh.read())[1]
    names = subprocess.run(
        ["git", "-C", ROOT, "ls-files", "-z"], check=True, capture_output=True, text=True
    ).stdout.split("\0")
    names = sorted(n for n in names if n and n not in OWN)
    if odd := [n for n in names if not re.fullmatch(r"[A-Za-z0-9._/-]+", n)]:
        sys.exit(f"These names are not possible in a release: {odd}")
    return f"RINO v{version}\n" + "".join(f"{digest(n)}  {n}\n" for n in names)


def main():
    """Writes or checks both files."""
    check = "--check" in sys.argv
    for name, make in ((INSTALLER, installer), ("MANIFEST", manifest)):  # in this order
        path, text = os.path.join(ROOT, name), make()
        if check:
            try:
                with open(path, encoding="utf-8") as fh:
                    same = fh.read() == text
            except OSError:
                same = False
            if not same:
                sys.exit(f"{name} does not fit the files. Run: python3 tools/manifest.py")
        else:
            with open(path, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(text)
    print("MANIFEST", digest("MANIFEST"))


if __name__ == "__main__":
    main()
