"""A printed page that holds nothing is named (docs/09 P150-2).

A watch page printed two pages, the second holding only the running header
and footer: the margin that had spaced the video's details from the
comments clean mode hides, 24 px kept in a flex column's height, ran the
layout past the first page. Nothing said so. These tests print small pages with Chromium, as the render does, and read
which pages paint nothing inside their margins; the watch page itself is
held in `tests/test_watch_page.py`.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from playwright.async_api import async_playwright
from pypdf import PdfReader

from webshot.render.blank_pages import blank_pages_warning, margin_points
from webshot.render.pdfium_bridge import blank_pages

#: The default `--margin`, in points.
MARGIN = 0.6 * 72

#: A page at the default paper and margins holds 940 px of layout at scale 1.
FILLED = '<div style="height: 900px">The first page holds these words.</div>'

HEADER = '<div style="font-size: 8px; width: 100%; text-align: center">Header</div>'
FOOTER = (
    '<div style="font-size: 8px; width: 100%; text-align: center">'
    'Page <span class="pageNumber"></span> of <span class="totalPages"></span></div>'
)


def _print(body: str, path: Path) -> Path:
    async def run() -> bytes:
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            try:
                page = await browser.new_page()
                await page.set_content(
                    "<!doctype html><html><body style='margin: 0; font: 14px Arial'>"
                    f"{body}</body></html>"
                )
                return await page.pdf(
                    format="Letter",
                    margin=dict.fromkeys(("top", "right", "bottom", "left"), "0.6in"),
                    print_background=True,
                    display_header_footer=True,
                    header_template=HEADER,
                    footer_template=FOOTER,
                )
            finally:
                await browser.close()

    path.write_bytes(asyncio.run(run()))
    return path


@pytest.mark.browser
@pytest.mark.parametrize(
    ("body", "pages", "blank"),
    [
        # The watch page's shape: words, then a margin that starts a page. A
        # flex item takes its last child's margin into its height, which
        # Chromium does not cut at the break; in a plain block it does.
        (
            '<div style="display: flex"><div style="flex: 1">'
            + FILLED
            + '<div style="margin-bottom: 80px"></div></div></div>',
            2,
            (2,),
        ),
        (
            '<div style="display: flow-root">'
            + FILLED
            + '<div style="margin-bottom: 80px"></div></div>',
            1,
            (),
        ),
        # Two page breaks in a row leave a page between them.
        (
            "<p>One.</p><div style='break-after: page'></div>"
            "<div style='break-after: page'></div><p>Two.</p>",
            3,
            (2,),
        ),
        # A page with a box of colour on it, or a picture, is not blank.
        (FILLED + '<div style="height: 80px; background: #ccc"></div>', 2, ()),
        (
            FILLED + '<img width="60" height="60" src="data:image/png;base64,'
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwAD"
            'hgGAWjR9awAAAABJRU5ErkJggg==">',
            2,
            (),
        ),
        # Nor is one holding a single word.
        (FILLED + '<p style="margin-top: 60px">End.</p>', 2, ()),
        # White on white is nothing.
        (FILLED + '<div style="height: 80px; background: #fff"></div>', 2, (2,)),
    ],
    ids=[
        "margin-in-a-flex-item",
        "margin-cut-at-the-break",
        "two-breaks",
        "grey-box",
        "picture",
        "a-word",
        "white-box",
    ],
)
def test_a_page_that_paints_nothing_inside_its_margins_is_named(
    tmp_path: Path, body: str, pages: int, blank: tuple[int, ...]
) -> None:
    pdf = _print(body, tmp_path / "printed.pdf")
    assert len(PdfReader(pdf).pages) == pages
    assert blank_pages(pdf, MARGIN) == blank
    # Read to its edges, the running header and footer are what it prints.
    assert blank_pages(pdf, 0.0) == ()


def test_the_margin_is_read_in_points() -> None:
    assert margin_points("0.6in") == pytest.approx(43.2)
    assert margin_points("12mm") == pytest.approx(34.0157, rel=1e-4)
    assert margin_points("2cm") == pytest.approx(56.6929, rel=1e-4)
    assert margin_points("40px") == pytest.approx(30.0)
    assert margin_points("0") == 0.0


def test_the_warning_names_each_blank_page() -> None:
    assert blank_pages_warning((), header_footer=True) is None
    assert blank_pages_warning((2,), header_footer=True) == (
        "Page 2 of the PDF prints nothing inside its margins, where only the "
        "running header and footer print: no text, no picture and no shape but "
        "white. The page's layout ran onto it with nothing to print there, as a "
        "trailing margin, a forced page break or an empty box does, so the PDF "
        "has a blank page."
    )
    assert blank_pages_warning((2, 5, 9), header_footer=False) == (
        "Pages 2, 5 and 9 of the PDF print nothing: no text, no picture and no "
        "shape but white. The page's layout ran onto them with nothing to print "
        "there, as a trailing margin, a forced page break or an empty box does, "
        "so the PDF has blank pages."
    )
