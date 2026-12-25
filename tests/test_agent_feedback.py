"""Problems an assistant met while drawing a 700-glyph, three-master family."""

from __future__ import annotations

import math
from io import BytesIO
from typing import Any

import pytest
from fontTools.ttLib import TTFont

from fontcel import (
    designspace,
    edits,
    interpolation,
    masters,
    proofing,
    script_engine,
    server,
)
from fontcel.drawing import bounds, contour_area, ink_path
from fontcel.model import (
    Contour,
    Family,
    Glyph,
    Master,
    OffsetPath,
    ProofFeatures,
    SourceDrawing,
)
from fontcel.validate import validate_bytes, validate_family

L_SHAPE = [(0, 0), (400, 0), (400, 120), (130, 120), (130, 700), (0, 700)]
BOLD_L = [(0, 0), (460, 0), (460, 200), (240, 200), (240, 700), (0, 700)]


def _contour(cid: str, points: list[tuple[int, int]], role: str = "outline") -> Contour:
    return Contour.model_validate(
        {
            "id": cid,
            "role": role,
            "points": [
                {"id": f"{cid}{i}", "x": x, "y": y} for i, (x, y) in enumerate(points)
            ],
        }
    )


def _box(x: int, y: int, w: int, h: int) -> list[tuple[int, int]]:
    return [(x, y), (x + w, y), (x + w, y + h), (x, y + h)]


def _family(regular: list[Contour], bold: list[Contour], *, char: str = "L") -> Family:
    return Family(
        name="Feedback",
        glyphs=[
            Glyph(id="space", char=" ", advance=250),
            Glyph(id="L", char=char, advance=520, contours=regular),
        ],
        masters=[
            Master(
                id="bold",
                name="Bold",
                weight=700,
                location={"wght": 700.0},
                drawings={
                    "space": SourceDrawing(contours=[], advance=250),
                    "L": SourceDrawing(contours=bold, advance=560),
                },
            )
        ],
    )


def _turned_family() -> Family:
    return _family([_contour("a", L_SHAPE)], [_contour("a", BOLD_L[3:] + BOLD_L[:3])])


def _run(family: Family, script: str) -> tuple[Family, list[str]]:
    after, _, printed = script_engine.interpret(family, script)
    return after, printed


def _drawn(script: str) -> Glyph:
    family = Family(name="Draw", glyphs=[Glyph(id="space", char=" ", advance=250)])
    after, _ = _run(family, script)
    return next(g for g in after.glyphs if g.id == "A")


def _check(report: dict[str, Any], check_id: str) -> dict[str, Any]:
    return next(c for c in report["checks"] if c["id"] == check_id)


# Scrambled interpolation


def test_a_turned_start_point_passes_on_ids_but_is_reported() -> None:
    family = _turned_family()
    assert masters.compatibility(family) == []
    assert [r["reason"] for r in interpolation.scrambled_glyphs(family)] == [
        "start point"
    ]


@pytest.mark.parametrize("outline_format", ["ttf", "cff2"])
def test_validation_fails_a_variable_font_that_scrambles(outline_format: str) -> None:
    family = _turned_family()
    broken = designspace.compile_variable(family, outline_format=outline_format)  # ty: ignore[invalid-argument-type]
    report = validate_bytes(broken, run_external=False, run_ots=False)
    check = _check(report, "interpolation")
    assert not report["ok"]
    assert check["status"] == "fail"
    assert "L" in check["details"]["glyphs"]
    assert "fix_compatibility" in check["message"]

    assert masters.fix_compatibility(family) == {
        "fixed_glyphs": ["L"],
        "remaining_issues": [],
    }
    mended = designspace.compile_variable(family, outline_format=outline_format)  # ty: ignore[invalid-argument-type]
    report = validate_bytes(mended, run_external=False, run_ots=False)
    assert _check(report, "interpolation")["status"] == "pass"


def test_repair_turns_points_without_moving_ink_or_ids() -> None:
    family = _turned_family()
    ids = [p.id for p in family.glyphs[1].contours[0].points]
    masters.fix_compatibility(family)
    points = family.masters[0].drawings["L"].contours[0].points
    assert [(p.x, p.y) for p in points] == BOLD_L
    assert [p.id for p in points] == ids


