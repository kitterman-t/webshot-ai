"""Find text the PDF loses at the page edge or in a scrolling box, and say so.

Chromium lays a page out at the width of the paper it prints on, and whatever
a print stylesheet places past that width is clipped: gone from the render and
from the text layer alike. The bundle is read from the DOM and keeps every
word. So a capture can publish a PDF that says less than the bundle beside it,
and before this check nothing in the manifest or the exit code said so. A
university's Bootstrap print stylesheet did exactly that to a quarter of a
page's words.

A box that scrolls on screen loses text the same way. A wide table in an
`overflow-x: auto` wrapper prints its first ten columns of thirty, and a log in
a `max-height` box prints three rows of thirty. The PDF cannot be scrolled, and
the bundle has every cell and row (docs/09 P16-8). That is reported separately,
because the fix is different: the box has to wrap or grow, not the page.

This module measures it *after* the render and reports it as a warning. Two
decisions in that are deliberate:

- *It warns and, but for one shape, does not correct.* The layouts that clip
  are not one property on one element. A pushed column, a pulled sidebar
  beside it, a centred container that moves right as the page widens: a
  generic neutraliser has to guess which of these to undo, and a wrong guess
  (a pull left in place after its push was undone) stacks two columns on each
  other. `--css` is the remedy, written by someone who can see the page
  (docs/09 P16-4). The one shape corrected, in clean mode and before the
  bundle, is a box that is itself wider than the page: a flex column that a
  wide table holds open past the edge, as a code host's README was (P123-3).
  Capping its width at its container's moves nothing sideways, so it cannot
  stack two columns, and it is kept only where the page then cuts fewer lines
  at the edge. Text laid over text is no longer beyond every check either:
  `overprint.py` reads the printed page for it (P123-4).
- *It asks Chromium for the width rather than computing it.* The paper size,
  margins and scale give a first answer, and it is wrong in two common cases:
  a page's own `@page` margin changes the width it is laid out at even when
  `--prefer-css-page-size` is off, and a page wider than the paper is laid out
  again up to half as wide once more, then scaled down to fit. (With the
  header and footer on, WebShot gives the margins back to `--margin`, but not
  under `--no-header-footer` nor against a margin the page marks
  `!important`: docs/09 P115.) So one page of the capture is printed a
  second time with a probe that writes its own width into the text layer, and
  that number is the edge (docs/09 P16-4).

Running after the render is what keeps the check from changing what it checks:
the probe prints the page again and the measurement resizes the viewport, and
neither can reach a PDF that has already been written.
"""

from __future__ import annotations

import io
import logging
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Frame
from playwright.async_api import Page as AsyncPage
from pypdf import PdfReader
from pypdf.errors import PyPdfError

from ..capture.headings import holds, words
from ..config import CaptureOptions
from .columns import COLUMN_TEXT_CHARACTERS, COLUMNS_SCRIPT, ColumnBlock, column_blocks
from .flow import Flow, measure_flow, reflow
from .long_tables import printable_height_px, printable_width_px
from .pdf import print_geometry
from .round_trip import RoundTrip, at_width, unsettled_message

LOGGER = logging.getLogger("webshot")

#: How far past an edge, in CSS pixels, a line must reach before it counts as
#: cut. A line set flush to the edge measures a fraction past it, and a finding
#: that fires on rounding would record a loss the render does not have.
EDGE_SLACK_PX = 1.0

PROBE_ID = "webshot-print-width-probe"
PROBE_MARK = "WEBSHOTPRINTWIDTH"
PROBE_RE = re.compile(rf"{PROBE_MARK}\s*(\d+)\s*{PROBE_MARK}")

#: A fixed element spans the page area in print, and `100cqw / 1px` is that
#: span as a number a counter can print. Everything is `!important` and set
#: through the CSSOM or an adopted sheet: a page's print CSS must not be able to
#: hide or resize the probe, and a `style-src` policy blocks a style attribute
#: or a `<style>` element but not these. Returns false if a probe could not be
#: installed, which the caller reports as a check that did not run.
INSTALL_PROBE_SCRIPT = r"""([id, mark]) => {
    if (!document.documentElement || !window.CSSStyleSheet || !document.adoptedStyleSheets) return false;
    const probe = document.createElement('div');
    probe.id = id;
    for (const [name, value] of [
        ['display', 'block'], ['position', 'fixed'], ['left', '0'], ['right', '0'],
        ['top', '0'], ['width', 'auto'], ['height', 'auto'], ['margin', '0'],
        ['padding', '0'], ['border', '0'], ['transform', 'none'],
        ['visibility', 'visible'], ['container-type', 'inline-size'],
    ]) probe.style.setProperty(name, value, 'important');
    const sheet = new CSSStyleSheet();
    sheet.replaceSync(`#${id}::before {
        display: inline !important; visibility: visible !important;
        counter-reset: webshot-width calc(100cqw / 1px) !important;
        content: "${mark}" counter(webshot-width) "${mark}" !important;
        color: #000 !important; font: 8px/1 monospace !important;
        letter-spacing: 0 !important; word-spacing: 0 !important;
    }`);
    document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
    document.documentElement.appendChild(probe);
    window.__webshotPrintWidthSheet = sheet;
    return true;
}"""

