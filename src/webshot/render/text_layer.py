"""How much of the bundle's text the printed PDF holds, and say so when little.

The bundle is read from the page's document; the PDF is what Chromium printed.
Usually the two hold the same text. When the page draws a wall over its
article and hides the article from print, they do not: a news site's
registration box left one paragraph and the box on each of ten pages, while
`content.md` held the whole 2,227-word article, and nothing said so (docs/09
P97-1). The PDF carries the bundle as its record, so a PDF and an embedded
bundle that disagree that far is a record that contradicts itself.

The measure is the share of the bundle text's runs of letters and digits that
the PDF's text layer also holds. Everything that is not a letter or a digit is
dropped first, on both sides, because the two lay the same text out
differently: line breaks, list markers, table rules, the spaces a PDF reader
infers between runs, and scripts written without spaces. Recognized text
(OCR) is dropped from the bundle's side, because it is the bundle's reading of
a picture, not text the page printed.

A wall that keeps the article from the page itself leaves the bundle and the
PDF agreeing on a teaser, so the share is whole and says nothing. What is left
to see is the wall's own words where the printed text stops, and
`wall_words` looks for them there (docs/09 P124-2).

A share over the whole page also averages a small loss away: four tab panels
of about 650 words, missing from the PDF of a 15,000-word page, left the share
at 0.93, far above the floor, and nothing said so (docs/09 P155-3). So each
long paragraph of the bundle is compared on its own as well, by
`unprinted_paragraphs`, and one the PDF does not hold is named.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from html.parser import HTMLParser

#: How many letters and digits one compared run holds: about four words of
#: English, so a run is shared by chance only between the same words.
RUN_CHARACTERS = 20

#: Below this share of the bundle's runs in the PDF, the capture says so.
#: Over 291 earlier captures, 282 measured 0.6 or more, 278 of them 0.9 and
#: up. The walled article measured 0.06, and the eight others under 0.5 with
#: enough text to compare each had a PDF without text its bundle held: titles
#: of related videos printed as blank boxes, a description left collapsed, a
#: carousel's hidden slides, a sidebar's folded filters (docs/09 P97-2).
LOW_SHARE = 0.5

#: A bundle with fewer distinct runs than this is too short for a share to
#: mean anything. A chart's page of axis labels, each shorter than a run, had
#: 60, and lost half of them to three canvases' accessible names.
MIN_RUNS = 200

#: The block `create_ai_bundle` writes for the text recognized in one visual
#: asset, markers included.
_OCR_BLOCK = re.compile(
    r"\[OCR text from [^\]\n]*\][\s\S]*?\[End of OCR text from [^\]\n]*\]"
)


@dataclass(frozen=True, slots=True)
class PrintedShare:
    """How much of the bundle's text the PDF holds."""

    #: Distinct runs in the bundle's text.
    runs: int
    #: How many of them the PDF's text layer holds.
    printed: int

    @property
    def share(self) -> float:
        return self.printed / self.runs if self.runs else 1.0


def _letters(text: str) -> str:
    folded = unicodedata.normalize("NFKC", text).casefold()
    return "".join(character for character in folded if character.isalnum())


def _runs(letters: str) -> set[str]:
    return {
        letters[start : start + RUN_CHARACTERS]
        for start in range(len(letters) - RUN_CHARACTERS + 1)
    }


def printed_share(bundle_text: str, pages: Sequence[str]) -> PrintedShare:
    """The share of `bundle_text`'s runs that the PDF's `pages` hold.

    The bundle's runs are taken within each of its lines, never across two:
    a line is a paragraph, a heading or an item, and a page that sets its
    items side by side, as cards or a grid, prints them in another order than
    the bundle lists them. Runs across a break in the bundle measured a film
    site's page that printed every one of its lines at 0.14 (docs/09 P97-2).
    The PDF's pages are joined without a break, because a paragraph it carries
    over a page break is one line in the bundle.
    """
    wanted = line_runs(_OCR_BLOCK.sub("\n", bundle_text))
    held = _runs(_letters("".join(pages)))
    return PrintedShare(runs=len(wanted), printed=len(wanted & held))


