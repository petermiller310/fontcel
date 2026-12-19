from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

from .geometry_types import GridPoint
from .model import Contour, Family, Glyph, Point

SampleNode = tuple[int, int] | tuple[int, int, GridPoint | None, GridPoint | None]


def contour(
    tag: str,
    nodes: Sequence[SampleNode],
    role: Literal["outline", "counter"] = "outline",
) -> Contour:
    return Contour(
        id=tag,
        role=role,
        points=[
            Point(
                id=f"{tag}-{i}",
                x=x,
                y=y,
                incoming=handles[0] if handles else None,
                outgoing=handles[1] if len(handles) > 1 else None,
            )
            for i, (x, y, *handles) in enumerate(nodes)
        ],
    )


def starter() -> Family:
    a = Glyph(
        id="a",
        char="a",
        advance=570,
        contours=[
            contour(
                "a-body",
                [
                    (57, 379, (35, 430), (74, 334)),
                    (150, 363, (125, 325), (175, 396)),
                    (133, 425, (166, 419), (169, 473)),
                    (267, 473, (223, 481), (348, 473)),
                    (362, 335, (362, 435), None),
                    (362, 302),
                    (53, 125, (159, 271), (40, 34)),
                    (179, -8, (93, -8), (267, -8)),
                    (365, 82, (338, 38), (365, 23)),
                    (451, -6, (402, -6), (507, -6)),
                    (548, 45, (531, 19), None),
                    (533, 67),
                    (474, 55, (507, 50), (452, 59)),
                    (451, 110, (451, 80), None),
                    (451, 340),
                    (271, 514, (451, 458), (148, 514)),
                ],
            ),
            contour(
                "a-eye",
                [
                    (359, 267, None, (259, 247)),
                    (151, 133, (155, 210), (144, 79)),
                    (219, 54, (166, 54), (284, 54)),
                    (359, 122, (333, 90), None),
                ],
                "counter",
            ),
        ],
    )
    o = Glyph(
        id="o",
        char="o",
        advance=550,
        contours=[
            contour(
                "o-body",
                [
                    (275, 512, (125, 512), (419, 512)),
                    (517, 252, (517, 397), (517, 109)),
                    (273, -9, (411, -9), (122, -9)),
                    (33, 252, (33, 101), (33, 398)),
                ],
            ),
            contour(
                "o-eye",
                [
                    (257, 475, (359, 475), (171, 475)),
                    (134, 255, (132, 409), (136, 105)),
                    (290, 30, (191, 30), (379, 30)),
                    (415, 248, (421, 93), (409, 397)),
                ],
                "counter",
            ),
        ],
    )
    n = Glyph(
        id="n",
        char="n",
        advance=595,
        contours=[
            contour(
                "n-body",
                [
                    (28, 0),
                    (28, 26),
                    (83, 40),
                    (83, 438),
                    (28, 447),
                    (28, 470),
                    (167, 510),
                    (174, 510),
                    (174, 426),
                    (339, 510, (214, 475), (447, 510)),
                    (504, 348, (504, 462), None),
                    (504, 40),
                    (564, 26),
                    (564, 0),
                    (357, 0),
                    (357, 26),
                    (411, 40),
                    (411, 336),
                    (309, 441, (411, 416), (250, 441)),
                    (176, 390, (210, 423), None),
                    (176, 40),
                    (233, 26),
                    (233, 0),
                ],
            )
        ],
    )
    return Family(name="Forma", glyphs=[a, n, o])
