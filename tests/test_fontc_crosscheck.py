"""Regression tests for fontc cross-check harness and compiler/UFO parity fixes."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from fontTools.ttLib import TTFont

from fontcel import font as fc_font, sample, ufo, validate
from scripts import crosscheck_fontc as xc


def test_truetype_hmtx_lsb_matches_glyf_xmin_on_curved_glyphs() -> None:
    """Regression: cu2qu off-curve control points must not diverge from hmtx LSB."""
    fam = sample.starter()
    ttf = fc_font.font_bytes(fam, "ttf")
    with TTFont(BytesIO(ttf)) as tt:
        glyf: Any = tt["glyf"]
        hmtx: Any = tt["hmtx"]
        for gname in tt.getGlyphOrder():
            tg = glyf[gname]
            if tg.numberOfContours != 0:
                assert hmtx[gname][1] == tg.xMin, (
                    f"{gname}: hmtx.lsb={hmtx[gname][1]} != glyf.xMin={tg.xMin}"
                )
    qa = validate.validate_bytes(ttf, family=fam, run_external=False)
    outline_check = next(c for c in qa["checks"] if c["id"] == "outlines_and_hinting")
    assert outline_check["status"] == "pass"

    # Deliberately break hmtx LSB on 'a' and verify validator catches it.
    with TTFont(BytesIO(ttf)) as tt:
        adv, lsb = tt["hmtx"]["a"]
        tt["hmtx"]["a"] = (adv, lsb + 4)
        buf = BytesIO()
        tt.save(buf)
        broken = buf.getvalue()
    qa_broken = validate.validate_bytes(broken, family=fam, run_external=False)
    broken_outline = next(
        c for c in qa_broken["checks"] if c["id"] == "outlines_and_hinting"
    )
    assert broken_outline["status"] == "warn"
    assert "hmtx LSB disagrees with glyf xMin" in broken_outline["message"]


def test_ufo_export_emits_unified_vertical_metrics_and_languagesystems(
    tmp_path: Path,
) -> None:
    """Regression: UFO 3 exports emit explicit hhea/OS/2 metrics and detected languagesystems."""
    rich = xc.build_rich_static_family()
    ufo_font = ufo.make_font(rich)
    info: Any = ufo_font.info
    assert info.openTypeOS2TypoAscender == 800
    assert info.openTypeOS2TypoDescender == -200
    assert info.openTypeOS2TypoLineGap == 100
    assert info.openTypeHheaAscender == 800
    assert info.openTypeHheaDescender == -200
    assert info.openTypeHheaLineGap == 100

    fea = ufo_font.features.text or ""
    assert "languagesystem DFLT dflt;" in fea
    assert "languagesystem latn dflt;" in fea
    assert "feature mark" in fea

    # Roundtrip UFO reload preserves the family cleanly.
    ufo_dir = tmp_path / "CrossCheckSans.ufo"
    ufo_font.save(ufo_dir, overwrite=True)
    reloaded = ufo.decode(ufo_dir)
    assert reloaded.face_info.line_gap == 100
    assert reloaded.face_info.hhea_line_gap == 100
    assert reloaded.ligatures == {"f/i": "f_i"}


def test_crosscheck_classifier_detects_real_regressions() -> None:
    """Verify compare_compiled_pair catches real metric/advance/shaping regressions."""
    rich = xc.build_rich_static_family()
    good = fc_font.font_bytes(rich, "ttf")

    same = xc.compare_compiled_pair(
        "self_check",
        good,
        good,
        shape_texts=["AV", "fi"],
        explicit_underline=True,
    )
    assert same["ok"] is True
    assert same["unexpected_differences"] == []

    # Mutate advance width and hhea lineGap on the reference binary.
    with TTFont(BytesIO(good)) as tt:
        adv, lsb = tt["hmtx"]["A"]
        tt["hmtx"]["A"] = (adv + 40, lsb)
        hhea: Any = tt["hhea"]
        hhea.lineGap = 0
        buf = BytesIO()
        tt.save(buf)
        mutated = buf.getvalue()

    diff_rep = xc.compare_compiled_pair(
        "mutated_check",
        good,
        mutated,
        shape_texts=["AV"],
        explicit_underline=True,
    )
    assert diff_rep["ok"] is False
    areas = {d["area"] for d in diff_rep["unexpected_differences"]}
    assert "hhea.metrics" in areas
    assert "advance[A]" in areas
    assert "shaping" in areas


@pytest.mark.skipif(
    xc.find_fontc() is None,
    reason="Optional dev/CI tool `fontc` not installed (set FONTC_BIN to run)",
)
def test_live_fontc_crosscheck_all_scenarios() -> None:
    fontc_bin = xc.find_fontc()
    assert fontc_bin is not None
    report = xc.run_crosscheck(fontc_bin)
    assert report["ok"], f"fontc cross-check reported unexpected diffs: {report}"
    assert len(report["scenarios"]) == 3
    assert all(s["fontcel_ots"] == "pass" for s in report["scenarios"])
    assert all(s["fontc_ots"] == "pass" for s in report["scenarios"])
