from __future__ import annotations

import itertools
import math
from collections.abc import Iterable, Iterator
from typing import Any, NotRequired, TypedDict

import pathops
from fontTools.misc.bezierTools import (
    calcCubicParameters,
    cubicPointAtT,
    solveCubic,
    solveQuadratic,
    splitCubicAtT,
)

from .drawing import contours_key, draw_wound
from .errors import NothingToDo
from .geometry_types import XY, Drawing, GridPoint
from .model import CleanOutline, Contour, Glyph, Point, RulerLine, by_id
from .model.operations import ShapeGeometry


def _superellipse_points(
    x: float, y: float, w: float, h: float, tension: float
) -> list[Point]:
    cx, cy = x + w / 2, y + h / 2
    rx, ry = w / 2, h / 2
    points: list[Point] = []
    for ux, uy in [(1, 0), (0, 1), (-1, 0), (0, -1)]:
        px, py = cx + ux * rx, cy + uy * ry
        dx, dy = -uy * rx * tension, ux * ry * tension
        points.append(
            Point(
                x=round(px),
                y=round(py),
                smooth=True,
                incoming=(round(px - dx), round(py - dy)),
                outgoing=(round(px + dx), round(py + dy)),
            )
        )
    return points


def add_shape(glyph: Drawing, op: ShapeGeometry) -> None:
    x, y, w, h = op.x, op.y, op.width, op.height
    if x + w > 32768 or y + h > 32768:
        raise ValueError("The shape exceeds glyph coordinates.")
    if op.shape == "rectangle":
        points = [
            Point(x=i, y=j) for i, j in [(x, y), (x + w, y), (x + w, y + h), (x, y + h)]
        ]
        glyph.contours.append(Contour(id=op.contour_id, role=op.role, points=points))
        return
    if op.shape == "ellipse":
        k = 4 * (math.sqrt(2) - 1) / 3
        points = _superellipse_points(x, y, w, h, k)
        glyph.contours.append(Contour(id=op.contour_id, role=op.role, points=points))
        return
    if op.shape == "superellipse":
        points = _superellipse_points(x, y, w, h, op.tension)
        glyph.contours.append(Contour(id=op.contour_id, role=op.role, points=points))
        return
    # ring: outer outline + inner counter with natural horizontal/vertical optical contrast
    stem_x = op.stem_x if op.stem_x is not None else max(1, round(min(w, h) * 0.16))
    stem_y = op.stem_y if op.stem_y is not None else max(1, round(stem_x * 0.88))
    inner_w = w - 2 * stem_x
    inner_h = h - 2 * stem_y
    if inner_w <= 2 or inner_h <= 2:
        raise ValueError("Ring stem_x/stem_y leaves no room for an inner counter.")
    outer = _superellipse_points(x, y, w, h, op.tension)
    inner_tension = max(0.55, op.tension - 0.03)
    inner = _superellipse_points(
        x + stem_x, y + stem_y, inner_w, inner_h, inner_tension
    )
    glyph.contours.append(Contour(id=op.contour_id, role="outline", points=outer))
    glyph.contours.append(Contour(id=op.counter_id, role="counter", points=inner))


def controls(a: Point, b: Point) -> tuple[XY, XY, XY, XY]:
    return ((a.x, a.y), a.outgoing or (a.x, a.y), b.incoming or (b.x, b.y), (b.x, b.y))


def extrema(curve: tuple[XY, XY, XY, XY]) -> list[float]:
    aa, bb, cc, _ = calcCubicParameters(*curve)
    roots = []
    for a, b, c in zip(aa, bb, cc, strict=True):
        for t in solveQuadratic(3 * a, 2 * b, c):
            if 0 < t < 1 and abs(6 * a * t + 2 * b) > 1e-7:
                pos = rounded(cubicPointAtT(*curve, t))
                if pos not in (curve[0], curve[-1]):
                    roots.append(t)
    roots.sort()
    return [t for i, t in enumerate(roots) if i == 0 or t - roots[i - 1] > 1e-7]


def rounded(p: XY) -> GridPoint:
    return round(p[0]), round(p[1])


def segments(c: Contour) -> Iterator[tuple[Point, Point]]:
    return zip(c.points, c.points[1:] + c.points[:1], strict=True)


def findings(contours: Iterable[Contour]) -> list[dict[str, Any]]:
    issues = []
    for c in contours:
        for a, b in segments(c):
            curve = controls(a, b)
            if len(set(curve)) == 1:
                issues.append(
                    {
                        "kind": "zero-length",
                        "contour": c.id,
                        "point": a.id,
                        "at": curve[0],
                    }
                )
            elif a.outgoing or b.incoming:
                for t in extrema(curve):
                    issues.append(
                        {
                            "kind": "extremum",
                            "contour": c.id,
                            "point": a.id,
                            "t": t,
                            "at": rounded(cubicPointAtT(*curve, t)),
                        }
                    )
    return issues


def insert_extrema(c: Contour) -> bool:
    nodes = []
    for a, b in list(segments(c)):
        nodes.append(a)
        if not (a.outgoing or b.incoming):
            continue
        curve = controls(a, b)
        ts = extrema(curve)
        if not ts:
            continue
        previous = a
        pieces = splitCubicAtT(*curve, *ts)
        for i, piece in enumerate(pieces):
            _, h1, h2, end = piece
            last = i == len(pieces) - 1
            if 0 < i < len(pieces) - 1 and len(set(map(rounded, piece))) == 1:
                continue
            node = b if last else Point(x=round(end[0]), y=round(end[1]), smooth=True)
            previous.outgoing = rounded(h1)
            node.incoming = rounded(h2)
            if not last:
                nodes.append(node)
            previous = node
    if len(nodes) == len(c.points):
        return False
    if len(nodes) > 16384:
        raise ValueError("Inserting extrema exceeds the 16384-point contour limit.")
    c.points = nodes
    return True


