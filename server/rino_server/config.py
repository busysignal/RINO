"""Reads server.conf."""

import configparser
import ipaddress
import math
import re
from dataclasses import dataclass, field


# The name of a deployment. A colon would confuse authenticator apps. install.sh has the same rule.
NAME = r"[A-Za-z0-9]([A-Za-z0-9 .-]{0,28}[A-Za-z0-9])?"
# The original colors: a true blue and the orange directly opposite it, with white text.
COLORS = {
    "page": "#0a3557",
    "panel": "#0b4672",
    "field": "#083050",
    "line": "#3f8fc4",
    "accent": "#f56a00",
    "text": "#ffffff",
    "accent_text": "#ff9a3d",
    "on_accent": "#ffffff",
    "listening": "#7cc7f5",
    "receiving": "#ff7a00",
    "offline": "#8fa6b5",
    "map_marker": "#0b5fa5",
    "search_area": "#f56a00",
}


@dataclass
class Config:
    """All settings of the server, checked and ready to use."""

    title: str
    about: str
    club: str  # 2.3: whose server this is, for the About page
    listen: str
    port: int
    tls_cert: str
    tls_key: str
    data_dir: str
    session_hours: float
    max_upload_mb: float
    keep_days: float
    max_gb: float
    site_max_gb: float
    archive_gb: float
    archive_days: float
    min_free_gb: float
    position_tolerance_m: float
    log_format: str
    group_window_s: float
    circle_miles: float
    map_style: str
    circle_show: bool
    circle_color: str
    circle_width: float
    circle_fill: float
    mfa: str
    lab_without_app: bool  # 2.0.2: lab mode, nobody has to set up an authenticator app
    public_url: str
    mail_enabled: bool
    mail_host: str
    mail_port: int
    mail_security: str
    mail_user: str
    mail_password: str
    mail_from: str
    colors: dict
    locate: bool
    locate_min_sites: int
    locate_exponent: float
    locate_spread_db: float
    locate_reach_miles: float
    tile_url: str
    tile_attribution: str
    bloom: float
    heartbeat_keep_days: float
    join: bool  # 2.1: clients may ask to join
    status_page: str  # 2.1: auto, login or local
    log_keep_days: float
    trust_days: float  # 2.6: browsers that need no code from the authenticator app
    access_days: float
    offline_minutes: float  # 2.2: without a heartbeat for this long, a site is offline
    logout_minutes: float  # 2.2: without activity for this long, a user is logged out. 0 = never
    brand: dict  # 2.2: the three parts of the heading: mark, title and name of the deployment
    warnings: list = field(default_factory=list)

    @property
    def db_path(self):
        """Path of the database."""
        return self.data_dir + "/rino.db"


KNOWN = {
    "website": "name club status_page title about session_hours group_window_seconds",
    "network": "listen port tls_cert tls_key log_format",
    "storage": "directory max_upload_mb keep_days max_gb site_max_gb min_free_gb archive_gb archive_days",
    "receivers": "position_tolerance_m heartbeat_keep_days join offline_minutes",
    "logging": "keep_days",
    "map": "style circle_show circle_miles circle_color circle_width circle_fill tile_url attribution bloom",
    "access": "login_required mfa lab_without_app public_url shared_password_days logout_minutes trust_days",
    "email": "enabled host port security username password from",
    "location": "enabled min_sites distance_exponent spread_db reach_miles",
    "colors": " ".join(COLORS),
}
# setting: (section, name in the file, lowest, highest)
LIMITS = {
    "port": ("network", "port", 1, 65535),
    "session_hours": ("website", "session_hours", 0.1, 720),
    "group_window_s": ("website", "group_window_seconds", 0, 10),
    "max_upload_mb": ("storage", "max_upload_mb", 1, 2000),
    "keep_days": ("storage", "keep_days", 1, 36500),
    "max_gb": ("storage", "max_gb", 0.1, 100000),
    "site_max_gb": ("storage", "site_max_gb", 0, 100000),
    "archive_gb": ("storage", "archive_gb", 0, 100000),
    "archive_days": ("storage", "archive_days", 0, 3650),
    "trust_days": ("access", "trust_days", 0, 365),
    "min_free_gb": ("storage", "min_free_gb", 0.5, 1000),
    "position_tolerance_m": ("receivers", "position_tolerance_m", 5, 5000),
    "heartbeat_keep_days": ("receivers", "heartbeat_keep_days", 30, 400),
    "log_keep_days": ("logging", "keep_days", 90, 3650),
    "access_days": ("access", "shared_password_days", 1, 30),
    "bloom": ("map", "bloom", 0, 3),
    "mail_port": ("email", "port", 1, 65535),
    "locate_min_sites": ("location", "min_sites", 3, 50),
    "locate_exponent": ("location", "distance_exponent", 2, 6),
    "locate_spread_db": ("location", "spread_db", 3, 20),
    "locate_reach_miles": ("location", "reach_miles", 1, 100),
}


