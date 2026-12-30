"""2.7: brings receiver.conf up to date, and notes in it what the website replaces.

    python3 -m rino_receiver.settings update --conf /etc/rino/receiver.conf --example ... --known ...
    python3 -m rino_receiver.settings note --conf /etc/rino/receiver.conf --website FILE

Runs as root: from the installer, and from rino-conf-receiver.service. See conffile.py.
"""

import sys

from .conffile import main
from .config import MISSING, load

if __name__ == "__main__":
    sys.exit(main("rino_receiver", load, MISSING))
