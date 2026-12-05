"""Find a carousel that prints one slide of several: lay its slides out, or say so.

A database's home page showed its five latest reports in a carousel: a box
that scrolls sideways (`overflow-x: scroll`, `scroll-snap-type: x mandatory`)
holding five slides, each as wide as the box, inside a column that clips
what overflows it (`overflow: clip`). The PDF printed the first slide, and
`content.md` held all five. The only warning was the page-wide one, that the
PDF's text layer held 44% of the bundle's text, and it named no cause
(docs/09 P155-4). The clipping check counts text a reader reaches by
scrolling a box, but a line wholly outside a box that clips it is hidden by
design there (P16-8), and the column's clip took the four other slides out
of its count.

A carousel here is a box in the page's content (not in a header, navigation,
footer or aside) that scrolls sideways and overflows at the width the page
prints at, holding two or more slides: its children with a box, other than
inline runs of text. It also snaps along that axis, or has a slide wholly out
of its view. A table, a `<pre>` and a strip of tabs, a menu bar or a toolbar
are left out: the first two are `release_wide_tables`' and the clipping
check's to answer for, and the others are controls, not content. Whether a
page has one is asked first at the window's width, where a strip that snaps
counts though it may fit there, so only such a page pays for the round trip
to the printed width.

In clean mode each carousel's slides are laid out one under another, as a
scrolling table is let wrap (`prepare.release_wide_tables`): at the width the
page prints at, which the caller reads back from Chromium, and kept only where
every slide then sits in the carousel's view and inside each box around it
that clips, no two slides overlap, and the page is no wider than it was or
than the paper. On the database's page the strip's hidden slides had also
made Chromium lay the page out half as wide again as the paper and shrink it
to fit; laid out, the page prints at the paper's width, its text half as
large again and on nine pages, not three (P155-4).

Any carousel left as it was (in faithful mode, or where laying it out did not
fit) is named with how many of its slides print whole and how much text the
rest hold, and the page-wide warning, when the share is low, names it as the
likely cause.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from typing import Any

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page

from ..render.round_trip import at_width, unsettled_message
from ..render.text_layer import held_share, letter_count, runs_of

LOGGER = logging.getLogger("webshot")

#: The attribute a carousel carries once its slides are laid out one under
#: another, for the print CSS's rule (`prepare.RELEASE_PRINT_CSS`).
UNROLLED_ATTRIBUTE = "data-webshot-unrolled"

#: How far, in CSS pixels, a slide may reach past an edge and still count as
#: inside it: a slide set flush to its box measures a fraction past it.
EDGE_SLACK_PX = 1.0

#: Letters and digits the hidden slides must hold, between them, for the
#: carousel to be named: as many as one run of the printed-share measure
#: (`render/text_layer.RUN_CHARACTERS`), about four words. A strip of logos,
#: or of slides holding a number each, keeps less from the PDF than a reader
#: would search for. Counted in letters and digits, not characters, so spaces
#: and punctuation do not make up the count. Whether that text is in the
#: bundle is a separate question, answered only where it has runs to look
#: for (`_one`).
MIN_LETTERS = 20

#: How many carousels one warning names.
NAMED = 3

#: The share of the hidden slides' runs the bundle's text must hold for the
#: warning to say their text is in the bundle. Measured as the printed share
#: is, by runs and not by a few sampled words: a slide holds text a reader
#: does not see, which the bundle leaves out, and a database page's slides
#: opened with an image placeholder's "Loading..." for a screen reader, so a
#: sample taken there said text was in neither deliverable that the bundle
#: held whole (docs/09 P155-4).
IN_BUNDLE_SHARE = 0.5

#: What a carousel is, as a function of one element: its slides, or null.
CAROUSEL_TEST = r"""(element => {
    const chrome = 'header, nav, footer, aside, [role="banner"], [role="navigation"], '
        + '[role="contentinfo"], [role="complementary"], [role="dialog"]';
    const controls = 'table, pre, code, textarea, [role="tablist"], [role="menubar"], '
        + '[role="toolbar"], [role="listbox"]';
    if (element.matches(controls) || element.closest(chrome)
        || element.closest('[data-webshot-hidden="true"]')) return null;
    const style = getComputedStyle(element);
    if (style.overflowX !== 'auto' && style.overflowX !== 'scroll') return null;
    const slides = [...element.children].filter(child => child.getClientRects().length > 0
        && !child.matches('script, style, template, [data-webshot-hidden="true"]')
        && getComputedStyle(child).display !== 'inline');
    if (slides.length < 2) return null;
    const snaps = /\b(?:x|both|inline)\b/.test(style.scrollSnapType || '');
    if (!snaps && element.scrollWidth <= element.clientWidth + 1) return null;
    const box = element.getBoundingClientRect();
    const left = box.left + element.clientLeft;
    const right = left + element.clientWidth;
    const out = slide => {
        const rect = slide.getBoundingClientRect();
        return rect.right <= left + 1 || rect.left >= right - 1;
    };
    return snaps || slides.some(out) ? slides : null;
})"""

#: Find the carousels at the width the page prints at; in clean mode lay out
#: the slides of each, keeping the layout only where it fits; and describe the
#: ones left as they were. Synchronous, for `RoundTrip.evaluate`.
CAROUSELS_SCRIPT = (
    r"""([edge, slack, unroll, attribute]) => {
    const carousel = """
    + CAROUSEL_TEST
    + r""";
    const unrendered = 'script, style, noscript, template';
    // Text as a reader reads it: each text node a word apart from the next,
    // and only what is drawn. A slide is laid out, so text in it with no box
    // is not text it keeps from the PDF.
    const spaced = root => {
        const parts = [];
        const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
        for (let node = walker.nextNode(); node; node = walker.nextNode()) {
            const parent = node.parentElement;
            if (parent && (parent.closest(unrendered) || !parent.checkVisibility())) continue;
            parts.push(node.data);
        }
        return parts.join(' ').replace(/\s+/g, ' ').trim();
    };
    const step = element => {
        const id = element.id && !/^\d|^[0-9a-f]{16,}$/i.test(element.id) ? `#${CSS.escape(element.id)}` : '';
        const classes = [...element.classList].slice(0, 3).map(name => `.${CSS.escape(name)}`);
        return element.localName + id + classes.join('');
    };
    const named = element => {
        const name = element.id || element.classList.length || !element.parentElement
            ? step(element) : `${step(element.parentElement)} > ${step(element)}`;
        return name.length > 160 ? `${name.slice(0, 159)}…` : name;
    };
    // The span of a box a reader sees: its padding box, in the window's
    // coordinates like the slides' rectangles.
    const view = element => {
        const box = element.getBoundingClientRect();
        const left = box.left + element.clientLeft;
        const top = box.top + element.clientTop;
        return {left, right: left + element.clientWidth, top, bottom: top + element.clientHeight};
    };
    const within = (rect, span, x, y) => (!x || (rect.left >= span.left - slack && rect.right <= span.right + slack))
        && (!y || (rect.top >= span.top - slack && rect.bottom <= span.bottom + slack));
    // A slide a reader sees whole: inside the carousel's view, and inside
    // every box around the carousel that clips the axis it overflows.
    const seen = (slide, element) => {
        const rect = slide.getBoundingClientRect();
        if (!within(rect, view(element), true, false)) return false;
        for (let node = element.parentElement; node && node !== document.body && node !== document.documentElement;
             node = node.parentElement) {
            const style = getComputedStyle(node);
            const x = style.overflowX !== 'visible';
            const y = style.overflowY !== 'visible';
            if ((x || y) && !within(rect, view(node), x, y)) return false;
        }
        return true;
    };
    // No two slides drawn over each other: a slide the page placed itself,
    // absolutely, stays where it was, over the next.
    const apart = slides => {
        const rects = slides.map(slide => slide.getBoundingClientRect());
        return rects.every((rect, i) => rects.slice(i + 1).every(other =>
            Math.min(rect.right, other.right) - Math.max(rect.left, other.left) <= slack
            || Math.min(rect.bottom, other.bottom) - Math.max(rect.top, other.top) <= slack));
    };
    const found = [];
    // Overflowing here, at the printed width: a strip that snaps and fits
    // shows every slide, and laid out it would only move them.
    for (const element of document.body ? document.body.querySelectorAll('*') : []) {
        if (found.some(item => item.element.contains(element))) continue;
        const slides = carousel(element);
        if (slides && element.scrollWidth > element.clientWidth + 1) found.push({element, slides});
    }
    const pageWidth = () => document.documentElement.scrollWidth;
    const widest = Math.max(pageWidth(), edge);
    let unrolled = 0;
    const kept = [];
    for (const {element, slides} of found) {
        if (unroll) {
            element.setAttribute(attribute, 'true');
            const box = element.getBoundingClientRect();
            const fits = element.scrollWidth <= element.clientWidth + 1
                && box.left >= -slack && box.right <= edge + slack
                && pageWidth() <= widest + slack
                && slides.every(slide => seen(slide, element)) && apart(slides);
            if (fits) { unrolled++; continue; }
            element.removeAttribute(attribute);
        }
        const hidden = slides.filter(slide => !seen(slide, element));
        // A line to each slide, as the bundle has each paragraph, so a run
        // is never taken across two slides the bundle may set apart. The
        // characters are the slides', without the line breaks between them.
        const texts = hidden.map(spaced).filter(Boolean);
        kept.push({
            carousel: named(element), slides: slides.length, shown: slides.length - hidden.length,
            characters: texts.reduce((sum, text) => sum + text.length, 0), text: texts.join('\n'),
        });
    }
    return {unrolled, kept};
}"""
)


@dataclass(frozen=True, slots=True)
class Carousel:
    """A carousel left as the page laid it out, and what it keeps from the PDF."""

    #: Where it is, as a selector.
    name: str
    #: Its slides, and how many of them print whole.
    slides: int
    shown: int
    #: Characters of text in the slides that do not print whole, a word
    #: apart at each text node; and that text, which the warning looks for in
    #: the bundle's, and the check of the bundle's paragraphs leaves to this
    #: warning (`render/text_layer.unprinted_paragraphs`, P155-3).
    characters: int
    text: str = ""


@dataclass(frozen=True, slots=True)
class Carousels:
    """What `release_carousels` did and found."""

    #: Carousels whose slides were laid out one under another.
    unrolled: int = 0
    #: Those left as they were whose hidden slides hold text.
    kept: tuple[Carousel, ...] = ()
    #: Why the carousels could not be measured, when they could not.
    unread: str | None = None
    #: A warning when the page did not put itself back from the round trip
    #: to the printed width (`render/round_trip.unsettled_message`, P145).
    unsettled: tuple[str, ...] = ()


async def has_carousels(page: Page) -> bool:
    """Whether the page has a carousel at its window's width, before paying for
    a round trip to the printed width."""
    found: bool = await page.evaluate(
        f"() => [...(document.body ? document.body.querySelectorAll('*') : [])]"
        f".some(element => {CAROUSEL_TEST}(element) !== null)"
    )
    return found


async def release_carousels(page: Page, width: int, *, unroll: bool) -> Carousels:
    """Lay out each carousel's slides one under another where they then fit, if
    `unroll`, and describe the carousels left as they were (docs/09 P155-4).

    At `width`, the width the page prints at, because a carousel shows as many
    slides as its box has room for. The viewport is put back afterwards, and a
    page that rebuilt part of itself for the narrow window is given time to
    put it back (`render/round_trip.at_width`, docs/09 P145).
    """
    if page.viewport_size is None:
        return Carousels(unread="the window has no fixed size to lay the page out in")
    try:
        async with at_width(page, width) as trip:
            answer: dict[str, Any] = await trip.evaluate(
                CAROUSELS_SCRIPT, [width, EDGE_SLACK_PX, unroll, UNROLLED_ATTRIBUTE]
            )
    except PlaywrightError as exc:
        text = str(exc).strip()
        return Carousels(unread=text.splitlines()[0] if text else type(exc).__name__)
    message = unsettled_message(
        trip, "at its printed width", "to lay out its carousels"
    )
    return Carousels(
        unrolled=int(answer["unrolled"]),
        kept=kept_carousels(answer["kept"]),
        unsettled=(message,) if message else (),
    )


def kept_carousels(described: Sequence[Mapping[str, Any]]) -> tuple[Carousel, ...]:
    """The carousels `CAROUSELS_SCRIPT` described whose hidden slides hold at
    least `MIN_LETTERS` letters and digits, in the page's order."""
    return tuple(
        Carousel(
            name=str(item["carousel"]),
            slides=int(item["slides"]),
            shown=int(item["shown"]),
            characters=int(item["characters"]),
            text=str(item["text"]),
        )
        for item in described
        if letter_count(str(item["text"])) >= MIN_LETTERS
    )


