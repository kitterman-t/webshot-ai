"""Page text a fixed or sticky box prints over, named in a warning (docs/09 P83).

Chromium prints a box fixed to the window on every page, at the same place, so
a site's pinned header or notice bar covers lines of text on page after page,
which a reader on screen would have scrolled out from under it. A sticky box
prints once, where the window left it. Before this check nothing
said so; P79 hid the consent managers' dialogs by name and left every other
box, which this check now reports instead.

The tests hold it from both sides. It must fire on the box that covers text,
counting exactly the characters under it on each printed page. And it must
stay quiet on the boxes that only look like it: a sticky masthead printed in
its place, a badge in the gutter, a panel faded to a tint, a layer that paints
nothing but catches clicks, a line the page raises above the box, and a
consent dialog P79 already hid. The measurement itself must leave the page as
it found it, because the journey walker goes on using the page.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from playwright.async_api import async_playwright
from pypdf import PdfReader

from webshot.capture.prepare import EXCLUDE_SHEET_JS
from webshot.cli import main
from webshot.ocr.tesseract import tesseract_executable
from webshot.render.covering import (
    INK_ATTRIBUTE,
    LAYOUT_MOVED_SCRIPT,
    MARK_BOXES_SCRIPT,
    NO_FILTER_ID,
    RESTORE_BOXES_SCRIPT,
    CoveredText,
    Covering,
    MarkedBox,
    covered_text_warnings,
    measure,
    unread_text,
)
from webshot.render.pdfium_bridge import Glyph, Ink, PageInk

FIXTURE = Path(__file__).parent / "fixtures" / "covering_boxes_page.html"
REBUILT_CHART = FIXTURE.with_name("covering_rebuilt_chart_page.html")

BAR = (9, 9, 9)
STICKY = (8, 8, 8)
OTHER = (7, 7, 7)


def _text(
    order: int, x: float, y: float, chars: str, color=(0, 0, 0), alpha: float = 1.0
):
    """A text object of one line and its glyphs, 6pt apart, starting at `x`."""
    ink = Ink(order, "text", (x, y - 4, x + 6 * len(chars), y + 4), color, alpha)
    glyphs = [
        Glyph(
            index=order * 100 + offset,
            order=-1 if char == " " else order,
            char=char,
            x=x + 6 * offset + 3,
            y=y,
            baseline=y - 3,
        )
        for offset, char in enumerate(chars)
    ]
    return ink, glyphs


def _page(number: int, *objects: tuple[Ink, list[Glyph]] | Ink) -> PageInk:
    inks: list[Ink] = []
    glyphs: list[Glyph] = []
    for item in objects:
        if isinstance(item, Ink):
            inks.append(item)
        else:
            inks.append(item[0])
            glyphs.extend(item[1])
    return PageInk(number=number, inks=tuple(inks), glyphs=tuple(glyphs))


def _bar(order: int, alpha: float = 1.0, color=BAR) -> Ink:
    """The box's background: a band from y 0 to 50 across the page."""
    return Ink(order, "path", (0, 0, 600, 50), color, alpha)


BOXES = (
    MarkedBox(name="div.bar", position="fixed", code=BAR),
    MarkedBox(name="th.sticky", position="sticky", code=STICKY),
    MarkedBox(name="div.other", position="fixed", code=OTHER),
)


def test_text_drawn_before_the_box_and_under_it_is_covered() -> None:
    found = measure([_page(1, _text(0, 10, 20, "hidden words"), _bar(1))], BOXES)
    assert found == (
        Covering(
            name="div.bar",
            position="fixed",
            pages=(1,),
            printed=(1,),
            characters=11,
            lines=1,
            sample="hidden words",
        ),
    )


def test_text_the_page_raises_above_the_box_is_not() -> None:
    """Drawn after the box, so on top of it: z-order counts, not overlap."""
    assert measure([_page(1, _bar(0), _text(1, 10, 20, "raised"))], BOXES) == ()


def test_a_box_drawn_at_under_half_opacity_hides_nothing() -> None:
    assert (
        measure([_page(1, _text(0, 10, 20, "tinted"), _bar(1, alpha=0.3))], BOXES) == ()
    )


def test_text_nobody_can_read_cannot_be_covered() -> None:
    """The invisible layer WebShot prints recognized text in is drawn at 1%."""
    page = _page(1, _text(0, 10, 20, "recognized", alpha=0.01), _bar(1))
    assert measure([page], BOXES) == ()


def test_only_the_centre_of_a_character_counts() -> None:
    """A line whose glyphs' centres sit just above the band is not covered."""
    assert measure([_page(1, _text(0, 10, 52, "above"), _bar(1))], BOXES) == ()


def test_a_fixed_box_over_another_is_chrome_over_chrome_but_a_sticky_box_is_the_page() -> (
    None
):
    page = _page(
        1,
        _text(0, 10, 10, "other", color=OTHER),
        _text(1, 10, 30, "heading", color=STICKY),
        _bar(2),
    )
    (found,) = measure([page], BOXES)
    assert (found.name, found.characters, found.sample) == ("div.bar", 7, "heading")


def test_a_box_does_not_cover_its_own_text() -> None:
    assert measure([_page(1, _bar(0), _text(1, 10, 20, "own", color=BAR))], BOXES) == ()


def test_a_box_whose_colours_did_not_take_is_not_measured() -> None:
    unmarked = (
        MarkedBox(name="div.bar", position="fixed", code=BAR, unmarked="kept color"),
    )
    assert measure([_page(1, _text(0, 10, 20, "words"), _bar(1))], unmarked) == ()


def test_pages_lines_and_the_sample_are_counted_across_pages() -> None:
    pages = [
        _page(1, _text(0, 10, 40, "first line"), _text(1, 10, 20, "second"), _bar(2)),
        _page(2, _text(0, 10, 300, "clear"), _bar(1)),
        _page(3, _text(0, 10, 20, "third"), _bar(1)),
    ]
    (found,) = measure(pages, BOXES)
    assert found.pages == (1, 3)
    assert found.printed == (1, 2, 3)
    assert found.characters == len("firstline") + len("second") + len("third")
    assert found.lines == 3
    assert found.sample == "first line"


def test_the_sample_stops_at_the_first_character_the_box_leaves_uncovered() -> None:
    """A line running out from under a corner box is quoted only where covered."""
    box = Ink(1, "path", (0, 0, 40, 50), BAR, 1.0)
    (found,) = measure([_page(1, _text(0, 10, 20, "abc defgh"), box)], BOXES)
    assert found.sample == "abc d"
    assert found.characters == 4