REMOVE_PROBE_SCRIPT = r"""(id) => {
    document.getElementById(id)?.remove();
    const sheet = window.__webshotPrintWidthSheet;
    if (sheet) {
        document.adoptedStyleSheets = document.adoptedStyleSheets.filter(s => s !== sheet);
        delete window.__webshotPrintWidthSheet;
    }
}"""

#: Two tallies from one pass over the text, each counted once per element, with
#: a selector for the box to fix around the first of them.
#:
#: *Hidden by design.* A line wholly outside the box of an `overflow: hidden` or
#: `clip` ancestor — a carousel's other slides, a collapsed panel — is hidden
#: on screen as well, and counts in neither tally. Wholly, because a line that
#: only crosses such a box is the layout running over it, not the box choosing
#: what to show (docs/09 P16-8).
#:
#: The page is given as bounds in the document's own coordinates: the edges
#: that cut (`null` where nothing does) and the span that is visible. On the
#: page itself they are [0, width] and [0, width]. In a frame they are the
#: printed page's edges moved into the frame's coordinates, and an edge cuts
#: only where it falls inside the frame's own box (docs/09 P16-19).
#:
#: *Page edge.* A line that *crosses* the left or right edge of the page is cut
#: mid-line, and counts. A line wholly past an edge counts
#: only when it belongs to something the page shows — an ancestor that crosses
#: the edge — and no container of its own clips it first. Without that a closed
#: off-canvas menu is a finding. It is layout the page intends at any width.
#:
#: *Scrolling box.* A line past the visible area of an `overflow: auto` or
#: `scroll` box that actually overflows — a wide table's right-hand columns, a
#: log's later rows — is something a reader reaches by scrolling and a PDF
#: cannot. It counts on either axis, and is not also counted at the page edge:
#: the box hid it first.
CLIPPED_TEXT_SCRIPT = r"""([cutLeft, cutRight, viewLeft, viewRight, slack]) => {
    const scrollX = window.scrollX;
    const lo = cutLeft ?? -Infinity;
    const hi = cutRight ?? Infinity;
    const body = document.body || document.documentElement;
    const top = node => node === document.body || node === document.documentElement;
    // The composed tree: a slotted node is laid out where its slot is.
    const up = node => node.assignedSlot || node.parentElement
        || (node.parentNode instanceof ShadowRoot ? node.parentNode.host : null);
    const boxes = new Map();
    const box = element => {
        let found = boxes.get(element);
        if (!found) {
            const rect = element.getBoundingClientRect();
            found = {left: rect.left + scrollX, right: rect.right + scrollX,
                     width: rect.width, clips: getComputedStyle(element).overflowX !== 'visible'};
            boxes.set(element, found);
        }
        return found;
    };
    const crosses = b => b.width > 0 && (
        (b.left < hi - slack && b.right > hi + slack) || (b.left < lo - slack && b.right > lo + slack));
    const past = b => b.right > hi + slack || b.left < lo - slack;
    const attached = (start, rightSide) => {
        let crossing = false;
        for (let node = start; node && !top(node); node = up(node)) {
            const b = box(node);
            if (crosses(b)) crossing = true;
            const inside = rightSide ? b.right <= hi + slack : b.left >= lo - slack;
            if (b.clips && b.width > 0 && inside) return false;
        }
        return crossing;
    };
    // How an element clips each axis: `hide` if it hides overflow from the
    // screen too, `scroll` if it overflows and a reader can scroll to the rest,
    // or null. With its padding box, in viewport coordinates like the line
    // rectangles it is compared with. A scrolling box parked off the page
    // (`left: -9999px`) is hidden from the screen whole, so what it holds is
    // hidden by design, like `overflow: hidden` (docs/09 P16-15).
    const clippers = new Map();
    const clipper = element => {
        if (clippers.has(element)) return clippers.get(element);
        const style = getComputedStyle(element);
        const rect = element.getBoundingClientRect();
        const onPage = rect.right + scrollX > viewLeft + slack && rect.left + scrollX < viewRight - slack
            && rect.bottom + window.scrollY > slack;
        const kind = (value, overflowing) =>
            value === 'hidden' || value === 'clip' ? 'hide'
            : (value === 'auto' || value === 'scroll') && overflowing ? (onPage ? 'scroll' : 'hide') : null;
        const x = kind(style.overflowX, element.scrollWidth > element.clientWidth + 1);
        const y = kind(style.overflowY, element.scrollHeight > element.clientHeight + 1);
        let found = null;
        if (x || y) {
            const left = rect.left + element.clientLeft;
            const upper = rect.top + element.clientTop;
            found = {element, x, y, left, right: left + element.clientWidth,
                     top: upper, bottom: upper + element.clientHeight};
        }
        clippers.set(element, found);
        return found;
    };
    // `hidden` when a box hides the line from the screen too, else the
    // innermost scrolling box it overflows, else null.
    const hiddenBy = (owner, rect) => {
        let scrolledIn = null;
        for (let node = owner; node && !top(node); node = up(node)) {
            const c = clipper(node);
            if (!c) continue;
            const outsideX = rect.right <= c.left + slack || rect.left >= c.right - slack;
            const outsideY = rect.bottom <= c.top + slack || rect.top >= c.bottom - slack;
            if ((c.x === 'hide' && outsideX) || (c.y === 'hide' && outsideY)) return 'hidden';
            if (scrolledIn) continue;
            const pastX = rect.right > c.right + slack || rect.left < c.left - slack;
            const pastY = rect.bottom > c.bottom + slack || rect.top < c.top - slack;
            if ((c.x === 'scroll' && pastX) || (c.y === 'scroll' && pastY)) scrolledIn = c;
        }
        return scrolledIn;
    };
    const range = document.createRange();
    const cut = [];
    const cutTexts = [];
    const scrolled = [];
    const cutOwners = new Set();
    const scrolledOwners = new Set();
    // Text a stylesheet draws with `content` is in no text node: a print
    // stylesheet's `a[href]::after { content: " (" attr(href) ")" }` prints
    // each link's address after it, and a long one runs past the edge
    // (docs/09 P123-10). An inline element's fragments hold its own text and
    // what its ::before and ::after draw, so a fragment past the edge that its
    // own text does not reach is drawn text the page cuts. A block's box is
    // its container's width whatever it draws, so only inline elements are
    // read; drawn text in a scrolling box is not.
    const drawn = (element, pseudo) => {
        const style = getComputedStyle(element, pseudo);
        if (style.display === 'none') return '';
        const strings = (style.content || '').match(/"(?:[^"\\]|\\[\s\S])*"/g) || [];
        return strings.map(quoted => quoted.slice(1, -1).replace(/\\([\s\S])/g, '$1')).join('');
    };
    const drawnCut = element => {
        if (cutOwners.has(element) || !past(box(element))) return;
        if (element.closest('[data-webshot-ocr-text="true"]')) return;
        const style = getComputedStyle(element);
        if (style.display !== 'inline' || style.visibility !== 'visible') return;
        const text = (drawn(element, '::before') + drawn(element, '::after')).trim();
        if (!text) return;
        range.selectNodeContents(element);
        let ownLeft = Infinity;
        let ownRight = -Infinity;
        for (const rect of range.getClientRects()) {
            if (rect.width <= 0 || rect.height <= 0) continue;
            ownLeft = Math.min(ownLeft, rect.left + scrollX);
            ownRight = Math.max(ownRight, rect.right + scrollX);
        }
        for (const rect of element.getClientRects()) {
            if (rect.width <= 0 || rect.height <= 0 || hiddenBy(element, rect)) continue;
            const line = {left: rect.left + scrollX, right: rect.right + scrollX, width: rect.width};
            if (!past(line)) continue;
            const rightSide = line.right > hi + slack;
            // Its own text reaches as far, and its text node is measured.
            if (rightSide ? ownRight > hi + slack : ownLeft < lo - slack) continue;
            if (!crosses(line) && !attached(element, rightSide)) continue;
            cutOwners.add(element);
            cut.push(element);
            cutTexts.push(text);
            return;
        }
    };
    const visit = root => {
        const walker = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT);
        for (let node = walker.nextNode(); node; node = walker.nextNode()) {
            if (node.nodeType === Node.ELEMENT_NODE) {
                if (node.shadowRoot) visit(node.shadowRoot);
                drawnCut(node);
                continue;
            }
            const owner = up(node);
            if (!owner || !node.data.trim()) continue;
            let edgeDone = cutOwners.has(owner);
            let scrollDone = scrolledOwners.has(owner);
            if (edgeDone && scrollDone) continue;
            // WebShot's own recognized-text layer, sized for search rather than
            // for the page.
            if (owner.closest('[data-webshot-ocr-text="true"]')) continue;
            let visible = null;
            range.selectNodeContents(node);
            for (const rect of range.getClientRects()) {
                if (rect.width <= 0 || rect.height <= 0) continue;
                const hider = hiddenBy(owner, rect);
                if (hider === 'hidden') continue;
                if (!hider) {
                    if (edgeDone) continue;
                    const line = {left: rect.left + scrollX, right: rect.right + scrollX, width: rect.width};
                    if (!past(line)) continue;
                    if (!crosses(line) && !attached(owner, line.right > hi + slack)) continue;
                } else if (scrollDone) continue;
                if (visible === null) visible = getComputedStyle(owner).visibility === 'visible';
                if (!visible) break;
                if (hider) { scrolledOwners.add(owner); scrolled.push(hider.element); scrollDone = true; }
                else { cutOwners.add(owner); cut.push(owner); cutTexts.push(node.data); edgeDone = true; }
                if (edgeDone && scrollDone) break;
            }
        }
    };
    visit(body);
    // Classes even beside an id: on a grid layout they name the rule to undo
    // (`col-sm-push-4`), which the id does not.
    const step = element => {
        const id = element.id ? `#${CSS.escape(element.id)}` : '';
        const classes = [...element.classList].slice(0, 3).map(name => `.${CSS.escape(name)}`);
        return element.localName + id + classes.join('');
    };
    const describe = element => {
        const parent = up(element);
        const selector = element.id || !parent || top(parent) ? step(element) : `${step(parent)} > ${step(element)}`;
        return selector.length > 160 ? `${selector.slice(0, 159)}…` : selector;
    };
    // The outermost box running off the page around an element.
    const outerOf = element => {
        let outer = element;
        let running = crosses(box(outer));
        for (let node = up(outer); node && !top(node); node = up(node)) {
            if (crosses(box(node))) { outer = node; running = true; }
            else if (running) break;
        }
        return outer;
    };
    // Each cut element's text node and where to look, for the caller to look
    // for in the PDF's text (docs/09 P123-7). The first 500 elements, and of
    // each the first 4,000 characters: a text cut short cannot be cleared.
    const cuts = cut.slice(0, 500).map((element, index) => ({
        text: cutTexts[index].slice(0, 4000),
        whole: cutTexts[index].length <= 4000,
        sample: describe(outerOf(element)),
    }));
    return {count: cut.length, sample: cut.length ? describe(outerOf(cut[0])) : null,
            cuts, scrolled: scrolled.length,
            scrolledSample: scrolled.length ? describe(scrolled[0]) : null};
}"""


