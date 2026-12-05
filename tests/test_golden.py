"""Run the golden harness from pytest.

Marked `golden` because it launches a browser and runs Tesseract, so the
default test run skips it (see `addopts` in pyproject.toml).  Run it with:

    uv run pytest -m golden
    uv run python tools/golden/check.py      # same work, readable report
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.golden.check import main as check_main  # noqa: E402
from tools.golden.corpus import CORPUS  # noqa: E402
from tools.golden.harness import (  # noqa: E402
    manifest_digest_failures,
    normalize_text,
)


@pytest.mark.golden
@pytest.mark.browser
@pytest.mark.parametrize("case", CORPUS, ids=lambda case: case.id)
def test_case_matches_its_golden(case: object) -> None:
    assert check_main(["--case", case.id]) == 0  # type: ignore[attr-defined]


# --------------------------------------------------------------------------- #
# The assertions the snapshot comparison cannot make
#
# `normalized_snapshot` recomputes every manifest checksum over the normalized
# text, so a wrong published checksum is replaced before it is compared. These
# tests plant the defect the corpus therefore cannot see and prove the
# assertion catches it — a guard nothing can trip is a guard that proves
# nothing (docs/09 P7-11, P8-42).
# --------------------------------------------------------------------------- #


def _bundle(tmp_path: Path, files: dict[str, str], manifest: dict) -> object:
    from tools.golden.harness import RunArtifacts

    bundle = tmp_path / "capture.ai"
    bundle.mkdir()
    for name, body in files.items():
        # Bytes, not `write_text`: on Windows that writes `\r\n`, and the file
        # would no longer be the one `_record` describes (docs/09 P10-24).
        (bundle / name).write_bytes(body.encode("utf-8"))
    (bundle / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    pdf = tmp_path / "capture.pdf"
    pdf.write_bytes(b"%PDF-1.7\n")
    return RunArtifacts(
        case=CORPUS[0],
        workdir=tmp_path,
        pdf=pdf,
        bundle=bundle,
        report=tmp_path / "report.json",
        exit_code=0,
        stderr="",
    )


def _record(body: str) -> dict:
    data = body.encode("utf-8")
    return {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def test_a_truthful_manifest_reports_no_digest_failures(tmp_path: Path) -> None:
    body = "# a bundle file\n"
    run = _bundle(
        tmp_path, {"content.md": body}, {"files": {"content.md": _record(body)}}
    )
    assert manifest_digest_failures(run) == []


def test_a_wrong_published_checksum_is_caught(tmp_path: Path) -> None:
    """The exact regression the corpus masked: a consumer verifying the bundle
    it was handed would find the checksum does not describe the file."""
    body = "# a bundle file\n"
    record = _record(body)
    record["sha256"] = "0" * 64
    run = _bundle(tmp_path, {"content.md": body}, {"files": {"content.md": record}})
    problems = manifest_digest_failures(run)
    assert any(
        "sha256 for content.md does not describe the file" in p for p in problems
    )


def test_a_wrong_published_length_is_caught(tmp_path: Path) -> None:
    body = "# a bundle file\n"
    record = _record(body)
    record["bytes"] = 1
    run = _bundle(tmp_path, {"content.md": body}, {"files": {"content.md": record}})
    assert any("is 1 bytes" in problem for problem in manifest_digest_failures(run))


def test_a_manifest_naming_a_file_that_was_not_written_is_caught(
    tmp_path: Path,
) -> None:
    run = _bundle(tmp_path, {}, {"files": {"content.md": _record("x")}})
    assert any(
        "was not written" in problem for problem in manifest_digest_failures(run)
    )


def test_the_protected_viewer_list_shape_is_checked_too(tmp_path: Path) -> None:
    """The protected manifest records `files` as a list, not a mapping, and it
    was masked by the same rewrite."""
    body = "page one\n"
    record = {"file": "content.txt", **_record(body)}
    record["sha256"] = "f" * 64
    run = _bundle(tmp_path, {"content.txt": body}, {"files": [record]})
    assert any("content.txt" in problem for problem in manifest_digest_failures(run))


# --------------------------------------------------------------------------- #
# A raster's digest is a fact about the fonts that drew its text (P7-14), so
# the portable profile masks it. These tests plant the defect that masking
# would otherwise hide and prove the assertion catches it.
# --------------------------------------------------------------------------- #


def _raster_bundle(tmp_path: Path, assets: dict, raster: bytes = b"\x89PNG\r\n\x1a\nX"):
    from tools.golden.harness import RunArtifacts

    bundle = tmp_path / "capture.ai"
    (bundle / "assets").mkdir(parents=True)
    (bundle / "assets" / "asset-001.png").write_bytes(raster)
    (bundle / "assets.json").write_text(json.dumps(assets), encoding="utf-8")
    pdf = tmp_path / "capture.pdf"
    pdf.write_bytes(b"%PDF-1.7\n")
    return RunArtifacts(
        case=CORPUS[0],
        workdir=tmp_path,
        pdf=pdf,
        bundle=bundle,
        report=tmp_path / "report.json",
        exit_code=0,
        stderr="",
    )


def test_a_truthful_asset_digest_reports_no_failures(tmp_path: Path) -> None:
    from tools.golden.harness import asset_digest_failures

    raster = b"\x89PNG\r\n\x1a\nX"
    run = _raster_bundle(
        tmp_path,
        {
            "visual_assets": [
                {
                    "id": "asset-001",
                    "file": "assets/asset-001.png",
                    "sha256": hashlib.sha256(raster).hexdigest(),
                }
            ]
        },
        raster=raster,
    )
    assert asset_digest_failures(run) == []


def test_a_wrong_asset_digest_is_caught(tmp_path: Path) -> None:
    """The regression masking would otherwise hide: the portable profile
    throws this value away before comparing, so if nothing asserted it, a
    bundle published with a checksum that does not describe its own raster
    would pass every profile — the P8-42 shape, one artifact over."""
    from tools.golden.harness import asset_digest_failures

    run = _raster_bundle(
        tmp_path,
        {
            "visual_assets": [
                {"id": "asset-001", "file": "assets/asset-001.png", "sha256": "0" * 64}
            ]
        },
    )
    problems = asset_digest_failures(run)
    assert any("does not match the digest of" in problem for problem in problems)


def test_an_asset_record_naming_a_missing_raster_is_caught(tmp_path: Path) -> None:
    from tools.golden.harness import asset_digest_failures

    run = _raster_bundle(
        tmp_path,
        {
            "visual_assets": [
                {"id": "gone", "file": "assets/absent.png", "sha256": "0" * 64}
            ]
        },
    )
    assert any("not in the bundle" in problem for problem in asset_digest_failures(run))


def test_the_picture_annotation_shape_is_asserted_too(tmp_path: Path) -> None:
    """content.json carries the same digest under a different shape. A map the
    masker reads and the assertion does not would mask a value nothing checks."""
    from tools.golden.harness import asset_digest_failures

    run = _raster_bundle(tmp_path, {"visual_assets": []})
    (run.bundle / "content.json").write_text(
        json.dumps(
            {
                "pictures": [
                    {
                        "annotations": [
                            {
                                "content": {
                                    "webshot": {
                                        "asset_id": "asset-001",
                                        "file": "assets/asset-001.png",
                                        "sha256": "0" * 64,
                                    }
                                }
                            }
                        ]
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    assert any("asset-001" in problem for problem in asset_digest_failures(run)), (
        "the annotation shape must be asserted, not only the visual_assets shape"
    )


def _legacy_content(run, record: dict) -> None:
    legacy = run.bundle / "legacy"
    legacy.mkdir()
    (legacy / "content.json").write_text(
        json.dumps({"visual_assets": [record]}), encoding="utf-8"
    )


def test_the_legacy_bundle_digest_is_asserted_too(tmp_path: Path) -> None:
    """The portable profile masks legacy/content.json's raster digest as well.
    The assertion used to read its own list of two artifacts, so that one
    value was masked and checked by nothing (docs/09 P18-1)."""
    from tools.golden.harness import asset_digest_failures

    run = _raster_bundle(tmp_path, {"visual_assets": []})
    _legacy_content(
        run, {"id": "asset-001", "file": "assets/asset-001.png", "sha256": "0" * 64}
    )
    problems = asset_digest_failures(run)
    assert any(
        problem.startswith("legacy/content.json asset-001: sha256")
        for problem in problems
    ), problems


def test_a_truthful_legacy_digest_resolves_against_the_bundle_root(
    tmp_path: Path,
) -> None:
    """`legacy/` holds only JSON; the raster its record names is the bundle's
    own. Resolving it next to the legacy file would fail a correct bundle."""
    from tools.golden.harness import asset_digest_failures

    raster = b"\x89PNG\r\n\x1a\nX"
    run = _raster_bundle(tmp_path, {"visual_assets": []}, raster=raster)
    _legacy_content(
        run,
        {
            "id": "asset-001",
            "file": "assets/asset-001.png",
            "sha256": hashlib.sha256(raster).hexdigest(),
        },
    )
    assert asset_digest_failures(run) == []


def test_a_digest_that_names_no_file_fails_rather_than_being_skipped(
    tmp_path: Path,
) -> None:
    """A published digest nothing can verify is not a pass, and it is also the
    value the portable profile masks, so skipping it meant nothing read it."""
    from tools.golden.harness import asset_digest_failures

    run = _raster_bundle(
        tmp_path, {"visual_assets": [{"id": "asset-001", "sha256": "0" * 64}]}
    )
    problems = asset_digest_failures(run)
    assert any(
        "asset-001" in problem and "names no file" in problem for problem in problems
    ), problems


def test_every_artifact_the_portable_profile_masks_is_asserted() -> None:
    """The masker and the assertion read one tuple. Planting a wrong digest in
    each masked artifact in turn proves the tuple is the one actually read."""
    import tempfile

    from tools.golden.harness import _OCR_BEARING_ARTIFACTS, asset_digest_failures

    wrong = {
        "visual_assets": [
            {"id": "asset-001", "file": "assets/asset-001.png", "sha256": "0" * 64}
        ]
    }
    for artifact in _OCR_BEARING_ARTIFACTS:
        with tempfile.TemporaryDirectory() as directory:
            run = _raster_bundle(Path(directory), {"visual_assets": []})
            path = run.bundle / artifact.removeprefix("bundle/")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(wrong), encoding="utf-8")
            assert asset_digest_failures(run), f"{artifact} is masked but not asserted"


def test_the_portable_profile_masks_a_raster_digest_in_every_bundle_shape() -> None:
    """Including the legacy bundle, which was absent from the artifact list:
    its OCR text was scrubbed incidentally while its confidence and digest
    were never masked, so that artifact was not in fact covered."""
    from tools.golden.harness import MASKED_RASTER_DIGEST, portable

    record = {
        "visual_assets": [
            {
                "id": "asset-001",
                "file": "assets/asset-001.png",
                "sha256": "a" * 64,
                "ocr": {"text": "Revenue 2026", "confidence": 96.72},
            }
        ]
    }
    files = {
        name: json.dumps(record)
        for name in (
            "bundle/assets.json",
            "bundle/content.json",
            "bundle/legacy/content.json",
        )
    }
    result = portable(files)
    for name in files:
        assert MASKED_RASTER_DIGEST in result[name], name
        assert "a" * 64 not in result[name], name
        assert "96.72" not in result[name], f"{name}: confidence is font-dependent too"


def test_a_dimension_the_recording_never_wrote_counts_as_drift() -> None:
    """Treating "unknown" as "same" is how a dimension that moves the output
    stays invisible: the fonts changed, the fingerprint had no font key, and
    the run reported "environment matches the recording" while twelve cases
    differed."""
    from tools.golden.harness import PROFILE_KEYS, profile_for

    assert "fonts" in PROFILE_KEYS
    recorded = {"platform": "Darwin", "playwright": "1.62.0", "tesseract": "t 5.5.3"}
    current = {**recorded, "fonts": "369 fonts, 9bedbc3ec25e"}
    profile, reason = profile_for(recorded, current)
    assert profile == "portable"
    assert "fonts" in reason and "not recorded" in reason
    profile, reason = profile_for(current, current)
    assert profile == "strict", "a fingerprint that matches is still strict"


@pytest.mark.parametrize(
    "version",
    ["3.0.0", "3.1.0rc1", "3.1.0.dev0", "3.1.0.post2", "3.1.0+g1a2b3c.d20261003"],
)
def test_every_release_form_of_the_version_is_masked(
    version: str, tmp_path: Path
) -> None:
    """A pre-release or dev build is a version bump, not a change in output."""
    text = f"Producer: WebShot {version}. Created by WebShot {version} (1 page)"
    assert normalize_text(text, tmp_path) == (
        "Producer: WebShot <VERSION>. Created by WebShot <VERSION> (1 page)"
    )


def _font_tree(root: Path, size: int = 4) -> Path:
    """The Linux layout: nothing at the top, every font in a package's folder."""
    font = root / "truetype" / "dejavu" / "DejaVuSans.ttf"
    font.parent.mkdir(parents=True)
    font.write_bytes(b"\0" * size)
    return font