def test_swapped_contours_are_reported_and_put_back() -> None:
    low, high = _box(0, 0, 100, 100), _box(0, 400, 100, 100)
    big_low, big_high = _box(0, 0, 170, 170), _box(0, 370, 170, 170)
    family = _family(
        [_contour("a", low), _contour("b", high)],
        [_contour("a", big_high), _contour("b", big_low)],
        char=":",
    )
    assert masters.compatibility(family) == []
    assert {r["reason"] for r in interpolation.scrambled_glyphs(family)} == {
        "contour order"
    }
    assert masters.fix_compatibility(family)["remaining_issues"] == []
    contours = family.masters[0].drawings["L"].contours
    assert [c.id for c in contours] == ["a", "b"]
    assert [c.points[0].y for c in contours] == [0, 370]
    assert masters.compatibility(family) == []


def test_matched_masters_and_symmetric_shapes_are_left_alone() -> None:
    family = _family([_contour("a", L_SHAPE)], [_contour("a", BOLD_L)])
    assert interpolation.scrambled_glyphs(family) == []
    assert masters.fix_compatibility(family)["fixed_glyphs"] == []
    # A wide bar in one weight and a tall one in the other share their corners.
    family = _family(
        [_contour("a", _box(0, 0, 300, 80))], [_contour("a", _box(0, 0, 90, 400))]
    )
    assert interpolation.scrambled_glyphs(family) == []


def test_static_fonts_have_no_interpolation_check() -> None:
    family = _family([_contour("a", L_SHAPE)], [_contour("a", BOLD_L)])
    report = validate_family(family, run_external=False)
    assert all(c["id"] != "interpolation" for c in report["checks"])


def test_scripts_line_up_a_master_drawn_from_another_corner() -> None:
    family, _ = _run(
        _family([_contour("a", L_SHAPE)], [_contour("a", BOLD_L)]),
        f'g = font.master("bold").glyph("L", clear=True)\ng.contour({BOLD_L[2:] + BOLD_L[:2]})',
    )
    points = family.masters[0].drawings["L"].contours[0].points
    assert [(p.x, p.y) for p in points] == BOLD_L


def test_script_reply_names_what_other_masters_are_missing() -> None:
    family = _family([_contour("a", L_SHAPE)], [_contour("a", BOLD_L)])
    after, _ = _run(family, 'font.glyph("L").anchor("top", 60, 700)')
    warning = " ".join(server._master_warnings(after, ["L"]))
    assert "attachment anchors: L" in warning
    assert "fix_compatibility" in warning
    masters.fix_compatibility(after)
    assert server._master_warnings(after, ["L"]) == []


def test_a_new_glyph_reaches_every_master() -> None:
    family = _family([_contour("a", L_SHAPE)], [_contour("a", BOLD_L)])
    after, _ = _run(family, 'font.glyph("I", advance=200).rect(50, 0, 100, 700)')
    assert bounds(after.masters[0].drawings["I"]) == (50, 0, 150, 700)
    assert interpolation.scrambled_glyphs(after) == []


def test_clearing_a_glyph_keeps_its_anchors() -> None:
    family = _family([_contour("a", L_SHAPE)], [_contour("a", BOLD_L)])
    after, _ = _run(
        family,
        'font.glyph("L").anchor("top", 60, 700)\n'
        'g = font.glyph("L", clear=True)\ng.rect(0, 0, 100, 700)',
    )
    assert [a.name for a in after.glyphs[1].anchors] == ["top"]


# Offsets


def test_miter_offset_of_straight_shapes_keeps_every_point() -> None:
    family = _family([_contour("a", L_SHAPE)], [_contour("a", L_SHAPE)])
    before = family.glyphs[1].contours[0]
    ids = [p.id for p in before.points]
    edits.apply(family, OffsetPath(op="offset_path", glyph="L", delta=20, join="miter"))
    after = family.glyphs[1].contours[0]
    assert after.id == "a"
    assert [p.id for p in after.points] == ids
    assert [(p.x, p.y) for p in after.points] == [
        (-20, -20),
        (420, -20),
        (420, 140),
        (150, 140),
        (150, 720),
        (-20, 720),
    ]
    assert not any(p.incoming or p.outgoing for p in after.points)


