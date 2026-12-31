"""Reads server.conf."""

import configparser
import ipaddress
import math
import re
from dataclasses import dataclass, field

from . import conffile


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
    join: str  # 2.1: who may ask to join. 3.0: "invited", "open" (everybody) or "no". 3.1: "queue"
    status_page: str  # 2.1: auto, login or local
    log_keep_days: float
    trust_days: float  # 2.6: browsers that need no code from the authenticator app
    access_days: float
    offline_minutes: float  # 2.2: without a heartbeat for this long, a site is offline
    logout_minutes: float  # 2.2: without activity for this long, a user is logged out. 0 = never
    brand: dict  # 2.2: the three parts of the heading: mark, title and name of the deployment
    warnings: list = field(default_factory=list)
    alert_email: bool = False  # 3.0: Super Admins get security alerts by email
    join_email: bool = True  # 2.8: Super Admins get an email when a client asks to join
    new_channels: str = ""  # 2.8: what new receivers usually listen to
    installer_url: str = ""
    tuned: dict = field(default_factory=dict)  # 2.7: options that replace fixed values, see TUNED
    backup_folder: str = "/var/backups/rino"
    backup_keep: int = 7
    backup_recordings: bool = True
    backup_time: str = "03:20"

    @property
    def db_path(self):
        """Path of the database."""
        return self.data_dir + "/rino.db"

    @property
    def website_path(self):
        """Path of the file that says which settings were changed on the website."""
        return self.data_dir + "/website-settings.json"