def clean(glyph: Drawing, op: CleanOutline) -> None:
    contours = (
        [by_id(glyph.contours, op.contour)] if op.contour else list(glyph.contours)
    )
    if not clean_contours(
        glyph, contours, extrema=op.extrema, degenerates=op.degenerates
    ):
        label = glyph.id if isinstance(glyph, Glyph) else op.glyph
        raise NothingToDo(f"Glyph {label!r} was already clean.")


def clean_contours(
    glyph: Drawing, contours: Iterable[Contour], *, extrema: bool, degenerates: bool
) -> bool:
    changed = False
    for c in contours:
        if degenerates:
            i = 0
            while len(c.points) > 1 and i < len(c.points):
                j = (i + 1) % len(c.points)
                a, b = c.points[i], c.points[j]
                if len(set(controls(a, b))) != 1:
                    i += 1
                    continue
                if len(c.points) == 2 and len(set(controls(b, a))) > 1:
                    first, second = splitCubicAtT(*controls(b, a), 0.5)
                    seam, mid = c.points
                    mid.x, mid.y = rounded(first[3])
                    seam.outgoing, mid.incoming = rounded(first[1]), rounded(first[2])
                    mid.outgoing, seam.incoming = rounded(second[1]), rounded(second[2])
                    changed = True
                    break
                if j:
                    a.outgoing = b.outgoing
                    del c.points[j]
                else:
                    b.incoming = a.incoming
                    del c.points[i]
                changed = True
            if len(c.points) < 2:
                glyph.contours.remove(c)
                continue
        if not extrema:
            continue
        while insert_extrema(c):
            changed = True
    return changed


RulerSpan = TypedDict(
    "RulerSpan", {"kind": str, "from": float, "to": float, "length": NotRequired[float]}
)


def _measure_with_path(
    glyph: Drawing, line: RulerLine, path: pathops.Path
) -> dict[str, Any]:
    x, y = line.start
    dx, dy = line.end[0] - x, line.end[1] - y
    length = math.hypot(dx, dy)
    ts = [0.0, 1.0]
    for c in glyph.contours:
        for a, b in segments(c):
            curve = controls(a, b)

            def cross(pt: XY) -> float:
                return (pt[0] - x) * dy - (pt[1] - y) * dx

            v0, v1, v2, v3 = map(cross, curve)
            if v0 == v1 == v2 == v3 == 0:
                intersections = [curve[0], curve[-1]]
            elif not a.outgoing and not b.incoming:
                intersections = []
                if v0 != v3:
                    t = v0 / (v0 - v3)
                    if 0 <= t <= 1:
                        intersections = [(a.x + t * (b.x - a.x), a.y + t * (b.y - a.y))]
            else:
                roots = solveCubic(
                    -v0 + 3 * v1 - 3 * v2 + v3,
                    3 * v0 - 6 * v1 + 3 * v2,
                    -3 * v0 + 3 * v1,
                    v0,
                )
                intersections = [
                    cubicPointAtT(*curve, min(1, max(0, t)))
                    for t in roots
                    if -1e-7 <= t <= 1 + 1e-7
                ]
            for px, py in intersections:
                t = ((px - x) * dx + (py - y) * dy) / length**2
                if 0 < t < 1:
                    ts.append(t)
    ordered = sorted(ts)
    spans: list[RulerSpan] = []
    for a, b in itertools.pairwise(ordered):
        if b - a < 1e-9:
            continue
        mid = (a + b) / 2
        kind = "ink" if path.contains((x + mid * dx, y + mid * dy)) else "space"
        if spans and spans[-1]["kind"] == kind:
            spans[-1]["to"] = b
        else:
            spans.append({"kind": kind, "from": a, "to": b})
    for span in spans:
        span["length"] = (span["to"] - span["from"]) * length
    return {"start": line.start, "end": line.end, "length": length, "spans": spans}


_GLYPH_PATH_CACHE: dict[tuple[Any, ...], pathops.Path] = {}
_GLYPH_PATH_CACHE_MAX = 2048


def glyph_path(glyph: Drawing) -> pathops.Path:
    if not glyph.contours:
        return pathops.Path()
    key = contours_key(glyph.contours)
    cached = _GLYPH_PATH_CACHE.get(key)
    if cached is not None:
        return cached
    path = pathops.Path()
    for c in glyph.contours:
        draw_wound(c, path.getPen())
    if len(_GLYPH_PATH_CACHE) >= _GLYPH_PATH_CACHE_MAX:
        _GLYPH_PATH_CACHE.clear()
    _GLYPH_PATH_CACHE[key] = path
    return path


def measure(
    glyph: Drawing, line: RulerLine, path: pathops.Path | None = None
) -> dict[str, Any]:
    return _measure_with_path(
        glyph, line, path if path is not None else glyph_path(glyph)
    )


def measure_lines(glyph: Drawing, lines: Iterable[RulerLine]) -> list[dict[str, Any]]:
    path = glyph_path(glyph)
    return [_measure_with_path(glyph, line, path) for line in lines]


def ink_spans(
    glyph: Drawing,
    start: XY,
    end: XY,
    path: pathops.Path | None = None,
) -> list[float]:
    line = RulerLine.model_construct(start=start, end=end)
    return [
        round(s["length"], 2)
        for s in measure(glyph, line, path=path)["spans"]
        if s["kind"] == "ink"
    ]
