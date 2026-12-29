"""2.1: which build this is.

git writes commit and date into this file when a package is made: see .gitattributes. After
"git clone" the installer does it.
"""

COMMIT, DATE = "$Format:%h$", "$Format:%cs$"


def release(version):
    """Such as "Release 2.1.0, build 1a2b3c4 of 2026-12-29"."""
    return f"Release {version}" + ("" if COMMIT.startswith("$") else f", build {COMMIT} of {DATE}")
