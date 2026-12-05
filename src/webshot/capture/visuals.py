"""Harvest the visuals a page renders, and read the text inside them.

This is one of the modules docs/01-scope.md calls audit-confirmed unique
value: screenshotting each visible image, SVG, canvas, video frame, iframe and
CSS background, rasterizing canvases so pagination cannot drop them, and
feeding every asset through OCR so text that exists only as pixels still
reaches the bundle and the PDF's text layer.
"""

from __future__ import annotations

import asyncio
import base64
import functools
import re
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import FrameLocator, Locator, Page

from ..bundle.publish import sha256_file
from ..errors import OcrUnavailableError
from ..ocr.engine import OcrEngine, OcrRecognitionError, OCRResult
from .media_controls import SETTLE_INSIDE_SCRIPT
from .prepare import OCR_TEXT_DECLARATIONS
from .session import renderer_crashed
from .snapshot import FLAT_TREE_JS, HARVEST_MARKERS, READING_ORDER_JS

VISUAL_SELECTOR = "img, svg, canvas, video, [role='img'], iframe, [data-webshot-background-asset='true']"
OCR_PDF_PREFIX = "Text recognized within visual asset"

#: The mean confidence, 0 to 100, an engine must give a reading for it to go
#: into the PDF's text layer. A watch page's headshot was read as "me)" at 30,
#: a podcast icon as "(9)" at 59, a playlist card as "~~ rib 5 @) 173
#: episodes" at 58, and a video frame as "ra . > 0:00 4) Ls ." at 57; every
#: chart and label the golden corpus reads is at 96 or 97. A search of the PDF
#: found the readings that were not words, and an index read them as the
#: page's text. Below this they stay in assets.json and the reading surfaces,
#: where each carries its confidence, and a warning names them (docs/09
#: P135-7).
OCR_LAYER_MIN_CONFIDENCE = 70.0

#: An image no wider and no taller than this, in CSS px, is the size of an
#: icon or an avatar, and its reading stays out of the PDF's text layer
#: whatever the engine's confidence. A watch page's channel avatar, 36 by 36
#: px, was read at 72.63 as a stray token and the channel's name, which the
#: page prints beside it, and another's, 64 by 64 px, at 80.99, so a search of
#: the PDF found the name twice (docs/09 P150-4). 64 is the larger of the two;
#: the 112 by 64 px thumbnails beside them, whose readings were words, are
#: wider.
OCR_LAYER_ICON_SIZE = 64.0

#: A reading with fewer letters and digits than this, in all, stays out of the
#: PDF's text layer whatever the engine's confidence: "Bu" at 83.28 from a
#: video's thumbnail, and P135-7's "me)" and "(9)". Counted in characters,
#: not in dictionary words: a word list would depend on the OCR language and
#: is not WebShot's to ship, and a line in a script written without spaces
#: would count as one word (docs/09 P150-4). 4 is one more than the longest
#: stray token measured.
OCR_LAYER_MIN_CHARACTERS = 4

#: `BASE_PRINT_CSS`'s rule for recognized text, for an element it cannot reach.
OCR_TEXT_STYLE = "; ".join(OCR_TEXT_DECLARATIONS)

