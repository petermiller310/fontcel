"""Multilingual/complex-script shaping, vector craft, script engine, MCP parity, and scalability tests."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fontcel import critique, edits, proofing, server, spacing, store
from fontcel.font import ShapingFont, compiled_feature_tags, font_bytes
from fontcel.model import (
    Anchor,
    Contour,
    ConvertCurves,
    FaceInfo,
    Family,
    Glyph,
    HarmonizeContour,
    KnifeCut,
    OffsetPath,
    Point,
    ProofFeatures,
    RenameGlyph,
    RoundCorners,
    SetFontInfo,
    SetGlyphInfo,
    SetStartPoint,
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


def _g(
    gid: str,
    char: str = "",
    *,
    name: str | None = None,
    advance: int = 600,
    x0: int = 60,
    y0: int = 0,
    x1: int = 540,
    y1: int = 680,
    anchors: list[Anchor] | None = None,
    vertical_advance: int | None = None,
    vertical_origin: int | None = None,
) -> Glyph:
    return Glyph(
        id=gid,
        char=char,
        name=name,
        advance=advance,
        contours=[_rect(x0, y0, x1, y1)],
        anchors=anchors or [],
        vertical_advance=vertical_advance,
        vertical_origin=vertical_origin,
    )


def test_latin_greek_cyrillic_locl_smcp_onum_calt_shaping() -> None:
    fam = Family(
        name="MultiEuro",
        glyphs=[
            Glyph(id="space", char=" ", advance=260),
            _g("a", "a", advance=520),
            _g("a_sc", name="a.sc", advance=560),
            _g("a_calt", name="a.calt", advance=520),
            _g("zero", "0", advance=600),
            _g("zero_onum", name="zero.onum", advance=580),
            _g("Scedilla", "\u015e", advance=580),
            _g("Scommaaccent", "\u0218", advance=580),
            _g("cyrl_be", "\u0431", advance=540),
            _g("cyrl_be_bgr", name="uni0431.loclBGR", advance=540),
            _g("alpha", "\u03b1", advance=540),
        ],
        languagesystems=[
            ("DFLT", "dflt"),
            ("latn", "dflt"),
            ("latn", "ROM "),
            ("cyrl", "dflt"),
            ("cyrl", "BGR "),
            ("grek", "dflt"),
        ],
        features_fea="""
feature locl {
  script latn;
  language ROM;
  sub Scedilla by uni0218;
  script cyrl;
  language BGR;
  sub uni0431 by uni0431.loclBGR;
} locl;

feature smcp {
  sub a by a.sc;
} smcp;

feature onum {
  sub zero by zero.onum;
} onum;

feature calt {
  sub a a' by a.calt;
} calt;
""",
    )
    otf = font_bytes(fam, "otf")
    assert validate_bytes(otf, family=fam, run_external=False)["ok"]
    shaper = ShapingFont(fam, otf)

    # Small caps & oldstyle figures
    smcp_run = shaper.shape("a0", ProofFeatures(extra={"smcp": True, "onum": True}))
    assert [i["name"] for i in smcp_run["items"]] == ["a.sc", "zero.onum"]

    # Contextual alternates (calt): second 'a' in 'aa' swaps to a.calt
    calt_run = shaper.shape("aa")
    assert [i["name"] for i in calt_run["items"]] == ["a", "a.calt"]

    # Romanian locl: Ş -> Ș
    rom_run = shaper.shape("\u015e", language="ro")
    assert rom_run["items"][0]["name"] == "uni0218"

    # Bulgarian Cyrillic locl: б -> uni0431.loclBGR
    bgr_run = shaper.shape("\u0431", language="bg")
    assert bgr_run["items"][0]["name"] == "uni0431.loclBGR"


def test_arabic_rtl_shaping_init_medi_fina_curs_mark_and_rtl_kerning() -> None:
    fam = Family(
        name="NaskhPro",
        glyphs=[
            Glyph(id="space", char=" ", advance=260),
            _g(
                "beh",
                "\u0628",
                advance=620,
                anchors=[Anchor(name="top", x=310, y=560)],
            ),
            _g(
                "beh_init",
                name="uni0628.init",
                advance=440,
                anchors=[
                    Anchor(name="top", x=220, y=560),
                    Anchor(name="exit", x=0, y=120),
                ],
            ),
            _g(
                "beh_medi",
                name="uni0628.medi",
                advance=380,
                anchors=[
                    Anchor(name="top", x=190, y=560),
                    Anchor(name="entry", x=380, y=120),
                    Anchor(name="exit", x=0, y=120),
                ],
            ),
            _g(
                "beh_fina",
                name="uni0628.fina",
                advance=600,
                anchors=[
                    Anchor(name="top", x=300, y=560),
                    Anchor(name="entry", x=600, y=120),
                ],
            ),
            _g("dal", "\u062f", advance=460),
            _g("alef", "\u0627", advance=320),
            _g(
                "fatha",
                "\u064e",
                advance=0,
                x0=-50,
                y0=620,
                x1=50,
                y1=700,
                anchors=[Anchor(name="_top", x=0, y=580)],
            ),
        ],
        kerning={"dal/alef": -45},
        languagesystems=[("DFLT", "dflt"), ("arab", "dflt")],
        features_fea="""
