"""What a capture removed as not the document is named, with its words (docs/09 P146-1).

A class showcase's blog post lost its two reader comments in clean mode: the
`.comments` rule removed Blogger's `div.comments`, 515 words, and the log said
"Removed 2 non-document element(s)" and nothing else. Faithful mode kept them.

Now the log names each removed box with the rule that matched it and the
words it showed, the `--report` lists them, and a box clean mode removed as
chrome that showed a paragraph's worth of words outside links is a manifest
warning. tests/fixtures/removed/blog_post_comments.html is that page, with
invented names and words. The rules themselves are unchanged: a comment feed
is still chrome to clean mode (docs/09 P23-8, P132-1).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from pypdf import PdfReader

from webshot.capture.removals import (
    LOGGED_REMOVALS,
    REMOVED_PROSE_WORDS,
    Removals,
    RemovedBox,
    removals_failure_message,
    removed_elements_message,
    removed_text_warning,
)
from webshot.cli import main

FIXTURES = Path(__file__).parent / "fixtures"
POST = FIXTURES / "removed" / "blog_post_comments.html"
PANEL = FIXTURES / "marks" / "print_shows_panel.html"
COMMENT = "the morning crossings carry most of the commuters"

#: The comment block's words in the fixture, counted by hand: 102, of which
#: 7 are link text ("River Ashdown", "Juniper Vale", "Post a Comment").
COMMENTS = {
    "name": "div.comments",
    "reason": "noise",
    "rule": ".comments",
    "words": 102,
    "link_words": 7,
    "frames": 0,
}
NAV = {
    "name": "nav",
    "reason": "noise",
    "rule": "nav",
    "words": 3,
    "link_words": 3,
    "frames": 0,
}


def _capture(
    tmp_path: Path, page: Path, *extra: str
) -> tuple[str, dict[str, Any], list[str]]:
    pdf = tmp_path / "capture.pdf"
    report = tmp_path / "report.json"
    assert (
        main(
            [
                str(page),
                "--output",
                str(pdf),
                "--no-ocr",
                "--report",
                str(report),
                *extra,
            ]
        )
        == 0
    )
    printed = " ".join(
        " ".join(p.extract_text() or "" for p in PdfReader(str(pdf)).pages).split()
    )
    manifest = json.loads(
        (pdf.with_suffix(".ai") / "manifest.json").read_text(encoding="utf-8")
    )
    return printed, json.loads(report.read_text(encoding="utf-8")), manifest["warnings"]


@pytest.mark.browser
def test_clean_mode_names_the_comments_it_removed_and_warns(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO", logger="webshot")
    printed, report, warnings = _capture(tmp_path, POST)
    assert COMMENT not in printed
    assert report["removed_elements"] == [NAV, COMMENTS]
    [line] = [
        r.getMessage() for r in caplog.records if "non-document" in r.getMessage()
    ]
    assert line == (
        "Removed 2 non-document element(s): div.comments (matched by .comments: "
        "102 words, 7 in links); nav (matched by nav: 3 words, all in links)."
    )
    # The navigation's words are all links: named, not warned about.
    [warning] = [w for w in warnings if w.startswith("Clean mode removed")]
    assert warning.startswith("Clean mode removed 1 box as page chrome")
    assert "div.comments (matched by .comments: 95 words outside links)" in warning
    assert warning in report["warnings"]


@pytest.mark.browser
def test_faithful_mode_keeps_the_comments_and_removes_nothing(tmp_path: Path) -> None:
    printed, report, warnings = _capture(tmp_path, POST, "--mode", "faithful")
    assert COMMENT in printed
    assert report["removed_elements"] == []
    assert not [w for w in warnings if w.startswith("Clean mode removed")]


@pytest.mark.browser
def test_an_excluded_box_is_named_and_not_warned_about(tmp_path: Path) -> None:
    """`--exclude` is the user's choice: listed, never a warning."""
    _, report, warnings = _capture(
        tmp_path, POST, "--mode", "faithful", "--exclude", ".comments"
    )
    assert report["removed_elements"] == [
        {**COMMENTS, "reason": "exclude", "rule": ".comments"}
    ]
    assert not [w for w in warnings if w.startswith("Clean mode removed")]