def test_the_font_fingerprint_reads_fonts_in_subdirectories(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`iterdir()` read only the top level, and a Linux distribution puts no
    font there, so the fingerprint was "none" on every Linux machine and a font
    update reported "environment matches the recording" (docs/09 P18-2)."""
    from tools.golden import harness

    font = _font_tree(tmp_path)
    monkeypatch.setattr(harness, "FONT_DIRECTORIES", (str(tmp_path),))
    before = harness.font_fingerprint()
    assert before.startswith("1 fonts, "), before

    font.write_bytes(b"\0" * 8)  # the font was rebuilt
    assert harness.font_fingerprint() != before


def test_a_font_reached_twice_is_counted_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A root nested in another (macOS's `Supplemental/` was listed on its own
    as well) or a symlinked font must not be counted twice: the count is part
    of the value a recording is compared against."""
    from tools.golden import harness

    font = _font_tree(tmp_path)
    (tmp_path / "alias.ttf").symlink_to(font)
    monkeypatch.setattr(harness, "FONT_DIRECTORIES", (str(tmp_path), str(font.parent)))
    twice = harness.font_fingerprint()
    assert twice.startswith("1 fonts, ")

    # Under the target's name, so the value is the one the font alone gives,
    # whichever path the walk happened to meet first.
    (tmp_path / "alias.ttf").unlink()
    monkeypatch.setattr(harness, "FONT_DIRECTORIES", (str(font.parent),))
    assert harness.font_fingerprint() == twice


def test_no_fonts_at_all_is_still_reported_as_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tools.golden import harness

    (tmp_path / "truetype").mkdir()
    (tmp_path / "truetype" / "README").write_text("not a font", encoding="utf-8")
    monkeypatch.setattr(harness, "FONT_DIRECTORIES", (str(tmp_path),))
    assert harness.font_fingerprint() == "none"


def _ocr_path_snapshot(engine: str, producer: str) -> dict[str, str]:
    return {
        "bundle/manifest.json": json.dumps(
            {"pdf": {"searchable_ocr_layer": True, "text_layer_engine": engine}}
        ),
        "pdf.json": json.dumps({"metadata": {"/Producer": producer}}),
    }


def test_the_portable_profile_masks_the_ocr_path_versions() -> None:
    """An OCRmyPDF bump moved only `text_layer_engine` and the producer pikepdf
    writes, and the check reported it as a real output change. The tool's name
    stays compared: a different engine is a different output."""
    from tools.golden.harness import portable

    recorded = portable(
        _ocr_path_snapshot("OCRmyPDF 17.12.1", "pikepdf 10.12.0"), ocr_pdf_text=True
    )
    bumped = portable(
        _ocr_path_snapshot("OCRmyPDF 17.13.0", "pikepdf 10.16.0"), ocr_pdf_text=True
    )
    assert bumped == recorded
    assert "OCRmyPDF <VERSION>" in recorded["bundle/manifest.json"]
    assert "pikepdf <VERSION>" in recorded["pdf.json"]
    other_engine = portable(
        _ocr_path_snapshot("Tesseract 5.5.3", "pikepdf 10.12.0"), ocr_pdf_text=True
    )
    assert other_engine != recorded


def test_the_strict_profile_masks_the_ocr_path_versions_too() -> None:
    """The recorded environment holds no OCRmyPDF or pikepdf version, so the
    same bump left the recording machine on `strict`, where those two strings
    were the only difference (docs/09 P20-12). `strict` still compares what
    only `portable` masks: the Chromium version, which the recorded
    environment does track through Playwright's."""
    from tools.golden.harness import comparable

    recorded = comparable(
        _ocr_path_snapshot("OCRmyPDF 17.12.1", "pikepdf 10.12.0"), "strict"
    )
    bumped = comparable(
        _ocr_path_snapshot("OCRmyPDF 17.13.0", "pikepdf 10.16.0"), "strict"
    )
    assert bumped == recorded
    assert "OCRmyPDF <VERSION>" in recorded["bundle/manifest.json"]
    assert "pikepdf <VERSION>" in recorded["pdf.json"]
    other_engine = comparable(
        _ocr_path_snapshot("Tesseract 5.5.3", "pikepdf 10.12.0"), "strict"
    )
    assert other_engine != recorded
    assert comparable(
        _ocr_path_snapshot("OCRmyPDF 17.12.1", "Skia/PDF m151"), "strict"
    ) != comparable(_ocr_path_snapshot("OCRmyPDF 17.12.1", "Skia/PDF m152"), "strict")


# --------------------------------------------------------------------------- #
# The environment a run used, named against the recording (docs/09 P85)
# --------------------------------------------------------------------------- #


def test_the_recorded_font_list_is_the_recorded_fingerprint() -> None:
    """The list is what names a changed font; the fingerprint is what chooses
    the profile. They must describe the same fonts, or the names lie."""
    from tools.golden.harness import GOLDEN_ROOT, fingerprint_of

    recorded = json.loads((GOLDEN_ROOT / "environment.json").read_text("utf-8"))
    assert recorded["font_files"] == sorted(recorded["font_files"])
    assert fingerprint_of(recorded["font_files"]) == recorded["fonts"]


def test_the_fingerprint_is_the_digest_of_the_font_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tools.golden import harness

    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "One.ttf").write_bytes(b"x" * 3)
    (tmp_path / "Two.otf").write_bytes(b"y" * 5)
    monkeypatch.setattr(harness, "FONT_DIRECTORIES", (str(tmp_path),))
    assert harness.font_files() == ["One.ttf:3", "Two.otf:5"]
    assert harness.font_fingerprint() == harness.fingerprint_of(harness.font_files())


