"""What a capture removed as not the document, named, with the words each held.

Four rules mark a box to leave out and are counted as the capture's removals:
the consent rule (both modes), clean mode's page furniture and its overlays,
and `--exclude`. The log said only how many: "Removed 2 non-document
element(s)." A class showcase's blog post lost its two reader comments that
way in clean mode, 515 words in Blogger's `div.comments`, and nothing named
them (docs/09 P146-1).

So each box is measured where it is marked, on the page as a reader saw it,
before any print stylesheet hides it: the words it showed, those of them inside
a link, and the frames it held. Once the print stylesheets and the media switch
are in place, `unmark_shown` takes the mark off a box the print shows anyway,
and only the boxes still marked then are named: the outermost of them, each
with the rule that marked it. The log names them, the `--report` lists them,
and a box clean mode took for furniture or an overlay that showed a
paragraph's worth of words outside links is a manifest warning: the PDF and
the bundle lack text the page showed. A consent dialog has its own warning, and
`--exclude` is the user's own choice, so neither is warned about here.

The words are counted in the document's own tree. A box's frames are counted,
not read: the text of a comment thread a box holds in a frame from another
origin is not among its words, and the log says how many frames it held.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import JSHandle, Page

from .prepare import CONSENT_MANAGERS, NOISE_RULES_JS

#: The marks counted as the capture's removals, as `data-webshot-hidden-by`
#: records them. The content selector's (`selector`) leaves out what is beside
#: the region the capture chose, and the lazy-load pass's (`appended`) what a
#: page appended after the article captured: neither is a box taken out of the
#: document, and each has its own record.
REMOVED_REASONS = ("consent", "noise", "overlay", "exclude")

#: The words outside links a box clean mode removed must have shown for the
#: removal to be a warning: a paragraph. A site's navigation, its footer's
#: links and a share bar are links; two reader comments held 506 words outside
#: them (docs/09 P146-1).
REMOVED_PROSE_WORDS = 50

#: How many boxes the log names; the `--report` lists every one.
LOGGED_REMOVALS = 8

#: Every box marked by one of `reasons`, measured as a reader saw it: its name,
#: the rule that marked it, the words it showed, those inside a link, and the
#: frames it held. Kept with each element, so `SETTLE_REMOVALS_JS` can ask
#: later which are still marked. Words are runs of letters and digits, with an
#: apostrophe inside one ("reader's") kept in it.
REMOVALS_JS = (
    r"""({reasons, selectors, words, exclude, consent}) => {"""
    + NOISE_RULES_JS
    + r"""
    const rules = selectors.length || words.length ? noiseRules(selectors, words) : new Map();
    const wanted = new Set(reasons);
    const named = element => {
        const cls = typeof element.className === 'string'
            ? element.className.trim().split(/\s+/)[0] : '';
        return element.localName + (element.id ? `#${element.id}` : cls ? `.${cls}` : '');
    };
    const matches = (element, selector) => {
        try { return element.matches(selector); } catch (error) { return false; }
    };
    const ruleOf = (element, reason) => {
        if (reason === 'noise') return rules.get(element) || '';
        if (reason === 'exclude') return exclude.find(selector => matches(element, selector)) || '';
        if (reason === 'consent') {
            for (const [vendor, names] of consent) {
                if (names.some(selector => matches(element, selector))) return vendor;
            }
        }
        return '';
    };
    const unrendered = new Set(['script', 'style', 'noscript', 'template']);
    const shown = new Map();
    const visible = element => {
        if (!shown.has(element)) {
            shown.set(element, element.checkVisibility({checkOpacity: true, checkVisibilityCSS: true}));
        }
        return shown.get(element);
    };
    const WORD = /[\p{L}\p{N}]+(?:['\u2019][\p{L}\p{N}]+)*/gu;
    const measure = scope => {
        let all = 0;
        let linked = 0;
        const walker = document.createTreeWalker(scope, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT, {
            acceptNode: node => node.nodeType === Node.TEXT_NODE ? NodeFilter.FILTER_ACCEPT
                : unrendered.has(node.localName) ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_SKIP,
        });
        for (let node = walker.nextNode(); node; node = walker.nextNode()) {
            const parent = node.parentElement;
            if (!parent || !visible(parent)) continue;
            const count = (node.data.match(WORD) || []).length;
            all += count;
            if (count && parent.closest('a[href]')) linked += count;
        }
        const frames = [scope, ...scope.querySelectorAll('iframe, frame')]
            .filter(element => element.matches('iframe, frame') && element.getClientRects().length > 0)
            .length;
        return {words: all, link_words: linked, frames};
    };
    // Beside the content region the capture chose, a box was left out by the
    // choice before any of these rules ran: clean mode's rules mark it again,
    // as `noise`, but the region's selector is its record (`content_selector`),
    // and the count this replaces left it out too.
    const root = document.querySelector('[data-webshot-root="true"]');
    const entries = [];
    for (const element of document.querySelectorAll('[data-webshot-hidden="true"]')) {
        const reason = element.getAttribute('data-webshot-hidden-by') || '';
        if (!wanted.has(reason) || (root && !root.contains(element))) continue;
        entries.push({element, name: named(element), reason, rule: ruleOf(element, reason), ...measure(element)});
    }
    return entries;
}"""
)

#: The boxes measured above that are still marked, without a marked box above
#: them: the outermost of the capture's removals, and none inside what another
#: rule left out (the content selector's, the lazy-load pass's), which has its
#: own record. A box the page took out of its document since is not named.
SETTLE_REMOVALS_JS = """entries => entries
    .filter(({element}) => element.isConnected
        && element.getAttribute('data-webshot-hidden') === 'true'
        && !(element.parentElement && element.parentElement.closest('[data-webshot-hidden="true"]')))
    .map(({element, ...box}) => box)"""


@dataclass(frozen=True, slots=True)
class RemovedBox:
    """A box the capture removed as not the document, as `--report` lists it."""

    #: `element#id` or `element.class`, as the other warnings name a box.
    name: str
    #: The mark's reason: `consent`, `noise`, `overlay` or `exclude`.
    reason: str
    #: What matched it: a noise selector or class-name word, a consent
    #: manager's name, an `--exclude` selector; empty for an overlay.
    rule: str = ""
    #: The words it showed as a reader saw it, and how many were in links.
    words: int = 0
    link_words: int = 0
    #: The frames it held that laid out a box. Their text is not counted.
    frames: int = 0

    @property
    def prose_words(self) -> int:
        """The words it showed outside links."""
        return self.words - self.link_words


@dataclass(frozen=True, slots=True)
class Removals:
    """The outermost boxes the capture removed, and why none could be named."""

    boxes: tuple[RemovedBox, ...] = ()
    #: Why the boxes could not be read, when they could not; empty otherwise.
    failure: str = ""


async def measure_removals(
    page: Page,
    *,
    noise_selectors: Sequence[str],
    noise_words: Sequence[str],
    exclude: Sequence[str],
) -> JSHandle:
    """Measure every box the capture marked to remove, before a stylesheet hides it.

    `noise_selectors` and `noise_words` are the rules clean mode ran (empty in
    faithful mode), so a box is named with the one that matched it. The
    answer stays in the page until `settle_removals` reads it.
    """
    return await page.evaluate_handle(
        REMOVALS_JS,
        {
            "reasons": list(REMOVED_REASONS),
            "selectors": list(noise_selectors),
            "words": list(noise_words),
            "exclude": list(exclude),
            "consent": [
                [vendor, list(selectors)]
                for vendor, selectors in CONSENT_MANAGERS.items()
            ],
        },
    )


async def settle_removals(measured: JSHandle) -> Removals:
    """The measured boxes still marked once the print decided what it shows."""
    try:
        answer: list[dict[str, Any]] = await measured.evaluate(SETTLE_REMOVALS_JS)
    except PlaywrightError as exc:
        return Removals(
            failure=str(exc).splitlines()[0] if str(exc) else type(exc).__name__
        )
    finally:
        try:
            await measured.dispose()
        except PlaywrightError:
            pass
    return Removals(
        boxes=tuple(
            RemovedBox(
                name=str(box["name"]),
                reason=str(box["reason"]),
                rule=str(box["rule"]),
                words=int(box["words"]),
                link_words=int(box["link_words"]),
                frames=int(box["frames"]),
            )
            for box in answer
        )
    )


def _possessive(name: str) -> str:
    return f"{name}'" if name.endswith("s") else f"{name}'s"


def _why(box: RemovedBox) -> str:
    """The rule that removed the box, as a phrase."""
    if box.reason == "noise":
        return f"matched by {box.rule}" if box.rule else "page furniture"
    if box.reason == "overlay":
        return "an overlay over the page"
    if box.reason == "consent":
        return (
            f"{_possessive(box.rule)} consent dialog"
            if box.rule
            else "a consent dialog"
        )
    return f"--exclude {box.rule}" if box.rule else "--exclude"


def _held(box: RemovedBox) -> str:
    """What the box showed, as a phrase."""
    if not box.words:
        held = "no text"
    else:
        held = f"{box.words:,} word{'' if box.words == 1 else 's'}"
        if box.link_words == box.words:
            held += ", all in links" if box.words > 1 else ", in a link"
        elif box.link_words:
            held += f", {box.link_words:,} in links"
    if box.frames:
        held += f", {box.frames} frame{'' if box.frames == 1 else 's'}"
    return held


def removed_elements_message(removals: Removals) -> str | None:
    """The log line naming what the capture removed, the most words first."""
    if removals.failure:
        return None
    boxes = sorted(removals.boxes, key=lambda box: -box.words)
    if not boxes:
        return None
    named = [
        f"{box.name} ({_why(box)}: {_held(box)})" for box in boxes[:LOGGED_REMOVALS]
    ]
    rest = boxes[LOGGED_REMOVALS:]
    if rest:
        words = sum(box.words for box in rest)
        named.append(
            f"and {len(rest)} more, with {words:,} word{'' if words == 1 else 's'}"
        )
    return f"Removed {len(boxes)} non-document element(s): {'; '.join(named)}."


def removed_text_warning(removals: Removals) -> str | None:
    """The manifest warning for boxes clean mode removed that showed prose.

    Furniture and overlays only: a consent dialog has its own warning, and
    what `--exclude` names is the user's choice.
    """
    prose = [
        box
        for box in removals.boxes
        if box.reason in ("noise", "overlay") and box.prose_words >= REMOVED_PROSE_WORDS
    ]
    if not prose:
        return None
    prose.sort(key=lambda box: -box.prose_words)
    one = len(prose) == 1
    named = "; ".join(
        f"{box.name} ({_why(box)}: {box.prose_words:,} words outside links)"
        for box in prose
    )
    return (
        f"Clean mode removed {len(prose)} {'box' if one else 'boxes'} as page "
        f"chrome that showed text outside links, so the PDF and the bundle lack "
        f"{'it' if one else 'them'}: {named}. If that text is the page's "
        "content, such as reader comments, --mode faithful keeps it."
    )


def removals_failure_message(removals: Removals) -> str | None:
    """The manifest warning for removals that could not be named."""
    if not removals.failure:
        return None
    return (
        "The elements the capture removed could not be named, so neither the "
        f"log nor the report lists them: {removals.failure}."
    )