feature init { sub uni0628 by uni0628.init; } init;
feature medi { sub uni0628 by uni0628.medi; } medi;
feature fina { sub uni0628 by uni0628.fina; } fina;
""",
    )
    otf = font_bytes(fam, "otf")
    assert validate_bytes(otf, family=fam, run_external=False)["ok"]
    shaper = ShapingFont(fam, otf)

    # 3 connected Arabic beh + fatha on first letter: HarfBuzz applies init/medi/fina + auto curs + mark in RTL!
    assert "curs" in compiled_feature_tags(otf)
    run = shaper.shape("\u0628\u064e\u0628\u0628")
    assert run["direction"] == "rtl"
    names = [i["name"] for i in run["items"]]
    assert "uni0628.init" in names
    assert "uni0628.medi" in names
    assert "uni0628.fina" in names
    assert "uni064E" in names

    # RTL kerning pair dal + alef reduces advance!
    kern_run = shaper.shape("\u062f\u0627")
    assert kern_run["direction"] == "rtl"
    assert sum(i["advance"] for i in kern_run["items"]) == 460 + 320 - 45

    # Script-aware critique recognizes Arabic and skips bogus Latin monoline fault
    rep = critique.critique(fam)
    assert "Arab" in rep["scripts"]
    assert rep["counts"].get("monoline_flatness", 0) == 0


def test_hebrew_rtl_devanagari_indic_and_cjk_vertical_shaping() -> None:
    fam = Family(
        name="WorldSans",
        glyphs=[
            Glyph(id="space", char=" ", advance=260),
            # Hebrew shin + qamats mark
            _g(
                "shin",
                "\u05e9",
                advance=620,
                anchors=[Anchor(name="bottom", x=310, y=-20)],
            ),
            _g(
                "qamats",
                "\u05b8",
                advance=0,
                x0=-50,
                y0=-120,
                x1=50,
                y1=-40,
                anchors=[Anchor(name="_bottom", x=0, y=-20)],
            ),
            # Devanagari ka + virama + ssa -> kssa conjunct
            _g("ka", "\u0915", advance=640),
            _g("virama", "\u094d", advance=0, x0=-40, y0=-80, x1=40, y1=0),
            _g("ssa", "\u0937", advance=640),
            _g("kssa", name="kssa", advance=720),
            # CJK vertical bracket + vert alternate
            _g(
                "lcorner",
                "\u300c",
                advance=1000,
                vertical_advance=1000,
                vertical_origin=880,
            ),
            _g(
                "lcorner_vert",
                name="uni300C.vert",
                advance=1000,
                vertical_advance=1000,
                vertical_origin=880,
            ),
        ],
        languagesystems=[
            ("DFLT", "dflt"),
            ("hebr", "dflt"),
            ("dev2", "dflt"),
            ("deva", "dflt"),
            ("hani", "dflt"),
        ],
        features_fea="""
feature akhn {
  script dev2;
  sub uni0915 uni094D uni0937 by kssa;
  script deva;
  sub uni0915 uni094D uni0937 by kssa;
} akhn;