def test_beveled_offset_of_straight_shapes_adds_no_handles() -> None:
    family = _family([_contour("a", L_SHAPE)], [_contour("a", L_SHAPE)])
    edits.apply(family, OffsetPath(op="offset_path", glyph="L", delta=20, join="bevel"))
    points = family.glyphs[1].contours[0].points
    assert len(points) == 11
    assert not any(p.incoming or p.outgoing for p in points)


@pytest.mark.parametrize("clockwise", [False, True])
def test_offset_grows_ink_around_a_counter_in_either_direction(clockwise: bool) -> None:
    hole = _box(100, 100, 300, 300)
    contours = [
        _contour("o", _box(0, 0, 500, 500)),
        _contour("i", hole[::-1] if clockwise else hole, "counter"),
    ]
    family = _family(contours, contours)
    edits.apply(family, OffsetPath(op="offset_path", glyph="L", delta=10, join="miter"))
    outer, inner = family.glyphs[1].contours
    assert bounds(family.glyphs[1]) == (-10, -10, 510, 510)
    assert (min(p.x for p in inner.points), max(p.x for p in inner.points)) == (
        110,
        390,
    )
    assert (contour_area(inner) < 0) is clockwise
    assert (outer.id, inner.id) == ("o", "i")


def test_keep_points_offsets_curves_with_their_handles() -> None:
    glyph = _drawn(
        'g = font.glyph("A", advance=700)\n'
        "g.ring(50, 0, 600, 700, stem_x=100)\n"
        "print(g.contours)\n"
        "g.offset(12, keep_points=True)"
    )
    plain = _drawn('font.glyph("A", advance=700).ring(50, 0, 600, 700, stem_x=100)')
    assert [
        [(bool(p.incoming), bool(p.outgoing)) for p in c.points] for c in glyph.contours
    ] == [
        [(bool(p.incoming), bool(p.outgoing)) for p in c.points] for c in plain.contours
    ]
    assert bounds(glyph) == (38, -12, 662, 712)
    exact = _drawn(
        'g = font.glyph("A", advance=700)\n'
        "g.ring(50, 0, 600, 700, stem_x=100)\ng.offset(12)"
    )
    want = abs(ink_path(exact.contours).area)
    assert abs(ink_path(glyph.contours).area) == pytest.approx(want, rel=0.01)


def test_rebuilt_offsets_keep_ids_direction_and_start() -> None:
    glyph = _drawn(
        'g = font.glyph("A", advance=700)\n'
        "g.ring(50, 0, 600, 700, stem_x=100)\n"
        "g.reverse()\nprint(g.contour_ids)\ng.offset(12)"
    )
    plain = _drawn(
        'g = font.glyph("A", advance=700)\n'
        "g.ring(50, 0, 600, 700, stem_x=100)\ng.reverse()"
    )
    for a, b in zip(glyph.contours, plain.contours, strict=True):
        assert (contour_area(a) > 0) is (contour_area(b) > 0)
        p, q = a.points[0], b.points[0]
        assert math.hypot(p.x - q.x, p.y - q.y) < 30


def test_keep_points_refuses_to_fold() -> None:
    family = _family([_contour("a", L_SHAPE)], [_contour("a", L_SHAPE)])
    with pytest.raises(ValueError, match="fold or merge"):
        edits.apply(
            family,
            OffsetPath(op="offset_path", glyph="L", delta=-90, keep_points=True),
        )


# Shapes


def test_simplify_adds_no_handles_to_drawn_corners() -> None:
    corners = [(188, 402), (356, 415), (393, 459), (396, 500), (346, 536), (181, 516)]
    glyph = _drawn(
        f'g = font.glyph("A")\ng.contour({corners})\ng.simplify(tolerance=4)'
    )
    points = glyph.contours[0].points
    assert {(p.x, p.y) for p in points} <= set(corners)
    assert not any(p.incoming or p.outgoing for p in points)