@dataclass(frozen=True, slots=True)
class PrintClipping:
    """What the check found, or that it could not look (docs/09 P16-1, P16-8).

    `width` is `None` when the printed layout could not be measured. That is
    a check that did not run, and it is reported as one — never as a page with
    nothing cut.
    """

    #: The width Chromium laid the page out at, in CSS pixels.
    width: int | None
    #: Elements with at least one line of their own text cut off at the edge.
    elements: int = 0
    #: The outermost box running off the page around the first of them — the
    #: thing a `--css` fix has to reflow.
    sample: str | None = None
    #: Elements with text that a scrolling box shows only when scrolled.
    scrolled: int = 0
    #: The scrolling box around the first of them.
    scrolled_sample: str | None = None
    #: Frames from another origin whose release, checked against the print,
    #: did not hold, each with what went wrong (docs/09 P16-21).
    unheld: tuple[str, ...] = ()
    #: The elements cut at the edge, each with its text and where to look,
    #: for `lost_cuts`; and how many more were counted than described.
    cuts: tuple[Mapping[str, Any], ...] = ()
    beyond: int = 0
    #: The blocks of text the page prints in columns, read in the same
    #: layout (`render/columns.py`, docs/09 P135-5), and why they could not
    #: be read, when they could not.
    columns: tuple[ColumnBlock, ...] = ()
    columns_unread: str | None = None
    #: The lines squeezed beside floats and the tall inline boxes cut at each
    #: page's edge, read in the same layout (`render/flow.py`, docs/09 P156),
    #: and why they could not be read, when they could not: an empty `flow`
    #: then says nothing about the page.
    flow: Flow = field(default_factory=Flow)
    flow_unread: str | None = None


