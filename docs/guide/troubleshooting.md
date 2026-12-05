# Troubleshooting

## Start with `doctor`

```bash
webshot doctor
```

```
PASS  Chromium             151.0.7922.34
PASS  Tesseract            tesseract 5.5.3
PASS  Tesseract languages  eng available
PASS  Ghostscript          10.7.1
PASS  veraPDF              veraPDF 1.30.0
PASS  Extraction           docling-slim 2.120.3, docling-core 2.92.0, chonkie 1.7.0, nh3 0.3.6
PASS  Local formats        markitdown 0.1.7, trafilatura 2.2.0; office formats: docx, pptx, xlsx
PASS  Output directory     output/pdf is writable

Everything WebShot needs is installed.
```

Each line is `PASS`, `OPTIONAL`, `WARN`, or `FAIL`, and anything that is not
`PASS` prints a one-line fix. `OPTIONAL` means a tool that only an opt-in flag
uses is not installed (Ghostscript for `--pdfa`, veraPDF for `--validate-pdf`).
`doctor` exits `0` unless a check is `FAIL`; a `WARN` is a degraded capability,
not a broken install.

```bash
webshot doctor --json                      # the same report as data
webshot doctor --ocr-language eng+deu      # check a language pack you will need
webshot doctor --output /srv/captures      # check a directory you will write to
```

| Check | Needed for |
|---|---|
| Chromium | everything |
| Tesseract, language packs | text recognition inside images; without it OCR degrades to a warning |
| Ghostscript ≥ 10.7 | only `--pdfa` (OCRmyPDF reports JPEG-corrupting bugs in 10.6; Linux distribution packages are often older, so take a release from ghostscript.com) |
| veraPDF, or a running Docker daemon | `--validate-pdf` |
| Extraction stack | the AI bundle |
| Local formats | non-HTML local documents |
| Output directory | publication |

## Exit codes

WebShot never exits `1` for a classified failure — each code means one thing, so
a script can tell a bad flag from a timeout.

| Code | Meaning | Usually |
|---|---|---|
| 2 | usage or configuration error | a bad flag combination, a missing `--css` file, an invalid `webshot.toml`, or a second run against an output path already locked |
| 3 | navigation or readiness failure | the page never loaded, the host was unreachable, or `--wait-for` never matched |
| 4 | authentication required, or the auth material was rejected | the page answered 401 or 403, or the site redirected to a sign-in page on another site |
| 5 | capture integrity failure | the protected page-count invariant did not hold, or `--require-content` met an empty capture |
| 6 | OCR was required and unavailable | `--require-ocr` with no working engine |
| 7 | PDF render or validation failure | `--validate-pdf=strict` against a non-conformant file |
| 8 | bundle build or publish failure | the extraction bridge could not parse the snapshot |
| 9 | environment failure | run `webshot doctor` |

