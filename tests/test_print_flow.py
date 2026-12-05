"""Text the printed layout breaks apart beside a float or at a page break (docs/09 P156).

Two captures printed a page's words in pieces and said nothing:

- A citation widget's floats hung out of its box, and the paragraph after it
  began in the 15 px strip they left: a letter to a line, and a text layer
  that read the first word apart (P156-2).
  tests/fixtures/float_squeeze_page.html is that layout.
- A site builder's `inline-block` tile, taller than a page, which Chromium
  cannot break between pages: it cut a list item in two at the page's edge,
  and the text layer held it twice (P156-3).
  tests/fixtures/sliced_tile_page.html is that layout.

Clean mode clears the squeezed block below the floats and makes the tile the
block it looks like; faithful mode names both. All text is invented.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections import Counter
from pathlib import Path
from typing import Any

import pytest
from pypdf import PdfReader

from webshot.capture.prepare import RELEASE_PRINT_CSS
from webshot.cli import main
from webshot.render.flow import (
    CLEARED_ATTRIBUTE,
    SLICED_BOXES_SCRIPT,
    SQUEEZED_LINE_EMS,
    SQUEEZED_LINES_SCRIPT,
    UNSLICED_ATTRIBUTE,
    Flow,
    Slice,
    Squeeze,
    flow_warnings,
    reflowed_messages,
)

FIXTURES = Path(__file__).parent / "fixtures"
FLOATS = FIXTURES / "float_squeeze_page.html"
TILE = FIXTURES / "sliced_tile_page.html"

PROSE = (
    "The harbor master kept two ledgers, one for the boats that came in and one "
    "for the tides that brought them, and copied each into the other at dusk."
)


def _capture(
    tmp_path: Path, source: Path, *flags: str
) -> tuple[list[str], dict[str, Any]]:
    pdf = tmp_path / "capture.pdf"
    report = tmp_path / "report.json"
    assert (
        main(
            [
                str(source),
                "--output",
                str(pdf),
                "--no-ocr",
                "--no-header-footer",
                "--report",
                str(report),
                *flags,
            ]
        )
        == 0
    )
    pages = [page.extract_text() or "" for page in PdfReader(str(pdf)).pages]
    loaded: dict[str, Any] = json.loads(report.read_text("utf-8"))
    return pages, loaded


async def _evaluate(
    body: str, script: str, argument: list[Any], *, marks: bool = True
) -> Any:
    from playwright.async_api import async_playwright

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        try:
            page = await browser.new_page(viewport={"width": 760, "height": 900})
            # The print CSS's rules for the marks, as the capture adopts them.
            rules = RELEASE_PRINT_CSS if marks else ""
            await page.set_content(
                '<!doctype html><html lang="en"><head><meta charset="utf-8">'
                "<style>body { font: 16px/1.5 sans-serif; margin: 0; overflow-wrap: "
                f"break-word; }} {rules}</style></head>"
                f"<body>{body}</body></html>"
            )
            answer = await page.evaluate(script, argument)
            marked = await page.evaluate(
                """(names) => names.flatMap(name =>
                    [...document.querySelectorAll(`[${name}]`)].map(element =>
                        `${element.id}=${element.getAttribute(name)}`))""",
                [CLEARED_ATTRIBUTE, UNSLICED_ATTRIBUTE],
            )
            return answer, marked
        finally:
            await browser.close()


def evaluate(body: str, script: str, argument: list[Any], *, marks: bool = True) -> Any:
    return asyncio.run(_evaluate(body, script, argument, marks=marks))


@pytest.mark.browser
def test_the_paragraph_beside_the_widgets_floats_prints_whole_in_clean_mode(
    tmp_path: Path,
) -> None:
    pages, report = _capture(tmp_path, FLOATS)
    text = "\n".join(pages)
    assert "SQUEEZEDWORDSENTINEL tables are covered" in text.replace("\n", " ")
    assert "FLOATCONCLUSIONSENTINEL" in text
    assert not [w for w in report["warnings"] if "letter or two" in w]


@pytest.mark.browser
def test_faithful_mode_names_the_squeezed_paragraph_and_the_float(
    tmp_path: Path,
) -> None:
    pages, report = _capture(tmp_path, FLOATS, "--mode", "faithful")
    assert "SQUEEZEDWORDSENTINEL" not in "\n".join(pages)
    [warning] = [w for w in report["warnings"] if "letter or two" in w]
    assert warning.startswith(
        "Text prints a letter or two to a line beside a float: 2 line(s) of p sit "
        "in a band 15 px wide beside div.quarter, so the PDF breaks words across "
        'lines there and its text layer reads them apart ("S Q").'
    ), warning
    assert "--mode clean clears such a block" in warning


def _items(pages: list[str]) -> tuple[list[str], Counter[str]]:
    """The lines of the text layer that are not a whole item, and how often
    each item's own number ("Port 097") is read.

    A whole item is one line, its marker and its text, and the marker is the
    item's own number: a marker the page's edge cut ("00." for 100) is a
    fragment too. The items are short enough not to wrap in any platform's
    fonts, and the marker's digits are not counted, so an item read once
    counts once however wide the fonts set it.
    """
    fragments = []
    for page in pages:
        for line in page.splitlines():
            line = line.strip()
            if line in (
                "",
                "Harbor visitors, by season",
                "Most visitors, by home port",
            ):
                continue
            whole = re.fullmatch(
                r"(\d+)\. Port (\d{3})(?: [A-Z]+SENTINEL| of the ledger)", line
            )
            if not whole or int(whole.group(1)) != int(whole.group(2)):
                fragments.append(line)
    return fragments, Counter(re.findall(r"\bPort (\d{3})\b", "\n".join(pages)))


@pytest.mark.browser
def test_the_tall_tile_breaks_between_lines_in_clean_mode(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """On master the text layer held "g", the foot of a line cut at a page's
    edge, and a line read twice, once cut ("98 Po t 098 of the ledge"); on
    Linux it was read whole twice."""
    with caplog.at_level(logging.INFO, logger="webshot"):
        pages, report = _capture(tmp_path, TILE)
    # What the capture did to the tile, for a failure below to be read by.
    reflowed = [line for line in caplog.text.splitlines() if "inline box(es)" in line]
    seen = f"tile: {reflowed or 'not let break'}; pages: {len(pages)}"
    assert reflowed and "div#visitors.tile (inline-block, " in reflowed[0], seen
    fragments, numbers = _items(pages)
    assert fragments == [], f"{fragments}; {seen}"
    assert sorted(numbers) == [f"{n:03d}" for n in range(1, 121)], seen
    lines = "\n".join(pages).splitlines()
    repeated = {
        number: [line for line in lines if f"Port {number}" in line]
        for number, count in numbers.items()
        if count > 1
    }
    assert repeated == {}, f"{repeated}; {seen}"
    assert not [w for w in report["warnings"] if "inline box" in w]


@pytest.mark.browser
def test_faithful_mode_names_the_tile_it_prints_cut(tmp_path: Path) -> None:
    _, report = _capture(tmp_path, TILE, "--mode", "faithful")
    [warning] = [w for w in report["warnings"] if "inline box" in w]
    assert warning.startswith(
        "A box taller than a printed page is laid out as an inline box, which "
        "Chromium cannot break between pages"
    ), warning
    assert "div#visitors.tile (inline-block, " in warning, warning
    assert "which --mode clean lets break, as it fills its line" in warning, warning


@pytest.mark.browser
def test_a_check_that_could_not_run_is_a_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A script that fails leaves an empty `Flow`, which must not read as a
    page with nothing squeezed or cut (review of #432)."""
    from playwright.async_api import Error as PlaywrightError

    import webshot.render.clipping as clipping

    async def failing(evaluate: Any, page_height: float) -> Flow:
        raise PlaywrightError("the measuring script threw")

    monkeypatch.setattr(clipping, "measure_flow", failing)
    _, report = _capture(tmp_path, FLOATS, "--mode", "faithful")
    [unread] = [
        w for w in report["warnings"] if w.startswith("WebShot could not check")
    ]
    assert unread == (
        "WebShot could not check whether the PDF prints text a letter or two to a "
        "line beside a float, or cuts an inline box taller than a page at each "
        "page's edge: the script that reads them failed: the measuring script threw."
    ), unread
    assert not [
        w
        for w in report["warnings"]
        if "letter or two to a line beside" in w
        and not w.startswith("WebShot could not check")
    ]


