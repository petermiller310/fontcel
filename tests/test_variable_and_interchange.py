"""Multi-axis variable font (TTF gvar & CFF2), Designspace 5, UFO 3, binary, and foreign format tests."""

from __future__ import annotations

import json
from io import BytesIO
from pathlib import Path
from typing import Any
from zipfile import ZipFile

import uharfbuzz as hb
from fontTools.ttLib import TTCollection, TTFont

from fontcel import compiled, designspace, foreign, masters, sources, store, ufo
from fontcel.font import font_bytes
from fontcel.model import (
    Anchor,
    Axis,
    AxisLabel,
    ColorLayer,
    Component,
    Contour,
    FaceInfo,
    Family,
    Glyph,
    GlyphLayer,
    Guideline,
    KernGroup,
    Master,
    NamedInstance,
    Point,
    SourceDrawing,
    VariationRule,
    VerticalMetrics,
)
from fontcel.validate import validate_bytes


def _rect(x0: float, y0: float, x1: float, y1: float) -> Contour:
    return Contour(
        points=[
            Point(x=x0, y=y0),
            Point(x=x0, y=y1),
            Point(x=x1, y=y1),
            Point(x=x1, y=y0),
        ]
    )


def _curved_o(x0: float, y0: float, x1: float, y1: float) -> Contour:
    mx = (x0 + x1) / 2
    my = (y0 + y1) / 2
    rx = (x1 - x0) / 2
    ry = (y1 - y0) / 2
    k = 0.5522
    return Contour(
        points=[
            Point(
                x=mx,
                y=y0,
                smooth=True,
                incoming=(mx + rx * k, y0),
                outgoing=(mx - rx * k, y0),
            ),
            Point(
                x=x0,
                y=my,
                smooth=True,
                incoming=(x0, my - ry * k),
                outgoing=(x0, my + ry * k),
            ),
            Point(
                x=mx,
                y=y1,
                smooth=True,
                incoming=(mx - rx * k, y1),
                outgoing=(mx + rx * k, y1),
            ),
            Point(
                x=x1,
                y=my,
                smooth=True,
                incoming=(x1, my + ry * k),
                outgoing=(x1, my - ry * k),
            ),
        ]
    )