Every code is live as of v3.0: nothing exits `1`, and Ctrl-C exits `130`.
[The specification](../04-spec.md#3-exit-codes-must) is normative, and
`webshot --help` prints the same table.

**A failing run still writes its `--report` file.** It carries the process's own
`exit_code` and an `error` string saying what went wrong, with `null` for the
fields the run never reached. On a successful run the `error` key is absent
entirely, so `"error" in report` is the test — that file is the one to attach to
a bug report about a capture that did not happen.

## Common situations

### The run stops with "The server returned HTTP 404"

WebShot refuses to turn an error page into a capture, so a 4xx or 5xx answer
exits `3` (or `4` for 401 and 403) and publishes nothing. A 403 whose page
says the page is not there ("404", "Page Not Found") exits `3` as a 404 does:
some sites answer a missing page that way. Check the address.
If the error page is what you want, `--allow-http-errors` captures it, and the
manifest records the status in `source_response.http_status`.

### Every HTTPS page fails with `ERR_CERT_AUTHORITY_INVALID`

The network is probably inspecting TLS through a proxy whose certificate
authority the browser does not trust, which is common on corporate networks and
in sandboxes. `curl` can succeed where the browser fails, because the two read
different certificate stores. Chromium on Linux reads the NSS database in
`~/.pki/nssdb`; on macOS and Windows it uses the system store. Add the proxy's
CA certificate there, or run WebShot on a network without the proxy.

### The capture is missing the page's images

Check `warnings` in the manifest or the QA report. `--max-assets` (default 50)
caps how many visuals are kept. It counts only visuals the page shows at 32 by
24 pixels or larger, since hidden elements and small icons are skipped, and
the warning says how many the cap left out. Raise it, or narrow the capture
with `--selector`.

### The page is cut off part-way down

Lazy-loading pages need the scroll pass. If the manifest warns that scrolling
"reached the safety limit" before the window settled at the end of the page,
raise `--max-scrolls`, or slow it with `--scroll-delay` so content has time to
load. If it says the page was still loading more at its end, it is more likely an
endless feed of other stories, and the PDF may run on long past what you came
for: capture it again with `--no-scroll`, or a lower `--max-scrolls`.

Some pages never end: a comment feed appends more each time the window nears
the bottom. When the only part still growing is one the capture removes (clean
mode's page chrome, such as `#comments`, or an `--exclude`), the pass stops
once everything else has held still for a few seconds, and a warning names the
part that was still growing. To keep that part, use `--mode faithful`; the
pass then scrolls on, up to `--max-scrolls`.

A page sees a scroll only when the browser draws it, so the pass also stops
when nothing is drawn for 30 seconds after a scroll, and the warning says what
the page saw. If the page was running and the browser drew no frame for it,
the stall was the browser's, not the page's: capture again. If the page had
never been drawn, something held back its first frame, often a script or
stylesheet that blocks rendering and has not arrived.

### The run stops with "The browser's process for this page crashed"

The browser's renderer for the page died, and nothing was captured (exit 5).
WebShot cannot see why, but on a long page it is usually memory: everything
the scroll pass loads stays in the page for the rest of the capture. The
message names the step it happened in and how far the scroll pass went.
Capture less of the page: a lower `--max-scrolls`, `--no-scroll`, or a
`--selector` for just the content.

### Content that loads late is missing

WebShot does not wait for the network to go quiet, because analytics,
streaming and long-polling connections can keep a page busy indefinitely. It
scrolls for lazy-loaded content, then waits up to 30 seconds for web fonts and
for every image that can print. A lazy image the scroll did not reach is
loaded then too; an image the page does not show is not waited for. If the
wait runs out, the warning names the images still loading. If a page fills in
after that, name an element that appears only once it is ready, such as
`--wait-for "[data-dashboard-ready='true']"`; a selector that never matches
fails the run with exit 3.

### The PDF does not look like the page

`--debug-screenshot prepared.png` saves a full-page screenshot of the page as
WebShot prepared it, just before printing. If the screenshot is wrong too, the
problem is in preparation: try `--mode faithful`, or a different `--selector`
or `--exclude`. If the screenshot is right and only the PDF is wrong, the
problem is in print pagination, and the sections below are the place to look.

### The capture is empty, or holds only a popup

If the warning says clean mode hid elements that showed text, a rule for page
chrome matched the page's content: `--mode faithful` keeps it. Clean mode
already keeps what holds the region `--selector` names, and what holds a
visible `<h1>` and most of the page's text. A warning that the page declares
an article whose headline the capture lacks means the page was served, or
prepared, without it: the site may have refused an automated browser or
wanted a sign-in, so open it in your own browser and save it from there.

### Lines are cut off at the side of the page

If the manifest warns that "text runs off the printed page", the page's print
stylesheet lays something out wider than the paper, and the PDF loses whatever
falls past the edge. The bundle's `content.md` still has that text, because it
is read from the page rather than from the render. The warning names the box
that runs off, often a grid column such as `col-sm-8 col-sm-push-4`. Pass
`--css` with a print rule that puts that layout back on the page, for example:

```css
@media print {
  .container { width: auto !important; }
  [class*="col-sm-"] { float: none !important; width: auto !important;
                       left: auto !important; right: auto !important;
                       margin-left: 0 !important; }
}
```

The warning goes away once nothing is cut. `--scale` alone usually does not fix
this, because a layout that is pushed or centred moves with the page width.

A second warning, "text is hidden in a scrolling box", means a box that
scrolls on screen held text that was not scrolled into view. A PDF cannot
scroll, so it prints only the part that was showing. WebShot already lets a
box capped by its own height grow for print whenever it can do that without
covering anything, so a capped log usually prints whole with no warning. It
does the same for a table that scrolls sideways, whenever the table fits the
page once its cells may wrap. It also does it for a web app's layout, where
one pane scrolls inside a frame the size of the window: the pane and the
frame around it are released together, so the whole document prints rather
than one screenful. A dashboard panel in a grid of fixed-height rows is
released too, with the grid's rows left to their content. A panel positioned
over the page, such as a floating contents list or a chat widget, is moved
into the page where it sits in the document, and the capture log says so. All
of this happens inside frames from the page's own site as well. The
warning is for the rest: a table too wide even wrapped, any release that
would have covered neighbouring content, and boxes inside a frame from another
site that WebShot chose to leave: a frame with a sign-in or payment field, or
one too short to show the box grown. The capture log says which it was. For a
box inside a frame, the warning names the frame too, as in
`div#log in iframe[title="Desk log"]`. A third warning, "the release did not
hold", means WebShot changed a frame from another site, and the printed page
showed the change did not work. `--css` cannot reach inside another site's
frame, so that warning is a record, not a thing to fix. The warning names the box. Let it grow or
wrap for print, for example:

```css
@media print {
  .table-wrap { overflow: visible !important; }
  .table-wrap :is(th, td) { white-space: normal !important; }
  .log { max-height: none !important; overflow: visible !important; }
}
```

If the table is still too wide once it wraps, the page-edge warning above
names it instead. A wide table, unlike a pushed or centred layout, gets more
room from a smaller `--scale`. In WebShot's own twelve-column test page,
`--scale 0.7` with the CSS above cleared both warnings.

### A warning says a page of the PDF prints nothing

If the manifest warns that a page "prints nothing inside its margins", that
page holds only the running header and footer: no text, no picture, and no
shape but white. The page's layout reached onto it with nothing to print
there. Most often a box near the end of the page keeps a bottom margin or
padding inside its parent's height, a few pixels past the previous page,
which is enough to start a new one; two forced page breaks in a row, or an
empty box as tall as a page, do the same. WebShot does not remove the page,
because Chromium has already counted it in the footer's "Page 1 of 2". A
`--css` rule that takes the space away prints the document without it:

```css
/* An example: name the element whose margin ends the page. */
.article-footer { margin-bottom: 0 !important; }
```

A page that holds only a box of colour or a rule is not named.

### A box is printed over the text

If the manifest warns that "a fixed box ... prints over" some of the page's
text, a box the page pins to the window, such as a site header, a notice bar
or a chat button, was printed over the words beneath it. On screen the page
scrolls out from under such a box; a PDF cannot scroll, and Chromium prints a
fixed box on every page, at the same place on each. A "sticky" box is printed
once, where the window left it, so one stuck to the bottom of the window can
land over the first page's text. The words stay in the PDF's text layer, so a
search finds them, but on the page the box is drawn over them.

The warning names the box, the pages where it covers text, how many
characters and lines it covers, and the first words it covers, so you can
find the spot. When it prints on more pages than it covers text on, it says
that too. A box over blank margin, a box the page draws text above, and a box
too faint to hide anything are not reported. Pass the name the warning gives
to `--exclude` to capture the page without the box:

```bash
webshot https://example.com/article --exclude "div.notice-bar"
```

`--exclude` also hides a matching box the page adds later, such as a
slide-out that arrives on a timer. The name leaves out an id that looks made
up on each load (a leading digit, a long run of hex digits, a UUID), because a
selector naming it would match nothing on the next run. The warning suggests
`--exclude` only when the name matches that box alone. When the name would
match other elements too, it says so, and a `--css` rule written for the box
is the way to remove it; when the name matches nothing (it was cut short, or
the box is inside a shadow root), it says that instead.

WebShot does not hide these boxes itself, because some are part of the page.
The consent dialogs it knows are the exception: both modes hide them, and a
separate warning names them.

### The page prints over the running header or footer

With the header and footer on, WebShot prints in `--margin`'s margins whatever
`@page` margin the page's own stylesheet sets, so a page that asks for
`@page { margin: 0 }` still leaves them room. A page's margin marked
`!important` is the exception: Chromium lets it win, and the page can print
over the header's title and URL. Hide the box that covers them with
`--exclude`, or capture with `--no-header-footer`, which also leaves the
page's own margins in force.

### A warning says the page keeps text behind a closed control

A "show more" or "Story continues" button, an accordion, a `<details>` the
page shows closed, or a row of tab buttons whose panels the page folds to no
height or no opacity keeps its text out of the PDF. In clean mode WebShot opens
them before printing, so the warning names only what stayed closed: a region
inside part of the page that is hidden as a whole, or a control whose page
did not answer when it was pressed. In faithful mode, or with `--collapsed
closed`, nothing is opened, and `--collapsed open` opens them.

The warning names each control, the region it opens and how many characters
that region holds, and says where the text is, as read from the bundle: in
the bundle but not the PDF, in neither, or nowhere yet when the page fetches
the text only once the control is pressed, as a video page's description
does. For what stays closed, open the control in your own browser and save
the page there, or show the region with a `--css` stylesheet, for example
`#summaryFull { display: block !important; }`, or for a closed `<details>`
`details::details-content { content-visibility: visible !important; }`. A
stylesheet is the less sure of the two: on one page such a rule reserved the
space and printed none of the text. A page that hides the region with an
`!important` rule inside a cascade layer beats any unlayered rule of yours,
`!important` or not; put yours in the same layer, at least as specific, for
example
`@layer reset { [data-part="item-content"][hidden] { display: block !important; } }`
against a reset's `@layer reset { [hidden] { display: none !important; } }`.

### A warning says a carousel shows only some of its slides

A carousel, a box that scrolls sideways through slides, prints the slides
in view and loses the rest, since a PDF cannot scroll. In clean mode WebShot
lays the slides out one under another before printing, where they then fit
the page, so the warning names only a carousel it left as it was: in faithful
mode, or one whose slides would have run past a box that clips them or past
the page. It says how many slides print whole, how many characters the others
hold, and whether that text is in the bundle. To print them, let the box wrap
or stack its slides with a `--css` rule, for example
`.strip { display: block !important; overflow: visible !important; }`, or
capture it in clean mode if it was faithful.

### A warning says a paragraph of the bundle is not in the PDF

WebShot compares each long paragraph of `content.txt`, about 200 characters
or more, with the PDF's text, and names those the PDF lacks, quoting their
opening words. It does so when most of the page printed, which the share over
the whole page would not catch, and leaves out an image's alt text, which a
PDF prints as the image, and text another warning names already. Something
on the page kept the paragraph from printing: often a box with no height or
no opacity that nothing on the page names as closed, or a box that clips it.
Look at the PDF there; a `--css` rule that gives the box its height back
prints it.

### A warning says the text layer has ligature characters

WebShot prints every page with ligatures off. Otherwise Chromium records "fi"
in the PDF's text as the single character "ﬁ", and a search for "first" misses
the word. The warning means some text escaped that step. Usually it sits
somewhere WebShot cannot reach: a closed shadow root, a frame it could not
script, or a pseudo-element with its own `font-feature-settings`. Less often,
the page wrote the character itself. The warning names the characters found.
The bundle's `content.md` is read from the page rather than from the PDF, so
wherever it has the passage, it spells the words out. Text inside a shadow
root or a frame may not be in the bundle at all.

### Nothing was recognized inside the images

`ocr.engine` in the manifest is the engine that actually recognized something. If
it is `null`, either there was nothing to recognize or the engine could not run —
`webshot doctor` distinguishes the two. On a machine where Tesseract cannot be
installed:

```bash
uv sync --extra ocr-rapid    # name any other extras you use too
webshot https://example.com --ocr-engine rapid
```

`--ocr-psm` is a Tesseract setting; under `--ocr-engine rapid` it is warned and
ignored, and under `--protected-viewer` the engine choice itself is warned and
ignored, because that path's text layer comes from OCRmyPDF and its word
coordinates are Tesseract TSV.

### The wrong part of the page was captured

Look at `content_discovery` in the manifest — it names the strategy that chose
the region (`explicit`, `trafilatura`, `static-selectors`, `full-page`). If
`--auto-selector` picked badly, say what you want:

```bash
webshot https://example.com --selector "main article" --exclude ".related"
```

### `--pdfa` was refused

PDF/A conversion strips the accessibility tags Chromium builds, so it is
available on `--protected-viewer` captures only. WebShot refuses rather than
silently trading accessibility for archival conformance
([ADR-0010](../adr/0010-validation-gates.md)).

### `--validate-pdf` says conformance was "not established"

Two different things both report that, and the `detail` says which: either no
validator was found (install veraPDF, or start Docker so `verapdf/cli` can run),
or the file declares no PDF/A conformance level, so there was nothing to
validate. A gate that could not run has not found a problem, which is why
neither case fails even under `strict`.

### A second run says the output path is locked

A per-output lockfile makes a concurrent run against the same output exit `2`
rather than interleaving two captures into one file. Wait for the first to
finish, or give the second its own `--output`.

### A config file is being ignored

It is being ignored on purpose if you did not name it. WebShot reads a settings
file only from `--config` or `WEBSHOT_CONFIG`; there is no `./webshot.toml`
discovery, for the reasons in [Configuration](configuration.md).

## MCP problems

### The client says the server failed to start

Run the client's exact command in a terminal; the reason is printed on stderr.
The usual causes are a `command` that is not the full path to
`.venv/bin/webshot` in your clone, a `--config` file that does not exist (exit
`2`), or the `mcp` extra missing from the environment (exit `9`, with the
`uv sync` command to fix it). A client starts the server in a directory of its
own choosing, so give `output_root` and `roots` as full paths
([setup](mcp.md#set-it-up)).

### The client times out mid-capture

`capture` runs a browser, an OCR pass, and a PDF composition. Set the client's
request timeout above the server's operation timeout (five minutes by default).
Progress notifications are sent throughout, so a capture that is working looks
different from one that has hung.

### `capture` refuses a localhost URL

That is the default policy: MCP captures refuse private, loopback, and
link-local targets. An operator who wants localhost captures opts in with
`[mcp] allow_private_networks = true`. The CLI is unaffected.

### A read tool says a path is outside the allowed roots

The server reads only inside `[mcp] roots`, plus its own `output_root`.
`webshot mcp --config … --print-roots` prints exactly what it will accept.

### `capture` refuses an authentication profile

Either the name is not in `[mcp.auth_profiles]`, or the profile has never been
signed in to. The MCP server cannot open a headed browser; run the
`--interactive-auth` command it prints, once, in a terminal.

## Reporting a bug

Include the QA report:

```bash
webshot <source> --report report.json --verbose
```

It carries the options as they resolved, the timing of each stage, the counts,
every warning, and which validation gates ran — which is usually enough to
reproduce the problem without the page itself. Check it for anything sensitive
before attaching it; it records the source URL and the final URL.
