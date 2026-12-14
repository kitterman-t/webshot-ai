"""A list item's blocks are written once, where the bridge places them (docs/09 P10-35).

docling-core 2.109 began writing the code, pictures and tables a list item
holds as part of the item, each after a blank line at the item's content
column. The bridge already writes each of them in its item (docs/09 P50, P52,
P61). The two collided: writing an item's code asked for the item's line to
measure its marker, and that line now wrote the code again, until Python's
recursion limit, so a page with code in a list item outside a table cell
failed to extract.
docling-core 2.109 also indents every line of a list item's part by its list's
indentation, not only the first, which moved the lines after the first of
the blocks the bridge writes on an item's marker line; and it writes a code
block's language after its fence, which in a table cell, written on one line,
read as the code's first word.

The pages here are the smallest that showed each. content.md is read back
with markdown-it-py, a CommonMark reader, as in P50's tests.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from markdown_it import MarkdownIt

from webshot.extract import docling_bridge
from webshot.extract.docling_bridge import extract


def _page(body: str) -> str:
    return (
        "<!doctype html><html><head><title>t</title></head>"
        f"<body><h1>T</h1>{body}</body></html>"
    )


def _body(markdown: str) -> str:
    """content.md below the page's heading."""
    return markdown.split("# T\n\n", 1)[1]


def _render(markdown: str) -> str:
    return str(MarkdownIt("commonmark").enable("table").render(markdown))


def test_an_item_holding_code_is_written_once() -> None:
    """The smallest page that recursed without end on docling-core 2.109: an
    item with text holding a block of code. The code is a block in the item,
    as P50 writes it."""
    result = extract(
        _page("<ul><li>Step<pre><code>x = 1\n  y</code></pre></li></ul>"), []
    )
    markdown = _body(result.markdown)
    assert markdown == "- Step\n    ```\n    x = 1\n      y\n    ```\n"
    assert _render(markdown) == (
        "<ul>\n<li>Step<pre><code>x = 1\n  y\n</code></pre>\n</li>\n</ul>\n"
    )
    assert result.warnings == []


@pytest.mark.parametrize(
    ("body", "markdown", "html"),
    [
        pytest.param(
            "<ul><li><pre><code>x = 1\n  y</code></pre></li><li>Next</li></ul>",
            "-   ```\n    x = 1\n      y\n    ```\n- Next\n",
            "<ul>\n<li>\n<pre><code>x = 1\n  y\n</code></pre>\n</li>\n<li>Next</li>\n"
            "</ul>\n",
            id="opens-with-code",
        ),
        pytest.param(
            "<ul><li>Top<ul><li><pre><code>x = 1\n  y</code></pre></li></ul></li></ul>",
            "- Top\n    -   ```\n        x = 1\n          y\n        ```\n",
            "<ul>\n<li>Top\n<ul>\n<li>\n<pre><code>x = 1\n  y\n</code></pre>\n</li>\n"
            "</ul>\n</li>\n</ul>\n",
            id="nested-opens-with-code",
        ),
        pytest.param(
            "<ul><li>Top<ul><li><img src='a.png' alt='Cap'>"
            "<pre><code>x = 1\n  y</code></pre></li></ul></li></ul>",
            "- Top\n    -   Cap\n\n        <!-- image -->\n        ```\n"
            "        x = 1\n          y\n        ```\n",
            "<ul>\n<li>Top\n<ul>\n<li>\n<p>Cap</p>\n<!-- image -->\n"
            "<pre><code>x = 1\n  y\n</code></pre>\n</li>\n</ul>\n</li>\n</ul>\n",
            id="nested-opens-with-a-picture",
        ),
    ],
)
def test_a_block_on_an_items_marker_line_keeps_its_column(
    body: str, markdown: str, html: str
) -> None:
    """An item with no text of its own writes its first block on its
    marker's line, and the block's other lines at the item's content column.
    docling-core 2.109 indents every line of such a part by its list's
    indentation; before, the first alone. In a nested list the rest of the
    block went four columns past its column, and the code gained four spaces
    on every line but the first."""
    result = extract(_page(body), [])
    assert _body(result.markdown) == markdown
    assert _render(markdown) == html