def _two_axis_family() -> Family:
    """Build a 2-axis (wght + wdth) family with avar, STAT labels, rvrn, sparse master, and variable kerning."""
    g_space = Glyph(id="space", char=" ", advance=260)
    g_H = Glyph(id="H", char="H", advance=640, contours=[_rect(60, 0, 580, 720)])
    g_O = Glyph(id="O", char="O", advance=660, contours=[_curved_o(60, 0, 600, 720)])
    g_A = Glyph(id="A", char="A", advance=640, contours=[_rect(50, 0, 590, 720)])
    g_V = Glyph(id="V", char="V", advance=640, contours=[_rect(50, 0, 590, 720)])
    g_dollar = Glyph(
        id="dollar", char="$", advance=600, contours=[_rect(100, -40, 500, 760)]
    )
    g_dollar_heavy = Glyph(
        id="dollar_heavy",
        name="dollar.heavy",
        advance=620,
        contours=[_rect(80, 0, 540, 720)],
    )
    base_glyphs = [g_space, g_H, g_O, g_A, g_V, g_dollar, g_dollar_heavy]

    def _scaled_drawings(sx: float, bold_dx: float) -> dict[str, SourceDrawing]:
        out: dict[str, SourceDrawing] = {}
        for g in base_glyphs:
            d = sources.capture(g)
            d.advance = round(g.advance * sx + bold_dx)
            for c in d.contours:
                for p in c.points:
                    p.x = round(p.x * sx + (bold_dx if p.x > 300 else 0))
                    if p.incoming:
                        p.incoming = (
                            round(
                                p.incoming[0] * sx
                                + (bold_dx if p.incoming[0] > 300 else 0)
                            ),
                            p.incoming[1],
                        )
                    if p.outgoing:
                        p.outgoing = (
                            round(
                                p.outgoing[0] * sx
                                + (bold_dx if p.outgoing[0] > 300 else 0)
                            ),
                            p.outgoing[1],
                        )
            out[g.id] = d
        return out

    # Bold master at wght=700, wdth=100 (with different kerning & vertical metrics)
    m_bold = Master(
        id="bold",
        name="Bold",
        weight=700,
        location={"wght": 700.0, "wdth": 100.0},
        drawings=_scaled_drawings(1.0, 90),
        vertical=VerticalMetrics(
            ascender=820, descender=-210, cap_height=730, x_height=535
        ),
        kerning={"A/V": -95},
    )
    # Condensed master at wght=400, wdth=75
    m_cond = Master(
        id="cond",
        name="Condensed",
        weight=400,
        location={"wght": 400.0, "wdth": 75.0},
        drawings=_scaled_drawings(0.78, 0),
        kerning={"A/V": -35},
    )
    # Bold Condensed corner at wght=700, wdth=75
    m_bold_cond = Master(
        id="bold_cond",
        name="Bold Condensed",
        weight=700,
        location={"wght": 700.0, "wdth": 75.0},
        drawings=_scaled_drawings(0.78, 70),
        kerning={"A/V": -65},
    )
    # Sparse intermediate master overriding only 'O' at wght=550, wdth=100
    sparse_o = sources.capture(g_O)
    sparse_o.advance = 710
    m_sparse = Master(
        id="medium_o",
        name="Medium O",
        weight=550,
        location={"wght": 550.0, "wdth": 100.0},
        sparse=True,
        drawings={"O": sparse_o},
    )

    return Family(
        name="VarSans",
        units_per_em=1000,
        vertical=VerticalMetrics(
            ascender=800, descender=-200, cap_height=720, x_height=520
        ),
        glyphs=base_glyphs,
        axes=[
            Axis(
                tag="wght",
                name="Weight",
                minimum=400,
                default=400,
                maximum=700,
                map=[(400, 0), (550, 40), (700, 100)],
                labels=[
                    AxisLabel(
                        name="Regular", value=400, linked_value=700, elidable=True
                    ),
                    AxisLabel(name="Bold", value=700),
                ],
            ),
            Axis(
                tag="wdth",
                name="Width",
                minimum=75,
                default=100,
                maximum=100,
                labels=[
                    AxisLabel(name="Condensed", value=75),
                    AxisLabel(name="Normal", value=100, elidable=True),
                ],
            ),
        ],
        masters=[m_bold, m_cond, m_bold_cond, m_sparse],
        instances=[
            NamedInstance(
                name="Regular", style="Regular", location={"wght": 400, "wdth": 100}
            ),
            NamedInstance(
                name="Medium", style="Medium", location={"wght": 550, "wdth": 100}
            ),
            NamedInstance(
                name="Bold", style="Bold", location={"wght": 700, "wdth": 100}
            ),
            NamedInstance(
                name="Condensed", style="Condensed", location={"wght": 400, "wdth": 75}
            ),
        ],
        variation_rules=[
            VariationRule(
                name="heavy_dollar",
                condition_sets=[{"wght": (600.0, 700.0)}],
                substitutions={"dollar": "dollar_heavy"},
            )
        ],
        kerning={"A/V": -50},
    )


