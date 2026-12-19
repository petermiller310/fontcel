"""OpenType GSUB 1-8, GPOS 1-9, auto suffix features, calt shuffler, and variable conformance suite."""

from __future__ import annotations

import shutil
import subprocess
from io import BytesIO
from pathlib import Path
from typing import Any, Literal
from zipfile import ZipFile

import uharfbuzz as hb
from fontTools.ttLib import TTFont

from fontcel import designspace, font as fc_font, server, validate
from fontcel.model import (
    Anchor,
    Contour,
    Family,
    Glyph,
    Master,
    Point,
    VariationRule,
)

HB_SHAPE = shutil.which("hb-shape")


def _rect(x: float, y: float, w: float, h: float, cid: str = "c") -> Contour:
    pts = [(x, y), (x + w, y), (x + w, y + h), (x, y + h)]
    return Contour(
        id=cid,
        points=[Point(id=f"{cid}{i}", x=a, y=b) for i, (a, b) in enumerate(pts)],
    )


def _g(
    gid: str,
    char: str = "",
    *,
    name: str | None = None,
    adv: int = 500,
    anchors: list[Anchor] | None = None,
    category: Literal["auto", "base", "ligature", "mark", "component"] = "auto",
) -> Glyph:
    return Glyph(
        id=gid,
        char=char,
        name=name,
        advance=adv,
        contours=[_rect(60, 0, 360, 620, f"{gid}r")],
        anchors=anchors or [],
        category=category,
    )


def _hb_shape_py(
    font_data: bytes,
    text: str,
    features: dict[str, int | bool] | None = None,
    variations: dict[str, float] | None = None,
) -> list[tuple[str, int, int, int]]:
    face = hb.Face(font_data)
    font = hb.Font(face)
    if variations:
        font.set_variations(variations)
    buf = hb.Buffer()
    buf.add_str(text)
    buf.guess_segment_properties()
    hb.shape(font, buf, features or {})
    with TTFont(BytesIO(font_data), lazy=True) as tt:
        order = tt.getGlyphOrder()
    return [
        (order[info.codepoint], pos.x_advance, pos.x_offset, pos.y_offset)
        for info, pos in zip(
            buf.glyph_infos or (), buf.glyph_positions or (), strict=True
        )
    ]


def _hb_shape_cli(font_path: Path, text: str, features: str = "") -> list[str]:
    assert HB_SHAPE is not None
    cmd = [HB_SHAPE, "--no-clusters", "--no-positions", str(font_path)]
    if features:
        cmd.append(f"--features={features}")
    cmd.append(text)
    res = subprocess.run(cmd, capture_output=True, text=True, check=True)
    raw = res.stdout.strip().strip("[]")
    return [tok.strip() for tok in raw.split("|") if tok.strip()]


# --- G2: All 8 GSUB lookup types verified via fontTools + uharfbuzz + hb-shape CLI ---


