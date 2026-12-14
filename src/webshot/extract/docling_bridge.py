"""The docling bridge: sanitized snapshot HTML in, WebShot's own types out.

This is the ONLY module allowed to import docling (CONTRIBUTING rule 1) — a
`DoclingDocument` never crosses this file's boundary.  Everything downstream
receives plain strings, grids, and `ChunkSeed` records.

Three upstream facts shape this file, all verified against the pinned
versions rather than assumed (docs/09 S3 and the Phase 2 corrections):

- The top-level `DocumentConverter` eagerly imports the PDF backend and
  crashes on slim installs, so the conversion drives `HTMLDocumentBackend`
  directly (docs/09 S3 — mandated in docs/02).
- The backend emits a `title` item for the document's `<title>` tag as well as
  for `<h1>`.  The bridge feeds it a title-less copy of the snapshot, so the
  published document has one title per heading that actually appeared on the
  page.  docling-slim 2.121 also dropped `<table><caption>` text entirely;
  2.130 keeps it.  The bridge still attaches any caption the backend did not,
  and warns only about a caption that reached neither (docs/09 P10-19), so no
  caption vanishes silently and none is reported lost when it was kept.
- The backend does not record image URIs on `PictureItem`s, so pictures are
  matched to harvested assets by document order, with a hard count check —
  a mismatch raises rather than mis-attributing OCR text.
- Until docling-slim 2.147 the backend stripped every text node, and until
  docling-core 2.106 the serializers joined the parts of an inline group with
  a space, so "H<sub>0</sub>" reached every text surface as "H 0" and
  "un<b>break</b>able" as "un break able"; the bridge carried each join
  through the backend as a marker character (docs/09 P14-56, P48). Now each
  run keeps the whitespace the source has at its edges, the inline
  whitespace contract of docling-core's schema 1.11, and the serializers join
  runs with nothing between, so text the markup runs together is one word.
  The page does not always draw it so: a span's margins, a link's icon, a box
  of its own or an image keep apart two texts that touch in the markup. The
  bridge writes the space the page shows there before the backend reads the
  page: at an edge the snapshot measured drawn apart, at a span's edge it
  did not measure (P70), and beside a box, an image or a control. It writes
  one too where the backend would lose the page's own: a line ending it
  skips between two elements, and a space only a hidden element holds. So
  each run of `content.json` carries what the page shows at its edges
  (docs/09 P131).
- docling-slim 2.149 hangs a picture's caption under its picture, inside
  the list or block the picture stands in. The caption, often made of an
  image's alt text, which no text of the page holds, is no part of that
  block: it is decided by its own text, as it was when it hung off the
  body. And since 2.147 a `<figcaption>` of only whitespace is a caption to
  the backend, which no longer captions its figure with the image's alt
  text, so the bridge takes that whitespace out first (docs/09 P131).
- The backend makes no item of an `<li>` with no text of its own, so a list
  that item holds hangs straight off the outer list, the item has no line in
  content.md, and an ordered list given a start number counts the items after
  it one short. A marker character stands in for the item's text until
  the document is built (docs/09 P45). A picture or a table that is all an
  item holds was dropped with it, from every surface (docs/09 P52).
- The backend reads a `<pre>` in a list item into the item's line with its
  whitespace joined, and docling-core indents only the first line of a list
  item's child, so an item's code reached content.md as one line. The bridge
  extends the backend to read it as a block of code under the item, and the
  serializers to write each of its lines inside the item (docs/09 P50).
- The backend files a `<footer>`'s content on the furniture layer, then puts
  a heading inside one, and the rest of that footer, on the body layer. The
  conversion runs through a subclass that files everything the backend made
  inside a footer on the furniture layer (docs/09 P65).
- The backend writes each `<br>` as a private-use character while it parses
  and turns it back into a line break only in a paragraph's or a cell's text,
  so a list item, heading, caption or `<pre>` with a `<br>` carried U+E000
  into every text surface, and an item or caption with nothing else in it
  was made where an empty one is not. The bridge takes out the `<br>` of an
  element with no text before the backend reads it, and writes every other
  one out as the backend reads whitespace there (docs/09 P56).
- The backend strips and space-joins the text nodes of a `<pre>`, so
  highlighted code, every token an element, lost its indentation and most of
  its lines, and docling-core fences code with three backticks whatever it
  holds. The bridge reads a `<pre>`'s text as the page lays it out, and fences
  it with more backticks than any run in the code (docs/09 P55).
- docling-core writes what a list item holds after the item's line, at the
  margin, so a CommonMark reader took a picture's caption for more of the
  item's text and a table for a paragraph of pipes (docs/09 P61).
- The backend reads a description-list term (`<dt>`) for its text alone and
  never visits what it holds, so a picture, a table or a list in a term was
  dropped from every surface. The conversion drives a subclass of the backend
  that visits a term as the backend visits a list item, and a term with no
  text of its own takes that marker character as a list item does
  (docs/09 P60).
- docling-slim 2.132's backend read only a description list's own `<dt>` and
  `<dd>` children, so a `<div>` grouping a term with its descriptions, which
  HTML allows, dropped the terms and descriptions it held from every surface.
  2.137's reads through such a `<div>`, a hidden one too. A subclass of the
  backend keeps a hidden group out, and takes the `<div>`s away where the
  backend does not read through them (docs/09 P72).
- The backend reads a description (`<dd>`) whose own child is a description
  list for that list alone, hanging it off the term, so the description's
  text was dropped from every surface, and with no term the list too. A
  further subclass reads such a description as any other wherever that
  loses something (docs/09 P73).
- The backend keeps a link's target that is not an absolute URL as a `Path`,
  and docling-core writes it as `Path.as_posix()`. A path is not a URL:
  `docs/` lost its slash and `./a` its `./` on every platform, and on Windows
  `//host/x`, an address naming a host, was read as a network share and
  written `//host/x/`. A subclass gives the backend a path that is written
  as the page wrote it (docs/09 P92).
"""

from __future__ import annotations

import json
import re
import warnings
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from enum import IntEnum
from functools import cache
from html.parser import HTMLParser
from io import BytesIO
from pathlib import Path, PurePath
from typing import TYPE_CHECKING, Any, TypeVar

from ..bundle.publish import dump_json
from ..capture.snapshot import (
    DISPLAY_ATTRIBUTE,
    INLINE_TAGS,
    MATH_ATTRIBUTE,
    MEASURED_INLINE_TAGS,
    QUOTATION_MARKS,
    QUOTES_ATTRIBUTE,
    TITLE_ELEMENT_RE,
    TOUCH_ATTRIBUTE,
)
from ..capture.visuals import VisualAsset
from ..errors import BundleBuildError

if TYPE_CHECKING:
    from docling_core.transforms.serializer.markdown import MarkdownDocSerializer

_Item = TypeVar("_Item")
_Fact = TypeVar("_Fact")
_Serializer = TypeVar("_Serializer", bound="MarkdownDocSerializer")


@dataclass(frozen=True, slots=True)
class ChunkSeed:
    """One chunker output, before size-splitting: WebShot's type, not docling's."""

    text: str
    headings: tuple[str, ...]
    doc_items: tuple[str, ...]
    kind: str  # "text" | "table" | "figure"


@dataclass(slots=True)
class ExtractionResult:
    """Everything EXTRACT hands the bundle writer, in plain types."""

    document_json: str
    markdown: str
    text: str
    doctags: str
    tables: list[list[list[str]]] = field(default_factory=list)
    chunk_seeds: list[ChunkSeed] = field(default_factory=list)
    item_count: int = 0
    picture_count: int = 0
    #: The harvested assets attached to a picture in the document's body, whose
    #: OCR text therefore reached content.md, content.txt and chunks.jsonl.
    #: Empty when the count check skipped attachment, which `warnings` then
    #: says.
    pictured_asset_ids: list[str] = field(default_factory=list)
    #: The harvested assets attached to a picture kept as page chrome (a logo
    #: in <header>), which no serializer writes: their OCR text reached
    #: content.json and their figure chunk in chunks.jsonl, and neither
    #: content.md nor content.txt (docs/09 P57).
    chrome_pictured_asset_ids: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


_CHROME_TAGS = frozenset({"header", "nav", "footer", "aside"})
#: The ARIA landmark roles of those four elements (banner is a page header's,
#: contentinfo a page footer's), which a page gives a <div> or a <table> to
#: mark the same chrome without the element (docs/09 P71).
_CHROME_ROLES = frozenset({"banner", "navigation", "contentinfo", "complementary"})
#: Elements that never hold content, so never close: one carrying a landmark
#: role cannot open a chrome region, or all that follows it would be chrome,
#: and the item parsers below (P45, P56) never wait for one to close.
_VOID_TAGS = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "source",
        "track",
        "wbr",
    }
)
_HEADING_TAGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})


@dataclass(frozen=True, slots=True)
class _Position:
    """Where one `<img>` or `<table>` stands in the snapshot."""

    #: Inside header/nav/footer/aside, or an element with one of their roles.
    chrome: bool
    #: Where the backend files content as furniture: above the page's first
    #: heading outside a table, or inside a <footer>.
    furniture: bool


#: The provenance of the picture annotation that carries an asset's
#: recognized text in `content.json` (docs/04-spec.md §5.6, §5.13).
OCR_PROVENANCE = "webshot-ocr"

#: The confidence figure in `ocr_reading`'s opening line, as group 2. It is
#: the recognizer's measurement, so the golden harness masks it where it masks
#: recognized text. No anchors and no newline, quote or backslash inside, so
#: it matches inside a JSON string in `chunks.jsonl` as well.
OCR_CONFIDENCE_IN_READING_RE = re.compile(
    r"(\[OCR text from [^\]\n\"\\]*?, mean confidence )(\d+)(%:\])"
)


def ocr_reading(
    text: str, *, asset_id: str, engine: str | None, confidence: float | None
) -> str:
    """Recognized text as the reading surfaces carry it: marked, with its measure.

    docs/11 principle 7: machine-recognized text is labeled as OCR in the
    artifacts, with its confidence. It reached `content.md`, `content.txt` and
    the chunks bare, so a reader could not tell it from the page's own words:
    one mirrored Wikipedia page's `content.md` opened with about 130 lines
    read out of a mockup image (docs/09 P20-4). The closing line says where
    the recognized text ends, which nothing else in `content.txt` or a chunk
    would.
    """
    by = f" by {engine}" if engine else ""
    measured = (
        f"mean confidence {confidence:.0f}%"
        if confidence is not None
        else "no confidence reported"
    )
    return (
        f"[OCR text from {asset_id}, machine-recognized{by}, {measured}:]\n"
        f"{text}\n[End of OCR text from {asset_id}]"
    )


class _SnapshotFacts(HTMLParser):
    """Document-order facts the backend does not preserve: which `<img>` is
    which harvested asset, what each `<table>`'s caption said, and which text,
    images and tables belong to page chrome (header/nav/footer/aside, or an
    element with one of their landmark roles) — the one kind of content that
    legitimately lands on the furniture layer.

    It reads the page the backend parsed, with the spaces `space_inline_gaps`
    wrote, and joins a caption's or a region's texts as the backend joins an
    item's: each as it is, with a space where an element outside
    `INLINE_TAGS` stands. A nav's `<span>Module 1</span><span>Overview</span>`
    that the page draws touching is one item, "Module 1Overview", which a
    region spelled "Module 1 Overview" did not hold, so the item was filed in
    the body (docs/09 P70).

    `clean` writes text as the backend writes an item's text. Chrome text is
    compared that way, because that is how every item's text arrives: the
    backend makes dashes and quotes plain and drops soft hyphens, so a menu
    item the page spells with a curly apostrophe is an item with a straight
    one, which the region as the page spells it does not contain (docs/09
    P58). It is required, not defaulted, so no comparison can be made without
    it."""

    def __init__(self, *, clean: Callable[[str], str]) -> None:
        super().__init__(convert_charrefs=True)
        self._clean = clean
        self.image_asset_ids: list[str | None] = []
        #: Where each `<img>` stands, in the same order.
        self.image_positions: list[_Position] = []
        self.table_captions: list[str] = []
        #: Where each `<table>` stands, in the same order.
        self.table_positions: list[_Position] = []
        #: One entry per top-level chrome region: its text cleaned as the
        #: backend cleans text and whole-space-normalized, in reading order.
        self.chrome_regions: list[str] = []
        self._caption_depth = 0
        self._caption_parts: list[str] = []
        self._chrome_depth = 0
        self._chrome_parts: list[str] = []
        #: The open elements, innermost last, each with whether it opened a
        #: chrome region: a <div> given a landmark role closes at its own
        #: </div>, which a count of open chrome tags cannot tell apart.
        self._open: list[tuple[str, bool]] = []
        self._footer_depth = 0
        self._table_depth = 0
        #: Past the backend's first heading, the one it starts the body at.
        self._headed = False
        #: The open `<pre>`s, and the text of the outermost so far. The bridge
        #: reads a `<pre>`'s text as the page lays it out, so a token of code
        #: split across elements is one word, as in its code item (P55).
        self._pre_depth = 0
        self._pre_parts: list[str] = []

    def _position(self) -> _Position:
        return _Position(
            chrome=bool(self._chrome_depth),
            furniture=not self._headed or bool(self._footer_depth),
        )

    def _separate(self, tag: str) -> None:
        """An element outside `INLINE_TAGS` separates the texts either side."""
        if tag in INLINE_TAGS:
            return
        if self._caption_depth:
            self._caption_parts.append(" ")
        # Inside a `<pre>` too: its text joins the region when it ends, and a
        # space before it is a space at its edge.
        if self._chrome_depth:
            self._chrome_parts.append(" ")

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._separate(tag)
        if self._pre_depth and (tag == "br" or tag in _PRE_LINE_TAGS):
            self._pre_parts.append(" ")
        if tag == "pre":
            self._pre_depth += 1
        attributes = dict(attrs)
        # Any tokens after the first are fallbacks, which ARIA reads only for
        # a role it does not know; it knows every landmark role.
        role = next(iter((attributes.get("role") or "").lower().split()), "")
        chrome = tag not in _VOID_TAGS and (
            tag in _CHROME_TAGS or role in _CHROME_ROLES
        )
        if tag not in _VOID_TAGS:
            self._open.append((tag, chrome))
        # Opened before the element's own position is taken, so a
        # <table role="navigation"> stands inside the region it opens.
        if chrome:
            if not self._chrome_depth:
                self._chrome_parts = []
            self._chrome_depth += 1
        if tag == "img":
            self.image_asset_ids.append(attributes.get("data-webshot-asset-id"))
            self.image_positions.append(self._position())
        elif tag == "table":
            self.table_captions.append("")
            self.table_positions.append(self._position())
            self._table_depth += 1
        elif tag == "caption" and self.table_captions:
            self._caption_depth += 1
            self._caption_parts = []
        elif tag in _HEADING_TAGS and not self._table_depth:
            self._headed = True
        elif tag == "footer":
            self._footer_depth += 1

    def handle_endtag(self, tag: str) -> None:
        if tag == "table" and self._table_depth:
            self._table_depth -= 1
        elif tag == "footer" and self._footer_depth:
            self._footer_depth -= 1
        if tag == "pre" and self._pre_depth:
            self._pre_depth -= 1
            if not self._pre_depth:
                self._chrome_data("".join(self._pre_parts))
                self._pre_parts = []
        elif self._pre_depth and tag in _PRE_LINE_TAGS:
            self._pre_parts.append(" ")
        # After a `<pre>`'s text, which it ends.
        self._separate(tag)
        if tag == "caption" and self._caption_depth:
            self._caption_depth -= 1
            self.table_captions[-1] = " ".join("".join(self._caption_parts).split())
        # The end tag closes the innermost element of its name, and every
        # element still open inside it; one that closes nothing open is ignored.
        for index in range(len(self._open) - 1, -1, -1):
            if self._open[index][0] == tag:
                closed = self._open[index:]
                del self._open[index:]
                break
        else:
            closed = []
        for _, chrome in closed:
            if chrome:
                self._chrome_depth -= 1
                if not self._chrome_depth:
                    self.chrome_regions.append(
                        self._normalized("".join(self._chrome_parts))
                    )

    def handle_data(self, data: str) -> None:
        if self._caption_depth:
            self._caption_parts.append(data)
        if self._pre_depth:
            self._pre_parts.append(data)
        else:
            self._chrome_data(data)

    def _chrome_data(self, data: str) -> None:
        # Whitespace too: between two inline elements it is what keeps them apart.
        if self._chrome_depth:
            self._chrome_parts.append(data)

    def _normalized(self, text: str) -> str:
        # Cleaned before it is split: a soft hyphen or a zero-width space is
        # not whitespace, so the backend joins the two halves of the word.
        return " ".join(self._clean(text).split())

    def is_chrome_text(self, text: str) -> bool:
        """Whether `text` reads out of one chrome region.

        Substring containment against each region's normalized text — not a
        pooled word bag, which would misfile a lede whose every word happens
        to appear *somewhere* across a large page's chrome.  Only ever asked
        about items the backend already classified as furniture, so a false
        positive keeps a furniture item on the furniture layer.  Both sides
        are cleaned as the backend cleans text, so a lede with a straight
        apostrophe stays furniture under a menu holding the same words with a
        curly one, as it would under a menu with a straight one: the same
        false positive, now at either spelling (docs/09 P53, P58).
        """
        normalized = self._normalized(text)
        return bool(normalized) and any(
            normalized in region for region in self.chrome_regions
        )


#: The two edges of an inline element's text, as `_InlineJoins` records where
#: one joins the text beside it.
_BEFORE = "before"
_AFTER = "after"

#: The backend method `extract` overrides to keep a footer's content in the
#: footer. It is private to docling, so `extract` checks it is still there.
_FOOTER_HOOK = "_use_footer"
#: A `<footer>` start tag, to say whether a page has one.
_FOOTER_TAG_RE = re.compile(r"<footer[\s>]", re.IGNORECASE)

#: Stands in for a part's text, to read what a serializer wraps text in.
_WRAPPER_PROBE = "\x00"

#: The one element of `INLINE_TAGS` that has no end tag.
_VOID_INLINE_TAGS = frozenset({"wbr"})
#: The elements whose text the backend gives a formatting or a link of its
#: own: its `_FORMAT_TAG_MAP` (emphasis, strong, strikethrough, underline,
#: sub/superscript, inline code) and `a`. Their text becomes an item apart
#: from the text beside it, which every serializer joined to the next with a
#: space before docling-core 2.106, so "un<b>break</b>able" read
#: "un **break** able" (docs/09 P48).
#: One joins the text it touches only at an edge the snapshot measured the
#: page drawing touching (`TOUCH_ATTRIBUTE`): a link's icon or a padded code
#: span is drawn apart from the word it runs into (P70-11). One that carries
#: no attribute, from a snapshot taken before the snapshot measured these,
#: joins wherever no whitespace separates the two, as Chromium's own
#: selection text does. Every other element of `INLINE_TAGS` joins only at a
#: measured edge, and without the attribute nowhere (`MEASURED_INLINE_TAGS`,
#: docs/09 P70).
_JOINED_TAGS = INLINE_TAGS - MEASURED_INLINE_TAGS - _VOID_INLINE_TAGS


