"""A carousel that prints one slide of several: laid out, or named (docs/09 P155-4).

A database's home page showed its latest reports in a strip that scrolls
sideways and snaps, one slide as wide as the strip at a time, inside a column
that clips. The PDF printed the first slide, content.md held all five, and the
only warning was the page-wide share, which named no cause.

tests/fixtures/carousel_page.html holds that shape, and a second carousel in a
banner of a fixed height that clips, which laid out one under another would
run past the banner's foot. Clean mode lays out the first and names the
second; faithful mode names both, and the page-wide share's warning names
them as its cause. All of the text is invented.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pypdf import PdfReader

from webshot.capture.carousels import (
    MIN_LETTERS,
    Carousel,
    Carousels,
    carousels_warning,
    kept_carousels,
    named_carousels,
)
from webshot.cli import main
from webshot.render.text_layer import (
    PrintedShare,
    held_share,
    printed_text_warning,
    runs_of,
)

FIXTURE = Path(__file__).parent / "fixtures" / "carousel_page.html"

FINDS = ("FINDSECONDSENTINEL", "FINDTHIRDSENTINEL", "FINDFOURTHSENTINEL")
BANNER = ("BANNERSECONDSENTINEL", "BANNERTHIRDSENTINEL")

STRIP = Carousel(
    "div.strip",
    slides=5,
    shown=1,
    characters=3270,
    text="The second report of the week.\nThe fifth report of the week.",
)


def _capture(tmp_path: Path, *flags: str) -> tuple[list[str], str, str]:
    """The warnings, content.md and PDF text of a capture, whitespace folded."""
    pdf = tmp_path / "capture.pdf"
    assert main([str(FIXTURE), "--output", str(pdf), "--no-ocr", *flags]) == 0
    bundle = pdf.with_suffix(".ai")
    warnings = json.loads((bundle / "manifest.json").read_text("utf-8"))["warnings"]
    markdown = " ".join((bundle / "content.md").read_text("utf-8").split())
    text = " ".join(
        " ".join(
            page.extract_text() or "" for page in PdfReader(str(pdf)).pages
        ).split()
    )
    return warnings, markdown, text


def test_a_carousel_says_how_many_slides_print_and_where_the_rest_are() -> None:
    message = carousels_warning(
        Carousels(kept=(STRIP,)),
        bundle_text="Latest reports\nThe second report of the week.\n"
        "A picture of the fifth.\nThe fifth report of the week.\n",
        unrolling=False,
    )
    assert message == (
        "The page has 1 carousel that scrolls sideways to slides a PDF cannot "
        "scroll to: div.strip shows 1 of its 5 slides, and the other 4 slides "
        "hold 3,270 characters, in the bundle but not in the PDF. WebShot printed "
        "the page as it was shown; clean mode lays a carousel's slides out one "
        "under another where they then fit the page."
    )


def test_where_the_hidden_text_is_is_read_from_the_bundle() -> None:
    """In neither when the bundle lacks it; not in the PDF, and nothing said of
    a bundle, without one (as the closed regions' warning reads it)."""
    lacking = carousels_warning(
        Carousels(kept=(STRIP,)), bundle_text="Other text.", unrolling=True
    )
    assert lacking is not None
    assert "3,270 characters, in neither the PDF nor the bundle." in lacking
    assert lacking.endswith(
        "WebShot laid the slides out one under another, and they did not then "
        "fit the page, so it left them as they were. A --css stylesheet that "
        "lets the carousel wrap or stack its slides for print keeps them on the "
        "page."
    )
    unbundled = carousels_warning(
        Carousels(kept=(STRIP,)), bundle_text=None, unrolling=True
    )
    assert unbundled is not None
    assert "bundle" not in unbundled
    assert "3,270 characters, not in the PDF." in unbundled


def test_many_carousels_name_three_and_none_says_nothing() -> None:
    message = carousels_warning(
        Carousels(kept=(STRIP,) * 5), bundle_text=None, unrolling=False
    )
    assert message is not None
    assert message.startswith("The page has 5 carousels that scroll sideways")
    assert message.count("div.strip shows") == 3
    assert "; and 2 more." in message
    assert carousels_warning(Carousels(), bundle_text=None, unrolling=True) is None


def test_carousels_that_could_not_be_measured_say_so() -> None:
    """A check that did not run is said not to have run, never passed as a
    page with nothing hidden."""
    assert carousels_warning(
        Carousels(unread="the width the page prints at could not be read"),
        bundle_text=None,
        unrolling=True,
    ) == (
        "WebShot could not measure the page's carousels at the width it prints at "
        "(the width the page prints at could not be read), so whether the PDF "
        "shows all their slides was not checked."
    )


def test_the_page_wide_share_names_a_carousel_as_its_cause() -> None:
    """The database's page printed 44% of its text and the warning named no
    cause; the carousel the capture measured is named (docs/09 P155-4)."""
    low = PrintedShare(runs=3949, printed=1728)
    message = printed_text_warning(low, carousels=named_carousels((STRIP,)))
    assert message is not None
    assert (
        "(44%), so the PDF shows much less of the page than content.md and "
        "content.txt, which are embedded in it, say it has. On this page a "
        "carousel at div.strip shows 1 of its 5 slides, and a PDF cannot scroll "
        "to the rest, as the warning about the page's carousels says."
    ) in message
    assert named_carousels(()) == ""
    assert "carousel" not in (printed_text_warning(low) or "")


@pytest.mark.browser
def test_faithful_mode_names_each_carousel_and_the_share_names_them(
    tmp_path: Path,
) -> None:
    warnings, markdown, text = _capture(tmp_path, "--mode", "faithful")
    [named] = [w for w in warnings if "carousel" in w and w.startswith("The page has")]
    assert named.startswith(
        "The page has 2 carousels that scroll sideways to slides a PDF cannot "
        "scroll to: div.finds-strip shows 1 of its 4 slides, and the other 3 "
        "slides hold "
    )
    assert "div.banner-strip shows 1 of its 3 slides, and the other 2 slides" in named
    assert named.count("in the bundle but not in the PDF") == 2
    [share] = [w for w in warnings if "distinct 20-character runs" in w]
    assert "On this page a carousel at div.finds-strip shows 1 of its 4 slides" in share
    # The share spoke, so the paragraphs are not named a second time.
    assert not [w for w in warnings if "long enough to compare" in w]
    for hidden in (*FINDS, *BANNER):
        assert hidden in markdown and hidden not in text, hidden
    assert "FINDFIRSTSENTINEL" in text and "BANNERFIRSTSENTINEL" in text


@pytest.mark.browser
def test_clean_mode_lays_out_the_slides_that_fit_and_names_the_rest(
    tmp_path: Path,
) -> None:
    """The first carousel's slides fit the page one under another and print;
    the banner's would run past its fixed foot, where it clips them, so it is
    left as it was and named, with the remedy that is left (docs/09 P155-4)."""
    warnings, markdown, text = _capture(tmp_path)
    for shown in ("FINDFIRSTSENTINEL", *FINDS, "BANNERFIRSTSENTINEL"):
        assert shown in markdown and shown in text, shown
    for hidden in BANNER:
        assert hidden in markdown and hidden not in text, hidden
    [named] = [w for w in warnings if "carousel" in w]
    assert named.startswith(
        "The page has 1 carousel that scrolls sideways to slides a PDF cannot "
        "scroll to: div.banner-strip shows 1 of its 3 slides"
    )
    assert "did not then fit the page" in named
    # The banner's hidden slides are this warning's, not the paragraphs'.
    assert not [w for w in warnings if "long enough to compare" in w]


@pytest.mark.browser
def test_only_a_strip_that_overflows_at_the_printed_width_is_laid_out() -> None:
    """A strip that snaps is asked about first, at the window's width; at the
    printed width one whose cards all fit shows every card, and laying it out
    would only move them. The strip that overflows and fits once laid out is
    marked; the banner's, which would run past its foot, is not (docs/09
    P155-4)."""
    import asyncio

    from playwright.async_api import async_playwright

    from webshot.capture.carousels import has_carousels, release_carousels
    from webshot.capture.prepare import BASE_PRINT_CSS

    async def run() -> tuple[bool, Carousels, list[str]]:
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            try:
                page = await browser.new_page(viewport={"width": 1440, "height": 1000})
                await page.goto(FIXTURE.as_uri())
                await page.add_style_tag(content=BASE_PRINT_CSS)
                await page.emulate_media(media="print")
                found = await has_carousels(page)
                released = await release_carousels(page, 779, unroll=True)
                marked = await page.evaluate(
                    "() => [...document.querySelectorAll('[data-webshot-unrolled]')]"
                    ".map(e => e.className)"
                )
                return found, released, marked
            finally:
                await browser.close()

    found, released, marked = asyncio.run(run())
    assert found
    assert marked == ["finds-strip"]
    assert released.unrolled == 1
    assert [carousel.name for carousel in released.kept] == ["div.banner-strip"]
    assert released.kept[0].shown == 1 and released.kept[0].slides == 3


def test_a_carousel_with_too_few_letters_hidden_is_not_kept() -> None:
    """Counted in letters and digits, not characters: three slides holding a
    number and a dash each are 21 characters and 3 digits, and keep less from
    the PDF than a reader would search for (review of #429)."""

    def described(name: str, text: str) -> dict[str, object]:
        return {
            "carousel": name,
            "slides": 4,
            "shown": 1,
            "characters": len(text),
            "text": text,
        }

    numbers = "- 1 - - -\n- 2 - - -\n- 3 -"
    assert len(numbers) > MIN_LETTERS
    kept = kept_carousels(
        [
            described("div.numbers", numbers),
            described("div.logos", "x" * (MIN_LETTERS - 1)),
            described("div.cards", "x" * MIN_LETTERS),
        ]
    )
    assert [carousel.name for carousel in kept] == ["div.cards"]


#: Four slide captions of three words each: 16 letters and digits a line,
#: under one run, and 79 characters between them.
CAPTIONS = Carousel(
    "div.reports",
    slides=5,
    shown=1,
    characters=79,
    text="Annual report 1931\nAnnual report 1932\nAnnual report 1933\n"
    "Annual report 1934",
)


def test_captions_too_short_to_look_for_are_not_said_to_be_in_neither() -> None:
    """Each caption has fewer letters and digits than one run, so the
    comparison has nothing to look for. The share of 0 that gave said the
    captions were in neither deliverable while content.txt held every one
    (review of #429): the warning says only what the layout measured."""
    bundle = "Reports\n" + CAPTIONS.text + "\n"
    message = carousels_warning(
        Carousels(kept=(CAPTIONS,)), bundle_text=bundle, unrolling=False
    )
    assert message is not None
    assert "in neither" not in message and "in the bundle" not in message
    assert (
        "div.reports shows 1 of its 5 slides, and the other 4 slides hold 79 "
        "characters, not in the PDF."
    ) in message
    assert held_share(CAPTIONS.text, runs_of(bundle)) is None


@pytest.mark.browser
def test_a_carousel_of_short_captions_is_named_without_a_claim_on_the_bundle(
    tmp_path: Path,
) -> None:
    """End to end: slides captioned with a few words each, which the bundle
    holds, are named as not in the PDF and nothing is said of the bundle."""
    fixture = Path(__file__).parent / "fixtures" / "carousel_captions_page.html"
    pdf = tmp_path / "captions.pdf"
    assert main([str(fixture), "-o", str(pdf), "--no-ocr", "--mode", "faithful"]) == 0
    bundle = pdf.with_suffix(".ai")
    warnings = json.loads((bundle / "manifest.json").read_text("utf-8"))["warnings"]
    [named] = [w for w in warnings if "carousel" in w and w.startswith("The page has")]
    assert "div.captions-strip shows 1 of its 5 slides" in named
    assert "characters, not in the PDF." in named
    assert "in neither" not in named
    markdown = (bundle / "content.md").read_text("utf-8")
    for caption in (
        "Ledger of 1932",
        "Ledger of 1933",
        "Ledger of 1934",
        "Ledger of 1935",
    ):
        assert caption in markdown, caption