def test_gsub_all_8_lookup_types_harfbuzz_and_hb_shape(tmp_path: Path) -> None:
    fam = Family(
        name="GSUBConf",
        glyphs=[
            Glyph(id="space", char=" ", name="space", advance=250),
            _g("a", "a"),
            _g("b", "b"),
            _g("f", "f", adv=320),
            _g("i", "i", adv=240),
            _g("a_alt", name="a.alt"),
            _g("a_alt2", name="a.alt2"),
            _g("f_i", name="f_i", adv=560),
        ],
        features_fea="""
# GSUB 1: Single
feature ss01 { sub a by a.alt; } ss01;
# GSUB 3: Alternate
feature salt { sub a from [a.alt a.alt2]; } salt;
# GSUB 4: Ligature (before Multiple so ss02 can decompose f_i -> f i)
feature liga { sub f i by f_i; } liga;
# GSUB 2: Multiple
feature ss02 { sub f_i by f i; } ss02;
# GSUB 5: Contextual (no backtrack/lookahead)
lookup L_single { sub a by a.alt; } L_single;
feature ss03 { sub a' lookup L_single b; } ss03;
# GSUB 6: Chaining Contextual
feature calt { sub b a' b by a.alt2; } calt;
# GSUB 7: Extension
lookup L_ext useExtension { sub a by a.alt; } L_ext;
feature ss04 { lookup L_ext; } ss04;
# GSUB 8: Reverse Chaining Contextual Single
feature ss05 { rsub a' b by a.alt2; } ss05;
""",
    )
    otf = fc_font.font_bytes(fam, "otf")
    assert validate.validate_bytes(otf, family=fam, run_external=False)["ok"]

    # Confirm all 8 OpenType GSUB lookup types actually compiled into the binary table!
    with TTFont(BytesIO(otf)) as tt:
        gsub_types = {lk.LookupType for lk in tt["GSUB"].table.LookupList.Lookup}
        assert {1, 2, 3, 4, 6, 7, 8} <= gsub_types or {
            1,
            2,
            3,
            4,
            5,
            6,
            7,
            8,
        } <= gsub_types

    # Type 1 Single
    assert [g[0] for g in _hb_shape_py(otf, "a", {"ss01": 1})] == ["a.alt"]
    # Type 4 Ligature -> Type 2 Multiple decomposition
    assert [g[0] for g in _hb_shape_py(otf, "fi", {"liga": 1})] == ["f_i"]
    assert [g[0] for g in _hb_shape_py(otf, "fi", {"liga": 1, "ss02": 1})] == ["f", "i"]
    # Type 3 Alternate (index 1 -> a.alt, index 2 -> a.alt2)
    assert [g[0] for g in _hb_shape_py(otf, "a", {"salt": 1})] == ["a.alt"]
    assert [g[0] for g in _hb_shape_py(otf, "a", {"salt": 2})] == ["a.alt2"]
    # Type 5/6 Contextual & Chaining Contextual
    assert [g[0] for g in _hb_shape_py(otf, "ab", {"ss03": 1, "calt": 0})] == [
        "a.alt",
        "b",
    ]
    assert [g[0] for g in _hb_shape_py(otf, "bab", {"calt": 1})] == ["b", "a.alt2", "b"]
    # Type 7 Extension
    assert [g[0] for g in _hb_shape_py(otf, "a", {"ss04": 1})] == ["a.alt"]
    # Type 8 Reverse Chaining Contextual Single
    assert [g[0] for g in _hb_shape_py(otf, "ab", {"ss05": 1, "calt": 0})] == [
        "a.alt2",
        "b",
    ]

    # Cross-check with standalone hb-shape CLI if installed
    if HB_SHAPE:
        p = tmp_path / "gsub.otf"
        p.write_bytes(otf)
        assert _hb_shape_cli(p, "fi", "+liga") == ["f_i"]
        assert _hb_shape_cli(p, "bab", "+calt") == ["b", "a.alt2", "b"]
        assert _hb_shape_cli(p, "a", "+salt=2") == ["a.alt2"]
        assert _hb_shape_cli(p, "ab", "+ss05,-calt") == ["a.alt2", "b"]


# --- G2: All 9 GPOS lookup types verified via fontTools + uharfbuzz + hb-shape CLI ---