def test_simplify_drops_points_along_a_straight_edge() -> None:
    corners = [(0, 0), (200, 1), (400, 0), (400, 300), (0, 300)]
    glyph = _drawn(f'g = font.glyph("A")\ng.contour({corners})\ng.simplify()')
    assert len(glyph.contours[0].points) == 4


def test_simplify_still_fits_curves_to_a_traced_outline() -> None:
    glyph = _drawn(
        'g = font.glyph("A")\n'
        "g.contour([(300 + 300 * math.cos(i * math.tau / 60), "
        "300 + 300 * math.sin(i * math.tau / 60)) for i in range(60)])\n"
        "g.simplify()"
    )
    points = glyph.contours[0].points
    assert len(points) <= 16
    assert any(p.incoming for p in points)


def test_copy_from_scales_from_a_chosen_origin() -> None:
    script = (
        'font.glyph("B").rect(100, 0, 200, 700)\n'
        'g = font.glyph("A")\ng.copy_from("B", scale_x=0.5, scale_y=0.5{})'
    )
    assert bounds(_drawn(script.format(""))) == (150, 175, 250, 525)
    assert bounds(_drawn(script.format(", origin=(0, 0)"))) == (50, 0, 150, 350)


def test_subtracting_a_copied_letter_keeps_its_hole() -> None:
    glyph = _drawn(
        'o = font.glyph("O")\no.rect(100, 100, 300, 300)\n'
        'o.rect(200, 200, 100, 100, role="counter")\n'
        'g = font.glyph("A")\ntag = g.rect(0, 0, 500, 500)\n'
        'g.subtract(tag, g.copy_from("O"))'
    )
    assert abs(ink_path(glyph.contours).area) == pytest.approx(
        500**2 - 300**2 + 100**2, abs=2
    )


def test_subtracting_a_lone_counter_still_cuts_solid() -> None:
    glyph = _drawn(
        'g = font.glyph("A")\ntag = g.rect(0, 0, 500, 500)\n'
        'g.subtract(tag, g.rect(100, 100, 200, 200, role="counter"))'
    )
    assert abs(ink_path(glyph.contours).area) == pytest.approx(210000, abs=2)


def test_scripts_read_points_and_draw_them_again() -> None:
    glyph = _drawn(
        'o = font.glyph("O")\no.ellipse(0, 0, 500, 700)\n'
        'g = font.glyph("A")\n'
        "for c in o.contours:\n"
        '    g.contour([(p[0] + 10, p[1], None, None) for p in c["points"]])\n'
        '    g.contour(c["points"], role=c["role"])\n'
        '    o.set_start_point(c["id"], c["point_ids"][1])'
    )
    assert bounds(Glyph(id="x", advance=1, contours=[glyph.contours[1]])) == (
        0,
        0,
        500,
        700,
    )


def test_component_takes_its_position_in_order() -> None:
    glyph = _drawn(
        'font.glyph("B").rect(0, 0, 100, 100)\nfont.glyph("A").component("B", 40, 60)'
    )
    assert (glyph.components[0].x, glyph.components[0].y) == (40, 60)


# Features


def _feature_family() -> Family:
    family = _family([_contour("a", L_SHAPE)], [_contour("a", BOLD_L)])
    family.glyphs.append(
        Glyph(id="L_big", name="L.big", advance=900, contours=[_contour("a", BOLD_L)])
    )
    family.masters[0].drawings["L_big"] = SourceDrawing(
        contours=[_contour("a", BOLD_L)], advance=900
    )
    return family


def test_scripts_read_and_extend_feature_code() -> None:
    add = 'font.add_features("feature dlig {{ sub L by {}; }} dlig;", name="big")'
    family, _ = _run(_feature_family(), 'font.set_features("# mine")')
    family, _ = _run(family, add.format("L.big"))
    family, printed = _run(family, add.format("L.big") + "\nprint(font.features)")
    assert printed[0].startswith("# mine")
    assert family.features_fea.count("feature dlig") == 1