def test_variable_ttf_cff2_and_woff2_two_axis_with_avar_stat_rvrn_mvar_gpos() -> None:
    fam = _two_axis_family()
    assert masters.compatibility(fam) == []

    # 1. Variable TrueType (glyf + gvar + HVAR + MVAR + avar + STAT + GPOS + GSUB rvrn)
    vf_ttf = designspace.compile_variable(fam, outline_format="ttf")
    qa_ttf = validate_bytes(vf_ttf, family=fam, run_external=False)
    assert qa_ttf["ok"], f"Variable TTF failed QA: {qa_ttf}"

    with TTFont(BytesIO(vf_ttf)) as tt:
        for req in ("fvar", "gvar", "HVAR", "MVAR", "avar", "STAT", "GPOS", "GSUB"):
            assert req in tt, f"Missing {req} in Variable TTF"
        fvar: Any = tt["fvar"]
        assert [a.axisTag for a in fvar.axes] == ["wght", "wdth"]
        assert len(fvar.instances) == 4

    # Verify HarfBuzz shaping responds continuously across both axes AND triggers rvrn!
    hb_face = hb.Face(vf_ttf)
    hb_font = hb.Font(hb_face)

    def _shape_at(text: str, loc: dict[str, float]) -> tuple[list[int], list[int]]:
        hb_font.set_variations(loc)
        buf = hb.Buffer()
        buf.add_str(text)
        buf.guess_segment_properties()
        hb.shape(hb_font, buf)
        return (
            [i.codepoint for i in (buf.glyph_infos or [])],
            [p.x_advance for p in (buf.glyph_positions or [])],
        )

    gids_reg, adv_reg = _shape_at("HO$", {"wght": 400, "wdth": 100})
    gids_bold, adv_bold = _shape_at("HO$", {"wght": 700, "wdth": 100})
    _, adv_cond = _shape_at("HO$", {"wght": 400, "wdth": 75})
    assert adv_bold[0] > adv_reg[0]
    assert adv_cond[0] < adv_reg[0]
    # rvrn FeatureVariation substitutes '$' -> 'dollar.heavy' at wght=700!
    assert gids_bold[2] != gids_reg[2]

    # Variable kerning delta on AV at Bold vs Regular!
    _, av_reg = _shape_at("AV", {"wght": 400, "wdth": 100})
    _, av_bold = _shape_at("AV", {"wght": 700, "wdth": 100})
    assert av_bold[0] - adv_bold[0] != av_reg[0] - adv_reg[0]

    # 2. Variable CFF2
    vf_cff2 = designspace.compile_variable(fam, outline_format="cff2")
    qa_cff2 = validate_bytes(vf_cff2, family=fam, run_external=False)
    assert qa_cff2["ok"], f"Variable CFF2 failed QA: {qa_cff2}"
    with TTFont(BytesIO(vf_cff2)) as tt:
        assert "CFF2" in tt
        assert "STAT" in tt
        assert "fvar" in tt

    # 3. Variable WOFF2
    vf_woff2 = designspace.compile_variable(
        fam, outline_format="ttf", web_flavor="woff2"
    )
    assert vf_woff2[:4] == b"wOF2"
    assert validate_bytes(vf_woff2, family=fam, run_external=False)["ok"]

    # 4. Static family batch ZIP
    zip_bytes = designspace.export_static_family_bytes(fam)
    with ZipFile(BytesIO(zip_bytes)) as zf:
        names = set(zf.namelist())
        assert "otf/VarSans-Medium.otf" in names
        assert "ttf/VarSans-Bold.ttf" in names
        assert "woff2/VarSans-Condensed.woff2" in names
        assert validate_bytes(zf.read("ttf/VarSans-Medium.ttf"), run_external=False)[
            "ok"
        ]


def test_fix_compatibility_and_kink_detection() -> None:
    fam = _two_axis_family()
    # Corrupt Bold master's H contour: reverse point order and rotate start point
    h_bold = fam.masters[0].drawings["H"]
    h_bold.contours[0].points = list(reversed(h_bold.contours[0].points))
    h_bold.contours[0].points = (
        h_bold.contours[0].points[2:] + h_bold.contours[0].points[:2]
    )
    h_bold.contours[0].id = "wrong_id"
    assert masters.compatibility(fam)

    repaired = masters.fix_compatibility(fam, glyph="H")
    assert "H" in repaired["fixed_glyphs"]
    assert masters.compatibility(fam) == []

    # Introduce a real interpolation kink on O's smooth top point (rotated + unequal handle ratio in Bold)
    o_bold = fam.masters[0].drawings["O"].contours[0].points[2]
    o_bold.incoming = (o_bold.x - 180, o_bold.y - 90)
    o_bold.outgoing = (o_bold.x + 60, o_bold.y + 30)
    kinks = masters.interpolation_kinks(fam)
    assert any(k["glyph"] == "O" for k in kinks)


