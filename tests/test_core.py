from __future__ import annotations

from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
import uharfbuzz as hb
from fontTools.ttLib import TTFont
from PIL import Image, ImageDraw, ImageFont
from pydantic import TypeAdapter

from fontcel import server, store
from fontcel.model import Operation

FIXTURES = Path(__file__).parent / "fixtures"
_OP_LIST: TypeAdapter[list[Operation]] = TypeAdapter(list[Operation])


def _ops(items: list[dict[str, Any]]) -> list[Operation]:
    return _OP_LIST.validate_python(items)


def test_project_lifecycle_and_scoped_reads() -> None:
    listed = server.manage_project(action="list")
    assert any(p["id"] == "forma" for p in listed["projects"])

    created = server.manage_project(
        action="create", name="Atlas Sans", first_character="H"
    )
    pid = created["project_id"]
    assert created["revision"] == 0

    summary = server.read_font(pid)
    assert summary["name"] == "Atlas Sans"
    assert summary["glyph_count"] == 1
    assert summary["characters"] == "H"

    dup = server.manage_project(
        action="duplicate",
        project_id="forma",
        expected_revision=0,
        name="Forma Copy",
    )
    assert dup["name"] == "Forma Copy"

    raw_a = server.read_font("forma", glyph_id="a")
    assert raw_a["glyph"]["char"] == "a"
    assert len(raw_a["glyph"]["contours"]) == 2
    assert raw_a["bearings"][0] is not None

    scoped = server.read_font("forma", characters="ao", pairs=["ao"])
    assert [g["char"] for g in scoped["glyphs"]] == ["a", "o"]
    assert "ao" in scoped["pairs"]


def test_edits_stale_revision_undo_redo_and_rollback() -> None:
    res = server.apply_edit(
        project_id="forma",
        expected_revision=0,
        label="Widen a",
        operations=_ops([{"op": "metrics", "glyph": "a", "advance": 640}]),
    )
    assert res["revision"] == 1
    assert server.read_font("forma", glyph_id="a")["glyph"]["advance"] == 640

    with pytest.raises(ValueError, match="STALE_REVISION"):
        server.apply_edit(
            project_id="forma",
            expected_revision=0,
            label="Stale write",
            operations=_ops([{"op": "metrics", "glyph": "a", "advance": 700}]),
        )

    with pytest.raises(ValueError, match="does-not-exist"):
        server.apply_edit(
            project_id="forma",
            expected_revision=1,
            label="Failing batch",
            operations=_ops(
                [
                    {"op": "metrics", "glyph": "a", "advance": 710},
                    {"op": "metrics", "glyph": "does-not-exist", "advance": 500},
                ]
            ),
        )
    # Atomic rollback: revision and advance remain untouched.
    assert server.read_font("forma")["revision"] == 1
    assert server.read_font("forma", glyph_id="a")["glyph"]["advance"] == 640

    undone = server.history_step("forma", expected_revision=1, direction="undo")
    assert undone["revision"] == 2
    assert server.read_font("forma", glyph_id="a")["glyph"]["advance"] == 570

    redone = server.history_step("forma", expected_revision=2, direction="redo")
    assert redone["revision"] == 3
    assert server.read_font("forma", glyph_id="a")["glyph"]["advance"] == 640


