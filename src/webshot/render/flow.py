"""Find text the printed layout breaks apart beside a float or at a page break.

Two layouts printed a page's words in pieces, and nothing said so
(docs/09 P156-2, P156-3):

- *A line squeezed beside floats.* A citation widget a site wrote into its
  articles lays its controls out as floats in rows it never clears, so they
  hang below the widget's own box. The paragraph after it began in the strip
  the widget's padding left beside them, 15 px wide, and under
  `overflow-wrap: break-word` Chromium set a letter to a line there, three
  lines down, and the rest of the word below. The text layer read the word in
  four pieces, which a search for it does not find.
- *A line cut at a page break.* A site builder sets each section of a page in
  an `inline-block` tile. Chromium cannot break an inline box between pages,
  so a tile taller than a page is cut at the page's edge: a list item printed
  its top half at the foot of one page and its bottom half at the head of the
  next, and the text layer held it twice.

Clean mode corrects both before the bundle, in the layout at the paper's width
that `clipping.release_wide_boxes` already makes, so they cost no round trip of
their own (P145). A block whose lines are squeezed beside floats is cleared
below them (`clear: both`), and kept so only where that frees its lines. An
inline box taller than a page that fills its line is made the block it already
looks like (`display: flow-root`, or `flex`, `grid` or `table` for the inline
forms of those), which Chromium breaks between lines like any other block.

The clipping check measures both again in its layout at the printed width,
in either mode, and what remains is a warning that names the block and the
float, or the box (`flow_warnings`). Faithful mode prints what the page sets,
so there every one found is named.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from playwright.async_api import Error as PlaywrightError

from .round_trip import RoundTrip

LOGGER = logging.getLogger("webshot")

#: The narrowest a band of line beside floats may be, in ems of its text, and
#: still count as a line: about three letters. The squeezed band measured was
#: 15 px of 19 px text, 0.8 em; a float that leaves a quarter of the column
#: is a layout the page means.
SQUEEZED_LINE_EMS = 2.0

#: How many blocks or floats a message names.
NAMED = 3

#: The attribute a block carries once cleared below the floats beside it, and
#: the one an inline box taller than a page carries once let break, with the
#: display it is given: both read by `capture/prepare.RELEASE_PRINT_CSS`.
CLEARED_ATTRIBUTE = "data-webshot-cleared"
UNSLICED_ATTRIBUTE = "data-webshot-unsliced"

#: How an element is named in the messages.
_DESCRIBE = r"""
    const describe = element => {
        const id = element.id && !/^\d/.test(element.id) ? `#${CSS.escape(element.id)}` : '';
        const classes = [...element.classList].slice(0, 2).map(name => `.${CSS.escape(name)}`).join('');
        return element.localName + id + classes;
    };
    const skip = '[data-webshot-hidden="true"], [data-webshot-ocr-text="true"]';