def _covering(**changes: Any) -> Covering:
    fields: dict[str, Any] = {
        "name": "div#bar.notice",
        "position": "fixed",
        "pages": (1, 2, 3),
        "printed": (1, 2, 3),
        "characters": 120,
        "lines": 6,
        "sample": "Under the bar",
        "reach": "alone",
    }
    fields.update(changes)
    return Covering(**fields)


def test_a_name_that_matches_more_than_the_box_is_not_offered_as_an_exclude() -> None:
    """`--exclude "div"` would hide every div on the page (review of #312)."""
    [warning] = covered_text_warnings(
        CoveredText(
            boxes=1, pages=3, coverings=(_covering(name="div", reach="shared"),)
        )
    )
    assert "Pass --exclude" not in warning
    assert warning.endswith(
        "div names other elements of the page too, so --exclude with it would hide "
        "them as well; a --css rule written for this box removes it alone."
    )


def test_a_name_that_matches_no_element_is_not_offered_and_not_called_shared() -> None:
    """Cut short, or in a shadow root: nothing else would be hidden either."""
    [warning] = covered_text_warnings(
        CoveredText(boxes=1, pages=3, coverings=(_covering(reach="unmatched"),))
    )
    assert "Pass --exclude" not in warning and "other elements" not in warning
    assert warning.endswith(
        "Its name matches no element of the page's document as a selector (it was "
        "cut short, or the box is inside a shadow root), so --exclude is not offered."
    )


def test_the_warning_names_the_box_its_pages_and_how_much_it_covers() -> None:
    assert covered_text_warnings(
        CoveredText(boxes=2, pages=3, coverings=(_covering(),))
    ) == [
        "A fixed box, div#bar.notice, prints over 120 characters of the page's text in "
        '6 lines on all 3 pages, starting "Under the bar". The text stays in the '
        "PDF's text layer, but on the page the box is drawn over it. Pass --exclude "
        '"div#bar.notice" to capture the page without the box.'
    ]


def test_a_box_on_more_pages_than_it_covers_text_on_says_both() -> None:
    """A fixed box prints on every page; what a reader loses is where it covers."""
    (warning,) = covered_text_warnings(
        CoveredText(
            boxes=1,
            pages=26,
            coverings=(_covering(pages=(2, 4), printed=tuple(range(1, 27))),),
        )
    )
    assert warning.startswith(
        "A fixed box, div#bar.notice, prints on all 26 pages, and over 120 characters "
        "of the page's text in 6 lines on pages 2 and 4, starting"
    )


@pytest.mark.parametrize(
    ("pages", "total", "phrase"),
    [
        ((2,), 5, "on page 2"),
        ((1, 2), 2, "on both pages"),
        ((1, 2, 3, 4), 4, "on all 4 pages"),
        ((2, 3, 4), 6, "on pages 2-4"),
        ((1, 3, 4, 6), 7, "on pages 1, 3-4 and 6"),
    ],
)
def test_pages_are_named_compactly(
    pages: tuple[int, ...], total: int, phrase: str
) -> None:
    (warning,) = covered_text_warnings(
        CoveredText(
            boxes=1, pages=total, coverings=(_covering(pages=pages, printed=pages),)
        )
    )
    assert f" {phrase}, " in warning


def test_one_character_on_one_line_is_singular() -> None:
    (warning,) = covered_text_warnings(
        CoveredText(
            boxes=1,
            pages=1,
            coverings=(_covering(pages=(1,), printed=(1,), characters=1, lines=1),),
        )
    )
    assert "over 1 character of the page's text in 1 line on page 1" in warning


def test_a_check_that_could_not_measure_says_so() -> None:
    """Never an empty list where the measuring print failed (CLAUDE.md)."""
    assert covered_text_warnings(
        CoveredText(boxes=3, unmeasured="the measuring print failed: Target closed")
    ) == [
        "WebShot could not check whether a fixed or sticky box prints over the page's "
        "text (the measuring print failed: Target closed). The page has 3 fixed or "
        "sticky boxes, so the PDF may show one over its text without a warning."
    ]


def test_a_count_nothing_measured_is_not_stated() -> None:
    """When the script that finds the boxes fails, nothing counted them, so
    the warning names no count rather than "0 fixed or sticky boxes"."""
    (warning,) = covered_text_warnings(
        CoveredText(boxes=None, unmeasured="the boxes could not be marked: boom")
    )
    assert warning == (
        "WebShot could not check whether a fixed or sticky box prints over the page's "
        "text (the boxes could not be marked: boom). So the PDF may show one over its "
        "text without a warning."
    )
    assert "0 fixed" not in warning
    assert CoveredText().boxes is None


def test_a_box_that_could_not_be_marked_is_named_with_what_it_kept() -> None:
    unmarked = MarkedBox(
        "div.x", "fixed", BAR, unmarked="div.x > span kept color rgb(1, 2, 3)"
    )
    assert covered_text_warnings(CoveredText(boxes=1, unmarked=(unmarked,))) == [
        "WebShot could not mark 1 fixed or sticky box to check what page text they "
        "print over, so the PDF may show them over its text without a warning: div.x "
        "(div.x > span kept color rgb(1, 2, 3)). Chromium prints a fixed box on "
        "every page, so it is on every page of the PDF."
    ]
    # A sticky box prints once, so nothing is said of every page (P97-3).
    sticky = MarkedBox("th.s", "sticky", STICKY, unmarked="th.s kept color red")
    assert covered_text_warnings(CoveredText(boxes=2, unmarked=(unmarked, sticky))) == [
        "WebShot could not mark 2 fixed or sticky boxes to check what page text they "
        "print over, so the PDF may show them over its text without a warning: div.x "
        "(div.x > span kept color rgb(1, 2, 3)); th.s (th.s kept color red). Chromium "
        "prints a fixed box on every page, so 1 of them are on every page of the PDF."
    ]


def test_text_whose_characters_belong_to_no_object_fails_the_check() -> None:
    """Absence must not read as success: unread text is no text covered."""
    ink, glyphs = _text(0, 10, 20, "words")
    orphaned = [Glyph(g.index, -1, g.char, g.x, g.y, g.baseline) for g in glyphs]
    page = PageInk(number=1, inks=(ink, _bar(1)), glyphs=tuple(orphaned))
    assert unread_text([page]) == (
        "PDFium read 1 text object(s) in the measuring print and tied no character "
        "to any of them"
    )
    assert unread_text([_page(1, _text(0, 10, 20, "words"), _bar(1))]) is None
    # A page with no text at all has nothing to tie.
    assert unread_text([_page(1, _bar(0))]) is None