def test_a_font_that_changed_is_named() -> None:
    """P7-14: a macOS update rewrote Helvetica.ttc and twelve cases failed
    under "environment matches the recording". The fingerprint now says that
    the fonts moved; this says which."""
    from tools.golden.harness import font_changes

    before = ["Helvetica.ttc:1000", "Menlo.ttc:20", "Old.ttf:5"]
    after = ["Helvetica.ttc:1200", "Menlo.ttc:20", "New.otf:7"]
    assert font_changes(before, after) == (
        "1 changed (Helvetica.ttc 1000 -> 1200 bytes); 1 added (New.otf); "
        "1 removed (Old.ttf)"
    )
    many = [f"F{i}.ttf:{i}" for i in range(12)]
    assert font_changes([], many, limit=2) == "12 added (F0.ttf, F1.ttf, and 10 more)"
    assert font_changes(before, before) == "the same fonts"


def test_every_dimension_that_differs_is_named_and_unrecorded_is_not_a_match() -> None:
    from tools.golden.harness import environment_drift

    recorded = {
        "platform": "Darwin",
        "python": "3.12",
        "playwright": "1.63.0",
        "tesseract": "tesseract 5.5.3",
        "fonts": "2 fonts, aaaaaaaaaaaa",
        "font_files": ["A.ttf:1", "B.ttf:2"],
        "chromium": "153.0.8010.12",
    }
    current = {
        **recorded,
        "fonts": "2 fonts, bbbbbbbbbbbb",
        "font_files": ["A.ttf:1", "B.ttf:3"],
        "os": "macOS 27.1 (26B10)",
        "ghostscript": "10.07.1",
        "runner": "self-hosted",
    }
    assert environment_drift(recorded, current) == [
        "fonts: recorded '2 fonts, aaaaaaaaaaaa', this machine '2 fonts, "
        "bbbbbbbbbbbb': 1 changed (B.ttf 2 -> 3 bytes)",
        "os: not recorded; this machine has 'macOS 27.1 (26B10)'",
        "ghostscript: not recorded; this machine has '10.07.1'",
    ]
    # The runner is reported, never compared: the recording machine runs CI
    # as "self-hosted" and records as "local".
    assert not any(
        line.startswith("runner") for line in environment_drift(recorded, current)
    )


