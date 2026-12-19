"""Production static compiler, OpenType layout, webfont, color, vertical, and QA tests."""

from __future__ import annotations

import os
import subprocess
import sys
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from fontTools.ttLib import TTFont, woff2

from fontcel import compiled
from fontcel.catalog import build_accents, generate_repertoire
from fontcel.edits import apply
from fontcel.font import ShapingFont, font_bytes
from fontcel.model import (
    Anchor,
    ColorLayer,
    ColorStop,
    Component,
    Contour,
    FaceInfo,
    Family,
    Glyph,
    KernGroup,
    Point,
    SlantFamily,
    VerticalMetrics,
)
from fontcel.opentype import (
    available_external_tools,
    decode_web_font,
    encode_web_font,
    ensure_woff2_brotli,
)
from fontcel.validate import validate_bytes, validate_family


def _rect(x0: int, y0: int, x1: int, y1: int) -> Contour:
    return Contour(
        points=[
            Point(x=x0, y=y0),
            Point(x=x0, y=y1),
            Point(x=x1, y=y1),
            Point(x=x1, y=y0),
        ]
    )


def _box_glyph(
    gid: str,
    char: str = "",
    *,
    name: str | None = None,
    advance: int = 600,
    x0: int = 60,
    y0: int = 0,
    x1: int = 540,
    y1: int = 700,
    anchors: list[Anchor] | None = None,
    unicodes: list[int] | None = None,
    export: bool = True,
    vertical_advance: int | None = None,
    vertical_origin: int | None = None,
) -> Glyph:
    return Glyph(
        id=gid,
        char=char,
        unicodes=unicodes or [],
        name=name,
        advance=advance,
        contours=[_rect(x0, y0, x1, y1)],
        anchors=anchors or [],
        export=export,
        vertical_advance=vertical_advance,
        vertical_origin=vertical_origin,
    )


def _glyph(fam: Family, gid: str) -> Glyph:
    return next(g for g in fam.glyphs if g.id == gid)


def _base_family(**kwargs: Any) -> Family:
    glyphs = [
        Glyph(id="space", char=" ", advance=260),
        _box_glyph("H", "H", advance=660, x0=70, y0=0, x1=590, y1=720),
        _box_glyph(
            "A",
            "A",
            advance=640,
            x0=50,
            y0=0,
            x1=590,
            y1=720,
            anchors=[Anchor(name="top", x=320, y=720)],
        ),
        _box_glyph("V", "V", advance=640, x0=50, y0=0, x1=590, y1=720),
        _box_glyph("n", "n", advance=560, x0=60, y0=0, x1=500, y1=520),
        _box_glyph("o", "o", advance=560, x0=60, y0=-10, x1=500, y1=530),
        _box_glyph("p", "p", advance=560, x0=60, y0=-200, x1=500, y1=520),
        _box_glyph(
            "i",
            "i",
            advance=260,
            x0=80,
            y0=0,
            x1=180,
            y1=680,
            anchors=[Anchor(name="top", x=130, y=520)],
        ),
        _box_glyph(
            "dotlessi",
            "\u0131",
            advance=260,
            x0=80,
            y0=0,
            x1=180,
            y1=520,
            anchors=[Anchor(name="top", x=130, y=520)],
        ),
        _box_glyph("f", "f", advance=360, x0=50, y0=0, x1=320, y1=740),
        _box_glyph(
            "e",
            "e",
            advance=540,
            x0=60,
            y0=-10,
            x1=480,
            y1=530,
            anchors=[Anchor(name="top", x=270, y=530)],
        ),
    ]
    return Family(
        name="ProdSans",
        vertical=VerticalMetrics(
            ascender=800, descender=-200, cap_height=720, x_height=520
        ),
        glyphs=glyphs,
        **kwargs,
    )


