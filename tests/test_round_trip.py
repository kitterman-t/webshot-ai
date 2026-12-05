"""A round trip to the printed width, and waiting for the page to put itself back (docs/09 P145).

Clean mode lays the page out at the paper's width before the bundle and the
render, and puts the window back. A page that rebuilt its byline for the
narrow window put the wide one back 400 ms later, and the render, which came
at once, printed the narrow one: in CI, whenever a frame of the page was drawn
in the few milliseconds the window was narrow. The covered-text check then
compared the render's narrow byline with its own print's wide one and said it
could not measure (`test_covered_text`, P135-1's rebuilding page).

A frame drawn while the window is narrow is what a loaded machine supplies by
chance. `frames_while_narrow` supplies it on every run, so each test here holds
on any machine, and fails on the code before the fix whatever its load.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path
from typing import Any, TypeVar

import pytest
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page, async_playwright
from pypdf import PdfReader

from webshot.capture.prepare import BASE_PRINT_CSS, adopt_stylesheet
from webshot.cli import main
from webshot.config import CaptureOptions
from webshot.render.clipping import release_wide_boxes
from webshot.render.round_trip import (
    LAYOUT_SETTLE_MS,
    RoundTrip,
    at_width,
    unsettled_message,
)

FIXTURES = Path(__file__).parent / "fixtures"
BYLINE_PAGE = FIXTURES / "round_trip_byline_page.html"
REBUILD = FIXTURES / "covering_resize_rebuild_page.html"

WIDE = "By the quay desk"
NARROW = "By the quay desk, filed from the harbor wall"

T = TypeVar("T")

_SET_VIEWPORT_SIZE = Page.set_viewport_size


@pytest.fixture
def frames_while_narrow(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Draw a frame of the page each time the window is narrowed.

    On an idle machine the window is narrow for a millisecond or two and a
    frame lands in that time now and then; on a loaded one it often does.
    """

    async def narrowed(self: Page, viewport_size: Any) -> None:
        before = self.viewport_size
        await _SET_VIEWPORT_SIZE(self, viewport_size)
        if before and viewport_size["width"] < before["width"]:
            await self.evaluate(
                "() => new Promise(resolve => requestAnimationFrame("
                "() => setTimeout(resolve, 0)))"
            )

    monkeypatch.setattr(Page, "set_viewport_size", narrowed)
    yield


def _on_page(
    html: str | Path, act: Callable[[Page], Awaitable[T]], *, print_media: bool = False
) -> T:
    async def run() -> T:
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch()
            try:
                page = await browser.new_page(viewport={"width": 1440, "height": 900})
                if isinstance(html, Path):
                    await page.goto(html.as_uri())
                else:
                    await page.set_content(html)
                if print_media:
                    await adopt_stylesheet(page, BASE_PRINT_CSS)
                    await page.emulate_media(media="print")
                return await act(page)
            finally:
                await browser.close()

    return asyncio.run(run())


async def _byline(page: Page) -> str:
    return str(
        await page.evaluate("() => document.querySelector('.byline').textContent")
    )


async def _trip(page: Page, script: str | None = None) -> RoundTrip:
    async with at_width(page, 779) as trip:
        if script is not None:
            await trip.evaluate(script)
    return trip


@pytest.mark.browser
def test_clean_mode_waits_for_the_byline_before_the_bundle_and_the_render(
    frames_while_narrow: None,
) -> None:
    """The narrow byline was still in place when `release_wide_boxes` returned,
    and the bundle and the render came next, at once."""

    async def act(page: Page) -> tuple[str, tuple[str, ...]]:
        found = await release_wide_boxes(
            page, CaptureOptions(source="fixture", output=Path("unused.pdf"))
        )
        return await _byline(page), found.unsettled

    byline, unsettled = _on_page(BYLINE_PAGE, act, print_media=True)
    assert byline == WIDE
    assert unsettled == ()


@pytest.mark.browser
def test_a_clean_capture_prints_the_byline_of_the_wide_window(
    tmp_path: Path, frames_while_narrow: None
) -> None:
    pdf = tmp_path / "capture.pdf"
    assert main([str(BYLINE_PAGE), "--output", str(pdf), "--no-ocr"]) == 0
    manifest = json.loads((tmp_path / "capture.ai" / "manifest.json").read_text())
    text = " ".join(
        " ".join(
            page.extract_text() or "" for page in PdfReader(str(pdf)).pages
        ).split()
    )
    assert manifest["warnings"] == []
    assert f"{WIDE} High water at the north quay" in text
    assert "filed from the harbor wall" not in text
    bundle = (tmp_path / "capture.ai" / "content.txt").read_text(encoding="utf-8")
    assert "filed from the harbor wall" not in bundle