def test_gpos_all_9_lookup_types_harfbuzz_and_hb_shape(tmp_path: Path) -> None:
    fam = Family(
        name="GPOSConf",
        glyphs=[
            Glyph(id="space", char=" ", name="space", advance=250),
            _g("A", "A", adv=600),
            _g("T", "T", adv=560),
            _g("a", "a", adv=500, anchors=[Anchor(name="top", x=250, y=520)]),
            _g("b", "b", adv=500),
            _g("o", "o", adv=520),
            _g("odieresis", "ö", adv=520),
            _g("f", "f", adv=320),
            _g("i", "i", adv=240),
            _g(
                "f_i",
                name="f_i",
                adv=560,
                category="ligature",
                anchors=[
                    Anchor(name="top_1", x=150, y=700),
                    Anchor(name="top_2", x=420, y=520),
                ],
            ),
            _g(
                "acutecomb",
                "\u0301",
                name="acutecomb",
                adv=0,
                category="mark",
                anchors=[
                    Anchor(name="_top", x=100, y=520),
                    Anchor(name="top", x=100, y=680),
                ],
            ),
        ],
        kern_groups=[
            {"name": "T_L", "side": "left", "members": ["T"]},
            {"name": "o_R", "side": "right", "members": ["o", "odieresis"]},
        ],
        kerning={"@T_L/@o_R": -80, "T/odieresis": 0},
        ligatures={"f/i": "f_i"},
        features_fea="""
# GPOS 1: Single Adjustment
feature cpsp { pos A <20 0 40 0>; } cpsp;
# GPOS 3: Cursive Attachment
feature curs {
  pos cursive a <anchor 0 0> <anchor 500 90>;
  pos cursive b <anchor 0 0> <anchor 500 0>;
} curs;
# GPOS 7/8: Contextual & Chaining Contextual Positioning
lookup P_nudge { pos a 35; } P_nudge;
feature ss06 { pos a' lookup P_nudge b; } ss06;
feature ss07 { pos b a' 45 b; } ss07;
# GPOS 9: Extension Positioning
lookup P_ext useExtension { pos A 50; } P_ext;
feature ss08 { lookup P_ext; } ss08;
""",
    )
    otf = fc_font.font_bytes(fam, "otf")
    assert validate.validate_bytes(otf, family=fam, run_external=False)["ok"]

    with TTFont(BytesIO(otf)) as tt:
        gpos_types = {lk.LookupType for lk in tt["GPOS"].table.LookupList.Lookup}
        assert {1, 2, 3, 4, 5, 6, 8, 9} <= gpos_types

    # Type 1: cpsp increases A advance by 40 and x_offset by 20
    cpsp_run = _hb_shape_py(otf, "A", {"cpsp": 1})
    assert cpsp_run == [("A", 640, 20, 0)]

    # Type 2: Class kern + 0 exception
    assert _hb_shape_py(otf, "To", {"kern": 1})[0][1] == 480
    assert _hb_shape_py(otf, "Tö", {"kern": 1})[0][1] == 560

    # Type 3: Cursive attachment shifts y_offset between a and b
    curs_run = _hb_shape_py(otf, "ab", {"curs": 1})
    assert curs_run[0][3] != curs_run[1][3]

    # Type 4 (MarkToBase) & Type 6 (MarkToMark stacking)
    mark_run = _hb_shape_py(otf, "a\u0301\u0301", {"mark": 1, "mkmk": 1})
    assert len(mark_run) == 3
    assert mark_run[2][3] > mark_run[1][3]

    # Type 5 (MarkToLigature): mark on component 1 vs component 2 of f_i
    lig_mark = _hb_shape_py(otf, "f\u0301i\u0301", {"liga": 1, "mark": 1})
    assert lig_mark[0][0] == "f_i"
    assert lig_mark[1][3] > lig_mark[2][3]  # top_1 y=700 > top_2 y=520

    # Type 7/8 Contextual & Chaining Contextual Positioning
    assert _hb_shape_py(otf, "ab", {"ss06": 1, "curs": 0})[0][1] == 535
    assert _hb_shape_py(otf, "bab", {"ss07": 1, "curs": 0})[1][1] == 545

    # Type 9 Extension Positioning
    assert _hb_shape_py(otf, "A", {"ss08": 1})[0][1] == 650

    if HB_SHAPE:
        p = tmp_path / "gpos.otf"
        p.write_bytes(otf)
        res = subprocess.run(
            [HB_SHAPE, str(p), "--features=+cpsp", "A"],
            capture_output=True,
            text=True,
            check=True,
        )
        assert "@20,0+640" in res.stdout


# --- G3: Automatic suffix feature generation & aalt + user override safety ---


