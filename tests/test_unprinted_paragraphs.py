"""Each long paragraph of the bundle compared with the PDF on its own (docs/09 P155-3).

A share over the whole page averaged a loss of four tab panels away: 0.93 of a
15,000-word page printed, far above the floor, and nothing said so. So each
paragraph long enough to compare is looked for in the PDF's text, and one the
PDF lacks is named, unless it is an image's alt text, which a PDF prints as
the image, or text another warning names already. tests/fixtures/
folded_tabs_page.html carries the end-to-end case: a box folded after a
heading, which no control opens and only this check names. All of the text
is invented.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from webshot.cli import main
from webshot.render.text_layer import (
    NAMED_PARAGRAPHS,
    PARAGRAPH_LETTERS,
    PARAGRAPH_SHARE,
    UnprintedParagraphs,
    image_alt_texts,
    unprinted_paragraphs,
    unprinted_paragraphs_warning,
)

FERRY = (
    "The ferry crossed the river forty times a day in summer and twelve in "
    "winter, and the ferryman kept a ledger of every crossing, with the weather, "
    "the fare and the name of anyone who argued about the fare."
)
FLOOD = (
    "The spring flood carried the landing stage half a mile downstream, and for "
    "a fortnight the ferry tied up at the miller's wall, where the miller charged "
    "the ferryman a coin a day for the use of his ring."
)
BRIDGE = (
    "When the bridge opened the ferry lost its walkers in a single week, and the "
    "ferryman sold the boat to the museum, which keeps it in the yard under a "
    "roof of corrugated iron that leaks onto both of the oars."
)


def test_a_paragraph_the_pdf_lacks_is_named_and_one_it_holds_is_not() -> None:
    found = unprinted_paragraphs(
        f"Ferry\n{FERRY}\n{FLOOD}\n{BRIDGE}\n", [f"Ferry {FERRY}", BRIDGE]
    )
    assert found == UnprintedParagraphs(checked=3, missing=(FLOOD,), accounted=0)


def test_short_lines_are_not_compared_and_long_ones_always_are() -> None:
    """A line under `PARAGRAPH_LETTERS` letters and digits, a heading or a
    label, is not compared; every line at it is, so a paragraph compared
    always holds runs to look for and none passes for having none."""
    short = "Opening hours and fares for the ferry"
    assert len("".join(c for c in short if c.isalnum())) < PARAGRAPH_LETTERS
    found = unprinted_paragraphs(f"{short}\n{FERRY}\n", [""])
    assert found.checked == 1
    assert found.missing == (FERRY,)


def test_a_pdf_with_no_text_lacks_every_paragraph() -> None:
    """Absence is not success: a print with no text layer holds none of the
    paragraphs, and every one is named."""
    found = unprinted_paragraphs(f"{FERRY}\n{FLOOD}\n{BRIDGE}\n", [])
    assert found.missing == (FERRY, FLOOD, BRIDGE)


def test_a_paragraph_mostly_printed_is_not_named() -> None:
    """A paragraph the PDF holds a quarter of or more is printed, cut short
    perhaps, which the clipping check answers for (docs/09 P155-3)."""
    half = FERRY[: len(FERRY) // 2]
    assert unprinted_paragraphs(FERRY, [half]).missing == ()
    sliver = FERRY[: int(len(FERRY) * PARAGRAPH_SHARE / 2)]
    assert unprinted_paragraphs(FERRY, [sliver]).missing == (FERRY,)


def test_recognized_text_is_not_compared() -> None:
    bundle = (
        f"{FERRY}\n[OCR text from asset-001, machine-recognized by Tesseract, mean "
        f"confidence 80%:]\n{FLOOD}\n[End of OCR text from asset-001]\n"
    )
    assert unprinted_paragraphs(bundle, [FERRY]) == UnprintedParagraphs(checked=1)


def test_an_alt_text_and_text_another_warning_names_are_counted_apart() -> None:
    """An image's alt text is a line of the bundle that the PDF prints as the
    image; a closed region's text is named by its own warning. Neither is
    named again, and both are counted (docs/09 P155-3)."""
    found = unprinted_paragraphs(
        f"{FERRY}\n{FLOOD}\n{BRIDGE}\n",
        [""],
        alt_texts=[FERRY],
        named=[f"Questions people ask. {FLOOD} And more."],
    )
    assert found == UnprintedParagraphs(checked=3, missing=(BRIDGE,), accounted=2)


def test_every_paragraph_is_kept_and_the_warning_names_five() -> None:
    paragraphs = [f"{FERRY} Crossing number {n}." for n in range(7)]
    found = unprinted_paragraphs("\n".join(paragraphs), [])
    assert len(found.missing) == 7
    message = unprinted_paragraphs_warning(found)
    assert message is not None
    assert message.startswith(
        "Of the 7 paragraphs of the bundle's text long enough to compare on their "
        "own, 7 are not in the PDF's text layer, though content.md and "
        "content.txt, which are embedded in the PDF, hold them: "
        '"The ferry crossed the river forty times a day in\N{HORIZONTAL ELLIPSIS}" '
    )
    assert message.count("The ferry crossed") == NAMED_PARAGRAPHS
    assert "; and 2 more. The PDF holds most of the bundle's text" in message


def test_one_paragraph_reads_in_the_singular_and_none_says_nothing() -> None:
    message = unprinted_paragraphs_warning(
        UnprintedParagraphs(checked=4, missing=(FLOOD,))
    )
    assert message == (
        "Of the 4 paragraphs of the bundle's text long enough to compare on their "
        "own, 1 is not in the PDF's text layer, though content.md and "
        "content.txt, which are embedded in the PDF, hold it: "
        '"The spring flood carried the landing stage half a mile'
        f'\N{HORIZONTAL ELLIPSIS}" ({len(FLOOD)} characters). The PDF holds most '
        "of the bundle's text, so the share measured over the whole page did not "
        "say so. Something kept it from printing: an overlay over the text, a box "
        "the page gives no height or no opacity, or content scrolled out of its "
        "box or hidden from print. Look at the PDF there before relying on it."
    )
    assert unprinted_paragraphs_warning(UnprintedParagraphs(checked=4)) is None


def test_alt_texts_are_read_from_images_alone() -> None:
    html = (
        '<p title="A paragraph with a title">Text</p>'
        '<img src="a.png" alt="The ferry at the miller&#39;s wall">'
        '<img src="b.png" alt=""><img src="c.png">'
        '<a href="#" aria-label="Next">&rsaquo;</a>'
    )
    assert image_alt_texts(html) == ("The ferry at the miller's wall",)


@pytest.mark.browser
def test_a_folded_box_no_control_opens_is_named_by_its_paragraph(
    tmp_path: Path,
) -> None:
    """A box the page gives no height after a heading, not after a strip of
    buttons: nothing opens it or names it as closed, the share over the page
    stays high, and its paragraph was in the bundle and not the PDF with
    nothing said. In faithful mode the tab panels are named by the closed
    regions' warning and not again here (docs/09 P155-3)."""
    fixture = Path(__file__).parent / "fixtures" / "folded_tabs_page.html"
    for mode in ("clean", "faithful"):
        pdf = tmp_path / f"{mode}.pdf"
        assert main([str(fixture), "-o", str(pdf), "--no-ocr", "--mode", mode]) == 0
        manifest = pdf.with_suffix(".ai") / "manifest.json"
        warnings = json.loads(manifest.read_text("utf-8"))["warnings"]
        [paragraphs] = [w for w in warnings if "long enough to compare" in w]
        assert ", 1 is not in the PDF's text layer," in paragraphs, mode
        assert '"The third keeper kept a second almanac of his own,' in paragraphs
        assert "TABWEATHERSENTINEL" not in paragraphs
        assert "The weather was written" not in paragraphs