def line_runs(text: str) -> set[str]:
    """The runs a comparison can look for in `text`: within each of its lines,
    never across two. A line with fewer than `RUN_CHARACTERS` letters and
    digits has none, however long it is in characters."""
    wanted: set[str] = set()
    for line in text.splitlines():
        wanted |= _runs(_letters(line))
    return wanted


def letter_count(text: str) -> int:
    """How many letters and digits `text` holds: the measure's own unit."""
    return len(_letters(text))


def runs_of(text: str) -> frozenset[str]:
    """Every run of `text`, across its line breaks, for `held_share`."""
    return frozenset(_runs(_letters(text)))


def held_share(text: str, runs: AbstractSet[str]) -> float | None:
    """The share of `text`'s runs (`line_runs`) in `runs`, or `None` when
    `text` has none to look for. Such text is neither held nor missing; the
    caller says only what it measured otherwise. Four slides each captioned
    with three words have no run between them, and a share of 0 for them
    said their text was in neither deliverable while the bundle held every
    caption (review of #429)."""
    wanted = line_runs(text)
    if not wanted:
        return None
    return len(wanted & runs) / len(wanted)


def printed_text_warning(
    measured: PrintedShare, walls: Sequence[str] = (), *, carousels: str = ""
) -> str | None:
    """The manifest warning for a PDF that holds too little of the bundle's
    text, or `None`. `walls` names the access walls the page showed;
    `carousels` the carousels left showing only some of their slides, as
    `capture/carousels.named_carousels` names them, or is empty."""
    if measured.runs < MIN_RUNS or measured.share >= LOW_SHARE:
        return None
    held = (
        f"The PDF's text layer holds {measured.printed:,} of the "
        f"{measured.runs:,} distinct {RUN_CHARACTERS}-character runs of the "
        f"bundle's text ({measured.share:.0%}), so the PDF shows much less of "
        "the page than content.md and content.txt, which are embedded in it, "
        "say it has."
    )
    if walls:
        named = " and ".join(walls)
        return (
            f"The page showed {named}'s access wall, which asks the reader to "
            f"sign in, register or subscribe. {held} The site withholds or "
            "hides its article under the wall, so --exclude would not bring "
            "the article back. Open the page in your own browser, signed in if "
            "you have an account, and save it from there."
        )
    if carousels:
        # The cause the capture measured, named first: a database's page
        # printed 44% of its text with one carousel's four hidden slides the
        # difference, and the warning named none (docs/09 P155-4).
        return (
            f"{held} On this page {carousels}, and a PDF cannot scroll to the "
            "rest, as the warning about the page's carousels says. If that is not all "
            "of the difference, something else kept text from printing: an "
            "overlay over the text, a wall that hides the article, or content "
            "the page keeps collapsed or hidden from print. Look at the PDF "
            "before relying on it."
        )
    return (
        f"{held} Something kept the rest from printing: an overlay over the "
        "text, a wall that hides the article, or content the page keeps "
        "collapsed, scrolled out of its box or hidden from print. Look at the "
        "PDF before relying on it."
    )


#: A line of the bundle's text with this many letters and digits is compared
#: with the PDF on its own: about 200 characters of English, a paragraph
#: rather than a heading, a label or a list item of a few words. Counted in
#: letters and digits, the measure's own unit, so every paragraph compared
#: holds runs to compare, and none is passed for having nothing to find.
PARAGRAPH_LETTERS = 160

#: A paragraph of which the PDF holds less than this share of the runs is not
#: printed. Over 477 earlier captures, 6,210 paragraphs of that length: under
#: a quarter, 5 were an image's alt text, and the 14 others were each missing
#: from the PDF, under 0.01 every one, inside a closed `<details>` or past a
#: box running off the page. The next lowest that was not alt text, 0.47, was
#: a formula, whose bundle text is its TeX source and whose print is its
#: symbols. One the PDF holds a quarter of or more is printed, cut short
#: perhaps, which is the clipping check's to answer for (docs/09 P155-3).
PARAGRAPH_SHARE = 0.25

#: How many paragraphs the warning quotes; the rest it counts.
NAMED_PARAGRAPHS = 5

#: How many words of a paragraph's opening the warning quotes.
QUOTED_WORDS = 10