@pytest.mark.browser
def test_a_float_the_page_means_to_wrap_around_is_not_a_squeeze() -> None:
    """A picture floated over a third of the column, with text beside it; the
    text inside a float; a narrow column with no float beside it; a menu of
    short items floated side by side."""
    answer, marked = evaluate(
        '<div id="figure" style="float:left;width:33%;height:200px">Map of the harbor</div>'
        f'<p id="beside">{PROSE} {PROSE}</p>'
        f'<div style="width:24px"><p id="narrow">{PROSE}</p></div>'
        '<ul style="list-style:none;padding:0;overflow:hidden">'
        + "".join(
            f'<li style="float:left;width:22px;margin:0">{code}</li>'
            for code in ("EN", "FR", "DE", "NL")
        )
        + "</ul>",
        SQUEEZED_LINES_SCRIPT,
        [SQUEEZED_LINE_EMS, CLEARED_ATTRIBUTE],
    )
    assert answer == []
    assert marked == []


@pytest.mark.browser
def test_a_squeeze_by_a_float_inside_the_block_is_named_and_left() -> None:
    """`clear` on the block cannot move it below a float it holds itself."""
    answer, marked = evaluate(
        f'<p id="holder"><span style="float:left;width:97%;height:120px"></span>{PROSE}</p>',
        SQUEEZED_LINES_SCRIPT,
        [SQUEEZED_LINE_EMS, CLEARED_ATTRIBUTE],
    )
    [found] = answer
    assert found["block"] == "p#holder" and found["cleared"] is False
    assert found["lines"] >= 2 and found["band"] < 32
    assert marked == []