def _first_line(exc: Exception) -> str:
    text = str(exc).strip()
    return text.splitlines()[0] if text else type(exc).__name__


def clipping_warnings(clipping: PrintClipping) -> list[str]:
    """The manifest warnings for a measurement: one per kind of loss found."""
    if clipping.width is None:
        return [
            "WebShot could not measure the layout the page was printed at, so "
            "it did not check whether the PDF cuts text off at the page edge "
            "or inside a scrolling box."
        ]
    warnings = []
    if clipping.elements:
        warnings.append(
            f"Text runs off the printed page: {clipping.elements} element(s) "
            f"have lines past the page edge (in {clipping.sample}), and the PDF "
            "cuts them off, so its render and text layer hold less than the "
            "page does. A --css stylesheet that reflows that layout for print "
            "keeps them on the page."
        )
    if clipping.scrolled:
        warnings.append(
            f"Text is hidden in a scrolling box: {clipping.scrolled} element(s) "
            f"have text that {clipping.scrolled_sample} shows only when "
            "scrolled, and a PDF cannot scroll, so its render and text layer "
            "hold less than the page does. A --css stylesheet that lets that "
            "box wrap or grow for print keeps the text on the page."
        )
    for failure in clipping.unheld:
        warnings.append(
            f"WebShot released scrolling boxes inside {failure}, and checking the "
            "print showed the release did not hold. The frame is from another "
            "origin, so --css cannot reach it."
        )
    return warnings


async def printed_width(page: AsyncPage, options: CaptureOptions) -> int | None:
    """The width, in CSS pixels, that Chromium lays this page out at to print it.

    One page is printed with a probe that writes its own width into the text
    layer. Only the first page, because the width is the document's, and
    untagged, because nothing reads this file but the line below.
    """
    try:
        if not await page.evaluate(INSTALL_PROBE_SCRIPT, [PROBE_ID, PROBE_MARK]):
            return None
        try:
            pdf = await page.pdf(
                **print_geometry(options),
                page_ranges="1",
                tagged=False,
                outline=False,
            )
        finally:
            await page.evaluate(REMOVE_PROBE_SCRIPT, PROBE_ID)
        text = PdfReader(io.BytesIO(pdf)).pages[0].extract_text()
    except (PlaywrightError, PyPdfError, IndexError) as exc:
        LOGGER.debug("The print-width probe failed: %s", exc)
        return None
    match = PROBE_RE.search(text)
    # A counter that could not be set prints 0, so zero is no answer either.
    if not match or int(match.group(1)) <= 0:
        return None
    return int(match.group(1))


#: The attribute a box wider than the page carries once `release_wide_boxes`
#: has capped it, for the print CSS's rule (`capture/prepare.RELEASE_PRINT_CSS`).
REFLOWED_ATTRIBUTE = "data-webshot-reflowed"

