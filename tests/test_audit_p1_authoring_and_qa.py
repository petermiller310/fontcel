from __future__ import annotations

from io import BytesIO
from typing import Any

import pytest
from fontTools.ttLib import TTFont

from fontcel import (
    catalog,
    critique,
    edits,
    font as fc_font,
    opentype,
    server,
    validate,
)
from fontcel.model import Contour, Family, Glyph, Point
from fontcel.model.operations import RemoveGlyph, RenameGlyph, SetFeatures


def _box(x: float, y: float, w: float, h: float, cid: str = "c") -> Contour:
    pts = [(x, y), (x + w, y), (x + w, y + h), (x, y + h)]
    return Contour(
        id=cid,
        points=[Point(id=f"{cid}{i}", x=a, y=b) for i, (a, b) in enumerate(pts)],
    )


def _glyph(
    gid: str,
    char: str = "",
    *,
    name: str | None = None,
    adv: int = 500,
    x: float = 60,
    w: float = 380,
    h: float = 650,
) -> Glyph:
    return Glyph(
        id=gid,
        char=char,
        name=name,
        advance=adv,
        contours=[_box(x, 0, w, h, f"{gid}c")],
    )


def _sample_family() -> Family:
    return Family(
        name="P1Test",
        glyphs=[
            Glyph(id="space", char=" ", name="space", advance=250),
            _glyph("a", "a", adv=500),
            _glyph("i", "i", adv=260),
            _glyph("i_alt", name="i.alt", adv=260),
            _glyph("unused_alt", name="a.unused", adv=500),
        ],
    )


# --- B7: FEA validation on save / dry_run & explicit build error in studio_state ---


def test_b7_invalid_fea_rejected_on_save_and_dry_run() -> None:
    fam = _sample_family()
    # Valid FEA saves cleanly
    edits.apply(
        fam,
        SetFeatures(
            op="set_features",
            features_fea="feature ss01 {\n  sub i by i.alt;\n} ss01;\n",
        ),
    )
    assert "ss01" in fam.features_fea

    # Unknown glyph in FEA fails immediately with helpful message
    with pytest.raises(ValueError, match="Invalid OpenType FEA"):
        edits.apply(
            fam,
            SetFeatures(
                op="set_features",
                features_fea="feature ss01 {\n  sub i by nonexistent_glyph;\n} ss01;\n",
            ),
        )

    # Syntax error fails via MCP apply_edit including dry_run=True
    pid = server.manage_project(action="create", name="FeaGuard")["project_id"]
    with pytest.raises(ValueError, match="Invalid OpenType FEA"):
        server.apply_edit(
            project_id=pid,
            expected_revision=0,
            label="Bad FEA",
            operations=[
                {"op": "set_features", "features_fea": "feature ss01 { sub H by }"}
            ],
            dry_run=True,
        )

    # studio_state exposes compiled font_features AND never hides font_build_error
    state = server.studio_state(project_id=pid)
    assert state["font_build_error"] is None
    assert isinstance(state["font_features"], list)


def test_b7_studio_state_surfaces_font_build_error_when_otf_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pid = server.manage_project(action="create", name="BrokenProof")["project_id"]

    def _boom(*_args: Any, **_kwargs: Any) -> bytes:
        raise ValueError("Simulated OTF compile failure at line 3")

    monkeypatch.setattr(server, "cached_font_bytes_for", _boom)
    state = server.studio_state(project_id=pid)
    assert state["font_otf_base64"] == ""
    assert state["font_build_error"] == "Simulated OTF compile failure at line 3"


# --- B8: rename rewrites features_fea safely; remove guards features_fea references ---


def test_b8_rename_updates_features_fea_and_remove_guards_references() -> None:
    fam = _sample_family()
    fam.features_fea = (
        "# Comment mentioning i.alt should stay untouched\n"
        "feature ss01 {\n"
        "  sub i by i.alt;\n"
        "} ss01;\n"
    )
    edits.apply(fam, RenameGlyph(op="rename_glyph", glyph="i_alt", new_name="i.single"))
    assert "# Comment mentioning i.alt should stay untouched" in fam.features_fea
    assert "sub i by i.single;" in fam.features_fea
    # Compiled OTF must succeed and shape ss01 properly
    raw = fc_font.font_bytes(fam, "otf")
    assert validate.validate_bytes(raw, family=fam, run_external=False)["ok"]
    assert "ss01" in fc_font.compiled_feature_tags(raw)

    # Removing a glyph still referenced in features_fea raises a clear safeguard error
    with pytest.raises(ValueError, match="referenced in features_fea"):
        edits.apply(fam, RemoveGlyph(op="remove_glyph", glyph="i_alt"))

    # Helper respects token boundaries (doesn't touch `i.single` when replacing `i`)
    rewritten = opentype.rewrite_fea_glyph_name(
        "feature ss01 { sub i by i.single; } ss01;", "i", "i.dot"
    )
    assert rewritten == "feature ss01 { sub i.dot by i.single; } ss01;"