"""

#: Each block whose lines the page lays out in a band narrower than `ems` of
#: their text beside floats, with the floats that bound the band, in document
#: order. Run with the window at the width the page prints at.
#:
#: A line box beside a float runs from the outer edge of the left floats
#: beside it to that of the right ones, inside its block's content box; the
#: band is measured there, at the middle of each line of each text node, with
#: the floats that are not the text's own ancestors (a float's text is laid
#: out inside it). A line counts when the band beside it is that narrow, the
#: line sits in it, and a float, not the block's own edge, bounds it: a narrow
#: table cell, or a menu's item floated beside the next, is the page's layout,
#: not a squeeze. Text inside what the
#: capture removes, or the recognized-text layer, does not print and is not
#: read.
#:
#: Given an attribute, each block found is marked with it, unless a float
#: that bounds its band is inside the block, where `clear` cannot reach it;
#: the page is measured again, and a block still squeezed is unmarked. Each
#: block answered says whether it was cleared.
SQUEEZED_LINES_SCRIPT = (
    r"""([ems, attribute]) => {"""
    + _DESCRIBE
    + r"""
    const measure = () => {
        const floats = [];
        for (const element of document.body ? document.body.querySelectorAll('*') : []) {
            const style = getComputedStyle(element);
            if (style.float === 'none' || element.closest(skip)) continue;
            const rect = element.getBoundingClientRect();
            if (rect.width <= 0 || rect.height <= 0) continue;
            const rtl = style.direction === 'rtl';
            const side = style.float === 'left' || style.float === (rtl ? 'inline-end' : 'inline-start')
                ? 'left' : 'right';
            const margin = name => parseFloat(style[name]) || 0;
            floats.push({element, side,
                left: rect.left - margin('marginLeft'), right: rect.right + margin('marginRight'),
                top: rect.top - margin('marginTop'), bottom: rect.bottom + margin('marginBottom')});
        }
        const found = new Map();
        if (!floats.length) return found;
        // Each text's block container, its content box and the floats that
        // reach into it, worked out once per element.
        const blocks = new Map();
        const blockOf = parent => {
            if (blocks.has(parent)) return blocks.get(parent);
            let block = null;
            for (let element = parent; element; element = element.parentElement) {
                const display = getComputedStyle(element).display;
                if (display !== 'inline' && display !== 'contents') { block = element; break; }
            }
            let held = null;
            if (block) {
                const box = block.getBoundingClientRect();
                const style = getComputedStyle(block);
                const left = box.left + block.clientLeft + (parseFloat(style.paddingLeft) || 0);
                const right = box.left + block.clientLeft + block.clientWidth
                    - (parseFloat(style.paddingRight) || 0);
                // A float that only touches the content box, a menu's next
                // item, narrows none of its lines.
                const near = floats.filter(f => f.element !== block && f.top < box.bottom
                    && f.bottom > box.top && f.left < right - 1 && f.right > left + 1);
                held = near.length ? {block, left, right, near} : null;
            }
            blocks.set(parent, held);
            return held;
        };
        const range = document.createRange();
        const glyph = document.createRange();
        const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT, {
            acceptNode: node => {
                if (node.nodeType === Node.TEXT_NODE) return NodeFilter.FILTER_ACCEPT;
                if (['script', 'style', 'noscript', 'template'].includes(node.localName)
                    || node.matches(skip)) return NodeFilter.FILTER_REJECT;
                return NodeFilter.FILTER_SKIP;
            },
        });
        for (let node = walker.nextNode(); node; node = walker.nextNode()) {
            if (!node.parentElement || !/[\p{L}\p{N}]/u.test(node.data)) continue;
            const held = blockOf(node.parentElement);
            if (!held) continue;
            const near = held.near.filter(f => !f.element.contains(node));
            if (!near.length) continue;
            const limit = ems * (parseFloat(getComputedStyle(node.parentElement).fontSize) || 16);
            // A block narrower than that by itself is the page's layout.
            if (held.right - held.left < limit) continue;
            range.selectNodeContents(node);
            for (const line of [...range.getClientRects()]) {
                if (line.width <= 0 || line.height <= 0 || line.width > limit) continue;
                const middle = (line.top + line.bottom) / 2;
                let left = held.left;
                let right = held.right;
                const bounding = [null, null];
                for (const f of near) {
                    if (f.top >= middle || f.bottom <= middle) continue;
                    if (f.side === 'left' && f.right > left) { left = f.right; bounding[0] = f; }
                    if (f.side === 'right' && f.left < right) { right = f.left; bounding[1] = f; }
                }
                const by = bounding.filter(Boolean);
                if (!by.length || right - left >= limit) continue;
                if (line.left < left - 1 || line.left > right + 1) continue;
                let entry = found.get(held.block);
                if (!entry) {
                    entry = {block: held.block, floats: new Set(), band: right - left, lines: 0, letters: []};
                    found.set(held.block, entry);
                }
                for (const f of by) entry.floats.add(f.element);
                entry.band = Math.min(entry.band, right - left);
                entry.lines += 1;
                if (entry.letters.length < 6) {
                    // The characters on this line, for the message: what a
                    // reader of the text layer gets in place of the word.
                    const letters = [];
                    for (let i = 0; i < node.data.length && letters.length < 4; i++) {
                        glyph.setStart(node, i);
                        glyph.setEnd(node, i + 1);
                        const rect = glyph.getBoundingClientRect();
                        if (rect.width > 0 && rect.top < middle && rect.bottom > middle
                            && rect.left >= left - 1 && rect.left <= right + 1) letters.push(node.data[i]);
                    }
                    const text = letters.join('').trim();
                    if (text) entry.letters.push(text);
                }
            }
        }
        return found;
    };
    const report = (entries, cleared) => [...entries.values()].map(entry => ({
        block: describe(entry.block),
        floats: [...entry.floats].map(describe),
        band: Math.round(entry.band),
        lines: entry.lines,
        letters: entry.letters.join(' '),
        cleared: cleared.has(entry.block),
    }));
    const first = measure();
    if (!attribute || !first.size) return report(first, new Set());
    const marked = [];
    for (const entry of first.values()) {
        if ([...entry.floats].some(element => entry.block.contains(element))) continue;
        entry.block.setAttribute(attribute, 'true');
        marked.push(entry.block);
    }
    if (!marked.length) return report(first, new Set());
    const second = measure();
    const cleared = new Set();
    for (const block of marked) {
        if (second.has(block)) block.removeAttribute(attribute);
        else cleared.add(block);
    }
    return report(first, cleared);
}"""
)

#: Each inline box taller than `height` that holds text, in document order,
#: with the display that would make it the block it looks like, and whether
#: it fills its line: an `inline-block`, `inline-flex`, `inline-grid` or
#: `inline-table` (or the two-word forms). Chromium cannot break such a box
#: between pages, so it cuts one taller than a page at the page's edge,
#: lines and all (measured: each of the four sliced a line, where a
#: `flow-root`, a flex column, a table cell and an `overflow: hidden` box of
#: the same lines broke between them). A box fills its line when its margin
#: box spans its container's content box, so nothing shares the line, and
#: as a block it is laid out at the same width. A box whose `contain` holds
#: `size` (or `strict`) is cut whatever its display (measured: a `flow-root`
#: with either cut a line as the inline box did, and one with `contain:
#: inline-size` broke between lines), so it is answered as `sized` and never
#: marked: clean mode would have logged a correction that made none.
#:
#: Given an attribute, each box that fills its line and is not sized is
#: marked with its block display.
SLICED_BOXES_SCRIPT = (
    r"""([height, attribute]) => {"""
    + _DESCRIBE
    + r"""
    const blocks = {'inline-block': 'flow-root', 'inline flow-root': 'flow-root',
        'inline-flex': 'flex', 'inline flex': 'flex', 'inline-grid': 'grid', 'inline grid': 'grid',
        'inline-table': 'table', 'inline table': 'table'};
    const containerOf = element => {
        for (let up = element.parentElement; up; up = up.parentElement) {
            const display = getComputedStyle(up).display;
            if (display !== 'inline' && display !== 'contents') return up;
        }
        return null;
    };
    const answer = [];
    for (const element of document.body ? document.body.querySelectorAll('*') : []) {
        const style = getComputedStyle(element);
        const shown = style.display;
        const display = blocks[shown];
        if (!display || element.closest(skip)) continue;
        const rect = element.getBoundingClientRect();
        if (rect.height <= height || !/[\p{L}\p{N}]/u.test(element.textContent || '')) continue;
        const container = containerOf(element);
        let fills = false;
        if (container) {
            const outer = container.getBoundingClientRect();
            const box = getComputedStyle(container);
            const left = outer.left + container.clientLeft + (parseFloat(box.paddingLeft) || 0);
            const right = outer.left + container.clientLeft + container.clientWidth
                - (parseFloat(box.paddingRight) || 0);
            fills = rect.left - (parseFloat(style.marginLeft) || 0) <= left + 1
                && rect.right + (parseFloat(style.marginRight) || 0) >= right - 1;
        }
        const sized = style.contain.split(/\s+/).some(word => word === 'size' || word === 'strict');
        if (attribute && fills && !sized) element.setAttribute(attribute, display);
        answer.push({box: describe(element), display: shown, height: Math.round(rect.height), fills, sized});
    }
    return answer;
}"""
)


@dataclass(frozen=True, slots=True)
class Squeeze:
    """A block whose lines the page lays out a letter or two wide beside floats."""

    #: The block, as a selector.
    block: str
    #: The floats that bound the band, as selectors.
    floats: tuple[str, ...]
    #: The band's width, in CSS pixels.
    band: int
    #: How many of its lines are that narrow.
    lines: int
    #: What those lines hold, one group of characters per line, joined with
    #: spaces: what the text layer reads.
    letters: str
    #: Whether clean mode cleared it below the floats, which freed its lines.
    cleared: bool = False


@dataclass(frozen=True, slots=True)
class Slice:
    """An inline box taller than a page, which Chromium cuts at the page's edge."""

    #: The box, as a selector.
    box: str
    #: Its computed display.
    display: str
    #: Its height, in CSS pixels.
    height: int
    #: Whether it fills its line, so clean mode can make it a block.
    fills: bool
    #: Whether its `contain` holds `size` or `strict`, which keeps it whole
    #: whatever its display, so clean mode leaves it inline and names it.
    sized: bool = False


