"""Imported contours keep the ink a font renderer draws (nonzero fill).

Regression: an H whose crossbar starts inside a stem, drawn in the same
direction, was imported as stem + counter + stem, so overlap removal on export
cut the crossbar out (Playpen Sans rendered "H" as "I l").
"""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

import pathops
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.recordingPen import DecomposingRecordingPen
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont
from ufoLib2.objects import Glyph as UFOGlyph

from fontcel import font as fc_font, server, store, ufo
from fontcel.drawing import imported_roles
from fontcel.model import Contour, Point

Box = tuple[int, int, int, int]


def _clockwise(pen: TTGlyphPen, box: Box) -> None:
    """TrueType ink direction."""
    x0, y0, x1, y1 = box
    pen.moveTo((x0, y0))
    pen.lineTo((x0, y1))
    pen.lineTo((x1, y1))
    pen.lineTo((x1, y0))
    pen.closePath()


def _counter_clockwise(pen: TTGlyphPen, box: Box) -> None:
    """TrueType hole direction."""
    x0, y0, x1, y1 = box
    pen.moveTo((x0, y0))
    pen.lineTo((x1, y0))
    pen.lineTo((x1, y1))
    pen.lineTo((x0, y1))
    pen.closePath()


def _glyph(*parts: tuple[str, Box]) -> object:
    pen = TTGlyphPen(None)
    for direction, box in parts:
        (_clockwise if direction == "ink" else _counter_clockwise)(pen, box)
    return pen.glyph()


def _build_ttf(path: Path) -> None:
    glyphs = {
        ".notdef": _glyph(),
        "space": _glyph(),
        # Crossbar's first point (120, 350) lies inside the left stem.
        "H": _glyph(
            ("ink", (80, 0, 200, 780)),
            ("ink", (120, 350, 640, 450)),
            ("ink", (580, 0, 700, 780)),
        ),
        "O": _glyph(("ink", (60, 0, 660, 700)), ("hole", (180, 120, 540, 580))),
        # Ring with an island in its hole, as in a bullseye.
        "uni25C9": _glyph(
            ("ink", (40, 0, 760, 720)),
            ("hole", (140, 100, 660, 620)),
            ("ink", (300, 260, 500, 460)),
        ),
    }
    order = list(glyphs)
    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder(order)
    fb.setupCharacterMap({32: "space", ord("H"): "H", ord("O"): "O", 0x25C9: "uni25C9"})
    fb.setupGlyf(glyphs)
    fb.setupHorizontalMetrics(dict.fromkeys(order, (800, 0)))
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable({"familyName": "Role Probe", "styleName": "Regular"})
    fb.setupOS2(
        sTypoAscender=800, sTypoDescender=-200, usWinAscent=800, usWinDescent=200
    )
    fb.setupPost()
    fb.save(str(path))


def _ink(font: TTFont, char: str) -> pathops.Path:
    gs = font.getGlyphSet()
    rec = DecomposingRecordingPen(gs)
    cmap = font.getBestCmap()
    assert cmap is not None
    gs[cmap[ord(char)]].draw(rec)
    path = pathops.Path()
    rec.replay(path.getPen())
    return pathops.simplify(path)


def test_imported_ttf_roles_follow_winding_and_export_keeps_crossbar(
    tmp_path: Path,
) -> None:
    source = tmp_path / "role-probe.ttf"
    _build_ttf(source)
    pid = server.manage_project(action="import", path=str(source))["project_id"]
    doc = store.read_document(pid)
    by_char = {g.char: g for g in doc.family.glyphs}

    assert [c.role for c in by_char["H"].contours] == ["outline"] * 3
    assert [c.role for c in by_char["O"].contours] == ["outline", "counter"]
    assert [c.role for c in by_char["\u25c9"].contours] == [
        "outline",
        "counter",
        "outline",
    ]

    src = TTFont(source)
    for fmt in ("otf", "ttf"):
        out = TTFont(BytesIO(fc_font.font_bytes(doc.family, fmt)))
        h = _ink(out, "H")
        assert h.contains((390, 400)), f"{fmt} H lost its crossbar"
        for char in ("H", "O", "\u25c9"):
            lost = pathops.op(_ink(src, char), _ink(out, char), pathops.PathOp.XOR)
            assert abs(lost.area) < 1, f"{fmt} {char!r} ink differs by {lost.area}"
        assert not _ink(out, "O").contains((360, 350)), f"{fmt} O filled its counter"


def _rect(box: Box, *, clockwise: bool) -> Contour:
    x0, y0, x1, y1 = box
    corners = [(x0, y0), (x0, y1), (x1, y1), (x1, y0)]
    if not clockwise:
        corners = [corners[0], *reversed(corners[1:])]
    return Contour(points=[Point(x=x, y=y) for x, y in corners])


def test_imported_roles_same_direction_nesting_is_ink_not_a_hole() -> None:
    # Same-direction nested contour fills under nonzero, so it is ink, not a counter
    # (shared by the TTF/OTF and UFO importers).
    assert imported_roles(
        [
            _rect((0, 0, 600, 600), clockwise=True),
            _rect((100, 100, 500, 500), clockwise=True),
        ]
    ) == ["outline", "outline"]
    assert imported_roles(
        [
            _rect((0, 0, 600, 600), clockwise=True),
            _rect((100, 100, 500, 500), clockwise=False),
        ]
    ) == ["outline", "counter"]


def test_external_ufo_crossbar_and_explicit_roles() -> None:
    glyph = UFOGlyph()
    pen = glyph.getPen()
    for x0, y0, x1, y1 in ((80, 0, 200, 780), (120, 350, 640, 450), (580, 0, 700, 780)):
        pen.moveTo((x0, y0))
        pen.lineTo((x0, y1))
        pen.lineTo((x1, y1))
        pen.lineTo((x1, y0))
        pen.closePath()
    assert [c.role for c in ufo.read_drawing(glyph, {})["contours"]] == ["outline"] * 3
    glyph.contours[1].identifier = "bar"
    glyph.lib[ufo.NS + "roles"] = {"bar": "counter"}
    assert ufo.read_drawing(glyph, {})["contours"][1].role == "counter"