def test_static_otf_ttf_woff_woff2_tables_and_qa() -> None:
    fam = _base_family(
        units_per_em=2048,
        face_info=FaceInfo(
            style="SemiBold Italic",
            weight_class=600,
            width_class=3,
            italic_angle=-11.5,
            vendor_id="FCL1",
            fs_type=0,
            designer="Ada Lovelace",
            manufacturer="Fontcel Foundry",
            copyright="Copyright 2026 Fontcel",
            license_text="OFL-1.1",
            trademark="ProdSans TM",
            manufacturer_url="https://fontcel.example",
            designer_url="https://ada.example",
            line_gap=180,
            underline_position=-140,
            underline_thickness=95,
            emit_legacy_kern=True,
        ),
        kerning={"A/V": -65},
    )
    for fmt in ("otf", "ttf", "woff", "woff2"):
        raw = font_bytes(fam, fmt)
        report = validate_bytes(raw, family=fam, run_external=True)
        assert report["ok"], f"{fmt} failed QA: {report}"
        assert report["summary"]["fail"] == 0

        sfnt = decode_web_font(raw) if fmt in ("woff", "woff2") else raw
        with TTFont(BytesIO(sfnt)) as tt:
            head: Any = tt["head"]
            os2: Any = tt["OS/2"]
            hhea: Any = tt["hhea"]
            post: Any = tt["post"]
            name: Any = tt["name"]

            assert head.unitsPerEm == 2048
            assert os2.version >= 4
            assert os2.usWeightClass == 600
            assert os2.usWidthClass == 3
            assert os2.achVendID == "FCL1"
            assert os2.fsType == 0
            assert os2.ulUnicodeRange1 != 0
            assert os2.ulCodePageRange1 != 0
            assert os2.fsSelection & (1 << 7)  # USE_TYPO_METRICS
            assert hhea.ascent == os2.sTypoAscender
            assert hhea.descent == os2.sTypoDescender
            assert hhea.lineGap == os2.sTypoLineGap == 180
            assert os2.usWinAscent >= head.yMax
            assert os2.usWinDescent >= max(0, -head.yMin)
            assert hhea.caretSlopeRun != 0
            assert post.underlinePosition == -140
            assert post.underlineThickness == 95
            assert "kern" in tt

            win = {
                r.nameID: r.toUnicode()
                for r in name.names
                if r.platformID == 3 and r.platEncID == 1 and r.langID == 0x409
            }
            assert win[2] == "Italic"
            assert win[16] == "ProdSans"
            assert win[17] == "SemiBold Italic"
            assert win[11] == "https://fontcel.example"
            assert win[7] == "ProdSans TM"

            if fmt == "otf":
                cff: Any = tt["CFF "]
                priv = cff.cff.topDictIndex[0].Private
                assert getattr(priv, "BlueValues", None)
            elif fmt == "ttf":
                assert "gasp" in tt


def test_overlap_removal_and_ttf_composite_preservation() -> None:
    fam = _base_family()
    fam.glyphs.append(
        Glyph(
            id="plus",
            char="+",
            advance=600,
            contours=[_rect(250, 100, 350, 600), _rect(80, 300, 520, 400)],
        )
    )
    fam.glyphs.append(
        Glyph(
            id="H_copy",
            char="\u041d",  # Cyrillic En
            advance=660,
            components=[Component(source="H", x=0, y=0)],
        )
    )
    fam.glyphs.append(
        Glyph(
            id="helper_part",
            name="_part.stem",
            advance=200,
            contours=[_rect(0, 0, 100, 500)],
            export=False,
        )
    )

    ttf_raw = font_bytes(fam, "ttf")
    with TTFont(BytesIO(ttf_raw)) as tt:
        glyf: Any = tt["glyf"]
        assert "_part.stem" not in tt.getGlyphOrder()
        assert glyf["plus"].numberOfContours == 1
        assert any(glyf[g].isComposite() for g in tt.getGlyphOrder() if g != ".notdef")

    fam_keep = fam.model_copy(
        update={
            "face_info": fam.face_info.model_copy(
                update={"remove_overlap_on_export": False}
            )
        }
    )
    with TTFont(BytesIO(font_bytes(fam_keep, "ttf"))) as tt:
        glyf_keep: Any = tt["glyf"]
        assert glyf_keep["plus"].numberOfContours == 2
        assert glyf_keep["plus"].flags[0] & 0x40


