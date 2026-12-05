"""Find printed pages that hold nothing, and say so (docs/09 P150-2).

A watch page printed two pages, the second holding only the running header
and footer: the margin that had spaced the video's details from the comments
clean mode hides, 24 px kept in a flex column's height, ran the layout past
the first page. Nothing said so. Two page breaks the page forces in a row,
or an empty box as tall as a page, do the same anywhere.

This module reads the rendered PDF and names each page that paints nothing
inside its margins: no text, no picture, no shading, and no shape in any
colour but white, the paper's, which Chromium fills every page with. The
running header and footer print in the margins, so a page holding only them
is named. Without them the margins are not WebShot's to vouch for (a page's
own `@page` margin stays in force then, docs/09 P115), so the whole page is
read.

It warns and does not correct. Chromium prints the document's page total in
the footer whatever pages it is asked to print, so a reprint without the
blank page would number the pages it kept "of" one more than it holds.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from pathlib import Path

from ..config import CaptureOptions
from .pdfium_bridge import PdfInkError, blank_pages

#: Points per unit of each length `--margin` accepts (`config.CSS_LENGTH`).
_POINTS = {"px": 0.75, "in": 72.0, "cm": 72 / 2.54, "mm": 72 / 25.4}


def margin_points(margin: str) -> float:
    """`--margin`, a CSS length, in points: its size on the paper."""
    for unit, points in _POINTS.items():
        if margin.endswith(unit):
            return float(margin[: -len(unit)]) * points
    return float(margin)  # "0", the one length CSS_LENGTH takes without a unit


async def find_blank_pages(rendered: Path, options: CaptureOptions) -> str | None:
    """The manifest warning for pages of the PDF at `rendered` that print
    nothing, or `None` when there are none. A PDF that cannot be read is said
    to be unchecked, never clean."""
    margin = margin_points(options.margin) if options.header_footer else 0.0
    try:
        found = await asyncio.to_thread(blank_pages, rendered, margin)
    except (OSError, PdfInkError) as exc:
        return (
            "WebShot could not read the PDF to check for a page that prints "
            f"nothing ({exc}), so the PDF may hold a blank page without a warning."
        )
    return blank_pages_warning(found, header_footer=options.header_footer)


def blank_pages_warning(found: Sequence[int], *, header_footer: bool) -> str | None:
    """The manifest warning naming the pages that print nothing, or `None`."""
    if not found:
        return None
    one = len(found) == 1
    if one:
        named = f"Page {found[0]} of the PDF prints nothing"
    else:
        listed = ", ".join(str(number) for number in found[:-1])
        named = f"Pages {listed} and {found[-1]} of the PDF print nothing"
    if header_footer:
        named += (
            f" inside {'its' if one else 'their'} margins, where only the running "
            "header and footer print"
        )
    return (
        f"{named}: no text, no picture and no shape but white. The page's layout "
        f"ran onto {'it' if one else 'them'} with nothing to print there, as a "
        "trailing margin, a forced page break or an empty box does, so the PDF "
        f"has {'a blank page' if one else 'blank pages'}."
    )
