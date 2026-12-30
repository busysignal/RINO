"""Tests of logins, roles, authenticator codes, password resets and settings."""

import asyncio, json, os, re, socketserver, sys, threading, time
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "server"))
from aiohttp import ClientSession, web
from aiohttp.test_utils import TestServer
from rino_server import accounts, db as store
from rino_server.app import Server
from rino_server.config import load

SECRET = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"  # the authenticator app of "boss"
EXAMPLE = os.path.join(os.path.dirname(__file__), "..", "server", "server.conf.example")
F0 = 441_625_000


class Mailbox(socketserver.StreamRequestHandler):
    """A mail server that just keeps what it gets."""

    def handle(self):
        say = lambda t: self.wfile.write((t + "\r\n").encode())
        say("220 hi")
        while line := self.rfile.readline().decode().strip().upper():
            if line == "DATA":
                say("354 go")
                body = b""
                while not body.endswith(b"\r\n.\r\n"):
                    body += self.rfile.readline()
                self.server.got.append(body.decode())
                say("250 ok")
            else:
                say("221 bye" if line == "QUIT" else "250 ok")
                if line == "QUIT":
                    return


class Person:
    """A browser: keeps its own cookie."""

    def __init__(self, srv):
        self.srv, self.http, self.base, self.cookie = srv, srv.http, srv.base, ""
        self.trusted = ""  # 2.6: the cookie of a trusted browser

    async def __call__(self, path, body=None, **headers):
        if self.cookie or self.trusted:
            headers["Cookie"] = "; ".join(c for c in (self.cookie, self.trusted) if c)
        async with self.http.request(
            "GET" if body is None else "POST",
            self.base + path,
            json=body,
            headers=headers,
            allow_redirects=False,
        ) as r:
            for c in r.headers.getall("Set-Cookie", []):
                if "Max-Age=0" in c:
                    continue
                assert "HttpOnly" in c and "Secure" in c and "SameSite=Strict" in c
                if c.startswith("rino_trusted"):
                    self.trusted = c.split(";")[0]
                else:
                    self.cookie = c.split(";")[0]
            text = await r.text()
            try:
                return r.status, json.loads(text)
            except ValueError:
                return r.status, r.headers.get("Location", text)

    async def raw(self, path):
        """Fetches a download."""
        async with self.http.get(self.base + path, headers={"Cookie": self.cookie}) as r:
            assert r.status == 200, await r.text()
            return await r.read()

    def code(self, ahead=0):
        """The newest code. The tests go faster than codes change, so the server forgets the last one."""
        self.srv.db.execute("UPDATE users SET mfa_step=0")
        return accounts.totp(SECRET, int(time.time() // 30) + ahead)

    async def login(self, name, password="password-" + "1234", mfa=True):
        r = await self("/login", {"user": name, "password": password})
        if mfa and r[1] == {"next": "mfa"}:
            return await self("/login/mfa", {"code": self.code()})
        return r


def scenario(tmp_path, test, **conf):
    mail = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Mailbox)
    mail.got, mail.daemon_threads = [], True
    threading.Thread(target=mail.serve_forever, daemon=True).start()
    s = open(EXAMPLE).read().replace("directory = /var/lib/rino", f"directory = {tmp_path}")
    values = {
        "enabled = no": "enabled = yes",
        "host = smtp.example.org": "host = 127.0.0.1",
        "port = 587": f"port = {mail.server_address[1]}",
        "security = starttls": "security = none",
        "public_url =\n": "public_url = https://rino.example.org\n",
        **conf,
    }
    for a, b in values.items():
        assert s.count("\n" + a) == 1, a
        s = s.replace("\n" + a, "\n" + b)
    (tmp_path / "server.conf").write_text(s)

    async def go():
        srv = Server(load(str(tmp_path / "server.conf")))
        for name, role in (("boss", "admin"), ("guest", "readonly")):
            store.add_user(
                srv.db, name, store.hash_password("password-1234"), role, f"{name}@example.org"
            )
        srv.db.execute("UPDATE users SET mfa_secret=? WHERE name='boss'", (SECRET,))
        now = time.time()
        store.add_receiver(srv.db, "A-1", "test", (40.81234, -73.04321), "Secret Hill")
        srv.db.execute(
            "UPDATE receivers SET name='Secret Hill',lat=40.81234,lon=-73.04321,last_seen=?,sdrs=? WHERE site_id='A-1'",
            (now, '[{"name":"sdr1","ok":true,"error":"private error","channels":[]}]'),
        )
        _, tx = store.save_reception(
            srv.db,
            "A-1",
            dict(
                id="r",
                state="end",
                sdr="sdr1",
                frequency=F0,
                start=now - 9,
                end=now - 5,
                duration=4,
                iq_rate=24000,
                ctcss_ok=1,
                ctcss_expected=162.2,
                ctcss_measured=162.2,
                snr_db=20,
                snr_max_db=25,
                snr_avg_db=20,
                rssi_dbfs=-40,
                offset_hz=0,
            ),
            1.5,
        )
        srv.db.execute(
            "UPDATE transmissions SET note='secret note', edited_by='boss' WHERE id=?", (tx,)
        )
        application_ = srv.app()
        srv.routes = list(application_.router.routes())
        async with (
            TestServer(application_) as server,
            ClientSession(headers={"X-RINO": "1"}) as http,
        ):
            base = str(server.make_url("")).rstrip("/")
            srv.mail_got, srv.base, srv.http, srv.tx = mail.got, base, http, tx
            await test(srv, lambda: Person(srv))

    asyncio.run(go())
    mail.shutdown()


async def letter(srv, count):
    for _ in range(100):
        if len(srv.mail_got) >= count:
            return srv.mail_got[count - 1].replace("=\r\n", "").replace("=3D", "=")
        await asyncio.sleep(0.05)
    raise AssertionError("no email came")


def test_roles_and_public_view(tmp_path):
    async def t(srv, person):
        boss, guest, anon = person(), person(), person()
        assert (await boss.login("boss"))[0] == (await guest.login("GUEST"))[0] == 200
        flag, looks = f"/api/transmission/{srv.tx}", ["/map", "/api/state", "/api/history"]
        # Nobody gets anything without logging in, not even the read-only view.
        for p in looks + ["/admin", "/account"]:
            assert (await anon(p))[0] in (302, 401), p
        # Read only: may look, may change nothing.
        for p in looks + ["/account"]:
            assert (await guest(p))[0] == 200, p
        assert (await guest("/api/state"))[1]["admin"] is False
        assert "secret note" in str((await guest("/api/history"))[1])
        for p, b in (
            (flag, {"flagged": True}),
            ("/api/admin/settings", {"mfa": "admins"}),
            ("/api/admin/user", {"action": "role", "name": "guest", "role": "admin"}),
            ("/api/admin/email-test", {}),
        ):
            assert (await guest(p, b))[0] == 403, p
            assert (await anon(p, b))[0] == 401, p
        assert (await guest("/api/admin"))[0] == 403 and (await guest("/admin"))[0] == 302
        assert (await boss(flag, {"flagged": True, "note": "n2"}))[0] == 200
        # Requests that another website triggers are refused.
        assert (await boss(flag, {"flagged": False}, **{"Sec-Fetch-Site": "cross-site"}))[0] == 403
        # The main page explains and holds the login. Users who are logged in go on to the map.
        status, page = await anon("/")
        assert (
            status == 200
            and "About this page" in page
            and 'id="login"' in page
            and "leaflet" not in page
        )
        assert (
            (await anon("/login")) == (302, "/") == (await anon("/map")) == (await anon("/admin"))
        )
        assert (await guest("/")) == (302, "/map") and (await guest("/admin")) == (302, "/map")
        # Nothing that visitors can fetch holds anything that was received or entered.
        for p in ("/", "/forgot", "/reset", "/login/info", "/healthz", "/theme.css"):
            text = str((await anon(p))[1])
            for private in (
                "n2",
                "boss",
                "Secret Hill",
                "A-1",
                "40.81",
                "-73.04",
                "441",
                "162.2",
                "1.8.",
            ):
                assert private not in text, (p, private)
        for p in (
            "/api/state",
            "/api/stream",
            "/api/history",
            "/api/admin",
            "/api/account",
            flag + "/location",
            "/api/reception/r/iq",
            "/api/reception/r/audio.wav",
            "/api/admin/health",
            "/api/admin/audit",
        ):
            assert (await anon(p))[0] == 401, p
        assert (await anon(flag, {"flagged": False}))[0] == 401
        # The public view cannot be turned on any more.
        assert (await boss("/api/admin/settings", {"login_required": False}))[0] == 400
        # An open map gets nothing more once its user has logged out.
        other = person()
        await other.login("guest")
        async with srv.http.get(srv.base + "/api/stream", headers={"Cookie": other.cookie}) as r:
            await r.content.readuntil(b"\n\n")
            await srv.publish_tx(srv.tx)
            assert b"n2" in await asyncio.wait_for(r.content.readuntil(b"\n\n"), 3)
            await other("/logout", {})
            await srv.publish_tx(srv.tx)
            assert b"n2" not in await asyncio.wait_for(r.content.read(), 3)
        # Removing a user ends their session.
        assert (await boss("/api/admin/user", {"action": "remove", "name": "guest"}))[0] == 200
        assert (await guest("/api/state"))[0] == 401

    scenario(tmp_path, t)


def test_user_management(tmp_path):
    async def t(srv, person):
        boss = person()
        await boss.login("boss")
        act = lambda **b: boss("/api/admin/user", b)
        for bad in (
            dict(name="a b"),
            dict(name="<x>"),
            dict(name="ok", password="short"),
            dict(name="ok"),
            dict(name="ok", password="password-1", role="king"),
            dict(name="GUEST", password="password-1"),
            dict(name="ok", password="password-1", email="x@y\nBcc: z@z.org"),
        ):
            assert (await act(action="add", **bad))[0] in (400, 409), bad
        # the only administrator
        for a in (dict(action="role", role="readonly"), dict(action="remove")):
            assert (await act(name="boss", **a))[0] == 409
        assert (await act(action="add", name="new", password="password-1", role="admin"))[0] == 200
        assert (await act(action="role", name="boss", role="readonly"))[0] == 200
        # no longer allowed
        assert (await act(action="role", name="new", role="readonly"))[0] == 403
        srv.db.execute("UPDATE users SET mfa_secret=? WHERE name='new'", (SECRET,))
        assert "password" not in str((await person()("/login/info"))[1])
        new = person()
        await new.login("new", "password-1")
        users = (await new("/api/admin"))[1]["users"]
        assert {u["name"]: u["role"] for u in users} == {
            "boss": "readonly",
            "guest": "readonly",
            "new": "admin",
        }
        assert not {"password", "mfa_secret"} & set(users[0])
        # An invitation by email, without the administrator knowing the password.
        assert (
            await new("/api/admin/user", dict(action="add", name="ann", email="ann@example.org"))
        )[1]["ok"]
        link = re.search(r"https://rino\.example\.org/reset#(\S+)", await letter(srv, 1))[1]
        assert (await person()("/reset", {"token": link, "password": "anns password"}))[0] == 200
        assert (await person().login("ann", "anns password"))[0] == 200

    scenario(tmp_path, t)


def test_mfa(tmp_path):
    async def t(srv, person):
        srv.db.execute("UPDATE users SET mfa_secret=NULL")
        boss = person()
        await boss.login("boss")
        # must set it up first
        assert (await boss("/api/state"))[0] == 403 and (await boss("/map"))[1] == (
            await boss("/")
        )[1] == "/account"
        code = lambda secret, ahead=0: accounts.totp(secret, int(time.time() // 30) + ahead)
        assert (await boss("/api/account/mfa-start", {"current": "wrong"}))[0] == 403
        r = (await boss("/api/account/mfa-start", {"current": "password-1234"}))[1]
        assert r["uri"].startswith("otpauth://totp/RINO:boss?secret=" + r["secret"])
        assert (await boss("/api/account/mfa-confirm", {"code": "000000"}))[0] == 400
        assert not (await boss("/api/account"))[1]["mfa"]
        codes = (await boss("/api/account/mfa-confirm", {"code": code(r["secret"], -1)}))[1][
            "codes"
        ]
        assert len(set(codes)) == 10
        # The password alone opens nothing any more.
        b2 = person()
        assert (await b2.login("boss", mfa=False))[1] == {"next": "mfa"}
        for p in ("/api/state", "/api/admin", "/api/account"):
            assert (await b2(p))[0] == 401
        assert (await b2("/login/mfa", {"code": "123"}))[0] == 401
        now = code(r["secret"])
        half = b2.cookie
        assert (await b2("/login/mfa", {"code": now}))[0] == 200 and (await b2("/api/admin"))[
            0
        ] == 200
        assert b2.cookie != half
        b3 = person()
        await b3.login("boss", mfa=False)
        assert (await b3("/login/mfa", {"code": now}))[0] == 401  # the same code again
        assert (await b3("/login/mfa", {"code": codes[0].upper()}))[0] == 200
        b4 = person()
        await b4.login("boss", mfa=False)
        assert (await b4("/login/mfa", {"code": codes[0]}))[0] == 401  # a used recovery code
        got = [(await b4("/login/mfa", {"code": "111111"}))[0] for _ in range(9)]
        assert got[-1] == 429
        # Required for everyone: a user without it can only set it up.
        assert (await b2("/api/admin/settings", {"mfa": "everyone"}))[0] == 200
        guest = person()
        await guest.login("guest")
        assert (await guest("/"))[1] == "/account" and (await guest("/api/state"))[0] == 403
        assert (await guest("/api/account"))[1]["stage"] == "enroll"
        g = (await guest("/api/account/mfa-start", {"current": "password-1234"}))[1]
        assert (await guest("/api/account/mfa-confirm", {"code": code(g["secret"])}))[0] == 200
        assert (await guest("/api/state"))[0] == 200
        assert (
            await guest(
                "/api/account/mfa-off", {"current": "password-1234", "code": code(g["secret"], 1)}
            )
        )[0] == 403
        # Lost phone: an administrator removes it.
        assert (await b2("/api/admin/user", {"action": "mfa-reset", "name": "guest"}))[0] == 200
        assert (await guest("/api/state"))[0] == 401

    scenario(tmp_path, t)


def test_password_reset(tmp_path):
    async def t(srv, person):
        guest, anon = person(), person()
        await guest.login("guest")
        same = [await anon("/forgot", {"who": w}) for w in ("guest", "nobody")]
        assert same[0] == same[1] == (200, {"ok": True})
        text = await letter(srv, 1)
        assert "To: guest@example.org" in text and len(srv.mail_got) == 1
        token = re.search(r"/reset#(\S+)", text)[1]
        # only a hash
        assert (
            srv.db.execute("SELECT COUNT(*) FROM resets WHERE token=?", (token,)).fetchone()[0]
            == 0
        )
        assert (await anon("/reset", {"token": token, "password": "short"}))[0] == 400
        assert (await anon("/reset", {"token": "x" + token, "password": "brand-new-one"}))[
            0
        ] == 410
        assert (await anon("/reset", {"token": token, "password": "brand-new-one"}))[0] == 200
        # once only
        assert (await anon("/reset", {"token": token, "password": "brand-new-two"}))[0] == 410
        assert (await guest("/api/state"))[0] == 401  # old sessions are over
        assert (await person().login("guest"))[0] == 401
        assert (await person().login("guest", "brand-new-one"))[0] == 200
        assert "was changed" in await letter(srv, 2)
        await anon("/forgot", {"who": "guest@example.org"})  # an expired link
        token = re.search(r"/reset#(\S+)", await letter(srv, 3))[1]
        srv.db.execute("UPDATE resets SET expires=?", (time.time() - 1,))
        assert (await anon("/reset", {"token": token, "password": "brand-new-two"}))[0] == 410
        assert [(await anon("/forgot", {"who": "guest"}))[0] for _ in range(4)][-1] == 429
        # Guessing passwords is stopped, and a correct login in between does not reset the count.
        got = []
        for i in range(12):
            got.append((await person().login("boss", "nope"))[0])
            if i == 4:
                assert (await person().login("guest", "brand-new-one"))[0] == 200
        assert got[-1] == 429

    scenario(tmp_path, t)


def test_reset_does_not_bypass_mfa_and_mail_off(tmp_path):
    async def t(srv, person):
        token = accounts.new_reset(srv.db, "boss", 60)
        assert (await person()("/reset", {"token": token, "password": "brand-new-one"}))[0] == 200
        b = person()
        assert (await b.login("boss", "brand-new-one", mfa=False))[1] == {"next": "mfa"}
        srv.cfg.mail_enabled = False
        assert (await b("/forgot", {"who": "boss"}))[0] == 403
        assert (await b("/login/info"))[1]["email"] is False

    scenario(tmp_path, t)


def test_circle_settings(tmp_path):
    async def t(srv, person):
        boss = person()
        await boss.login("boss")
        want = dict(
            circle_show=True,
            circle_miles=3.5,
            circle_color="#00AA11",
            circle_width=4,
            circle_fill=30,
        )
        for bad in (
            dict(circle_miles=0),
            dict(circle_miles="3"),
            dict(circle_color="red"),
            dict(circle_fill=101),
            dict(circle_width=True),
            dict(mfa="sure"),
            dict(colour=1),
            dict(circle_miles=float("nan")),
        ):
            assert (await boss("/api/admin/settings", bad))[0] == 400, bad
        assert (await boss("/api/admin/settings", want))[0] == 200
        c = (await boss("/api/state"))[1]["circle"]
        assert c == dict(show=True, meters=3.5 * 1609.344, color="#00aa11", width=4, fill=0.3)
        srv.overrides = {}
        srv.load_settings(srv.db)  # as after a restart
        assert srv.setting("circle_miles") == 3.5
        await boss("/api/admin/settings", {"restore": True})
        assert (await boss("/api/state"))[1]["circle"]["meters"] == 10 * 1609.344

    scenario(tmp_path, t)


def test_old_database_and_settings(tmp_path):
    """Users of earlier versions keep their password, and become read only."""
    import sqlite3

    old = sqlite3.connect(tmp_path / "rino.db")
    old.executescript("""CREATE TABLE users(name TEXT PRIMARY KEY COLLATE NOCASE, password TEXT NOT NULL, created REAL NOT NULL);
        CREATE TABLE sessions(token TEXT PRIMARY KEY, user TEXT NOT NULL COLLATE NOCASE, expires REAL NOT NULL);""")
    h = store.hash_password("password-1234")
    old.execute("INSERT INTO users VALUES('al',?,1)", (h,))
    old.commit()
    old.close()
    db = store.connect(str(tmp_path / "rino.db"))
    u = db.execute("SELECT * FROM users").fetchone()
    assert (u["role"], u["email"], u["mfa_secret"], u["password"]) == ("readonly", "", None, h)
    p = tmp_path / "s.conf"
    # A public view that had been chosen on the Admin page is gone for good, also for an earlier version.
    db.execute("INSERT INTO settings VALUES('login_required','false')")
    db.close()
    assert (
        store.connect(str(tmp_path / "rino.db")).execute("SELECT * FROM settings").fetchall() == []
    )
    p.write_text("[access]\nlogin_required = no\n[website]\nabout = First.\n   Second <b>.\n")
    c = load(str(p))
    assert (
        c.about == "First.\nSecond <b>." and "nothing can be seen without a login" in c.warnings[0]
    )
    p.write_text("[map]\ncircle_miles = 0\n")
    c = load(str(p))
    assert (c.circle_show, c.circle_miles, c.mfa) == (False, 10, "admins")
    for bad in (
        "[access]\nmfa = maybe\n",
        "[email]\nenabled = yes\n",
        "[map]\ncircle_color = blue\n",
        "[access]\npublic_url = https://a.org\n[email]\nenabled = yes\nhost = m.org\nfrom = a@b.org\nsecurity = none\n",
    ):
        p.write_text(bad)
        with pytest.raises(ValueError):
            load(str(p))


def test_lab_without_app(tmp_path):
    """2.0.2: in lab mode nobody needs an authenticator app. With a domain name everybody with rights does."""
    lab = {
        "public_url =\n": "public_url = https://192.168.10.5\n",
        "lab_without_app = no": "lab_without_app = yes",
    }

    async def t(srv, person):
        srv.db.execute("UPDATE users SET mfa_secret=NULL")
        boss = person()
        await boss.login("boss")
        assert (await boss("/api/state"))[0] == 200 and (await boss("/api/account"))[1][
            "mfa_required"
        ] is False
        # Changes still ask for the password again, but for no code.
        r = await boss("/api/admin/settings", {"circle_miles": 5})
        if r[0] == 200:  # just logged in
            srv.db.execute("UPDATE sessions SET verified=0")
            r = await boss("/api/admin/settings", {"circle_miles": 5})
        assert r[0] == 403 and r[1]["verify"] and r[1]["app"] is False
        assert (await boss("/api/account/verify", {"current": "wrong"}))[0] == 403
        assert (await boss("/api/account/verify", {"current": "password-1234"}))[0] == 200
        assert (await boss("/api/admin/settings", {"circle_miles": 5}))[0] == 200
        assert any("Lab mode" in a for a in (await boss("/api/admin/health"))[1]["alerts"])
        # Whoever has an app is still asked for its code.
        srv.db.execute("UPDATE users SET mfa_secret=? WHERE name='boss'", (SECRET,))
        assert (await person()("/login", {"user": "boss", "password": "password-1234"}))[1] == {
            "next": "mfa"
        }
        srv.db.execute("UPDATE users SET mfa_secret=NULL")
        # It ends with the lab, also for people who are logged in.
        srv.cfg.lab_without_app = False
        assert (await boss("/api/state"))[0] == 403 and (await boss("/map"))[1] == "/account"

    scenario(tmp_path, t, **lab)


@pytest.mark.parametrize(
    "url,counts",
    [
        ("https://192.168.10.5", True),
        ("https://10.0.0.1", True),
        ("https://100.64.1.1", True),
        ("https://8.8.8.8", False),
        ("https://rino.example.org", False),
        ("", False),
        ("https://10.0.0.1.example.org", False),
        ("https://999.1.1.1", False),
    ],
)
def test_lab_switch_counts_only_in_a_lab(tmp_path, url, counts):
    (tmp_path / "s.conf").write_text(f"[access]\npublic_url = {url}\nlab_without_app = yes\n")
    c = load(str(tmp_path / "s.conf"))
    assert c.lab_without_app is counts and bool(c.warnings) is not counts


def test_name_of_the_deployment(tmp_path):
    """2.0.2: the name is in the title, and in the authenticator app."""

    async def t(srv, person):
        srv.db.execute("UPDATE users SET mfa_secret=NULL")
        boss = person()
        await boss.login("boss")
        r = (await boss("/api/account/mfa-start", {"current": "password-1234"}))[1]
        assert r["uri"].startswith("otpauth://totp/RINO%20W2DQ%20North:boss?") and r[
            "uri"
        ].endswith("&issuer=RINO%20W2DQ%20North")
        assert (await boss("/login/info"))[1][
            "title"
        ] == "RINO W2DQ North - Repeater Input Network Observatory"

    scenario(tmp_path, t, **{"name =\n": "name = W2DQ North\n"})
    for wrong in ("W2DQ: North", "x" * 31, "<b>", "-W2DQ"):
        (tmp_path / "s.conf").write_text(f"[website]\nname = {wrong}\n")
        with pytest.raises(ValueError):
            load(str(tmp_path / "s.conf"))