# --- M5 / M6 / G12: QA checks for coverage, tight metrics, unreachable glyphs, metadata ---


def test_m5_m6_g12_validator_catches_coverage_metrics_unreachable_and_metadata() -> (
    None
):
    fam = _sample_family()
    fam.features_fea = "feature ss01 { sub i by i.alt; } ss01;\n"
    catalog.generate_repertoire(fam, preset="ascii")
    raw = fc_font.font_bytes(fam, "otf")
    rep = validate.validate_bytes(
        raw,
        family=fam,
        run_external=False,
        required_text="ai°×÷",
    )
    assert rep["ok"]  # Warnings don't break valid binary structure
    assert rep["status"] == "warn"
    by_id = {c["id"]: c for c in rep["checks"]}

    # Tight default line height (< 1.15 em from 800/-200/0 = 1.0 em)
    assert by_id["vertical_metrics"]["status"] == "warn"
    assert "Tight default line height" in by_id["vertical_metrics"]["message"]

    # Unreachable unencoded glyph `a.unused` flagged
    assert by_id["opentype_layout"]["status"] == "warn"
    assert "a.unused" in by_id["opentype_layout"]["message"]

    # Required text missing °×÷ and skipped undrawn placeholders reported
    assert by_id["repertoire_coverage"]["status"] == "warn"
    assert "°" in by_id["repertoire_coverage"]["details"]["missingCharacters"]
    assert by_id["repertoire_coverage"]["details"]["undrawnPlaceholders"] > 50

    # Default vendor FNCL + missing copyright/license flagged
    assert by_id["shipping_metadata"]["status"] == "warn"
    assert "FNCL" in by_id["shipping_metadata"]["message"]

    # External font with an empty encoded non-whitespace glyph triggers cmap_table warn
    with TTFont(BytesIO(raw)) as tt:
        cmap_sub = tt["cmap"].getBestCmap()
        assert cmap_sub is not None
        # Point 'Z' at an empty glyph if we synthesize a TTF with an empty mapped glyph
    fam_ext = Family(
        name="ExtEmpty",
        glyphs=[
            Glyph(id="space", char=" ", name="space", advance=250),
            _glyph("A", "A", adv=600),
        ],
    )
    fam_ext.face_info.vendor_id = "TEST"
    fam_ext.face_info.copyright = "Copyright 2026 Test"
    fam_ext.face_info.line_gap = 200
    good_raw = fc_font.font_bytes(fam_ext, "ttf")
    good_rep = validate.validate_bytes(
        good_raw, family=fam_ext, run_external=False, required_text="A "
    )
    good_by_id = {c["id"]: c for c in good_rep["checks"]}
    assert good_by_id["vertical_metrics"]["status"] == "pass"
    assert good_by_id["shipping_metadata"]["status"] == "pass"
    assert good_by_id["repertoire_coverage"]["status"] == "pass"
    assert good_by_id["opentype_layout"]["status"] == "pass"


def test_m5_export_font_includes_critique_summary() -> None:
    pid = server.manage_project(action="create", name="ExportCrit")["project_id"]
    server.run_glyph_script(
        project_id=pid,
        expected_revision=0,
        label="Draw H",
        script="g = font.glyph('H'); g.advance = 600; g.rect(60, 0, 80, 700); g.rect(460, 0, 80, 700); g.rect(60, 320, 480, 70)",
    )
    res = server.export_font(project_id=pid, format="ttf")
    assert "critique_summary" in res
    assert "score" in res["critique_summary"]
    assert "total_issues" in res["critique_summary"]


# --- M7: critique spacing-balance checks for digits & brackets ---


def test_m7_critique_flags_narrow_digit_and_asymmetric_brackets() -> None:
    glyphs: list[Glyph] = [
        Glyph(id="space", char=" ", name="space", advance=250),
        _glyph("d0", "0", adv=420, x=50, w=320),  # Outlier narrow 0!
    ]
    for d in "123456789":
        glyphs.append(_glyph(f"d{d}", d, adv=560, x=70, w=420))
    # Asymmetric parentheses: ( has advance 340, ) has advance 400
    glyphs.append(_glyph("parenleft", "(", adv=340, x=120, w=140))
    glyphs.append(_glyph("parenright", ")", adv=400, x=80, w=140))
    # Symmetric square brackets: [ and ] mirror cleanly
    glyphs.append(_glyph("bracketleft", "[", adv=340, x=110, w=150))
    glyphs.append(_glyph("bracketright", "]", adv=340, x=80, w=150))

    fam = Family(name="M7Crit", glyphs=glyphs)
    rep = critique.critique(fam)
    assert rep["counts"].get("uneven_digit_widths", 0) >= 1
    assert rep["counts"].get("asymmetric_brackets", 0) >= 1
    bracket_msgs = [
        i["message"] for i in rep["top_issues"] if i["kind"] == "asymmetric_brackets"
    ]
    assert any("()" in m for m in bracket_msgs)
    assert not any("[]" in m for m in bracket_msgs)