#: Mark every box wider than the printed page that a cap on its width can
#: narrow, and answer how many. Left alone: a replaced element, which the print
#: CSS already caps; a table, a row or a cell, whose width is its columns'; a
#: `pre` or a code block, whose lines do not wrap; a form control; a box that
#: clips or scrolls its own overflow, on either axis, since capping it would
#: hide its text inside it, where no count of lines at the page edge can see
#: the loss (a scroller is `release_wide_tables`' and the scrolling-box
#: tally's to answer for); a box whose `position` takes it out of the flow,
#: whose width decides nothing beside it; and a box with no text in it. So is a
#: box wholly outside one that clips it, which the page keeps out of sight by
#: design (a carousel's other slides).
MARK_WIDE_BOXES_SCRIPT = r"""([edge, slack, attribute]) => {
    const skip = new Set(['html', 'body', 'table', 'thead', 'tbody', 'tfoot', 'tr', 'td', 'th',
        'caption', 'colgroup', 'col', 'pre', 'code', 'textarea', 'input', 'select', 'button',
        'img', 'svg', 'video', 'canvas', 'iframe', 'embed', 'object', 'picture', 'math']);
    let marked = 0;
    for (const element of document.body ? document.body.querySelectorAll('*') : []) {
        if (skip.has(element.localName)) continue;
        if (element.closest('[data-webshot-hidden="true"], [data-webshot-ocr-text="true"], svg, math')) continue;
        const rect = element.getBoundingClientRect();
        if (rect.width <= edge + slack) continue;
        const style = getComputedStyle(element);
        if (style.position === 'absolute' || style.position === 'fixed') continue;
        if (style.overflowX !== 'visible' || style.overflowY !== 'visible') continue;
        if (!/\S/.test(element.textContent || '')) continue;
        let hidden = false;
        for (let node = element.parentElement; node && node !== document.documentElement; node = node.parentElement) {
            const clip = getComputedStyle(node).overflowX;
            if (clip !== 'hidden' && clip !== 'clip') continue;
            const box = node.getBoundingClientRect();
            if (rect.right <= box.left + slack || rect.left >= box.right - slack) { hidden = true; break; }
        }
        if (hidden) continue;
        element.setAttribute(attribute, 'true');
        marked += 1;
    }
    return marked;
}"""

UNMARK_WIDE_BOXES_SCRIPT = r"""(attribute) => {
    for (const element of document.querySelectorAll(`[${attribute}]`)) element.removeAttribute(attribute);
}"""

#: The first box `MARK_WIDE_BOXES_SCRIPT` marked whose content still runs past
#: its own right edge once capped, or null. Content wider than its capped box
#: is drawn over whatever is beside the box, which trades a line cut at the
#: page edge for a line printed over another.
OVERFLOWING_WIDE_BOX_SCRIPT = r"""([attribute, slack]) => {
    for (const element of document.querySelectorAll(`[${attribute}]`)) {
        if (element.scrollWidth > element.clientWidth + slack) {
            const classes = [...element.classList].slice(0, 3).map(name => `.${CSS.escape(name)}`);
            return element.localName + (element.id ? `#${CSS.escape(element.id)}` : '') + classes.join('');
        }
    }
    return null;
}"""


@dataclass(frozen=True, slots=True)
class WideBoxes:
    """What `release_wide_boxes` did."""

    #: Boxes capped at their container's width.
    released: int = 0
    #: The printed width it read with a probe print, when it printed one.
    width: int | None = None
    #: A warning for each round trip to a narrower width that the page did
    #: not put itself back from (`round_trip.unsettled_message`, docs/09 P145).
    unsettled: tuple[str, ...] = ()
    #: The blocks cleared below floats and the tall inline boxes let break,
    #: in the same layout at the paper's width (`flow.reflow`, P156).
    reflowed: Flow = field(default_factory=Flow)


async def release_wide_boxes(page: AsyncPage, options: CaptureOptions) -> WideBoxes:
    """Cap each box wider than the printed page at its container's width, where
    that keeps more text on the page, and count the boxes capped (docs/09 P123-3).

    A code host's README sat in a flex column whose minimum width was its
    widest table's, 1,078 px in a 780 px page: lines were cut at the edge and
    the last two sections were lost, and `--mode faithful`, `--media screen`
    and `--scale 0.7` were no better. The print CSS's rule for the mark caps
    the box at its container and lets it shrink below its content's widest
    line; the table inside it then scrolls, which `release_wide_tables`, run
    after this, can let wrap.

    The page is first laid out at the paper's nominal width
    (`long_tables.printable_width_px`), which needs no print, and a page that
    cuts no line there is left alone. Only one that does pays for the probe
    print that reads the width the page really prints at (`printed_width`),
    and is tried there: a print before the render runs the page's own print
    handlers, and a page whose banner leaves after its first print is a
    fixture (P97-4). The marks are kept only if the page then cuts fewer lines
    at the edge than before, counted as the clipping check counts them, and
    no capped box's content still runs past its own edge, which would print
    it over what is beside the box; otherwise they are taken off, so a page
    this cannot help prints as it would have. The viewport is put back
    afterwards, because the bundle is extracted from this page next, and a
    page that rebuilt part of itself for the narrow window is given time to
    put it back (`round_trip.at_width`, docs/09 P145).

    The layout at the paper's width also serves `flow.reflow`, first, which
    clears a block squeezed beside floats and lets a tall inline box break
    between pages (P156-2, P156-3): a round trip of its own would cost another
    resize, and another chance of a page that does not put itself back.
    """
    viewport = page.viewport_size
    if viewport is None:
        return WideBoxes()
    nominal = printable_width_px(options)
    async with at_width(page, nominal) as gate_trip:
        reflowed = await reflow(gate_trip, printable_height_px(options))
        gate = await gate_trip.evaluate(
            CLIPPED_TEXT_SCRIPT, [0, nominal, 0, nominal, EDGE_SLACK_PX]
        )
    unsettled = _unsettled(
        gate_trip, "at the paper's width", "to find lines cut at its edge"
    )
    if not gate["count"]:
        return WideBoxes(unsettled=unsettled, reflowed=reflowed)
    width = await printed_width(page, options)
    if width is None:
        return WideBoxes(unsettled=unsettled, reflowed=reflowed)
    async with at_width(page, width) as trip:
        found = await _cap_wide_boxes(trip, width)
    return WideBoxes(
        released=found.released,
        width=width,
        unsettled=unsettled
        + _unsettled(trip, "at its printed width", "to cap boxes wider than the page"),
        reflowed=reflowed,
    )