def _one(carousel: Carousel, bundle: AbstractSet[str] | None) -> str:
    hidden = carousel.slides - carousel.shown
    # Where the text is is read from the bundle, never assumed, as the closed
    # regions' warning reads it (docs/09 P120-3), and said only where it was
    # measured: slides of a few words each have no run to look for, and are
    # said to be missing from the PDF, which their layout shows, and nothing
    # of the bundle (review of #429).
    share = None if bundle is None else held_share(carousel.text, bundle)
    if share is None:
        where = "not in the PDF"
    elif share >= IN_BUNDLE_SHARE:
        where = "in the bundle but not in the PDF"
    else:
        where = "in neither the PDF nor the bundle"
    other = "other" if carousel.shown else ""
    rest = f"{other + ' ' if other else ''}{hidden} slide{'' if hidden == 1 else 's'}"
    return (
        f"{carousel.name} shows {carousel.shown} of its {carousel.slides} slides, "
        f"and the {rest} hold{'s' if hidden == 1 else ''} "
        f"{carousel.characters:,} characters, {where}"
    )


def carousels_warning(
    carousels: Carousels, *, bundle_text: str | None, unrolling: bool
) -> str | None:
    """The manifest warning for the carousels left as they were, or `None`.

    `bundle_text` is the bundle's `content.txt`, or `None` without a bundle;
    `unrolling` is whether the capture tried to lay the slides out (clean
    mode), which decides the remedy.
    """
    if carousels.unread is not None:
        return (
            "WebShot could not measure the page's carousels at the width it "
            f"prints at ({carousels.unread}), so whether the PDF shows all their "
            "slides was not checked."
        )
    if not carousels.kept:
        return None
    bundle = None if bundle_text is None else runs_of(bundle_text)
    count = len(carousels.kept)
    named = "; ".join(_one(carousel, bundle) for carousel in carousels.kept[:NAMED])
    more = f"; and {count - NAMED} more" if count > NAMED else ""
    if unrolling:
        remedy = (
            "WebShot laid the slides out one under another, and they did not then "
            "fit the page, so it left them as they were. A --css stylesheet that "
            "lets the carousel wrap or stack its slides for print keeps them on "
            "the page."
        )
    else:
        remedy = (
            "WebShot printed the page as it was shown; clean mode lays a "
            "carousel's slides out one under another where they then fit the page."
        )
    return (
        f"The page has {count} carousel{'' if count == 1 else 's'} that scroll"
        f"{'s' if count == 1 else ''} sideways to slides a PDF cannot scroll to: "
        f"{named}{more}. {remedy}"
    )


def named_carousels(carousels: Sequence[Carousel]) -> str:
    """The carousels as the page-wide warning names them: "a carousel at X
    shows 1 of its 5 slides", joined."""
    return "; ".join(
        f"a carousel at {carousel.name} shows {carousel.shown} of its "
        f"{carousel.slides} slides"
        for carousel in carousels[:NAMED]
    ) + (f"; and {len(carousels) - NAMED} more" if len(carousels) > NAMED else "")