#: Clean every tree the page can reach, then list its visuals in reading order.
#:
#: The trees are the snapshot's: the top document, each open shadow root, and
#: the document of each frame the page can script, recursively. Visuals were
#: looked for in the top document only, so an image, chart or canvas in any of
#: the others had no asset, no OCR and no warning, while the snapshot carried
#: its alt text and the PDF printed it (docs/09 P16-9).
#:
#: The page's own copies of `HARVEST_MARKERS` go from every tree first, hidden
#: frames included, because the snapshot trusts ours wherever it walks. The
#: list then follows `READING_ORDER_JS`, the walk `HEADING_JS` makes, so a
#: visual's `nearby_heading` is the heading every other stage would give it.
#: On a page with no shadow root or frame, that order and those headings are
#: what `document.querySelectorAll` gave before. Each frame entered gets a
#: `data-webshot-frame-index`, which is how Python reaches into it.
HARVEST_JS = """({selector, owned}) => {
    const flat = __FLAT_TREE__;
    const inOrder = __READING_ORDER__;
    const trees = flat.trees(document);
    for (const tree of trees) {
        for (const attribute of owned) {
            for (const element of tree.querySelectorAll(`[${attribute}]`)) {
                if (attribute === 'data-webshot-ocr-text') element.remove();
                else element.removeAttribute(attribute);
            }
        }
    }
    for (const tree of trees) {
        const scope = tree.nodeType === Node.DOCUMENT_NODE ? tree.body : tree;
        if (!scope) continue;
        for (const element of scope.querySelectorAll('*')) {
            const style = element.ownerDocument.defaultView.getComputedStyle(element);
            if (style.backgroundImage && style.backgroundImage !== 'none') {
                const rect = element.getBoundingClientRect();
                if (rect.width >= 32 && rect.height >= 24) {
                    element.setAttribute('data-webshot-background-asset', 'true');
                }
            }
        }
    }
    const visuals = [];
    let frames = 0;
    inOrder((node, heading, chain) => {
        if (node.matches(selector)) visuals.push({element: node, frames: chain, heading: heading.text});
        return false;
    }, (frame, body, chain) => {
        const key = String(frames);
        frames += 1;
        frame.setAttribute('data-webshot-frame-index', key);
        return [...chain, key];
    });
    visuals.forEach((visual, index) => {
        visual.element.setAttribute('data-webshot-visual-index', String(index));
    });
    return visuals.map(({frames, heading}) => ({frames, heading}));
}""".replace("__FLAT_TREE__", FLAT_TREE_JS).replace(
    "__READING_ORDER__", READING_ORDER_JS
)

#: Every scroll position a screenshot could move, in every tree: each
#: document's window, and each element with more content than box. Playwright
#: scrolls whatever it photographs into view, and Chromium prints a scrolling
#: box, and a frame, as they stand. So a chart below a box's fold left the box
#: printing its bottom, and a visual in a frame left the frame printing
#: wherever that visual was (docs/09 P16-9, P16-12). Kept as live references,
#: not markers, for `RESTORE_SCROLL_JS` to put back.
SCROLL_POSITIONS_JS = """() => {
    const flat = __FLAT_TREE__;
    const saved = [];
    for (const tree of flat.trees(document)) {
        const view = tree.nodeType === Node.DOCUMENT_NODE ? tree.defaultView : null;
        if (view) saved.push({view, x: view.scrollX, y: view.scrollY});
        for (const element of tree.querySelectorAll('*')) {
            if (element.scrollHeight > element.clientHeight
                    || element.scrollWidth > element.clientWidth) {
                saved.push({element, left: element.scrollLeft, top: element.scrollTop});
            }
        }
    }
    return saved;
}""".replace("__FLAT_TREE__", FLAT_TREE_JS)

#: Put back what `SCROLL_POSITIONS_JS` saved, and count what would not go back.
#:
#: `instant`, because `scrollTo(x, y)` and `scrollTop =` obey the page's
#: `scroll-behavior`, and on a page that sets `smooth` they only start an
#: animation. The restore then returned with every box where the harvest had
#: left it, and from the second capture in a process, when the extraction no
#: longer pays docling's start-up, the PDF printed 62 to 82 ms later with the
#: boxes partway back: neither the box's top sentence nor its bottom one
#: (docs/09 P39). The function hands back a count, never the promise Chromium
#: 153's scroll methods return, so `evaluate` does not wait on a scroll
#: (docs/09 P34).
#:
#: Read back, because a scroll that did not take raised nothing, and counting
#: only what raised reported a clean restore of boxes that were still
#: scrolled. A box or frame the page has removed since prints nowhere, so it
#: is not counted. Inside a removed frame an element is still connected, to
#: a document that no longer has a window.
RESTORE_SCROLL_JS = """saved => {
    let failed = 0;
    for (const entry of saved) {
        try {
            if (entry.view) {
                const view = entry.view;
                if (view.closed) continue;
                if (view.scrollX !== entry.x || view.scrollY !== entry.y) {
                    view.scrollTo({left: entry.x, top: entry.y, behavior: 'instant'});
                    if (view.scrollX !== entry.x || view.scrollY !== entry.y) failed += 1;
                }
            } else {
                const element = entry.element;
                if (!element.isConnected || !element.ownerDocument.defaultView) continue;
                if (element.scrollLeft !== entry.left || element.scrollTop !== entry.top) {
                    element.scrollTo({left: entry.left, top: entry.top, behavior: 'instant'});
                    if (element.scrollLeft !== entry.left || element.scrollTop !== entry.top) {
                        failed += 1;
                    }
                }
            }
        } catch {
            failed += 1;
        }
    }
    return failed;
}"""


