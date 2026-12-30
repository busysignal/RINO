"""2.7: brings receiver.conf up to date, and notes in it what the website replaces.

    python3 -m rino_receiver.settings update --conf /etc/rino/receiver.conf --example ... --known ...
    python3 -m rino_receiver.settings note --conf /etc/rino/receiver.conf --website FILE

Runs as root: from the installer, and from rino-conf-receiver.service. See conffile.py.
"""

import sys

from . import joining
from .conffile import main, put
from .config import MISSING, ConfigError, load


def with_token(text):
    """2.8: copies a token that the service has made into the text of receiver.conf.

    Args:
        text: The settings file.

    Returns:
        The new text.
    """
    try:
        cfg = load(CONF)
    except ConfigError:
        return text
    if cfg.token == cfg.token_in_file or not joining.GOOD.fullmatch(cfg.token):
        return text
    return put(text, "server", "token", cfg.token)


if __name__ == "__main__":
    CONF = sys.argv[sys.argv.index("--conf") + 1] if "--conf" in sys.argv else ""
    sys.exit(main("rino_receiver", load, MISSING, with_token))
