"""A quotation reads with the marks the page draws for it, and only those (docs/09 P144).

A `<q>`'s markup holds no quotation marks: the browser draws them as the
element's `::before` and `::after` content, from the pair its `quotes` gives
the quotation's depth, by the language of the element it is in. A page's CSS
can give other marks, or none: a reset style sheet sets `quotes: none` or
`content: none`. Chromium's selection text and `innerText` hold no marks,
as they hold no generated content; its drawing and the PDF's text layer do.

Until docling-slim 2.151 no text surface held them, and the snapshot measured
them as a gap, so `sel<q>var</q>ont`, drawn "sel“var”ont", read "sel var
ont". docling-slim 2.151 writes them into every `<q>` from its markup alone,
which put marks where the page draws none and left the gap's space inside
the marks: `un" break" able`. The snapshot now records the marks each `<q>`
is drawn with (`QUOTES_ATTRIBUTE`) and leaves them out of the gap, and the
bridge writes them as the element's text, so every reader of the page has
them where the page shows them.

`tests/fixtures/quotation_marks.html` uses made-up words, so each can be
searched for whole. The browser tests capture it end to end; the rest call
the bridge on markup carrying the attributes as a snapshot writes them.
"""

from __future__ import annotations

import asyncio
import json
import re
import subprocess
import sys
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from playwright.async_api import async_playwright
from pypdf import PdfReader