def _scope(page: Page, frames: Sequence[str]) -> Page | FrameLocator:
    """The page, or the frame the harvest numbered, one frame at a time."""
    scope: Page | FrameLocator = page
    for key in frames:
        scope = scope.frame_locator(f"[data-webshot-frame-index='{key}']")
    return scope


#: The harvest's own test, for the candidates past `--max-assets`, which are
#: only counted: what Playwright's `is_visible` checks (`checkVisibility()`,
#: `visibility: visible`, a box) and the 32 by 24 floor. One call per frame,
#: because checking them one at a time, two round trips each, made a page of
#: 1,000 images take 13 seconds to harvest where it took 5 (docs/09 P20-3).
COUNT_SHOWN_FROM_JS = """(elements, first) => elements.filter(element => {
    if (Number(element.getAttribute('data-webshot-visual-index')) < first) return false;
    const style = element.ownerDocument.defaultView.getComputedStyle(element);
    // No box of its own, so `bounding_box` would have none either.
    if (style.display === 'contents') return false;
    if (!element.checkVisibility() || style.visibility !== 'visible') return false;
    const rect = element.getBoundingClientRect();
    return rect.width >= 32 && rect.height >= 24;
}).length"""


async def _count_shown_from(
    page: Page, found: Sequence[dict[str, Any]], first: int
) -> tuple[int, list[str]]:
    """How many candidates from `first` on are visual assets, and any failure."""
    chains = list(dict.fromkeys(tuple(visual["frames"]) for visual in found[first:]))
    shown, problems = 0, []
    for chain in chains:
        try:
            shown += await (
                _scope(page, chain)
                .locator("[data-webshot-visual-index]")
                .evaluate_all(COUNT_SHOWN_FROM_JS, first)
            )
        except PlaywrightError as exc:
            problems.append(str(exc).splitlines()[0])
    return shown, problems


#: How long the harvest waits for a visual it has just found. Every call on a
#: locator waits for its element, by default for the context's whole
#: operation timeout (300 s), and one the page has removed since (an ad slot
#: refilled, an ad frame reloaded) never comes back: a news page's capture
#: sat in this loop for more than seven minutes, five minutes per vanished
#: visual (docs/09 P23-2). An element still on the page resolves at once.
FOUND_ELEMENT_TIMEOUT_MS = 5_000


def _locate(page: Page, frames: Sequence[str], index: int) -> Locator:
    """The visual the harvest numbered `index`, inside the frames it named.

    A CSS locator already crosses open shadow roots, and a frame locator is the
    only way into a frame's document.
    """
    return _scope(page, frames).locator(f"[data-webshot-visual-index='{index}']")


async def _gone(element: Locator) -> bool:
    """Whether the page no longer holds the visual: `count` does not wait."""
    try:
        return await element.count() == 0
    except PlaywrightError:
        # Its frame is gone too.
        return True


@dataclass(slots=True)
class VisualAsset:
    id: str
    file: str
    kind: str
    width: float
    height: float
    alt: str = ""
    aria_label: str = ""
    title: str = ""
    caption: str = ""
    source_url: str = ""
    nearby_heading: str = ""
    ocr: OCRResult = field(default_factory=OCRResult)
    sha256: str = ""
    #: For an iframe, which path its content took (docs/04-spec.md §5.6):
    #: `dom` when the snapshot read its document into content.html, so OCR here
    #: repeats text the bundle already has, and `screenshot` when this asset is
    #: all the bundle holds of it. None on every other kind. The harvest runs
    #: before the snapshot and records `screenshot`, which is what it took;
    #: `snapshot.with_frame_content` sets `dom` for a frame that was read.
    frame_content: Literal["dom", "screenshot"] | None = None