SQUEEZED_AFTER = (
    '<div style="padding:0 15px"><div style="float:left;width:100%;height:120px"></div></div>'
    f'<p id="after">{PROSE}</p>'
)


@pytest.mark.browser
def test_a_squeezed_block_after_the_floats_box_is_cleared() -> None:
    answer, marked = evaluate(
        SQUEEZED_AFTER, SQUEEZED_LINES_SCRIPT, [SQUEEZED_LINE_EMS, CLEARED_ATTRIBUTE]
    )
    [found] = answer
    assert found["block"] == "p#after" and found["cleared"] is True
    assert found["letters"], found
    assert marked == ["after=true"]


@pytest.mark.browser
def test_a_mark_that_frees_nothing_is_taken_off() -> None:
    """Without the print CSS's rule the mark moves nothing, so the block is
    still squeezed when measured again, and the mark comes off: kept only
    where it helps."""
    answer, marked = evaluate(
        SQUEEZED_AFTER,
        SQUEEZED_LINES_SCRIPT,
        [SQUEEZED_LINE_EMS, CLEARED_ATTRIBUTE],
        marks=False,
    )
    [found] = answer
    assert found["block"] == "p#after" and found["cleared"] is False
    assert marked == []


@pytest.mark.browser
def test_only_a_tall_inline_box_that_fills_its_line_is_marked() -> None:
    lines = "".join(f"<p>{PROSE}</p>" for _ in range(40))
    answer, marked = evaluate(
        f'<div id="fills" style="display:inline-block;width:100%">{lines}</div>'
        f'<div id="left" style="display:inline-block;width:49%">{lines}</div>'
        f'<div id="right" style="display:inline-block;width:49%">{lines}</div>'
        '<div id="short" style="display:inline-flex;width:100%"><p>Short.</p></div>'
        f'<div id="grid" style="display:inline-grid;width:100%">{lines}</div>'
        '<div id="sized" style="display:inline-block;width:100%;contain:size;'
        f'height:3000px">{lines}</div>'
        '<div id="strict" style="display:inline-block;width:100%;contain:strict;'
        f'height:3000px">{lines}</div>'
        '<div id="inline-sized" style="display:inline-block;width:100%;'
        f'contain:inline-size">{lines}</div>',
        SLICED_BOXES_SCRIPT,
        [1000, UNSLICED_ATTRIBUTE],
    )
    assert [
        (box["box"], box["display"], box["fills"], box["sized"]) for box in answer
    ] == [
        ("div#fills", "inline-block", True, False),
        ("div#left", "inline-block", False, False),
        ("div#right", "inline-block", False, False),
        ("div#grid", "inline-grid", True, False),
        ("div#sized", "inline-block", True, True),
        ("div#strict", "inline-block", True, True),
        ("div#inline-sized", "inline-block", True, False),
    ]
    # A box whose `contain` holds `size` is cut as a block too, so it stays
    # inline, where the check after the render names it (review of #432).
    assert marked == ["fills=flow-root", "grid=grid", "inline-sized=flow-root"]