@pytest.mark.browser
def test_the_wait_is_as_long_as_the_page_takes() -> None:
    """The byline comes back 400 ms after the window does; the trip waits for
    that, not for the whole bound."""
    trip = _on_page(BYLINE_PAGE, _trip)
    assert trip.unsettled is None
    assert trip.unchecked is None
    assert 300 <= trip.waited_ms < LAYOUT_SETTLE_MS


@pytest.mark.browser
def test_a_page_that_changes_nothing_is_not_waited_for() -> None:
    trip = _on_page("<p>Low water at the south quay, 12:58.</p>", _trip)
    assert (trip.unsettled, trip.unchecked, trip.waited_ms) == (None, None, 0)


@pytest.mark.browser
def test_webshots_own_changes_are_not_the_pages() -> None:
    """`fit_frames` sets a frame's height in its style attribute, and the
    release scripts set attributes of their own, while the window is narrow."""
    own = """() => {
        const line = document.querySelector('p');
        line.style.setProperty('height', '90px', 'important');
        line.className = 'grown';
        line.append(document.createElement('span'));
    }"""
    trip = _on_page(
        "<p>Low water at the south quay, 12:58.</p>", lambda page: _trip(page, own)
    )
    assert (trip.unsettled, trip.unchecked, trip.waited_ms) == (None, None, 0)


@pytest.mark.browser
def test_a_script_that_lets_the_page_run_is_refused() -> None:
    """Its changes and the page's could not be told apart."""

    async def act(page: Page) -> RoundTrip:
        return await _trip(page, "async () => { document.body.className = 'x'; }")

    with pytest.raises(PlaywrightError, match="must be synchronous"):
        _on_page("<p>Low water.</p>", act)


#: A class the page takes at the narrow width and drops at the wide one.
STATE_CLASS = """<!doctype html><div class="bar">Tide office</div><script>
  addEventListener('resize', () => document.querySelector('.bar')
    .classList.toggle('bar--narrow', innerWidth < 1000));
</script>"""

#: A spacer prepended at each narrow width and never taken away (the stuck
#: page of P135-1).
STUCK = """<!doctype html><p>Low water.</p><script>
  addEventListener('resize', () => {
    if (innerWidth < 1000) document.body.prepend(Object.assign(
      document.createElement('div'), {className: 'spacer'}));
  });
</script>"""

#: The byline's words changed in place at the narrow width, and never back.
RENAMED = """<!doctype html><p class="byline">By the quay desk</p><script>
  addEventListener('resize', () => {
    if (innerWidth < 1000) document.querySelector('.byline').firstChild.data = 'By the harbor wall';
  });
</script>"""


@pytest.mark.browser
def test_a_class_dropped_again_is_the_page_put_back() -> None:
    trip = _on_page(STATE_CLASS, _trip)
    assert (trip.unsettled, trip.unchecked) == (None, None)


@pytest.mark.browser
def test_a_page_that_does_not_come_back_is_named() -> None:
    trip = _on_page(STUCK, _trip)
    assert trip.unsettled == "div.spacer, added"
    assert trip.waited_ms >= LAYOUT_SETTLE_MS
    assert unsettled_message(trip, "at its printed width", "to fit its frames") == (
        "WebShot laid the page out at its printed width, 779 px, to fit its "
        "frames, and put the window back. The page changed its document then and "
        "had not changed it back 2 s later (the first change: div.spacer, added), "
        "so the PDF and the bundle show the page as the narrow window left it."
    )


@pytest.mark.browser
def test_text_changed_in_place_is_a_change() -> None:
    trip = _on_page(RENAMED, _trip)
    assert trip.unsettled == (
        'text in p.byline from "By the quay desk" to "By the harbor wall"'
    )