async def _cap_wide_boxes(trip: RoundTrip, width: int) -> WideBoxes:
    """Mark the wide boxes with the window at `width`, and keep the marks if they help."""
    before = await trip.evaluate(
        CLIPPED_TEXT_SCRIPT, [0, width, 0, width, EDGE_SLACK_PX]
    )
    if not before["count"]:
        return WideBoxes(width=width)
    marked = int(
        await trip.evaluate(
            MARK_WIDE_BOXES_SCRIPT, [width, EDGE_SLACK_PX, REFLOWED_ATTRIBUTE]
        )
    )
    if not marked:
        return WideBoxes(width=width)
    after = await trip.evaluate(
        CLIPPED_TEXT_SCRIPT, [0, width, 0, width, EDGE_SLACK_PX]
    )
    spilled = await trip.evaluate(
        OVERFLOWING_WIDE_BOX_SCRIPT, [REFLOWED_ATTRIBUTE, EDGE_SLACK_PX]
    )
    if int(after["count"]) < int(before["count"]) and spilled is None:
        return WideBoxes(released=marked, width=width)
    LOGGER.debug(
        "Capping %d wide box(es) was undone: %d line(s) cut before, %d after%s.",
        marked,
        before["count"],
        after["count"],
        f", and {spilled} still overflows" if spilled else "",
    )
    await trip.evaluate(UNMARK_WIDE_BOXES_SCRIPT, REFLOWED_ATTRIBUTE)
    return WideBoxes(width=width)


def _unsettled(trip: RoundTrip, laid_out: str, why: str) -> tuple[str, ...]:
    message = unsettled_message(trip, laid_out, why)
    return (message,) if message else ()


#: The fewest characters, spaces left out, a cut element's text must have for
#: finding it in the PDF's text to clear it. A shorter one, a "Yes" in a
#: table cell, may be found elsewhere on the page while its own copy is cut,
#: so it is counted as lost (docs/09 P123-7).
VERIFY_MIN_CHARS = 16


def _squash(text: str) -> str:
    return re.sub(r"\s+", "", text).casefold()


def lost_cuts(
    cuts: Sequence[Mapping[str, Any]], printed: Sequence[str] | None
) -> list[Mapping[str, Any]]:
    """The cut elements whose text the PDF's text layer lacks (docs/09 P123-7).

    The edge count is taken from the page laid out at the printed width, which
    is the print's layout but not the print: a page's media queries see the
    paper's width in the print and the window's here, and text a page draws
    where no one sees it is laid out all the same. A page that cut one URL at
    the margin was reported with ten elements cut, and the PDF's text held
    the other nine whole. So an element is cleared when its text, all of it,
    is in `printed`: as characters with the spaces taken out, which a line
    broken differently does not change, or as words in order a running
    header's length apart, for text that runs across a page break. A text sent
    cut short, or too short to tell from a copy elsewhere
    (`VERIFY_MIN_CHARS`), is not cleared. Without `printed` nothing is.
    """
    if printed is None:
        return list(cuts)
    flat = _squash("\n".join(printed))
    printed_words = words("\n".join(printed))
    lost = []
    for cut in cuts:
        text = str(cut.get("text") or "")
        squashed = _squash(text)
        if (
            cut.get("whole")
            and len(squashed) >= VERIFY_MIN_CHARS
            and (squashed in flat or holds(printed_words, words(text)))
        ):
            continue
        lost.append(cut)
    return lost