def test_no_boxes_no_warnings() -> None:
    assert covered_text_warnings(CoveredText()) == []


def test_on_a_walled_page_a_box_is_not_given_the_exclude_remedy() -> None:
    """The box may be the wall, which the site keeps the article under (P97-1)."""
    [warning] = covered_text_warnings(
        CoveredText(boxes=1, pages=2, coverings=(_covering(),)), ["Mg2 ConneXt"]
    )
    assert "Pass --exclude" not in warning
    assert warning.endswith(
        "The page showed Mg2 ConneXt's access wall, and this box may be part of it: "
        "--exclude would not bring back text the site keeps under the wall."
    )


def test_a_box_gone_since_the_render_with_no_box_left_is_named() -> None:
    """With no box left there is no count to state (P97-4)."""
    assert covered_text_warnings(CoveredText(boxes=0, unmeasured="it changed")) == [
        "WebShot could not check whether a fixed or sticky box prints over the "
        "page's text (it changed). So the PDF may show one over its text without a "
        "warning."
    ]


def _capture(tmp_path: Path, *args: str) -> list[str]:
    pdf = tmp_path / "capture.pdf"
    code = main([str(FIXTURE), "--output", str(pdf), "--no-ocr", *args])
    assert code == 0
    manifest = json.loads(
        (pdf.with_suffix(".ai") / "manifest.json").read_text(encoding="utf-8")
    )
    return list(manifest["warnings"])


#: The one box in the fixture that prints over text: a line under it on each
#: page. The line the page raises above it on page two is not counted.
NOTICE_BAR = (
    "A fixed box, div.notice-bar, prints over "
    f"{len('Underthenoticebar,lineone') + len('Underthenoticebar,linetwo')} characters "
    "of the page's text in 2 lines on both pages, starting \"Under the notice bar, "
    "line one\". The text stays in the PDF's text layer, but on the page the box is "
    'drawn over it. Pass --exclude "div.notice-bar" to capture the page without the box.'
)


@pytest.mark.browser
def test_the_box_over_text_is_named_and_the_others_are_not(tmp_path: Path) -> None:
    warnings = _capture(tmp_path, "--mode", "faithful")
    consent = [warning for warning in warnings if "consent manager" in warning]
    assert len(consent) == 1, warnings
    assert [warning for warning in warnings if warning not in consent] == [NOTICE_BAR]


#: Clean mode hides the same box and prints the page again (docs/09 P123-6).
HIDDEN_NOTICE_BAR = (
    "Clean mode hid a fixed box that printed over the page's text, and printed "
    "the page again without it: div.notice-bar, over "
    f"{len('Underthenoticebar,lineone') + len('Underthenoticebar,linetwo')} "
    "characters of the page's text on 2 pages. Chromium prints a fixed box on "
    "every page, so in a PDF it is page chrome, which clean mode removes. The "
    "bundle was taken before, so it still holds the box's text; --mode faithful "
    "prints the page with it and names it in a warning instead."
)


@pytest.mark.browser
def test_clean_mode_hides_the_box_over_text_and_prints_again(tmp_path: Path) -> None:
    """The others are left as faithful mode leaves them: the sticky masthead,
    the badge in the gutter, the tint and the layer that paints nothing."""
    warnings = _capture(tmp_path, "--mode", "clean")
    consent = [warning for warning in warnings if "consent manager" in warning]
    assert len(consent) == 1, warnings
    assert [w for w in warnings if w not in consent] == [HIDDEN_NOTICE_BAR]
    pdf = tmp_path / "capture.pdf"
    text = " ".join(page.extract_text() or "" for page in PdfReader(str(pdf)).pages)
    assert "weighing office is closed" not in text
    assert "Under the notice bar, line one" in " ".join(text.split())
    bundle = (pdf.with_suffix(".ai") / "content.txt").read_text(encoding="utf-8")
    assert "weighing office is closed" in bundle


@pytest.mark.browser
def test_a_box_a_stylesheet_keeps_on_the_page_is_not_said_to_be_hidden(
    tmp_path: Path,
) -> None:
    """A rule that outranks WebShot's hiding one keeps the box printing once
    clean mode marks it, as P128 found of the marks set before the bundle,
    which its unmarking cannot reach here: this mark is set after the first
    render. Clean mode said it had hidden the bar and printed the page again
    without it, beside a warning that the bar printed over the text, and the
    second PDF still printed the bar. The box is reported as faithful mode
    reports it, and the page is not printed again."""
    css = tmp_path / "shows.css"
    css.write_text(".notice-bar { display: block !important; }\n")
    warnings = _capture(tmp_path, "--mode", "clean", "--css", str(css))
    consent = [warning for warning in warnings if "consent manager" in warning]
    assert len(consent) == 1, warnings
    assert [w for w in warnings if w not in consent] == [NOTICE_BAR]
    pdf = tmp_path / "capture.pdf"
    text = " ".join(page.extract_text() or "" for page in PdfReader(str(pdf)).pages)
    assert "weighing office is closed" in text


@pytest.mark.browser
def test_excluding_the_box_named_clears_the_warning(tmp_path: Path) -> None:
    warnings = _capture(tmp_path, "--mode", "faithful", "--exclude", "div.notice-bar")
    assert [warning for warning in warnings if "consent manager" not in warning] == []


#: A fixed bar with a pseudo-element, an inline style, a faint span and an SVG;
#: a sticky host whose box is drawn in its shadow root, with a transition of
#: its own; a fixed box whose inline `!important` colour no sheet can beat;
#: and WordPress's block styles beside an empty sticky box, which grew a
#: border when its colours were written inline (docs/09 P83-4).
ROUND_TRIP = """<!doctype html><html><head><style>
  .bar { position: fixed; top: 0; left: 0; right: 0; height: 40px; background: #345;
         color: #fff !important; transition: color 2s; }
  .bar::before { content: "Notice: "; color: #f80; background: #000; }
  .host { position: sticky; top: 50px; }
  html :where([style^="border-top-color"], [style*=";border-top-color"],
    [style*="; border-top-color"]) { border-top-style: solid; }
  html :where([style^="border-bottom-color"], [style*=";border-bottom-color"],
    [style*="; border-bottom-color"]) { border-bottom-style: solid; }
  .empty { position: sticky; bottom: 0; z-index: 99999; }
  @layer page { .layered { color: rgb(4, 5, 6) !important; } }
</style></head><body>
  <div class="bar" style="border: 1px solid red">Closed
    <span style="background: rgba(10, 20, 30, 0.25)">on Friday</span>
    <svg width="10" height="10"><rect width="10" height="10" fill="rgb(0, 128, 0)"/></svg></div>
  <div class="host"></div>
  <p>The page.</p>
  <div class="stubborn" style="position: fixed; top: 300px; color: rgb(1, 2, 3) !important">Mine</div>
  <div class="layered" style="position: fixed; top: 340px">Layered</div>
  <div class="empty" style="position: sticky"></div>
  <script>
    const root = document.querySelector('.host').attachShadow({mode: 'open'});
    root.innerHTML = '<style>b { color: rgb(200, 0, 0); transition: color 2s }</style><b>Inside</b>';
  </script>
</body></html>"""