def named(title, name):
    """2.0.2: "RINO - Repeater ..." with the name W2DQ becomes "RINO W2DQ - Repeater ...".

    The part before the dash is on the name plate of every page, in emails, and in people's
    authenticator apps.
    """
    if not name:
        return title
    if not re.fullmatch(NAME, name):
        raise ValueError(
            "[website] name may have 1 to 30 letters, digits, spaces, dots and dashes, such as W2DQ"
        )
    mark, dash, rest = title.partition(" - ")
    return f"{mark} {name}{dash}{rest}"


def club_name(text):
    """2.3: checks the name of the club on the About page.

    Args:
        text: The name from server.conf, or nothing.

    Raises:
        ValueError: If it has other characters than the installer accepts.
    """
    if text and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 .,'()-]{0,59}", text):
        raise ValueError("[website] club may have 1 to 60 letters, digits, spaces and . , ' ( ) -")
    return text


def brand(title, name):
    """2.2: takes the heading of the pages apart: RINO, what it stands for, and whose it is.

    Args:
        title: The title from server.conf.
        name: Name of the deployment, or nothing.

    Returns:
        A dictionary with mark, title and name.
    """
    mark, _, rest = title.partition(" - ")
    return {"mark": mark, "title": rest, "name": name}


def private_address(url):
    """Is this https:// address a private IPv4 address, as in lab mode?"""
    m = re.fullmatch(r"https://([0-9.]+)", url)
    try:
        ip = ipaddress.IPv4Address(m[1]) if m else None
    except ValueError:
        return False
    return bool(ip) and (ip.is_private or ip in ipaddress.IPv4Network("100.64.0.0/10"))


def load(path):
    """Reads and checks the settings. Raises ValueError with a text that says what to change."""
    try:
        return _load(path)
    except configparser.Error as e:
        raise ValueError(str(e).replace("\n", " ")) from None