def test_code_in_a_table_cell_has_no_language_in_its_text() -> None:
    """docling writes a cell on one line, where a fence is inline code.
    docling-core 2.109 writes the language it knows the code is in after the
    opening fence, so the cell's code read `python x = 1 y = 2`. The cell
    holds the code alone, as before; content.json keeps the language."""
    result = extract(
        _page(
            "<table><tr><th>Steps</th></tr><tr><td>"
            "<pre><code class='language-python'>x = 1\ny = 2</code></pre>"
            "</td></tr></table>"
        ),
        [],
    )
    markdown = _body(result.markdown)
    assert markdown == "| Steps |\n| - |\n| ``` x = 1 y = 2 ``` |\n"
    assert "<td><code>x = 1 y = 2</code></td>" in _render(markdown)
    document = json.loads(result.document_json)
    (code,) = [item for item in document["texts"] if item["label"] == "code"]
    assert code["code_language"] == "Python"


def _code_in_an_item() -> Any:
    """A document holding a list item with text and a block of code."""
    from docling_core.types.doc.document import DoclingDocument

    document = DoclingDocument(name="t")
    item = document.add_list_item(text="Step", parent=document.add_list_group())
    document.add_code(text="x = 1", parent=item)
    return document, item


def test_docling_core_still_writes_an_items_blocks_where_the_bridge_stops_it() -> None:
    """The method `_item_line_alone` overrides is private to docling-core.
    Its own text serializer writes an item's code in the item's line, and
    the bridge's writes the line alone. A docling-core that renamed the
    method fails the second; one that stopped writing an item's blocks there
    fails the first, and the override can go."""
    from docling_core.transforms.serializer.markdown import (
        MarkdownDocSerializer,
        MarkdownTextSerializer,
    )

    missing = [
        hook
        for hook in docling_bridge._CONTINUATION_HOOKS
        if not hasattr(MarkdownTextSerializer, hook)
    ]
    assert not missing
    assert docling_bridge._continuations_hooked()
    document, item = _code_in_an_item()
    own = MarkdownDocSerializer(doc=document, text_serializer=MarkdownTextSerializer())
    assert "x = 1" in own.serialize(item=item).text
    alone = MarkdownDocSerializer(
        doc=document,
        text_serializer=docling_bridge._item_line_alone(MarkdownTextSerializer)(),
    )
    assert alone.serialize(item=item).text == "- Step"


def test_without_the_method_a_page_with_an_items_block_says_so(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Absence must not read as success: under another name docling-core's
    method would write an item's blocks into its line beside the bridge's
    own writing of them, so a page with such an item says what that costs.
    A page with none has nothing to say."""
    monkeypatch.setattr(
        docling_bridge,
        "_CONTINUATION_HOOKS",
        (*docling_bridge._CONTINUATION_HOOKS, "_a_method_docling_renamed"),
    )
    held = extract(_page("<ul><li>Step<pre><code>x = 1</code></pre></li></ul>"), [])
    assert any("docs/09 P10-35" in warning for warning in held.warnings)
    plain = extract(_page("<ul><li>Step<ul><li>Sub</li></ul></li></ul>"), [])
    assert not any("docs/09 P10-35" in warning for warning in plain.warnings)


def test_an_items_column_is_measured_without_what_it_holds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The recursion's own cause: the bridge measured an item's content
    column by writing the item, which docling-core 2.109 writes with its
    code. The marker is now read off the item written without what it holds,
    so even with docling's writing of an item's blocks left on, an item
    holding code is written rather than recursing."""
    monkeypatch.setattr(docling_bridge, "_item_line_alone", lambda base: base)
    result = extract(_page("<ul><li>Step<pre><code>x = 1</code></pre></li></ul>"), [])
    assert "x = 1" in result.markdown