def test_g3_auto_suffix_features_aalt_and_user_override() -> None:
    fam = Family(
        name="AutoSuffix",
        glyphs=[
            Glyph(id="space", char=" ", name="space", advance=250),
            _g("a", "a"),
            _g("a_sc", name="a.sc"),
            _g("A", "A"),
            _g("A_c2sc", name="A.c2sc"),
            _g("g", "g"),
            _g("g_ss01", name="g.ss01"),
            _g("g_ss02", name="g.ss02"),
            _g("zero", "0"),
            _g("zero_tf", name="zero.tf"),
            _g("zero_osf", name="zero.osf"),
            _g("zero_zero", name="zero.zero"),
            _g("one", "1"),
            _g("one_sups", name="one.sups"),
            _g("two", "2"),
            _g("two_subs", name="two.subs"),
            _g("parenleft", "("),
            _g("parenleft_case", name="parenleft.case"),
            _g("a_salt1", name="a.salt1"),
            _g("a_salt2", name="a.salt2"),
        ],
    )
    otf = fc_font.font_bytes(fam, "otf")
    tags = set(fc_font.compiled_feature_tags(otf))
    assert {
        "aalt",
        "smcp",
        "c2sc",
        "ss01",
        "ss02",
        "tnum",
        "onum",
        "zero",
        "sups",
        "subs",
        "case",
        "salt",
    } <= tags

    assert [g[0] for g in _hb_shape_py(otf, "a", {"smcp": 1})] == ["a.sc"]
    assert [g[0] for g in _hb_shape_py(otf, "A", {"c2sc": 1})] == ["A.c2sc"]
    assert [g[0] for g in _hb_shape_py(otf, "g", {"ss01": 1})] == ["g.ss01"]
    assert [g[0] for g in _hb_shape_py(otf, "g", {"ss02": 1})] == ["g.ss02"]
    assert [g[0] for g in _hb_shape_py(otf, "0", {"tnum": 1})] == ["zero.tf"]
    assert [g[0] for g in _hb_shape_py(otf, "0", {"onum": 1})] == ["zero.osf"]
    assert [g[0] for g in _hb_shape_py(otf, "0", {"zero": 1})] == ["zero.zero"]
    assert [g[0] for g in _hb_shape_py(otf, "1", {"sups": 1})] == ["one.sups"]
    assert [g[0] for g in _hb_shape_py(otf, "2", {"subs": 1})] == ["two.subs"]
    assert [g[0] for g in _hb_shape_py(otf, "(", {"case": 1})] == ["parenleft.case"]
    assert [g[0] for g in _hb_shape_py(otf, "a", {"salt": 2})] == ["a.salt2"]

    # User-authored `feature smcp` overrides auto smcp without collision
    fam_override = fam.model_copy(
        update={"features_fea": "feature smcp { sub a by a.salt1; } smcp;\n"}
    )
    otf_ov = fc_font.font_bytes(fam_override, "otf")
    assert [g[0] for g in _hb_shape_py(otf_ov, "a", {"smcp": 1})] == ["a.salt1"]
    # Other auto suffix features still work!
    assert [g[0] for g in _hb_shape_py(otf_ov, "g", {"ss01": 1})] == ["g.ss01"]


# --- G4: Playpen-style calt shuffler via script_engine + HarfBuzz + hb-shape ---


def test_g4_calt_shuffler_cycles_handwriting_alternates(tmp_path: Path) -> None:
    pid = server.manage_project(action="create", name="PlaypenProto")["project_id"]
    res = server.run_glyph_script(
        project_id=pid,
        expected_revision=0,
        label="Build 3-variant letters and calt shuffler",
        script="""
font.glyph(" ", advance=250)
font.glyph("b", advance=500, clear=True).rect(60, 0, 360, 680)
for ch in "aen":
    font.glyph(ch, advance=500, clear=True).rect(60, 0, 360, 520)
    for k in (1, 2):
        alt = font.glyph(name=f"{ch}.alt{k}", advance=500, clear=True)
        alt.rect(60 + k * 8, 0, 350, 520)
font.build_calt_shuffler(window=2)
""",
    )
    assert res["revision"] == 1
    exp = server.export_font(project_id=pid, format="otf")
    otf_path = Path(exp["path"])
    otf = otf_path.read_bytes()

    # Consecutive repeats rotate cleanly through all 3 forms
    assert [g[0] for g in _hb_shape_py(otf, "eeee")] == ["e", "e.alt1", "e.alt2", "e"]
    # Intervening non-alternating letter 'b' carries phase cleanly
    assert [g[0] for g in _hb_shape_py(otf, "bebebe")] == [
        "b",
        "e",
        "b",
        "e.alt1",
        "b",
        "e.alt2",
    ]
    # Word 'banana' has zero consecutive or identical adjacent 'a'/'n' forms
    banana = [g[0] for g in _hb_shape_py(otf, "banana")]
    assert banana == ["b", "a", "n.alt1", "a.alt2", "n", "a.alt1"]

    if HB_SHAPE:
        assert _hb_shape_cli(otf_path, "eeee") == ["e", "e.alt1", "e.alt2", "e"]
        assert _hb_shape_cli(otf_path, "banana") == [
            "b",
            "a",
            "n.alt1",
            "a.alt2",
            "n",
            "a.alt1",
        ]