feature vert {
  sub uni300C by uni300C.vert;
} vert;
""",
    )
    otf = font_bytes(fam, "otf")
    assert validate_bytes(otf, family=fam, run_external=False)["ok"]
    shaper = ShapingFont(fam, otf)

    # Hebrew RTL + mark attachment
    heb = shaper.shape("\u05e9\u05b8")
    assert heb["direction"] == "rtl"
    assert len(heb["items"]) == 2

    # Devanagari conjunct akhn: क + ् + ष -> kssa!
    deva = shaper.shape("\u0915\u094d\u0937")
    assert [i["name"] for i in deva["items"]] == ["kssa"]

    # CJK vertical substitution vert in ttb direction!
    cjk_v = shaper.shape("\u300c", ProofFeatures(extra={"vert": True}, direction="ttb"))
    assert [i["name"] for i in cjk_v["items"]] == ["uni300C.vert"]


def test_vector_craft_ops_and_metric_keys_and_rename() -> None:
    fam = Family(
        name="CraftLab",
        glyphs=[
            Glyph(id="space", char=" ", advance=260),
            _g("H", "H", advance=640, x0=60, y0=0, x1=580, y1=720),
            _g("I", "I", advance=300, x0=80, y0=0, x1=220, y1=720),
            Glyph(
                id="O",
                char="O",
                advance=660,
                contours=[
                    Contour(
                        points=[
                            Point(
                                x=330,
                                y=0,
                                smooth=True,
                                incoming=(480, 0),
                                outgoing=(180, 0),
                            ),
                            Point(
                                x=60,
                                y=360,
                                smooth=True,
                                incoming=(60, 180),
                                outgoing=(60, 560),
                            ),
                            Point(
                                x=330,
                                y=720,
                                smooth=True,
                                incoming=(150, 720),
                                outgoing=(510, 720),
                            ),
                            Point(
                                x=600,
                                y=360,
                                smooth=True,
                                incoming=(600, 540),
                                outgoing=(600, 180),
                            ),
                        ]
                    )
                ],
            ),
        ],
        kerning={"H/O": -20},
    )

    # 1. G2 curvature harmonization
    edits.apply(
        fam,
        HarmonizeContour(op="harmonize_contour", glyph="O", mode="curvature"),
    )
    # 2. Set start point
    c_id = fam.glyphs[1].contours[0].id
    p2_id = fam.glyphs[1].contours[0].points[2].id
    edits.apply(
        fam, SetStartPoint(op="set_start_point", glyph="H", contour=c_id, point=p2_id)
    )
    assert fam.glyphs[1].contours[0].points[0].id == p2_id

    # 3. Round corners
    edits.apply(fam, RoundCorners(op="round_corners", glyph="H", radius=24))
    assert len(fam.glyphs[1].contours[0].points) == 8

    # 4. Offset path (outset +20u)
    before_pts = fam.glyphs[2].contours[0].points
    before_min_x = min(p.x for p in before_pts)
    edits.apply(fam, OffsetPath(op="offset_path", glyph="I", delta=20, join="miter"))
    after_min_x = min(p.x for p in fam.glyphs[2].contours[0].points)
    assert after_min_x < before_min_x

    # 5. Knife cut splits H horizontally into 2 contours!
    edits.apply(
        fam,
        KnifeCut(op="knife_cut", glyph="H", start=(-100, 360), end=(800, 360)),
    )
    assert len(fam.glyphs[1].contours) == 2

    # 6. Cubic -> Quadratic -> Cubic conversion
    edits.apply(fam, ConvertCurves(op="convert_curves", glyph="O", to="quadratic"))
    assert fam.glyphs[3].contours[0].curve_type == "quadratic"
    edits.apply(fam, ConvertCurves(op="convert_curves", glyph="O", to="cubic"))
    assert fam.glyphs[3].contours[0].curve_type == "cubic"

    # 7. Metric keys: link I's LSB to "=H+10" and RSB to "=|H"
    edits.apply(
        fam,
        SetGlyphInfo(
            op="set_glyph_info",
            glyph="I",
            left_metric_key="=H+10",
            right_metric_key="=|H",
        ),
    )
    updated = spacing.recalculate_metrics(fam)
    assert "I" in updated

    # 8. Rename glyph updates kerning references cleanly
    edits.apply(
        fam, RenameGlyph(op="rename_glyph", glyph="O", new_id="O_new", new_name="O")
    )
    assert "H/O_new" in fam.kerning
    assert "H/O" not in fam.kerning


def test_script_engine_new_apis_and_mcp_validate_export_and_dry_run(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("FONTCEL_HOME", str(tmp_path / "home"))
    created = server.manage_project(action="create", name="ScriptPro")
    pid = created["project_id"]

    script = """