def test_ligatures_longest_first_and_marks_ccmp_mkmk() -> None:
    fam = _base_family()
    fam.glyphs.extend(
        [
            _box_glyph("f_i", name="f_i", advance=560, x0=50, y0=0, x1=510, y1=740),
            _box_glyph("f_f_i", name="f_f_i", advance=860, x0=50, y0=0, x1=810, y1=740),
            _box_glyph(
                "acutecomb",
                "\u0301",
                advance=0,
                x0=-60,
                y0=580,
                x1=60,
                y1=720,
                anchors=[
                    Anchor(name="_top", x=0, y=560),
                    Anchor(name="top", x=0, y=740),
                ],
            ),
            _box_glyph(
                "circumflexcomb",
                "\u0302",
                advance=0,
                x0=-80,
                y0=580,
                x1=80,
                y1=720,
                anchors=[
                    Anchor(name="_top", x=0, y=560),
                    Anchor(name="top", x=0, y=750),
                ],
            ),
        ]
    )
    fam.ligatures = {"f/i": "f_i", "f/f/i": "f_f_i"}

    otf = font_bytes(fam, "otf")
    shaper = ShapingFont(fam, otf)
    # Longest-first ordering: 'ffi' -> f_f_i, not f + f_i!
    shaped_ffi = shaper.shape("ffi")["items"]
    assert [g["glyph"] for g in shaped_ffi] == ["f_f_i"]
    shaped_fi = shaper.shape("fi")["items"]
    assert [g["glyph"] for g in shaped_fi] == ["f_i"]

    # Automatic ccmp: 'i' + combining acute substitutes dotlessi + acutecomb, anchored by mark!
    shaped_i_acute = shaper.shape("i\u0301")["items"]
    assert [g["glyph"] for g in shaped_i_acute] == ["dotlessi", "acutecomb"]
    assert shaped_i_acute[1]["x_offset"] != 0 or shaped_i_acute[1]["y_offset"] != 0

    # Mark-to-mark stacking: e + circumflex + acute shifts second mark higher than first!
    shaped_stack = shaper.shape("e\u0302\u0301")["items"]
    assert len(shaped_stack) == 3
    assert shaped_stack[2]["y_offset"] > shaped_stack[1]["y_offset"]

    with TTFont(BytesIO(otf)) as tt:
        assert "GDEF" in tt


def test_class_and_exception_kerning_in_harfbuzz() -> None:
    fam = _base_family(
        kern_groups=[
            KernGroup(name="round", side="right", members=["o", "e"]),
        ],
        kerning={
            "V/@round": -50,
            "V/e": -110,  # Exception overrides class rule!
        },
    )
    shaper = ShapingFont(fam, font_bytes(fam, "otf"))
    vo = shaper.shape("Vo")["items"]
    ve = shaper.shape("Ve")["items"]
    assert vo[0]["advance"] == 640 - 50
    assert ve[0]["advance"] == 640 - 110


def test_color_colr_v0_and_v1_plus_cjk_vertical_tables() -> None:
    fam = _base_family(
        color_palettes=[["#111827", "#E11D48", "#2563EB"]],
    )
    fam.glyphs.append(
        _box_glyph("layer_bg", name="A.bg", advance=640, x0=50, y0=0, x1=590, y1=720)
    )
    fam.glyphs.append(
        _box_glyph("layer_fg", name="A.fg", advance=640, x0=150, y0=120, x1=490, y1=600)
    )
    fam.glyphs.append(
        _box_glyph(
            "cjk_one",
            "\u4e00",
            advance=1000,
            x0=100,
            y0=360,
            x1=900,
            y1=440,
            vertical_advance=1000,
            vertical_origin=880,
        )
    )
    _glyph(fam, "A").color_layers = [
        ColorLayer(glyph="layer_bg", palette_index=0),
        ColorLayer(glyph="layer_fg", palette_index=1),
    ]
    with TTFont(BytesIO(font_bytes(fam, "otf"))) as tt:
        assert "CPAL" in tt
        assert "COLR" in tt
        colr0: Any = tt["COLR"]
        assert colr0.version == 0
        assert "vhea" in tt
        assert "vmtx" in tt
        assert "VORG" in tt

    _glyph(fam, "A").color_layers = [
        ColorLayer(
            glyph="layer_bg",
            paint="linear_gradient",
            x0=50,
            y0=0,
            x1=590,
            y1=720,
            stops=[
                ColorStop(offset=0.0, palette_index=1, alpha=1.0),
                ColorStop(offset=1.0, palette_index=2, alpha=0.8),
            ],
        )
    ]
    raw_v1 = font_bytes(fam, "ttf")
    assert validate_bytes(raw_v1, family=fam, run_external=False)["ok"]
    with TTFont(BytesIO(raw_v1)) as tt:
        colr1: Any = tt["COLR"]
        assert colr1.version == 1
        assert "vhea" in tt
        assert "vmtx" in tt