def test_the_named_dimensions_do_not_choose_the_profile() -> None:
    """They are new to the recording; one that matched by default must not
    force the portable profile the day it is first written."""
    from tools.golden.harness import NAMED_KEYS, PROFILE_KEYS, profile_for

    recorded = dict.fromkeys(PROFILE_KEYS, "x")
    current = {**recorded, **dict.fromkeys(NAMED_KEYS, "y")}
    assert profile_for(recorded, current) == (
        "strict",
        "environment matches the recording",
    )


def test_only_a_real_difference_becomes_a_ci_warning() -> None:
    from tools.golden.check import drift_annotation

    assert drift_annotation(["os: not recorded; this machine has 'macOS 27.0'"]) is None
    assert drift_annotation([]) is None
    warning = drift_annotation(
        [
            "fonts: recorded 'a', this machine 'b': 1 changed (H.ttc 1 -> 2 bytes)",
            "x: 100%",
        ]
    )
    assert warning == (
        "::warning title=Golden corpus environment::fonts: recorded 'a', this "
        "machine 'b': 1 changed (H.ttc 1 -> 2 bytes) | x: 100%25"
    )


def test_the_bundled_chromium_is_read_from_the_locked_playwright() -> None:
    """Chromium is pinned through Playwright's version in uv.lock. If a
    Playwright release moves the file this reads, this fails rather than
    the record saying "unknown" from then on."""
    from importlib.metadata import version

    from tools.golden.harness import GOLDEN_ROOT, bundled_chromium

    found = bundled_chromium()
    assert re.fullmatch(r"\d+\.\d+\.\d+\.\d+", found), found
    recorded = json.loads((GOLDEN_ROOT / "environment.json").read_text("utf-8"))
    if recorded["playwright"] == version("playwright"):
        assert recorded["chromium"] == found