# 2.7: options that replace fixed values of the program. See conffile.tuned() for what the columns mean.
DAY = 86400
TUNED = {
    ("website", "source_url"): (
        "about",
        "REPOSITORY",
        "https://github.com/busysignal/RINO",
        0,
        0,
        None,
    ),
    ("website", "club_url"): (
        "about",
        "CLUB_SITE",
        "https://www.SuffolkCountyRadioClub.org",
        0,
        0,
        None,
    ),
    ("website", "club_short_url"): ("about", "CLUB_SHORT", "https://scrc.io", 0, 0, None),
    ("website", "notice_days"): ("devices", "NOTICE_S", 14.0, 0, 365, DAY),
    ("access", "min_password"): ("accounts", "MIN_PASSWORD", 10, 8, 128, 1),
    ("access", "recheck_minutes"): ("accounts", "RECENT_S", 15.0, 1, 240, 60),
    ("access", "code_minutes"): ("accounts", "CODE_S", 5.0, 1, 30, 60),
    ("access", "reset_minutes"): ("accounts", "RESET_S", 30.0, 5, 1440, 60),
    ("access", "invite_hours"): ("accounts", "INVITE_S", 48.0, 1, 720, 3600),
    ("access", "attempt_minutes"): ("accounts", "WINDOW_S", 15.0, 1, 1440, 60),
    ("access", "login_attempts"): ("accounts", "PAIR_TRIES", 10, 3, 100, 1),
    ("access", "login_attempts_account"): ("accounts", "ACCOUNT_TRIES", 30, 5, 1000, 1),
    ("access", "login_attempts_address"): ("accounts", "ADDRESS_TRIES", 60, 5, 10000, 1),
    ("access", "code_attempts"): ("accounts", "CODE_TRIES", 8, 3, 50, 1),
    ("access", "reset_attempts"): ("accounts", "RESET_TRIES", 5, 1, 50, 1),
    ("access", "map_link_days"): ("maplink", "VIEWER_S", 30.0, 1, 365, DAY),
    ("access", "map_link_log_minutes"): ("maplink", "OPENED_AGAIN_S", 10.0, 0, 1440, 60),
    ("receivers", "heartbeat_seconds"): ("devices", "TICK_S", 15, 5, 60, 1),
    ("receivers", "second_check_seconds"): ("devices", "SECOND_CHECK_S", 10.0, 0, 600, 1),
    ("receivers", "clock_limit_seconds"): ("db", "CLOCK_LIMIT_S", 2.0, 0.1, 60, 1),
    ("receivers", "silent_seconds"): ("app", "STALE_S", 20.0, 15, 600, 1),
    ("receivers", "uploads_per_site"): ("app", "UPLOADS_PER_SITE", 3, 1, 20, 1),
    ("receivers", "uploads_all"): ("app", "UPLOADS_ALL", 16, 1, 200, 1),
    ("receivers", "upload_idle_seconds"): ("app", "UPLOAD_IDLE_S", 60.0, 5, 600, 1),
    ("receivers", "upload_min_kb"): ("app", "UPLOAD_RATE", 8.0, 0.5, 1000, 1000),
    ("receivers", "hot_celsius"): ("health", "HOT_C", 80.0, 40, 110, 1),
    ("receivers", "queue_hours"): ("health", "QUEUE_S", 1.0, 0.1, 720, 3600),
    ("receivers", "trail_keep_days"): ("trails", "KEEP_DAYS", 30.0, 1, 3650, 1),
    ("receivers", "invite_days"): ("enroll", "INVITE_DAYS", 7.0, 0.04, 90, 1),
    ("receivers", "requests_per_second"): ("watch", "SITE_RATE", 20.0, 1, 1000, 1),
    ("receivers", "requests_at_once"): ("watch", "SITE_BURST", 200, 20, 10000, 1),
    ("receivers", "wrong_tokens_minute"): ("watch", "FAILS", 30, 5, 10000, 1),
    ("receivers", "wrong_tokens_minute_address"): (
        "watch",
        "FAILS_ADDRESS",
        300,
        10,
        100000,
        1,
    ),
    ("receivers", "join_wait_days"): ("enroll", "WAIT_DAYS", 7.0, 1, 90, 1),
    ("receivers", "uninvited_wait_days"): ("enroll", "QUEUE_DAYS", 7.0, 0.04, 90, 1),
    ("receivers", "uninvited_waiting"): ("enroll", "QUEUE_WAITING", 10, 1, 1000, 1),
    ("receivers", "uninvited_per_address"): ("enroll", "QUEUE_ADDRESS", 2, 1, 1000, 1),
    ("receivers", "join_waiting"): ("enroll", "MOST_WAITING", 50, 1, 1000, 1),
    ("receivers", "join_per_hour"): ("enroll", "ADDRESS_ASKS", 20, 1, 1000, 1),
    ("receivers", "join_emails_per_hour"): ("enroll", "MAILS", 5, 1, 100, 1),
    ("receivers", "token_overlap_hours"): ("enroll", "OVERLAP_S", 24.0, 1, 168, 3600),
    ("receivers", "join_per_hour_all"): ("enroll", "ALL_ASKS", 200, 1, 10000, 1),
    ("network", "write_queue"): ("app", "WRITE_QUEUE", 300, 20, 10000, 1),
    ("network", "read_queue"): ("app", "READ_QUEUE", 300, 20, 10000, 1),
    ("network", "door_queue"): ("app", "DOOR_QUEUE", 100, 10, 10000, 1),
    ("network", "media_queue"): ("app", "MEDIA_QUEUE", 4, 1, 50, 1),
    ("network", "open_maps"): ("app", "STREAMS", 300, 10, 10000, 1),
    ("network", "open_maps_address"): ("app", "STREAMS_PER_ADDRESS", 30, 1, 10000, 1),
    ("network", "max_audio_mb"): ("app", "MAX_AUDIO_BYTES", 80.0, 5, 2000, 1e6),
    ("storage", "warn_percent"): ("health", "FULL", 80.0, 10, 100, 0.01),
    ("location", "times_apart_seconds"): ("db", "SPREAD_S", 3.0, 0.5, 60, 1),
    ("location", "level_at_1km_db"): ("locate", "LEVEL_1KM", 45.0, 0, 120, 1),
    ("location", "level_spread_db"): ("locate", "LEVEL_SPREAD", 12.0, 1, 40, 1),
    ("location", "margin_km"): ("locate", "MARGIN_KM", 30.0, 5, 300, 1),
    ("location", "grid_cells"): ("locate", "CELLS", 160, 40, 400, 1),
    ("analysis", "suggest_score"): ("match", "SUGGEST", 0.8, 0.5, 0.99, 1),
    ("analysis", "chance"): ("match", "CHANCE", 0.05, 0.001, 0.5, 1),
    ("analysis", "model_limit"): ("match", "MODEL_MOST", 1.6, 0.1, 20, 1),
    ("analysis", "sdr_error_ppm"): ("match", "SDR_PPM", 0.5, 0.05, 20, 1),
    ("analysis", "page_size"): ("analysis", "PAGE", 100, 10, 1000, 1),
    ("analysis", "heard_again_days"): ("analysis", "NOTICE_S", 7.0, 0, 365, DAY),
}