from webshot.capture.snapshot import (
    QUOTATION_MARKS,
    QUOTES_ATTRIBUTE,
    TOUCH_ATTRIBUTE,
    extract_semantic_content,
)
from webshot.extract.chunks import build_chunk_records
from webshot.extract.docling_bridge import (
    _docling_reading,
    extract,
    write_quotation_marks,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURE = REPO_ROOT / "tests" / "fixtures" / "quotation_marks.html"

LEFT_DOUBLE = "\N{LEFT DOUBLE QUOTATION MARK}"
RIGHT_DOUBLE = "\N{RIGHT DOUBLE QUOTATION MARK}"
LEFT_SINGLE = "\N{LEFT SINGLE QUOTATION MARK}"
RIGHT_SINGLE = "\N{RIGHT SINGLE QUOTATION MARK}"
LOW_DOUBLE = "\N{DOUBLE LOW-9 QUOTATION MARK}"
LEFT_GUILLEMET = "\N{LEFT-POINTING DOUBLE ANGLE QUOTATION MARK}"
RIGHT_GUILLEMET = "\N{RIGHT-POINTING DOUBLE ANGLE QUOTATION MARK}"
LEFT_SINGLE_GUILLEMET = "\N{SINGLE LEFT-POINTING ANGLE QUOTATION MARK}"
RIGHT_SINGLE_GUILLEMET = "\N{SINGLE RIGHT-POINTING ANGLE QUOTATION MARK}"
ENGLISH = [LEFT_DOUBLE, RIGHT_DOUBLE]
GUILLEMETS = [LEFT_GUILLEMET, RIGHT_GUILLEMET]
NO_MARKS = ["", ""]

#: How docling spells the quotation marks of every text, the page's own and
#: these: straight (docs/09 P58). Other marks it keeps.
DOCLING_SPELLING = str.maketrans(
    {LEFT_DOUBLE: '"', RIGHT_DOUBLE: '"', LEFT_SINGLE: "'", RIGHT_SINGLE: "'"}
)

#: The fixture's lines as its PDF prints them, Chromium's drawing: English
#: marks, a nested pair, the language of the element a `<q>` is in and not
#: its own, a regional language's own pair and one looked up by its
#: language, no marks under `quotes: none` or `content: none`, the page's own
#: pair, marks drawn apart by a margin, a page's own claim to marks, a
#: quotation closed by `no-close-quote`, which draws nothing and touches the
#: text after it, and one drawn without its close mark, which leaves the next
#: one a quotation inside a quotation.
PRINTED = (
    f"A ves{LEFT_DOUBLE}trel{RIGHT_DOUBLE}ian ridge.",
    f"The guide said {LEFT_DOUBLE}torvelish{RIGHT_DOUBLE}, then left.",
    f"She wrote {LEFT_DOUBLE}the {LEFT_SINGLE}marn{RIGHT_SINGLE} stone{RIGHT_DOUBLE} twice.",
    f"Spoken in its own tongue, {LEFT_DOUBLE}halvesk{RIGHT_DOUBLE} still.",
    f"Il dit {LEFT_GUILLEMET}sel {LEFT_SINGLE_GUILLEMET}vor{RIGHT_SINGLE_GUILLEMET} ane{RIGHT_GUILLEMET}.",
    f"Er sagt {LOW_DOUBLE}Kalvenstrom{LEFT_DOUBLE}.",
    "Bare: dorvenish and plenk alone.",
    "Reset: quorrel here.",
    f"Styled: {LEFT_GUILLEMET}yaskel{RIGHT_GUILLEMET}.",
    f"Spaced: mor {LEFT_DOUBLE}del{RIGHT_DOUBLE} vin.",
    f"Claimed: {LEFT_DOUBLE}trovish{RIGHT_DOUBLE} and brasel.",
    f"print({LEFT_DOUBLE}zelt{RIGHT_DOUBLE})",
    f"Unmarked: tel{LEFT_DOUBLE}voska.",
    f"Half: {LEFT_DOUBLE}skelda drawn.",
    f"After it: {LEFT_SINGLE}wendrel{RIGHT_SINGLE}.",
)
#: The marks the snapshot records on each of the fixture's `<q>`, in order.
RECORDED = [
    ENGLISH,  # trel
    ENGLISH,  # torvelish
    ENGLISH,  # the ... stone
    [LEFT_SINGLE, RIGHT_SINGLE],  # marn
    ENGLISH,  # halvesk, in English, whatever its own `lang`
    GUILLEMETS,  # sel ... ane, fr-CH
    [LEFT_SINGLE_GUILLEMET, RIGHT_SINGLE_GUILLEMET],  # vor
    [LOW_DOUBLE, LEFT_DOUBLE],  # Kalvenstrom, de-AT read as de
    NO_MARKS,  # ven
    NO_MARKS,  # plenk
    NO_MARKS,  # quorrel
    GUILLEMETS,  # yaskel
    ENGLISH,  # del
    ENGLISH,  # trovish, whose own attribute the snapshot replaced
    ENGLISH,  # brennish
    ENGLISH,  # zelt
    [LEFT_DOUBLE, ""],  # vos, closed by `no-close-quote`
    [LEFT_DOUBLE, ""],  # skelda
    [LEFT_SINGLE, RIGHT_SINGLE],  # wendrel
]

_RECORDED_RE = re.compile(rf'<q\b[^>]*\s{QUOTES_ATTRIBUTE}="([^"]*)"')


def _page(body: str) -> str:
    return (
        '<html><head><meta charset="utf-8"></head><body><h1>Title</h1>'
        f"{body}</body></html>"
    )


def _line(body: str) -> str:
    """The plain text of `body`, which follows the title."""
    return extract(_page(body), []).text.split("\n\n", 1)[1].strip()


def _q(marks: list[str] | None, touches: str | None = None) -> str:
    """A `<q>` start tag as a snapshot writes it."""
    attributes = "" if marks is None else f" {QUOTES_ATTRIBUTE}='{json.dumps(marks)}'"
    if touches is not None:
        attributes += f' {TOUCH_ATTRIBUTE}="{touches}"'
    return f"<q{attributes}>"


# --------------------------------------------------------------------------- #
# The bridge, on markup
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("marks", "touches", "line"),
    [
        (ENGLISH, "before after", 'x un"break"able y'),
        (ENGLISH, "before", 'x un"break" able y'),
        (ENGLISH, None, 'x un "break" able y'),
        (
            GUILLEMETS,
            "before after",
            f"x un{LEFT_GUILLEMET}break{RIGHT_GUILLEMET}able y",
        ),
        (NO_MARKS, "before after", "x unbreakable y"),
        (NO_MARKS, None, "x un break able y"),
        ([LEFT_DOUBLE, ""], "before after", 'x un"breakable y'),
        (["<", "&"], "before after", "x un<break&able y"),
    ],
    ids=[
        "touching",
        "touching before",
        "drawn apart",
        "the page's own marks",
        "none, touching",
        "none, drawn apart",
        "only the open mark",
        "marks that are markup",
    ],
)
def test_the_bridge_writes_the_marks_the_snapshot_recorded(
    marks: list[str], touches: str | None, line: str
) -> None:
    """The marks stand against the text inside the quotation, and an edge the
    page draws apart keeps its space outside the mark, where docling's own
    marks went inside it: `un" break" able`."""
    assert _line(f"<p>x un{_q(marks, touches)}break</q>able y</p>") == line


def test_a_quotation_no_snapshot_recorded_reads_with_english_marks() -> None:
    """Markup the snapshot did not record, a snapshot from before docs/09
    P144 or a page read without one, is drawn as the default style sheet
    draws a page of no known language, with English's marks, the pair
    inside a quotation the inner one. An attribute that is not a pair of
    strings is read as none was written."""
    assert _line("<p>a <q>b <q>c</q> d</q> e</p>") == "a \"b 'c' d\" e"
    for written in ("bogus", "[]", '["one"]', "[1, 2]", '{"a": "b"}'):
        body = f"<p>a <q {QUOTES_ATTRIBUTE}='{written}'>b</q> c</p>"
        assert _line(body) == 'a "b" c', written