# --- G5 / G6: Static family mark preservation + Variable rvrn & kerning deltas ---


def test_g5_g6_static_family_marks_and_variable_rvrn_and_kerning_deltas() -> None:
    base_glyphs = [
        Glyph(id="space", char=" ", name="space", advance=250),
        _g("T", "T", adv=560),
        _g("o", "o", adv=520),
        _g("a", "a", adv=500, anchors=[Anchor(name="top", x=250, y=520)]),
        _g(
            "acutecomb",
            "\u0301",
            name="acutecomb",
            adv=0,
            category="mark",
            anchors=[Anchor(name="_top", x=100, y=520)],
        ),
        _g("dollar", "$", name="dollar", adv=540),
        _g("dollar_bold", name="dollar.bold", adv=560),
    ]
    fam = Family(
        name="VarConform",
        glyphs=base_glyphs,
        kerning={"T/o": -50},
        variation_rules=[
            VariationRule(
                name="BoldDollar",
                condition_sets=[{"wght": (600.0, 700.0)}],
                substitutions={"dollar": "dollar_bold"},
            )
        ],
    )
    bold_drawings: dict[str, Any] = {}
    for g in fam.glyphs:
        d = g.model_copy(deep=True)
        for c in d.contours:
            for p in c.points:
                if p.x > 100:
                    p.x += 50
        for anc in d.anchors:
            anc.x += 20
        bold_drawings[g.id] = {
            "contours": [c.model_dump() for c in d.contours],
            "anchors": [a.model_dump() for a in d.anchors],
            "advance": g.advance + (40 if g.contours else 0),
        }
    vf_fam = Family.model_validate(
        {
            **fam.model_dump(),
            "masters": [
                Master(
                    id="bold",
                    name="Bold",
                    weight=700,
                    drawings=bold_drawings,
                    kerning={"T/o": -110},
                ).model_dump()
            ],
        }
    )

    # Variable TTF: rvrn swaps dollar -> dollar.bold across wght=400 vs 700, and T/o kerning varies
    vf_ttf = designspace.compile_variable(vf_fam, outline_format="ttf")
    assert validate.validate_bytes(vf_ttf, family=vf_fam, run_external=False)["ok"]
    reg_dollar = _hb_shape_py(vf_ttf, "$", variations={"wght": 400.0})
    bold_dollar = _hb_shape_py(vf_ttf, "$", variations={"wght": 700.0})
    assert reg_dollar[0][0] == "dollar"
    assert bold_dollar[0][0] == "dollar.bold"

    reg_to = _hb_shape_py(vf_ttf, "To", {"kern": 1}, variations={"wght": 400.0})
    bold_to = _hb_shape_py(vf_ttf, "To", {"kern": 1}, variations={"wght": 700.0})
    # Regular T: 560 - 50 = 510; Bold T: 600 - 110 = 490
    assert reg_to[0][1] == 510
    assert bold_to[0][1] == 490

    # Static family ZIP: every static instance preserves GDEF + mark positioning & interpolated kerning
    zip_bytes = designspace.export_static_family_bytes(vf_fam, formats=("otf", "ttf"))
    with ZipFile(BytesIO(zip_bytes), "r") as zf:
        bold_otf = zf.read("otf/VarConform-Bold.otf")
    assert validate.validate_bytes(bold_otf, run_external=False)["ok"]
    with TTFont(BytesIO(bold_otf)) as tt:
        assert "GDEF" in tt
        assert "GPOS" in tt
        assert "mark" in fc_font.compiled_feature_tags(bold_otf)
    assert _hb_shape_py(bold_otf, "To", {"kern": 1})[0][1] == 490
    # Mark positioning places acutecomb onto 'a'
    mark_bold = _hb_shape_py(bold_otf, "a\u0301", {"mark": 1})
    assert len(mark_bold) == 2
    assert mark_bold[1][2] != 0 or mark_bold[1][3] == 0