def _left_out(asset: VisualAsset) -> Literal["doubted", "icon", "fragment"] | None:
    """Why an asset's reading stays out of the PDF's text layer, or None when
    it goes in. Tried in this order, so an asset is named for the first only:

    - `doubted`: its engine gave a mean confidence under
      `OCR_LAYER_MIN_CONFIDENCE` (docs/09 P135-7). A reading with no
      confidence reported is not doubted;
    - `icon`: the image is no larger than `OCR_LAYER_ICON_SIZE` either way;
    - `fragment`: the reading holds fewer than `OCR_LAYER_MIN_CHARACTERS`
      letters and digits (P150-4).
    """
    result = asset.ocr
    if not result.text:
        return None
    if result.confidence is not None and result.confidence < OCR_LAYER_MIN_CONFIDENCE:
        return "doubted"
    if asset.width <= OCR_LAYER_ICON_SIZE and asset.height <= OCR_LAYER_ICON_SIZE:
        return "icon"
    if sum(character.isalnum() for character in result.text) < OCR_LAYER_MIN_CHARACTERS:
        return "fragment"
    return None


#: The asset list `doubtful_text_message` writes, each entry's confidence in
#: group 2. The golden harness masks those figures with it (P7-13): they are
#: the recognizer's, and move with the Tesseract build as its words do. It sits
#: beside the writer so a change to the wording cannot leave the mask behind.
DOUBTFUL_TEXT_LIST_RE = re.compile(
    r"(is not in the PDF's text layer: )([^.\n\"\\]*)(\. The OCR engine's mean)"
)
DOUBTFUL_TEXT_CONFIDENCE_RE = re.compile(r"(\()(\d+)(%\))")


def doubtful_text_message(assets: Sequence[VisualAsset]) -> str:
    """The manifest warning for the readings kept out of the PDF's text layer."""
    named = ", ".join(f"{asset.id} ({asset.ocr.confidence:.0f}%)" for asset in assets)
    one = len(assets) == 1
    return (
        f"The text recognized in {'a visual asset' if one else f'{len(assets)} visual assets'}"
        f" is not in the PDF's text layer: {named}. The OCR engine's mean "
        f"confidence in {'it' if one else 'each'} was under "
        f"{OCR_LAYER_MIN_CONFIDENCE:.0f}%, as it is in a reading of a photograph "
        "or an icon rather than of words, which a search of the PDF would find "
        "as the page's text. assets.json keeps "
        f"{'it' if one else 'each'} with its confidence."
    )


def left_out_text_message(
    left_out: Sequence[tuple[VisualAsset, Literal["icon", "fragment"]]],
) -> str:
    """The manifest warning for the readings kept out of the PDF's text layer
    for the image's size or the reading's length, in the assets' order, each
    with its reason (docs/09 P150-4)."""
    named = ", ".join(
        f"{asset.id} ({asset.width:.0f} by {asset.height:.0f} px)"
        if reason == "icon"
        else f"{asset.id} (under {OCR_LAYER_MIN_CHARACTERS} letters and digits)"
        for asset, reason in left_out
    )
    count = len(left_out)
    one = count == 1
    size = f"{OCR_LAYER_ICON_SIZE:.0f}"
    return (
        f"The text recognized in {'a visual asset' if one else f'{count} visual assets'}"
        f" is not in the PDF's text layer: {named}. The reading of an image no "
        f"larger than {size} by {size} px, the size of an icon or an avatar, and a "
        f"reading of fewer than {OCR_LAYER_MIN_CHARACTERS} letters and digits are "
        "left out, because a search of the PDF would find them as the page's text: "
        "an avatar's reading repeats the name printed beside it, and a few letters "
        "read from a picture are not words in it. assets.json keeps "
        f"{'it' if one else 'each'}."
    )