def test_ufo3_faithful_roundtrip_dir_and_zip(tmp_path: Path) -> None:
    q_contour = _rect(80, 0, 520, 600)
    q_contour.curve_type = "quadratic"
    q_contour.points[1].offcurves = [(40, 300)]
    open_stroke = Contour(
        points=[Point(x=100, y=100), Point(x=400, y=500)],
        open=True,
    )
    fam = Family(
        name="UfoPro",
        units_per_em=2048,
        face_info=FaceInfo(
            style="Regular",
            version="2.045",
            vendor_id="FCLU",
            fs_type=8,
            designer="Type Designer",
            trademark="UfoPro TM",
            underline_position=-150,
            underline_thickness=100,
            blue_values=[-20, 0, 720, 740],
            stem_snap_h=[80, 90],
        ),
        vertical=VerticalMetrics(
            ascender=1600, descender=-448, cap_height=1440, x_height=1040
        ),
        glyphs=[
            Glyph(id="space", char=" ", unicodes=[0x0020, 0x00A0], advance=500),
            Glyph(
                id="H",
                char="H",
                advance=1200,
                contours=[_rect(100, 0, 1100, 1440)],
                anchors=[Anchor(name="top", x=600, y=1440)],
                guidelines=[
                    Guideline(name="stem", x=250, y=0, angle=90, color="#FF0000")
                ],
                note="Reference H",
                mark_color="#3B82F6",
                vertical_advance=2048,
                vertical_origin=1650,
                layers=[
                    GlyphLayer(
                        name="background",
                        contours=[_rect(120, 20, 1080, 1420)],
                    )
                ],
                lib={"com.foundry.custom": {"checked": True}},
            ),
            Glyph(
                id="H_scaled",
                name="H.sc",
                advance=960,
                components=[
                    Component(source="H", x=20, y=0, xx=0.8, xy=0.05, yx=-0.05, yy=0.75)
                ],
            ),
            Glyph(id="Q", char="Q", advance=1100, contours=[q_contour]),
            Glyph(
                id="sketch",
                name="_sketch",
                advance=800,
                contours=[open_stroke],
                export=False,
            ),
        ],
        guidelines=[Guideline(name="overshoot", x=0, y=1460, angle=0)],
        groups={"public.cap": ["H"]},
        features_fea="feature smcp {\n  sub H by H.sc;\n} smcp;",
        languagesystems=[("DFLT", "dflt"), ("latn", "dflt")],
        lib={"com.foundry.version": 42},
    )

    ufo_dir = tmp_path / "UfoPro.ufo"
    ufo.make_font(fam).save(ufo_dir)
    reloaded = ufo.decode(ufo_dir)

    assert reloaded.units_per_em == 2048
    assert reloaded.face_info.vendor_id == "FCLU"
    assert reloaded.face_info.fs_type == 8
    assert reloaded.face_info.blue_values == [-20, 0, 720, 740]
    assert reloaded.face_info.stem_snap_h == [80, 90]
    assert reloaded.lib.get("com.foundry.version") == 42
    assert len(reloaded.guidelines) == 1
    assert "public.cap" in reloaded.groups
    assert "feature smcp" in reloaded.features_fea

    g_space = next(g for g in reloaded.glyphs if g.id == "space")
    assert g_space.unicodes == [0x0020, 0x00A0]

    g_H = next(g for g in reloaded.glyphs if g.id == "H")
    assert g_H.note == "Reference H"
    assert g_H.mark_color == "#3B82F6"
    assert g_H.vertical_advance == 2048
    assert g_H.vertical_origin == 1650
    assert g_H.lib.get("com.foundry.custom") == {"checked": True}
    assert any(layer.name == "background" for layer in g_H.layers)
    assert len(g_H.guidelines) == 1

    g_sc = next(g for g in reloaded.glyphs if g.id == "H_scaled")
    assert abs(g_sc.components[0].xx - 0.8) < 1e-4
    assert abs(g_sc.components[0].yy - 0.75) < 1e-4

    g_Q = next(g for g in reloaded.glyphs if g.id == "Q")
    assert g_Q.contours[0].curve_type == "quadratic"

    g_sk = next(g for g in reloaded.glyphs if g.id == "sketch")
    assert g_sk.export is False
    assert g_sk.contours[0].open is True