#: What the page looks like to anything that reads it: its markup, the colours
#: of everything in it, and the sheets every root has adopted.
SNAPSHOT_SCRIPT = """() => {
    const shadow = document.querySelector('.host').shadowRoot;
    const elements = [...document.querySelectorAll('*'), ...shadow.querySelectorAll('*')];
    return {
        html: document.documentElement.outerHTML + shadow.innerHTML,
        colours: elements.map(element => {
            const style = getComputedStyle(element);
            return [style.color, style.backgroundColor, getComputedStyle(element, '::before').color];
        }),
        sheets: [document.adoptedStyleSheets.length, shadow.adoptedStyleSheets.length],
    };
}"""

DURING_SCRIPT = """() => [
    getComputedStyle(document.querySelector('.bar')).color,
    getComputedStyle(document.querySelector('.bar'), '::before').color,
    getComputedStyle(document.querySelector('.host').shadowRoot.querySelector('b')).color,
    getComputedStyle(document.querySelector('.stubborn')).color,
]"""


@pytest.mark.browser
def test_marking_takes_moves_nothing_and_restoring_leaves_the_page_as_it_was() -> None:
    async def run() -> dict[str, Any]:
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            try:
                page = await browser.new_page()
                await page.set_content(ROUND_TRIP)
                await page.emulate_media(media="print")
                before = await page.evaluate(SNAPSHOT_SCRIPT)
                marked = await page.evaluate(
                    MARK_BOXES_SCRIPT,
                    {
                        "attribute": INK_ATTRIBUTE,
                        "base": [5, 243, 43],
                        "noFilter": NO_FILTER_ID,
                    },
                )
                moved = await page.evaluate(LAYOUT_MOVED_SCRIPT)
                during = await page.evaluate(DURING_SCRIPT)
                await page.evaluate(RESTORE_BOXES_SCRIPT)
                # Past any transition the restore could have started.
                await asyncio.sleep(0.1)
                after = await page.evaluate(SNAPSHOT_SCRIPT)
                return {
                    "before": before,
                    "marked": marked,
                    "moved": moved,
                    "during": during,
                    "after": after,
                }
            finally:
                await browser.close()

    seen = asyncio.run(run())
    assert [
        (box["name"], box["position"], box["unmarked"]) for box in seen["marked"]
    ] == [
        ("div.bar", "fixed", None),
        ("div.host", "sticky", None),
        # The page's own inline `!important` beats any sheet, so the colour is
        # written into that attribute in its place (docs/09 P97-3).
        ("div.stubborn", "fixed", None),
        # An `!important` rule in a cascade layer beats an unlayered one, and
        # the element's attribute holds nothing to write over: still unmarked,
        # and said so.
        ("div.layered", "fixed", "div.layered kept color rgb(4, 5, 6)"),
        ("div.empty", "sticky", None),
    ]
    assert seen["moved"] == {
        "moved": 0,
        "first": None,
        "lostText": 0,
        "lostTextIn": None,
    }
    bar, host, stubborn = (tuple(seen["marked"][index]["code"]) for index in (0, 1, 2))
    assert len({bar, host, stubborn}) == 3
    assert seen["during"] == [
        f"rgb({bar[0]}, {bar[1]}, {bar[2]})",
        f"rgb({bar[0]}, {bar[1]}, {bar[2]})",
        f"rgb({host[0]}, {host[1]}, {host[2]})",
        f"rgb({stubborn[0]}, {stubborn[1]}, {stubborn[2]})",
    ]
    assert seen["after"] == seen["before"]


SLOT = Path(__file__).parent / "fixtures" / "covering_inline_slot_page.html"
VANISHING = Path(__file__).parent / "fixtures" / "covering_vanishing_banner_page.html"
FILTERED = Path(__file__).parent / "fixtures" / "covering_filtered_box_page.html"
LATE = Path(__file__).parent / "fixtures" / "covering_late_box_page.html"


#: The tests of the measurement itself run in faithful mode, where the box
#: measured over the text is named and printed; clean mode would hide it and
#: print the page again (docs/09 P123-6), which its own tests hold.
FAITHFUL = ("--mode", "faithful")


def _capture_file(tmp_path: Path, fixture: Path, *args: str) -> tuple[list[str], str]:
    pdf = tmp_path / "capture.pdf"
    assert main([str(fixture), "--output", str(pdf), "--no-ocr", *args]) == 0
    manifest = json.loads(
        (pdf.with_suffix(".ai") / "manifest.json").read_text(encoding="utf-8")
    )
    text = " ".join(
        " ".join(
            page.extract_text() or "" for page in PdfReader(str(pdf)).pages
        ).split()
    )
    return list(manifest["warnings"]), text


@pytest.mark.browser
def test_a_box_whose_inline_important_colour_beat_the_sheet_is_measured(
    tmp_path: Path,
) -> None:
    """An ad slot's `background: ... !important` in its own style attribute kept
    its colour, so the box was reported as not marked and never measured, on
    every page it printed on (P97-3)."""
    warnings, _ = _capture_file(tmp_path, SLOT, *FAITHFUL)
    assert not [w for w in warnings if "could not mark" in w], warnings
    [slot] = warnings
    assert slot.startswith(
        "A fixed box, ins#slot-anchor, prints on both pages, and over "
    )
    assert slot.endswith(
        'Pass --exclude "ins#slot-anchor" to capture the page without the box.'
    )


@pytest.mark.browser
def test_a_box_gone_between_the_render_and_the_check_is_not_a_clean_result(
    tmp_path: Path,
) -> None:
    """A banner its own script hid after the render was printed in the PDF and
    gone from the measuring print, which found nothing and said nothing (P97-4)."""
    warnings, text = _capture_file(tmp_path, VANISHING)
    assert "This harbor office banner leaves after one printing." in text
    [changed] = warnings
    assert changed.startswith(
        "WebShot could not check whether a fixed or sticky box prints over the page's "
        "text (1 fixed or sticky box was on the page when it was printed and none "
        "when it was measured, and the page changed between the render and the "
        "check: page 1 of the PDF holds "
    )
    assert changed.endswith(
        " characters the measuring print does not). So the PDF may "
        "show one over its text without a warning."
    )