def test_the_messages_name_what_was_corrected_and_what_remains() -> None:
    squeeze = Squeeze("p", ("div.quarter",), 15, 3, "T i d", cleared=True)
    tile = Slice("div.tile", "inline-block", 4200, True)
    assert reflowed_messages(Flow(squeezes=(squeeze,), slices=(tile,))) == [
        "Cleared 1 block(s) below the floats that left their lines a letter or two "
        "wide: p (beside div.quarter).",
        "Let 1 inline box(es) taller than a page break between pages, which "
        "Chromium would have cut at each page's edge: div.tile (inline-block, "
        "4,200 px).",
    ]
    assert reflowed_messages(Flow()) == []
    [squeezed] = flow_warnings(Flow(squeezes=(squeeze,)), mode="clean")
    assert squeezed.endswith(
        'its text layer reads them apart ("T i d"). A --css rule giving the block '
        "`clear: both`, or --exclude naming the float, prints the text whole."
    ), squeezed
    assert flow_warnings(Flow(), mode="faithful") == []


SLICES = (
    Slice("div.tile", "inline-block", 4200, True),
    Slice("div.row", "inline-block", 4100, False),
    Slice("div.held", "inline-block", 4000, True, sized=True),
    Slice("div.more", "inline-flex", 3900, False),
)


def test_each_box_is_named_with_why_it_still_prints_cut() -> None:
    """The reason is each box's own, as measured: one that fills its line was
    not made a block, or was put back; one that shares its line would stack;
    a size-contained one is cut in any display (review of #432)."""
    [clean] = flow_warnings(Flow(slices=SLICES), mode="clean")
    assert (
        "div.tile (inline-block, 4,200 px), which fills its line, but clean mode's "
        "change to a block did not run or did not hold; div.row (inline-block, "
        "4,100 px), which shares its line with other content, so as a block it "
        "would stack; div.held (inline-block, 4,000 px), whose `contain: size` "
        "keeps it whole whatever its display; and 1 more."
    ) in clean, clean
    [faithful] = flow_warnings(Flow(slices=SLICES[:3]), mode="faithful")
    assert (
        "div.tile (inline-block, 4,200 px), which --mode clean lets break, as it "
        "fills its line; div.row (inline-block, 4,100 px), which shares its line "
        "with other content, so as a block it would stack; div.held (inline-block, "
        "4,000 px), whose `contain: size` keeps it whole whatever its display."
    ) in faithful, faithful
    assert "and 1 more" not in faithful
    assert faithful.endswith(
        "A --css rule giving a box `display: flow-root` lets it break, unless its "
        "`contain` holds `size`."
    )
