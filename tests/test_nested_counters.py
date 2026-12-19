"""Rings inside the counters of other rings keep their own holes."""

from __future__ import annotations

from io import BytesIO
from itertools import permutations

import pathops
import pytest
from fontTools.ttLib import TTFont

from fontcel import drawing, font, script_engine
from fontcel.model import Contour, Family, Glyph

NESTED_HEXAGONS = """
z = font.glyph("0", advance=800)
def hexagon(r):
    return [(400 + r, 350), (400 + r / 2, 350 + r * 0.866),
            (400 - r / 2, 350 + r * 0.866), (400 - r, 350),
            (400 - r / 2, 350 - r * 0.866), (400 + r / 2, 350 - r * 0.866),
            (400 + r, 350)]
z.stroke(hexagon(330), 40, join="miter")
z.stroke(hexagon(170), 40, join="miter")
"""


def draw_zero(script: str) -> Glyph:
    family, _, _ = script_engine.interpret(
        Family(name="Nested", glyphs=[Glyph(id="H", char="H")]), script
    )
    return next(g for g in family.glyphs if g.char == "0")


def box(
    name: str, x0: int, y0: int, x1: int, y1: int, role: str = "outline"
) -> Contour:
    return Contour.model_validate(
        {
            "id": name,
            "role": role,
            "points": [
                {"x": x, "y": y} for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))
            ],
        }
    )


def square(inset: int, role: str = "outline") -> Contour:
    """A square centred on (500, 500), `inset` units in from a 1000 unit one."""
    return box(f"s{inset}", inset, inset, 1000 - inset, 1000 - inset, role)


def nested_squares(rings: int) -> list[Contour]:
    """Concentric square rings, each 50 units thick and 50 units apart."""
    return [square(50 * i, "counter" if i % 2 else "outline") for i in range(2 * rings)]


def ring_area(rings: int) -> int:
    sides = [1000 - 100 * i for i in range(2 * rings)]
    return sum(s * s * (-1 if i % 2 else 1) for i, s in enumerate(sides))


def area(contours: list[Contour]) -> float:
    return abs(drawing.combined_ink_path(contours).area)


def has_ink(contours: list[Contour], x: float, y: float) -> bool:
    """Whether a small square around the point is inked."""
    probe = drawing.solid_path(
        [box("probe", round(x) - 2, round(y) - 2, round(x) + 2, round(y) + 2)]
    )
    path = drawing.combined_ink_path(contours)
    hit = abs(pathops.op(path, probe, pathops.PathOp.INTERSECTION).area)
    assert hit == pytest.approx(0) or hit == pytest.approx(16)
    return hit > 8


def test_remove_overlap_keeps_the_hole_of_a_ring_inside_a_ring() -> None:
    before = draw_zero(NESTED_HEXAGONS)
    after = draw_zero(NESTED_HEXAGONS + "z.remove_overlap()\n")
    assert [c.role for c in before.contours] == ["outline", "counter"] * 2
    assert sorted(c.role for c in after.contours) == ["counter"] * 2 + ["outline"] * 2
    assert abs(drawing.ink_path(after.contours).area) == pytest.approx(
        abs(drawing.ink_path(before.contours).area), rel=0.01
    )


@pytest.mark.parametrize("fmt", ["otf", "ttf"])
def test_export_keeps_the_hole_of_a_ring_inside_a_ring(fmt: str) -> None:
    zero = draw_zero(NESTED_HEXAGONS)
    family = Family(name="Nested", glyphs=[zero])
    data = font.font_bytes(family, fmt, remove_overlap=True)
    with TTFont(BytesIO(data)) as tt:
        glyphs = tt.getGlyphSet()
        path = pathops.Path()
        cmap = tt.getBestCmap()
        assert cmap is not None
        glyphs[cmap[ord("0")]].draw(path.getPen(glyphSet=glyphs))
    assert len(list(path.contours)) == 4
    # Nonzero winding, as a renderer fills it.
    filled = pathops.simplify(path)
    assert not filled.contains((400, 350))
    assert abs(filled.area) == pytest.approx(
        abs(drawing.ink_path(zero.contours).area), rel=0.01
    )


@pytest.mark.parametrize("rings", [1, 2, 3, 4])
def test_rings_keep_their_holes_at_any_depth(rings: int) -> None:
    assert area(nested_squares(rings)) == pytest.approx(ring_area(rings))


def test_nested_rings_do_not_depend_on_contour_order() -> None:
    for order in permutations(nested_squares(2)):
        assert area(list(order)) == pytest.approx(ring_area(2))


def test_a_dot_inside_the_inner_ring_stays_ink() -> None:
    contours = [*nested_squares(2), square(400)]
    assert area(contours) == pytest.approx(ring_area(2) + 200 * 200)


def test_overlapping_inner_rings_do_not_fill_each_others_holes() -> None:
    contours = [
        square(0),
        square(50, "counter"),
        box("a", 100, 300, 600, 700),
        box("a-hole", 150, 350, 550, 650, "counter"),
        box("b", 400, 300, 900, 700),
        box("b-hole", 450, 350, 850, 650, "counter"),
    ]
    union = 800 * 400 - 700 * 300
    assert area(contours) == pytest.approx(1000 * 1000 - 900 * 900 + union)


def test_a_bar_added_last_crosses_every_hole() -> None:
    for x0, x1 in ((0, 1000), (60, 940), (120, 880)):
        contours = [*nested_squares(2), box("bar", x0, 480, x1, 520)]
        assert has_ink(contours, 500, 500), (x0, x1)
        assert not has_ink(contours, 500, 600), (x0, x1)


def test_an_inner_counter_cuts_a_nested_bar_drawn_before_it() -> None:
    outer, hole, inner, inner_hole = nested_squares(2)
    contours = [outer, hole, inner, box("bar", 120, 480, 880, 520), inner_hole]
    assert not has_ink(contours, 500, 500)


def test_a_solid_island_is_not_cut_by_a_counter_of_the_shape_around_it() -> None:
    contours = [
        square(0),
        square(100, "counter"),
        box("island", 300, 300, 700, 700),
        box("notch", 650, 450, 950, 550, "counter"),
    ]
    assert has_ink(contours, 675, 500)
    assert not has_ink(contours, 800, 500)
