"""3.4.1: the menu at the top of every page, the same everywhere.

The server writes it into the page, with only those links that this user may open. What somebody may not open is
not named in the page either.
"""

import html
import re

PAGES = (
    ("/map", "Map"),
    ("/analysis", "Signal Analysis"),
    ("/devices", "Devices"),
    ("/status", "Server status"),
    ("/admin", "Admin"),
    ("/account", "Account"),
    ("/about", "About"),
)
LOGOUT = '<button id="logout">Log out</button>'


def may_open(s, path):
    """Returns whether this session may open a page of the menu. Accounts.authorize() enforces it.

    Args:
        s: The session, or None.
        path: Address of the page.
    """
    from .accounts import Accounts

    if path == "/about":
        return True
    if not s or s["stage"] not in ("full", "enroll") or s["role"] == "viewer":
        return False
    if path == "/account":
        return not s["shared"]
    if s["stage"] != "full":  # first the authenticator app
        return False
    if path == "/analysis":
        return s["role"] in ("admin", "superuser") and not s["shared"]
    return Accounts.allowed(s["role"], "GET", path)


def links(s, here):
    """Writes the links of the menu.

    Args:
        s: The session.
        here: Address of the page that is open. It is marked.

    Returns:
        HTML.
    """
    return "".join(
        f'<a class="button" href="{path}"{" aria-current=page" if path == here else ""}>{html.escape(name)}</a>'
        for path, name in PAGES
        if may_open(s, path)
    )


def full(s, here):
    """Writes the whole menu, for pages that the server makes itself.

    Args:
        s: The session of a user.
        here: Address of the page that is open.

    Returns:
        HTML: the button that opens the menu on small screens, and the menu.
    """
    return (
        '<button id="menu" aria-controls="nav" aria-expanded="false">Menu</button>'
        f'<nav id="nav" aria-label="Pages">{links(s, here)}{LOGOUT}</nav>'
    )


def into(text, s, here):
    """Puts the links into a page from the static folder.

    Args:
        text: The page.
        s: The session.
        here: Address of the page.
    """
    return text.replace(LOGOUT, links(s, here) + LOGOUT, 1)


def user(s):
    """Returns whether this is somebody who can log out: everybody with a menu.

    Args:
        s: The session, or None.
    """
    return bool(s and s["stage"] in ("full", "enroll") and s["role"] != "viewer")


SCRIPTS = '<script src="/static/common.js"></script><script src="/static/session.js"></script>'


def sub_header(page, s, here):
    """Gives a page without a menu one, and the scripts for it.

    Args:
        page: The page. Its heading ends with a link of its own.
        s: The session of a user.
        here: Address of the page.
    """
    page = re.sub(
        r'<a class="button"[^>]*>[^<]*</a>\s*</header>',
        lambda _: full(s, here) + "</header>",
        page,
        count=1,
    )
    return page.replace("</body>", SCRIPTS + "</body>", 1)