@pytest.mark.browser
def test_a_box_the_print_shows_anyway_is_not_named_as_removed(tmp_path: Path) -> None:
    """A mark that came off (P128) is not a removal: the PDF printed the box."""
    _, report, warnings = _capture(tmp_path, PANEL)
    assert any("print stylesheet shows anyway" in w for w in warnings)
    names = [box["name"] for box in report["removed_elements"]]
    assert "div.viewitem-panel" not in names
    assert not any(box["reason"] == "overlay" for box in report["removed_elements"])


def _box(
    words: int, link_words: int = 0, reason: str = "noise", **extra: Any
) -> RemovedBox:
    return RemovedBox(
        name=extra.pop("name", "div.box"),
        reason=reason,
        rule=extra.pop("rule", ".box"),
        words=words,
        link_words=link_words,
        **extra,
    )


def test_a_paragraph_outside_links_is_the_line_between_a_note_and_a_warning() -> None:
    under = Removals((_box(REMOVED_PROSE_WORDS - 1 + 40, link_words=40),))
    at = Removals((_box(REMOVED_PROSE_WORDS + 40, link_words=40),))
    assert removed_text_warning(under) is None
    warning = removed_text_warning(at)
    assert warning is not None
    assert (
        f"div.box (matched by .box: {REMOVED_PROSE_WORDS} words outside links)"
        in warning
    )


@pytest.mark.parametrize("reason", ["consent", "exclude"])
def test_a_consent_dialog_or_an_excluded_box_is_never_this_warning(reason: str) -> None:
    """The consent dialog has its own warning; `--exclude` is the user's choice."""
    assert removed_text_warning(Removals((_box(500, reason=reason),))) is None


def test_an_overlay_holding_prose_is_warned_about() -> None:
    warning = removed_text_warning(Removals((_box(300, reason="overlay", rule=""),)))
    assert warning is not None
    assert "div.box (an overlay over the page: 300 words outside links)" in warning


def test_the_log_names_the_most_words_first_and_counts_the_rest() -> None:
    boxes = tuple(_box(n, name=f"div.b{n}") for n in range(LOGGED_REMOVALS + 3))
    line = removed_elements_message(Removals(boxes))
    assert line is not None
    assert line.startswith(
        f"Removed {LOGGED_REMOVALS + 3} non-document element(s): div.b10 "
    )
    # The three with the fewest words, 0 + 1 + 2 of them, are counted, not named.
    assert line.endswith("; and 3 more, with 3 words.")
    assert "div.b2 " not in line and "div.b3 " in line


def test_each_rule_and_what_the_box_held_is_said() -> None:
    line = removed_elements_message(
        Removals(
            (
                _box(0, reason="overlay", rule="", name="div.splash"),
                _box(12, reason="consent", rule="Osano", name="div.osano-cm-window"),
                _box(1, 1, reason="exclude", rule="#share", name="div#share", frames=2),
            )
        )
    )
    assert line == (
        "Removed 3 non-document element(s): "
        "div.osano-cm-window (Osano's consent dialog: 12 words); "
        "div#share (--exclude #share: 1 word, in a link, 2 frames); "
        "div.splash (an overlay over the page: no text)."
    )


def test_removals_that_could_not_be_read_are_a_warning_not_an_empty_list() -> None:
    """Absence is not success: an unread list warns, and the report says null."""
    failed = Removals(failure="Execution context was destroyed")
    assert removed_elements_message(failed) is None
    assert removed_text_warning(failed) is None
    message = removals_failure_message(failed)
    assert message is not None and "Execution context was destroyed" in message
    assert removals_failure_message(Removals()) is None
