"""Writes the software bill of materials (CycloneDX 1.5) to standard output.

Use: python3 tools/sbom.py

The Ubuntu packages are installed by apt and get their updates from Ubuntu. Their versions are
those RINO was tested with, or the installed ones if this runs on Ubuntu 26.04.
"""

import hashlib
import json
import os
import re
import subprocess
import uuid

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# package: (version tested, licence, used by)
UBUNTU = {
    "python3": ("3.14.3-0ubuntu2", "PSF-2.0", "server, receiver"),
    "python3-numpy": ("1:2.3.5+ds-3ubuntu1", "BSD-3-Clause", "server, receiver"),
    "python3-aiohttp": ("3.13.3-3ubuntu1", "Apache-2.0", "server"),
    "nginx": ("1.28.3-2ubuntu1.16", "BSD-2-Clause", "server"),
    "certbot": ("4.0.0-4ubuntu0.1", "Apache-2.0", "server"),
    "openssl": ("3.5.5-1ubuntu3.8", "Apache-2.0", "server"),
    "gnupg": ("2.4.8-4ubuntu3.2", "GPL-3.0-or-later", "server"),
    "curl": ("8.18.0-1ubuntu2.9", "curl", "server"),
    "python3-requests": ("2.32.5+dfsg-1ubuntu1.1", "Apache-2.0", "receiver"),
    "rtl-sdr": ("2.0.2-2build1", "GPL-2.0-or-later", "receiver"),
    "gpsd": ("3.27.5-0.1", "BSD-2-Clause", "mobile receiver"),
    "chrony": ("4.8-2ubuntu1", "GPL-2.0-only", "mobile receiver"),
    "hackrf": ("2026.01.3-1", "GPL-2.0-or-later", "receiver"),
}
STATIC = "server/rino_server/static/"
BUNDLED = (
    ("leaflet", "1.9.4", "BSD-2-Clause", ("leaflet/leaflet.js", "leaflet/leaflet.css")),
    ("qrcode-generator", "1.4.4", "MIT", ("qrcode/qrcode.js",)),
    (
        "@fontsource/chakra-petch",
        "6.0.1",
        "OFL-1.1",
        (
            "fonts/chakra-petch-latin-400-normal.woff2",
            "fonts/chakra-petch-latin-600-normal.woff2",
            "fonts/chakra-petch-latin-700-normal.woff2",
        ),
    ),
)


def installed(name, known):
    """Looks up the version of an Ubuntu package.

    Args:
        name: Name of the package.
        known: Used if this is not Ubuntu 26.04.

    Returns:
        The version.
    """
    try:
        if 'VERSION_ID="26.04"' in open("/etc/os-release").read():
            out = subprocess.run(
                ["dpkg-query", "-W", "-f", "${Version}", name], capture_output=True, text=True
            )
            return out.stdout if out.returncode == 0 and out.stdout else known
    except OSError:
        pass
    return known


def sha256(path):
    """Returns the SHA-256 of a file of this project.

    Args:
        path: Its path below the project's folder.
    """
    with open(os.path.join(ROOT, path), "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def sbom():
    """Builds the parts list in CycloneDX format.

    Returns:
        A dictionary, ready for JSON.
    """
    with open(os.path.join(ROOT, "server/rino_server/__init__.py")) as fh:
        version = re.search(r'__version__ = "(.*)"', fh.read())[1]
    parts = []
    # What Ubuntu supplies.
    for name, (known, licence, used) in UBUNTU.items():
        v = installed(name, known)
        parts.append(
            {
                "type": "library",
                "bom-ref": "deb-" + name,
                "name": name,
                "version": v,
                "licenses": [{"license": {"name": licence}}],
                "purl": f"pkg:deb/ubuntu/{name}@{v.replace('+', '%2B').replace(':', '%3A')}?distro=resolute",
                "properties": [
                    {"name": "used by", "value": used},
                    {"name": "supplied", "value": "by Ubuntu, not in this package"},
                ],
            }
        )
    # What this project brings along.
    for name, v, licence, files in BUNDLED:
        parts.append(
            {
                "type": "library",
                "bom-ref": "npm-" + name,
                "name": name,
                "version": v,
                "licenses": [{"license": {"name": licence}}],
                "purl": f"pkg:npm/{name.replace('@', '%40')}@{v}",
                "components": [
                    {
                        "type": "file",
                        "name": STATIC + f,
                        "hashes": [{"alg": "SHA-256", "content": sha256(STATIC + f)}],
                    }
                    for f in files
                ],
            }
        )
    app = {
        "type": "application",
        "bom-ref": "rino",
        "name": "RINO",
        "version": version,
        "description": "Repeater Input Network Observatory",
        "licenses": [{"license": {"id": "MIT"}}],
    }
    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "version": 1,
        "serialNumber": "urn:uuid:" + str(uuid.uuid5(uuid.NAMESPACE_URL, "rino-" + version)),
        "metadata": {"component": app},
        "components": parts,
        "dependencies": [{"ref": "rino", "dependsOn": [p["bom-ref"] for p in parts]}],
    }


if __name__ == "__main__":
    print(json.dumps(sbom(), indent=1))
