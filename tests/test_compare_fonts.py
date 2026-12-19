"""Tests for multi-project font comparison previews and frontend comparison helpers."""

from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from fontcel import font as fc_font, server, store
from fontcel.model import Contour, Family, Glyph, Point, VerticalMetrics

ROOT = Path(__file__).resolve().parents[1]


def _rect(x0: float, y0: float, x1: float, y1: float) -> Contour:
    return Contour(
        points=[
            Point(x=x0, y=y0),
            Point(x=x0, y=y1),
            Point(x=x1, y=y1),
            Point(x=x1, y=y0),
        ]
    )


def _find_bun() -> str:
    if found := shutil.which("bun"):
        return found
    candidate = Path.home() / ".bun" / "bin" / "bun"
    if candidate.is_file() and os.access(candidate, os.X_OK):
        return str(candidate)
    raise AssertionError("Bun executable not found")


def _insert_family(family: Family) -> str:
    store.init()
    with store.database(True) as db:
        return store.insert(db, store.uid(), family)


def test_studio_state_preview_projects_returns_abc_coverage_and_handles_unavailable() -> (
    None
):
    fam_a = Family(
        name="MathMigo Sans A",
        vertical=VerticalMetrics(
            ascender=750, descender=-230, cap_height=700, x_height=520
        ),
        preview="Math 37 + 48 = 85",
        glyphs=[
            Glyph(id="space", char=" ", name="space", advance=260),
            Glyph(id="M", char="M", advance=760, contours=[_rect(60, 0, 700, 700)]),
            Glyph(id="a", char="a", advance=560, contours=[_rect(50, 0, 510, 520)]),
            Glyph(id="Z", char="Z", advance=580),  # undrawn placeholder
        ],
    )
    fam_b = Family(
        name="MathMigo Sans B",
        vertical=VerticalMetrics(
            ascender=740, descender=-210, cap_height=700, x_height=530
        ),
        preview="Math 37 + 48 = 85",
        glyphs=[
            Glyph(id="space", char=" ", name="space", advance=260),
            Glyph(id="M", char="M", advance=820, contours=[_rect(40, 0, 780, 700)]),
            Glyph(id="a", char="a", advance=600, contours=[_rect(40, 0, 560, 530)]),
            Glyph(id="Q", char="Q", advance=720, contours=[_rect(50, -40, 670, 700)]),
        ],
    )
    fam_empty = Family(
        name="MathMigo Empty",
        glyphs=[
            Glyph(id="M", char="M", advance=600),
            Glyph(id="a", char="a", advance=520),
        ],
    )
    fam_broken = Family(
        name="MathMigo Broken",
        glyphs=[
            Glyph(id="M", char="M", advance=700, contours=[_rect(50, 0, 650, 700)]),
        ],
        features_fea="feature broken { syntax error !!! } broken;",
    )

    pid_a = _insert_family(fam_a)
    pid_b = _insert_family(fam_b)
    pid_empty = _insert_family(fam_empty)
    pid_broken = _insert_family(fam_broken)

    rev_a_before = store.read_document(pid_a).revision
    rev_b_before = store.read_document(pid_b).revision

    res = server.studio_state(
        project_id=pid_a,
        preview_projects=[
            pid_a,
            pid_b,
            pid_empty,
            pid_broken,
            "nonexistent_proj",
            pid_a,
        ],
    )
    assert res["unchanged"] is False
    assert res["mode"] == "previews"
    previews = res["previews"]
    # Duplicate pid_a is deduplicated while preserving order.
    assert [p["project_id"] for p in previews] == [
        pid_a,
        pid_b,
        pid_empty,
        pid_broken,
        "nonexistent_proj",
    ]

    pa, pb, pempty, pbroken, pmissing = previews

    assert pa["available"] is True
    assert pa["name"] == "MathMigo Sans A"
    assert pa["glyph_count"] == 4
    assert pa["drawn_count"] == 3  # space + M + a (Z is an undrawn placeholder)
    assert set(pa["drawn_chars"]) == {" ", "M", "a"}
    assert pa["placeholder_chars"] == "Z"
    assert pa["vertical"]["ascender"] == 750
    assert base64.b64decode(pa["font_otf_base64"])[:4] == b"OTTO"

    assert pb["available"] is True
    assert pb["name"] == "MathMigo Sans B"
    assert "Q" in pb["drawn_chars"]
    assert pb["placeholder_chars"] == ""
    assert pb["vertical"]["ascender"] == 740
    assert base64.b64decode(pb["font_otf_base64"])[:4] == b"OTTO"

    # Empty project has 0 drawn glyphs and explicitly lists placeholders.
    assert pempty["drawn_count"] == 0
    assert pempty["drawn_chars"] == ""
    assert set(pempty["placeholder_chars"]) == {"M", "a"}

    # Broken project fails individually with an explicit build error without breaking A/B.
    assert pbroken["available"] is False
    assert pbroken["font_otf_base64"] == ""
    assert pbroken["font_build_error"]

    # Missing project reports unavailable clearly without failing the batch.
    assert pmissing["available"] is False
    assert pmissing["error"]

    # Read-only guarantee: project revisions are untouched.
    assert store.read_document(pid_a).revision == rev_a_before
    assert store.read_document(pid_b).revision == rev_b_before