def _load(path):
    """Reads every setting, then checks them against each other.

    Args:
        path: Path of the file.

    Returns:
        The Config, with warnings about what is ignored.

    Raises:
        ValueError: At the first setting that is wrong.
    """
    # Within a line only "# " (with the space) starts a comment: colors start with "#" too.
    cp = configparser.ConfigParser(inline_comment_prefixes=("# ",), interpolation=None)
    with open(path, encoding="utf-8") as fh:
        cp.read_file(fh)

    def get(section, key, default):
        """Reads a text. An empty one counts as missing.

        Args:
            section: Name of the section.
            key: Name of the setting.
            default: Used if it is missing.

        Returns:
            The value.
        """
        return cp.get(section, key, fallback="").strip() or default

    def num(section, key, default, kind=float):
        """Reads a number.

        Args:
            section: Name of the section.
            key: Name of the setting.
            default: Used if it is missing.
            kind: int or float.

        Returns:
            The number.

        Raises:
            ValueError: If it is not one.
        """
        text = str(get(section, key, default))
        try:
            return kind(text)
        except ValueError:
            raise ValueError(
                f"[{section}] {key} = {text} is not a {'whole ' if kind is int else ''}number"
            ) from None

    def yes(section, key, default):
        """Reads a yes or no.

        Args:
            section: Name of the section.
            key: Name of the setting.
            default: Used if it is missing.

        Returns:
            True or False.

        Raises:
            ValueError: If it is something else.
        """
        text = str(get(section, key, "yes" if default else "no")).lower()
        if text not in cp.BOOLEAN_STATES:
            raise ValueError(f"[{section}] {key} = {text} must be yes or no")
        return cp.BOOLEAN_STATES[text]

    # Read everything. The defaults here are those of server.conf.example.
    c = Config(
        title=named(
            get("website", "title", "RINO - Repeater Input Network Observatory"),
            get("website", "name", ""),
        ),
        club=club_name(get("website", "club", "")),
        about="\n".join(p.strip() for p in get("website", "about", "").splitlines() if p.strip())[
            :5000
        ],
        listen=get("network", "listen", "127.0.0.1"),
        port=num("network", "port", 8080, int),
        tls_cert=get("network", "tls_cert", ""),
        tls_key=get("network", "tls_key", ""),
        data_dir=get("storage", "directory", "/var/lib/rino").rstrip("/"),
        session_hours=num("website", "session_hours", 12),
        max_upload_mb=num("storage", "max_upload_mb", 100),
        keep_days=num("storage", "keep_days", 90),
        max_gb=num("storage", "max_gb", 25),
        site_max_gb=num("storage", "site_max_gb", 0),
        archive_gb=num("storage", "archive_gb", 5),
        archive_days=num("storage", "archive_days", 7),
        trust_days=num("access", "trust_days", 30),
        min_free_gb=num("storage", "min_free_gb", 2),
        position_tolerance_m=num("receivers", "position_tolerance_m", 100),
        log_format=get("network", "log_format", "text").lower(),
        group_window_s=num("website", "group_window_seconds", 1.5),
        circle_miles=num("map", "circle_miles", 10),
        map_style=get("map", "style", "street").lower(),
        circle_show=yes("map", "circle_show", True),
        circle_color=get("map", "circle_color", "").lower(),
        bloom=num("map", "bloom", 1.3),
        join=yes("receivers", "join", True),
        status_page=get("website", "status_page", "auto").lower(),
        heartbeat_keep_days=num("receivers", "heartbeat_keep_days", 30),
        log_keep_days=num("logging", "keep_days", 400),
        access_days=num("access", "shared_password_days", 30),
        offline_minutes=num("receivers", "offline_minutes", 2.5),
        logout_minutes=num("access", "logout_minutes", 60),
        brand=brand(
            get("website", "title", "RINO - Repeater Input Network Observatory"),
            get("website", "name", ""),
        ),
        circle_width=num("map", "circle_width", 2.5),
        circle_fill=num("map", "circle_fill", 14),
        mfa=get("access", "mfa", "admins").lower(),
        lab_without_app=yes("access", "lab_without_app", False),
        public_url=get("access", "public_url", "").rstrip("/"),
        mail_enabled=yes("email", "enabled", False),
        mail_host=get("email", "host", ""),
        mail_port=num("email", "port", 587, int),
        mail_security=get("email", "security", "starttls").lower(),
        mail_user=get("email", "username", ""),
        mail_password=cp.get("email", "password", fallback="", raw=True).strip(),
        mail_from=get("email", "from", ""),
        colors={k: get("colors", k, v).lower() for k, v in COLORS.items()},
        locate=yes("location", "enabled", True),
        locate_min_sites=num("location", "min_sites", 3, int),
        locate_exponent=num("location", "distance_exponent", 3.5),
        locate_spread_db=num("location", "spread_db", 8),
        locate_reach_miles=num("location", "reach_miles", 8),
        tile_url=get("map", "tile_url", "https://tile.openstreetmap.org/{z}/{x}/{y}.png"),
        tile_attribution=get("map", "attribution", "© OpenStreetMap contributors"),
    )
    # Typing errors in names are reported, but do not stop the server.
    for section in cp.sections():
        if section not in KNOWN:
            c.warnings.append(f"[{section}] is not a known section and is ignored")
        elif section != "colors":
            c.warnings += [
                f"[{section}] {key} is not a known setting and is ignored"
                for key in cp[section]
                if key not in KNOWN[section].split()
            ]
    # Numbers must be in their range.
    for name, (section, key, lo, hi) in LIMITS.items():
        value = getattr(c, name)
        if not math.isfinite(value) or not lo <= value <= hi:
            raise ValueError(f"[{section}] {key} = {value:g} must be from {lo:g} to {hi:g}")
    if c.max_upload_mb / 1000 > min(c.max_gb, c.site_max_gb or c.max_gb / 2):
        raise ValueError("[storage] max_upload_mb is larger than the space that one site may use")
    # Settings of earlier versions that would weaken the login no longer count.
    if not yes("access", "login_required", True):
        c.warnings.append(
            "[access] login_required = no is no longer possible: since version 1.8.1 nothing can be "
            "seen without a login"
        )
    if c.status_page not in ("auto", "login", "local"):
        raise ValueError("[website] status_page must be auto, login or local")
    if c.log_format not in ("text", "json"):
        raise ValueError("[network] log_format must be text or json")
    if c.mfa in ("off", "optional"):
        c.warnings.append(
            f"[access] mfa = {c.mfa} is no longer possible: administrators always need an "
            "authenticator app. It is read as 'admins'"
        )
        c.mfa = "admins"
    # 2.0.2: only for a server that is reached by a private IP address. With a domain name, or with
    # an
    # address on the internet, the app stays required whatever the file says.
    if c.lab_without_app and not private_address(c.public_url):
        c.warnings.append(
            "[access] lab_without_app = yes counts only in lab mode with a private IP address. "
            "Authenticator apps are required"
        )
        c.lab_without_app = False
    if c.circle_miles == 0:  # up to version 1.6 this was how to have no circles
        c.circle_miles, c.circle_show = 10.0, False
    from .accounts import EMAIL_RE, SETTINGS, check_settings

    try:
        check_settings({k: getattr(c, k) for k in SETTINGS})
    except ValueError as e:
        raise ValueError(f"[map] or [access]: {e}") from None
    # Email needs a server, a sender, and an address for the links in it.
    if c.mail_enabled:
        if not c.mail_host or not EMAIL_RE.search(c.mail_from):
            raise ValueError("[email] host and from are needed when enabled = yes")
        if not c.public_url.startswith("https://"):
            raise ValueError(
                "[access] public_url must be the https:// address of this website, "
                "because password links in emails point to it"
            )
        if c.mail_security not in ("starttls", "tls", "none"):
            raise ValueError("[email] security must be starttls, tls or none")
        if c.mail_security == "none" and c.mail_host not in ("localhost", "127.0.0.1"):
            raise ValueError(
                "[email] security = none is allowed only for a mail server on this machine"
            )
    # Colors and the look of the map.
    for name, value in c.colors.items():
        if not re.fullmatch(r"#[0-9a-f]{6}", value):
            raise ValueError(
                f"[colors] {name} = {value} is not a color. Use # and six digits, such as #0b4672"
            )
    unknown = set(cp["colors"]) - set(COLORS) if cp.has_section("colors") else None
    if unknown:
        raise ValueError(f"[colors] has an unknown setting: {', '.join(sorted(unknown))}")
    if c.map_style not in ("street", "dark"):
        raise ValueError("[map] style must be street or dark")
    # Passwords never travel unencrypted, not even by mistake.
    if c.listen not in ("127.0.0.1", "::1", "localhost") and not c.tls_cert:
        raise ValueError(
            "[network] listen is a public address, so tls_cert and tls_key are "
            "required: this server never sends passwords unencrypted"
        )
    return c