class _Separation(IntEnum):
    """What stands between two texts the markup runs together, weakest first."""

    #: Nothing: a `<wbr>`, a comment, or text the parser read in two pieces.
    NONE = 0
    #: An inline element's edge, which joins the two or keeps them apart.
    EDGE = 1
    #: Something drawn between the two: an image, a form control, an element
    #: of `INLINE_TAGS` the page lays out as a box of its own.
    BESIDE = 2
    #: An element that ends a line or stands on lines of its own, so the
    #: backend reads the text either side into separate lines or items.
    LINE = 3


@dataclass(slots=True)
class _OpenInline:
    """An inline element the parse is inside of."""

    tag: str
    #: Laid out as a box of its own (`DISPLAY_ATTRIBUTE`), or a formula the
    #: snapshot wrote as text (`MATH_ATTRIBUTE`), so its edges separate.
    box: bool
    #: Whether its start, and its end, may join the text it touches: at an
    #: edge the snapshot names in `TOUCH_ATTRIBUTE`, and at both for an
    #: element of `_JOINED_TAGS` that carries no such attribute.
    joins_before: bool = False
    joins_after: bool = False
    #: The character the element follows; "" where nothing in its run does.
    before: str = ""
    #: Where its text starts, with which character, once it has any.
    first: tuple[int, str] | None = None