@pytest.mark.browser
def test_a_filtered_box_printed_as_a_picture_is_not_a_page_that_changed(
    tmp_path: Path,
) -> None:
    """A filtered box prints as a picture in the render and as text when
    measured, its filter swapped for none (P83-1). The render's text must be
    in the measuring print, and the measuring print's text outside the boxes
    in the render; the box's own words are neither (review of P97-4)."""
    warnings, text = _capture_file(tmp_path, FILTERED, *FAITHFUL)
    assert "drawn with a shadow filter" not in text  # printed as a picture
    assert not [w for w in warnings if "page changed" in w], warnings
    [notice] = warnings
    assert notice.startswith("A fixed box, div.notice, prints ")


@pytest.mark.browser
def test_a_box_the_page_adds_after_preparation_is_named_without_its_made_up_id(
    tmp_path: Path,
) -> None:
    """The slide-out arrives once printing starts and carries an id made up on
    each load, so the warning names it by its class (P101-2)."""
    warnings, text = _capture_file(tmp_path, LATE, *FAITHFUL)
    assert "A harbor event slides out over the ledger." in text
    [late] = warnings
    assert late.startswith("A fixed box, div.slide-out, prints ")
    assert late.endswith(
        'Pass --exclude "div.slide-out" to capture the page without the box.'
    )


@pytest.mark.browser
def test_exclude_hides_a_box_the_page_adds_after_preparation(tmp_path: Path) -> None:
    """The marks are made once; the stylesheet holds for what comes later
    (P101-1)."""
    warnings, text = _capture_file(tmp_path, LATE, "--exclude", "div.slide-out")
    assert "slides out over the ledger" not in text
    assert warnings == []


GENERATED_IDS = """<!doctype html><html><body>
  <div id="1792860338710" class="modal-scrollable" style="position: fixed; top: 0">a</div>
  <div id="e43b7dece27fe6060b54a0135e6292ae" class="pf-widget" style="position: fixed; top: 40px">b</div>
  <div id="f2a735b5-cb84-4669-a7ab-5658da13edd9" style="position: fixed; top: 80px">c</div>
  <div id="3f3edb4f4c95b20ec97a6e8d1a80179d" style="position: fixed; top: 120px">d</div>
  <div id="site-header" class="masthead" style="position: fixed; top: 160px">e</div>
  <div id="gpt_unit_/6978/anchor_0" style="position: fixed; top: 200px">f</div>
  <div class="host"></div>
  <script>
    document.querySelector('.host').attachShadow({mode: 'open'}).innerHTML =
      '<div class="inner" style="position: fixed; top: 240px">g</div>';
  </script>
</body></html>"""


@pytest.mark.browser
def test_an_id_made_up_on_each_load_is_left_out_of_the_name() -> None:
    """A selector naming such an id matches nothing on the next run (P101-2)."""

    async def run() -> list[str]:
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            try:
                page = await browser.new_page()
                await page.set_content(GENERATED_IDS)
                marked = await page.evaluate(
                    MARK_BOXES_SCRIPT,
                    {
                        "attribute": INK_ATTRIBUTE,
                        "base": [5, 243, 43],
                        "noFilter": NO_FILTER_ID,
                    },
                )
                await page.evaluate(RESTORE_BOXES_SCRIPT)
                return [(box["name"], box["reach"]) for box in marked]
            finally:
                await browser.close()

    # The two left with no id and no class are named, but "div" matches every
    # div, and a box in a shadow root matches nothing from the document
    # (review of #312).
    assert asyncio.run(run()) == [
        ("div.modal-scrollable", "alone"),
        ("div.pf-widget", "alone"),
        ("div", "shared"),
        ("div", "shared"),
        ("div#site-header.masthead", "alone"),
        ("div#gpt_unit_\\/6978\\/anchor_0", "alone"),
        ("div.host > div.inner", "unmatched"),
    ]


@pytest.mark.browser
def test_a_selector_no_stylesheet_takes_is_said_and_the_rest_still_apply() -> None:
    async def run() -> list[str]:
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            try:
                page = await browser.new_page()
                await page.set_content("<div class='a'>x</div>")
                refused = await page.evaluate(EXCLUDE_SHEET_JS, ["div.a", "div["])
                hidden = await page.evaluate(
                    "getComputedStyle(document.querySelector('.a')).display"
                )
                return [*refused, hidden]
            finally:
                await browser.close()

    assert asyncio.run(run()) == ["div[", "none"]


def test_boxes_that_would_read_alike_are_said_once_with_their_number() -> None:
    """P113-4: a page ran its welcome ad twice, and the manifest said the same
    sentence twice. Two boxes of one name over the same text are one warning
    that counts them; a third box of that name elsewhere keeps its own."""
    twin = _covering(
        name="div#overlay", reach="shared", printed=(1, 2, 3), pages=(1, 2)
    )
    elsewhere = _covering(
        name="div#overlay", reach="shared", printed=(1, 2, 3), pages=(3,)
    )
    warnings = covered_text_warnings(
        CoveredText(boxes=3, pages=3, coverings=(twin, twin, elsewhere))
    )
    assert len(warnings) == 2
    assert warnings[0].startswith(
        "2 fixed boxes, each named div#overlay, print on all 3 pages, and each over "
        "120 characters of the page's text in 6 lines on pages 1-2, "
    )
    assert "but on the page the boxes are drawn over it." in warnings[0]
    assert warnings[1].startswith("A fixed box, div#overlay, prints on all 3 pages")


NARROW = Path(__file__).parent / "fixtures" / "covering_narrow_fixed_header_page.html"
SHADOW_TAB = Path(__file__).parent / "fixtures" / "covering_closed_shadow_tab_page.html"


@pytest.mark.browser
def test_a_box_fixed_only_where_the_page_prints_is_the_one_measured(
    tmp_path: Path,
) -> None:
    """At the 1440px window the wide bar was the fixed box, and it does not
    print; at the printed width the compact bar is, and it prints over the
    first line of every page, with the background it has only there (docs/09
    P123-1). Marked at the window's width, nothing was reported."""
    warnings, text = _capture_file(tmp_path, NARROW, *FAITHFUL)
    assert "Under the compact bar, page one" in text
    covered = len("Underthecompactbar,pageone") + len("Underthecompactbar,pagetwo")
    assert warnings == [
        f"A fixed box, div.compact-bar, prints over {covered} characters of the "
        "page's text in 2 lines on both pages, starting \"Under the compact bar, "
        "page one\". The text stays in the PDF's text layer, but on the page the "
        'box is drawn over it. Pass --exclude "div.compact-bar" to capture the '
        "page without the box."
    ]