def test_build_accents_dotless_case_and_custom_recipes_plus_repertoire() -> None:
    fam = _base_family()
    fam.glyphs.extend(
        [
            _box_glyph(
                "acutecomb",
                "\u0301",
                advance=0,
                x0=-50,
                y0=580,
                x1=50,
                y1=720,
                anchors=[Anchor(name="_top", x=0, y=560)],
            ),
            _box_glyph(
                "acutecomb_case",
                name="acutecomb.case",
                advance=0,
                x0=-60,
                y0=760,
                x1=60,
                y1=860,
                anchors=[Anchor(name="_top", x=0, y=740)],
            ),
            _box_glyph(
                "slashshortcomb",
                "\u0337",
                advance=0,
                x0=-120,
                y0=280,
                x1=120,
                y1=360,
            ),
            _box_glyph("L", "L", advance=560, x0=60, y0=0, x1=500, y1=720),
        ]
    )
    build_accents(
        fam,
        characters="\u00ed\u00c1",  # í, Á
        recipes=["Lslash=L+slashshortcomb"],
    )
    g_iacute = next(g for g in fam.glyphs if g.char == "\u00ed")
    assert [c.source for c in g_iacute.components] == ["dotlessi", "acutecomb"]
    g_Aacute = next(g for g in fam.glyphs if g.char == "\u00c1")
    assert [c.source for c in g_Aacute.components] == ["A", "acutecomb_case"]
    assert any(g.name == "Lslash" for g in fam.glyphs)

    added = generate_repertoire(fam, preset="greek")
    assert len(added) > 20
    assert any(g.char == "\u03a9" for g in fam.glyphs)


def test_slant_family_and_validate_detects_broken_binary() -> None:
    fam = _base_family()
    apply(fam, SlantFamily(op="slant_family", degrees=11.0, optical_compensation=0.5))
    assert fam.face_info.italic_angle == -11.0
    assert fam.face_info.is_oblique is True
    report = validate_family(fam, fmt="otf", run_external=False)
    assert report["ok"]

    raw = font_bytes(fam, "ttf")
    with TTFont(BytesIO(raw)) as tt:
        os2: Any = tt["OS/2"]
        os2.usWinAscent = 10
        os2.ulUnicodeRange1 = 0
        buf = BytesIO()
        tt.save(buf)
        broken = buf.getvalue()
    bad_report = validate_bytes(broken, run_external=False)
    assert not bad_report["ok"]
    failed_ids = {c["id"] for c in bad_report["checks"] if c["status"] == "fail"}
    assert "vertical_metrics" in failed_ids
    assert "os2_table" in failed_ids


def test_multi_unicode_and_quadratic_contour_compilation() -> None:
    fam = _base_family()
    _glyph(fam, "space").unicodes = [0x0020, 0x00A0]  # space + NBSP
    q_contour = _rect(80, 0, 520, 600)
    q_contour.curve_type = "quadratic"
    fam.glyphs.append(Glyph(id="Qbox", char="Q", advance=600, contours=[q_contour]))
    for fmt in ("otf", "ttf"):
        raw = font_bytes(fam, fmt)
        assert validate_bytes(raw, family=fam, run_external=False)["ok"]
        with TTFont(BytesIO(raw)) as tt:
            cmap = tt.getBestCmap() or {}
            assert cmap[0x0020] == "space"
            assert cmap[0x00A0] == "space"
            assert cmap[ord("Q")] == "Q"


