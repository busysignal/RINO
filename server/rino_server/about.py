"""2.3: the About page, which everybody can read, and the footer of all pages.

The first paragraph names the club that runs this server: [website] club in server.conf. Everything
else is about RINO itself, and is the same on every server. The page has no script, and shows nothing
about receivers, places or signals.

The page files in static/ hold the footer as text, so that it is there without any script. A test
compares them, and the client's status page, with footer().
"""

import html

# TODO: the user wants the address of the Suffolk County Radio Club's own GitHub here, once the
# repository has moved there. Until then tools/release.py reminds of it at every build.
REPOSITORY = "https://github.com/busysignal/RINO"
CLUB_SITE = "https://www.SuffolkCountyRadioClub.org"
CLUB_SHORT = "https://scrc.io"
NEW_TAB = 'target="_blank" rel="noopener noreferrer"'


FIXED = (REPOSITORY, CLUB_SITE, CLUB_SHORT)  # as they stand in the page files


def changed():
    """2.7: returns whether server.conf has other addresses than the page files."""
    return FIXED != (REPOSITORY, CLUB_SITE, CLUB_SHORT)


def with_links(text):
    """Puts the addresses from server.conf into a page.

    Args:
        text: The page.
    """
    for old, new in zip(FIXED, (REPOSITORY, CLUB_SITE, CLUB_SHORT)):
        text = text.replace(f'href="{old}"', f'href="{html.escape(new)}"')
    return text


def footer(about="/about"):
    """Writes the footer: copyright, the club, and the way to this page and to the source code.

    Args:
        about: Address of the About page.

    Returns:
        HTML in one line.
    """
    return (
        '<footer id="copyright">Copyright 2026-2027 Suffolk County Radio Club - '
        f'<a href="{html.escape(CLUB_SITE)}" {NEW_TAB}>www.SuffolkCountyRadioClub.org</a> | '
        f'<a href="{html.escape(CLUB_SHORT)}" {NEW_TAB}>SCRC.IO</a> | '
        f'<a href="{html.escape(about)}">About RINO</a> | '
        f'<a href="{html.escape(REPOSITORY)}" {NEW_TAB}>Source code</a></footer>'
    )


def whose(club):
    """Says whose server this is.

    Args:
        club: Name of the club from server.conf, or nothing.

    Returns:
        The first paragraph of the About page, as plain text.
    """
    if club:
        return (
            f"This is the {club} deployment of RINO, the Repeater Input Network Observatory. Club "
            "members and friends of the club host dedicated SDR (software-defined radio) systems, "
            "which report the signals they receive to this server."
        )
    return (
        "This is a deployment of RINO, the Repeater Input Network Observatory. Volunteers host "
        "dedicated SDR (software-defined radio) systems, which report the signals they receive to "
        "this server."
    )


def summary(club):
    """Writes the short text for the main page, one paragraph in each line.

    Args:
        club: Name of the club from server.conf, or nothing.
    """
    return (
        whose(club)
        + "\nIt helps to find interference and faults, and to keep the repeaters usable for everyone."
        "\nThe map, reports and recordings are for authorized users only."
    )


def page(brand, club):
    """Writes the About page.

    Args:
        brand: Mark, title and name of the deployment, from brand() in config.py.
        club: Name of the club from server.conf, or nothing.

    Returns:
        The whole page.
    """
    e = html.escape
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>About - {e(brand["mark"])} {e(brand["name"])}</title>
<link rel="icon" href="data:,">
<link rel="stylesheet" href="/theme.css">
<link rel="stylesheet" href="/static/style.css">
</head>
<body class="page">
<header>
  <h1><span id="mark">{e(brand["mark"])}</span> <span id="title">{e(brand["title"])}</span>
  <span id="server">{e(brand["name"])}</span> <span id="page">About</span></h1>
  <span class="spacer"></span>
  <a class="button" href="/">Main page</a>
</header>
<div class="content prose">
<section>
  <h2>About RINO</h2>
  <p>{e(whose(club))}</p>
</section>
<section>
  <h2>What it does</h2>
  <p>The receivers listen on the frequencies on which our repeaters receive. When one hears a signal,
  it records it and reports it here, and a map shows which sites could hear it. This helps the club
  find interference and faults, and keep the repeaters usable for everyone. The map, reports and
  recordings are for authorized users only.</p>
</section>
<section>
  <h2>Where the idea came from</h2>
  <p>This project is inspired by the work of LIMARC member
  <a href="https://www.qrz.com/db/NY2H" {NEW_TAB}>Louis Giudice, NY2H</a>. Together with other members
  of <a href="https://limarc.org" {NEW_TAB}>LIMARC</a>, Mr. Giudice built a project that used
  Raspberry Pi computers, SDRs and a static map of the LIMARC repeater footprint to help understand
  signal quality and reports from members and guests.</p>
</section>
<section>
  <h2>How it was built, and how your club can use it</h2>
  <p>RINO was built with Claude Code, by Anthropic. It is being released on the
  <a href="{html.escape(REPOSITORY)}" {NEW_TAB}>Suffolk County Radio Club GitHub</a> as open source under the MIT
  License, so that other clubs can use it and adapt it to their needs.</p>
  <p><a href="{html.escape(REPOSITORY)}" {NEW_TAB}>RINO on GitHub</a> |
  <a href="{html.escape(CLUB_SITE)}" {NEW_TAB}>Suffolk County Radio Club</a> |
  <a href="{html.escape(CLUB_SHORT)}" {NEW_TAB}>SCRC.IO</a></p>
</section>
</div>
{footer()}
</body>
</html>
"""