@pytest.mark.browser
def test_paint_in_a_closed_shadow_root_is_the_box_s(tmp_path: Path) -> None:
    """A collapsed dock's tab, drawn in a closed shadow root that keeps its own
    colours, printed over a line of every page and was measured as covering
    nothing (docs/09 P123-2). Everything drawn between the marks that bracket
    the box is the box's."""
    warnings, _ = _capture_file(tmp_path, SHADOW_TAB, *FAITHFUL)
    covered = len("Underthedockedtab,pageone") + len("Underthedockedtab,pagetwo")
    assert warnings == [
        f"A fixed box, div.dock, prints over {covered} characters of the page's "
        'text in 2 lines on both pages, starting "Under the docked tab, page '
        "one\". The text stays in the PDF's text layer, but on the page the box is "
        'drawn over it. Pass --exclude "div.dock" to capture the page without the '
        "box."
    ]


@pytest.mark.browser
def test_measuring_at_the_printed_width_puts_the_window_back(tmp_path: Path) -> None:
    """The journey walker and the clipping check go on using the page."""
    from webshot.config import CaptureOptions
    from webshot.render.covering import find_covered_text
    from webshot.render.pdf import print_geometry

    async def run() -> tuple[dict[str, int] | None, CoveredText]:
        options = CaptureOptions(source="fixture", output=tmp_path / "unused.pdf")
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            try:
                page = await browser.new_page(viewport={"width": 1440, "height": 900})
                await page.goto(NARROW.as_uri())
                await page.emulate_media(media="print")
                rendered = tmp_path / "rendered.pdf"
                rendered.write_bytes(
                    await page.pdf(**print_geometry(options), print_background=True)
                )
                found = await find_covered_text(page, options, rendered, width=779)
                return page.viewport_size, found
            finally:
                await browser.close()

    viewport, found = asyncio.run(run())
    assert viewport == {"width": 1440, "height": 900}
    assert [covering.name for covering in found.coverings] == ["div.compact-bar"]


def test_a_picture_drawn_between_a_box_s_first_and_last_object_is_the_box_s() -> None:
    """A box is one stacking context, painted all at once, so what lies between
    its marks is its own paint, a picture included, whatever its colour
    (P123-2). A picture outside that span is the page's, and covers nothing."""
    tab = Ink(2, "image", (0, 0, 600, 50), None, 1.0)
    page = _page(
        1,
        _text(0, 10, 20, "under the tab"),
        _bar(1, alpha=0.02),
        tab,
        _bar(3, alpha=0.02),
    )
    (found,) = measure([page], BOXES)
    assert (found.name, found.characters) == ("div.bar", len("underthetab"))
    outside = _page(
        1,
        _text(0, 10, 20, "under a picture"),
        _bar(1, alpha=0.02),
        _bar(2, alpha=0.02),
        Ink(3, "image", (0, 0, 600, 50), None, 1.0),
    )
    assert measure([outside], BOXES) == ()


def test_text_drawn_between_a_box_s_marks_is_the_box_s_own() -> None:
    """Text in a closed shadow root keeps its own colour; it is the box's text,
    not page text the box covers."""
    page = _page(
        1, _bar(0, alpha=0.02), _text(1, 10, 20, "tab label"), _bar(2, alpha=0.02)
    )
    assert measure([page], BOXES) == ()


def _hideable(**changes: Any) -> Covering:
    fields: dict[str, Any] = {"box_characters": 40, "holds_content": False}
    fields.update(changes)
    return _covering(**fields)


@pytest.mark.parametrize(
    ("covering", "kept"),
    [
        (_hideable(), True),
        # A sticky box prints once, in the page's flow: a table's header row.
        (_hideable(position="sticky"), False),
        # A name that matches more, or nothing, would hide the wrong thing.
        (_hideable(reach="shared"), False),
        (_hideable(reach="unmatched"), False),
        # The content the capture isolated is the page's own.
        (_hideable(holds_content=True), False),
        # More than a quarter of the page's text, or 1,500 characters.
        (_hideable(box_characters=300), False),
        (_hideable(box_characters=1501), False),
    ],
)
def test_clean_mode_hides_only_a_fixed_box_that_is_chrome(
    covering: Covering, kept: bool
) -> None:
    from webshot.render.covering import hideable

    shown = 1000 if covering.box_characters < 1000 else 100_000
    result = CoveredText(boxes=1, pages=3, coverings=(covering,))
    assert (hideable(result, shown) == [covering]) is kept


def test_a_page_whose_text_is_all_in_the_box_keeps_it() -> None:
    """A notice centred in the window, the whole of the page."""
    from webshot.render.covering import hideable

    whole = _hideable(box_characters=200)
    assert hideable(CoveredText(boxes=1, pages=1, coverings=(whole,)), 200) == []


# P135-1: a page whose layout moves when the window is resized, and the
# fallback when the measurement cannot be made.

REBUILD = Path(__file__).parent / "fixtures" / "covering_resize_rebuild_page.html"
STUCK = Path(__file__).parent / "fixtures" / "covering_stuck_layout_page.html"
STATE_CLASS = Path(__file__).parent / "fixtures" / "covering_state_class_bar_page.html"

TIDE_BAR = (
    "A fixed box, div.tide-bar, prints over "
    f"{len('Underthetidebar,pageone') + len('Underthetidebar,pagetwo')} characters "
    "of the page's text in 2 lines on both pages, starting \"Under the tide bar, "
    "page one\". The text stays in the PDF's text layer, but on the page the box "
    'is drawn over it. Pass --exclude "div.tide-bar" to capture the page without '
    "the box."
)

HIDDEN_TIDE_BAR = (
    "Clean mode hid a fixed box that printed over the page's text, and printed "
    "the page again without it: div.tide-bar, over "
    f"{len('Underthetidebar,pageone') + len('Underthetidebar,pagetwo')} "
    "characters of the page's text on 2 pages. Chromium prints a fixed box on "
    "every page, so in a PDF it is page chrome, which clean mode removes. The "
    "bundle was taken before, so it still holds the box's text; --mode faithful "
    "prints the page with it and names it in a warning instead."
)


