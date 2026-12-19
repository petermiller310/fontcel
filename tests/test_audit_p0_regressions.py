from __future__ import annotations

import os
import stat
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from fontTools.ttLib import TTFont

from fontcel import (
    catalog,
    compiled,
    critique,
    designspace,
    font as fc_font,
    opentype,
    server,
    spacing,
    strokes,
    validate,
)
from fontcel.model import (
    Anchor,
    Component,
    Contour,
    Family,
    Glyph,
    Master,
    Point,
    Stroke,
)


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
    h: int = 500,
    anchors: list[Anchor] | None = None,
) -> Glyph:
    return Glyph(
        id=gid,
        char=char,
        name=name,
        advance=adv,
        contours=[_box(60, 0, 80, h, f"{gid}a"), _box(300, 0, 80, h // 2, f"{gid}b")],
        anchors=anchors or [],
    )


def _base_glyphs() -> list[Glyph]:
    return [
        Glyph(id="space", char=" ", name="space", advance=250),
        _glyph("T", "T", adv=560, h=700),
        _glyph("o", "o", adv=520),
        _glyph("odieresis", "ö", adv=520),
        _glyph("f", "f", adv=320, h=720),
        _glyph("i", "i", adv=240),
        _glyph("i_alt", name="i.alt", adv=240),
        _glyph("f_i", name="f_i", adv=560, h=720),
        Glyph(
            id="H",
            char="H",
            advance=600,
            contours=[
                _box(60, 0, 80, 700, "l"),
                _box(460, 0, 80, 700, "r"),
                _box(60, 320, 480, 70, "bar"),
            ],
        ),
    ]


def _shaped(fam: Family, text: str) -> list[tuple[str, int]]:
    return [(i["name"], i["advance"]) for i in fc_font.shape(fam, text)["items"]]


# --- B1: languagesystem hoisting preserves auto liga/kern/mark across scripts ---


def test_b1_user_languagesystems_hoisted_preserve_auto_liga_kern_and_multiscript() -> (
    None
):
    kern_groups = [
        {"name": "T_L", "side": "left", "members": ["T"]},
        {"name": "o_R", "side": "right", "members": ["o", "odieresis"]},
    ]
    user_fea = (
        "languagesystem DFLT dflt;\n"
        "languagesystem latn dflt;\n"
        "feature ss01 { sub i by i.alt; } ss01;\n"
    )
    # B1a: auto liga must still apply to Latin 'fi'
    fam_a = Family(
        name="B1Test",
        glyphs=_base_glyphs(),
        kern_groups=kern_groups,
        kerning={"@T_L/@o_R": -80},
        ligatures={"f/i": "f_i"},
        features_fea=user_fea,
    )
    assert _shaped(fam_a, "fi") == [("f_i", 560)]

    # B1b: auto kern must still apply to Latin 'To' alongside user GPOS feature
    fam_b = fam_a.model_copy(
        update={
            "features_fea": user_fea + "feature cpsp { pos T <10 0 20 0>; } cpsp;\n"
        }
    )
    assert _shaped(fam_b, "To") == [("T", 480), ("o", 520)]

    # B1c: multi-script family (Latin + Greek) with user 'languagesystem DFLT dflt;' compiles cleanly
    fam_c = Family(
        name="B1Multi",
        glyphs=[*_base_glyphs(), _glyph("alpha", "\u03b1")],
        ligatures={"f/i": "f_i"},
        features_fea="languagesystem DFLT dflt;\nfeature ss01 { sub i by i.alt; } ss01;\n",
    )
    raw = fc_font.font_bytes(fam_c, "otf")
    assert validate.validate_bytes(raw, family=fam_c, run_external=False)["ok"]
    assert _shaped(fam_c, "fi") == [("f_i", 560)]

    # Commented-out `# feature liga {` must NOT suppress auto liga
    fam_comment = fam_a.model_copy(
        update={"features_fea": "# feature liga { sub f i by f_i; } liga;\n"}
    )
    assert _shaped(fam_comment, "fi") == [("f_i", 560)]


# --- B2: zero-value kerning exception overrides non-zero class/mixed kern ---


def test_b2_zero_kerning_exception_overrides_class_and_mixed_rules() -> None:
    kern_groups = [
        {"name": "T_L", "side": "left", "members": ["T"]},
        {"name": "o_R", "side": "right", "members": ["o", "odieresis"]},
    ]
    fam = Family(
        name="B2Test",
        glyphs=_base_glyphs(),
        kern_groups=kern_groups,
        kerning={"@T_L/@o_R": -80, "T/odieresis": 0},
    )
    assert spacing.effective_pair(fam, "T", "o") == -80
    assert spacing.effective_pair(fam, "T", "odieresis") == 0
    assert _shaped(fam, "To") == [("T", 480), ("o", 520)]
    assert _shaped(fam, "Tö") == [("T", 560), ("odieresis", 520)]

    # Mixed group rule overridden by 0-value pair exception
    fam_mixed = Family(
        name="B2Mixed",
        glyphs=_base_glyphs(),
        kern_groups=kern_groups,
        kerning={"T/@o_R": -60, "T/odieresis": 0},
    )
    assert _shaped(fam_mixed, "To") == [("T", 500), ("o", 520)]
    assert _shaped(fam_mixed, "Tö") == [("T", 560), ("odieresis", 520)]


# --- B3: generate_repertoire empty placeholders are NOT exported as blank encoded chars ---


def test_b3_empty_repertoire_placeholders_not_encoded_on_export() -> None:
    fam = Family(name="B3Test", glyphs=_base_glyphs())
    added = catalog.generate_repertoire(fam, preset="ascii")
    assert len(added) > 50
    # Model retains placeholders so the Coverage viewer & glyph list show them as Empty
    assert any(g.char == "#" for g in fam.glyphs)

    for fmt in ("otf", "ttf"):
        raw = fc_font.font_bytes(fam, fmt)
        with TTFont(BytesIO(raw)) as tt:
            cmap = tt.getBestCmap() or {}
            # Drawn characters and whitespace ARE mapped
            assert ord("H") in cmap
            assert ord(" ") in cmap
            assert 0x00A0 in cmap
            # Undrawn placeholder '#' is NOT mapped (allows OS/browser fallback!)
            assert ord("#") not in cmap
            assert ord("$") not in cmap
            assert "numbersign" not in tt.getGlyphOrder()


# --- B4 + B5: variable STAT axis values, nameID 25, fvar PS names, and TTF overlap flags ---


def _variable_family() -> Family:
    base = [
        *_base_glyphs(),
        Glyph(
            id="H_comp",
            char="A",
            advance=600,
            components=[Component(source="H", x=0, y=0)],
        ),
    ]
    fam = Family(name="VarAudit", glyphs=base)
    bold: dict[str, Any] = {}
    for g in fam.glyphs:
        d = g.model_copy(deep=True)
        for c in d.contours:
            for p in c.points:
                if p.x > 100:
                    p.x += 40
        bold[g.id] = {
            "contours": [c.model_dump() for c in d.contours],
            "components": [c.model_dump() for c in d.components],
            "advance": g.advance + (30 if g.contours else 0),
        }
    return Family.model_validate(
        {
            **fam.model_dump(),
            "masters": [
                Master(id="bold", name="Bold", weight=700, drawings=bold).model_dump()
            ],
        }
    )


def test_b4_b5_variable_stat_values_ps_names_and_ttf_overlap_flags() -> None:
    vf_fam = _variable_family()
    ttf_bytes = designspace.compile_variable(vf_fam, outline_format="ttf")
    cff2_bytes = designspace.compile_variable(vf_fam, outline_format="cff2")

    for data in (ttf_bytes, cff2_bytes):
        qa = validate.validate_bytes(data, family=vf_fam, run_external=False)
        assert qa["ok"], qa
        with TTFont(BytesIO(data)) as tt:
            # B4: STAT must have populated axis values (not bare 0-count STAT!)
            stat_tbl: Any = tt["STAT"].table
            assert stat_tbl.AxisValueCount >= 2
            # Variations PostScript Name Prefix (nameID 25) and fvar instance postScriptNameID
            name_tbl: Any = tt["name"]
            assert name_tbl.getDebugName(25) == "VarAudit"
            fvar_tbl: Any = tt["fvar"]
            assert len(fvar_tbl.instances) >= 2
            for inst in fvar_tbl.instances:
                assert inst.postscriptNameID not in (None, 0xFFFF)
                assert name_tbl.getDebugName(inst.postscriptNameID)

    # B5: Variable TTF sets OVERLAP_SIMPLE (0x40) on simple glyphs and OVERLAP_COMPOUND (0x0400) on composites
    with TTFont(BytesIO(ttf_bytes)) as tt:
        glyf: Any = tt["glyf"]
        assert glyf["H"].numberOfContours == 3
        assert bool(glyf["H"].flags[0] & 0x40)
        assert glyf["A"].isComposite()
        assert all(bool(comp.flags & 0x0400) for comp in glyf["A"].components)

    # Validator catches bare STAT with AxisValueCount == 0
    with TTFont(BytesIO(ttf_bytes)) as tt:
        stat_tbl = tt["STAT"].table
        stat_tbl.AxisValueArray = None
        stat_tbl.AxisValueCount = 0
        buf = BytesIO()
        tt.save(buf)
        bad = buf.getvalue()
    bad_qa = validate.validate_bytes(bad, run_external=False)
    assert not bad_qa["ok"]
    assert any(
        c["id"] == "variable_tables" and c["status"] == "fail" for c in bad_qa["checks"]
    )


# --- B6: OTS key alignment & external tool execution ---


def test_b6_external_tool_keys_and_ots_sanitize_execution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tools = opentype.available_external_tools()
    assert "ots-sanitize" in tools
    assert "cffsubr" in tools
    assert "fontmake" in tools

    fam = Family(name="B6Test", glyphs=_base_glyphs())
    raw = fc_font.font_bytes(fam, "otf")

    # Fake passing ots-sanitize on PATH
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_ots = bin_dir / "ots-sanitize"
    fake_ots.write_text('#!/bin/sh\ncp "$1" "$2"\nexit 0\n', encoding="utf-8")
    os.chmod(fake_ots, 0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")

    rep_ok = validate.validate_bytes(raw, family=fam, run_external=True)
    assert rep_ok["external_tools"]["ots-sanitize"]["status"] == "pass"
    assert rep_ok["ok"]

    # Fake failing ots-sanitize on PATH
    fake_ots.write_text("#!/bin/sh\necho 'bad table' >&2\nexit 1\n", encoding="utf-8")
    rep_fail = validate.validate_bytes(raw, family=fam, run_external=True)
    assert rep_fail["external_tools"]["ots-sanitize"]["status"] == "fail"
    assert not rep_fail["ok"]


# --- B9: auto mark/mkmk/ccmp guarded against user FEA ---


def test_b9_auto_mark_features_guarded_when_user_defines_mark() -> None:
    a = _glyph("a", "a", adv=500, anchors=[Anchor(name="top", x=250, y=520)])
    acute = _glyph(
        "acutecomb",
        "\u0301",
        name="acutecomb",
        adv=0,
        anchors=[
            Anchor(name="_top", x=100, y=520),
            Anchor(name="top", x=100, y=680),
        ],
    )
    user_mark = (
        "markClass acutecomb <anchor 100 520> @USER_TOP;\n"
        "feature mark {\n"
        "  pos base a <anchor 260 540> mark @USER_TOP;\n"
        "} mark;\n"
    )
    fam = Family(
        name="B9Test",
        glyphs=[Glyph(id="space", char=" ", name="space", advance=250), a, acute],
        features_fea=user_mark,
    )
    names = fc_font._export_glyph_names(fam)
    fea = fc_font._compose_fea(fam, names, fam.glyphs)
    # Only the user's `feature mark` block appears (no duplicate auto `feature mark`)
    assert fea.count("feature mark {") == 1
    # Non-colliding `feature mkmk` is still generated automatically!
    assert fea.count("feature mkmk {") == 1
    raw = fc_font.font_bytes(fam, "otf")
    assert validate.validate_bytes(raw, family=fam, run_external=False)["ok"]


# --- B10: binary import emits accurate table-specific warnings ---


def test_b10_binary_import_reports_dropped_tables_accurately(tmp_path: Path) -> None:
    a = _glyph("a", "a", adv=500, anchors=[Anchor(name="top", x=250, y=520)])
    acute = _glyph(
        "acutecomb",
        "\u0301",
        name="acutecomb",
        adv=0,
        anchors=[Anchor(name="_top", x=100, y=520)],
    )
    fam = Family(
        name="B10Source",
        glyphs=[*_base_glyphs(), a, acute],
        ligatures={"f/i": "f_i"},
        kerning={"T/o": -60},
        features_fea="feature ss01 { sub i by i.alt; } ss01;\n",
    )
    otf_path = tmp_path / "source.otf"
    otf_path.write_bytes(fc_font.font_bytes(fam, "otf"))
    info = compiled.load(otf_path, inspect=True)
    joined = " ".join(info["warnings"])
    assert "GSUB" in joined
    assert "liga" in joined
    assert "ss01" in joined
    assert "mark" in joined
    assert "GDEF" in joined


# --- M1: round stroke ends have clean straight sides and zero tangent kinks ---


def test_m1_round_stroke_caps_clean_with_zero_bumps_or_kinks() -> None:
    cases: list[tuple[list[Point], int, int | None]] = [
        ([Point(x=200, y=50), Point(x=200, y=650)], 70, None),
        ([Point(x=200, y=50), Point(x=200, y=650)], 100, None),
        ([Point(x=80, y=350), Point(x=520, y=350)], 70, None),
        ([Point(x=100, y=50), Point(x=400, y=650)], 70, None),
        ([Point(x=200, y=50), Point(x=200, y=650)], 80, 64),
    ]
    for pts, w, contrast_width in cases:
        st = Stroke(
            glyph="I",
            points=pts,
            width=w,
            contrast_width=contrast_width,
            cap="round",
            join="round",
        )
        cs = strokes.expand(st, simplify=True, tolerance=0.8)
        assert len(cs) == 1
        fam = Family(
            name="M1", glyphs=[Glyph(id="I", char="I", advance=600, contours=cs)]
        )
        rep = critique.critique(fam)
        assert rep["counts"].get("tangent_kink", 0) == 0, rep["top_issues"]
    # Plain vertical round-capped stem should be an exact 6-node capsule (no 1u side bumps)
    vert = strokes.expand(
        Stroke(
            glyph="I",
            points=[Point(x=200, y=50), Point(x=200, y=650)],
            width=70,
            cap="round",
            join="round",
        ),
        simplify=True,
        tolerance=0.8,
    )
    assert len(vert[0].points) == 6
    xs = sorted({p.x for p in vert[0].points})
    assert xs == [165, 200, 235]


# --- M2: U+00A0 (no-break space) mapped automatically when space exists ---


def test_m2_nbsp_mapped_automatically_to_space() -> None:
    fam = Family(name="M2Test", glyphs=[_glyph("H", "H", adv=600, h=700)])
    for fmt in ("otf", "ttf"):
        raw = fc_font.font_bytes(fam, fmt)
        with TTFont(BytesIO(raw)) as tt:
            cmap = tt.getBestCmap() or {}
            assert cmap[0x0020] == "space"
            assert cmap[0x00A0] == "space"
            assert tt["hmtx"]["space"][0] > 0

    # Explicit nbspace glyph with custom width is preserved
    fam_custom = Family(
        name="M2Custom",
        glyphs=[
            Glyph(id="space", char=" ", name="space", advance=260),
            Glyph(
                id="nbspace", char="", unicodes=[0x00A0], name="nbspace", advance=310
            ),
            _glyph("H", "H", adv=600, h=700),
        ],
    )
    with TTFont(BytesIO(fc_font.font_bytes(fam_custom, "ttf"))) as tt:
        cmap = tt.getBestCmap() or {}
        assert cmap[0x0020] == "space"
        assert cmap[0x00A0] == "nbspace"
        assert tt["hmtx"]["nbspace"][0] == 310


# --- M3 + M4: exported file mode 0644 and byte-reproducible exports ---


def test_m3_m4_export_permissions_and_byte_reproducibility(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("SOURCE_DATE_EPOCH", raising=False)
    res_proj = server.manage_project(action="create", name="ReproFace")
    pid = res_proj["project_id"]
    server.run_glyph_script(
        project_id=pid,
        expected_revision=0,
        label="Draw H and Bold master",
        script=(
            "g = font.glyph('H'); g.advance = 600\n"
            "g.rect(60, 0, 80, 700); g.rect(460, 0, 80, 700); g.rect(60, 320, 480, 70)\n"
            "m = font.master('Bold', weight=700)\n"
            "mg = m.glyph('H'); mg.clear(); mg.advance = 640\n"
            "mg.rect(50, 0, 110, 700); mg.rect(480, 0, 110, 700); mg.rect(50, 310, 540, 90)\n"
        ),
    )

    for fmt in ("otf", "ttf", "woff2", "variable_ttf", "static_family", "ufo"):
        first = server.export_font(project_id=pid, format=fmt)
        out_path = Path(first["path"])
        mode = stat.S_IMODE(out_path.stat().st_mode)
        assert mode == 0o644, f"{fmt} had mode {oct(mode)}"
        bytes_a = out_path.read_bytes()

        second = server.export_font(project_id=pid, format=fmt)
        bytes_b = Path(second["path"]).read_bytes()
        if fmt != "ufo":
            assert bytes_a == bytes_b, f"{fmt} was not byte-identical across re-exports"

    # SOURCE_DATE_EPOCH overrides head.created / head.modified deterministically
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "1700000000")
    fam = Family(name="EpochFace", glyphs=_base_glyphs())
    b1 = fc_font.font_bytes(fam, "ttf")
    b2 = fc_font.font_bytes(fam, "ttf")
    assert b1 == b2
    with TTFont(BytesIO(b1)) as tt:
        head_tbl: Any = tt["head"]
        expected_mac = opentype.unix_to_mac_timestamp(1700000000)
        assert head_tbl.created == expected_mac
        assert head_tbl.modified == expected_mac
