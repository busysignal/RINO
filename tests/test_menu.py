"""Tests of 3.4.1: the menu at the top of every page shows exactly the pages that a user may open."""

import re
import pytest
from test_accounts import SECRET, scenario
from rino_server import accounts, db as store, maplink, menu

ALL = [p for p, _ in menu.PAGES]
RIGHTS = {
    "boss": ALL,
    "sue": [p for p in ALL if p != "/admin"],
    "guest": ["/map", "/status", "/account", "/about"],
    "shared": ["/map", "/status", "/about"],
}


def links(page):
    """Returns the addresses in the menu of a page, and the marked one."""
    nav = re.search(r'<nav id="nav".*?</nav>', page, re.S)[0]
    return re.findall(r'href="([^"]+)"', nav), re.findall(r'href="([^"]+)" aria-current=page', nav)


def test_each_role_gets_exactly_the_pages_it_may_open(tmp_path):
    async def t(srv, person):
        store.add_user(srv.db, "sue", store.hash_password("password-1234"), "superuser")
        srv.db.execute("UPDATE users SET mfa_secret=? WHERE name='sue'", (SECRET,))
        who = {n: person() for n in RIGHTS}
        for n in ("boss", "sue", "guest"):
            await who[n].login(n)
        await who["shared"](
            "/login/shared", {"password": accounts.new_access_password(srv.db, "t", 30)}
        )
        for name, may in RIGHTS.items():
            opened = []
            for path in ALL:
                status, page = await who[name](path)
                if status == 200:
                    opened.append(path)
                    # The same menu everywhere, and this page is marked.
                    assert links(page) == (may, [path]), (name, path)
                    assert page.count('id="logout"') == page.count('id="menu"') == 1
                    assert page.count("/static/session.js") == page.count("/static/common.js") == 1
                    for other in set(ALL) - set(may):
                        assert f'href="{other}"' not in page, (name, path, other)
            assert opened == may, name

    scenario(tmp_path, t)


def test_visitors_without_a_login_get_no_menu(tmp_path):
    async def t(srv, person):
        anon, viewer, lab = person(), person(), person()
        await viewer("/login/map", {"key": maplink.new_link(srv.db, "t")})
        for who in (anon, viewer):
            status, page = await who("/about")
            assert status == 200 and "<nav" not in page and "<script" not in page
        page = (await viewer("/map"))[1]
        assert "<nav" not in page and "/status" not in page and "/admin" not in page
        # In a lab: the status page without a login still loads itself again, and has no script.
        status, page = await lab("/status", **{"X-Forwarded-For": "192.168.1.9"})
        assert (
            status == 200 and "http-equiv" in page and "<nav" not in page and "<script" not in page
        )

    scenario(
        tmp_path,
        t,
        **{
            "public_url =\n": "public_url = https://192.168.10.5\n",
        },
    )


def test_before_the_authenticator_app_is_set_up_only_the_account_is_open(tmp_path):
    async def t(srv, person):
        store.add_user(srv.db, "new", store.hash_password("password-1234"), "admin")
        new = person()
        await new("/login", {"user": "new", "password": "password-1234"})
        status, page = await new("/account")
        assert status == 200 and links(page)[0] == ["/account", "/about"]

    scenario(tmp_path, t)


@pytest.mark.parametrize("path", ["/map", "/status"])
def test_the_status_page_with_a_login_renews_itself_by_script(tmp_path, path):
    async def t(srv, person):
        guest = person()
        await guest.login("guest")
        status, page = await guest(path)
        assert status == 200 and "http-equiv" not in page
        assert ("/static/status.js" in page) == (path == "/status")
        assert (await guest("/static/status.js"))[0] == 200

    scenario(tmp_path, t)