def test_docling_marks_every_quotation_from_its_markup() -> None:
    """Why the bridge hands docling a `<span>`: its backend writes English
    marks into a `<q>` that the page's CSS draws none for, and would write
    them again beside the bridge's. Should it stop, the bridge's marks stay
    the only ones."""
    texts = [item.text for item in _docling_reading("<p>a <q>b</q> c</p>").texts]
    assert 'a "b" c' in texts
    texts = [item.text for item in _docling_reading("<p>a <span>b</span> c</p>").texts]
    assert "a b c" in texts
    assert _line(f"<p>a {_q(NO_MARKS)}b</q> c</p>") == "a b c"


def test_the_marks_reach_every_surface() -> None:
    """content.md, content.txt, the chunks and content.json's item hold the
    same quotation."""
    result = extract(
        _page(f"<p>He said {_q(ENGLISH, 'after')}norvel</q>, then left.</p>"), []
    )
    written = 'He said "norvel", then left.'
    assert written in result.markdown
    assert written in result.text
    assert any(
        written in record["text"] for record in build_chunk_records(result.chunk_seeds)
    )
    texts = [item["text"] for item in json.loads(result.document_json)["texts"]]
    assert written in texts


def test_a_caption_and_a_chrome_region_read_the_marks_as_the_backend_does() -> None:
    """Where the snapshot's tables and the backend's differ in number, as a
    nested table makes them, the bridge looks for each caption the page wrote
    among the backend's; and it files an item as chrome by the text of its
    region. Both read the page. With docling-slim 2.151's marks in the items
    and none in the page, the caption was reported lost and the nav's item
    reached content.md."""
    body = (
        f"<table><caption>Table of {_q(ENGLISH)}brennish</q> rows</caption>"
        "<tr><td><table><tr><td>gelt</td></tr></table></td></tr></table>"
    )
    result = extract(_page(body), [])
    assert result.warnings == []
    assert 'Table of "brennish" rows' in result.markdown
    page = (
        '<html><head><meta charset="utf-8"></head><body>'
        f'<nav><a href="#x">Read {_q(ENGLISH)}Holvar</q> first</a></nav>'
        '<h1 id="x">Title</h1><p>Body.</p></body></html>'
    )
    result = extract(page, [])
    document = json.loads(result.document_json)
    layers = {
        item["text"]: item["content_layer"]
        for item in document["texts"]
        if "Holvar" in item["text"]
    }
    assert layers == {'Read "Holvar" first': "furniture"}
    assert "Holvar" not in result.markdown


def test_a_page_without_a_quotation_is_left_as_it_is() -> None:
    page = _page("<p>No <span>quotation</span> here, <b>queue</b> or q.</p>")
    assert write_quotation_marks(page) is page


def test_marks_holding_the_bridges_own_characters_are_the_pages() -> None:
    """A page's `quotes` can draw U+E000, the character docling writes for a
    line break, which it deletes from the page's text and the bridge warns
    about (docs/09 P56): the check reads the page with its marks written."""
    line_break = chr(0xE000)
    plain = extract(_page("<p>a <q>b</q> c</p>"), [])
    marked = extract(_page(f"<p>a {_q([line_break, ''])}b</q> c</p>"), [])
    assert not any("U+E000" in warning for warning in plain.warnings)
    assert any("U+E000" in warning for warning in marked.warnings)


def test_each_quotation_is_written_where_it_stands() -> None:
    """The `<q>` tags become a `<span>`'s, its attributes kept, with the marks
    just inside, a quotation in a quotation's and one written `<q/>`, which
    docling's parser reads as empty, included."""
    marks = json.dumps(["(", ")"])
    page = (
        f"<p>a<q class='x' {QUOTES_ATTRIBUTE}='{marks}'>b<q>c</q></q >d"
        f"<q {QUOTES_ATTRIBUTE}='{marks}'/>e</p>"
    )
    assert write_quotation_marks(page) == (
        f"<p>a<span class='x' {QUOTES_ATTRIBUTE}='{marks}'>(b<span>"
        f"{LEFT_SINGLE}c{RIGHT_SINGLE}</span>)</span>d"
        f"<span {QUOTES_ATTRIBUTE}='{marks}'>()</span>e</p>"
    )


# --------------------------------------------------------------------------- #
# The whole pipeline
# --------------------------------------------------------------------------- #