@dataclass(frozen=True, slots=True)
class UnprintedParagraphs:
    """The bundle's long paragraphs that the PDF's text layer lacks."""

    #: Paragraphs long enough to compare (`PARAGRAPH_LETTERS`).
    checked: int = 0
    #: Each one the PDF lacks and no other warning names, as the bundle has
    #: it with its whitespace folded, in the bundle's order.
    missing: tuple[str, ...] = ()
    #: How many more it lacks that are an image's alt text, which a PDF
    #: never prints, or text another warning names already.
    accounted: int = 0


class _AltTexts(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.texts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "img":
            return
        for name, value in attrs:
            if name == "alt" and value:
                self.texts.append(value)


def image_alt_texts(html: str) -> tuple[str, ...]:
    """Every `<img>`'s alt text in the bundle's `content.html`.

    The extraction writes an image's alt text as the picture's caption, a line
    of its own in `content.md` and `content.txt`, where the page drew the
    image: a news photo's 264-character credit read as a paragraph the PDF
    lacked (docs/09 P155-3).
    """
    parser = _AltTexts()
    parser.feed(html)
    parser.close()
    return tuple(parser.texts)


def unprinted_paragraphs(
    bundle_text: str,
    pages: Sequence[str],
    *,
    alt_texts: Sequence[str] = (),
    named: Sequence[str] = (),
) -> UnprintedParagraphs:
    """The paragraphs of `bundle_text` of which the PDF's `pages` hold less
    than `PARAGRAPH_SHARE` of the runs (docs/09 P155-3).

    Every line of `PARAGRAPH_LETTERS` or more, recognized text left out as
    `printed_share` leaves it out, is compared, and each one the PDF lacks is
    kept: none is dropped for a count. One that is an image's alt text
    (`alt_texts`, which a PDF prints as the image) or inside a text another
    warning names (`named`: a closed region's, a carousel's hidden slides')
    is counted apart, so the warning names only what nothing else does.
    """
    held = _runs(_letters("".join(pages)))
    elsewhere = [_letters(text) for text in (*alt_texts, *named)]
    elsewhere = [letters for letters in elsewhere if letters]
    checked = 0
    accounted = 0
    missing: list[str] = []
    for line in _OCR_BLOCK.sub("\n", bundle_text).splitlines():
        letters = _letters(line)
        if len(letters) < PARAGRAPH_LETTERS:
            continue
        checked += 1
        runs = _runs(letters)
        if len(runs & held) >= PARAGRAPH_SHARE * len(runs):
            continue
        if any(letters in text for text in elsewhere):
            accounted += 1
            continue
        missing.append(" ".join(line.split()))
    return UnprintedParagraphs(
        checked=checked, missing=tuple(missing), accounted=accounted
    )


def _opening(paragraph: str) -> str:
    words = paragraph.split()
    if len(words) <= QUOTED_WORDS:
        return paragraph
    return " ".join(words[:QUOTED_WORDS]) + "\N{HORIZONTAL ELLIPSIS}"


def unprinted_paragraphs_warning(found: UnprintedParagraphs) -> str | None:
    """The manifest warning for paragraphs the PDF lacks, or `None`.

    Given only when the share over the whole page did not speak, which is
    what it says of the rest of the PDF.
    """
    if not found.missing:
        return None
    count = len(found.missing)
    quoted = "; ".join(
        f'"{_opening(paragraph)}" ({len(paragraph):,} characters)'
        for paragraph in found.missing[:NAMED_PARAGRAPHS]
    )
    more = f"; and {count - NAMED_PARAGRAPHS} more" if count > NAMED_PARAGRAPHS else ""
    one = count == 1
    return (
        f"Of the {found.checked:,} paragraphs of the bundle's text long enough to "
        f"compare on their own, {count} {'is' if one else 'are'} not in the PDF's "
        "text layer, though content.md and content.txt, which are embedded in "
        f"the PDF, hold {'it' if one else 'them'}: {quoted}{more}. The PDF holds "
        "most of the bundle's text, so the share measured over the whole page did "
        f"not say so. Something kept {'it' if one else 'them'} from printing: an "
        "overlay over the text, a box the page gives no height or no opacity, or "
        "content scrolled out of its box or hidden from print. Look at the PDF "
        "there before relying on it."
    )


#: The words a registration or subscription wall prints where it stops an
#: article: each asks the reader to sign up, subscribe or sign in *to keep
#: reading*, or says the article is for members, which an article's own text
#: has no reason to say. A business review's wall was a frame of its own, so
#: the bundle held only the teaser too and the printed share was whole, and
#: the PDF ended its article at "Sign up to keep reading" with no warning
#: (docs/09 P124-2). A newsletter's "Sign up" or "Subscribe" alone is not one
#: of them: every page has those. Over 371 earlier captures, two PDFs held
#: any of these words, and both were walled articles: that one, and a
#: members-only analysis that stopped at "Already a member? Sign in".
_WALL_WORDS = re.compile(
    r"\b(?:sign up|sign in|log in|subscribe|register|join"
    r"|create (?:a )?(?:free )?account|become a (?:free )?(?:member|subscriber))\b"
    r"[^.!?\n]{0,48}?\bto (?:keep|continue) reading\b"
    r"|\bto (?:keep|continue) reading,? (?:please )?(?:sign up|sign in|log in"
    r"|subscribe|register|create (?:a )?(?:free )?account"
    r"|become a (?:free )?(?:member|subscriber))\b"
    r"|\b(?:subscribe|sign up|sign in|log in|register"
    r"|become a (?:free )?(?:member|subscriber)) to (?:read|access|unlock)"
    r" (?:the (?:full|whole) (?:article|story)|the rest of (?:the|this) (?:article|story)"
    r"|this (?:article|story))\b"
    r"|\bbecome a member to read\b"
    r"|\bthis (?:article|story|content) is (?:only )?(?:for|available to|reserved for"
    r"|exclusive to) (?:paid )?(?:subscribers|members)\b"
    r"|\balready a (?:subscriber|member)\?\s*(?:sign|log) in\b",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class WallWords:
    """A wall's words in the printed text, and where."""

    #: The words, as the PDF's text layer has them.
    words: str
    #: The printed page they are on, counted from 1.
    page: int


def wall_words(pages: Sequence[str]) -> WallWords | None:
    """The last of a wall's words in the PDF's `pages`, when the printed text
    holds more letters and digits before them than after, or `None`.

    Where the words are is the test, as much as what they say: a wall stops
    the article, so what the page prints after it is what follows an
    article (its tags, an author's box, the site's footer), and a page that
    asks for a sign-up in its header and prints the whole article below has
    the words near its start.
    """
    lines = [" ".join(page.split()) for page in pages]
    found: tuple[int, re.Match[str]] | None = None
    for number, line in enumerate(lines, start=1):
        for match in _WALL_WORDS.finditer(line):
            found = (number, match)
    if found is None:
        return None
    number, match = found
    line = lines[number - 1]
    before = sum(len(_letters(text)) for text in lines[: number - 1])
    before += len(_letters(line[: match.start()]))
    after = len(_letters(line[match.end() :]))
    after += sum(len(_letters(text)) for text in lines[number:])
    if after >= before:
        return None
    return WallWords(words=match.group(0), page=number)


def wall_words_warning(
    found: WallWords | None, walls: Sequence[str] = (), *, bundle: bool = True
) -> str | None:
    """The manifest warning for a PDF that stops at a wall's words, or `None`.
    `walls` names the access walls the page showed, as `printed_text_warning`
    names them; `bundle` is whether the capture made one, which would hold
    the same teaser."""
    if found is None:
        return None
    shown = ""
    if walls:
        shown = (
            f"The page showed {' and '.join(walls)}'s access wall, which asks the "
            "reader to sign in, register or subscribe. "
        )
    held = "the PDF and the bundle may both hold" if bundle else "the PDF may hold"
    return (
        f'{shown}The PDF\'s text has "{found.words}" on page {found.page}, the '
        "words a registration or subscription wall prints where it stops an "
        "article, with less of the page's text after them than before. The site "
        "may send the rest of the article only to readers who sign in or "
        f"subscribe, so {held} only its opening. Open the page in your own "
        "browser, signed in if you have an account, and save it from there."
    )
