"""A video site's watch page, printed for reading (docs/09 P120-6).

Two watch pages captured with the defaults printed the site's bar ("Skip
navigation", "Sign in") over a black, unloaded player, a rail of related
videos whose thumbnails printed blank, and a date only as "2y ago". Nothing on
the printed pages said when the video was published or when it was captured,
and the text layer held about a quarter of the bundle's text, most of the rest
being the related rail's titles.

In clean mode a watch page is printed without the bar, the player and the
related rail, which are the site's and not the video's, and the description
is opened with the rest of the page's closed regions (`collapsed.py`). Its
chapter strip wraps, and the gap left above the hidden comments goes
(`WATCH_PAGE_CSS`, docs/09 P150-2, P150-3). The
footer of every page then says when the video was published and by whom, as
the page itself declares it (`discovered_metadata`), and the day it was
captured. In faithful mode nothing here applies: the page prints as it was
shown.

The elements are named by the site's own custom elements and ids, and only on
a watch page's address, so no other page's `#player` or `#secondary` is
touched.
"""

from __future__ import annotations

from datetime import date
from urllib.parse import parse_qs, urlsplit

from .discover import DiscoveredMetadata

#: The hosts a watch page is served from.
WATCH_HOSTS = frozenset({"www.youtube.com", "youtube.com", "m.youtube.com"})

#: What clean mode hides on a watch page: the site's bar, which holds "Skip
#: navigation" and "Sign in" and is fixed to the window; the player and the
#: boxes that hold it, which print black without a loaded video; and the rail
#: of related videos, wherever the layout puts it, and the comments. And a
#: recorded live stream's chat replay, a frame the narrow layout the page
#: prints in puts above the title: it printed as an empty box a third of a
#: page tall, which the capture's notes took for the player (docs/09 P135-7).
WATCH_PAGE_NOISE: tuple[str, ...] = (
    "ytd-masthead",
    "#masthead-container",
    "#player",
    "#full-bleed-container",
    "ytd-player",
    "#secondary",
    "ytd-watch-next-secondary-results-renderer",
    "ytd-comments",
    "#chat-container",
    "ytd-live-chat-frame",
)


#: What clean mode changes on a watch page beside what it hides, adopted after
#: its own print stylesheet and before `--css`, which keeps the last word.
#:
#: The 24 px the site sets below the video's details spaces them from the
#: comments, which clean mode hides. The details sit in the page's main
#: column, a flex item, which takes that margin into its height, and Chromium
#: does not cut it at a page break: on a page whose details nearly filled the
#: paper, it started a page that held only the running header and footer
#: (docs/09 P150-2).
#:
#: The chapter strip scrolls sideways on screen: a box that clips what it does
#: not show, around a row of cards that does not wrap, capped at 160 px and
#: shifted as the arrows are pressed, each card a fixed 165 px. Printed, it
#: showed the cards that fit the page's width and cut the next mid-word, and a
#: title released from its two-line clamp ran past its card and was cut at the
#: row's cap. Here it wraps, and each card takes its title's height (P150-3).
#: Only a strip of chapter cards: the site's other card shelves were not
#: measured.
WATCH_PAGE_CSS = """
ytd-watch-metadata { margin-bottom: 0 !important; }
ytd-horizontal-card-list-renderer:has(ytd-macro-markers-list-item-renderer)
    #scroll-container {
    overflow: visible !important;
}
ytd-horizontal-card-list-renderer:has(ytd-macro-markers-list-item-renderer) #items {
    white-space: normal !important;
    max-height: none !important;
    transform: none !important;
}
ytd-horizontal-card-list-renderer:has(ytd-macro-markers-list-item-renderer) .arrow {
    display: none !important;
}
ytd-macro-markers-list-item-renderer {
    height: auto !important;
    vertical-align: top !important;
}
ytd-macro-markers-list-item-renderer #endpoint { height: auto !important; }
"""


def is_watch_page(url: str) -> bool:
    """Whether `url` is a video's watch page: `/watch?v=…` on the site."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or parts.hostname not in WATCH_HOSTS:
        return False
    return parts.path == "/watch" and bool(parse_qs(parts.query).get("v"))


def watch_page_note(discovered: DiscoveredMetadata, captured: date) -> str:
    """The footer's line: when the video was published, by whom, and the capture.

    The date and the channel are `discovered_metadata`'s, what the page
    declares: on a watch page, its VideoObject's schema.org `uploadDate` (or
    a `datePublished` that comes before it) and `author`. The date and the
    author of the comment the site nests in that VideoObject are never read
    (docs/09 P150-1). A value the page did not declare is left out rather
    than guessed.
    """
    published = ""
    if discovered.date and discovered.author:
        published = f"Published {discovered.date} by {discovered.author}. "
    elif discovered.date:
        published = f"Published {discovered.date}. "
    elif discovered.author:
        published = f"By {discovered.author}. "
    return f"{published}Captured {captured.isoformat()}."
