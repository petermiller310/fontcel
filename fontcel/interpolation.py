"""Find outlines that match on paper but scramble between masters.

Point counts, IDs and handles can all agree while point 0 sits on a different
corner in each master. Every master then looks right and every weight between
them collapses, so matching has to be judged on where the points are.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any, Literal

from fontTools.pens.recordingPen import DecomposingRecordingPen
from fontTools.ttLib import TTFont

from .geometry_types import XY, Drawing
from .model import Contour, Family

Reason = Literal["start point", "contour order", "collapses between masters"]
Ring = list[tuple[XY, ...]]

# A drawing whose points sit this close after fitting both boxes is matched.
_CLOSE = 0.06
# Another start or contour has to fit this much better to be called the right one.
_CLEARLY_BETTER = 0.6
# Ink left halfway, against what the two ends lead you to expect.
_COLLAPSED = 0.6
# Checking more drawings than this per glyph would take longer than it is worth.
_MOST_MASTERS = 64


def _ring(contour: Contour) -> Ring:
    """Each segment as its end point, then the controls that lead to it."""
    ring: Ring = []
    points = contour.points
    for i, p in enumerate(points):
        if contour.curve_type == "quadratic":
            ring.append(((p.x, p.y), *(p.offcurves or ())))
            continue
        before = points[i - 1]
        if before.outgoing or p.incoming:
            ring.append(
                (
                    (p.x, p.y),
                    before.outgoing or (before.x, before.y),
                    p.incoming or (p.x, p.y),
                )
            )
        else:
            ring.append(((p.x, p.y),))
    return ring


def _polygon(ring: Ring) -> list[XY]:
    return [xy for end, *controls in ring for xy in (*controls, end)]


def _area(polygon: Sequence[XY]) -> float:
    return (
        sum(
            a[0] * b[1] - b[0] * a[1]
            for a, b in zip(polygon, [*polygon[1:], *polygon[:1]], strict=True)
        )
        / 2
    )


def _fitted(ring: Ring, box: tuple[float, float, float, float]) -> list[XY]:
    left, bottom, width, height = box
    return [((end[0] - left) / width, (end[1] - bottom) / height) for end, *_ in ring]


def _box(rings: Sequence[Ring]) -> tuple[float, float, float, float]:
    xs = [end[0] for ring in rings for end, *_ in ring]
    ys = [end[1] for ring in rings for end, *_ in ring]
    return (
        min(xs),
        min(ys),
        max(1.0, max(xs) - min(xs)),
        max(1.0, max(ys) - min(ys)),
    )


def _distance(a: Sequence[XY], b: Sequence[XY], shift: int = 0) -> float:
    n = len(b)
    return (
        sum(
            math.hypot(p[0] - b[(i + shift) % n][0], p[1] - b[(i + shift) % n][1])
            for i, p in enumerate(a)
        )
        / n
    )


def _better_start(a: Ring, b: Ring) -> int:
    """How far to turn `b` so its points meet those of `a`; 0 when they already do."""
    left, right = _fitted(a, _box([a])), _fitted(b, _box([b]))
    here = _distance(left, right)
    if here <= _CLOSE:
        return 0
    shape = [len(part) for part in a]
    n = len(b)
    best, shift = min(
        (
            (_distance(left, right, shift), shift)
            for shift in range(1, n)
            if [len(b[(i + shift) % n]) for i in range(n)] == shape
        ),
        default=(here, 0),
    )
    return shift if best < here * _CLEARLY_BETTER else 0


def _swapped(base: Sequence[Ring], other: Sequence[Ring]) -> dict[int, int]:
    """Contours that trade places in the other master, with the one each fits."""
    if len(base) < 2:
        return {}
    boxes = _box(base), _box(other)

    def centre(ring: Ring, box: tuple[float, float, float, float]) -> tuple[float, ...]:
        points = _fitted(ring, box)
        xs, ys = [p[0] for p in points], [p[1] for p in points]
        return (
            (min(xs) + max(xs)) / 2,
            (min(ys) + max(ys)) / 2,
            max(xs) - min(xs),
            max(ys) - min(ys),
        )

    left = [centre(r, boxes[0]) for r in base]
    right = [centre(r, boxes[1]) for r in other]
    out: dict[int, int] = {}
    for i, a in enumerate(left):
        here = math.dist(a, right[i])
        if here <= 2 * _CLOSE:
            continue
        gains = [
            (
                (math.dist(a, b) + math.dist(left[j], right[i]))
                / (here + math.dist(left[j], right[j])),
                j,
            )
            for j, b in enumerate(right)
            if j != i and len(other[j]) == len(base[i])
        ]
        ratio, j = min(gains, default=(1.0, i))
        if ratio < _CLEARLY_BETTER:
            out[i] = j
    return out


def _collapses(a: Ring, b: Ring) -> bool:
    left, right = _polygon(a), _polygon(b)
    if len(left) != len(right):
        return False
    halfway = [
        ((p[0] + q[0]) / 2, (p[1] + q[1]) / 2) for p, q in zip(left, right, strict=True)
    ]
    ends = _area(left), _area(right)
    expected = math.sqrt(abs(ends[0] * ends[1]))
    if expected < 1 or (ends[0] > 0) != (ends[1] > 0):
        return False
    return _area(halfway) * math.copysign(1, ends[0]) < expected * _COLLAPSED


def _scrambled(base: Sequence[Ring], other: Sequence[Ring]) -> list[tuple[int, Reason]]:
    """Contours whose points do not travel to the matching place in `other`."""
    if len(base) != len(other):
        return []
    found: list[tuple[int, Reason]] = []
    swapped = set(_swapped(base, other))
    for i, (a, b) in enumerate(zip(base, other, strict=True)):
        if i in swapped:
            found.append((i, "contour order"))
        elif len(a) != len(b) or len(a) < 3:
            continue
        elif _better_start(a, b):
            found.append((i, "start point"))
        elif _collapses(a, b):
            found.append((i, "collapses between masters"))
    return found


def scrambled(base: Drawing, other: Drawing) -> list[tuple[str, Reason]]:
    """Closed contours, by ID, that would scramble between two master drawings."""
    if len(base.contours) != len(other.contours):
        return []
    pairs = [
        (a, b)
        for a, b in zip(base.contours, other.contours, strict=True)
        if not a.open and not b.open
    ]
    return [
        (pairs[i][0].id, reason)
        for i, reason in _scrambled(
            [_ring(a) for a, _ in pairs], [_ring(b) for _, b in pairs]
        )
    ]


def scrambled_glyphs(family: Family, glyph: str | None = None) -> list[dict[str, str]]:
    """Every glyph that would scramble between masters, as `compatibility` rows."""
    return [
        {"master": master.id, "glyph": g.id, "where": where, "reason": reason}
        for master in family.masters
        for g in family.glyphs
        if (glyph is None or g.id == glyph) and g.id in master.drawings
        for where, reason in scrambled(g, master.drawings[g.id])
    ]


def unscramble(base: Drawing, other: Drawing) -> bool:
    """Put the contours and start points of `other` in the order `base` uses.

    The shapes do not change. IDs stay with their position, because position is
    what masters are matched by.
    """
    if len(base.contours) != len(other.contours):
        return False
    changed = False
    for _ in base.contours:
        closed = [
            i
            for i, (a, b) in enumerate(zip(base.contours, other.contours, strict=True))
            if not a.open and not b.open
        ]
        trades = _swapped(
            [_ring(base.contours[i]) for i in closed],
            [_ring(other.contours[i]) for i in closed],
        )
        if not trades:
            break
        i, j = next(iter(trades.items()))
        _trade(other, closed[i], closed[j])
        changed = True
    for a, b in zip(base.contours, other.contours, strict=True):
        if a.open or b.open or len(a.points) != len(b.points) or len(a.points) < 3:
            continue
        if shift := _better_start(_ring(a), _ring(b)):
            ids = [p.id for p in b.points]
            b.points = b.points[shift:] + b.points[:shift]
            for p, pid in zip(b.points, ids, strict=True):
                p.id = pid
            changed = True
    return changed


def _trade(drawing: Drawing, i: int, j: int) -> None:
    a, b = drawing.contours[i], drawing.contours[j]
    drawing.contours[i], drawing.contours[j] = b, a
    a.id, b.id = b.id, a.id
    if len(a.points) == len(b.points):
        for p, q in zip(a.points, b.points, strict=True):
            p.id, q.id = q.id, p.id


def _binary_rings(glyphs: Any, name: str) -> list[Ring]:
    pen = DecomposingRecordingPen(glyphs)
    glyphs[name].draw(pen)
    rings: list[Ring] = []
    start: XY = (0, 0)
    for verb, args in pen.value:
        if verb == "moveTo":
            rings.append([])
            start = args[0]
        elif verb == "closePath":
            if rings and (not rings[-1] or rings[-1][-1][0] != start):
                rings[-1].append((start,))
        elif verb in ("lineTo", "curveTo", "qCurveTo"):
            if args[-1] is None:
                rings[-1].extend(((x, y),) for x, y in args[:-1])
                start = args[-2]
            else:
                rings[-1].append((args[-1], *args[:-1]))
    return [ring for ring in rings if ring]


def _masters(font: TTFont) -> list[dict[str, float]]:
    """Where the drawings behind a variable font sit, in normalized coordinates."""
    peaks: dict[tuple[tuple[str, float], ...], None] = {}
    if "gvar" in font:
        gvar: Any = font["gvar"]
        for variations in (gvar.variations or {}).values():
            for variation in variations:
                peaks[
                    tuple((tag, peak) for tag, (_, peak, _) in variation.axes.items())
                ] = None
    elif "CFF2" in font:
        cff2: Any = font["CFF2"]
        tags = [axis.axisTag for axis in _axes(font)]
        store = getattr(cff2.cff.topDictIndex[0], "VarStore", None)
        if store is not None:
            for region in store.otVarStore.VarRegionList.Region:
                peaks[
                    tuple(
                        (tag, axis.PeakCoord)
                        for tag, axis in zip(tags, region.VarRegionAxis, strict=True)
                    )
                ] = None
    found = [{tag: v for tag, v in peak if v} for peak in peaks]
    return [location for location in found if location][:_MOST_MASTERS]


def _axes(font: TTFont) -> list[Any]:
    fvar: Any = font["fvar"]
    return list(fvar.axes)


def _built_from(font: TTFont, name: str) -> set[str]:
    if "glyf" not in font:
        return set()
    glyf: Any = font["glyf"]
    glyph = glyf[name]
    return set(glyph.getComponentNames(glyf)) if glyph.isComposite() else set()


def scrambled_binary(font: TTFont) -> dict[str, list[Reason]]:
    """Glyphs of a compiled variable font that scramble along an axis, with why.

    A composite is left out when a glyph it is built from is already listed.
    """
    if "fvar" not in font:
        return {}
    default = font.getGlyphSet()
    others = [
        font.getGlyphSet(location=location, normalized=True)
        for location in _masters(font)
    ]
    found: dict[str, list[Reason]] = {}
    for name in font.getGlyphOrder():
        base = _binary_rings(default, name)
        reasons: set[Reason] = {
            reason
            for other in others
            for _, reason in _scrambled(base, _binary_rings(other, name))
        }
        if reasons:
            found[name] = sorted(reasons)
    return {
        name: reasons
        for name, reasons in found.items()
        if found.keys().isdisjoint(_built_from(font, name))
    }