@pytest.mark.browser
def test_a_page_that_rebuilds_its_layout_after_a_resize_is_measured(
    tmp_path: Path,
) -> None:
    """The byline was rebuilt for the narrow window at once and for the wide one
    400 ms after the window was put back, so one frame later the page was 40px
    taller and its narrow byline, made at the printed width, was gone by the
    time it was compared. The check said it could not measure; it now waits for
    the page to move back, and a new element of the removed one's tag and class
    where it was is the page laid out as it was."""
    warnings, _ = _capture_file(tmp_path, REBUILD, *FAITHFUL)
    assert warnings == [TIDE_BAR]


@pytest.mark.browser
def test_clean_mode_hides_the_bar_of_a_page_that_rebuilds_itself(
    tmp_path: Path,
) -> None:
    warnings, text = _capture_file(tmp_path, REBUILD, "--mode", "clean")
    assert warnings == [HIDDEN_TIDE_BAR]
    assert "Tide office" not in text
    assert "Under the tide bar, page one" in text


@pytest.mark.browser
def test_a_bar_named_by_its_state_classes_is_named_by_its_first_and_hidden(
    tmp_path: Path,
) -> None:
    """Marked with the window narrowed, the bar had a class it drops once the
    window is wide again. Named by it, clean mode's hiding matched nothing and
    the bar printed on every page, and the --exclude offered would have
    matched nothing on the next capture (P135-1)."""
    faithful, _ = _capture_file(tmp_path / "faithful", STATE_CLASS, *FAITHFUL)
    assert faithful == [TIDE_BAR]
    clean, text = _capture_file(tmp_path / "clean", STATE_CLASS, "--mode", "clean")
    assert clean == [HIDDEN_TIDE_BAR]
    assert "Tide office" not in text
    excluded, _ = _capture_file(
        tmp_path / "excluded", STATE_CLASS, *FAITHFUL, "--exclude", "div.tide-bar"
    )
    assert excluded == []


#: What the stuck page's round trip leaves: 10px more above its text, for
#: good, on each narrowing.
STUCK_REASON = (
    "WebShot could not check whether a fixed or sticky box prints over the page's "
    "text (laying the page out at its printed width, marking the boxes there and "
    "putting the window back moved "
)


@pytest.mark.browser
def test_boxes_that_could_not_be_measured_are_named(tmp_path: Path) -> None:
    """A catalog page's round trip moved it for good, and the warning said it
    could not check without naming its logo bar or its chat button (P135-1)."""
    warnings, text = _capture_file(tmp_path, STUCK, *FAITHFUL)
    [warning] = warnings
    assert warning.startswith(STUCK_REASON)
    assert "and had not put them back 2 s later, the first html from" in warning
    assert warning.endswith(
        "The page has 2 fixed or sticky boxes, so the PDF may show one over its "
        "text without a warning. They are a fixed div.tide-bar, which Chromium "
        "prints on every page; a fixed div.ask-button, which Chromium prints on "
        "every page. Pass --exclude with a box's name to capture the page without "
        "it."
    )
    assert "Tide office" in text


@pytest.mark.browser
def test_clean_mode_hides_a_bar_along_the_edge_it_could_not_measure(
    tmp_path: Path,
) -> None:
    """The header bar along the window's top is hidden and the page printed
    again; the round button in the corner is not a bar and stays. The page
    moves on every round trip, so the second measurement cannot be made
    either, and names the button alone. Clean mode's first round trip, before
    the bundle, is named too: the page did not put itself back from it
    (P145)."""
    warnings, text = _capture_file(tmp_path, STUCK, "--mode", "clean")
    [unsettled, warning, again] = warnings
    assert unsettled == (
        "WebShot laid the page out at the paper's width, 779 px, to find lines "
        "cut at its edge, and put the window back. The page changed its document "
        "then and had not changed it back 2 s later (the first change: "
        "div.spacer, added), so the PDF and the bundle show the page as the "
        "narrow window left it."
    )
    assert warning.startswith(STUCK_REASON)
    assert warning.endswith(
        ", so clean mode hid a fixed bar along the top or bottom edge of the "
        "window, and printed the page again without it: div.tide-bar, along the "
        "top edge, 779 by 40 px. Chromium prints a fixed box on every page, and "
        "one that wide along the window's edge is a site's header or footer bar, "
        "page chrome on paper, which clean mode removes. The bundle was taken "
        "before, so it still holds the bar's text; --mode faithful prints the "
        "page with it and names it in a warning instead."
    )
    assert again.startswith(STUCK_REASON)
    assert again.endswith(
        "The page has 1 fixed or sticky box, so the PDF may show one over its "
        "text without a warning. They are a fixed div.ask-button, which Chromium "
        "prints on every page. Pass --exclude with a box's name to capture the "
        "page without it."
    )
    assert "Tide office" not in text
    assert "Ask" in text
    bundle = (tmp_path / "capture.ai" / "content.txt").read_text(encoding="utf-8")
    assert "Tide office" in bundle


def _marked(**changes: Any) -> MarkedBox:
    fields: dict[str, Any] = {
        "name": "header.site",
        "position": "fixed",
        "code": BAR,
        "reach": "alone",
        "characters": 40,
        "index": 0,
        "rect": (0.0, 0.0, 779.0, 60.0),
        "window": (779.0, 900.0),
    }
    fields.update(changes)
    return MarkedBox(**fields)


@pytest.mark.parametrize(
    ("box", "kept"),
    [
        (_marked(), True),
        # Along the bottom edge: a footer bar or a cookie bar.
        (_marked(rect=(0.0, 840.0, 779.0, 60.0)), True),
        # Stacked under a notice along the top edge.
        (_marked(rect=(0.0, 40.0, 779.0, 60.0)), True),
        # Half the window wide.
        (_marked(rect=(0.0, 0.0, 390.0, 60.0)), True),
        # Narrower: a round chat button in the corner, a badge.
        (_marked(rect=(719.0, 840.0, 48.0, 48.0)), False),
        (_marked(rect=(0.0, 0.0, 380.0, 60.0)), False),
        # Over the whole window, or a third of it: a dialog, a backdrop.
        (_marked(rect=(0.0, 0.0, 779.0, 900.0)), False),
        (_marked(rect=(0.0, 0.0, 779.0, 301.0)), False),
        # In the middle of the window: not a bar along an edge.
        (_marked(rect=(0.0, 400.0, 779.0, 60.0)), False),
        # Above the window altogether, or below it.
        (_marked(rect=(0.0, -80.0, 779.0, 60.0)), False),
        (_marked(rect=(0.0, 900.0, 779.0, 60.0)), False),
        # The bounds `hideable` sets on a measured box.
        (_marked(position="sticky"), False),
        (_marked(reach="shared"), False),
        (_marked(holds_content=True), False),
        (_marked(characters=301), False),
        # Where it sat was not read.
        (_marked(rect=None), False),
    ],
)
def test_clean_mode_takes_only_a_wide_fixed_bar_along_an_edge(
    box: MarkedBox, kept: bool
) -> None:
    from webshot.render.covering import edge_bars

    result = CoveredText(boxes=1, unmeasured="it moved", marked=(box,))
    assert (edge_bars(result, 1200) == [box]) is kept