def test_the_environment_names_the_os_release_and_each_tool() -> None:
    from tools.golden.harness import (
        NAMED_KEYS,
        PROFILE_KEYS,
        REPORTED_KEYS,
        environment,
    )

    current = environment()
    assert set(current) == {*PROFILE_KEYS, *NAMED_KEYS, *REPORTED_KEYS, "font_files"}
    assert current["os"] and current["os"] != current["platform"]
    for key in ("tesseract", "leptonica", "ghostscript"):
        assert current[key], key  # "absent" when not installed, never empty


def _chunks_snapshot(confidence: float) -> dict[str, str]:
    record = {
        "id": "page-001-chunk-001",
        "page": 1,
        "kind": "primary_ocr",
        "text": "Recognized line one\nRecognized line two",
        "ocr_confidence": confidence,
    }
    chunks = json.dumps(record, ensure_ascii=False) + "\n"
    return {
        "bundle/chunks.jsonl": chunks,
        "bundle/manifest.json": json.dumps(
            {
                "files": {
                    "chunks.jsonl": {
                        "bytes": len(chunks.encode()),
                        "sha256": hashlib.sha256(chunks.encode()).hexdigest(),
                    }
                }
            }
        ),
    }


def test_the_portable_profile_masks_a_chunks_ocr_confidence() -> None:
    """A newer Tesseract read page 1 at 96.0 where the recording read 95.96,
    and the golden corpus failed on that and the checksum it moved (P149)."""
    from tools.golden.harness import MASKED_FLOAT, comparable, portable

    recorded = portable(_chunks_snapshot(95.96))
    assert portable(_chunks_snapshot(96.0)) == recorded
    [line] = recorded["bundle/chunks.jsonl"].splitlines()
    assert json.loads(line)["ocr_confidence"] == MASKED_FLOAT
    # The line's own newline is untouched, and `strict` still compares the
    # confidence. The reading itself is masked as one placeholder (P154).
    assert recorded["bundle/chunks.jsonl"].endswith("}\n")
    assert comparable(_chunks_snapshot(96.0), "strict") != comparable(
        _chunks_snapshot(95.96), "strict"
    )


# --------------------------------------------------------------------------- #
# The protected-viewer reading (docs/09 P154). Tesseract 5.5.5 rewrote the TSV
# confidence column of both pages, and with it each chunk's `ocr_confidence`,
# while reading every word the same; the portable profile masked neither.
# These tests prove the profile now masks what the recognizer decides, that a
# change WebShot makes still fails it, and that the assertion holding the
# masked values to their derivation catches each defect it exists for.
# --------------------------------------------------------------------------- #