async def capture_visual_assets(
    page: Page,
    assets_directory: Path,
    *,
    max_assets: int,
    ocr: bool,
    ocr_language: str,
    ocr_psm: int,
    engine: OcrEngine,
    #: When true, a recognizer that cannot run — or runs and fails — ends the
    #: capture rather than adding a warning. Passed in rather than inferred:
    #: `--require-ocr` is the caller's promise about what the deliverable must
    #: contain, and this function is where the promise is either kept or
    #: quietly broken (docs/09 P8-44).
    require_ocr: bool = False,
) -> tuple[list[VisualAsset], list[str], int]:
    """Save the visuals the page shows, and say what was left out.

    Returns the saved assets, the warnings, and how many visuals the bundle
    does not hold although the page may show them: those past `--max-assets`,
    and those whose capture failed. A failure can come before the element was
    judged visible, so it is counted rather than assumed hidden. The
    empty-capture check reads this, because "no image" is false of a page
    whose pictures were capped away (docs/09 P22-2).
    """
    assets_directory.mkdir(parents=True, exist_ok=True)
    warnings: list[str] = []
    assets: list[VisualAsset] = []

    found: list[dict[str, Any]] = await page.evaluate(
        HARVEST_JS, {"selector": VISUAL_SELECTOR, "owned": list(HARVEST_MARKERS)}
    )
    positions = await page.evaluate_handle(SCROLL_POSITIONS_JS)
    # Asked once rather than once per asset (whether the engine can run here is
    # a property of the environment), and only once there is something to
    # recognize: starting RapidOCR means loading three ONNX models, which a
    # page with no visual assets should not pay for. Off the event loop for the
    # same reason, since the browser connection is live around it.
    unavailable: str | None = None
    asked = False
    #: Visuals the page shows that the cap left out. Counted, not just noticed:
    #: the warning says how many (docs/09 P20-3).
    over_cap = 0
    #: Why the candidates past the cap in a frame could not be counted.
    uncounted: list[str] = []
    #: Candidates whose capture raised, shown or not.
    capture_failures = 0
    #: Assets whose reading is kept out of the PDF's text layer, by reason.
    doubtful: list[VisualAsset] = []
    trimmed: list[tuple[VisualAsset, Literal["icon", "fragment"]]] = []

    for index in range(len(found)):
        element = _locate(page, found[index]["frames"], index)
        try:
            # The cap counts visuals the page shows, so a candidate is judged
            # before it takes a place. Capping the candidate list instead let
            # hidden and icon-sized elements fill every place and dropped the
            # visuals after them (docs/09 P20-3).
            if not await element.is_visible():
                continue
            box = await element.bounding_box(timeout=FOUND_ELEMENT_TIMEOUT_MS)
            if not box or box["width"] < 32 or box["height"] < 24:
                continue
            if len(assets) >= max_assets:
                past, uncounted = await _count_shown_from(page, found, index + 1)
                over_cap = 1 + past
                break
            if ocr and not asked:
                asked = True
                unavailable = await asyncio.to_thread(
                    functools.partial(engine.unavailable_reason, language=ocr_language)
                )
                if unavailable:
                    # Missing recognition degrades the capture to a manifest
                    # warning; it never fails it (docs/04-spec.md §5.7),
                    # unless the caller said it must not, in which case this
                    # is the failure `--require-ocr` names.
                    if require_ocr:
                        raise OcrUnavailableError(
                            f"{unavailable} --require-ocr was given, so missing "
                            "recognition is a failure rather than a warning."
                        )
                    warnings.append(unavailable)
            recognize = ocr and unavailable is None
            metadata = await element.evaluate(
                """element => {
                    const figure = element.closest('figure');
                    return {
                        kind: element.tagName.toLowerCase(),
                        alt: element.getAttribute('alt') || '',
                        ariaLabel: element.getAttribute('aria-label') || '',
                        title: element.getAttribute('title') || '',
                        caption: figure?.querySelector('figcaption')?.innerText?.trim() || '',
                        sourceUrl: element.currentSrc || element.src || element.getAttribute('src') || (getComputedStyle(element).backgroundImage !== 'none' ? getComputedStyle(element).backgroundImage : '')
                    };
                }""",
                timeout=FOUND_ELEMENT_TIMEOUT_MS,
            )
            asset_id = f"asset-{len(assets) + 1:03d}"
            image_path = assets_directory / f"{asset_id}.png"
            rendered_canvas = ""
            still_loading = False
            if metadata["kind"] == "canvas":
                rendered_canvas = await element.evaluate(
                    "canvas => canvas.toDataURL('image/png')",
                    timeout=FOUND_ELEMENT_TIMEOUT_MS,
                )
                _, encoded = rendered_canvas.split(",", 1)
                image_path.write_bytes(base64.b64decode(encoded))
            else:
                # A load can end after the prepare stage settled the
                # page's videos, and start a spinner's last turn (P66, P67).
                still_loading = await element.evaluate(
                    SETTLE_INSIDE_SCRIPT, timeout=FOUND_ELEMENT_TIMEOUT_MS
                )
                await element.screenshot(
                    path=image_path,
                    animations="disabled",
                    caret="hide",
                    scale="device",
                    timeout=30_000,
                )
            ocr_result = OCRResult()
            if recognize:
                try:
                    ocr_result = await engine.recognize(
                        image_path, language=ocr_language, psm=ocr_psm
                    )
                except (
                    OcrRecognitionError,
                    RuntimeError,
                    OSError,
                    subprocess.TimeoutExpired,
                ) as exc:
                    # Same rule one level down. The preflight asks whether the
                    # engine *can* run; this is what happens when it could and
                    # then did not, and under `--require-ocr` swallowing it
                    # produced a successful capture with no recognized text —
                    # which is the outcome the flag exists to prevent
                    # (docs/09 P8-44). Each bridge raises its engine's failure
                    # as `OcrRecognitionError`: RapidOCR's own errors are none
                    # of the other three, and one unreadable image ended the
                    # capture (P90). It is a RuntimeError too, named here so
                    # the contract is read where it is kept.
                    if require_ocr:
                        raise OcrUnavailableError(
                            f"OCR failed for {asset_id}: {exc} --require-ocr "
                            "was given, so this is a failure rather than a "
                            "warning."
                        ) from exc
                    warnings.append(f"OCR failed for {asset_id}: {exc}")

            asset = VisualAsset(
                id=asset_id,
                file=f"assets/{image_path.name}",
                kind=metadata["kind"],
                width=round(box["width"], 2),
                height=round(box["height"], 2),
                alt=metadata["alt"],
                aria_label=metadata["ariaLabel"],
                title=metadata["title"],
                caption=metadata["caption"],
                source_url=metadata["sourceUrl"],
                nearby_heading=found[index]["heading"],
                ocr=ocr_result,
                sha256=sha256_file(image_path),
                frame_content="screenshot" if metadata["kind"] == "iframe" else None,
            )
            # No warning for an iframe here. Every iframe had one, saying its
            # content "may only be available through the screenshot", which a
            # frame the snapshot reads is not. Only the snapshot, which runs
            # after this, knows which frames it could not read, and
            # `unread_text_warnings` names each of those with this asset's id
            # (docs/09 P16-7).

            description_parts = [
                part
                for part in (asset.alt, asset.aria_label, asset.caption, asset.title)
                if part
            ]
            if ocr_result.text:
                description_parts.append(f"{OCR_PDF_PREFIX}: {ocr_result.text}")
            description = " | ".join(dict.fromkeys(description_parts))[:4000]
            left_out = _left_out(asset)
            await element.evaluate(
                """(element, data) => {
                    element.setAttribute('data-webshot-asset-id', data.id);
                    if (data.description) {
                        if (element.tagName === 'IMG' && !element.getAttribute('alt')) {
                            element.setAttribute('alt', data.description);
                        }
                        if (!element.getAttribute('aria-label')) element.setAttribute('aria-label', data.description);
                        else if (!element.getAttribute('aria-description')) element.setAttribute('aria-description', data.description);
                    }
                    if (data.ocrText) {
                        const span = document.createElement('span');
                        span.setAttribute('data-webshot-ocr-text', 'true');
                        span.textContent = data.ocrText;
                        // The print stylesheet that keeps this in the text
                        // layer and off the page is the top document's, and
                        // reaches no shadow root and no other document.
                        let top = null;
                        try { top = window.top.document; } catch {}
                        if (element.getRootNode() !== top) span.setAttribute('style', data.ocrStyle);
                        element.insertAdjacentElement('afterend', span);
                        // The layer spans its containing block from the top of
                        // the picture's line, so pictures side by side, or in
                        // one flex or grid box, put theirs over each other: a
                        // text reader read "...asset asset-012:" and then
                        // "asset-013: arXiv", the two labels' words dealt out
                        // by where each starts (docs/09 P157-4). One that would
                        // lie over another's, or within a pixel of it, joins
                        // that one as its next sentence. A flex or grid box
                        // places them all at its start whatever the width, and
                        // pictures on one line at this width share no line at
                        // a narrower one that they did not share here.
                        const box = span.getBoundingClientRect();
                        for (const other of span.getRootNode().querySelectorAll('[data-webshot-ocr-text="true"]')) {
                            if (other === span) continue;
                            const near = other.getBoundingClientRect();
                            if (near.left < box.right && box.left < near.right
                                && near.top < box.bottom + 1 && box.top < near.bottom + 1) {
                                other.textContent += ' ' + data.ocrText;
                                span.remove();
                                break;
                            }
                        }
                    }
                    if (data.renderedCanvas && element.tagName === 'CANVAS') {
                        const image = document.createElement('img');
                        image.src = data.renderedCanvas;
                        image.width = element.width;
                        image.height = element.height;
                        image.className = element.className;
                        // The placeholder alt is for the PDF's structure
                        // tree. The marker says it is WebShot's, so the
                        // snapshot does not carry it as page text (P20-1).
                        image.setAttribute('data-webshot-rendered-canvas', data.description ? 'true' : 'placeholder');
                        image.setAttribute('data-webshot-asset-id', data.id);
                        image.setAttribute('alt', data.description || 'Rendered canvas visual');
                        if (data.description) image.setAttribute('aria-label', data.description);
                        if (data.description) image.setAttribute('aria-description', data.description);
                        element.replaceWith(image);
                    }
                }""",
                {
                    "id": asset_id,
                    "description": description,
                    # One line: lines of 0.1px text sit 0.1px apart, and a
                    # text reader took two or three of them for one, the
                    # words of each in turn by where they start, the label's
                    # among the picture's ("STATE Text recognized AT
                    # within"), and PDFium took them letter by letter
                    # (docs/09 P135-4).
                    "ocrText": f"{OCR_PDF_PREFIX} {asset_id}: "
                    + " ".join(ocr_result.text.split())
                    if ocr_result.text and left_out is None
                    else "",
                    "renderedCanvas": rendered_canvas,
                    "ocrStyle": OCR_TEXT_STYLE,
                },
                timeout=FOUND_ELEMENT_TIMEOUT_MS,
            )
            # Listed only now that the page carries its id. Listed before
            # this step, a visual the page removed after its screenshot was
            # both a saved asset and a failure, with nothing in the page or
            # the snapshot pointing at it (docs/09 P23-2).
            assets.append(asset)
            if left_out == "doubted":
                doubtful.append(asset)
            elif left_out is not None:
                trimmed.append((asset, left_out))
            if asset.kind == "video" and still_loading:
                # Not "its current visual frame": the image is of the browser
                # waiting for one, at whatever angle its spinner had reached,
                # so two captures of the same page can differ (docs/09 P67).
                warnings.append(
                    f"{asset_id} is a video that was still loading when it was captured, so its image shows the browser's loading indicator rather than a frame of the video, and can differ between captures; temporal and audio content require a source transcript or separate media processing."
                )
            elif asset.kind == "video":
                warnings.append(
                    f"{asset_id} is a video. Its current visual frame was preserved; temporal and audio content require a source transcript or separate media processing."
                )
        except PlaywrightError as exc:
            # Not a visual's failure: every call after a crash fails, and each
            # was read as a picture the page had removed (docs/09 P23-8).
            if renderer_crashed(page, exc):
                raise
            capture_failures += 1
            (assets_directory / f"asset-{len(assets) + 1:03d}.png").unlink(
                missing_ok=True
            )
            if await _gone(element):
                warnings.append(
                    f"Visual element {index + 1} was removed by the page while it "
                    "was being captured, so it is in neither the PDF nor the bundle."
                )
            else:
                warnings.append(f"Could not capture visual element {index + 1}: {exc}")
    if doubtful:
        warnings.append(doubtful_text_message(doubtful))
    if trimmed:
        warnings.append(left_out_text_message(trimmed))
    if over_cap:
        # "At least" when a frame could not be counted: the number is then a
        # floor, and saying it plainly would make it read as the total.
        floor = "at least " if uncounted else ""
        warnings.append(
            f"The page shows {floor}{over_cap} more visual "
            f"asset{'' if over_cap == 1 else 's'} than the limit of {max_assets} "
            f"(--max-assets); {'it was' if over_cap == 1 else 'they were'} not "
            "captured."
        )
    if uncounted:
        warnings.append(
            f"The visuals past --max-assets in {len(uncounted)} frame"
            f"{'' if len(uncounted) == 1 else 's'} could not be counted: "
            f"{uncounted[0]}"
        )
    try:
        failed = await positions.evaluate(RESTORE_SCROLL_JS)
        problem = f"{failed} would not move" if failed else ""
    except PlaywrightError as exc:
        problem = f"the restore failed: {exc}"
    finally:
        await positions.dispose()
    if problem:
        warnings.append(
            "Scroll positions moved while capturing visual assets were not all "
            f"put back ({problem}), so a scrolling box or a frame may print "
            "scrolled to a visual rather than where the page had it."
        )
    return assets, warnings, over_cap + capture_failures