@pytest.fixture(scope="module")
def captured(tmp_path_factory: pytest.TempPathFactory) -> dict[str, str]:
    directory = tmp_path_factory.mktemp("quotation-marks")
    pdf = directory / "quotation_marks.pdf"
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "webshot",
            str(FIXTURE),
            "--output",
            str(pdf),
            "--no-ocr",
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    bundle = pdf.with_suffix(".ai")
    chunks = [
        json.loads(line)
        for line in (bundle / "chunks.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    return {
        "content.md": (bundle / "content.md").read_text(encoding="utf-8"),
        "content.txt": (bundle / "content.txt").read_text(encoding="utf-8"),
        "chunks.jsonl": "\n".join(chunk["text"] for chunk in chunks),
        "content.html": (bundle / "content.html").read_text(encoding="utf-8"),
        "pdf": "\n".join(
            page.extract_text() or "" for page in PdfReader(str(pdf)).pages
        ),
        "warnings": json.dumps(
            json.loads((bundle / "manifest.json").read_text(encoding="utf-8")).get(
                "warnings"
            )
        ),
    }


@pytest.mark.browser
def test_the_snapshot_records_the_marks_each_quotation_is_drawn_with(
    captured: dict[str, str],
) -> None:
    """And names the edges where the text beside a mark touches it: the marks
    are left out of the gap, which a margin still makes. The attribute is
    always WebShot's: a page's own is replaced on a `<q>` and removed from
    anything else."""
    html = captured["content.html"]
    assert "brasel" in html
    assert html.count(QUOTES_ATTRIBUTE) == len(RECORDED)
    recorded = [
        json.loads(value.replace("&quot;", '"')) for value in _RECORDED_RE.findall(html)
    ]
    assert recorded == RECORDED
    assert re.search(rf'<q [^>]*{TOUCH_ATTRIBUTE}="before after"[^>]*>trel</q>', html)
    assert re.search(r"<q [^>]*>del</q>", html)
    assert not re.search(rf"<q [^>]*{TOUCH_ATTRIBUTE}[^>]*>del</q>", html)


@pytest.mark.browser
def test_the_pdf_prints_what_the_snapshot_recorded(captured: dict[str, str]) -> None:
    """The ground truth: Chromium's drawing. pypdf reads the caption over
    three lines."""
    pdf = captured["pdf"]
    for line in PRINTED:
        assert line in pdf.splitlines(), line
    assert re.search(rf"Table of\s+{LEFT_DOUBLE}brennish{RIGHT_DOUBLE}\s+rows", pdf)


@pytest.mark.browser
def test_every_text_surface_reads_each_quotation_as_the_page_draws_it(
    captured: dict[str, str],
) -> None:
    for name in ("content.md", "content.txt", "chunks.jsonl"):
        lines = captured[name].splitlines()
        for line in PRINTED:
            assert line.translate(DOCLING_SPELLING) in lines, (name, line)
        assert any('Table of "brennish" rows' in line for line in lines), name
    assert captured["warnings"] == "[]"


@pytest.mark.browser
def test_the_default_marks_are_the_ones_chromium_draws() -> None:
    """`QUOTATION_MARKS` and the snapshot's lookup in it, against Chromium's
    drawing of two nested `<q>` under each language it lists, tags it finds
    by a shorter one, and tags it does not list, which take English's."""
    tags = [
        *QUOTATION_MARKS,
        "de-AT",
        "sr-Latn-RS",
        "fr-BE",
        "de_DE",
        "zh-TW",
        "zh-Hans",
        "pt-BR",
        "es",
        "ko",
        "xx",
        "",
    ]
    body = "".join(
        f'<p lang="{tag}">A<q>B<q>C</q>D</q>E</p>'
        if tag
        else "<p>A<q>B<q>C</q>D</q>E</p>"
        for tag in tags
    )
    style = "body { font-family: sans-serif; font-variant-ligatures: none; }"
    page_html = f"<html><head><style>{style}</style></head><body>{body}</body></html>"

    async def run() -> tuple[dict[str, Any], bytes]:
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            try:
                page = await browser.new_page()
                await page.set_content(page_html)
                extracted = await extract_semantic_content(page)
                return extracted, await page.pdf()
            finally:
                await browser.close()

    extracted, pdf = asyncio.run(run())
    recorded = [
        json.loads(value.replace("&quot;", '"'))
        for value in _RECORDED_RE.findall(extracted["html"])
    ]
    assert len(recorded) == 2 * len(tags)
    written = [
        f"A{outer[0]}B{inner[0]}C{inner[1]}D{outer[1]}E"
        for outer, inner in zip(recorded[::2], recorded[1::2], strict=True)
    ]
    text = "\n".join(
        page.extract_text() or "" for page in PdfReader(BytesIO(pdf)).pages
    )
    printed = [line for line in text.splitlines() if line.startswith("A")]
    assert dict(zip(tags, printed, strict=True)) == dict(
        zip(tags, written, strict=True)
    )