_TSV_HEADER = (
    "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num"
    "\tleft\ttop\twidth\theight\tconf\ttext"
)
# Two lines of one paragraph, a structural row of each level, and a blank
# word row Tesseract writes for a space it could not read: not a word.
_TSV_ROWS = (
    "1\t1\t0\t0\t0\t0\t0\t0\t100\t50\t-1\t",
    "2\t1\t1\t0\t0\t0\t5\t5\t90\t30\t-1\t",
    "3\t1\t1\t1\t0\t0\t5\t5\t90\t30\t-1\t",
    "4\t1\t1\t1\t1\t0\t5\t5\t90\t10\t-1\t",
    "5\t1\t1\t1\t1\t1\t5\t5\t30\t10\t95.500000\tQuarterly",
    "5\t1\t1\t1\t1\t2\t40\t5\t30\t10\t96.250000\treview",
    "4\t1\t1\t1\t2\t0\t5\t20\t90\t10\t-1\t",
    "5\t1\t1\t1\t2\t1\t5\t20\t40\t10\t91.000000\tSENTINEL",
    "5\t1\t1\t1\t2\t2\t50\t20\t5\t10\t-1\t ",
)
_TSV = "\n".join((_TSV_HEADER, *_TSV_ROWS)) + "\n"
_WORDS = [
    {
        "text": "Quarterly",
        "confidence": 95.5,
        "bbox": [5, 5, 30, 10],
        "line": [1, 1, 1],
    },
    {"text": "review", "confidence": 96.25, "bbox": [40, 5, 30, 10], "line": [1, 1, 1]},
    {
        "text": "SENTINEL",
        "confidence": 91.0,
        "bbox": [5, 20, 40, 10],
        "line": [1, 1, 2],
    },
]
_READING = "Quarterly review\nSENTINEL"
_CONFIDENCE = round((95.5 + 96.25 + 91.0) / 3, 2)


def _viewer_files() -> dict[str, Any]:
    """A protected-viewer bundle whose every derived value is truthful."""
    ocr = {
        "text": _READING,
        "confidence": _CONFIDENCE,
        "word_count": 3,
        "language": "eng",
        "engine": "Tesseract",
        "page_segmentation_mode": 11,
        "tsv": "ocr/page-001.tsv",
        "alternate": None,
        "words": [dict(word) for word in _WORDS],
    }
    return {
        "content": {
            "schema_version": "1.1",
            "title": "Fixture",
            "source": "https://fixture.invalid/viewer",
            "pages": [{"page": 1, "image": "pages/page-001.png", "ocr": ocr}],
        },
        "chunks": [
            {
                "id": "page-001-chunk-001",
                "page": 1,
                "kind": "primary_ocr",
                "text": _READING,
                "ocr_confidence": _CONFIDENCE,
            }
        ],
        "counts": {
            "pages": 1,
            "chunks": 1,
            "text_characters": 26,
            "ocr_words": 3,
            "primary_ocr_text_characters": len(_READING),
            "alternate_ocr_pages": 0,
            "ocr_mean_confidence": _CONFIDENCE,
        },
        "tsv": _TSV,
    }


def _viewer_run(tmp_path: Path, files: dict[str, Any]) -> Any:
    from tools.golden.harness import RunArtifacts

    bundle = tmp_path / "capture.ai"
    (bundle / "ocr").mkdir(parents=True)
    if files["tsv"] is not None:
        (bundle / "ocr" / "page-001.tsv").write_bytes(files["tsv"].encode("utf-8"))
    (bundle / "content.json").write_text(json.dumps(files["content"]), "utf-8")
    (bundle / "chunks.jsonl").write_bytes(
        "".join(json.dumps(chunk) + "\n" for chunk in files["chunks"]).encode()
    )
    (bundle / "manifest.json").write_text(
        json.dumps({"content": files["counts"], "files": []}), "utf-8"
    )
    pdf = tmp_path / "capture.pdf"
    pdf.write_bytes(b"%PDF-1.7\n")
    return RunArtifacts(
        case=CORPUS[0],
        workdir=tmp_path,
        pdf=pdf,
        bundle=bundle,
        report=tmp_path / "report.json",
        exit_code=0,
        stderr="",
    )


def test_a_truthful_viewer_reading_reports_no_failures(tmp_path: Path) -> None:
    from tools.golden.harness import ocr_reading_failures

    assert ocr_reading_failures(_viewer_run(tmp_path, _viewer_files())) == []


def _page_ocr(files: dict[str, Any]) -> dict[str, Any]:
    ocr: dict[str, Any] = files["content"]["pages"][0]["ocr"]
    return ocr