#: A search box's suggestion list, hidden at every width, that the page
#: resizes through its inline style at each one and never puts back
#: (docs/09 P157-3). `__NARROW__` is what the narrow width does to it.
HIDDEN_LIST = """<!doctype html><p>Low water.</p>
<table class="suggest" style="width: 323px; display: none;">
<tr><td id="cell">first suggestion</td><td id="blank"></td></tr></table>
<div hidden><span id="item" style="width: 10px">menu item</span></div><script>
  document.getElementById('blank').append(document.createTextNode(''));
  addEventListener('resize', () => {
    if (innerWidth >= 1000) return;
    const list = document.querySelector('.suggest');
    const cell = document.getElementById('cell');
    __NARROW__;
  });
</script>"""


@pytest.mark.parametrize(
    "narrow",
    [
        "list.setAttribute('style', 'width: 2px; display: none;')",
        "cell.firstChild.data = 'second suggestion'",
        # Hidden by an ancestor rather than by its own style.
        "document.getElementById('item').setAttribute('style', 'width: 20px')",
    ],
)
@pytest.mark.browser
def test_what_a_box_less_element_says_of_itself_is_no_change(narrow: str) -> None:
    trip = _on_page(HIDDEN_LIST.replace("__NARROW__", narrow), _trip)
    assert (trip.unsettled, trip.unchecked, trip.waited_ms) == (None, None, 0)


@pytest.mark.parametrize(
    ("narrow", "named"),
    [
        # It gains a box: hidden before is not hidden after.
        (
            "list.setAttribute('style', 'width: 2px;')",
            'table.suggest\'s style from "width: 323px; display: none;" to '
            '"width: 2px;"',
        ),
        # A class, which a style sheet can read to draw a sibling.
        ("list.className = 'suggest open'", "table.suggest.open's class"),
        # An empty element filled, which `:empty` can see.
        (
            "document.getElementById('blank').firstChild.data = 'filled'",
            'text in td#blank from "" to "filled"',
        ),
        # Shown before, hidden after.
        (
            "document.querySelector('p').setAttribute('style', 'display: none')",
            'p\'s style from none to "display: none"',
        ),
    ],
)
@pytest.mark.browser
def test_a_box_less_element_that_can_still_draw_is_a_change(
    narrow: str, named: str
) -> None:
    trip = _on_page(HIDDEN_LIST.replace("__NARROW__", narrow), _trip)
    assert trip.unsettled is not None and trip.unsettled.startswith(named), (
        trip.unsettled
    )


@pytest.mark.browser
def test_a_byline_replaced_by_one_of_another_class_is_a_change() -> None:
    """Looking the same is the replacement's tags, classes, styles and text,
    not its id."""
    other = """<!doctype html><p class="byline" id="b0">By the quay desk</p><script>
      addEventListener('resize', () => {
        const fresh = document.createElement('p');
        fresh.id = 'b' + Date.now();
        fresh.className = innerWidth < 1000 ? 'byline byline-compact' : 'byline';
        fresh.textContent = 'By the quay desk';
        document.querySelector('.byline').replaceWith(fresh);
      });
    </script>"""
    put_back = _on_page(other, _trip)
    assert put_back.unsettled is None
    # Replaced at the narrow width only. A page sent a resize event at its own
    # width before the round trip starts, as a loaded machine's sometimes is,
    # would otherwise have replaced the byline before WebShot looked.
    kept = other.replace(
        "addEventListener('resize', () => {",
        "addEventListener('resize', () => {\n        if (innerWidth >= 1000) return;",
    )
    assert kept != other
    trip = _on_page(kept, _trip)
    assert trip.unsettled == "p#b0.byline, taken away"


@pytest.mark.browser
def test_the_rebuilding_page_is_measured_whatever_lands_while_narrow(
    tmp_path: Path, frames_while_narrow: None
) -> None:
    """P135-1's page in clean mode, which failed in CI once: the render printed
    the narrow byline, the covered-text check's print the wide one, and the
    check said it could not measure."""
    pdf = tmp_path / "capture.pdf"
    assert (
        main([str(REBUILD), "--output", str(pdf), "--no-ocr", "--mode", "clean"]) == 0
    )
    manifest = json.loads((tmp_path / "capture.ai" / "manifest.json").read_text())
    text = " ".join(
        " ".join(
            page.extract_text() or "" for page in PdfReader(str(pdf)).pages
        ).split()
    )
    [hidden] = manifest["warnings"]
    assert hidden.startswith(
        "Clean mode hid a fixed box that printed over the page's text"
    )
    assert f"{WIDE} High water at the north quay" in text
    assert "filed from the harbor wall" not in text
