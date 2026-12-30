"""2.7: brings server.conf up to date, and notes in it what the website replaces.

    python3 -m rino_server.settings update --conf /etc/rino/server.conf --example ... --known ...
    python3 -m rino_server.settings note --conf /etc/rino/server.conf --website FILE

Runs as root: from the installer, and from rino-conf-server.service. See conffile.py.
"""

import sys

from .conffile import main
from .config import MISSING, load

if __name__ == "__main__":
    sys.exit(main("rino_server", load, MISSING))