def test_a_measured_box_is_left_to_the_measurement() -> None:
    """Only a box the measurement could not reach is judged by its shape: one
    it measured over nothing stays, and one whose colours did not take is
    judged."""
    from webshot.render.covering import edge_bars

    measured = _marked()
    unmarked = _marked(name="footer.site", index=1, unmarked="kept color red")
    result = CoveredText(boxes=2, pages=2, marked=(measured, unmarked))
    assert edge_bars(result, 1200) == []
    result = CoveredText(
        boxes=2, pages=2, unmarked=(unmarked,), marked=(measured, unmarked)
    )
    assert edge_bars(result, 1200) == [unmarked]


#: Two lines and a fixed bar; `REPLACE_SCRIPT` swaps the second line for a new
#: element after the marking.
REPLACED = """<!doctype html><html><head><style>
  body { margin: 0; font: 16px/30px sans-serif; }
  .bar { position: fixed; top: 0; left: 0; right: 0; height: 40px; background: #345; }
  p { margin: 0; height: 30px; }
</style></head><body>
  <div class="bar">Bar</div>
  <p class="one">One</p><p class="two">Two</p>
</body></html>"""

REPLACE_SCRIPT = """(name) => {
    const fresh = document.createElement('p');
    fresh.className = name;
    fresh.textContent = 'Two';
    document.querySelector('.two').replaceWith(fresh);
}"""


@pytest.mark.browser
@pytest.mark.parametrize(
    ("replacement", "moved"), [("two", 0), ("two second", 1)], ids=["same", "other"]
)
def test_an_element_the_page_replaced_is_a_change_unless_the_new_one_is_alike(
    replacement: str, moved: int
) -> None:
    """A removed element is counted, unless a new one of its tag and class lays
    out where it did (P135-1)."""

    async def run() -> dict[str, Any]:
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            try:
                page = await browser.new_page()
                await page.set_content(REPLACED)
                await page.evaluate(
                    MARK_BOXES_SCRIPT,
                    {
                        "attribute": INK_ATTRIBUTE,
                        "base": [5, 243, 43],
                        "noFilter": NO_FILTER_ID,
                    },
                )
                await page.evaluate(REPLACE_SCRIPT, replacement)
                found = await page.evaluate(LAYOUT_MOVED_SCRIPT)
                await page.evaluate(RESTORE_BOXES_SCRIPT)
                return dict(found)
            finally:
                await browser.close()

    found = asyncio.run(run())
    assert found["moved"] == moved
    if moved:
        assert found["first"] == "p.two, removed from 0,30,1280,30"


#: A chart in a positioned box, with the text layer the visuals harvest adds
#: after a picture it read, as it adds it (docs/09 P157-3).
CHART = """<!doctype html><html><head><style>
  body { margin: 0; font: 16px/30px sans-serif; }
  .bar { position: fixed; top: 0; left: 0; right: 0; height: 40px; background: #345; }
  .chart { position: relative; width: 430px; height: 130px; }
  [data-webshot-ocr-text] { position: absolute; left: 0; right: 0; font-size: 0.5px; }
</style></head><body>
  <div class="bar">Bar</div>
  <p>Before the chart.</p>
  <div class="chart"><svg width="430" height="130"></svg><span
    data-webshot-ocr-text="true">Text recognized within visual asset asset-001:
    Crossings 2026</span></div>
</body></html>"""

#: The chart drawn again: its old children, the text layer among them, go.
#: With `box`, the chart's box is drawn again too, with the same tag and class.
REDRAW_SCRIPT = """(box) => {
    const chart = document.querySelector('.chart');
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('width', '430');
    svg.setAttribute('height', '130');
    if (!box) { chart.replaceChildren(svg); return; }
    const fresh = document.createElement('div');
    fresh.className = 'chart';
    fresh.append(svg);
    chart.replaceWith(fresh);
}"""


@pytest.mark.browser
@pytest.mark.parametrize("box", [False, True], ids=["children", "box"])
def test_webshots_own_text_layer_taken_away_is_not_the_page_moving(box: bool) -> None:
    """The check named the text layer as the page's element, "span, removed
    from 0,132,430,1", and could not measure. It is out of flow and drawn at 1%
    alpha, so it moves and covers nothing; the render printed it, so it is put
    back where it was, or, where its box is gone, said to be gone."""

    async def run() -> tuple[dict[str, Any], bool]:
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            try:
                page = await browser.new_page()
                await page.set_content(CHART)
                await page.evaluate(
                    MARK_BOXES_SCRIPT,
                    {
                        "attribute": INK_ATTRIBUTE,
                        "base": [5, 243, 43],
                        "noFilter": NO_FILTER_ID,
                    },
                )
                await page.evaluate(REDRAW_SCRIPT, box)
                found = await page.evaluate(LAYOUT_MOVED_SCRIPT)
                back = await page.evaluate(
                    "() => document.querySelector('.chart > [data-webshot-ocr-text]')"
                    " !== null"
                )
                await page.evaluate(RESTORE_BOXES_SCRIPT)
                return dict(found), bool(back)
            finally:
                await browser.close()

    found, back = asyncio.run(run())
    assert found["moved"] == 0, found["first"]
    if box:
        assert (found["lostText"], found["lostTextIn"], back) == (1, "div.chart", False)
    else:
        assert (found["lostText"], back) == (0, True)


@pytest.mark.browser
@pytest.mark.skipif(tesseract_executable() is None, reason="tesseract is not installed")
def test_a_chart_drawn_again_for_each_width_is_measured(tmp_path: Path) -> None:
    pdf = tmp_path / "capture.pdf"
    assert main([str(REBUILT_CHART), "--output", str(pdf)]) == 0
    manifest = json.loads(
        (pdf.with_suffix(".ai") / "manifest.json").read_text(encoding="utf-8")
    )
    text = " ".join(
        " ".join(
            page.extract_text() or "" for page in PdfReader(str(pdf)).pages
        ).split()
    )
    # The control: the harvest read the chart and added its text layer.
    assert "Text recognized within visual asset asset-001: Crossings 2026" in text
    assert not [w for w in manifest["warnings"] if "could not check" in w], manifest[
        "warnings"
    ]
