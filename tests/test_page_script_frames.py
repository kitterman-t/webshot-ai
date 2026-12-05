"""A page script that throws when WebShot reads or copies a frame (docs/09 P157-1).

A web archive's replay script replaces the getters of an iframe's window and
document, and the DOM's insertion methods, so it can rewrite every frame the
page reads or inserts. Loaded twice, it takes its own first wrapper for the
browser's getter, and every read recurses until the stack runs out. The
snapshot read each frame's document inside a try, but it builds its copy of
the page with `appendChild`, and the replay script's hook on that method read
the inserted frame's window: the RangeError ended the whole capture with exit
5, "capture integrity failure", and `--exclude iframe` did not help, because
the frame stays in the document.

The capture now carries on. The frame is unreadable, as a cross-origin one is,
and its warning says what the read raised. A hook that throws once the node is
in leaves the copy whole; one that throws first leaves the node out, and a
warning names it. A page script's exception that still escapes one of the
bundle's scripts is exit 8, the bundle failing to be built, with the PDF-only
way out named, not 5.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from playwright.async_api import Error as PlaywrightError
from pypdf import PdfReader

from webshot.cli import main
from webshot.errors import BundleBuildError, classify, page_script_location
from webshot.pipeline import _bundle_errors

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "frame_getter_throws.html"

BEFORE = "Before the frame: the keeper wrote the weather at dawn and at dusk."
AFTER = "After the frame: the log ends with the lamp trimmed for the night."
FRAMED = "Framed: high water at seven minutes past four."


def _capture(tmp_path: Path, fragment: str = "") -> dict[str, Any]:
    output = tmp_path / "capture.pdf"
    report = tmp_path / "report.json"
    code = main(
        [
            FIXTURE.as_uri() + fragment,
            "--output",
            str(output),
            "--no-ocr",
            "--report",
            str(report),
        ]
    )
    record = json.loads(report.read_text("utf-8"))
    assert code == 0, record.get("error")
    return {
        "warnings": record["warnings"],
        "markdown": " ".join(
            (output.with_suffix(".ai") / "content.md").read_text("utf-8").split()
        ),
        "pdf": " ".join(
            " ".join(
                page.extract_text() or "" for page in PdfReader(output).pages
            ).split()
        ),
    }


@pytest.mark.browser
def test_a_frame_whose_getter_recurses_is_unreadable_not_fatal(tmp_path: Path) -> None:
    found = _capture(tmp_path)
    # The control: the frame's text prints, so the page did render it.
    assert FRAMED in found["pdf"]
    assert BEFORE in found["markdown"] and AFTER in found["markdown"]
    assert FRAMED not in found["markdown"]
    [frame] = [w for w in found["warnings"] if w.startswith("The frame at")]
    assert frame.startswith(
        'The frame at `body > main > iframe` ("Tide table") could not be read. '
        "Reading its document raised an error (RangeError: Maximum call stack "
        "size exceeded), which the browser's own getter never does, so a script "
        "of the page's had replaced it, and WebShot took the frame as unreadable."
    ), frame
    assert "cross-origin" not in frame
    # The replay script's hook threw after the frame's copy was in: nothing lost.
    assert not [w for w in found["warnings"] if "copied the page" in w]


@pytest.mark.browser
def test_a_hook_that_throws_before_inserting_leaves_the_frame_out_by_name(
    tmp_path: Path,
) -> None:
    found = _capture(tmp_path, "#throws-first")
    assert BEFORE in found["markdown"] and AFTER in found["markdown"]
    [lost] = [w for w in found["warnings"] if "copied the page" in w]
    assert lost == (
        "A script of the page's raised an error as WebShot copied the page for "
        "the bundle (TypeError: the replay script refused the frame), from the "
        "DOM method it had put in place of the browser's, and the copy left out "
        "1 node(s) and what they hold: `body > main > iframe`. The PDF prints them "
        "wherever the page shows them; they are not in content.html, nor in the "
        "content.md, content.txt and chunks.jsonl built from it."
    )


#: The stack Playwright reported for the archive's replay script, its address
#: replaced with an invented one.
PAGE_THREW = PlaywrightError(
    "Page.evaluate: RangeError: Maximum call stack size exceeded\n"
    "    at t.Function.call (https://archive.test/_static/js/replay.js?v=1:21:546)\n"
    "    at b.initIframe (https://archive.test/_static/js/replay.js?v=1:21:818)\n"
    "    at HTMLIFrameElement._get_contentWindow "
    "(https://archive.test/_static/js/replay.js?v=1:21:527)"
)

#: A stack whose innermost frame is one of WebShot's own scripts, which
#: Playwright evaluates rather than loads.
OURS_THREW = PlaywrightError(
    "Page.evaluate: TypeError: Cannot read properties of null (reading 'body')\n"
    "    at copyOf (eval at evaluate (:370:30), <anonymous>:412:26)\n"
    "    at eval (eval at evaluate (:370:30), <anonymous>:430:35)\n"
    "    at UtilityScript.evaluate (<anonymous>:377:18)"
)


def test_the_innermost_frame_says_whose_script_threw() -> None:
    assert page_script_location(PAGE_THREW) == (
        "https://archive.test/_static/js/replay.js?v=1:21:546"
    )
    assert page_script_location(OURS_THREW) is None
    # A page's inline script, named by the page's own address.
    inline = PlaywrightError(
        "Page.evaluate: TypeError: refused\n    at file:///tmp/page.html:20:21\n"
    )
    assert page_script_location(inline) == "file:///tmp/page.html:20:21"
    # A page frame deeper in the stack is a page function WebShot's script
    # called, which threw nothing itself: the innermost frame decides.
    deeper = PlaywrightError(
        "Page.evaluate: TypeError: x\n"
        "    at copyOf (eval at evaluate (:370:30), <anonymous>:412:26)\n"
        "    at owner.appendChild (https://site.test/app.js:3:9)"
    )
    assert page_script_location(deeper) is None
    # No stack is no answer, and not a guess.
    assert page_script_location(PlaywrightError("Target crashed")) is None
    assert page_script_location(ValueError(str(PAGE_THREW))) is None


def test_a_page_script_that_breaks_the_bundle_is_exit_eight_not_five(
    tmp_path: Path,
) -> None:
    # The backstop's absence: an unclassified Playwright error is 5.
    assert classify(PAGE_THREW) == 5
    with pytest.raises(BundleBuildError) as raised, _bundle_errors(tmp_path):
        raise PAGE_THREW
    assert classify(raised.value) == 8
    assert str(raised.value) == (
        "The AI bundle could not be built: a script of the page's, at "
        "https://archive.test/_static/js/replay.js?v=1:21:546, raised an error "
        "inside the script WebShot reads the page with (Page.evaluate: RangeError: "
        "Maximum call stack size exceeded). --no-ai-bundle captures the PDF "
        "without it."
    )
    # WebShot's own script failing is not the page's doing: unchanged.
    with pytest.raises(PlaywrightError), _bundle_errors(tmp_path):
        raise OURS_THREW