def test_web_compare_font_helpers_group_abc_and_segment_missing_glyphs() -> None:
    script = """
import {
  pickInitialCompareIds,
  segmentSampleForFont,
} from "./web/compareFonts.ts";

const projects = [
  { id: "p_other", name: "Forma", revision: 1, glyphs: 4 },
  { id: "p_c", name: "MathMigo Sans C", revision: 12, glyphs: 118 },
  { id: "p_a", name: "MathMigo Sans A", revision: 12, glyphs: 118 },
  { id: "p_b", name: "MathMigo Sans B", revision: 16, glyphs: 118 },
  { id: "p_mono", name: "Relay Mono", revision: 3, glyphs: 80 },
];

const picked = pickInitialCompareIds("p_a", projects);
const seg = segmentSampleForFont("Ma Z Q!", "Ma", "Z");
process.stdout.write(JSON.stringify({ picked, seg }));
"""
    raw = subprocess.check_output([_find_bun(), "-e", script], cwd=ROOT, text=True)
    data = json.loads(raw)
    assert data["picked"] == ["p_a", "p_b", "p_c"]

    seg = data["seg"]
    assert seg["missingChars"] == ["Q", "!"]
    assert seg["placeholderChars"] == ["Z"]
    assert seg["coveredCount"] == 2
    assert seg["totalNonSpaceCount"] == 5
    # Contiguous drawn run stays together ("Ma "), then placeholder "Z", then space " ", then missing "Q", "!"
    assert [s["kind"] for s in seg["segments"]] == [
        "drawn",
        "placeholder",
        "drawn",
        "missing",
        "missing",
    ]
    assert seg["segments"][0]["text"] == "Ma "
    assert seg["segments"][1]["char"] == "Z"
    assert seg["segments"][3]["char"] == "Q"


def _drawn_family(name: str) -> Family:
    return Family(
        name=name,
        glyphs=[
            Glyph(id="space", char=" ", name="space", advance=260),
            Glyph(id="H", char="H", advance=640, contours=[_rect(60, 0, 580, 700)]),
        ],
    )


def _preview(pid: str, seconds: float) -> dict[str, Any]:
    return server._project_previews([pid], seconds)[0]