@pytest.mark.parametrize(
    ("defect", "expected"),
    [
        (
            lambda f: f["chunks"][0].update(ocr_confidence=96.0),
            "ocr_confidence 96.0 is not its reading's",
        ),
        (
            lambda f: _page_ocr(f).update(confidence=96.0),
            "confidence 96.0 is not what ocr/page-001.tsv says",
        ),
        (
            lambda f: _page_ocr(f)["words"][1].update(confidence=97.0),
            "differ from word 2",
        ),
        (
            lambda f: _page_ocr(f)["words"][2].update(bbox=[5, 21, 40, 10]),
            "differ from word 3",
        ),
        (lambda f: _page_ocr(f).update(word_count=4), "word_count 4 is not what"),
        (
            lambda f: _page_ocr(f).update(text="Quarterly review SENTINEL"),
            "text 'Quarterly review SENTINEL' is not what",
        ),
        (
            lambda f: f["chunks"][0].update(text="Quarterly review"),
            "line 2 reads 'SENTINEL'",
        ),
        (
            lambda f: f["chunks"][0].update(text="Quarterly review SENTINEL"),
            "line 1 reads 'Quarterly review'",
        ),
        (
            lambda f: f["chunks"][0].update(text=_READING + "\nextra"),
            "carry 'extra' after the reading's last line",
        ),
        (
            lambda f: f["chunks"][0].update(page=2),
            "names page 2, which content.json holds no reading for",
        ),
        (
            lambda f: f["chunks"][0].update(kind="alternate_ocr"),
            "is cut from a alternate reading the page lacks",
        ),
        (lambda f: f.update(chunks=[]), "page 1's primary_ocr chunks: line 1"),
        (
            lambda f: f["counts"].update(ocr_mean_confidence=96.07),
            "ocr_mean_confidence is 96.07",
        ),
        (lambda f: f["counts"].update(ocr_words=169), "ocr_words is 169"),
        (lambda f: f["counts"].update(chunks=2), "chunks is 2"),
        (lambda f: f["counts"].pop("alternate_ocr_pages"), "publishes no alternate"),
        (
            lambda f: f.update(tsv=f["tsv"].replace("\tconf\t", "\tconfidence\t")),
            "header is",
        ),
        (lambda f: f.update(tsv=None), "names ocr/page-001.tsv, which is not in"),
        (lambda f: _page_ocr(f).update(tsv=""), "names no TSV its reading came from"),
        (
            lambda f: f.update(tsv=f["tsv"].replace("\t91.000000\t", "\tninety\t")),
            "does not parse",
        ),
    ],
)
def test_a_reading_that_does_not_follow_from_its_tsv_is_caught(
    tmp_path: Path, defect: Any, expected: str
) -> None:
    """Each value the portable profile masks, planted wrong, is reported: a
    masked value nothing asserts is a value nothing checks."""
    from tools.golden.harness import ocr_reading_failures

    files = _viewer_files()
    defect(files)
    problems = ocr_reading_failures(_viewer_run(tmp_path, files))
    assert any(expected in problem for problem in problems), problems


def test_a_web_bundle_has_no_viewer_reading_to_check(tmp_path: Path) -> None:
    """The web path's content.json holds no `pages`; its readings are asset
    records, which the raster and sentinel checks own."""
    from tools.golden.harness import ocr_reading_failures

    run = _raster_bundle(tmp_path, {"visual_assets": []})
    (run.bundle / "content.json").write_text('{"texts": []}', "utf-8")
    assert ocr_reading_failures(run) == []


def _viewer_snapshot(files: dict[str, Any]) -> dict[str, str]:
    return {
        "bundle/content.json": json.dumps(files["content"], indent=2),
        "bundle/chunks.jsonl": "".join(
            json.dumps(chunk, ensure_ascii=False) + "\n" for chunk in files["chunks"]
        ),
        "bundle/ocr/page-001.tsv": files["tsv"],
        "bundle/manifest.json": json.dumps(
            {
                "content": files["counts"],
                "files": [
                    {"file": "chunks.jsonl", **_record("x")},
                    {"file": "ocr/page-001.tsv", **_record("y")},
                ],
                "warnings": ["OCR is probabilistic."],
            },
            indent=2,
        ),
    }


def _reread(files: dict[str, Any]) -> dict[str, Any]:
    """The same bundle as a newer Tesseract reads it: every confidence and one
    box moved, the words the same, and the derived values to match."""
    newer: dict[str, Any] = json.loads(
        json.dumps({key: value for key, value in files.items() if key != "tsv"})
    )
    newer["tsv"] = (
        files["tsv"]
        .replace("95.500000", "96.443954")
        .replace("96.250000", "96.029015")
        .replace("91.000000", "90.586739")
        .replace("\t40\t5\t30\t10\t", "\t41\t5\t29\t10\t")
    )
    ocr = _page_ocr(newer)
    for word, confidence in zip(
        ocr["words"], (96.443954, 96.029015, 90.586739), strict=True
    ):
        word["confidence"] = confidence
    ocr["words"][1]["bbox"] = [41, 5, 29, 10]
    ocr["confidence"] = round((96.443954 + 96.029015 + 90.586739) / 3, 2)
    newer["chunks"][0]["ocr_confidence"] = ocr["confidence"]
    newer["counts"]["ocr_mean_confidence"] = ocr["confidence"]
    return newer


def test_a_newer_tesseract_reading_compares_equal_on_portable(tmp_path: Path) -> None:
    """The shape of the 5.5.5 failure: same words, new confidences. It must
    pass `portable`, still fail `strict`, and still satisfy the assertion."""
    from tools.golden.harness import comparable, ocr_reading_failures

    recorded, newer = _viewer_files(), _reread(_viewer_files())
    assert newer["chunks"][0]["ocr_confidence"] != _CONFIDENCE
    assert ocr_reading_failures(_viewer_run(tmp_path, newer)) == []
    expected, actual = _viewer_snapshot(recorded), _viewer_snapshot(newer)
    assert comparable(expected, "portable", ocr_pdf_text=True) == comparable(
        actual, "portable", ocr_pdf_text=True
    )
    assert comparable(expected, "strict") != comparable(actual, "strict")