async def find_clipped_text(
    page: AsyncPage,
    options: CaptureOptions,
    width: int | None = None,
    *,
    printed: Sequence[str] | None = None,
) -> PrintClipping:
    """Measure which elements the printed page cuts off, at its edge or in a scrolling box.

    The page is laid out at the printed width by narrowing the viewport, with
    the capture's media emulation still on, and put back afterwards: the journey
    walker goes on using this page. The one difference from the print itself is
    that media queries see the width the page is laid out at, where Chromium's
    print evaluates them at the paper's width before any `@page` margin or
    shrink-to-fit. The two agree unless a breakpoint lies between them.

    `width` is the printed width when the caller has already read it for the
    page as it is now; otherwise it is read here. `printed` is the PDF's text,
    page by page: given it, an element counts as cut at the edge only where
    the PDF lacks its text (`lost_cuts`, docs/09 P123-7).
    """
    viewport = page.viewport_size
    if viewport is None:
        # A context without a fixed viewport cannot be narrowed and restored.
        unsized = "the window has no fixed size to lay the page out in"
        return PrintClipping(width=None, columns_unread=unsized, flow_unread=unsized)
    if width is None:
        width = await printed_width(page, options)
    if width is None:
        unknown = "the width the page prints at could not be read"
        return PrintClipping(width=None, columns_unread=unknown, flow_unread=unknown)
    found: Mapping[str, Any] | None = None
    framed = PrintClipping(width=width)
    columns: tuple[ColumnBlock, ...] = ()
    columns_unread: str | None = None
    flow = Flow()
    flow_unread: str | None = None
    try:
        await page.set_viewport_size({"width": width, "height": viewport["height"]})
        try:
            found = await page.evaluate(
                CLIPPED_TEXT_SCRIPT, [0, width, 0, width, EDGE_SLACK_PX]
            )
            framed = await _measure_frames(page, width)
        except PlaywrightError as exc:
            LOGGER.debug("Measuring the printed layout failed: %s", exc)
            found = None
        # In the same layout, so it costs no resize of its own, and in a try
        # of its own: its failure is not the clipping check's, nor the
        # clipping check's its own, and each is said as what it is (P135-5).
        try:
            columns = column_blocks(
                await page.evaluate(COLUMNS_SCRIPT, COLUMN_TEXT_CHARACTERS)
            )
        except PlaywrightError as exc:
            columns_unread = f"the script that reads them failed: {_first_line(exc)}"
        # So are the lines squeezed beside floats and the inline boxes taller
        # than a page (P156-2, P156-3), against a page as tall as the paper's
        # in this layout's pixels: a page laid out wider than the paper and
        # scaled down to fit is taller in them by the same ratio.
        try:
            flow = await measure_flow(
                page.evaluate,
                printable_height_px(options) * width / printable_width_px(options),
            )
        except PlaywrightError as exc:
            flow_unread = f"the script that reads them failed: {_first_line(exc)}"
    except PlaywrightError as exc:
        LOGGER.debug("Laying the page out at its printed width failed: %s", exc)
        found = None
        columns_unread = flow_unread = (
            f"the page could not be laid out at its printed width: {_first_line(exc)}"
        )
    finally:
        await page.set_viewport_size(viewport)
    if found is None:
        return PrintClipping(
            width=None,
            columns=columns,
            columns_unread=columns_unread,
            flow=flow,
            flow_unread=flow_unread,
        )
    cuts = [*found["cuts"], *framed.cuts]
    # An element past the 500 the script describes is counted, uncleared.
    beyond = int(found["count"]) - len(found["cuts"]) + framed.beyond
    lost = lost_cuts(cuts, printed)
    if len(lost) < len(cuts):
        LOGGER.debug(
            "%d of %d element(s) with lines past the page edge have all their "
            "text in the PDF, and are not counted as cut.",
            len(cuts) - len(lost),
            len(cuts),
        )
    return PrintClipping(
        width=width,
        elements=len(lost) + beyond,
        sample=str(lost[0]["sample"])
        if lost
        else (found["sample"] if beyond else None),
        scrolled=int(found["scrolled"]) + framed.scrolled,
        scrolled_sample=found["scrolledSample"] or framed.scrolled_sample,
        unheld=framed.unheld,
        columns=columns,
        columns_unread=columns_unread,
        flow=flow,
        flow_unread=flow_unread,
    )


#: The frame element as a selector, or null when the frame does not print: it
#: sits inside what the capture removes, or has no box at all.
FRAME_ELEMENT_SCRIPT = r"""element => {
    if (element.closest('[data-webshot-hidden="true"]') || !element.getClientRects().length) return null;
    const id = element.id ? `#${CSS.escape(element.id)}` : '';
    const classes = [...element.classList].slice(0, 3).map(name => `.${CSS.escape(name)}`).join('');
    const title = element.getAttribute('title');
    const named = !id && !classes && title ? `[title=${JSON.stringify(title.slice(0, 60))}]` : '';
    return element.localName + id + classes + named;
}"""


#: How many boxes the release marked in this frame now run past the frame's own
#: bottom edge, or null when this is not a frame from another origin that was
#: released. `release_clamped_text` runs the same test to decide; this runs it
#: again on the layout that printed, to confirm (docs/09 P16-21).
RELEASED_BOXES_PAST_FRAME_SCRIPT = """() => {
    const root = document.documentElement;
    if (!root.hasAttribute('data-webshot-frame-released')) return null;
    const limit = scrollY + root.clientHeight + 1;
    return [...document.querySelectorAll('[data-webshot-clamped]')]
        .filter(element => element.getBoundingClientRect().bottom + scrollY > limit).length;
}"""