KNOWN = {
    "website": "name club status_page title about session_hours group_window_seconds",
    "network": "listen port tls_cert tls_key log_format",
    "storage": "directory max_upload_mb keep_days max_gb site_max_gb min_free_gb archive_gb archive_days",
    "receivers": "position_tolerance_m heartbeat_keep_days join offline_minutes join_email new_channels installer_url",
    "logging": "keep_days alert_email",
    "map": "style circle_show circle_miles circle_color circle_width circle_fill tile_url attribution bloom",
    "access": "login_required mfa lab_without_app public_url shared_password_days logout_minutes trust_days",
    "email": "enabled host port security username password from",
    "location": "enabled min_sites distance_exponent spread_db reach_miles",
    "colors": " ".join(COLORS),
    "analysis": "",
    "backup": "folder keep recordings time",
}
for _section, _name in TUNED:
    KNOWN[_section] = f"{KNOWN[_section]} {_name}".strip()
# What the server uses without the line, where server.conf.example shows something else.
MISSING = {
    "email.host": "",
    "email.from": "",
    "access.public_url": "",
    "receivers.join": "invited",  # 3.1: only new installations begin with "queue"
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
    "backup_keep": ("backup", "keep", 0, 10000),
    "bloom": ("map", "bloom", 0, 3),
    "mail_port": ("email", "port", 1, 65535),
    "locate_min_sites": ("location", "min_sites", 3, 50),
    "locate_exponent": ("location", "distance_exponent", 2, 6),
    "locate_spread_db": ("location", "spread_db", 3, 20),
    "locate_reach_miles": ("location", "reach_miles", 1, 100),
}


INSTALLER = "https://raw.githubusercontent.com/busysignal/RINO/main/install-client.sh"


def channels(text):
    """2.8: reads frequencies with their tones, such as "441.625:162.2, 144.61:162.2".

    Args:
        text: The text to read.

    Returns:
        [(MHz, Hz), ...]

    Raises:
        ValueError: If it is something else.
    """
    out = []
    for part in text.replace(";", ",").split(","):
        if not part.strip():
            continue
        m = re.fullmatch(r"([0-9]{1,4}(?:\.[0-9]{1,6})?):([0-9]{2,3}(?:\.[0-9])?)", part.strip())
        if not m or not 1 <= float(m[1]) <= 6000 or not 60 <= float(m[2]) <= 260:
            raise ValueError(
                f"'{part.strip()[:30]}' is not a frequency in MHz and its tone in Hz, such as 441.625:162.2"
            )
        out.append((float(m[1]), float(m[2])))
    if len(out) > 20:
        raise ValueError("at most 20 frequencies")
    return out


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
        join=get("receivers", "join", "invited").lower(),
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
    # 2.7: options that replace fixed values, and the backup.
    c.tuned = conffile.tuned(lambda section, name: get(section, name, ""), TUNED)
    c.backup_folder = get("backup", "folder", "/var/backups/rino").rstrip("/")
    c.backup_keep = num("backup", "keep", 7, int)
    c.backup_recordings = yes("backup", "recordings", True)
    c.backup_time = get("backup", "time", "03:20")
    if not re.fullmatch(r"/[A-Za-z0-9._/-]+", c.backup_folder):
        raise ValueError("[backup] folder must be a path such as /var/backups/rino")
    if not re.fullmatch(r"([01][0-9]|2[0-3]):[0-5][0-9]", c.backup_time):
        raise ValueError("[backup] time must be a time of day such as 03:20")
    if c.join in ("yes", "on", "true", "1"):
        # 3.0: before, this meant that everybody could ask. Now only who was invited can.
        c.join = "invited"
        c.warnings.append(
            "[receivers] join = yes now means that only invited receivers can ask to join. For everybody, as "
            "before 3.0: join = open"
        )
    elif c.join in ("off", "false", "0"):
        c.join = "no"
    if c.join not in ("no", "invited", "queue", "open"):
        raise ValueError("[receivers] join must be invited, queue, open or no")
    c.alert_email = yes("logging", "alert_email", False)
    c.join_email = yes("receivers", "join_email", True)
    c.new_channels = get("receivers", "new_channels", "441.625:162.2, 144.61:162.2")
    try:
        channels(c.new_channels)
    except ValueError as e:
        raise ValueError(f"[receivers] new_channels: {e}") from None
    c.installer_url = get("receivers", "installer_url", INSTALLER)
    if not re.fullmatch(r"https://[A-Za-z0-9._~/-]{3,200}", c.installer_url):
        raise ValueError("[receivers] installer_url must be an address that starts with https://")
    beat = c.tuned.get(("devices", "TICK_S"), 15)
    if c.offline_minutes * 60 < 2 * beat:
        raise ValueError(
            "[receivers] offline_minutes must be at least twice as long as heartbeat_seconds"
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