def test_portable_keeps_the_tsv_header_and_masks_its_rows() -> None:
    from tools.golden.harness import MASKED_OCR_TSV_ROWS, portable

    result = portable(_viewer_snapshot(_viewer_files()), ocr_pdf_text=True)
    assert result["bundle/ocr/page-001.tsv"] == (
        f"{_TSV_HEADER}\n{MASKED_OCR_TSV_ROWS}\n"
    )
    chunk = json.loads(result["bundle/chunks.jsonl"].split("\n")[0])
    assert chunk == {
        "id": "page-001-chunk-001",
        "page": 1,
        "kind": "primary_ocr",
        "text": "<OCR-TEXT>",
        "ocr_confidence": -1.0,
    }


def test_a_tsv_the_reading_does_not_declare_is_not_masked() -> None:
    """A `.tsv` the user captured is a source, not recognition output."""
    from tools.golden.harness import portable

    files = _viewer_snapshot(_viewer_files())
    files["bundle/source/table.tsv"] = "a\tb\n1\t2\n"
    assert portable(files)["bundle/source/table.tsv"] == "a\tb\n1\t2\n"


def _replace(name: str, old: str, new: str) -> Any:
    def change(snapshot: dict[str, str]) -> None:
        assert old in snapshot[name], (name, old)
        snapshot[name] = snapshot[name].replace(old, new)

    return change


@pytest.mark.parametrize(
    "change",
    [
        _replace("bundle/ocr/page-001.tsv", "\tconf\t", "\tconfidence\t"),
        _replace("bundle/chunks.jsonl", "page-001-chunk-001", "page-001-chunk-01"),
        _replace("bundle/chunks.jsonl", '"primary_ocr"', '"ocr"'),
        _replace("bundle/manifest.json", "OCR is probabilistic.", "OCR is exact."),
        _replace(
            "bundle/content.json",
            '"page_segmentation_mode": 11',
            '"page_segmentation_mode": 6',
        ),
        lambda snapshot: snapshot.pop("bundle/ocr/page-001.tsv"),
    ],
    ids=["tsv-column", "chunk-id", "chunk-kind", "warning", "psm", "tsv-missing"],
)
def test_a_change_webshot_makes_still_fails_portable(change: Any) -> None:
    """Masking the reading must not mask the bundle: what WebShot writes
    around it is still compared."""
    from tools.golden.harness import comparable

    recorded = _viewer_snapshot(_viewer_files())
    changed = dict(recorded)
    change(changed)
    assert comparable(recorded, "portable", ocr_pdf_text=True) != comparable(
        changed, "portable", ocr_pdf_text=True
    )


#: What the hosted macOS image's Tesseract 5.5.5 published for protected-viewer,
#: as its run uploaded it (docs/09 P154): both pages' TSVs and the chunks.
TESSERACT_555 = (
    REPO_ROOT / "tests" / "fixtures" / "tesseract" / "protected-viewer-5.5.5"
)


def _tesseract_555_snapshot() -> tuple[dict[str, str], dict[str, str]]:
    from tools.golden.harness import CASES_BY_ID, read_snapshot

    recorded = read_snapshot(CASES_BY_ID["protected-viewer"])
    newer = dict(recorded)
    for path in sorted(TESSERACT_555.rglob("*")):
        if path.is_file():
            name = f"bundle/{path.relative_to(TESSERACT_555).as_posix()}"
            assert name in recorded, f"{name} is not an artifact of the golden"
            newer[name] = path.read_bytes().decode("utf-8")
    return recorded, newer


def test_the_recorded_5_5_5_reading_differs_only_in_its_confidences() -> None:
    """The fixture is what P154 says it is: every word's `conf` moved, and
    nothing else did, so a pass below is about confidences alone."""
    recorded, newer = _tesseract_555_snapshot()
    for page in ("bundle/ocr/page-001.tsv", "bundle/ocr/page-002.tsv"):
        before, after = recorded[page].split("\n"), newer[page].split("\n")
        assert len(before) == len(after)
        moved = 0
        for old, new in zip(before, after, strict=True):
            if not old:  # the newline that ends the file
                assert not new
                continue
            old_fields, new_fields = old.split("\t"), new.split("\t")
            assert (
                old_fields[:10] + old_fields[11:] == new_fields[:10] + new_fields[11:]
            )
            moved += old_fields[10] != new_fields[10]
        assert moved == sum(1 for row in before[1:] if row.startswith("5\t"))
    chunks = [
        (json.loads(old), json.loads(new))
        for old, new in zip(
            recorded["bundle/chunks.jsonl"].splitlines(),
            newer["bundle/chunks.jsonl"].splitlines(),
            strict=True,
        )
    ]
    assert [(old["ocr_confidence"], new["ocr_confidence"]) for old, new in chunks] == [
        (95.96, 96.0),
        (96.19, 96.2),
    ]
    for old, new in chunks:
        assert {**old, "ocr_confidence": 0} == {**new, "ocr_confidence": 0}


def test_tesseract_5_5_5s_reading_of_the_protected_viewer_passes_portable() -> None:
    """The reading that failed every webshot-ai pull request, laid over the
    recorded golden: it must pass `portable` and still fail `strict`."""
    from tools.golden.harness import comparable

    recorded, newer = _tesseract_555_snapshot()
    assert comparable(recorded, "portable", ocr_pdf_text=True) == comparable(
        newer, "portable", ocr_pdf_text=True
    )
    assert comparable(recorded, "strict") != comparable(newer, "strict")