def test_preview_of_slow_font_comes_back_pending_and_compiles_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A large imported font (e.g. 3k glyphs, ~1M kern pairs) can take 30s+ to
    compile cold. Comparison reads must not block on it past the app's tool-call
    timeout, and repeated or concurrent reads must share one build."""
    pid_slow = _insert_family(_drawn_family("Slow Imported Reference"))
    pid_fast = _insert_family(_drawn_family("Fast Neighbour Reference"))
    real_font_bytes = fc_font.font_bytes
    release = threading.Event()
    builds: list[str] = []

    def gated_font_bytes(family: Family, *args: Any, **kwargs: Any) -> bytes:
        builds.append(family.name)
        if family.name == "Slow Imported Reference":
            assert release.wait(10), "test never released the slow build"
        return real_font_bytes(family, *args, **kwargs)

    monkeypatch.setattr(fc_font, "font_bytes", gated_font_bytes)
    monkeypatch.setattr(server, "PREVIEW_COMPILE_WAIT_SECONDS", 0.2)

    started = time.monotonic()
    res = server.studio_state(
        project_id=pid_slow, preview_projects=[pid_slow, pid_fast]
    )
    assert time.monotonic() - started < 3
    slow, fast = res["previews"]
    assert slow["pending"] is True
    assert slow["available"] is False
    assert slow["font_build_error"] is None
    assert slow["font_otf_base64"] == ""
    # Coverage is known before the binary is: the card can show its header.
    assert set(slow["drawn_chars"]) == {" ", "H"}
    # The fast font in the same batch is not held back by the slow one.
    assert fast["pending"] is False
    assert fast["available"] is True

    # Concurrent re-reads while it compiles join the one running build.
    with ThreadPoolExecutor(max_workers=4) as pool:
        again = list(pool.map(lambda _: _preview(pid_slow, 0.05), range(4)))
    assert all(e["pending"] for e in again)
    assert builds.count("Slow Imported Reference") == 1

    release.set()
    for _ in range(100):
        ready = _preview(pid_slow, 0.5)
        if not ready["pending"]:
            break
    assert ready["available"] is True
    assert base64.b64decode(ready["font_otf_base64"])[:4] == b"OTTO"
    assert builds.count("Slow Imported Reference") == 1


def test_preview_build_failure_is_reported_not_rebuilt_on_every_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pid = _insert_family(_drawn_family("Failing Imported Reference"))
    release = threading.Event()
    builds: list[str] = []

    def failing_font_bytes(family: Family, *args: Any, **kwargs: Any) -> bytes:
        builds.append(family.name)
        release.wait(10)
        raise ValueError("Simulated GPOS overflow")

    monkeypatch.setattr(fc_font, "font_bytes", failing_font_bytes)
    first = _preview(pid, 0.05)
    assert first["pending"] is True
    release.set()
    for _ in range(100):
        later = _preview(pid, 0.5)
        if not later["pending"]:
            break
    assert later["available"] is False
    assert later["font_build_error"] == "Simulated GPOS overflow"
    again = _preview(pid, 0.05)
    assert again["font_build_error"] == "Simulated GPOS overflow"
    assert builds == ["Failing Imported Reference"]


def test_preview_batch_of_slow_fonts_shares_one_wait_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pids = [_insert_family(_drawn_family(f"Batch Slow {i}")) for i in range(4)]
    release = threading.Event()

    def stalled_font_bytes(family: Family, *args: Any, **kwargs: Any) -> bytes:
        release.wait(10)
        raise ValueError("released")

    monkeypatch.setattr(fc_font, "font_bytes", stalled_font_bytes)
    monkeypatch.setattr(server, "PREVIEW_COMPILE_WAIT_SECONDS", 0.3)
    try:
        started = time.monotonic()
        res = server.studio_state(project_id=pids[0], preview_projects=pids)
        elapsed = time.monotonic() - started
        assert all(p["pending"] for p in res["previews"])
        assert elapsed < 1.0, f"4 cold fonts waited {elapsed:.2f}s, not one budget"
    finally:
        release.set()


def test_imported_ttf_project_previews_for_comparison() -> None:
    imported = server.manage_project(
        action="import", path=str(ROOT / "tests" / "fixtures" / "linden-source.ttf")
    )
    pid = imported["project_id"]
    res = server.studio_state(project_id=pid, preview_projects=[pid])
    (entry,) = res["previews"]
    assert entry["project_id"] == pid
    assert entry["pending"] is False
    assert entry["available"] is True, entry["font_build_error"]
    assert entry["drawn_count"] > 0
    assert base64.b64decode(entry["font_otf_base64"])[:4] == b"OTTO"


def test_compile_timeout_is_an_error_and_an_edit_retries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    family = _drawn_family("Preview timeout")
    original = fc_font.font_bytes

    def timeout(*args: Any, **kwargs: Any) -> bytes:
        raise TimeoutError("Compiler failed")

    monkeypatch.setattr(fc_font, "font_bytes", timeout)
    doc = family.model_dump_json()
    with pytest.raises(TimeoutError, match="Compiler failed"):
        fc_font.font_bytes_within(doc, family, 1)
    monkeypatch.setattr(fc_font, "font_bytes", original)
    family.name = "Corrected"
    assert fc_font.font_bytes_within(family.model_dump_json(), family, 1)