font.set_upm(2048)
font.set_metrics(ascender=1600, descender=-448, cap_height=1440, x_height=1040)
font.set_info(style="Regular", vendor_id="FCLS")
font.set_features("feature ss01 { sub H by H.alt; } ss01;")
font.add_guideline(0, 720, angle=0, name="mid")

gH = font.glyph("H", advance=1280, clear=True)
gH.rect(120, 0, 1040, 1440)
gH.round_corners(30)
gH.save_layer("background")

gHalt = font.glyph("", name="H.alt", advance=1280)
gHalt.component("H", x=0, y=0, xx=0.95, yy=1.0)
gHalt.decompose()

gSp = font.glyph(" ", advance=512)
gSp.unicodes = [0x0020, 0x00A0]

gO = font.glyph("O", advance=1300)
gO.ring(100, -20, 1100, 1480, 180)
gO.harmonize(mode="curvature")
gO.set_metric_keys(left="=H", right="=H")
font.recalculate_metrics()
"""
    res = server.run_glyph_script(pid, 0, "Build ScriptPro", script)
    rev = res["revision"]
    assert res["glyph_count"] >= 4

    # apply_edit dry_run validates without mutating revision!
    dry = server.apply_edit(
        pid,
        rev,
        "Preview UPM",
        [SetFontInfo(op="set_font_info", info=FaceInfo(designer="Preview Author"))],
        dry_run=True,
    )
    assert dry["dry_run"] is True
    assert dry["saved"] is False
    assert server.read_font(pid)["revision"] == rev

    # validate_font MCP tool validates compiled OTF/TTF/WOFF2
    qa = server.validate_font(pid, format="woff2", run_external=True)
    assert qa["ok"] is True
    assert qa["format"] == "woff2"
    assert "ots-sanitize" in qa["external_tools"]

    # export_font new formats: woff2, proof_html, glyphs, babelfont
    for fmt in ("woff2", "proof_html", "glyphs", "babelfont"):
        ex = server.export_font(pid, format=fmt, expected_revision=rev)
        assert Path(ex["path"]).is_file()
        assert ex["size"] > 0
        assert ex["download_url"].startswith(f"/exports/{pid}/")

    html_out = proofing.html_specimen(store.read_document(pid).family)
    assert "@font-face" in html_out
    assert "ScriptPro" in html_out


def test_600_glyph_scalability_and_compressed_history(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("FONTCEL_HOME", str(tmp_path / "home"))
    glyphs: list[Glyph] = [Glyph(id="space", char=" ", advance=260)]
    for i in range(599):
        cp = 0x4E00 + i
        glyphs.append(
            Glyph(
                id=f"g{i}",
                char=chr(cp),
                name=f"uni{cp:04X}",
                advance=1000,
                contours=[_rect(80, 0, 920, 820)],
            )
        )
    fam = Family(
        name="BigFamily600",
        vertical=VerticalMetrics(
            ascender=800, descender=-200, cap_height=700, x_height=500
        ),
        glyphs=glyphs,
    )
    store.init()
    with store.database(True) as db:
        pid = store.insert(db, "big600", fam)
    # Apply an edit and verify history stored compressed bytes cleanly & undo works!
    res = server.apply_edit(
        pid,
        0,
        "Update metadata",
        [SetFontInfo(op="set_font_info", info=FaceInfo(designer="Scale Test"))],
    )
    assert res["saved"] is True
    with store.database() as db:
        raw_blob = db.execute(
            "SELECT doc FROM history WHERE project=? AND step=1", (pid,)
        ).fetchone()[0]
    assert isinstance(raw_blob, bytes)
    assert len(raw_blob) < len(fam.model_dump_json()) * 0.25

    undone = server.history_step(pid, 1, "undo")
    assert undone["revision"] == 2
    assert store.read_document(pid).family.face_info.designer == ""

    # Compile 600-glyph font and pass binary QA!
    otf = font_bytes(fam, "otf")
    assert validate_bytes(otf, family=fam, run_external=False)["ok"]