class _InlineJoins(HTMLParser):
    """Where an inline element's text joins the text beside it, and where the
    page keeps apart two texts its markup runs together.

    An element of `INLINE_TAGS` whose text starts with no whitespace between
    it and the text before it joins that text at its start; one whose text
    ends with no whitespace before the text after it joins it at its end, as
    `marks` records. Offsets are into the parsed string.

    docling-slim's HTML backend keeps the whitespace the source has at the
    edges of each run of text since 2.147, and docling-core's serializers
    join the runs with nothing between since 2.106, so text the markup runs
    together reaches every surface as one word: "un<b>break</b>able" reads
    "unbreakable", as the page does (docs/09 P48, P131). The page does not
    always draw it so. Touching in the markup, a date line's spans are drawn
    apart by their margins (docs/09 P70), a link by its icon (P70-11), an
    element the page's CSS lays out as a box of its own by its box, and the
    text beside an image or a form control by the control. `gaps` gives the
    start of each text the page keeps apart from the text before it, where
    the markup has no whitespace between them, so `space_inline_gaps` can
    write the space the page shows there.

    An element is joined only where the snapshot measured the page drawing the
    two glyphs touching (`TOUCH_ATTRIBUTE`). An element the backend formats or
    links (`_JOINED_TAGS`) without the attribute, from a snapshot that did not
    measure it, joins wherever the markup touches, as P48 joined it; any other
    element of `INLINE_TAGS` without it joins nowhere, as P70 kept it.
    Inside a `<pre>`, the bridge reads the text as the page lays it out
    (docs/09 P55), so no gap is written there, and a block or a line break
    separates the text either side of it by itself.

    Two of the backend's readings need the same: it reads nothing of an
    element it hides (`hidden`, `aria-hidden`, a hiding inline style), so
    text there is not the text either side of a gap; and it skips a text of
    only line endings between two elements, which is how the snapshot's
    parser leaves the whitespace between two lines of markup, so
    `<span>Harrowgate</span>`, a line ending and `<a>555.010.4477</a>` read
    "Harrowgate555.010.4477". `blanks` gives each such whitespace between two
    texts of one line, for `space_inline_gaps` to write as a space.
    """

    def __init__(self, source: str) -> None:
        super().__init__(convert_charrefs=True)
        self._line_starts = [0, *(match.end() for match in re.finditer("\n", source))]
        self.marks: set[tuple[int, str]] = set()
        self._last = ""  # the run's last character so far; "" after a separator
        self._open: list[_OpenInline] = []
        self._text_open = False
        self._text_end = 0
        #: Where a closed element's text ended, until the next character says
        #: whether the element touches it.
        self._after_at: int | None = None
        #: The last character of the text before, whatever stood between, and
        #: the strongest separation between it and the next text so far.
        self._text_last = ""
        self._crossed = _Separation.NONE
        #: Each place two texts meet with no whitespace between them in the
        #: markup and no line between them: how they are separated, where the
        #: first ends, and where the second starts.
        self._meetings: list[tuple[_Separation, int, int]] = []
        self._pre_depth = 0
        #: The open elements, innermost last, each with whether the backend
        #: hides what it holds.
        self._elements: list[tuple[str, bool]] = []
        #: Where the last text the backend reads ended.
        self._visible_end = 0
        self._visible_open = False
        #: A whitespace text of line endings after a word, where it starts and
        #: the end the next event gives it, until the next word says whether
        #: one line runs through it.
        self._blank: list[int] | None = None
        self._blank_open = False
        self.blanks: list[tuple[int, int]] = []

    def gaps(self) -> list[int]:
        """Where a text starts that the page keeps apart from the text before it.

        Beside an image, a control or a box, always; at an inline element's
        edge, unless the element joins the two there.
        """
        return sorted(
            {
                start
                for separation, end, start in self._meetings
                if separation == _Separation.BESIDE
                or (
                    (start, _BEFORE) not in self.marks
                    and (end, _AFTER) not in self.marks
                )
            }
        )

    def _event(self) -> int:
        line, column = self.getpos()
        offset = self._line_starts[line - 1] + column
        if self._text_open:
            # Text runs up to the next event, so this is where it ended.
            self._text_end = offset
            self._text_open = False
        if self._visible_open:
            self._visible_end = offset
            self._visible_open = False
        if self._blank_open and self._blank is not None:
            self._blank.append(offset)
            self._blank_open = False
        return offset

    def _hidden(self) -> bool:
        return any(hidden for _, hidden in self._elements)

    def _enter(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _VOID_TAGS:
            return
        values = {name: value or "" for name, value in attrs}
        style = re.sub(r"\s+", "", values.get("style", "").lower())
        hidden = (
            "hidden" in values
            or values.get("aria-hidden", "").strip().lower() in {"true", "1", "yes"}
            or "display:none" in style
            or "visibility:hidden" in style
            or "visibility:collapse" in style
            or bool(re.search(r"opacity:0(?:;|$)", style))
        )
        self._elements.append((tag, hidden))

    def _leave(self, tag: str) -> None:
        for index in range(len(self._elements) - 1, -1, -1):
            if self._elements[index][0] == tag:
                del self._elements[index:]
                return

    def _cross(self, separation: _Separation) -> None:
        self._crossed = max(self._crossed, separation)

    def _cross_element(self, tag: str) -> None:
        """An element outside `INLINE_TAGS` starts or ends here.

        A block inside an inline element ends no line to the backend, which
        reads all an inline element holds as one line: a video site's
        `<span>Tessaly Clips</span><span><div></div></span><span>and 2
        more</span>` was "Tessaly Clipsand 2 more". A line break still
        ends one. Nothing in an element the backend hides ends one either,
        since it reads none of it, while the page draws the element's box.
        """
        line = (
            tag in _LINE_SEPARATING_TAGS
            and not self._hidden()
            and (not self._open or tag in {"br", "pre"})
        )
        self._cross(_Separation.LINE if line else _Separation.BESIDE)

    def _separate(self) -> None:
        self._last = ""
        self._after_at = None
        # An element with no text yet starts after the separator, not after
        # what came before it: `foo<b><br>bar</b>` is two lines.
        for element in self._open:
            if element.first is None:
                element.before = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._event()
        self._enter(tag, attrs)
        if tag == "pre":
            self._pre_depth += 1
        if tag not in INLINE_TAGS:
            self._cross_element(tag)
            self._separate()
            return
        if tag in _VOID_INLINE_TAGS:
            # A line may break at a `<wbr>`, and nothing is drawn at one.
            return
        # A formula's holder touches the text beside it wherever the page
        # draws the formula itself too: MathJax's own rendering of 22/40
        # reaches the snapshot as "2240" beside the holder's "2240", which
        # joined read as one number (docs/09 P70).
        box = any(name in (DISPLAY_ATTRIBUTE, MATH_ATTRIBUTE) for name, _ in attrs)
        if box:
            self._cross(_Separation.BESIDE)
            self._separate()
        else:
            self._cross(_Separation.EDGE)
        measured = [value or "" for name, value in attrs if name == TOUCH_ATTRIBUTE]
        if tag in _JOINED_TAGS and not measured:
            # A snapshot from before docs/09 P70-11 measured no formatted
            # element, so the markup is all the evidence there is (P48).
            joins_before = joins_after = True
        else:
            # Only the edges the snapshot measured touching: a span that
            # names none, as no snapshot did before docs/09 P70, keeps its
            # text apart at both, and so does a link it measured drawn apart,
            # which it records as an empty attribute.
            touches = set(" ".join(measured).split())
            joins_before, joins_after = "before" in touches, "after" in touches
        self._open.append(
            _OpenInline(
                tag,
                box,
                joins_before=joins_before,
                joins_after=joins_after,
                before=self._last,
            )
        )

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._event()
        if tag not in INLINE_TAGS:
            self._cross_element(tag)
            self._separate()

    def handle_endtag(self, tag: str) -> None:
        self._event()
        if tag not in INLINE_TAGS:
            if tag == "pre" and self._pre_depth:
                self._pre_depth -= 1
            # Before the element is left: its own end is inside it.
            self._cross_element(tag)
            self._leave(tag)
            self._separate()
            return
        self._leave(tag)
        depth = next(
            (
                index
                for index in range(len(self._open) - 1, -1, -1)
                if self._open[index].tag == tag
            ),
            None,
        )
        if depth is None:
            return
        element = self._open[depth]
        del self._open[depth:]
        if element.box:
            self._cross(_Separation.BESIDE)
            self._separate()
            return
        self._cross(_Separation.EDGE)
        if element.first is None:
            return
        offset, character = element.first
        if (
            element.joins_before
            and element.before
            and not element.before.isspace()
            and not character.isspace()
        ):
            self.marks.add((offset, _BEFORE))
        # Set, never cleared: an element inside this one that ends at the same
        # character may already have, and both are read off the same two
        # glyphs.
        if element.joins_after and self._last and not self._last.isspace():
            self._after_at = self._text_end

    def handle_data(self, data: str) -> None:
        offset = self._event()
        if not data:
            return
        if self._after_at is not None:
            if not data[0].isspace():
                self.marks.add((self._after_at, _AFTER))
            self._after_at = None
        if not self._pre_depth and not self._hidden():
            self._read(data, offset)
        for element in self._open:
            if element.first is None:
                element.first = (offset, data[0])
        self._text_open = True
        self._last = data[-1]

    def _read(self, data: str, offset: int) -> None:
        """Note a text the backend reads, outside a `<pre>`."""
        one_line = self._crossed < _Separation.LINE
        word_before = bool(self._text_last) and not self._text_last.isspace()
        if not data.strip():
            parent = self._elements[-1][0] if self._elements else ""
            line_ending = "\n" in data or "\r" in data
            if self._blank is not None and not word_before and one_line and line_ending:
                # Another text of line endings after the blank, with only an
                # element the backend hides between: the backend skips this
                # one too, so the blank still stands for all of it, and its
                # one space is the only one between the two words.
                # `<a>Home</a>`, a line ending, `<span aria-hidden>/</span>`,
                # a line ending and `<a>Docs</a>` read "HomeDocs" when the
                # second line ending dropped the blank (docs/09 P131-6).
                self._read_done(data)
                return
            self._blank = None
            if one_line and word_before and line_ending and parent not in {"td", "th"}:
                # A line ending in a cell ends a paragraph of it to the
                # backend, as it always has, so a cell's is left to it.
                self._blank = [offset]
                self._blank_open = True
        else:
            blank = self._blank
            if blank is not None and len(blank) == 2 and one_line:
                self.blanks.append((blank[0], blank[1]))
            self._blank = None
            if (
                self._crossed in (_Separation.EDGE, _Separation.BESIDE)
                and word_before
                and not data[0].isspace()
            ):
                self._meetings.append((self._crossed, self._visible_end, offset))
        self._read_done(data)

    def _read_done(self, data: str) -> None:
        self._crossed = _Separation.NONE
        self._text_last = data[-1]
        self._visible_open = True

    def handle_comment(self, data: str) -> None:
        self._event()


def space_inline_gaps(html: str) -> str:
    """`html` with a space wherever the page keeps two texts apart that touch in it.

    The backend keeps the whitespace the source has between two runs of text
    and adds none, which is right wherever the page runs the two together and
    wrong wherever the page draws them apart without whitespace in the markup
    (`_InlineJoins`). The space written there is what every text surface and
    `content.json`'s runs then carry, so each run holds the whitespace the
    page shows at its edges, the inline whitespace contract of docling-core's
    schema 1.11 (docs/09 P131).
    """
    parser = _InlineJoins(html)
    parser.feed(html)
    parser.close()
    # Each gap is an empty span to write a space into, each blank a span of
    # whitespace to write as one; the two never meet, since a gap is where
    # the markup has no whitespace.
    edits = sorted([*((offset, offset) for offset in parser.gaps()), *parser.blanks])
    if not edits:
        return html
    # Assembled once: inserting each space by slicing the whole page copied
    # it once per space, and a page has a gap beside nearly every image or
    # span (docs/09 P48).
    pieces: list[str] = []
    start = 0
    for begin, end in edits:
        pieces += (html[start:begin], " ")
        start = end
    pieces.append(html[start:])
    return "".join(pieces)


#: A `<q>` start tag's name, which `write_quotation_marks` hands docling as a
#: `<span>`'s.
_Q_START_RE = re.compile(r"<q", re.IGNORECASE)
#: The end of a start tag written `<q/>`, which an HTML parser reads as `<q>`
#: and docling's as an empty element.
_SELF_CLOSING_END_RE = re.compile(r"\s*/>$")


def _recorded_quotation_marks(
    attrs: list[tuple[str, str | None]], depth: int
) -> tuple[str, str]:
    """The open and close marks a `<q>` at `depth` is drawn with: the ones the
    snapshot recorded (`QUOTES_ATTRIBUTE`), or, where it recorded none, the
    default style sheet's for a page whose language is not known, English's."""
    for name, value in attrs:
        if name != QUOTES_ATTRIBUTE:
            continue
        try:
            marks = json.loads(value or "")
        except ValueError:
            break
        if (
            isinstance(marks, list)
            and len(marks) == 2
            and all(isinstance(mark, str) for mark in marks)
        ):
            return marks[0], marks[1]
        break
    pairs = QUOTATION_MARKS["en"]
    return pairs[min(depth, len(pairs) - 1)]


class _Quotations(HTMLParser):
    """Each `<q>`'s tags, as `write_quotation_marks` rewrites them: where each
    starts and ends, and what is written there."""

    def __init__(self, source: str) -> None:
        super().__init__(convert_charrefs=True)
        self._source = source
        self._line_starts = [0, *(match.end() for match in re.finditer("\n", source))]
        #: The close mark of each `<q>` open, innermost last.
        self._open: list[str] = []
        self.edits: list[tuple[int, int, str]] = []

    def _offset(self) -> int:
        line, column = self.getpos()
        return self._line_starts[line - 1] + column

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "q":
            return
        start = self._offset()
        end = start + len(self.get_starttag_text() or "")
        open_mark, close_mark = _recorded_quotation_marks(attrs, len(self._open))
        self.edits += [(start, start + 2, "<span"), (end, end, _text(open_mark))]
        self._open.append(close_mark)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "q":
            return
        start = self._offset()
        written = self.get_starttag_text() or ""
        open_mark, close_mark = _recorded_quotation_marks(attrs, len(self._open))
        tag_text = "<span" + _SELF_CLOSING_END_RE.sub(">", written[2:])
        self.edits.append(
            (
                start,
                start + len(written),
                f"{tag_text}{_text(open_mark)}{_text(close_mark)}</span>",
            )
        )

    def handle_endtag(self, tag: str) -> None:
        if tag != "q" or not self._open:
            return
        start = self._offset()
        end = self._source.index(">", start) + 1
        self.edits.append((start, end, f"{_text(self._open.pop())}</span>"))


def _text(text: str) -> str:
    """`text` as markup that reads as it."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def write_quotation_marks(html: str) -> str:
    """`html` with each `<q>`'s quotation marks written as its text, and the
    element handed on as a `<span>`.

    A browser draws a `<q>`'s marks from CSS, so the markup holds none.
    docling-slim 2.151 writes them from the markup alone, by the `<q>`'s
    language, into every `<q>`, and so into one a reset style sheet draws
    without (`quotes: none`, `content: none`). The snapshot records the
    marks the page draws (`QUOTES_ATTRIBUTE`); written here as text, every
    reader of the page has them where the page shows them: the backend, the
    readers of its captions and chrome, and `space_inline_gaps`, so a mark
    stands against the text it touches, and a space the page draws beside a
    quotation stands outside its mark. A `<span>`, which docling reads as it
    reads a `<q>` but for the marks, keeps it from writing them twice
    (docs/09 P144).
    """
    if not _Q_START_RE.search(html):
        return html
    parser = _Quotations(html)
    parser.feed(html)
    parser.close()
    if not parser.edits:
        return html
    pieces: list[str] = []
    start = 0
    for begin, end, written in sorted(parser.edits, key=lambda edit: edit[:2]):
        pieces += (html[start:begin], written)
        start = end
    pieces.append(html[start:])
    return "".join(pieces)


#: A Unicode noncharacter, which the standard keeps for a program's internal
#: use: the text of a list item or a description-list term that has none of
#: its own but holds a list, a picture or a table, so the backend makes an
#: item of it (docs/09 P45, P52, P60).
EMPTY_ITEM = "\ufdd2"
#: The stand-in as a character reference, which the backend's parser reads as
#: the character and `html.unescape` drops, as it drops every noncharacter.
_EMPTY_ITEM_REF_RE = re.compile(
    r"&#[xX]0*[fF][dD][dD]2(?![0-9a-fA-F])|&#0*64978(?![0-9])"
)

#: The lists an `<li>` belongs to, and the lists one can hold.
_ITEM_LIST_TAGS = frozenset({"ul", "ol"})
_LIST_TAGS = _ITEM_LIST_TAGS | {"dl"}
#: Each element the backend makes an item of, and the list it must stand in.
#: A `<dd>` is not one: the backend hangs what a description holds off its
#: term's descriptions when it has no text, so nothing of it is lost.
_ITEM_PARENTS = {"li": _ITEM_LIST_TAGS, "dt": frozenset({"dl"})}
#: What may stand between a description list and its terms: the `<div>` HTML
#: allows around a term and its descriptions, which the backend reads through
#: since docling-slim 2.137 and `_reading_groups` takes away where it does not
#: (docs/09 P72).
_GROUP_TAG = "div"
#: What the backend puts inside an item it has made and never reads as the
#: item's text: its lists and tables, whose text is their own, and its pictures.
#: Without the item, it hung the lists off the outer list and dropped the rest
#: (docs/09 P52).
_BLOCK_TAGS = _LIST_TAGS | {"table"}
_HELD_TAGS = _BLOCK_TAGS | {"img"}
#: What a list item may hold beside those and still have no text of its own,
#: as the backend reads one: elements that carry nothing but their text, and
#: a rule and media it makes nothing of, wherever they stand. A figure's
#: caption is text, so a figure with one has text of its own. Anything else (a
#: checkbox, a code block) is left as the backend reads it, and so is a `<br>`,
#: which the backend writes as a character of its own (U+E000), so it makes an
#: item of one with nothing else in it. `extract` takes out the `<br>`s of an
#: item with no text before this reads the page (`drop_lone_line_breaks`,
#: docs/09 P56), so an item whose only content beside what it holds was line
#: breaks reaches this holding only that.
_CARRIER_TAGS = INLINE_TAGS | frozenset(
    {
        "audio",
        "div",
        "figcaption",
        "figure",
        "hr",
        "p",
        "picture",
        "source",
        "track",
        "video",
    }
)


@dataclass(slots=True)
class _OpenItem:
    #: Where the item's content starts, which is where its stand-in text goes.
    at: int
    #: How many lists and tables of its own are open, so text inside them is
    #: theirs.
    lists: int = 0
    #: Whether it holds a list, a picture or a table.
    holds: bool = False
    holds_other: bool = False


class _EmptyItems(HTMLParser):
    """Where each `<li>` or `<dt>` that holds a list, a picture or a table and
    no text of its own opens.

    The backend makes no item of such an `<li>`: it reads the item's text with
    its lists and tables left out, finds none, and hangs the lists straight
    off the outer list. content.md then has no line for the item, and a list
    holding nothing but lists is the shape an invalid `<ul><ul>` gives too, so
    it cannot be told apart once the document is built (docs/09 P45). Only an
    item's lists are looked for in it, so its pictures and tables were dropped
    from every surface, with no warning (docs/09 P52). A term made no item
    either, and so took its descriptions' item with it: they hung off the
    description list as terms of their own (docs/09 P60). A term is one in a
    `<div>` grouping it with its descriptions as well (docs/09 P72).
    """

    def __init__(self, source: str) -> None:
        super().__init__(convert_charrefs=True)
        self._line_starts = [0, *(match.end() for match in re.finditer("\n", source))]
        self.marks: list[int] = []
        self._open: list[str] = []
        self._items: list[tuple[int, _OpenItem]] = []

    def _offset(self) -> int:
        line, column = self.getpos()
        return self._line_starts[line - 1] + column

    def _inside(self) -> _OpenItem | None:
        """The innermost open item, when what comes next is its own content."""
        if self._items and not self._items[-1][1].lists:
            return self._items[-1][1]
        return None

    def _list_of(self, tag: str) -> str | None:
        """The open element an item `tag` opening now would stand in.

        For a term, that is past the `<div>`s grouping it with its
        descriptions, as the backend reads it once they are taken away
        (docs/09 P72).
        """
        depth = len(self._open)
        if tag == "dt":
            while depth and self._open[depth - 1] == _GROUP_TAG:
                depth -= 1
        return self._open[depth - 1] if depth else None

    def _element(self, tag: str) -> None:
        item = self._inside()
        if item is not None:
            if tag in _HELD_TAGS:
                item.holds = True
            elif tag not in _CARRIER_TAGS:
                item.holds_other = True
        if self._items and tag in _BLOCK_TAGS:
            self._items[-1][1].lists += 1

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._element(tag)
        if self._list_of(tag) in _ITEM_PARENTS.get(tag, ()):
            at = self._offset() + len(self.get_starttag_text() or "")
            self._items.append((len(self._open), _OpenItem(at)))
        if tag not in _VOID_TAGS:
            self._open.append(tag)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._element(tag)

    def handle_endtag(self, tag: str) -> None:
        if tag not in self._open:
            return
        while self._open:
            closed = self._open.pop()
            if self._items and self._items[-1][0] == len(self._open):
                _, item = self._items.pop()
                if item.holds and not item.holds_other:
                    self.marks.append(item.at)
            elif closed in _BLOCK_TAGS and self._items:
                self._items[-1][1].lists -= 1
            if closed == tag:
                return

    def handle_data(self, data: str) -> None:
        item = self._inside()
        if item is not None and data.strip():
            item.holds_other = True


def mark_empty_items(html: str) -> str:
    """`html` with `EMPTY_ITEM` as the text of each item with none of its own.

    That is each item or term holding lists, pictures or tables and nothing
    else. The backend then makes an item of it, numbered among its siblings,
    with what it holds inside it (a term's, as `_reading_terms` reads them),
    and `extract` empties its text once the document is built. A marked page
    opens with a byte-order mark: given bytes with no declared encoding, the
    backend's charset detection read a noncharacter's bytes as cp775 or cp949
    and garbled the text around it (docs/09 P48).
    """
    lowered = html.lower()
    if "<li" not in lowered and "<dt" not in lowered:
        return html
    parser = _EmptyItems(html)
    parser.feed(html)
    parser.close()
    if not parser.marks:
        return html
    # Built in one pass: slicing the page once per mark copies it each time, and 2,000 items on a 1.1 MB page took
    # 1.5 s (docs/09 P45-3).
    pieces: list[str] = []
    start = 0
    for offset in sorted(parser.marks):
        pieces += (html[start:offset], EMPTY_ITEM)
        start = offset
    pieces.append(html[start:])
    marked = "".join(pieces)
    return marked if marked.startswith("\ufeff") else "\ufeff" + marked


#: A list item's marker, as docling-core's Markdown serializer writes one.
_ITEM_MARKER_RE = re.compile(r"[-*+]|\d+[.)]")
#: The stand-in as the end of its item's line.
_STAND_IN = f" {EMPTY_ITEM}"
#: A stand-in inside a line, where a table cell flattened its list onto one:
#: the marker before it, then the spaces of the line break and indent after.
_INLINE_STAND_IN_RE = re.compile(
    rf"(?:^|(?<= ))({_ITEM_MARKER_RE.pattern}){_STAND_IN} +(?=\S)", re.MULTILINE
)


def write_empty_items(markdown: str) -> str:
    """`markdown` with each stand-in item written as CommonMark writes one.

    An item that holds only a list goes on the line of its list's first item,
    `-   - Gorvane`, its marker padded to where docling indents the list, so
    the next item of that list lines up beneath it. A picture or a table is
    indented there too (`_holding` in `extract`), so it goes on the item's line
    the same way, `-   <!-- image -->`, and its other lines are the item's
    (docs/09 P52). A marker on a line of its
    own (`-`) is an empty item, which CommonMark does not let interrupt a
    paragraph: under an item with text, it read as that text's setext
    underline and the list beneath it as a code block (docs/09 P45). A
    stand-in with no deeper line after it, or with a list after a marker too
    wide for docling's four-space indent (`1000.`), keeps its line with the
    marker alone; a picture or a table goes one space past such a marker. In a table cell, which docling writes on one line, the item is its
    marker before its list's first, `- - Gorvane`. A stand-in anywhere else is
    left for the caller to find.
    """
    if EMPTY_ITEM not in markdown:
        return markdown
    lines = markdown.split("\n")
    out: list[str] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        index += 1
        while line.endswith(_STAND_IN) and index < len(lines):
            head = line[: -len(_STAND_IN)]
            nested = lines[index]
            pad = len(nested) - len(nested.lstrip(" ")) - len(head)
            if not (
                _ITEM_MARKER_RE.fullmatch(head.rsplit(" ", 1)[-1])
                and nested.strip()
                and 1 <= pad <= 4
            ):
                break
            line = head + " " * pad + nested.lstrip(" ")
            index += 1
        out.append(line.removesuffix(_STAND_IN))
    return _INLINE_STAND_IN_RE.sub(r"\1 ", "\n".join(out))


#: The character the backend writes for each `<br>` while it parses
#: (`_BR_SENTINEL` in docling's HTML backend). It deletes the page's own from
#: the page's text first, but not from an attribute it reads into a text (an
#: image's alt text, a field's value), where the page's own reads as one.
LINE_BREAK = "\ue000"
#: The page's own U+E000, as a character reference.
_LINE_BREAK_REF_RE = re.compile(r"&#[xX]0*[eE]000(?![0-9a-fA-F])|&#0*57344(?![0-9])")


def write_line_breaks(text: str, *, lines: bool) -> str:
    """`text` with each line break the backend left in it written out.

    A line break can arrive with a space either side of it, the page's or,
    before docling-slim 2.147, the one the backend joined runs with, and
    those go with it. In a block of
    code (`lines`) each one is a line ending, as a paragraph's is. Anywhere
    else the backend reads the text onto one line, joining each run of
    whitespace in it into a space, and a line break is whitespace there too.
    One at either end of the text ends a line that ends there anyway.
    """
    if LINE_BREAK not in text:
        return text
    pieces = text.split(LINE_BREAK)
    pieces = [
        pieces[0].rstrip(" "),
        *(piece.strip(" ") for piece in pieces[1:-1]),
        pieces[-1].lstrip(" "),
    ]
    if not lines:
        return " ".join(piece for piece in pieces if piece)
    written = [index for index, piece in enumerate(pieces) if piece]
    return "\n".join(pieces[written[0] : written[-1] + 1]) if written else ""


#: The elements the backend reads as one line of text and makes an item of
#: only when that text is not empty, by the element each must sit in to be read.
_LINE_HOLDERS = {
    "li": frozenset({"ul", "ol"}),
    "dt": frozenset({"dl"}),
    "dd": frozenset({"dl"}),
}
#: The holders a `<div>` may group in their list (docs/09 P72).
_GROUPED_TAGS = frozenset({"dt", "dd"})
#: The captions, which the backend reads whole and keeps only with text.
_CAPTION_TAGS = frozenset({"caption", "figcaption"})
#: What a list item's own text leaves out, as the backend reads it: the lists
#: and tables it holds, which are content of their own.
_OWN_TEXT_SKIPS = frozenset({"ul", "ol", "dl", "table"})


@dataclass(slots=True)
class _Holder:
    caption: bool
    #: Where each of its own `<br>` tags starts and ends, and in a caption
    #: each of its texts of only whitespace too.
    breaks: list[tuple[int, int]] = field(default_factory=list)
    text: bool = False
    #: How many lists or tables of its own are open, whose text is theirs.
    skipping: int = 0


class _LoneBreaks(HTMLParser):
    """The `<br>` tags of each list item, term, description or caption with no text.

    What counts as an element's text is what the backend reads as it: a list
    item's, term's or description's leaves out the lists and tables it holds,
    and a caption's is all of it. The page's own U+E000 is no text, as the
    backend deletes it. A caption's whitespace goes with its line breaks:
    since docling-slim 2.147 the backend keeps a run of only whitespace, and
    a `<figcaption>` holding one is a caption to it, so the figure was no
    longer captioned with its image's alt text, as an empty one is (docs/09
    P131).
    """

    def __init__(self, source: str) -> None:
        super().__init__(convert_charrefs=True)
        self._line_starts = [0, *(match.end() for match in re.finditer("\n", source))]
        self.spans: list[tuple[int, int]] = []
        #: Per open element: its tag, the holder it opened, and the holder
        #: whose own text it is left out of.
        self._open: list[tuple[str, _Holder | None, _Holder | None]] = []
        self._holders: list[_Holder] = []
        #: A caption's text of only whitespace, where it starts, until the
        #: next event says where it ends.
        self._blank: tuple[_Holder, int] | None = None
        self._length = len(source)

    def _offset(self) -> int:
        line, column = self.getpos()
        offset = self._line_starts[line - 1] + column
        if self._blank is not None:
            holder, start = self._blank
            holder.breaks.append((start, offset))
            self._blank = None
        return offset

    def _line_break(self) -> None:
        holder = self._holders[-1] if self._holders else None
        if holder is not None and not holder.skipping:
            start = self._offset()
            holder.breaks.append((start, start + len(self.get_starttag_text() or "")))

    def _within(self, tag: str) -> str:
        """The open element `tag` opening now is read in.

        For a term or a description, that is past the `<div>`s grouping it in
        its list, which the backend takes away before it reads the list
        (`_reading_groups`, docs/09 P72): a grouped term holding only a
        `<br>` was made as an empty bold term, `- ****`, where the same term
        ungrouped is none.
        """
        depth = len(self._open)
        if tag in _GROUPED_TAGS:
            while depth and self._open[depth - 1][0] == _GROUP_TAG:
                depth -= 1
        return self._open[depth - 1][0] if depth else ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._offset()
        if tag == "br":
            self._line_break()
        if tag in _VOID_TAGS:
            return
        within = self._within(tag)
        opened = None
        if tag in _CAPTION_TAGS or within in _LINE_HOLDERS.get(tag, ()):
            opened = _Holder(caption=tag in _CAPTION_TAGS)
            self._holders.append(opened)
        skipped = None
        if (
            opened is None
            and tag in _OWN_TEXT_SKIPS
            and self._holders
            and not self._holders[-1].caption
        ):
            skipped = self._holders[-1]
            skipped.skipping += 1
        self._open.append((tag, opened, skipped))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._offset()
        if tag == "br":
            self._line_break()

    def handle_endtag(self, tag: str) -> None:
        self._offset()
        if all(open_tag != tag for open_tag, _, _ in self._open):
            return
        while self._open:
            closed, opened, skipped = self._open.pop()
            self._close(opened, skipped)
            if closed == tag:
                return

    def _close(self, opened: _Holder | None, skipped: _Holder | None) -> None:
        if opened is not None:
            self._holders.pop()
            if not opened.text:
                self.spans.extend(opened.breaks)
        if skipped is not None:
            skipped.skipping -= 1

    def handle_data(self, data: str) -> None:
        start = self._offset()
        if not data.replace(LINE_BREAK, "").strip():
            holder = self._holders[-1] if self._holders else None
            if data and holder is not None and holder.caption:
                self._blank = (holder, start)
            return
        for holder in reversed(self._holders):
            if holder.skipping:
                break
            holder.text = True

    def handle_comment(self, data: str) -> None:
        self._offset()

    def close(self) -> None:
        super().close()
        # Text that runs to the end of the page ends there.
        if self._blank is not None:
            holder, start = self._blank
            holder.breaks.append((start, self._length))
            self._blank = None
        while self._open:
            _, opened, skipped = self._open.pop()
            self._close(opened, skipped)


def drop_lone_line_breaks(html: str) -> str:
    """`html` without the `<br>` tags of the elements that hold no text but them.

    The backend makes an item of a list item, term or description, or a
    caption, only when its text is not empty, and the character it writes
    for a `<br>` is not whitespace to it: `<li><br></li>` was an item, and
    `<li><br><ul>` an item holding the list, where `<li></li>` is none and
    the list it holds is the outer list's. Without its line breaks such an
    element reads as it does empty, numbered, nested and captioned as the
    backend does that (docs/09 P56). A caption with no text loses its
    whitespace too (docs/09 P131).
    """
    if "<br" not in html and "caption" not in html:
        return html
    parser = _LoneBreaks(html)
    parser.feed(html)
    parser.close()
    if not parser.spans:
        return html
    pieces: list[str] = []
    start = 0
    for begin, end in sorted(parser.spans):
        pieces.append(html[start:begin])
        start = end
    pieces.append(html[start:])
    return "".join(pieces)


def _kept_line_break_marks(text: str) -> str:
    """What the backend made of a one-paragraph text before docling-slim
    2.140: its `<br>` characters left in. Not stripped, as the backend's own
    function does not strip one since 2.147: it runs on each run of an item's
    line too, whose edge whitespace is the boundary between it and the next,
    and the backend trims the line's edges itself (docs/09 P131)."""
    return text


@cache
def _keep_line_break_marks() -> None:
    """Have the backend leave its character for each `<br>` in a heading's,
    caption's or list item's text, for `_write_document_line_breaks`.

    docling-slim 2.140 writes each run of them in such a text as a line
    break itself (`_resolve_line_breaks`), where before it left them in.
    Past that point a `<br>` is no longer told apart from the text, so
    `<li>Jask<br>ov</li>` was written "Jask\\nov", over two lines in
    content.txt, where the bridge writes a space as a browser reads that
    text onto one line, and a part of an item's line that held only `<br>`s
    was skipped where the bridge takes it out with its group (docs/09 P56,
    P96). The bridge is the only module that imports docling, so the swap
    reaches nothing else; a backend without the function is left as it is.
    """
    from docling.backend import html_backend

    if hasattr(html_backend, "_resolve_line_breaks"):
        html_backend._resolve_line_breaks = _kept_line_break_marks


#: Two spaces or more, which a browser draws as one outside preformatted text.
_SPACE_RUN_RE = re.compile(" {2,}")
#: A run of line breaks with the spaces beside them, which on one line of text
#: is one space.
_LINE_BREAK_RUN_RE = re.compile(f" *{LINE_BREAK}[ {LINE_BREAK}]*")


def _respaced_parts(parts: list[Any], *, is_code: Callable[[Any], bool]) -> list[Any]:
    """The parts of one line, spaced as the backend spaces them; those it empties.

    The backend's `normalize_whitespace`, run again once a line break in a
    part has become a space: each boundary between two parts is one space at
    most, carried by the part before it, or by the one after where the part
    before is code, since a serializer writes a code part's whitespace inside
    its backticks; the line's own edges have none. A part left with no text
    goes, but one of only whitespace between two code parts is that boundary,
    as the backend keeps one. An item that is not a text (a formula, a group)
    is a boundary of its own and is left as it is.
    """
    gone: list[Any] = []
    kept: list[Any] = []
    pending = False
    spacer: Any = None

    def set_text(part: Any, text: str) -> None:
        lead = text[: len(text) - len(text.lstrip())]
        trail = text[len(text.rstrip()) :] if text.strip() else ""
        part.text = text
        orig = part.orig.strip()
        part.orig = f"{lead}{orig}{trail}" if orig else text

    for part in parts:
        if not isinstance(getattr(part, "text", None), str):
            kept, pending, spacer = [], False, None
            continue
        text = part.text
        core = text.strip()
        if not core:
            pending = pending or bool(text)
            if spacer is None and kept and text:
                spacer = part
            else:
                set_text(part, "")
                gone.append(part)
            continue
        if (pending or text[:1].isspace()) and kept:
            left = kept[-1]
            if spacer is not None and is_code(left) and is_code(part):
                set_text(spacer, " ")
                spacer = None
            elif not is_code(left) or is_code(part):
                set_text(left, left.text.rstrip() + " ")
            else:
                core = " " + core
        if spacer is not None:
            set_text(spacer, "")
            gone.append(spacer)
            spacer = None
        pending = text[-1:].isspace()
        set_text(part, core)
        kept.append(part)
    if kept:
        set_text(kept[-1], kept[-1].text.rstrip())
    if spacer is not None:
        set_text(spacer, "")
        gone.append(spacer)
    return gone


def _write_document_line_breaks(document: Any) -> None:
    """Every line break the backend left in `document`'s texts, written out.

    A `<pre>`'s code keeps its lines. Every other text the backend left one
    in, it read onto one line: a list item's, with its parts and any code in
    it, a heading's, a caption's, a checkbox's label. A text that was only
    line breaks is what the backend makes of whitespace there: none for a
    part of an item's line, which goes, and an empty heading, checkbox or
    block of code, which stays. A list item or caption that held only line
    breaks had them taken out before the backend read it
    (`drop_lone_line_breaks`), so one that comes here empty is one that
    function did not foresee, and goes as the backend makes none.

    A part of a line carries the whitespace at its edges since docling-slim
    2.147 (docs/09 P131), so a line break there is the space between it and
    the next part, and the line's parts are spaced again as the backend
    spaces them (`_respaced_parts`): `**Bold**<br>*italic*` keeps its space.
    """
    from docling_core.types.doc.document import CodeItem, InlineGroup, ListItem
    from docling_core.types.doc.labels import DocItemLabel

    def parent_of(item: Any) -> Any:
        return item.parent.resolve(document) if item.parent else None

    gone: list[Any] = []
    lines_of_parts: dict[int, Any] = {}
    for item in document.texts:
        if LINE_BREAK not in item.text and LINE_BREAK not in item.orig:
            continue
        holder = parent_of(item)
        part = isinstance(holder, InlineGroup)
        in_item_line = part and isinstance(parent_of(holder), ListItem)
        lines = isinstance(item, CodeItem) and not in_item_line
        if part and not lines:
            item.text = _LINE_BREAK_RUN_RE.sub(" ", item.text)
            item.orig = _LINE_BREAK_RUN_RE.sub(" ", item.orig)
            lines_of_parts[id(holder)] = holder
            continue
        item.text = write_line_breaks(item.text, lines=lines)
        item.orig = write_line_breaks(item.orig, lines=lines)
        if not (item.text or item.children) and (
            part or isinstance(item, ListItem) or item.label == DocItemLabel.CAPTION
        ):
            gone.append(item)
    for holder in lines_of_parts.values():
        gone += _respaced_parts(
            [child.resolve(document) for child in holder.children],
            is_code=lambda part: isinstance(part, CodeItem),
        )
    # An inline group, and a list item whose text was all its line's parts,
    # go with the last of the parts they held.
    refs = {item.self_ref for item in gone}
    holders = [parent_of(item) for item in gone]
    while holders:
        climbed = []
        for holder in {id(holder): holder for holder in holders}.values():
            if (
                (
                    isinstance(holder, InlineGroup)
                    or (isinstance(holder, ListItem) and not holder.text)
                )
                and holder.self_ref not in refs
                and all(child.cref in refs for child in holder.children)
            ):
                refs.add(holder.self_ref)
                climbed.append(parent_of(holder))
        holders = climbed
    if refs:
        _remove_items(document, refs)


def _remove_items(document: Any, refs: set[str]) -> None:
    """`document` without the text items and groups whose references are `refs`.

    The document docling-core's `delete_items` leaves, in one pass over it.
    `delete_items` counts, for every reference left, the items removed before
    it, so removing 1,000 empty list items took it 2.3 s, and ten times as
    many would take a hundred times as long (docs/09 P56). Here every
    reference in the document is renumbered at once, and one to a removed
    item is dropped from the list that held it. No removed item holds
    anything that stays.
    """
    from docling_core.types.doc.document import RefItem
    from pydantic import BaseModel

    renumbered: dict[str, str] = {}
    for label in ("texts", "groups"):
        kept = [item for item in getattr(document, label) if item.self_ref not in refs]
        for index, item in enumerate(kept):
            renumbered[item.self_ref] = f"#/{label}/{index}"
        setattr(document, label, kept)

    def visit(value: Any) -> None:
        if isinstance(value, RefItem):
            value.cref = renumbered.get(value.cref, value.cref)
        elif isinstance(value, BaseModel):
            for name in type(value).model_fields:
                # Read past the attribute, which raises for a field
                # docling-core has deprecated.
                field_value = value.__dict__.get(name)
                if name == "self_ref" and isinstance(field_value, str):
                    setattr(value, name, renumbered.get(field_value, field_value))
                elif isinstance(field_value, list) and any(
                    isinstance(entry, RefItem) and entry.cref in refs
                    for entry in field_value
                ):
                    field_value = [
                        entry
                        for entry in field_value
                        if not (isinstance(entry, RefItem) and entry.cref in refs)
                    ]
                    setattr(value, name, field_value)
                visit(field_value)
        elif isinstance(value, list | tuple):
            for entry in value:
                visit(entry)
        elif isinstance(value, dict):
            for entry in value.values():
                visit(entry)

    visit(document)


#: Each docling serializer `_holding` has made, by the class it extends: a
#: pydantic model class costs milliseconds to build, so it is built once.
_HOLDING: dict[type, type] = {}


def _holding(base: type[_Serializer]) -> type[_Serializer]:
    """`base`, writing a list item's pictures and tables inside the item.

    docling writes what an item holds after the item's line, its first line at
    the item's own indent and the rest at none, so a picture's caption read as
    more of the item's text, the `<!-- image -->` ended the list, and a table
    became a paragraph of pipes in the item. A picture or a table whose parent
    is a list item is indented to the column where that item's content begins,
    so a CommonMark reader reads every line of it as the item's:

    - An empty item's (a child of an item in `holders`) goes where the item's
      lists go, so that `write_empty_items` puts its first line on the item's,
      the marker padded to that column (docs/09 P52), or one space past a
      marker too wide for it, `100.` (docs/09 P61).
    - An item with text has its content one space past its marker, so its
      picture or table goes there, after a blank line, and reads as the same
      lines would at the margin (docs/09 P61). On the next line a caption
      would be more of the item's text, or after a table one more row, so an
      empty item's picture or table that is not on the item's line gets the
      blank line too.
    - An item docling made with no text of its own, as it does of one that
      holds code, which is not marked as empty, is written as a marker alone,
      and a blank line after that ends the item. Its first picture or table
      goes on the marker's line as an empty item's does, and the rest where
      its lists go (docs/09 P61).

    Everything else is written as `base` writes it, and a table cell, which
    docling writes on one line, is left as it is.
    """
    made = _HOLDING.get(base)
    if made is not None:
        return made
    from docling_core.transforms.serializer.base import SerializationResult
    from docling_core.types.doc.document import (
        InlineGroup,
        ListItem,
        NodeItem,
        PictureItem,
        TableItem,
    )
    from pydantic import PrivateAttr

    class _Part(SerializationResult):
        """A part of a list, with the list item it is the line or a block of."""

        #: The `self_ref` of the item this is the line of.
        line_of: str = ""
        #: The `self_ref` of the item this picture or table is a block of.
        block_of: str = ""

    class _Holding(base):  # type: ignore[misc,valid-type]
        #: The `self_ref`s of the items standing in for an empty `<li>`.
        holders: frozenset[str] = frozenset()
        #: Where each list item's content begins, by its `self_ref`, as its
        #: line was written.
        _columns: dict[str, int] = PrivateAttr(default_factory=dict)
        #: The column and marker of each item whose line is its marker alone:
        #: one with no text of its own that docling made, as it does of one
        #: holding code (P50), which is not marked as empty (P52).
        _bare: dict[str, tuple[int, str]] = PrivateAttr(default_factory=dict)

        def serialize(
            self,
            *,
            item: NodeItem | None = None,
            list_level: int = 0,
            **kwargs: Any,
        ) -> SerializationResult:
            result: SerializationResult = super().serialize(
                item=item, list_level=list_level, **kwargs
            )
            # Only the list serializer hands out a level, and it writes a table
            # cell on one line, indent and all.
            if (
                item is None
                or not list_level
                or not result.text
                or kwargs.get("in_table_cell")
            ):
                return result
            if isinstance(item, ListItem):
                # The list serializer hands an item the level below its list's
                # and indents its line by its list's. The item's content begins
                # past its marker and the one to four spaces after it, as
                # CommonMark reads it: one for text, more where an empty item
                # opens with code (P50).
                line = result.text.split("\n", 1)[0]
                marker = line.split(" ", 1)[0]
                rest = line[len(marker) :]
                gap = len(rest) - len(rest.lstrip(" "))
                at = (list_level - 1) * self.params.indent
                self._columns[item.self_ref] = (
                    at + len(marker) + (gap if 1 <= gap <= 4 and rest.strip() else 1)
                )
                # An item whose text is an inline group of its own is written
                # with that group, as the part after its marker.
                if not (
                    rest.strip()
                    or "\n" in result.text
                    or any(
                        isinstance(child.resolve(self.doc), InlineGroup)
                        for child in item.children
                    )
                ):
                    self._bare[item.self_ref] = (at, marker)
                return _Part(
                    text=result.text, spans=result.spans, line_of=item.self_ref
                )
            owner = item.parent.cref if item.parent is not None else ""
            if (
                not isinstance(item, PictureItem | TableItem)
                or owner not in self._columns
            ):
                return result
            column = self._columns[owner]
            if owner in self.holders or owner in self._bare:
                # An item's children are handed the level below its own, which
                # is where its lists go and where an empty item's marker is
                # padded to, unless the marker is too wide for it (`100.`).
                column = max(column, list_level * self.params.indent)
            indent = " " * column
            return _Part(
                text="\n".join(
                    indent + line if line else line for line in result.text.split("\n")
                ),
                spans=result.spans,
                block_of=owner,
            )

        def get_parts(
            self, item: NodeItem | None = None, **kwargs: Any
        ) -> list[SerializationResult]:
            parts: list[SerializationResult] = super().get_parts(item=item, **kwargs)
            # The list serializer joins its parts with a newline and indents a
            # part that does not start with a space, a blank line included, so
            # the blank line before a block ends the part before it.
            written: list[SerializationResult] = []
            for part in parts:
                before = written[-1] if written else None
                if isinstance(part, _Part) and part.block_of and before is not None:
                    owner = part.block_of
                    on_its_line = isinstance(before, _Part) and before.line_of == owner
                    if on_its_line and owner in self.holders:
                        # `write_empty_items` puts it on the item's line (P52).
                        pass
                    elif on_its_line and owner in self._bare:
                        written[-1] = self._on_the_line(before, part)
                        continue
                    else:
                        before.text += "\n"
                written.append(part)
            return written

        def _on_the_line(self, line: Any, block: Any) -> Any:
            """`block` written on `line`, the line of an item with no text.

            After a marker alone on its line, a blank line ends the item, so its
            first block goes on the marker's line, the marker padded to the
            block's column, as an empty item's does (P52). The list serializer
            indents a part that starts with a marker by the list's indentation,
            every line of it since docling-core 2.109 and only the first
            before, so the lines after the first are written in from the
            list's indentation rather than from the margin (docs/09 P10-35).
            """
            at, marker = self._bare[block.block_of]
            lines = block.text.split("\n")
            column = len(lines[0]) - len(lines[0].lstrip(" "))
            lines[0] = marker.ljust(column - at) + lines[0][column:]
            # Every line of the block but a blank one is at `column` or past it.
            lines[1:] = [text[at:] for text in lines[1:]]
            return _Part(
                text="\n".join(lines),
                spans=[*line.spans, *block.spans],
                block_of=block.block_of,
            )

    _HOLDING[base] = _Holding
    return _Holding


#: The backend methods `_reading_terms` overrides or calls, private to docling
#: as `_BACKEND_HOOKS` are, so `extract` checks they are still there.
_TERM_HOOKS = (
    "_add_list_item_with_content",
    "_process_list_item_nested_content",
    "_use_list_item_context",
)
#: Each backend `_reading_terms` has made, by the class it extends, built once
#: as `_HOLDING`'s serializers are.
_TERM_READERS: dict[type, type] = {}


def _reading_terms(base: type[Any]) -> type[Any]:
    """`base`, docling's HTML backend or a subclass, reading what a
    description-list term holds.

    The backend reads a term (`<dt>`) for its text alone, leaving out its
    lists and tables. Unlike a list item's or a description's, what a term
    holds is never visited after, so a picture, a table or a list in a term
    was dropped from every surface, with no warning, and a dropped picture
    left the pictures one short of the snapshot's images, which omits every
    OCR annotation on the page (docs/09 P60). This backend visits a term as
    the backend visits a list item, in document order once the term's item is
    made, so what it holds goes inside the term. A term the backend made no
    item of, which `mark_empty_items` gives one wherever it can, has what it
    holds put in the description list in its place, as a list item's
    checkbox puts it, rather than nowhere.
    """
    made = _TERM_READERS.get(base)
    if made is not None:
        return made

    class _TermReader(base):
        def _add_list_item_with_content(  # type: ignore[no-untyped-def]
            self, tag, doc, parent, *args: Any, **kwargs: Any
        ):
            item = super()._add_list_item_with_content(
                tag, doc, parent, *args, **kwargs
            )
            if tag.name == "dt":
                with self._use_list_item_context(item):
                    self._process_list_item_nested_content(tag, doc, set())
            return item

    _TERM_READERS[base] = _TermReader
    return _TermReader


#: The concrete `Path` of this platform, which `_LinkTarget` must be to be
#: one: a `PosixPath` cannot be made on Windows, nor a `WindowsPath` elsewhere.
_NATIVE_PATH: type[Path] = type(Path())


class _LinkTarget(_NATIVE_PATH):  # type: ignore[misc,valid-type]
    """A link's target as the page writes it, where docling holds a `Path`.

    The backend keeps a target that is not an absolute URL as a `Path`, and
    docling-core writes a path's `as_posix()`. A path normalizes what it is
    given, and a URL means what it says: `docs/` lost its slash and `./a` its
    `./` everywhere, and on Windows `//host/x`, a URL naming a host, was read
    as a network share and written `//host/x/` (docs/09 P92). This is the
    path docling asks for, written, compared and copied as the text it was
    made from.
    """

    def __new__(cls, text: str) -> _LinkTarget:
        target: _LinkTarget = super().__new__(cls, text)
        target.__dict__["text"] = text
        return target

    @property
    def _text(self) -> str | None:
        """The text this was made from. None on a path pathlib derived from
        one (its parent, say) through 3.11's constructor, which is a path."""
        text: str | None = self.__dict__.get("text")
        return text

    def with_segments(self, *segments: Any) -> Path:
        """A path derived from a link's target (3.12 on) is a path."""
        return _NATIVE_PATH(*segments)

    def as_posix(self) -> str:
        text = self._text
        return super().as_posix() if text is None else text

    def __str__(self) -> str:
        text = self._text
        return super().__str__() if text is None else text

    def __repr__(self) -> str:
        return f"{type(self).__name__}({str(self)!r})"

    def __eq__(self, other: object) -> bool:
        if isinstance(other, _LinkTarget):
            return str(self) == str(other)
        return NotImplemented

    def __hash__(self) -> int:
        return hash(str(self))

    def __reduce__(self) -> tuple[type[_LinkTarget], tuple[str]]:
        return type(self), (str(self),)


#: The backend methods `_keeping_link_targets` overrides or calls, private to
#: docling as `_BACKEND_HOOKS` are, so `extract` checks they are still there.
_LINK_HOOKS = ("_use_hyperlink", "_resolve_relative_path")
#: Each backend `_keeping_link_targets` has made, by the class it extends.
_LINK_KEEPERS: dict[type, type] = {}


def _keeping_link_targets(base: type[Any]) -> type[Any]:
    """`base`, docling's HTML backend or a subclass, keeping each link's target
    as the page writes it (`_LinkTarget`, docs/09 P92).

    The backend resolves a link's `href` (`_resolve_relative_path`, which with
    no base path strips its whitespace and a `file://`) and makes an `AnyUrl`
    of it, or a `Path` where that fails. Where it made a path, this puts in
    its place a `_LinkTarget` of the same resolved text, for as long as the
    backend reads the link; an `AnyUrl` is left as it is.
    """
    made = _LINK_KEEPERS.get(base)
    if made is not None:
        return made

    class _LinkKeeper(base):
        #: The target the backend gives what it reads, docling's own attribute.
        hyperlink: Any

        @contextmanager
        def _use_hyperlink(self, tag: Any) -> Iterator[None]:
            with super()._use_hyperlink(tag):
                href = tag.get("href")
                if (
                    isinstance(href, str)
                    and href
                    and isinstance(self.hyperlink, PurePath)
                ):
                    try:
                        resolved = self._resolve_relative_path(href)
                    except ValueError:
                        resolved = href
                    self.hyperlink = _LinkTarget(resolved)
                yield None

    _LINK_KEEPERS[base] = _LinkKeeper
    return _LinkKeeper


#: The backend methods `_reading_descriptions` overrides or calls, private to
#: docling as `_BACKEND_HOOKS` are, so `extract` checks they are still there.
_DESCRIPTION_HOOKS = ("_extract_text_and_hyperlink_recursively", "_handle_list")
#: Each backend `_reading_descriptions` has made, by the class it extends.
_DESCRIPTION_READERS: dict[type, type] = {}


def _descriptions_hooked() -> bool:
    """Whether docling's backend still has everything `_reading_descriptions`
    uses: its methods, the character it reads a `<br>` as, and the reading of
    a text's runs."""
    from docling.backend import html_backend

    return (
        all(
            hasattr(html_backend.HTMLDocumentBackend, hook)
            for hook in _DESCRIPTION_HOOKS
        )
        and isinstance(getattr(html_backend, "_BR_SENTINEL", None), str)
        and hasattr(
            getattr(html_backend, "AnnotatedTextList", None), "simplify_text_elements"
        )
    )


def _reading_descriptions(base: type[Any]) -> type[Any]:
    """`base`, docling's HTML backend or a subclass, reading a description
    beside the description list it holds.

    The backend reads a description (`<dd>`) whose own child is a description
    list for that list alone: it hangs the list off the term, so a description
    holding only the list is not indented twice, and never reads the
    description's text, so text beside the list was dropped from every
    surface, with no warning, and with no term the list went too (docs/09
    P73). This backend leaves that reading to a description it loses nothing
    of, one with a term and no text of its own; any other is read as every
    other description is, an item with its text and what it holds inside it.
    """
    made = _DESCRIPTION_READERS.get(base)
    if made is not None:
        return made
    from docling.backend.html_backend import _BR_SENTINEL

    class _DescriptionReader(base):
        def _own_text(self, tag: Any) -> str:
            """The text of `tag`, a term or a description, as
            `_add_list_item_with_content` reads it for the item it makes, which
            it makes no item of when that is empty. A description's code that
            `base` reads as a block of its own (P50) is no text of it."""
            is_code_block = getattr(self, "_is_code_block", None)
            if is_code_block is None or tag.name not in _CODE_ITEM_TAGS:
                return self._item_text(tag)
            # As P50's `_add_list_item_with_content` reads the item's text.
            self._reading = frozenset(
                id(pre) for pre in tag.find_all("pre") if is_code_block(pre, tag)
            )
            try:
                return self._item_text(tag)
            finally:
                self._reading = frozenset()

        def _item_text(self, tag: Any) -> str:
            parts = self._extract_text_and_hyperlink_recursively(
                tag, ignore_list=True, find_parent_annotation=True
            ).simplify_text_elements()
            return "".join(part.text for part in parts).strip()

        def _wrap_description_lists(self, dl: Any) -> list[Any]:
            """Each description of `dl` that docling would read for its
            description list alone, made to read as a description.

            The backend reads a description as a description unless a
            description list is its own child, so that list is put inside a
            `<div>`, which the backend walks through and reads no text from.
            The wrappers are returned for the caller to take out again.
            """
            wrappers: list[Any] = []
            # The term the backend hangs a description's list off, when it made
            # an item of it: when its text, a `<br>` alone included, is not
            # empty. Read only for a description holding a description list.
            term = None
            # In the order the backend reads them, a group's among them: the
            # backend reads through a `<div>` around a term and its
            # descriptions, so a grouped description holding text and a list
            # lost its text too (docs/09 P72-6).
            for child in _terms_and_descriptions(dl):
                if child.name == "dt":
                    term = child
                    continue
                inner = child.find_all("dl", recursive=False)
                # A `<br>`, which the backend reads as U+E000, is no text of
                # the description's: beside its list it loses only the line
                # break, and made an item it would carry the character into
                # every surface (docs/09 P56).
                if inner and (
                    term is None
                    or not self._own_text(term)
                    or self._own_text(child).replace(_BR_SENTINEL, "").strip()
                ):
                    wrappers += (each.wrap(self.soup.new_tag("div")) for each in inner)
            return wrappers

        def _handle_list(self, tag, doc):  # type: ignore[no-untyped-def]
            if tag.name != "dl" or getattr(self, "soup", None) is None:
                return super()._handle_list(tag, doc)
            wrappers = self._wrap_description_lists(tag)
            try:
                return super()._handle_list(tag, doc)
            finally:
                # The page's tree as parsed, for whatever reads it next.
                for wrapper in wrappers:
                    wrapper.unwrap()

    _DESCRIPTION_READERS[base] = _DescriptionReader
    return _DescriptionReader


def _terms_and_descriptions(dl: Any) -> list[Any]:
    """The `<dt>` and `<dd>` elements of `dl`, in order, those a `<div>` groups
    included, however deep the `<div>`s go: the elements docling-slim 2.137's
    backend reads as the list's (docs/09 P72-6)."""
    found: list[Any] = []
    for child in dl.find_all(["dt", "dd", _GROUP_TAG], recursive=False):
        if child.name == _GROUP_TAG:
            found += _terms_and_descriptions(child)
        else:
            found.append(child)
    return found


def _docling_reading(body: str) -> Any:
    """docling's own HTML backend's document for `body`, none of WebShot's
    layers applied: what `extract` asks of the backend's behaviour."""
    from docling.backend.html_backend import HTMLDocumentBackend
    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.document import InputDocument

    page = f"<html><body><h1>Probe</h1>{body}</body></html>".encode()
    in_doc = InputDocument(
        path_or_stream=BytesIO(page),
        format=InputFormat.HTML,
        backend=HTMLDocumentBackend,
        filename="probe.html",
    )
    return HTMLDocumentBackend(in_doc=in_doc, path_or_stream=BytesIO(page)).convert()


@cache
def _backend_reads_groups() -> bool:
    """Whether docling's backend reads the terms and descriptions a `<div>`
    groups in a description list, as docling-slim 2.137 does and 2.132 did not.

    Asked of the backend's behaviour, not of its version: a grouped term it
    reads is an item of the document (docs/09 P72-6).
    """
    document = _docling_reading("<dl><div><dt>Probe term</dt><dd>Probe</dd></div></dl>")
    return any(item.text == "Probe term" for item in document.texts)


@cache
def _backend_keeps_held_items() -> bool:
    """Whether docling's backend makes an item of a list item whose only
    content is a picture or a table, as docling-slim 2.137 does and 2.132 did
    not: on a page `mark_empty_items` cannot mark, that decides what the
    warning says is lost (docs/09 P52-7)."""
    from docling_core.types.doc.document import ListItem

    document = _docling_reading(
        "<ul><li><img src='probe.png' alt='Probe'></li>"
        "<li><table><tr><td>Probe cell</td></tr></table></li></ul>"
    )
    return sum(isinstance(item, ListItem) for item in document.texts) == 2


#: The backend methods `_reading_groups` overrides or calls, private to docling
#: as `_BACKEND_HOOKS` are, so `extract` checks they are still there.
_GROUP_HOOKS = ("_handle_list", "_is_invisible_tag")
#: Each backend `_reading_groups` has made, by the class it extends, built once
#: as `_reading_terms`' are.
_GROUP_READERS: dict[type, type] = {}


def _reading_groups(base: type[Any]) -> type[Any]:
    """`base`, docling's HTML backend or a subclass, reading the terms and
    descriptions a `<div>` groups in a description list as the list's, and
    leaving a hidden group's out.

    docling-slim 2.132's backend read only a description list's own `<dt>`
    and `<dd>` children, so a `<div>` grouping a term with its descriptions,
    which HTML allows and design systems' summary lists use, dropped the group
    from every surface, text and all, with no warning, and a picture in it
    left the pictures short of the snapshot's images (docs/09 P72). 2.137's
    reads through every such `<div>`, the hidden ones too, though it leaves a
    hidden `<dt>` or `<dd>` out (P72-6). This backend takes a `<div>` the
    backend reads as hidden, which in a snapshot is one marked `aria-hidden`,
    out of the list while `base` reads it, so what it holds stays out of the
    document, as a hidden term does. Where the backend does not read through a
    group (`_backend_reads_groups`), it takes the other groups' `<div>`s away
    first, as it did for 2.132. `extract` makes this the outermost of the
    backends that read a list (only the footer layer, which reads none, is
    outside it), so a list is read this way before anything else reads it.
    """
    made = _GROUP_READERS.get(base)
    if made is not None:
        return made
    from bs4 import Comment

    class _GroupReader(base):
        def _handle_list(self, tag, doc):  # type: ignore[no-untyped-def]
            if tag.name.lower() != "dl":
                return super()._handle_list(tag, doc)
            # Each hidden group stands aside, a comment in its place, which
            # the backend reads nothing of, and is put back once the list is
            # read: the page's tree as parsed, for whatever reads it next.
            held = []
            for group in self._hidden_groups(tag):
                place = Comment("")
                group.replace_with(place)
                held.append((group, place))
            if not _backend_reads_groups():
                self._ungrouping(tag)
            try:
                return super()._handle_list(tag, doc)
            finally:
                for group, place in held:
                    place.replace_with(group)

        def _hidden_groups(self, tag):  # type: ignore[no-untyped-def]
            """The hidden `<div>`s the backend would read through in `tag`."""
            hidden = []
            for child in tag.find_all(_GROUP_TAG, recursive=False):
                if self._is_invisible_tag(child):
                    hidden.append(child)
                else:
                    hidden += self._hidden_groups(child)
            return hidden

        def _ungrouping(self, tag) -> None:  # type: ignore[no-untyped-def]
            """`tag`'s terms and descriptions as its own, out of their `<div>`s."""
            groups = tag.find_all(_GROUP_TAG, recursive=False)
            while groups:
                for group in groups:
                    group.unwrap()
                groups = tag.find_all(_GROUP_TAG, recursive=False)

    _GROUP_READERS[base] = _GroupReader
    return _GroupReader


def _aligned(
    items: Sequence[_Item], facts: Sequence[_Fact]
) -> list[tuple[_Item, _Fact]] | None:
    """Pair backend items with snapshot-parser facts by document order.

    Both attachment passes (asset OCR to pictures, captions to tables) rest on
    the two parsers agreeing about element count and order — the backend
    records no join key.  The backend only ever *skips or merges* elements the
    snapshot parser counts (nested tables flatten, an image inside `<pre>`
    yields no picture), so equal counts prove the sets match and the pairing
    is sound; unequal counts mean any pairing would be a guess.  Guessing
    would silently mis-attribute OCR text (risk R16), and failing the whole
    capture over an attachment is disproportionate — so a mismatch returns
    None, the caller skips the attachment, and the degradation surfaces as a
    manifest warning per the failure philosophy (docs/02): the full records
    still live in assets.json.
    """
    if len(items) != len(facts):
        return None
    return list(zip(items, facts, strict=True))


def _outside_chrome(
    items: Sequence[_Item], positions: Sequence[_Position]
) -> list[_Item] | None:
    """The items whose snapshot element stands outside page chrome.

    Paired by document order, as `_aligned` pairs them. When the counts
    disagree, every furniture item still came from an element where the
    backend files furniture (it only skips or merges), so if those elements
    are all chrome no furniture item is content, and if none is chrome every
    one is. Elements of both kinds there leave no answer, and None says so.
    """
    aligned = _aligned(items, positions)
    if aligned is not None:
        return [item for item, position in aligned if not position.chrome]
    filed = [position.chrome for position in positions if position.furniture]
    if filed and all(filed):
        return []
    if filed and not any(filed):
        return list(items)
    return None


def _captions_missing(
    snapshot: Sequence[str], carried: Sequence[str], *, clean: Callable[[str], str]
) -> list[str]:
    """The snapshot's table captions that no table in the document carries.

    Compared as whitespace-collapsed text and as a multiset, so two tables
    captioned alike need two carried captions.  An empty caption is a table
    without one, not a caption to find.  Both sides go through `clean`, which
    writes text as the backend does, as `_SnapshotFacts` compares chrome: the
    backend writes a caption's curly quote straight, so the page's spelling
    would report missing a caption the document carries (docs/09 P58).
    """
    remaining = [" ".join(clean(text).split()) for text in carried]
    missing: list[str] = []
    for caption in snapshot:
        wanted = " ".join(clean(caption).split())
        if not wanted:
            continue
        if wanted in remaining:
            remaining.remove(wanted)
        else:
            missing.append(caption)
    return missing


def _check_total_table_cells(document: Any) -> None:
    """Refuse a document whose tables declare more grid cells in total than
    docling-core allows, as docling-core itself would, but here.

    Since 2.103.1 docling-core bounds each table's grid (a table past
    `max_table_cells` fails as the backend makes it, inside the bridge's
    parse) and the sum over a document (`max_total_table_cells`). The sum is
    checked only when a model holding the document is validated, which the
    chunker's serializer is first to do, outside the parse: a page past it
    ended the capture in a raw ValidationError rather than the bridge's
    error (docs/09 P95-2). A docling-core without the setting has no limit.
    """
    try:
        from docling_core.utils.settings import settings
    except ImportError:
        return
    limit = getattr(settings, "max_total_table_cells", None)
    if limit is None:
        return
    total = sum(
        max(table.data.num_rows, 0) * max(table.data.num_cols, 0)
        for table in document.tables
    )
    if total > limit:
        raise ValueError(
            f"the page's tables declare {total} cells in total, past "
            f"docling-core's limit of {limit} (max_total_table_cells)"
        )


#: The elements the backend makes a list item of and then walks for nested
#: content: a list item and a description. A term (`<dt>`) is walked too
#: (`_reading_terms`), but for its pictures, tables and lists: its code stays
#: in its line, as the backend reads it.
_CODE_ITEM_TAGS = frozenset({"li", "dd"})
#: An element between an item and its `<pre>` that the backend reads as a
#: block of its own, so the code is that block's, not the item's.
_CODE_HOLDING_BLOCKS = frozenset({"ul", "ol", "dl", "table", "pre"})
#: What the backend gives an item of its own when it walks a list item's
#: nested content, and makes nothing of inside a `<pre>` it reads as code.
_NESTED_CONTENT_TAGS = ["img", "ul", "ol", "dl", "table"]
#: A line ending, as CommonMark reads one: a carriage return on its own is one.
_LINE_END_RE = re.compile(r"\r\n|\r|\n")
#: The blank lines before a `<pre>`'s first line of text.
_LEADING_BLANK_LINES_RE = re.compile(r"(?:[^\S\r\n]*(?:\r\n|\r|\n))+")
#: Elements a browser lays out as blocks, so in a `<pre>` each of them starts
#: a line and ends one: Docusaurus writes each line of code as a `<div>`
#: ending in a `<br>`, with no line ending between them (docs/09 P55).
_PRE_LINE_TAGS = frozenset(
    {
        "address",
        "article",
        "aside",
        "blockquote",
        "dd",
        "details",
        "div",
        "dl",
        "dt",
        "figcaption",
        "figure",
        "footer",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "header",
        "hr",
        "li",
        "main",
        "nav",
        "ol",
        "p",
        "pre",
        "section",
        "summary",
        "table",
        "tr",
        "ul",
    }
)
#: The elements outside `INLINE_TAGS` that end a line or stand on lines of
#: their own, so the backend reads the text either side of one as separate
#: lines or items, or within one item with a space of its own between (its
#: `_PARA_BREAKERS`): the blocks above, the parts of a table and a form, and
#: a line break. Every other element is drawn beside the text it stands in,
#: an image or a control, whose own text (a `<select>`'s options, a
#: `<textarea>`'s) the backend reads into the line too, so `_InlineJoins`
#: keeps the text either side of it apart.
_LINE_SEPARATING_TAGS = _PRE_LINE_TAGS | frozenset(
    {
        "body",
        "br",
        "caption",
        "center",
        "col",
        "colgroup",
        "fieldset",
        "form",
        "head",
        "hgroup",
        "html",
        "legend",
        "tbody",
        "td",
        "tfoot",
        "th",
        "thead",
        "title",
    }
)
#: The backend methods `_code_block_backend` overrides or calls. They are
#: private to docling, so `extract` checks they are still there.
_BACKEND_HOOKS = (
    "_add_list_item_with_content",
    "_clean_unicode",
    "_code_language_hint",
    "_extract_text_and_hyperlink_recursively",
    "_handle_block",
    "_is_suppressed_tag",
    "_make_prov",
    "_make_text_prov",
    "_process_nested_element",
)
#: What `_code_block_backend` reads from the backend's module: the character
#: the backend puts in place of each `<br>`, and its guess at a code's language.
_BACKEND_MODULE_HOOKS = ("_BR_SENTINEL", "detect_code_language")


def _without_edge_blank_lines(text: str) -> str:
    """`text` without the blank lines before its first line of text and after
    its last. A line's own indentation is the code's; a line of only
    whitespace is not, and the HTML parser drops a line ending just after
    `<pre>`, which docling's parser keeps."""
    leading = _LEADING_BLANK_LINES_RE.match(text)
    if leading:
        text = text[leading.end() :]
    ending = _LINE_END_RE.search(text, len(text.rstrip()))
    return text[: ending.start()] if ending else text


def _backend_hooked() -> bool:
    """Whether docling's HTML backend still has all `_code_block_backend` uses."""
    from docling.backend import html_backend

    return all(
        hasattr(html_backend.HTMLDocumentBackend, hook) for hook in _BACKEND_HOOKS
    ) and all(hasattr(html_backend, hook) for hook in _BACKEND_MODULE_HOOKS)


@cache
def _code_block_backend() -> type[Any]:
    """docling's HTML backend, reading a list item's `<pre>` as a block of code.

    The backend reads a list item's text from everything the item holds but
    its lists and tables, and joins each run of whitespace in it. A `<pre>`
    there was a `code` part of the item's line, its lines joined into one, and
    the code of an item that opened with it was the item's own text, no longer
    code (docs/09 P50). This backend reads that `<pre>` as it reads one outside
    a list, a `code` item holding its lines, and makes it a child of the item,
    walked in the order the item holds it, as the item's lists are. An item
    whose only text was its code becomes an item with no text that holds the
    code.

    It reads every `<pre>` as the page lays its text out, into one `code`
    item (docs/09 P55). The backend strips each text node in it, drops one of
    only whitespace unless it is only line endings, joins what is left with a
    space, and strips the result, so highlighted code, whose every token is an
    element, lost its indentation and most of its lines, and the first line of
    any code its indentation. Code with emphasis or a link in it was several
    runs, each a `code` item of an inline group, written inline with its lines
    joined; one inside a link the backend reread without its lines.
    """
    from bs4.element import NavigableString, PreformattedString, Tag
    from docling.backend import html_backend
    from docling.backend.html_backend import AnnotatedTextList, HTMLDocumentBackend

    class _CodeBlockBackend(HTMLDocumentBackend):
        #: The `<pre>` elements, by id, of the item whose own text is being read.
        _reading: frozenset[int] = frozenset()

        def _pre_text(self, pre: Any) -> str:
            """The text of `pre` as the page lays it out, blank edge lines and all.

            Each text node as it is, a `<br>` a line ending, and an element a
            browser lays out as a block on lines of its own. An element the
            backend hides, and a comment, give no text, as they give the
            backend's own reading none.
            """
            parts: list[str] = []
            # A block closed or opened since the last text, so the next text
            # starts a line, unless the text before it ended one.
            pending = False

            def add(text: str) -> None:
                nonlocal pending
                if not text:
                    return
                if pending and parts and not parts[-1].endswith(("\n", "\r")):
                    parts.append("\n")
                pending = False
                parts.append(text)

            def walk(node: Any) -> None:
                nonlocal pending
                for child in node.children:
                    if isinstance(child, PreformattedString):
                        continue
                    if isinstance(child, NavigableString):
                        add(str(child).replace(html_backend._BR_SENTINEL, "\n"))
                    elif isinstance(child, Tag) and not self._is_suppressed_tag(child):
                        block = child.name in _PRE_LINE_TAGS
                        pending = pending or block
                        walk(child)
                        pending = pending or block

            walk(pre)
            return "".join(parts)

        def _gutter_code(self, table: Any) -> Any:
            """The `<pre>` of code that `table` sets beside its line numbers.

            Pygments, Rouge and Chroma number a block's lines in a table of one
            row: a `<pre>` of the numbers, one a line, and a `<pre>` of the
            code. The backend wrote it as a table row, the code on one line.
            A table is one only if it holds nothing else, no other row, cell
            or text, and its numbers count up by one, with no fewer of them
            than the code has lines.
            """
            rows = table.find_all("tr")
            if len(rows) != 1:
                return None
            cells = rows[0].find_all(["td", "th"], recursive=False)
            held = [cell.find_all("pre") for cell in cells]
            if len(cells) != 2 or any(len(pres) != 1 for pres in held):
                return None
            pres = [pre for (pre,) in held]
            if any(self._is_suppressed_tag(pre) for pre in pres):
                return None
            # By identity: bs4 compares two tags by their markup.
            beside = (
                text
                for text in table.find_all(string=True)
                if not any(parent is pre for parent in text.parents for pre in pres)
            )
            if any(
                text.replace(html_backend._BR_SENTINEL, "").strip() for text in beside
            ):
                return None
            numbers, code = (
                _without_edge_blank_lines(self._pre_text(pre)) for pre in pres
            )
            lines = _LINE_END_RE.split(numbers)
            if not code.strip() or not all(
                re.fullmatch(r"\s*[0-9]+\s*", line) for line in lines
            ):
                return None
            first = int(lines[0])
            if [int(line) for line in lines] != list(range(first, first + len(lines))):
                return None
            if len(_LINE_END_RE.split(code)) > len(lines):
                return None
            return pres[1]

        def _handle_block(self, tag: Any, doc: Any) -> Any:
            if tag.name.lower() == "table":
                code = self._gutter_code(tag)
                if code is not None:
                    # The code, as a `<pre>` on its own; the numbers are the
                    # page's count of its lines (docs/09 P55).
                    return self._handle_block(code, doc)
            if tag.name.lower() != "pre":
                return super()._handle_block(tag, doc)
            orig = _without_edge_blank_lines(self._pre_text(tag))
            if not orig.strip():
                return []
            # The backend's own runs, for what annotates them: a link or
            # formatting all of the code has is the code item's, as the
            # backend gave one run's to its item. Parts of it have no field.
            runs = [
                run
                for run in self._extract_text_and_hyperlink_recursively(
                    tag, find_parent_annotation=True, keep_newlines=True
                )
                if run.text.strip()
            ]

            def common(values: list[Any]) -> Any:
                return (
                    values[0]
                    if values and values.count(values[0]) == len(values)
                    else None
                )

            text = HTMLDocumentBackend._clean_unicode(orig)
            source_tag_id = common([run.source_tag_id for run in runs])
            code = doc.add_code(
                parent=self.parents[self.level],
                text=text,
                orig=orig,
                code_language=html_backend.detect_code_language(
                    text, hint=self._code_language_hint(tag)
                ),
                content_layer=self.content_layer,
                formatting=common([run.formatting for run in runs]),
                hyperlink=common([run.hyperlink for run in runs]),
                prov=self._make_prov(text=text, tag=tag, source_tag_id=source_tag_id),
            )
            return [code.get_ref()]

        def _is_code_block(self, pre: Any, item: Any) -> bool:
            """Whether `item` holds `pre` as a block of code of its own.

            A list or table between the two reads the `<pre>` as its own
            content, and a `<pre>` the backend hides, or that is in an element
            it hides, or that holds no text, gave the item no text, so it stays
            out. So does one that holds an image, a list or a table, which
            walking the item made an item of its own.
            """
            node = pre
            while node is not None and node is not item:
                if self._is_suppressed_tag(node) or (
                    node is not pre and node.name in _CODE_HOLDING_BLOCKS
                ):
                    return False
                node = node.parent
            if node is not item:
                return False
            # An image, list or table in the `<pre>` the item's nested content
            # gave its own item, which `_handle_block` would drop.
            if pre.find(_NESTED_CONTENT_TAGS) is not None:
                return False
            # As `_handle_block` reads a `<pre>`.
            return bool(self._pre_text(pre).strip())

        def _add_list_item_with_content(
            self,
            tag: Any,
            doc: Any,
            parent: Any,
            enumerated: bool = False,
            marker: str = "",
            extra_formatting: Any = None,
        ) -> Any:
            code = (
                [pre for pre in tag.find_all("pre") if self._is_code_block(pre, tag)]
                if tag.name in _CODE_ITEM_TAGS
                else []
            )
            self._reading = frozenset(map(id, code))
            try:
                item = super()._add_list_item_with_content(
                    tag=tag,
                    doc=doc,
                    parent=parent,
                    enumerated=enumerated,
                    marker=marker,
                    extra_formatting=extra_formatting,
                )
            finally:
                self._reading = frozenset()
            if item is None and code:
                # The code was all the item's text. The backend makes no item
                # of one with none, so its code would go with it.
                item = doc.add_list_item(
                    text="",
                    enumerated=enumerated,
                    marker=marker,
                    parent=parent,
                    content_layer=self.content_layer,
                    prov=self._make_text_prov(text="", tag=tag),
                )
            return item

        def _extract_text_and_hyperlink_recursively(
            self,
            item: Any,
            ignore_list: bool = False,
            find_parent_annotation: bool = False,
            keep_newlines: bool = False,
        ) -> Any:
            # `ignore_list` is how the backend reads an item's own text.
            if ignore_list and id(item) in self._reading:
                return AnnotatedTextList()
            return super()._extract_text_and_hyperlink_recursively(
                item,
                ignore_list=ignore_list,
                find_parent_annotation=find_parent_annotation,
                keep_newlines=keep_newlines,
            )

        def _process_nested_element(
            self, elem: Any, li: Any, doc: Any, processed_elements: set[int]
        ) -> None:
            if (
                getattr(elem, "name", None) == "pre"
                and id(elem) not in processed_elements
                and li.name in _CODE_ITEM_TAGS
                and self._is_code_block(elem, li)
            ):
                processed_elements.add(id(elem))
                # Under the item, as the backend reads a `<pre>` anywhere else.
                self._handle_block(elem, doc)
                return
            super()._process_nested_element(elem, li, doc, processed_elements)

    return _CodeBlockBackend


@cache
def _code_block_serializers() -> tuple[type[Any], type[Any]]:
    """docling's Markdown and plain-text serializers for a text, writing a list
    item's block of code inside the item.

    docling-core writes each child of a list item on a line of its own and
    indents only the first line of each, to the item's depth. A block of code
    under an item had its fence there and every other line at the margin, so
    at depth 1 the fence ended the list (docs/09 P50). These write every line
    of it at the item's content column: the column docling indents the item's
    nested list to, or past the item's marker where that is wider, as
    CommonMark needs. A blank line in the code stays empty, and a carriage
    return is a line break, as CommonMark reads one. The fence is three
    backticks, or one more than the code's longest run of them, so no line of
    the code closes it. An item that has no text of its own and opens with its
    code writes the code's first line on its marker's line, `-   ````: a
    marker alone on a line is an empty item, which under an item's text reads
    as a setext underline. In a table cell, which docling writes on one line,
    an item's code is inline code on the item's line, its whitespace joined,
    as the backend wrote it there before. Other code in a cell is the block
    docling wrote there before 2.109, with nothing after its opening fence:
    docling-core 2.109 writes the code's language there, which on the cell's
    one line is inline code, so the language read as the code's first word
    (docs/09 P10-35).
    """
    from docling_core.transforms.serializer.common import create_ser_result
    from docling_core.transforms.serializer.markdown import (
        MarkdownParams,
        MarkdownTextSerializer,
    )
    from docling_core.transforms.serializer.plain_text import PlainTextTextSerializer
    from docling_core.types.doc.document import CodeItem, ListGroup, ListItem
    from docling_core.types.doc.labels import CodeLanguageLabel

    def _depth(item: Any, doc: Any) -> int:
        """How many lists `item` is in, which is how deep docling indents it."""
        depth = 0
        node = item
        while node.parent is not None:
            node = node.parent.resolve(doc)
            depth += isinstance(node, ListGroup)
        return depth

    def _codes(item: Any, doc: Any) -> list[Any]:
        return [
            child
            for child in (ref.resolve(doc) for ref in item.children)
            if isinstance(child, CodeItem)
        ]

    class _CodeBlocks:
        def serialize(
            self,
            *,
            item: Any,
            doc_serializer: Any,
            doc: Any,
            is_inline_scope: bool = False,
            visited: set[str] | None = None,
            **kwargs: Any,
        ) -> Any:
            written = None
            if not is_inline_scope and isinstance(item, CodeItem | ListItem):
                written = self._in_item(item, doc_serializer, doc, visited, kwargs)
            if written is not None:
                return written
            return self._docling(
                item, doc_serializer, doc, is_inline_scope, visited, kwargs
            )

        def _docling(
            self,
            item: Any,
            doc_serializer: Any,
            doc: Any,
            is_inline_scope: bool,
            visited: set[str] | None,
            kwargs: dict[str, Any],
        ) -> Any:
            return super().serialize(  # type: ignore[misc]
                item=item,
                doc_serializer=doc_serializer,
                doc=doc,
                is_inline_scope=is_inline_scope,
                visited=visited,
                **kwargs,
            )

        def _in_item(
            self,
            item: Any,
            doc_serializer: Any,
            doc: Any,
            visited: set[str] | None,
            kwargs: dict[str, Any],
        ) -> Any:
            """`item` written with the code of its list item, or None to leave it."""
            args = (doc_serializer, doc)
            if kwargs.get("in_table_cell"):
                if isinstance(item, CodeItem):
                    return self._without_language(item, *args, visited, kwargs)
                # Each code on the item's line, as inline code.
                if not isinstance(item, ListItem) or visited is None:
                    return None
                codes = [
                    code for code in _codes(item, doc) if code.self_ref not in visited
                ]
                if not codes:
                    return None
                line = self._docling(item, *args, False, visited, kwargs)
                inline = [
                    " ".join(
                        self._docling(code, *args, True, set(), kwargs).text.split()
                    )
                    for code in codes
                ]
                visited.update(code.self_ref for code in codes)
                return create_ser_result(
                    text=" ".join([line.text.rstrip(), *inline]),
                    span_source=[
                        line,
                        *(create_ser_result(span_source=code) for code in codes),
                    ],
                )
            if isinstance(item, CodeItem):
                owner = item.parent.resolve(doc) if item.parent else None
                params = MarkdownParams(**kwargs)
                if isinstance(owner, ListItem):
                    column = self._column(owner, *args, params, kwargs)
                    return create_ser_result(
                        text=_indented(
                            self._lines(item, *args, params, kwargs),
                            column,
                            " " * column,
                        ),
                        span_source=item,
                    )
                if not params.format_code_blocks or item.captions:
                    return None
                # At the margin, as docling writes it, in a fence no line of
                # the code closes (docs/09 P55).
                return create_ser_result(
                    text="\n".join(self._lines(item, *args, params, kwargs)),
                    span_source=item,
                )
            if item.text or not item.children or visited is None:
                return None
            code = item.children[0].resolve(doc)
            if not isinstance(code, CodeItem) or code.self_ref in visited:
                return None
            params = MarkdownParams(**kwargs)
            line = self._docling(item, *args, False, visited, kwargs)
            column = self._column(item, *args, params, kwargs)
            # The list writes its own indentation before each line of the
            # item's part, every line since docling-core 2.109 and only the
            # first before, so the code is written in from there (P10-35).
            indent = (_depth(item, doc) - 1) * params.indent
            visited.add(code.self_ref)
            text = _indented(
                self._lines(code, *args, params, kwargs),
                column - indent,
                line.text.strip().ljust(column - indent),
            )
            return create_ser_result(
                text=text,
                span_source=[line, create_ser_result(span_source=code)],
            )

        def _without_language(
            self,
            code: Any,
            doc_serializer: Any,
            doc: Any,
            visited: set[str] | None,
            kwargs: dict[str, Any],
        ) -> Any:
            """`code` in a table cell as docling writes it, but for its
            language, or None to leave it to docling.

            docling-core 2.109 writes the language it knows a block's code is
            in after the opening fence, as ```` ```python ````. A cell is
            written on one line, where a fence is inline code, so the
            language read as the code's first word (docs/09 P10-35). The block
            is written as of code in no known language, as before 2.109.
            """
            if code.code_language == CodeLanguageLabel.UNKNOWN:
                return None
            unknown = code.model_copy(
                update={"code_language": CodeLanguageLabel.UNKNOWN}
            )
            written = self._docling(
                unknown, doc_serializer, doc, False, visited, kwargs
            )
            return create_ser_result(text=written.text, span_source=code)

        def _lines(
            self,
            code: Any,
            doc_serializer: Any,
            doc: Any,
            params: Any,
            kwargs: dict[str, Any],
        ) -> list[str]:
            """The lines of `code` as a block, before its item's indentation.

            One line of code with a link of its own is inline code in the
            link, as docling writes it: a paragraph that is only linked code
            stays a link. docling writes more lines with a link as inline code
            too, which joins them, and wraps emphasis around a fence, which
            makes the fence text, so those are a block with neither:
            content.json keeps them, and links.json the link (docs/09 P55).
            """
            if (
                params.include_hyperlinks
                and code.hyperlink
                and not _LINE_END_RE.search(code.text)
            ):
                return [
                    self._docling(code, doc_serializer, doc, False, set(), kwargs).text
                ]
            lines = _LINE_END_RE.split(code.text)
            if not params.format_code_blocks:
                return lines
            longest = max((len(run) for run in re.findall("`+", code.text)), default=0)
            fence = "`" * max(3, longest + 1)
            return [fence, *lines, fence]

        def _column(
            self,
            item: Any,
            doc_serializer: Any,
            doc: Any,
            params: Any,
            kwargs: dict[str, Any],
        ) -> int:
            """The column list item `item`'s nested content starts at.

            Read off the item's marker, which is written with nothing it
            holds: given its code, docling-core 2.109 writes it in the item's
            line, and writing that code asks for this column again, without
            end (docs/09 P10-35).
            """
            held = {child.cref for child in item.children}
            line = self._docling(item, doc_serializer, doc, False, held, kwargs)
            marker = line.text.split(" ", 1)[0]
            depth = _depth(item, doc)
            return int(
                max(
                    depth * params.indent, (depth - 1) * params.indent + len(marker) + 1
                )
            )

    def _indented(lines: list[str], column: int, first: str) -> str:
        """`lines` at `column`, the first after `first` in place of the indentation."""
        pad = " " * column
        return "\n".join(
            [
                first + lines[0] if lines[0] else first.rstrip(),
                *(pad + line if line else "" for line in lines[1:]),
            ]
        )

    class _MarkdownText(_CodeBlocks, MarkdownTextSerializer):
        pass

    class _PlainText(_CodeBlocks, PlainTextTextSerializer):
        pass

    return _MarkdownText, _PlainText


#: The text serializer method `_item_line_alone` overrides, private to
#: docling-core as `_BACKEND_HOOKS` are docling's, so `extract` checks it is
#: still there.
_CONTINUATION_HOOKS = ("_serialize_list_continuations",)


def _continuations_hooked() -> bool:
    """Whether docling-core's text serializer still has what `_item_line_alone`
    overrides."""
    from docling_core.transforms.serializer.markdown import MarkdownTextSerializer

    return all(hasattr(MarkdownTextSerializer, hook) for hook in _CONTINUATION_HOOKS)


#: Each text serializer `_item_line_alone` has made, by the class it extends,
#: built once as `_HOLDING`'s serializers are.
_LINES_ALONE: dict[type, type] = {}


def _item_line_alone(base: type[Any]) -> type[Any]:
    """`base`, writing a list item's own line and leaving what it holds to
    its list.

    docling-core 2.109 writes the blocks a list item holds, its code,
    pictures and tables, as part of the item, each after a blank line at the
    item's content column. The bridge already writes each of those in its
    item, where a CommonMark reader reads it as the item's (docs/09 P50, P52,
    P61), and the two collided: writing an item's code asked for the item's
    line, which now wrote that code again, until Python's recursion limit;
    and an item with no text of its own had a blank line after its marker,
    which ends the item, so its picture read as a paragraph after the list
    (docs/09 P10-35). Here the item is written as before 2.109, its line
    alone, and its list writes what it holds after it, as the bridge places
    it.
    """
    made = _LINES_ALONE.get(base)
    if made is not None:
        return made

    class _ItemLineAlone(base):
        def _serialize_list_continuations(self, **kwargs: Any) -> list[Any]:
            return []

    _LINES_ALONE[base] = _ItemLineAlone
    return _ItemLineAlone


def extract(sanitized_html: str, assets: list[VisualAsset]) -> ExtractionResult:
    """Sanitized snapshot -> DoclingDocument -> serialized artifacts and seeds."""
    from docling.backend.html_backend import _BR_SENTINEL, HTMLDocumentBackend
    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.document import InputDocument
    from docling_core.transforms.chunker.hierarchical_chunker import (
        ChunkingDocSerializer,
        ChunkingSerializerProvider,
        HierarchicalChunker,
    )
    from docling_core.transforms.serializer.base import SerializationResult
    from docling_core.transforms.serializer.common import create_ser_result
    from docling_core.transforms.serializer.markdown import (
        MarkdownAnnotationSerializer,
        MarkdownDocSerializer,
        MarkdownInlineSerializer,
        MarkdownTableSerializer,
    )
    from docling_core.transforms.serializer.plain_text import PlainTextDocSerializer
    from docling_core.types.doc.document import (
        CodeItem,
        ContentLayer,
        DocItem,
        DoclingDocument,
        FloatingItem,
        Formatting,
        FormulaItem,
        GroupItem,
        InlineGroup,
        ListItem,
        NodeItem,
        PictureDescriptionData,
        PictureMiscData,
        Script,
        TextItem,
    )
    from docling_core.types.doc.labels import DocItemLabel, GroupLabel

    extraction_warnings: list[str] = []

    def _item_lists(doc: DoclingDocument) -> list[tuple[str, list[Any]]]:
        """Each of the document's lists of items (texts, tables, groups, ...)."""
        return [
            (name, value)
            for name, value in vars(doc).items()
            if isinstance(value, list)
        ]

    # The <title> tag would become a second, metadata-derived title item; the
    # page's own headings are the record. The element's shape is owned by
    # standalone_document, which defines the regex next to itself (the tag is
    # ours — body markup cannot contain <title>, it is not in the sanitizer's
    # allowlist).
    docling_html = TITLE_ELEMENT_RE.sub("", sanitized_html, count=1)
    # Each quotation's marks, which the page draws from CSS, as its text: the
    # copy every reader below reads (docs/09 P144). The checks for the
    # characters the bridge keeps for itself read it too, since the marks a
    # page's `quotes` sets are the page's.
    quoted_html = write_quotation_marks(docling_html)
    # Likewise a page carrying the stand-in for an item's missing text.
    items_markable = EMPTY_ITEM not in quoted_html and not _EMPTY_ITEM_REF_RE.search(
        quoted_html
    )
    if not items_markable:
        # docling-slim 2.137's backend makes an item of a list item holding
        # only a picture or a table itself, so on such a page those are kept;
        # the warning names what this backend loses (docs/09 P52-7).
        lost_blocks = (
            ""
            if _backend_keeps_held_items()
            else "a picture or a table that is all an item holds is left out "
            "of every surface, "
        )
        extraction_warnings.append(
            "the page contains U+FDD2, the character WebShot uses to stand in "
            "for the text of a list item with none of its own, so such items "
            "are read as docling reads them: one holding only a list has no "
            "line of its own in content.md, content.txt and chunks.jsonl, an "
            "ordered list given a start number numbers the items after it one "
            f"too low, {lost_blocks}(docs/09 P45, P52), and a description-list "
            "term holding only a picture, a table or a list has no line of its "
            "own, so what it holds and its descriptions stand in the list in "
            "its place (docs/09 P60). Where such an item or term holding a "
            "list is the first in its list, docling-core writes the list it "
            "holds in an empty item (docs/09 P10-35)."
        )
    own_line_breaks = LINE_BREAK in quoted_html or bool(
        _LINE_BREAK_REF_RE.search(quoted_html)
    )
    if own_line_breaks:
        extraction_warnings.append(
            "the page contains U+E000, the character docling's HTML backend "
            "writes for a line break while it parses: the backend deletes the "
            "page's own from its text, and one an attribute carried into a "
            "text (an image's alt text, a field's value) is read as a line "
            "break there, a space (docs/09 P56)."
        )
    # The methods the backend's subclass relies on are private to docling.
    # Without one, the page is read by docling's own backend, an item's code
    # into the item's line, and the record says so.
    hooked = _backend_hooked()
    base = _code_block_backend() if hooked else HTMLDocumentBackend
    if not hooked:
        extraction_warnings.append(
            "docling's HTML backend no longer has the methods WebShot extends to "
            "read a <pre>'s text as the page lays it out and a list item's <pre> "
            "as a block of code, so content.md, content.txt and chunks.jsonl "
            "hold code as docling reads it: highlighted code with its lines "
            "joined, a first line without its indentation, and each list item's "
            "block on one line, in its item's text (docs/09 P50, P55)."
        )
    # Likewise the methods that read what a term holds. Applied here, below
    # the footer layer: `_reading_terms` keeps one class per backend it
    # extends, and `_FooterBackend` is a new class on every call.
    if all(hasattr(HTMLDocumentBackend, hook) for hook in _TERM_HOOKS):
        base = _reading_terms(base)
    else:
        extraction_warnings.append(
            "docling's HTML backend no longer has the methods WebShot extends to "
            "read what a description-list term holds, so a picture, a table or a "
            "list in a term (<dt>) is left out of every surface (docs/09 P60)."
        )
    # And those that read a description beside the description list it holds.
    if _descriptions_hooked():
        base = _reading_descriptions(base)
    else:
        extraction_warnings.append(
            "docling's HTML backend no longer has the methods WebShot extends to "
            "read a description (<dd>) whose own child is a description list, so "
            "the description's text beside that list is left out of every "
            "surface, and with no term above the description, the list too "
            "(docs/09 P73)."
        )
    # And the methods that read a description list's grouped terms. Last of
    # the layers that read a list, so a list is read through its groups before
    # anything else reads it; below the footer layer, as the term reader is.
    if all(hasattr(HTMLDocumentBackend, hook) for hook in _GROUP_HOOKS):
        base = _reading_groups(base)
    elif _backend_reads_groups():
        # The backend reads every group itself, a hidden one too (P72-6).
        extraction_warnings.append(
            "docling's HTML backend no longer has the methods WebShot extends to "
            "leave out a hidden <div> grouping a description list's terms, so "
            "the terms and descriptions of a group marked hidden are read into "
            "every surface (docs/09 P72)."
        )
    else:
        extraction_warnings.append(
            "docling's HTML backend no longer has the methods WebShot extends to "
            "read the terms and descriptions a <div> groups in a description "
            "list, so each such group is left out of every surface, its text "
            "included (docs/09 P72)."
        )
    # And the method that makes a link's target, which reads no list, so it
    # may sit anywhere below the footer layer.
    if all(hasattr(HTMLDocumentBackend, hook) for hook in _LINK_HOOKS):
        base = _keeping_link_targets(base)
    else:
        extraction_warnings.append(
            "docling's HTML backend no longer has the methods WebShot extends to "
            "keep a link's target as the page writes it, so content.md writes a "
            "target that is not an absolute URL as docling's path of it: `docs/` "
            "without its slash, and on Windows `//host/x` as `//host/x/` "
            "(docs/09 P92)."
        )
    # Every item the backend made inside a <footer>, which stays on the
    # furniture layer whatever its text. Held as the items, not their
    # references, until the document is done changing: writing out its
    # line breaks removes an item made of one and renumbers every item
    # after it (docs/09 P56).
    made_in_footer: list[NodeItem] = []

    # Built on whichever backend reads the page, which mypy cannot follow.
    class _FooterBackend(base):  # type: ignore[misc,valid-type]
        """docling's HTML backend, with everything inside a <footer> kept there.

        The backend files a footer's content on the furniture layer, but its
        heading handler sets the body layer at every heading, inside a footer
        as anywhere, until the footer ends: a site footer's column headings
        and all that followed them reached content.md, content.txt and
        chunks.jsonl (docs/09 P65). The tree cannot say where a footer ends:
        a heading in a footer's table cell or <details> parents nothing after
        it, and content after a footer can hang from a heading group made
        inside it. The backend never deletes an item while it walks the page,
        so what it made inside a footer is what its lists gained meanwhile.
        """

        @contextmanager
        def _use_footer(self, tag: Any, doc: DoclingDocument) -> Iterator[None]:
            made = {name: len(items) for name, items in _item_lists(doc)}
            with super()._use_footer(tag, doc):
                yield
            for name, items in _item_lists(doc):
                for item in items[made.get(name, 0) :]:
                    if isinstance(item, NodeItem):
                        item.content_layer = ContentLayer.FURNITURE
                        made_in_footer.append(item)

    # `_use_footer` is private to docling too. Without it the override never
    # runs, so a page with a footer says what that costs.
    footer_hooked = hasattr(HTMLDocumentBackend, _FOOTER_HOOK)
    backend = _FooterBackend if footer_hooked else base
    if not footer_hooked and _FOOTER_TAG_RE.search(docling_html):
        extraction_warnings.append(
            "docling's HTML backend no longer has the method WebShot extends to "
            "keep a <footer> out of the text, so a heading inside one sends the "
            "rest of that footer to content.md, content.txt and chunks.jsonl "
            "(docs/09 P65)."
        )
    docling_input = docling_html.encode("utf-8")
    try:
        # The input document is the page as given, so `content.json`'s origin
        # hash is the page's; the backend parses the marked copy.
        in_doc = InputDocument(
            path_or_stream=BytesIO(docling_input),
            format=InputFormat.HTML,
            backend=backend,
            filename="content.html",
        )
        # The space the page draws between two texts its markup runs
        # together, which the backend then keeps (docs/09 P70, P131).
        parsed = space_inline_gaps(drop_lone_line_breaks(quoted_html))
        # The snapshot's facts are read off the text the backend reads, gaps
        # and all, before the empty items' stand-ins, which no region or
        # caption of the page holds (docs/09 P45, P70).
        gaps_spaced = parsed
        # After the lone line breaks are out: an item whose only content
        # beside its lists was `<br>`s holds only its lists (docs/09 P45, P56).
        if items_markable:
            parsed = mark_empty_items(parsed)
        _keep_line_break_marks()
        document: DoclingDocument = backend(
            in_doc=in_doc, path_or_stream=BytesIO(parsed.encode("utf-8"))
        ).convert()
        _check_total_table_cells(document)
    except Exception as exc:
        raise BundleBuildError(f"docling could not parse the snapshot: {exc}") from exc

    # Before anything reads a text: the chrome and caption checks below match
    # texts against the page's own, where a `<br>` reads as a space, so a
    # chrome item with one moved into the body and a caption with one read as
    # lost (docs/09 P56).
    _write_document_line_breaks(document)
    # The footer's items by the references they have now. One the line breaks
    # removed is in none of the document's lists, and its old reference may
    # now be another item's.
    held = {id(item) for _, items in _item_lists(document) for item in items}
    in_footer = {item.self_ref for item in made_in_footer if id(item) in held}

    # The backend collapses each text node's whitespace and then joins runs
    # of one formatting verbatim, so two that each kept a space at the edge
    # they share, `<span>5 minute read </span><span> 12 Oct</span>`, read
    # with two spaces, which no page draws outside preformatted text: a
    # browser collapses the two (docs/09 P131). Code and formulas keep theirs.
    for item in document.texts:
        if not isinstance(item, CodeItem | FormulaItem) and "  " in item.text:
            item.text = _SPACE_RUN_RE.sub(" ", item.text)

    # Each stand-in becomes what the page had, an item with no text. Chunking
    # and content.md put it back while they write the item's line.
    empty_items: list[ListItem] = []
    if items_markable:
        for item in document.texts:
            if isinstance(item, ListItem) and item.text == EMPTY_ITEM:
                item.text = item.orig = ""
                empty_items.append(item)
        # A cell's own text is its content's, flattened, stand-in and all. The
        # backend joins a cell's items with a space and strips the ends, so an
        # empty item first or last in a cell left a space there (docs/09 P52).
        for table in document.tables:
            for cell in table.data.table_cells:
                if EMPTY_ITEM in cell.text:
                    cell.text = cell.text.replace(EMPTY_ITEM, "").strip()

    @contextmanager
    def _standing_in() -> Iterator[None]:
        """The empty items with their stand-in, while a surface writes their lines.

        content.md, content.txt and the chunks write an item as `marker text`,
        so an item with no text is a bare marker there, which
        `write_empty_items` cannot tell from any other; with the stand-in it
        can. content.json and the doctags hold the item as it is, empty. A
        term is bold there, as the backend makes every term, which content.md
        would write around the stand-in as `**`, so it stands in unformatted
        (docs/09 P60).
        """
        formatting = [item.formatting for item in empty_items]
        for item in empty_items:
            item.text = EMPTY_ITEM
            item.formatting = None
        try:
            yield
        finally:
            for item, kept in zip(empty_items, formatting, strict=True):
                item.text = ""
                item.formatting = kept

    def as_the_backend_writes(text: str) -> str:
        """`text` as the backend writes an item's text, for comparing the two.

        Cleaned as it cleans every item's text, and with the character it
        writes for a `<br>` in a list item or a caption read as the break it
        stands for: it deletes the page's own copies of that character before
        parsing, so in an item's text it is always a `<br>` (docs/09 P58).
        """
        cleaned: str = HTMLDocumentBackend._clean_unicode(text)
        return cleaned.replace(_BR_SENTINEL, " ")

    facts = _SnapshotFacts(clean=as_the_backend_writes)
    facts.feed(gaps_spaced)

    # The backend files everything before the first heading on the furniture
    # layer, which serializers and the chunker skip. That is right for page
    # chrome and wrong for document content (an adapter page's descriptor, a
    # lede before the h1) — v2 recorded such text and parity holds v3 to it.
    # Content outside header/nav/footer/aside and their landmark roles moves
    # back to the body layer (docs/09 P71). What the backend made inside a footer is known to have
    # come from one, so it stays without a text test. The stand-in made for
    # an <li> that holds only a list is placed by the loop below (P45).
    #
    # What the backend filed under a <footer>, before the first heading or
    # after it, is chrome by where it sits, the same element the bridge counts
    # as chrome, so it is not tested again by its text. A test there could
    # only agree, or misfire where the backend's text is not the page's, as
    # a picture's alt text is: it becomes a caption no page text holds
    # (docs/09 P58). The backend hangs a picture's caption from the body, not
    # from the footer, so each table's and picture's captions are carried
    # along with it.
    # P65's backend notes what it made inside each footer while it reads the
    # page, which is the footer exactly: under the footer's group can also
    # hang content after the footer, from a heading made inside it. Without
    # that hook, what hangs under a footer group is all that is known.
    if not footer_hooked:
        for group in document.groups:
            if group.name != "footer" or group.label != GroupLabel.SECTION:
                continue
            for node, _ in document.iterate_items(
                root=group,
                with_groups=True,
                traverse_pictures=True,
                included_content_layers=set(ContentLayer),
            ):
                in_footer.add(node.self_ref)
                if isinstance(node, FloatingItem):
                    in_footer.update(caption.cref for caption in node.captions)

    # A group the backend hung off the body (a list, a paragraph's inline
    # runs, a details section) moves as one block, with everything
    # under it, or stays as one, by its whole text. Item by item, its items
    # went back and the group did not, so the serializers met each one on its
    # own: a nested list was written flat and loose, a paragraph a line per
    # bold or linked run, and a run as short as "Terms" read out of a menu and
    # left its sentence (docs/09 P53). The block's text is compared as the
    # backend writes text, as every text is (`as_the_backend_writes`), or one
    # curly quote or line break in a menu sends it all to the body. A group
    # with no text has nothing to tell chrome by and stays.
    # What the backend made inside a footer is in no block: it stays where
    # it was filed, and a footer's own section group, hung off the body, is
    # no block at all, since content after the footer can hang from what
    # the footer made (P65). Without P65's hook, the footer is what hangs
    # under its group (P58).
    def _descendants(node: NodeItem) -> list[NodeItem]:
        """Every node under `node`, on any layer, in document order."""
        found: list[NodeItem] = []
        pending = [ref.resolve(document) for ref in reversed(node.children)]
        while pending:
            current = pending.pop()
            found.append(current)
            pending += (ref.resolve(document) for ref in reversed(current.children))
        return found

    def _floating_caption(node: NodeItem) -> bool:
        """Whether `node` is a caption the backend hung under its picture or table.

        docling-slim 2.149 hangs a picture's caption under its picture, where
        it hung off the body before. It is not a block's text then: the
        backend makes one of an image's alt text, which no text of the page
        holds, so a nav whose logo it captioned read as body. Nor does it
        take its block's layer: it is decided by its own text, as before, so
        a cover's caption above the first heading stays in content.md and a
        site's logo named in its chrome stays out (docs/09 P131).
        """
        holder = node.parent.resolve(document) if node.parent else None
        return (
            isinstance(node, TextItem)
            and node.label == DocItemLabel.CAPTION
            and isinstance(holder, FloatingItem)
        )

    def _block_text(block: list[NodeItem]) -> str:
        """A block's text as the backend reads it, to compare with the page's.

        The parts of one inline group meet as they are, each with the
        whitespace at its edges, and every other text is a line of its own
        (docs/09 P131).
        """
        pieces: list[str] = []
        group_before: str | None = None
        for node in block:
            if not isinstance(node, TextItem):
                continue
            holder = node.parent.resolve(document) if node.parent else None
            group = holder.self_ref if isinstance(holder, InlineGroup) else None
            joined = group is not None and group == group_before
            pieces.append(node.text if joined else f" {node.text}")
            group_before = group
        return "".join(pieces)

    decided: set[str] = set()
    for child in document.body.children:
        group = child.resolve(document)
        if (
            group.content_layer != ContentLayer.FURNITURE
            or not isinstance(group, GroupItem)
            or group.self_ref in in_footer
        ):
            continue
        block = [
            node
            for node in (group, *_descendants(group))
            if node.self_ref not in in_footer and not _floating_caption(node)
        ]
        decided.update(node.self_ref for node in block)
        block_text = _block_text(block)
        if not block_text.strip():
            continue
        layer = (
            ContentLayer.FURNITURE
            if facts.is_chrome_text(block_text)
            else ContentLayer.BODY
        )
        for node in block:
            node.content_layer = layer
    # A text on its own keeps the test it had, and so does furniture under a
    # heading, which only the backend's <footer> rule puts there.
    standing_in = {item.self_ref for item in empty_items}
    for item in document.texts:
        if (
            item.content_layer == ContentLayer.FURNITURE
            and item.self_ref not in in_footer
            and item.self_ref not in standing_in
            and item.self_ref not in decided
            and not facts.is_chrome_text(item.text)
        ):
            item.content_layer = ContentLayer.BODY
    # An empty item has no text to tell chrome by, so it goes where its own
    # items went: back to the body if any of them did, innermost first. Moved
    # on its own, an item of a nav menu was a bare marker in content.md.
    for empty in reversed(empty_items):
        if empty.content_layer == ContentLayer.FURNITURE and any(
            item.content_layer == ContentLayer.BODY
            for item, _ in document.iterate_items(
                root=empty,
                included_content_layers=set(ContentLayer),
            )
            # A picture's caption is decided by its own text, so it says
            # nothing of where the item stands (docs/09 P131).
            if item is not empty and not _floating_caption(item)
        ):
            empty.content_layer = ContentLayer.BODY
    # An item with no text that holds its code has no text to tell chrome by,
    # so it stays on its code's layer: moved alone, a footer's item was in the
    # body, and its code written there with it (docs/09 P50).
    for item in document.texts:
        if isinstance(item, ListItem) and not item.text and item.children:
            code = item.children[0].resolve(document)
            if isinstance(code, CodeItem):
                item.content_layer = code.content_layer

    # A table or picture has no text to tell chrome by, so where its element
    # stands in the snapshot decides it: one inside header/nav/footer/aside, or
    # an element with one of their landmark roles (docs/09 P71), stays
    # furniture, any other goes back to the body. Left on furniture, a
    # table or picture above the first heading reached content.json and
    # content.doctags and none of content.md, content.txt or chunks.jsonl, and
    # a picture took the OCR text attached to it along (docs/09 P57).
    for kind, items, positions in (
        ("table", document.tables, facts.table_positions),
        ("picture", document.pictures, facts.image_positions),
    ):
        furniture = [
            item for item in items if item.content_layer == ContentLayer.FURNITURE
        ]
        if not furniture:
            continue
        outside = _outside_chrome(items, positions)
        if outside is None:
            extraction_warnings.append(
                f"{len(furniture)} {kind}(s) above the page's first heading or in "
                "a footer may be missing from content.md, content.txt and "
                f"chunks.jsonl: docling produced {len(items)} {kind}(s) for "
                f"{len(positions)} in the snapshot, and some of those docling files "
                "there sit in page chrome (a header, nav, footer or aside, or an "
                "element with one of their landmark roles) and some do not, so "
                "which of them is chrome could not be told by position, and all "
                "were left out as chrome. content.json and content.doctags hold "
                "them (docs/09 P57)."
            )
            continue
        for item in outside:
            item.content_layer = ContentLayer.BODY
    # Attach <table><caption> text the backend did not keep.
    aligned_tables = _aligned(document.tables, facts.table_captions)
    for table, caption in aligned_tables or []:
        if caption and not table.captions:
            caption_item = document.add_text(label=DocItemLabel.CAPTION, text=caption)
            table.captions.append(caption_item.get_ref())
    if aligned_tables is None:
        # The counts disagree, so no caption can be placed by position. That
        # is only a loss for a caption the backend did not keep itself: from
        # docling-slim 2.130 it keeps them, and warning about those would
        # report a caption missing that the document carries (P10-19).
        carried = [
            caption.resolve(document).text
            for table in document.tables
            for caption in table.captions
        ]
        missing = _captions_missing(
            facts.table_captions, carried, clean=as_the_backend_writes
        )
        if missing:
            extraction_warnings.append(
                f"{len(missing)} table caption(s) could not be attached: docling "
                f"produced {len(document.tables)} table(s) for "
                f"{len(facts.table_captions)} in the snapshot (nested or unusual "
                "tables), so placing them would be a guess. Caption text is "
                "preserved in content.html."
            )

    assets_by_id = {asset.id: asset for asset in assets}
    matched: list[tuple[Any, VisualAsset]] = []
    aligned_pictures = _aligned(document.pictures, facts.image_asset_ids)
    if aligned_pictures is None:
        aligned_pictures = []
        if assets:
            extraction_warnings.append(
                f"OCR annotations and figure chunks were omitted from "
                f"content.json: docling produced {len(document.pictures)} "
                f"picture(s) for {len(facts.image_asset_ids)} snapshot images "
                "(e.g. an image inside a preformatted block), so attaching by "
                "position would risk mis-attribution. The complete OCR records "
                "remain in assets.json."
            )
    for picture, asset_id in aligned_pictures:
        asset = assets_by_id.get(asset_id or "")
        if asset is None:
            continue
        matched.append((picture, asset))
        details = {
            "asset_id": asset.id,
            "file": asset.file,
            "kind": asset.kind,
            "sha256": asset.sha256,
            "alt": asset.alt,
            "caption": asset.caption,
            "nearby_heading": asset.nearby_heading,
            "ocr": {
                "confidence": asset.ocr.confidence,
                "language": asset.ocr.language,
                "engine": asset.ocr.engine,
            },
        }
        with warnings.catch_warnings():
            # docling-core 2.92 deprecates `annotations` in favour of `meta`,
            # but `meta` has no field for descriptive text yet and the
            # ecosystem serializers still read annotations (the markdown
            # export prints them). Recorded as a Phase 2 correction.
            # catch_warnings mutates process-global filter state; running in
            # asyncio.to_thread this can briefly hide an unrelated main-thread
            # DeprecationWarning. Accepted: captures are one-at-a-time by the
            # concurrency model (docs/02), and the window is milliseconds.
            warnings.simplefilter("ignore", DeprecationWarning)
            picture.annotations.append(PictureMiscData(content={"webshot": details}))
            if asset.ocr.text:
                picture.annotations.append(
                    PictureDescriptionData(
                        text=asset.ocr.text, provenance=OCR_PROVENANCE
                    )
                )

    class _MarkedOcr(MarkdownAnnotationSerializer):
        """docling's annotation text, with an asset's recognized text marked.

        `content.json` keeps the annotation as recognized, beside the record
        that holds its confidence; every surface serialized from it marks it
        with `ocr_reading` (docs/09 P20-4).
        """

        def serialize(
            self, *, item: DocItem, doc: DoclingDocument, **kwargs: Any
        ) -> SerializationResult:
            with warnings.catch_warnings():
                # docling-core deprecates `annotations`; see the attach above.
                warnings.simplefilter("ignore", DeprecationWarning)
                annotations = list(item.get_annotations())
                recognized = [
                    annotation
                    for annotation in annotations
                    if isinstance(annotation, PictureDescriptionData)
                    and annotation.provenance == OCR_PROVENANCE
                ]
                if not recognized:
                    return super().serialize(item=item, doc=doc, **kwargs)
                rest = item.model_copy(
                    update={
                        "annotations": [
                            annotation
                            for annotation in annotations
                            if annotation not in recognized
                        ]
                    }
                )
                serialized = super().serialize(item=rest, doc=doc, **kwargs)
            record: dict[str, Any] = next(
                (
                    annotation.content["webshot"]
                    for annotation in annotations
                    if isinstance(annotation, PictureMiscData)
                    and isinstance(annotation.content.get("webshot"), dict)
                ),
                {},
            )
            ocr = record.get("ocr") or {}
            parts = [serialized.text] if serialized.text else []
            parts.extend(
                ocr_reading(
                    annotation.text,
                    asset_id=str(record.get("asset_id") or "an unrecorded asset"),
                    engine=ocr.get("engine"),
                    confidence=ocr.get("confidence"),
                )
                for annotation in recognized
            )
            return create_ser_result(text="\n\n".join(parts), span_source=item)

    def _unpadded(serializer: _Serializer) -> _Serializer:
        """The serializer with its own defaults, and table cells left unpadded.

        docling pads every cell of a Markdown table to its column's widest, so
        one long note in a column widens every row: on a mirrored Wikipedia
        page 71% of `content.md` was spaces, which an agent reads as tokens
        (docs/09 P20-7). `compact_tables` writes the same GFM table, one space
        either side of each cell, and keeps the delimiter row's alignment.
        Copied rather than built from `MarkdownParams()`, because the chunking
        serializer's defaults are not the Markdown one's.
        """
        serializer.params = serializer.params.model_copy(
            update={"compact_tables": True}
        )
        return serializer

    holders = frozenset(item.self_ref for item in empty_items)

    def _wrapper(
        serializer: Any, formatting: Formatting | None, hyperlink: Any
    ) -> tuple[str, str]:
        """What `serializer` writes either side of text with this formatting.

        Read from the serializer itself, so it is "**" for Markdown's bold,
        "[" and "](url)" for a link, and nothing at all for plain text.
        """
        probe = serializer.post_process(
            text=_WRAPPER_PROBE, formatting=formatting, hyperlink=hyperlink
        )
        prefix, found, suffix = str(probe).partition(_WRAPPER_PROBE)
        return (prefix, suffix) if found else ("", "")

    def _touching(left: SerializationResult, right: SerializationResult) -> bool:
        """Whether two parts of an inline group meet with no whitespace between.

        Each run carries the whitespace the page has at its edges, which the
        serializer writes outside its emphasis and link, so two parts the page
        keeps apart end and start with it (docs/09 P131).
        """
        return bool(
            left.text
            and right.text
            and not left.text[-1].isspace()
            and not right.text[0].isspace()
        )

    def _unwrapped(
        part: SerializationResult, serializer: Any, text: str
    ) -> tuple[tuple[Formatting, Any, str], str, bool] | None:
        """A part's wrapping, the text inside it, and whether it is a script.

        The wrapping is its emphasis, its link, and an inline code item's
        backticks, read off `text`, the part's text without the whitespace
        outside its wrapping. None for a part that is not one plain text or
        code item, which is kept whole.
        """
        source = part.spans[0].item if len(part.spans) == 1 else None
        # A heading, list item or formula is a TextItem too, and none of them
        # is wrapped the way a run of text or inline code is.
        if not isinstance(source, TextItem) or type(source) not in (TextItem, CodeItem):
            return None
        code = isinstance(source, CodeItem)
        ticks = (
            "`"
            if code and getattr(serializer.params, "format_code_blocks", False)
            else ""
        )
        prefix, suffix = _wrapper(serializer, source.formatting, source.hyperlink)
        prefix, suffix = prefix + ticks, ticks + suffix
        if (
            len(text) < len(prefix) + len(suffix)
            or not text.startswith(prefix)
            or not text.endswith(suffix)
        ):
            return None
        formatting = source.formatting or Formatting()
        return (
            (
                formatting.model_copy(update={"script": Script.BASELINE}),
                source.hyperlink,
                ticks,
            ),
            text[len(prefix) : len(text) - len(suffix)],
            formatting.script != Script.BASELINE,
        )

    def _joined_text(run: list[SerializationResult], serializer: Any) -> str:
        """One run of touching parts as the text it was in the source.

        Each part is unwrapped to the text inside its emphasis, link and
        backticks; a plain sub/superscript then takes the wrapping of the
        text it touches, and each stretch of one wrapping is wrapped once.
        Wrapping each part on its own gives "**(H**0" or "`a``1`", where no
        reader sees one word. A part with a wrapping of its own keeps it, and
        meets its neighbours with nothing between: "un**break**able". The
        whitespace before the run's first part and after its last stays
        outside it, where the serializer wrote it.
        """
        if len(run) == 1:
            whole: str = run[0].text
            return whole
        first: str = run[0].text
        last: str = run[-1].text
        lead = first[: len(first) - len(first.lstrip())]
        trail = last[len(last.rstrip()) :]
        texts = [part.text for part in run]
        texts[0], texts[-1] = (
            texts[0][len(lead) :],
            texts[-1][: len(texts[-1]) - len(trail)],
        )
        pieces = [
            (_unwrapped(part, serializer, text), text)
            for part, text in zip(run, texts, strict=True)
        ]
        wrappings = [found[0] if found else None for found, _ in pieces]
        plain = (Formatting(), None, "")
        for index, (found, _) in enumerate(pieces):
            # Only a plain script takes its neighbour's wrapping. One with a
            # link or emphasis of its own keeps it: a footnote marker
            # `word<sup><a href="#fn1">1</a></sup>` stays a link.
            if found and found[2] and found[0] == plain:
                before = wrappings[index - 1] if index else None
                after = wrappings[index + 1] if index + 1 < len(pieces) else None
                wrappings[index] = before or after or found[0]
        out: list[str] = []
        stretch: list[str] = []
        current: tuple[Formatting, Any, str] | None = None
        for (found, text), wrapping in [
            *zip(pieces, wrappings, strict=True),
            ((None, ""), None),
        ]:
            if stretch and current is not None and wrapping != current:
                formatting, hyperlink, ticks = current
                prefix, suffix = _wrapper(serializer, formatting, hyperlink)
                out.append(f"{prefix}{ticks}{''.join(stretch)}{ticks}{suffix}")
                stretch = []
            if found is None or wrapping is None:
                out.append(text)
            else:
                stretch.append(found[1])
                current = wrapping
        return lead + "".join(out) + trail

    class _JoinedInline(MarkdownInlineSerializer):
        """docling's inline group, each run of touching parts wrapped as one word.

        docling-core joins an inline group's parts with nothing between, each
        carrying the whitespace the page has at its edges (schema 1.11), so
        "H<sub>0</sub>" reads "H0" and "un<b>break</b>able" "un**break**able"
        in content.md, content.txt and chunks.jsonl, as they do on the page and
        in the PDF's text layer (docs/09 P14-56, P48, P131). Where touching
        parts each carry a wrapping, a plain sub/superscript takes its
        neighbour's, and a stretch of one wrapping is wrapped once
        (`_joined_text`). A group with no touching parts is joined exactly as
        docling joins it.
        """

        def serialize(
            self,
            *,
            item: InlineGroup,
            doc_serializer: Any,
            doc: DoclingDocument,
            list_level: int = 0,
            visited: set[str] | None = None,
            **kwargs: Any,
        ) -> SerializationResult:
            parts = doc_serializer.get_parts(
                item=item,
                list_level=list_level,
                is_inline_scope=True,
                visited=visited if visited is not None else set(),
                **kwargs,
            )
            runs: list[list[SerializationResult]] = []
            for part in (part for part in parts if part.text):
                if runs and _touching(runs[-1][-1], part):
                    runs[-1].append(part)
                else:
                    runs.append([part])
            return create_ser_result(
                text="".join(_joined_text(run, doc_serializer) for run in runs),
                span_source=parts,
            )

    # An item's code block written in its item (docs/09 P50), and each block
    # an item holds left to its list, which places it (docs/09 P10-35).
    markdown_text, plain_text = (
        _item_line_alone(serializer) for serializer in _code_block_serializers()
    )
    # docling-core's method that writes an item's blocks into its line is
    # private. Under another name it would write them there still, beside the
    # bridge's own writing of them, so a page with such an item says so.
    if not _continuations_hooked() and any(
        isinstance(item, ListItem)
        and any(isinstance(child.resolve(document), DocItem) for child in item.children)
        for item in document.texts
    ):
        extraction_warnings.append(
            "docling-core's text serializer no longer has the method WebShot "
            "overrides to leave the code, pictures and tables a list item holds "
            "to its list, so content.md, content.txt and chunks.jsonl may write "
            "them twice or outside their item (docs/09 P10-35)."
        )

    class _TableProvider(ChunkingSerializerProvider):
        def get_serializer(self, doc: DoclingDocument) -> ChunkingDocSerializer:
            # Full-fidelity table text: the default triplet serialization drops
            # row-header cells, which chunk coverage would rightly flag.
            return _unpadded(
                _holding(ChunkingDocSerializer)(
                    doc=doc,
                    holders=holders,
                    text_serializer=markdown_text(),
                    table_serializer=MarkdownTableSerializer(),
                    annotation_serializer=_MarkedOcr(),
                    inline_serializer=_JoinedInline(),
                )
            )

    # By default the chunker drops a heading whose section has no body of its
    # own -- one followed directly by a heading at the same or a higher level,
    # or ending the page -- so no chunk carried its text while content.md and
    # content.txt kept it (P14-45). With always_emit_headings such a heading
    # arrives as a chunk with empty text and the heading path, whose doc_items
    # are that whole path; they are narrowed to the leaf, the heading the chunk
    # is for, so its locator anchors there as a content chunk's does.
    chunker = HierarchicalChunker(
        serializer_provider=_TableProvider(), always_emit_headings=True
    )
    seeds: list[ChunkSeed] = []
    with _standing_in():
        chunks = list(chunker.chunk(document))
    for chunk in chunks:
        doc_items = chunk.meta.doc_items if chunk.text else chunk.meta.doc_items[-1:]
        labels = {str(item.label) for item in doc_items}
        seeds.append(
            ChunkSeed(
                text=write_empty_items(chunk.text),
                headings=tuple(chunk.meta.headings or ()),
                doc_items=tuple(item.self_ref for item in doc_items),
                kind="table" if DocItemLabel.TABLE.value in labels else "text",
            )
        )
    # The chunker does not emit picture chunks; the figure seeds mirror v2's
    # visual chunks so text that exists only inside an image stays retrievable.
    for picture, asset in matched:
        caption_text = picture.caption_text(doc=document)
        parts = [
            f"Visual asset {asset.id}",
            caption_text,
            asset.caption,
            asset.alt,
            asset.aria_label,
            asset.title,
            ocr_reading(
                asset.ocr.text,
                asset_id=asset.id,
                engine=asset.ocr.engine,
                confidence=asset.ocr.confidence,
            )
            if asset.ocr.text
            else "",
        ]
        text = "\n\n".join(dict.fromkeys(part for part in parts if part)).strip()
        seeds.append(
            ChunkSeed(
                text=text or f"Visual asset {asset.id} ({asset.kind})",
                headings=(asset.nearby_heading,) if asset.nearby_heading else (),
                doc_items=(picture.self_ref,),
                kind="figure",
            )
        )

    def _doctags() -> str:
        """Doctags, tolerating docling-core's own label/token mismatch.

        The backend detects code languages the doctags token set cannot spell
        (CodeLanguageLabel.JSON exists; `<_JSON_>` is not a valid token), and
        the serializer raises on them.  Those items are downgraded to
        `unknown` for this export only — content.json keeps the detected
        language.  docling-core reads each table's grid once since 2.103.1,
        not once per cell (docs/09 P41, P95-3).
        """
        from docling_core.types.doc.labels import CodeLanguageLabel
        from docling_core.types.doc.tokens import DocumentToken

        downgraded = []
        for item in document.texts:
            language = getattr(item, "code_language", None)
            if language is None:
                continue
            try:
                DocumentToken.get_code_language_token(str(language.value))
            except ValueError:
                downgraded.append((item, language))
                item.code_language = CodeLanguageLabel.UNKNOWN
        try:
            exported: str = document.export_to_doctags()
            return exported
        finally:
            for item, language in downgraded:
                item.code_language = language

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        document_dict = document.export_to_dict()
        # `export_to_markdown()` and `export_to_text()` with their defaults,
        # which are the serializers' own, and the OCR marked.
        with _standing_in():
            markdown = (
                _unpadded(
                    _holding(MarkdownDocSerializer)(
                        doc=document,
                        holders=holders,
                        text_serializer=markdown_text(),
                        annotation_serializer=_MarkedOcr(),
                        inline_serializer=_JoinedInline(),
                    )
                )
                .serialize()
                .text
            )
            text = (
                _unpadded(
                    _holding(PlainTextDocSerializer)(
                        doc=document,
                        holders=holders,
                        text_serializer=plain_text(),
                        annotation_serializer=_MarkedOcr(),
                        inline_serializer=_JoinedInline(),
                    )
                )
                .serialize()
                .text
            )
        markdown = write_empty_items(markdown)
        text = write_empty_items(text)
        doctags = _doctags()

    surfaces = {
        "content.json": dump_json(document_dict),
        "content.md": markdown.rstrip() + "\n",
        "content.txt": text.rstrip() + "\n",
        "content.doctags": doctags.rstrip() + "\n",
    }
    tables = [
        [[cell.text for cell in row] for row in table.data.grid]
        for table in document.tables
    ]
    if items_markable:
        # The stand-in was taken out of its item, the cells, and the item's
        # line. One anywhere else stood in for no item there, so it goes too,
        # and the record says where.
        strayed = [name for name, value in surfaces.items() if EMPTY_ITEM in value]
        if any(EMPTY_ITEM in cell for grid in tables for row in grid for cell in row):
            strayed.append("tables")
        if any(
            EMPTY_ITEM in seed.text or any(EMPTY_ITEM in part for part in seed.headings)
            for seed in seeds
        ):
            strayed.append("chunks.jsonl")
        if strayed:
            surfaces = {
                name: value.replace(EMPTY_ITEM, "") for name, value in surfaces.items()
            }
            tables = [
                [[cell.replace(EMPTY_ITEM, "") for cell in row] for row in grid]
                for grid in tables
            ]
            seeds = [
                replace(
                    seed,
                    text=seed.text.replace(EMPTY_ITEM, ""),
                    headings=tuple(
                        part.replace(EMPTY_ITEM, "") for part in seed.headings
                    ),
                )
                for seed in seeds
            ]
            extraction_warnings.append(
                "the stand-in for the text of a list item with none of its own "
                f"reached a field it does not belong in ({', '.join(strayed)}); "
                "it was removed there, and the item may have no line of its own "
                "there (docs/09 P45, P52)."
            )
    if not own_line_breaks:
        # Every text item had its line breaks written out. One that reached
        # any other field came from a path of the backend's that the bridge
        # has not measured, so it is read there as whitespace, and the record
        # says where, rather than deliver a character the page never had.
        stray = [name for name, value in surfaces.items() if LINE_BREAK in value]
        if any(LINE_BREAK in cell for grid in tables for row in grid for cell in row):
            stray.append("tables")
        if any(
            LINE_BREAK in seed.text or any(LINE_BREAK in h for h in seed.headings)
            for seed in seeds
        ):
            stray.append("chunks.jsonl")
        if stray:

            def unbroken(value: str) -> str:
                return value.replace(LINE_BREAK, " ")

            surfaces = {name: unbroken(value) for name, value in surfaces.items()}
            tables = [
                [[unbroken(cell) for cell in row] for row in grid] for grid in tables
            ]
            seeds = [
                replace(
                    seed,
                    text=unbroken(seed.text),
                    headings=tuple(map(unbroken, seed.headings)),
                )
                for seed in seeds
            ]
            extraction_warnings.append(
                "docling's HTML backend left the character it writes for a line "
                f"break (U+E000) in a field WebShot does not write it out of "
                f"({', '.join(stray)}); it was written there as a space "
                "(docs/09 P56)."
            )

    return ExtractionResult(
        document_json=surfaces["content.json"],
        markdown=surfaces["content.md"],
        text=surfaces["content.txt"],
        doctags=surfaces["content.doctags"],
        tables=tables,
        chunk_seeds=seeds,
        item_count=len(document.texts) + len(document.tables) + len(document.pictures),
        picture_count=len(document.pictures),
        pictured_asset_ids=[
            asset.id
            for picture, asset in matched
            if picture.content_layer == ContentLayer.BODY
        ],
        chrome_pictured_asset_ids=[
            asset.id
            for picture, asset in matched
            if picture.content_layer != ContentLayer.BODY
        ],
        warnings=extraction_warnings,
    )


def validate_document_json(document_json: str) -> None:
    """Prove `content.json` loads as a DoclingDocument (acceptance G3)."""
    from docling_core.types.doc.document import DoclingDocument

    DoclingDocument.model_validate(json.loads(document_json))