@dataclass(frozen=True, slots=True)
class Flow:
    """What the layout breaks apart, or what clean mode put back together."""

    squeezes: tuple[Squeeze, ...] = ()
    slices: tuple[Slice, ...] = ()


def _squeezes(answer: Sequence[Mapping[str, Any]]) -> tuple[Squeeze, ...]:
    return tuple(
        Squeeze(
            block=str(item["block"]),
            floats=tuple(str(name) for name in item["floats"]),
            band=int(item["band"]),
            lines=int(item["lines"]),
            letters=str(item["letters"]),
            cleared=bool(item["cleared"]),
        )
        for item in answer
    )


def _slices(answer: Sequence[Mapping[str, Any]]) -> tuple[Slice, ...]:
    return tuple(
        Slice(
            box=str(item["box"]),
            display=str(item["display"]),
            height=int(item["height"]),
            fills=bool(item["fills"]),
            sized=bool(item["sized"]),
        )
        for item in answer
    )


async def measure_flow(evaluate: Any, page_height: float) -> Flow:
    """Both findings in the layout as it is, marking nothing.

    `evaluate` is a page's `evaluate`, with the window at the printed width;
    `page_height` is a printed page's height in that layout's CSS pixels.
    """
    squeezed = await evaluate(SQUEEZED_LINES_SCRIPT, [SQUEEZED_LINE_EMS, None])
    sliced = await evaluate(SLICED_BOXES_SCRIPT, [page_height, None])
    return Flow(squeezes=_squeezes(squeezed), slices=_slices(sliced))