#: An invisible reCAPTCHA's badge, by the address of Google's anchor frame
#: (`size=invisible`). Its script places the badge mostly past the window's
#: right edge on purpose, to slide it in on hover, so its words always run
#: past the printed page: they are the bot check's notice ("protected by
#: reCAPTCHA", "Privacy - Terms"), not the page's. Inside a blog's comment
#: form it was the one "text runs off the printed page" warning of a capture
#: that lost nothing (docs/09 P146-2). Only the invisible badge: the "I'm not
#: a robot" box is placed in the page, and a cut there is a cut.
INVISIBLE_RECAPTCHA = re.compile(
    r"^https://(?:www\.)?(?:google\.com|recaptcha\.net)/recaptcha/"
    r"(?:api2|enterprise)/anchor\?(?:[^#]*&)?size=invisible(?:[&#]|$)"
)


#: How far the frame's content box starts inside its element's border box: the
#: border and the padding, which `bounding_box` does not include.
FRAME_OFFSET_SCRIPT = """element => {
    const style = getComputedStyle(element);
    return element.clientLeft + parseFloat(style.paddingLeft || '0');
}"""


async def _measure_frames(page: AsyncPage, width: int) -> PrintClipping:
    """Both tallies inside the page's frames, as one `PrintClipping` to add in.

    Every frame that prints is measured, those from another origin included:
    measuring is read-only, and the release cannot touch those frames, so this
    is the only place their loss can show (docs/09 P16-18). A frame that cuts
    off its own document is the frame-fitting work's to report (P16-16), so
    each frame is measured against the printed page's edges only where they
    fall inside its own box, and past its own box nothing counts (P16-19).
    """
    elements = scrolled = beyond = 0
    cuts: list[Mapping[str, Any]] = []
    sample: str | None = None
    scrolled_sample: str | None = None
    unheld: list[str] = []
    page_scroll = float(await page.evaluate("() => scrollX"))
    for frame in page.frames[1:]:
        if INVISIBLE_RECAPTCHA.match(frame.url):
            continue
        placed = await printed_frame(frame)
        if placed is None:
            continue
        label, left_on_page = placed
        try:
            view = await frame.evaluate(
                "() => ({x: scrollX, width: document.documentElement.clientWidth})"
            )
            # The printed page's edges, in this frame's document coordinates.
            offset = left_on_page + page_scroll
            page_left = -offset + view["x"]
            page_right = width - offset + view["x"]
            frame_left, frame_right = view["x"], view["x"] + view["width"]
            visible = [max(page_left, frame_left), min(page_right, frame_right)]
            if visible[1] <= visible[0]:
                continue
            cut_left = page_left if page_left > frame_left + EDGE_SLACK_PX else None
            cut_right = page_right if page_right < frame_right - EDGE_SLACK_PX else None
            found = await frame.evaluate(
                CLIPPED_TEXT_SCRIPT, [cut_left, cut_right, *visible, EDGE_SLACK_PX]
            )
        except PlaywrightError as exc:
            # Detached between being listed and being measured: not printed.
            LOGGER.debug("A frame could not be measured: %s", exc)
            continue
        elements += int(found["count"])
        beyond += int(found["count"]) - len(found["cuts"])
        cuts.extend(
            {**cut, "sample": f"{cut['sample']} in {label}"} for cut in found["cuts"]
        )
        scrolled += int(found["scrolled"])
        # A frame from another origin that `release_clamped_text` chose to
        # release is checked here against the layout that printed: its released
        # boxes must sit inside the frame's own box, and no scrolling box there
        # may still hide text (docs/09 P16-21).
        try:
            past = await frame.evaluate(RELEASED_BOXES_PAST_FRAME_SCRIPT)
        except PlaywrightError:
            past = None
        if past is not None:
            reasons = []
            if past:
                reasons.append(
                    f"{past} released box(es) run past the frame's own bottom edge"
                )
            if found["scrolled"]:
                reasons.append(
                    f"{found['scrolled']} element(s) still hide text in a scrolling box"
                )
            if reasons:
                unheld.append(f"{label} ({'; '.join(reasons)})")
        if sample is None and found["sample"]:
            sample = f"{found['sample']} in {label}"
        if scrolled_sample is None and found["scrolledSample"]:
            scrolled_sample = f"{found['scrolledSample']} in {label}"
    return PrintClipping(
        width=width,
        elements=elements,
        sample=sample,
        scrolled=scrolled,
        scrolled_sample=scrolled_sample,
        unheld=tuple(unheld),
        cuts=tuple(cuts),
        beyond=beyond,
    )


async def printed_frame(frame: Frame) -> tuple[str, float] | None:
    """The frame's label and its content box's left edge on the page.

    `None` if it, or a frame above it, does not print: inside what the capture
    removes, or without a box.
    """
    label: str | None = None
    left: float | None = None
    node = frame
    try:
        while node.parent_frame is not None:
            handle = await node.frame_element()
            try:
                step = await handle.evaluate(FRAME_ELEMENT_SCRIPT)
                if step is not None and left is None:
                    box = await handle.bounding_box()
                    if box is None:
                        return None
                    left = box["x"] + float(await handle.evaluate(FRAME_OFFSET_SCRIPT))
            finally:
                await handle.dispose()
            if step is None:
                return None
            label = label or step
            node = node.parent_frame
    except PlaywrightError:
        return None
    if label is None or left is None:
        return None
    return label, left