def test_designspace5_multi_axis_roundtrip(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setenv("FONTCEL_HOME", str(tmp_path / "home"))
    fam = _two_axis_family()
    reg = ufo.register(fam)
    exported = designspace.export(reg["project_id"], format="designspace")
    imported = designspace.import_bundle(exported["path"])
    loaded = store.read_document(imported["project_id"]).family
    assert [a.tag for a in loaded.axes] == ["wght", "wdth"]
    assert loaded.axes[0].map == [(400.0, 0.0), (550.0, 40.0), (700.0, 100.0)]
    assert len(loaded.masters) == 4
    assert any(m.sparse for m in loaded.masters)
    assert len(loaded.instances) == 4
    assert len(loaded.variation_rules) == 1


def test_compiled_import_upm_composites_woff_woff2_and_ttc(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("FONTCEL_HOME", str(tmp_path / "home"))
    fam = Family(
        name="BinTest",
        units_per_em=2048,
        color_palettes=[["#111827", "#E11D48"]],
        vertical=VerticalMetrics(
            ascender=1600, descender=-448, cap_height=1440, x_height=1040
        ),
        glyphs=[
            Glyph(id="space", char=" ", unicodes=[0x0020, 0x00A0], advance=512),
            Glyph(id="H", char="H", advance=1300, contours=[_rect(120, 0, 1180, 1440)]),
            Glyph(
                id="H_comp",
                char="\u041d",
                advance=1300,
                components=[Component(source="H", x=0, y=0)],
            ),
            Glyph(
                id="A",
                char="A",
                advance=1300,
                contours=[_rect(120, 0, 1180, 1440)],
                color_layers=[ColorLayer(glyph="H", palette_index=1)],
            ),
        ],
    )
    ttf_bytes = font_bytes(fam, "ttf")
    woff_bytes = font_bytes(fam, "woff")
    woff2_bytes = font_bytes(fam, "woff2")

    ttf_path = tmp_path / "BinTest.ttf"
    woff_path = tmp_path / "BinTest.woff"
    woff2_path = tmp_path / "BinTest.woff2"
    ttf_path.write_bytes(ttf_bytes)
    woff_path.write_bytes(woff_bytes)
    woff2_path.write_bytes(woff2_bytes)

    for p in (ttf_path, woff_path, woff2_path):
        res = compiled.load(p)
        loaded = store.read_document(res["project_id"]).family
        assert loaded.units_per_em == 2048
        sp = next(g for g in loaded.glyphs if g.char == " ")
        assert 0x00A0 in sp.unicodes
        h_comp = next(g for g in loaded.glyphs if g.char == "\u041d")
        assert len(h_comp.components) == 1
        assert loaded.color_palettes

    # Build a 2-face TrueType Collection (.ttc) and import face_index=1
    fam2 = fam.model_copy(update={"name": "SecondFace"})
    ttc = TTCollection()
    ttc.fonts = [
        TTFont(BytesIO(ttf_bytes)),
        TTFont(BytesIO(font_bytes(fam2, "ttf"))),
    ]
    ttc_path = tmp_path / "pair.ttc"
    ttc.save(ttc_path)
    inspected = compiled.load(ttc_path, inspect=True)
    assert len(inspected["faces"]) == 2
    imp_second = compiled.load(ttc_path, face_index=1)
    assert imp_second["name"] == "SecondFace"


def test_foreign_formats_glyphs_babelfont_and_fontra(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("FONTCEL_HOME", str(tmp_path / "home"))
    fam = _two_axis_family()
    fam.kern_groups = [KernGroup(name="A_grp", side="left", members=["A"])]
    fam.features_fea = "feature ss01 {\n  sub dollar by dollar.heavy;\n} ss01;"

    # 1. .glyphs round-trip
    glyphs_path = tmp_path / "VarSans.glyphs"
    glyphs_path.write_text(foreign.encode_glyphs(fam), encoding="utf-8")
    g_fam, _ = foreign.decode_glyphs(glyphs_path)
    assert g_fam.name == "VarSans"
    assert [a.tag for a in g_fam.axes] == ["wght", "wdth"]
    assert len(g_fam.masters) == 4
    assert "ss01" in g_fam.features_fea

    # 2. .babelfont round-trip
    bf_path = tmp_path / "VarSans.babelfont"
    bf_path.write_text(foreign.encode_babelfont(fam), encoding="utf-8")
    bf_fam, _ = foreign.decode_babelfont(bf_path)
    assert bf_fam.name == "VarSans"
    assert len(bf_fam.masters) == 4
    assert len(bf_fam.instances) == 4

    # 3. .fontra package import
    fontra_dir = tmp_path / "Demo.fontra"
    (fontra_dir / "glyphs").mkdir(parents=True)
    (fontra_dir / "font-data.json").write_text(
        json.dumps(
            {
                "unitsPerEm": 1000,
                "axes": {
                    "axes": [
                        {
                            "tag": "wght",
                            "name": "Weight",
                            "minValue": 400,
                            "defaultValue": 400,
                            "maxValue": 700,
                        }
                    ]
                },
                "glyphMap": {"H": [72]},
            }
        ),
        encoding="utf-8",
    )
    (fontra_dir / "glyphs" / "H.json").write_text(
        json.dumps(
            {
                "name": "H",
                "layers": {
                    "default": {
                        "glyph": {
                            "xAdvance": 640,
                            "path": {
                                "coordinates": [60, 0, 60, 720, 580, 720, 580, 0],
                                "pointTypes": [0, 0, 0, 0],
                                "contourInfo": [{"endPoint": 3, "isClosed": True}],
                            },
                        }
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    fr_res = foreign.load(fontra_dir)
    assert fr_res["glyph_count"] == 1