def test_woff2_python_only_roundtrip_without_node(tmp_path: Path) -> None:
    """Verify static, variable (gvar & CFF2), and import WOFF2 round-trips with no Node on PATH."""
    script = """
import os, shutil, sys
from io import BytesIO
from pathlib import Path
from fontTools.ttLib import TTFont, woff2
from fontcel import compiled, designspace, font, opentype, sample, store, validate
from fontcel.model import Axis, Contour, Master, Point, SourceDrawing

assert shutil.which("node") is None
assert woff2.haveBrotli is True
tools = opentype.available_external_tools()
assert tools["python_brotli"] == "installed"
assert "node" not in tools
assert opentype.ensure_woff2_brotli() == "python-brotli"

fam = sample.starter()
# 1. Static TTF -> WOFF2 export + decode + QA + compiled.load round-trip
w2_ttf = font.font_bytes(fam, "woff2")
assert w2_ttf[:4] == b"wOF2"
qa_ttf = validate.validate_bytes(w2_ttf, family=fam, run_external=False)
assert qa_ttf["ok"], qa_ttf
assert qa_ttf["format"] == "woff2"
dec_ttf = opentype.decode_web_font(w2_ttf)
assert dec_ttf[:4] == b"\\x00\\x01\\x00\\x00"
w2_path = Path(sys.argv[1]) / "starter.woff2"
w2_path.write_bytes(w2_ttf)
imported = compiled.load(w2_path)
assert imported["container"] == "woff2"
reloaded = store.read_document(imported["project_id"]).family
assert reloaded.units_per_em == fam.units_per_em
reloaded_by_char = {g.char: g for g in reloaded.glyphs if g.char}
assert {"a", "o", "n"} <= set(reloaded_by_char)
for g in fam.glyphs:
    if g.char in {"a", "o", "n"}:
        assert reloaded_by_char[g.char].advance == g.advance
        assert len(reloaded_by_char[g.char].contours) == len(g.contours)

# 2. Static OTF (CFF) -> WOFF2 wrap & decode
otf_bytes = font.font_bytes(fam, "otf")
w2_otf = opentype.encode_web_font(otf_bytes, "woff2")
assert w2_otf[:4] == b"wOF2"
dec_otf = opentype.decode_web_font(w2_otf)
with TTFont(BytesIO(dec_otf)) as tt:
    assert "CFF " in tt

# 3. Raw SFNT passthrough and WOFF 1.0 still work
assert opentype.decode_web_font(otf_bytes) == otf_bytes
w1 = opentype.encode_web_font(otf_bytes, "woff")
assert w1[:4] == b"wOFF"
assert opentype.decode_web_font(w1)[:4] == b"OTTO"

# 4. Variable TTF (gvar) and Variable OTF (CFF2) -> WOFF2
bold_drawings = {}
for g in fam.glyphs:
    new_contours = []
    for c in g.contours:
        pts = [
            Point(
                id=p.id,
                x=round(p.x * 1.1),
                y=p.y,
                smooth=p.smooth,
                incoming=(round(p.incoming[0] * 1.1), p.incoming[1]) if p.incoming else None,
                outgoing=(round(p.outgoing[0] * 1.1), p.outgoing[1]) if p.outgoing else None,
            )
            for p in c.points
        ]
        new_contours.append(Contour(id=c.id, role=c.role, points=pts))
    bold_drawings[g.id] = SourceDrawing(advance=round(g.advance * 1.1), contours=new_contours)
vf_fam = fam.model_copy(
    update={
        "axes": [Axis(tag="wght", name="Weight", minimum=400, default=400, maximum=700)],
        "masters": [Master(id="bold", name="Bold", weight=700, location={"wght": 700}, drawings=bold_drawings)],
    }
)
for outline_fmt, expected_tbl in (("ttf", "gvar"), ("cff2", "CFF2")):
    vf_w2 = designspace.compile_variable(vf_fam, outline_format=outline_fmt, web_flavor="woff2")
    assert vf_w2[:4] == b"wOF2"
    qa_vf = validate.validate_bytes(vf_w2, family=vf_fam, run_external=False)
    assert qa_vf["ok"], (outline_fmt, qa_vf)
    with TTFont(BytesIO(opentype.decode_web_font(vf_w2))) as tt:
        assert "fvar" in tt and "STAT" in tt and expected_tbl in tt
"""
    env = {
        k: v
        for k, v in os.environ.items()
        if k in ("HOME", "TMPDIR", "TEMP", "TMP", "SYSTEMROOT", "LANG", "LC_ALL")
    }
    env["PATH"] = ""
    env["FONTCEL_HOME"] = str(tmp_path / "fontcel-home")
    res = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert res.returncode == 0, (
        f"Python-only WOFF2 subprocess failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
    )


def test_woff2_error_handling_missing_brotli_and_corrupt_inputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fam = _base_family()
    ttf_bytes = font_bytes(fam, "ttf")
    valid_w2 = encode_web_font(ttf_bytes, "woff2")

    # Unsupported flavor error
    with pytest.raises(ValueError, match="Unsupported webfont flavor"):
        encode_web_font(ttf_bytes, "svg")

    # Corrupt WOFF2 header and corrupt Brotli body bytes fail clearly
    corrupt_header = b"wOF2\x00\x01\x00\x00\x00\x00\x00\x00"
    corrupt_body = valid_w2[:48] + bytes(b ^ 0xFF for b in valid_w2[48:])
    for idx, payload in enumerate((corrupt_header, corrupt_body)):
        rep = validate_bytes(payload, run_external=False)
        assert not rep["ok"]
        assert any(
            c["id"] == "container" and c["status"] == "fail" for c in rep["checks"]
        )
        bad_path = tmp_path / f"corrupt-{idx}.woff2"
        bad_path.write_bytes(payload)
        with pytest.raises(ValueError, match="WOFF2"):
            compiled.load(bad_path)

    # Missing Python Brotli error handling (no Node fallback attempted)
    monkeypatch.setattr(woff2, "haveBrotli", False)
    assert available_external_tools()["python_brotli"] is None
    with pytest.raises(ValueError, match="Python `brotli`"):
        ensure_woff2_brotli()
    with pytest.raises(ValueError, match="Python `brotli`"):
        encode_web_font(ttf_bytes, "woff2")
    with pytest.raises(ValueError, match="Python `brotli`"):
        decode_web_font(valid_w2)