def test_feature_mistakes_are_not_saved() -> None:
    with pytest.raises(ValueError, match="nothere"):
        _run(
            _feature_family(),
            'font.add_features("feature dlig { sub L by nothere; } dlig;")',
        )


def test_specimens_can_switch_features_on() -> None:
    family, _ = _run(
        _feature_family(),
        'font.add_features("feature dlig { sub L by L.big; } dlig;")',
    )
    off, _ = proofing.specimen_sheet(family, mode="text", text="L L")
    on, _ = proofing.specimen_sheet(
        family, mode="text", text="L L", features={"dlig": True}
    )
    assert on != off
    with pytest.raises(ValueError, match=r"no frac feature.*dlig"):
        proofing.specimen_sheet(family, mode="text", text="L", features={"frac": True})


def test_proof_features_accept_a_bare_tag() -> None:
    settings = ProofFeatures.model_validate({"kern": False, "frac": True, "ss04": True})
    assert settings.to_harfbuzz() == {
        "kern": False,
        "liga": True,
        "mark": True,
        "mkmk": True,
        "frac": True,
        "ss04": True,
    }
    with pytest.raises(ValueError, match="Extra inputs"):
        ProofFeatures.model_validate({"ligatures": True})


# Script limits


def test_large_lookups_and_long_loops_run() -> None:
    _, printed = _run(
        _family([_contour("a", L_SHAPE)], [_contour("a", BOLD_L)]),
        "table = {str(i): [i, i] for i in range(5000)}\n"
        'print("4999" in table, 7 in list(range(9000)))\n'
        "n = 0\nfor i in range(150000):\n    n = n + i * 2\nprint(n > 0)",
    )
    assert printed == ["True True", "True"]


def test_binary_check_reads_a_font_without_axes() -> None:
    family = _family([_contour("a", L_SHAPE)], [_contour("a", BOLD_L)])
    raw = designspace.compile_variable(family)
    with TTFont(BytesIO(raw)) as font:
        del font["fvar"]
        assert interpolation.scrambled_binary(font) == {}


# Through the MCP tools


def test_tools_report_the_problem_before_an_export_ships_it() -> None:
    pid = server.manage_project(action="create", name="Tools")["project_id"]
    script = f"""
for ch in "LI":
    font.glyph(ch, advance=520).contour({L_SHAPE})
bold = font.master("Bold", weight=700)
for ch in "LI":
    bold.glyph(ch, clear=True).contour({BOLD_L})
font.glyph("L").anchor("top", 60, 700)
font.add_features("feature dlig {{ sub L by I; }} dlig;")
"""
    done = server.run_glyph_script(pid, 0, "Draw", script, include_critique=False)
    assert any("attachment anchors" in w for w in done["warnings"])
    read = server.read_font(pid, features=True)
    assert "feature dlig" in read["features_fea"]
    assert "features_fea" not in server.read_font(pid)
    server.render_specimen(pid, mode="text", text="L", features={"dlig": True})
    with pytest.raises(ValueError, match="features needs mode"):
        server.render_specimen(pid, mode="review", features={"dlig": True})

    done = server.run_glyph_script(
        pid,
        done["revision"],
        "Repair",
        "font.fix_compatibility()",
        include_critique=False,
    )
    assert "warnings" not in done
    turned = server.store.read_document(pid).family.masters[0].drawings["L"]
    turned.contours[0].points = [
        p.model_copy(update={"id": q.id})
        for p, q in zip(
            turned.contours[0].points[3:] + turned.contours[0].points[:3],
            turned.contours[0].points,
            strict=True,
        )
    ]
    done = server.apply_edit(
        pid,
        done["revision"],
        "Turn",
        [
            {
                "op": "edit_source",
                "glyph": "L",
                "source": "Bold",
                "drawing": turned.model_dump(),
            }
        ],
    )
    report = server.validate_font(pid, format="variable_ttf", run_external=False)
    assert not report["ok"]
    with pytest.raises(ValueError, match="scramble between masters"):
        server.export_font(pid, format="variable_ttf")