async def reflow(trip: RoundTrip, page_height: float) -> Flow:
    """Clear the blocks squeezed beside floats, and let the tall inline boxes
    that fill their line break, with the window at the paper's width; answer
    what was corrected (docs/09 P156-2, P156-3).

    A block is cleared only where that frees its lines: one still squeezed
    once marked, a flex item `clear` does not move say, is unmarked, so a page
    this cannot help prints as it would have and the clipping check names it.
    A tall box made a block keeps its mark: it is a block of the width it had,
    so nothing beside it moves.
    """
    try:
        squeezed = _squeezes(
            await trip.evaluate(
                SQUEEZED_LINES_SCRIPT, [SQUEEZED_LINE_EMS, CLEARED_ATTRIBUTE]
            )
        )
        sliced = _slices(
            await trip.evaluate(SLICED_BOXES_SCRIPT, [page_height, UNSLICED_ATTRIBUTE])
        )
    except PlaywrightError as exc:
        # The marks are corrections, not the capture: a page that cannot be
        # measured prints as it would have, and the clipping check names what
        # it finds in the print.
        LOGGER.debug("Reflowing squeezed and sliced text failed: %s", exc)
        return Flow()
    return Flow(
        squeezes=tuple(squeeze for squeeze in squeezed if squeeze.cleared),
        slices=tuple(box for box in sliced if box.fills and not box.sized),
    )