def test_kerning_accents_svg_and_production_exports() -> None:
    rev = 0
    rev = server.apply_edit(
        "forma",
        rev,
        "Configure face info, kerning, and accent mark",
        _ops(
            [
                {
                    "op": "set_font_info",
                    "family_name": "Forma Mono",
                    "info": {
                        "style": "Regular",
                        "is_monospace": True,
                        "line_gap": 180,
                    },
                },
                {
                    "op": "auto_space",
                    "mode": "monospace",
                    "advance": 600,
                },
                {
                    "op": "put_glyph",
                    "glyph": {
                        "id": "acutecomb",
                        "char": "\u0301",
                        "advance": 0,
                        "contours": [
                            {
                                "id": "acute-body",
                                "role": "outline",
                                "points": [
                                    {"id": "ac0", "x": 180, "y": 580},
                                    {"id": "ac1", "x": 260, "y": 580},
                                    {"id": "ac2", "x": 320, "y": 700},
                                    {"id": "ac3", "x": 230, "y": 700},
                                ],
                            }
                        ],
                        "anchors": [
                            {"id": "anc-mk", "name": "_top", "x": 250, "y": 580}
                        ],
                    },
                },
                {
                    "op": "set_anchor",
                    "glyph": "a",
                    "anchor": {"id": "anc-a", "name": "top", "x": 300, "y": 520},
                },
                {"op": "build_accents", "characters": "á"},
                {
                    "op": "kern_group",
                    "name": "round",
                    "side": "right",
                    "members": ["o"],
                },
                {"op": "kern_rule", "left": "a", "right": "@round", "value": -24},
            ]
        ),
    )["revision"]

    scoped = server.read_font("forma", characters="á", pairs=["ao"])
    assert len(scoped["glyphs"]) == 1
    assert scoped["pairs"]["ao"]["effective"] == -24

    # OTF export + OpenType table verification + HarfBuzz + FreeType
    otf_res = server.export_font("forma", format="otf", expected_revision=rev)
    otf_bytes = Path(otf_res["path"]).read_bytes()
    assert otf_bytes[:4] == b"OTTO"
    otf = TTFont(BytesIO(otf_bytes))
    post: Any = otf["post"]
    os2: Any = otf["OS/2"]
    head: Any = otf["head"]
    assert post.isFixedPitch == 1
    assert os2.version == 4
    assert os2.panose.bProportion == 9
    assert os2.sTypoLineGap == 180
    assert os2.fsSelection & (1 << 7)  # USE_TYPO_METRICS
    assert head.flags & (1 << 3)  # integer ppem

    hb_font = hb.Font(hb.Face(otf_bytes))
    buf = hb.Buffer()
    buf.add_str("aoá")
    buf.guess_segment_properties()
    hb.shape(hb_font, buf)
    assert len(buf.glyph_infos) == 3

    pil_font = ImageFont.truetype(BytesIO(otf_bytes), 48)
    canvas = Image.new("L", (120, 80), 255)
    ImageDraw.Draw(canvas).text((10, 10), "ao", font=pil_font, fill=0)
    assert min(canvas.tobytes()) < 50

    # TTF export includes gasp table
    ttf_res = server.export_font("forma", format="ttf", expected_revision=rev)
    ttf_bytes = Path(ttf_res["path"]).read_bytes()
    ttf = TTFont(BytesIO(ttf_bytes))
    assert "gasp" in ttf
    ttf_post: Any = ttf["post"]
    assert ttf_post.isFixedPitch == 1

    # SVG export + re-import roundtrip
    svg_res = server.export_font(
        "forma", format="svg", expected_revision=rev, glyph_id="o"
    )
    assert "<path" in svg_res["svg"]
    rev = server.apply_edit(
        "forma",
        rev,
        "Import SVG into new glyph",
        _ops(
            [
                {
                    "op": "put_glyph",
                    "glyph": {"id": "o_copy", "char": "Q", "advance": 600},
                },
                {"op": "import_svg", "glyph": "o_copy", "svg": svg_res["svg"]},
            ]
        ),
    )["revision"]
    assert len(server.read_font("forma", glyph_id="o_copy")["glyph"]["contours"]) >= 1

    # UFO 3 roundtrip
    ufo_res = server.export_font("forma", format="ufo", expected_revision=rev)
    imported_ufo = server.manage_project(action="import", path=ufo_res["path"])
    assert server.read_font(imported_ufo["project_id"])["glyph_count"] >= 4

    # Compiled TTF import from fixture
    imported_ttf = server.manage_project(
        action="import",
        path=str(FIXTURES / "linden-source.ttf"),
        name="Linden Imported",
    )
    assert server.read_font(imported_ttf["project_id"])["name"] == "Linden Imported"


def test_masters_variable_and_designspace_roundtrip() -> None:
    created_bold = server.apply_edit(
        "forma",
        0,
        "Add bold master",
        _ops([{"op": "create_master", "id": "bold", "name": "Bold", "weight": 700}]),
    )
    rev = created_bold["revision"]
    assert any("copy of" in note.lower() for note in created_bold.get("notes", []))

    # Unmodified Bold copy produces zero variation and is refused clearly
    with pytest.raises(ValueError, match="zero variation"):
        server.export_font("forma", format="variable", expected_revision=rev)

    # Give Bold real variation (wider advance + bolder outline transform on 'o')
    rev = server.apply_edit(
        "forma",
        rev,
        "Differentiate Bold o",
        _ops(
            [
                {"op": "transform", "glyph": "o", "source": "bold", "scale_x": 1.08},
                {"op": "metrics", "glyph": "o", "source": "bold", "advance": 660},
            ]
        ),
    )["revision"]
    scoped = server.read_font("forma", characters="o", weights=[400, 550, 700])
    assert scoped["glyphs"][0]["master_issues"] == []
    assert set(scoped["glyphs"][0]["weights"]) == {"400", "550", "700"}

    var_res = server.export_font("forma", format="variable", expected_revision=rev)
    assert var_res["validation"]["ok"] is True
    var_font = TTFont(BytesIO(Path(var_res["path"]).read_bytes()))
    assert "fvar" in var_font
    assert "CFF2" in var_font

    ds_res = server.export_font("forma", format="designspace", expected_revision=rev)
    reimported = server.manage_project(action="import", path=ds_res["path"])
    re_summary = server.read_font(reimported["project_id"])
    assert len(re_summary["masters"]) == 2
    assert re_summary["masters"][0]["is_default"] is True
    assert re_summary["masters"][1]["is_default"] is False
    assert re_summary["masters"][1]["has_variation"] is True
    assert store.read_document(reimported["project_id"]).family.masters[0].weight == 700
