"""Lay the page out at another width, then wait for the page to put itself back.

Several stages before the render narrow the window to the width the page
prints at, measure or mark the page there, and put the window back
(`clipping.release_wide_boxes`, `capture/prepare.release_wide_tables`,
`frames.fit_frames`). A page's resize handlers see that round trip whenever a
frame of the page is drawn while the window is narrow, and a page that rebuilds
part of itself for a narrow window may put the wide version back only some
time after the window is: a framework's scheduler, a debounced handler. The
bundle and the render came next, at once, and printed the narrow version
(docs/09 P145): a news page's long byline, made for a phone, in a capture of a
1440 px window, and only on the runs where a frame happened to land in the few
milliseconds the window was narrow.

So each such round trip goes through `at_width`. WebShot waits, while the
window is narrow, until the page has been sent a resize event at the narrow
width and its handlers have run, so the page sees the narrow window on every
run, not on some.
The page's own changes to its document, from before the window is narrowed to
one frame after it is put back, are recorded; WebShot's own, made inside its
scripts run through `RoundTrip.evaluate`, are not. Once the window is put back,
WebShot waits for the page to undo what it changed: each attribute and text
back to what it was, each element the page made gone again, and each it took
away back, or one that looks the same in its place. A page that changed nothing
is answered at once.

A page that has not undone its changes `LAYOUT_SETTLE_MS` later is left as it
is, and the stage says so in a warning (`unsettled_message`): the PDF and the
bundle then show the page as the narrow window left it.

Not waited for: changes the page makes later than a frame after the window is
put back; a style it sets through the CSSOM rather than the document; anything
in the head or in a script or style element, which draws nothing of itself (a
framework that styles its narrow layout adds a style element for it and keeps
it); and the inline style or the text of an HTML element that had no box when
the window was narrowed and has none once it is put back, such as a search
box's hidden suggestion list resized for each width (docs/09 P157-3). That
element's other attributes, and what it holds, still count: a style sheet can
read them to draw a sibling or an ancestor. One that does so from its inline
style is the case this does not see. The covered-text check's comparison of the
two prints still catches a render that the page changed under (P97-4).
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page as AsyncPage

LOGGER = logging.getLogger(__name__)

#: How long WebShot waits for a page that moved to put itself back, and how
#: often it looks again meanwhile. A news page that rebuilt its byline for the
#: narrow layout put the wide one back 300 ms to a second after the window
#: was, under load on a shared machine (docs/09 P135-1).
LAYOUT_SETTLE_MS = 2000
LAYOUT_POLL_MS = 100

#: A frame, or 100 ms where a page that is not being drawn never gives one
#: (docs/09 P37), then whatever that frame queued: long enough for a resize to
#: be laid out and for the handlers the page runs on it at once.
SETTLE_SCRIPT = r"""async () => {
    await Promise.race([new Promise(resolve => requestAnimationFrame(() => resolve())),
                        new Promise(resolve => setTimeout(resolve, 100))]);
    await new Promise(resolve => setTimeout(resolve, 0));
}"""

#: How long a round trip waits for the page to be told the window is narrow.
#: A page being drawn is told at its next frame. The covered-text check's
#: wait for one frame, bounded at 100 ms (`SETTLE_SCRIPT`), ran out first with
#: eight test workers at once: a page that changes itself on every narrow
#: resize showed no change in 1 run of 3 (docs/09 P145). Waiting for the
#: resize event itself waits for what the page's handlers answer to. Only a
#: page that is not drawn at all (P34) waits this long.
NARROW_TOLD_MS = 2000

#: Wait until the page has been sent a resize event at a width other than the
#: one the round trip started from, or `bound` ms; then whatever its handlers
#: queued. Answers whether the event came. The listener is `WATCH_SCRIPT`'s,
#: put on before the window was narrowed, so an event that came before this
#: script ran is not missed.
TOLD_SCRIPT = r"""async (bound) => {
    const state = window.__webshotRoundTrip;
    const told = state ? state.told : Promise.resolve(false);
    const came = await Promise.race([told, new Promise(resolve => setTimeout(() => resolve(false), bound))]);
    await new Promise(resolve => setTimeout(resolve, 0));
    return came;
}"""

#: Start recording the page's own changes to its document and its open shadow
#: roots, with each attribute's and text's value before the change. A change
#: to a `data-webshot-` attribute is WebShot's and is not recorded; nor is
#: anything a script run through `OWN_SCRIPT` does.
#:
#: The record stays open until the first look after the window is put back.
#: After that, only what the page adds is noted, as what may stand in for an
#: element it took away while the record was open.
WATCH_SCRIPT = r"""() => {
    const old = window.__webshotRoundTrip;
    if (old) {
        old.observer.disconnect();
        removeEventListener('resize', old.onResize, true);
    }
    const state = {open: true, attributes: new Map(), texts: new Map(), removed: [],
                   returning: new Map(), added: new Set(), later: new Set(),
                   width: window.innerWidth};
    // Told the window is narrow: a resize event the page is sent at another
    // width. A capturing listener on the window runs before the page's own
    // listeners there, which run in the same dispatch.
    state.told = new Promise(resolve => {
        state.onResize = () => { if (window.innerWidth !== state.width) resolve(true); };
    });
    addEventListener('resize', state.onResize, true);
    const ours = name => typeof name === 'string' && name.startsWith('data-webshot-');
    state.take = records => {
        for (const record of records) {
            if (record.type === 'childList') {
                for (const node of record.addedNodes) {
                    // One the page had before, put back: judged by where.
                    if (state.returning.has(node)) continue;
                    (state.open ? state.added : state.later).add(node);
                }
                if (!state.open) continue;
                for (const node of record.removedNodes) {
                    // Made while the record was open and gone again: never
                    // part of the page before, nor of the page now.
                    if (state.added.delete(node)) continue;
                    if (state.returning.has(node)) continue;
                    const entry = {node, parent: record.target};
                    state.returning.set(node, entry);
                    state.removed.push(entry);
                }
            } else if (!state.open) {
                continue;
            } else if (record.type === 'attributes') {
                if (ours(record.attributeName)) continue;
                let originals = state.attributes.get(record.target);
                if (!originals) state.attributes.set(record.target, originals = new Map());
                if (!originals.has(record.attributeName)) originals.set(record.attributeName, record.oldValue);
            } else if (!state.texts.has(record.target)) {
                state.texts.set(record.target, record.oldValue);
            }
        }
    };
    state.observer = new MutationObserver(state.take);
    const options = {subtree: true, childList: true, attributes: true, attributeOldValue: true,
                     characterData: true, characterDataOldValue: true};
    // What has no box as the trip begins: an element neither laid out nor
    // drawn, and so nothing inside it either, which is left unvisited. A
    // `display: contents` element has no box of its own, and its children do.
    state.unboxed = new WeakSet();
    state.boxless = element => element.getClientRects().length === 0
        && getComputedStyle(element).display !== 'contents';
    const survey = root => {
        const walker = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT, {acceptNode: element => {
            if (!state.boxless(element)) return NodeFilter.FILTER_SKIP;
            state.unboxed.add(element);
            return NodeFilter.FILTER_REJECT;
        }});
        while (walker.nextNode()) {}
    };
    const watch = root => {
        state.observer.observe(root, options);
        survey(root);
        for (const element of root.querySelectorAll('*')) if (element.shadowRoot) watch(element.shadowRoot);
    };
    watch(document);
    window.__webshotRoundTrip = state;
    return true;
}"""

#: Wrap one of WebShot's own synchronous scripts so the changes it makes are
#: not counted as the page's: what the page did before it is taken first, and
#: what is queued when it returns is dropped. Nothing of the page's can run in
#: between, since the script runs to its end in one task; one that returns a
#: promise would let the page in, so it is refused.
OWN_SCRIPT = r"""(arg) => {
    const trip = window.__webshotRoundTrip;
    if (trip) trip.take(trip.observer.takeRecords());
    try {
        const result = (%s)(arg);
        if (result && typeof result.then === 'function') {
            throw new Error('a script run during a round trip must be synchronous');
        }
        return result;
    } finally {
        if (trip) trip.observer.takeRecords();
    }
}"""

#: Once the window is put back: a frame for the page to see it, then close the
#: record and look at what the page changed. While a change is not undone,
#: look again every `step` ms, up to `wait` ms. Answer the first change still
#: there, or `null`, and stop recording.
#:
#: An element the page took away is back when it is in the document again, or
#: when one the page added since stands where it was, under the same parent,
#: and looks the same: the same tags, classes, styles and `hidden` all the way
#: down, and the same text. Not ids or other attributes: a framework that
#: renders a byline again for each width gives the new one ids of its own
#: (docs/09 P135-1). A change inside an element that is no longer in the
#: document answers to that element's removal, not on its own.
BACK_SCRIPT = r"""async ({wait, step}) => {
    const settle = async () => {
        await Promise.race([new Promise(resolve => requestAnimationFrame(() => resolve())),
                            new Promise(resolve => setTimeout(resolve, 100))]);
        await new Promise(resolve => setTimeout(resolve, 0));
    };
    await settle();
    const state = window.__webshotRoundTrip;
    if (!state) return {first: null, lost: true, waited: 0};
    state.take(state.observer.takeRecords());
    state.open = false;
    const blank = node => node.nodeType === Node.COMMENT_NODE
        || (node.nodeType === Node.TEXT_NODE && !node.data.trim());
    // What draws nothing of itself: the head, a script, a style sheet. A
    // framework that styles its narrow layout adds a style element for it
    // and keeps it.
    const INERT = new Set(['script', 'style', 'link', 'meta', 'title', 'base', 'template', 'noscript']);
    const inert = (node, parent = node.parentNode) => {
        if (blank(node)) return true;
        if (node.nodeType === Node.ELEMENT_NODE && INERT.has(node.localName)) return true;
        for (let at = parent; at; at = at.parentNode) {
            if (at === document.head || (at.nodeType === Node.ELEMENT_NODE && INERT.has(at.localName))) {
                return true;
            }
        }
        return false;
    };
    const looks = node => {
        if (node.nodeType === Node.TEXT_NODE) return node.data.replace(/\s+/g, ' ').trim();
        if (node.nodeType !== Node.ELEMENT_NODE) return '';
        const inner = [...node.childNodes].filter(child => !blank(child)).map(looks);
        return [node.localName, node.getAttribute('class') || '', node.getAttribute('style') || '',
                node.hasAttribute('hidden') ? 'hidden' : ''].join('\u0001')
            + '\u0002' + inner.join('\u0003') + '\u0004';
    };
    const short = value => value === null ? 'none'
        : JSON.stringify(value.length > 60 ? `${value.slice(0, 59)}…` : value);
    const describe = node => {
        if (!(node instanceof Element)) {
            return node.parentNode instanceof Element ? `text in ${describe(node.parentNode)}` : 'text';
        }
        const id = node.id ? `#${CSS.escape(node.id)}` : '';
        const classes = [...node.classList].slice(0, 3).map(name => `.${CSS.escape(name)}`).join('');
        return node.localName + id + classes;
    };
    for (const entry of state.removed) entry.looks = looks(entry.node);
    // An HTML element that had no box when the window was narrowed and has
    // none now: what its own inline style or text says draws nothing either
    // way (P157-3). Asked of the element now, so one that gained a box is a
    // change. Its other attributes and its children still count, because a
    // style sheet can read those to draw something else: a sibling (`~`,
    // `:nth-child`), an ancestor (`:has()`), the element emptied (`:empty`).
    const up = node => node.parentNode instanceof ShadowRoot ? node.parentNode.host : node.parentNode;
    const unseen = node => {
        if (!(node instanceof HTMLElement) || !state.boxless(node)) return false;
        for (let at = node; at; at = up(at)) if (state.unboxed.has(at)) return true;
        return false;
    };
    const check = () => {
        const used = new Set();
        const standing = [...state.added, ...state.later].filter(node => node.isConnected);
        for (const {node, parent, looks: was} of state.removed) {
            if (!parent.isConnected || inert(node, parent)) continue;
            if (node.isConnected) {
                if (node.parentNode === parent) continue;
                return `${describe(node)}, moved`;
            }
            const match = standing.find(other => !used.has(other) && other.parentNode === parent
                && looks(other) === was);
            if (!match) return `${describe(node)}, taken away`;
            used.add(match);
        }
        for (const node of state.added) {
            if (node.isConnected && !used.has(node) && !inert(node)) return `${describe(node)}, added`;
        }
        for (const [element, originals] of state.attributes) {
            if (!element.isConnected || inert(element)) continue;
            for (const [name, was] of originals) {
                const now = element.getAttribute(name);
                if (now === was || (name === 'style' && unseen(element))) continue;
                return `${describe(element)}'s ${name} from ${short(was)} to ${short(now)}`;
            }
        }
        for (const [text, was] of state.texts) {
            if (!text.isConnected || inert(text) || text.data === was) continue;
            // Text both ways, so `:empty` reads the same; and not an option's,
            // which its select draws wherever the option itself is.
            if (was && text.data && unseen(text.parentNode) && !text.parentNode.closest('select, datalist')) {
                continue;
            }
            return `${describe(text)} from ${short(was)} to ${short(text.data)}`;
        }
        return null;
    };
    const started = performance.now();
    let first = check();
    const waits = first !== null;
    while (first !== null && performance.now() - started < wait) {
        await new Promise(resolve => setTimeout(resolve, step));
        await settle();
        if (window.__webshotRoundTrip !== state) return {first: null, lost: true, waited: 0};
        state.take(state.observer.takeRecords());
        first = check();
    }
    state.observer.disconnect();
    removeEventListener('resize', state.onResize, true);
    delete window.__webshotRoundTrip;
    return {first, lost: false, waited: waits ? Math.round(performance.now() - started) : 0};
}"""


@dataclass(slots=True)
class RoundTrip:
    """One trip of the window to another width and back, and how it ended."""

    page: AsyncPage
    #: The width the page was laid out at, in CSS pixels.
    width: int
    #: The first change the page had not undone when WebShot stopped waiting,
    #: or `None` when it had undone them all or changed nothing.
    unsettled: str | None = None
    #: Why whether the page put itself back could not be checked, or `None`.
    unchecked: str | None = None
    #: How long WebShot waited for the page once the window was back.
    waited_ms: int = 0
    #: Whether the page was sent a resize event at the narrow width.
    told: bool = False

    async def evaluate(self, script: str, arg: Any = None) -> Any:
        """Run one of WebShot's own synchronous scripts, its changes not counted as the page's."""
        return await self.page.evaluate(OWN_SCRIPT % script, arg)


@asynccontextmanager
async def at_width(page: AsyncPage, width: int) -> AsyncIterator[RoundTrip]:
    """Narrow the window to `width` for the block, then put it back and wait for the page.

    The page must have a fixed viewport; the caller checks. What the page
    changed while the window was narrow and had not undone by the time
    WebShot stopped waiting is on the `RoundTrip` once the block is left,
    for `unsettled_message`.
    """
    viewport = page.viewport_size
    if viewport is None:
        raise ValueError("a round trip needs a page with a fixed viewport")
    trip = RoundTrip(page=page, width=width)
    await page.evaluate(WATCH_SCRIPT)
    try:
        await page.set_viewport_size({"width": width, "height": viewport["height"]})
        # The page sees the narrow window on every run, not only on those
        # where a frame happened to land before the window was put back.
        if width != viewport["width"]:
            trip.told = bool(await page.evaluate(TOLD_SCRIPT, NARROW_TOLD_MS))
        yield trip
    finally:
        await page.set_viewport_size(viewport)
        await _wait_back(trip)


async def _wait_back(trip: RoundTrip) -> None:
    try:
        found = await trip.page.evaluate(
            BACK_SCRIPT, {"wait": LAYOUT_SETTLE_MS, "step": LAYOUT_POLL_MS}
        )
    except PlaywrightError as exc:
        trip.unchecked = f"the script that looks failed: {_first_line(exc)}"
        return
    if found["lost"]:
        # Its record was gone: the page navigated, or another round trip
        # started over it. Not an answer that it put itself back.
        trip.unchecked = "the record of what the page changed was gone"
        return
    trip.waited_ms = int(found["waited"])
    trip.unsettled = found["first"]
    if not trip.told:
        LOGGER.debug(
            "The page was not sent a resize event at %d px within %d ms.",
            trip.width,
            NARROW_TOLD_MS,
        )
    if trip.waited_ms:
        LOGGER.debug(
            "Waited %d ms for the page to put itself back after a round trip to "
            "%d px%s.",
            trip.waited_ms,
            trip.width,
            f"; it had not: {trip.unsettled}" if trip.unsettled else "",
        )


def unsettled_message(trip: RoundTrip, laid_out: str, why: str) -> str | None:
    """The warning for a round trip the page did not come back from, or `None`.

    `laid_out` says what width the page was laid out at ("at its printed
    width"), `why` what for ("to find boxes wider than the page").
    """
    done = (
        f"WebShot laid the page out {laid_out}, {trip.width} px, {why}, and put "
        "the window back"
    )
    if trip.unsettled is not None:
        return (
            f"{done}. The page changed its document then and had not changed it "
            f"back {LAYOUT_SETTLE_MS / 1000:g} s later (the first change: "
            f"{trip.unsettled}), so the PDF and the bundle show the page as the "
            "narrow window left it."
        )
    if trip.unchecked is not None:
        return (
            f"{done}. Whether the page changed its document then and changed it "
            f"back could not be checked ({trip.unchecked}), so the PDF and the "
            "bundle may show the page as the narrow window left it."
        )
    return None


def _first_line(exc: Exception) -> str:
    return str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