def reflowed_messages(flow: Flow) -> list[str]:
    """The log lines for what clean mode corrected."""
    lines = []
    if flow.squeezes:
        named = "; ".join(
            f"{squeeze.block} (beside {_listed(squeeze.floats)})"
            for squeeze in flow.squeezes[:NAMED]
        )
        lines.append(
            f"Cleared {len(flow.squeezes)} block(s) below the floats that left "
            f"their lines a letter or two wide: {named}."
        )
    if flow.slices:
        named = "; ".join(
            f"{box.box} ({box.display}, {box.height:,} px)"
            for box in flow.slices[:NAMED]
        )
        lines.append(
            f"Let {len(flow.slices)} inline box(es) taller than a page break "
            "between pages, which Chromium would have cut at each page's edge: "
            f"{named}."
        )
    return lines


def flow_warnings(flow: Flow, *, mode: str, unread: str | None = None) -> list[str]:
    """The manifest warnings for what the printed layout still breaks apart,
    and one for a check that could not run (`unread`, why not): an empty
    `Flow` from a script that failed is not a page with nothing broken."""
    warnings = []
    if unread:
        warnings.append(
            "WebShot could not check whether the PDF prints text a letter or two "
            "to a line beside a float, or cuts an inline box taller than a page "
            f"at each page's edge: {unread}."
        )
    if flow.squeezes:
        first = flow.squeezes[0]
        lines = sum(squeeze.lines for squeeze in flow.squeezes)
        others = (
            f", and {len(flow.squeezes) - 1} more block(s)"
            if len(flow.squeezes) > 1
            else ""
        )
        letters = f' ("{first.letters}")' if first.letters else ""
        remedy = (
            "--mode clean clears such a block below the floats where that frees "
            "its lines; "
            if mode == "faithful"
            else ""
        )
        warnings.append(
            f"Text prints a letter or two to a line beside a float: {lines} "
            f"line(s) of {first.block} sit in a band {first.band} px wide beside "
            f"{_listed(first.floats)}{others}, so the PDF breaks words across "
            f"lines there and its text layer reads them apart{letters}. {remedy}"
            f"{'a' if remedy else 'A'} --css rule giving the block `clear: both`, "
            "or --exclude naming the float, prints the text whole."
        )
    if flow.slices:
        named = "; ".join(
            f"{box.box} ({box.display}, {box.height:,} px), {_why_whole(box, mode)}"
            for box in flow.slices[:NAMED]
        )
        others = (
            f"; and {len(flow.slices) - NAMED} more" if len(flow.slices) > NAMED else ""
        )
        warnings.append(
            "A box taller than a printed page is laid out as an inline box, which "
            "Chromium cannot break between pages, so it cuts it at each page's "
            "edge: a line at a cut can print in two halves, one at the foot of a "
            "page and one at the head of the next, and the text layer can hold it "
            f"twice. {named}{others}. A --css rule giving a box `display: "
            "flow-root` lets it break, unless its `contain` holds `size`."
        )
    return warnings


def _why_whole(box: Slice, mode: str) -> str:
    """Why the box still prints as one inline box, as it was measured."""
    if box.sized:
        return "whose `contain: size` keeps it whole whatever its display"
    if not box.fills:
        return "which shares its line with other content, so as a block it would stack"
    if mode == "faithful":
        return "which --mode clean lets break, as it fills its line"
    # Clean mode makes such a box a block before the bundle, so one measured
    # here was not made one, or was put back: its mark came off when the page
    # rebuilt it, or it grew past a page after it was measured.
    return (
        "which fills its line, but clean mode's change to a block did not run or "
        "did not hold"
    )


def _listed(names: Sequence[str]) -> str:
    shown = list(names[:NAMED])
    if len(names) > NAMED:
        shown.append(f"{len(names) - NAMED} more")
    if len(shown) < 3:
        return " and ".join(shown)
    return ", ".join(shown[:-1]) + f" and {shown[-1]}"
