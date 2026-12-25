from __future__ import annotations

import itertools
import math
from collections.abc import Callable, Iterable, Iterator, Sequence
from typing import Any, Literal

import pathops
from fontTools.pens.areaPen import AreaPen
from fontTools.pens.basePen import decomposeQuadraticSegment
from fontTools.pens.boundsPen import BoundsPen
from fontTools.pens.reverseContourPen import ReverseContourPen

from .geometry_types import XY, Bounds, Drawing, GridPoint, SegmentPen
from .model import (
    BooleanOp,
    Component,
    Contour,
    Family,
    Glyph,
    Point,
    by_id,
    uid,
)
from .model.operations import Transform


def _norm(v: float) -> int | float:
    return int(v) if isinstance(v, float) and v.is_integer() else v


def _pair(pt: XY) -> tuple[int | float, int | float]:
    return _norm(pt[0]), _norm(pt[1])


def draw(contour: Contour, pen: SegmentPen) -> None:
    pts = contour.points
    if not pts:
        return
    pen.moveTo((pts[0].x, pts[0].y))
    pairs = (
        itertools.pairwise(pts)
        if contour.open
        else zip(pts, pts[1:] + pts[:1], strict=True)
    )
    for a, b in pairs:
        if contour.curve_type == "quadratic" and b.offcurves:
            pen.qCurveTo(*b.offcurves, (b.x, b.y))
        elif a.outgoing or b.incoming:
            pen.curveTo(a.outgoing or (a.x, a.y), b.incoming or (b.x, b.y), (b.x, b.y))
        else:
            pen.lineTo((b.x, b.y))
    if contour.open:
        pen.endPath()
    else:
        pen.closePath()


def reverse_points(
    points: list[Point], *, open_path: bool = False, curve_type: str = "cubic"
) -> list[Point]:
    if len(points) < 2:
        return [p.model_copy(deep=True) for p in points]
    if curve_type == "quadratic":
        if open_path:
            rev = list(reversed(points))
            out: list[Point] = []
            for i, p in enumerate(rev):
                nxt_off = list(reversed(rev[i - 1].offcurves or [])) if i > 0 else None
                out.append(
                    p.model_copy(
                        update={
                            "incoming": None,
                            "outgoing": None,
                            "offcurves": nxt_off or None,
                        }
                    )
                )
            return out
        n = len(points)
        ordered_indices = [0, *range(n - 1, 0, -1)]
        result: list[Point] = []
        for idx_pos, orig_idx in enumerate(ordered_indices):
            p = points[orig_idx]
            prev_orig = points[ordered_indices[idx_pos - 1]]
            seg_off = list(reversed(prev_orig.offcurves or []))
            result.append(
                p.model_copy(
                    update={
                        "incoming": None,
                        "outgoing": None,
                        "offcurves": seg_off or None,
                    }
                )
            )
        return result
    ordered = (
        list(reversed(points)) if open_path else [points[0], *reversed(points[1:])]
    )
    return [
        p.model_copy(update={"incoming": p.outgoing, "outgoing": p.incoming})
        for p in ordered
    ]


def contour_area(contour: Contour) -> float:
    if contour.open:
        return 0.0
    area = AreaPen(None)
    draw(contour, area)
    return float(area.value)


def draw_wound(contour: Contour, pen: SegmentPen) -> None:
    if contour.open:
        return
    reverse = (contour_area(contour) > 0) != (contour.role == "outline")
    draw(contour, ReverseContourPen(pen) if reverse else pen)


_BOUNDS_CACHE: dict[tuple[Any, ...], Bounds | None] = {}
_BOUNDS_CACHE_MAX = 4096


def contour_bounds(contours: Iterable[Contour]) -> Bounds | None:
    items = contours if isinstance(contours, Sequence) else tuple(contours)
    if not items:
        return None
    key = contours_key(items)
    if key in _BOUNDS_CACHE:
        return _BOUNDS_CACHE[key]
    pen = BoundsPen(None)
    for contour in items:
        draw(contour, pen)
    result = pen.bounds
    if len(_BOUNDS_CACHE) >= _BOUNDS_CACHE_MAX:
        _BOUNDS_CACHE.clear()
    _BOUNDS_CACHE[key] = result
    return result


def node_bounds(points: Sequence[Point]) -> Bounds:
    return (
        min(p.x for p in points),
        min(p.y for p in points),
        max(p.x for p in points),
        max(p.y for p in points),
    )


def contour_measurements(glyph: Drawing) -> list[dict[str, Any]]:
    return [
        {
            "id": contour.id,
            "role": contour.role,
            "bounds": contour_bounds([contour]),
            "node_bounds": node_bounds(contour.points),
        }
        for contour in glyph.contours
    ]


def bounds(g: Drawing) -> Bounds:
    return contour_bounds(g.contours) or (0, 0, 0, 0)


def bearings(g: Drawing, ink_bounds: Bounds | None = None) -> GridPoint:
    left, _, right, _ = ink_bounds if ink_bounds is not None else bounds(g)
    return math.floor(left), round(g.advance) - math.ceil(right)


def map_point(p: Point, fn: Callable[[float, float], XY]) -> None:
    p.x, p.y = _pair(fn(p.x, p.y))
    for h in ("incoming", "outgoing"):
        if v := getattr(p, h):
            setattr(p, h, _pair(fn(*v)))
    if p.offcurves is not None:
        p.offcurves = [_pair(fn(ox, oy)) for ox, oy in p.offcurves]


def _apply_component_matrix(component: Component, x: float, y: float) -> XY:
    nx = component.xx * x + component.yx * y + component.x
    ny = component.xy * x + component.yy * y + component.y
    if component.is_translated_only:
        return _norm(nx), _norm(ny)
    return round(nx, 4), round(ny, 4)


def instance(
    source: Drawing, component: Component, detach: bool = False
) -> list[Contour]:
    result = []
    det = component.xx * component.yy - component.xy * component.yx
    dx, dy = component.x, component.y
    translate = component.is_translated_only

    def transform(x: float, y: float) -> XY:
        if translate:
            nx, ny = x + dx, y + dy
        else:
            nx, ny = _apply_component_matrix(component, x, y)
        if abs(nx) > 32768 or abs(ny) > 32768:
            raise ValueError("Component exceeds the glyph coordinate range.")
        return nx, ny

    for original in source.contours:
        # map_point replaces every mutable point field, including offcurves.
        c = original.model_copy(
            update={"points": [p.model_copy() for p in original.points]}
        )
        if detach:
            c.id = uid()
        for p in c.points:
            if detach:
                p.id = uid()
            map_point(p, transform)
        if det < 0 and not c.open:
            c.points = reverse_points(c.points, curve_type=c.curve_type)
        result.append(c)
    return result


def _align_drawing_components(
    drawings: dict[str, Drawing],
) -> None:
    for drawing in drawings.values():
        placed: dict[str, Component] = {}
        for c in drawing.components:
            if c.attach_to:
                base = placed.get(c.attach_to)
                if not base:
                    raise ValueError("Attached mark needs its base component first.")
                base_src = drawings.get(base.source)
                mark_src = drawings.get(c.source)
                if base_src is None or mark_src is None:
                    raise ValueError("Attached component source missing in drawing.")
                base_anchor = next(
                    (a for a in base_src.anchors if a.name == c.anchor), None
                )
                mark_anchor = next(
                    (a for a in mark_src.anchors if a.name == "_" + (c.anchor or "")),
                    None,
                )
                if not base_anchor or not mark_anchor:
                    raise ValueError("Attached components need matching anchors.")
                bx, by = _apply_component_matrix(base, base_anchor.x, base_anchor.y)
                mx = c.xx * mark_anchor.x + c.yx * mark_anchor.y
                my = c.xy * mark_anchor.x + c.yy * mark_anchor.y
                c.x = _norm(bx - mx)
                c.y = _norm(by - my)
            placed[c.id] = c


def align_components(f: Family) -> None:
    base_map: dict[str, Drawing] = {g.id: g for g in f.glyphs}
    _align_drawing_components(base_map)
    for m in f.masters:
        master_map: dict[str, Drawing] = {
            g.id: m.drawings.get(g.id, g) for g in f.glyphs
        }
        _align_drawing_components(master_map)


def resolved_drawings(
    drawings: dict[str, Drawing], glyph_ids: Iterable[str] | None = None
) -> dict[str, Drawing]:
    visiting: set[str] = set()
    expanded: dict[str, tuple[Drawing, int]] = {}

    def visit(gid: str) -> tuple[Drawing, int]:
        if gid in visiting:
            raise ValueError("Component cycle. A glyph cannot depend on itself.")
        cached = expanded.get(gid)
        if len(visiting) + (cached[1] if cached else 1) > 32:
            raise ValueError("Component nesting exceeds 32 levels.")
        if cached:
            return cached
        if gid not in drawings:
            raise ValueError(f"Unknown source glyph {gid}.")
        drawing = drawings[gid]
        visiting.add(gid)
        contours = list(drawing.contours)
        depth = 1
        for component in drawing.components:
            source, source_depth = visit(component.source)
            depth = max(depth, 1 + source_depth)
            if len(contours) + len(source.contours) > 8192:
                raise ValueError("Too many expanded contours.")
            contours.extend(instance(source, component))
        visiting.remove(gid)
        expanded[gid] = drawing.model_copy(update={"contours": contours}), depth
        return expanded[gid]

    return {
        gid: visit(gid)[0] for gid in (drawings if glyph_ids is None else glyph_ids)
    }


def resolved(f: Family, glyph_ids: Iterable[str] | None = None) -> dict[str, Glyph]:
    lookup: dict[str, Drawing] = {g.id: g for g in f.glyphs}
    out = resolved_drawings(lookup, glyph_ids)
    return {gid: d for gid, d in out.items() if isinstance(d, Glyph)}


def resolved_glyph(family: Family, glyph: Glyph) -> Glyph:
    return resolved(family, [glyph.id])[glyph.id] if glyph.components else glyph


def resolved_source(family: Family, source_id: str | None, glyph_id: str) -> Drawing:
    if source_id is None:
        return resolved_glyph(family, by_id(family.glyphs, glyph_id))
    master = by_id(family.masters, source_id)
    lookup: dict[str, Drawing] = {
        g.id: master.drawings.get(g.id, g) for g in family.glyphs
    }
    return resolved_drawings(lookup, [glyph_id])[glyph_id]


def transform(g: Drawing, op: Transform) -> None:
    contours = [by_id(g.contours, op.contour)] if op.contour else g.contours
    points = [p for c in contours for p in c.points]
    if op.points:
        points = [by_id(points, i) for i in dict.fromkeys(op.points)]
    if not points:
        raise ValueError("Select editable outlines, or detach a component first.")
    ox, oy = op.origin or (
        (min(p.x for p in points) + max(p.x for p in points)) / 2,
        (min(p.y for p in points) + max(p.y for p in points)) / 2,
    )
    a = math.radians(op.degrees)
    cosine, sine = math.cos(a), math.sin(a)
    shear = math.tan(math.radians(op.slant_degrees))
    do_round = op.round_coords

    def affine(x: float, y: float) -> XY:
        lx = (x - ox) * op.scale_x
        ly = (y - oy) * op.scale_y
        lx += shear * ly
        nx = ox + op.dx + lx * cosine - ly * sine
        ny = oy + op.dy + lx * sine + ly * cosine
        return (round(nx), round(ny)) if do_round else (round(nx, 4), round(ny, 4))

    for p in points:
        map_point(p, affine)
    if op.include_anchors and not op.contour and not op.points:
        for anchor in g.anchors:
            ax, ay = affine(anchor.x, anchor.y)
            anchor.x, anchor.y = _pair((ax, ay))


def slant_family(
    family: Family,
    degrees: float,
    *,
    reinsert_extrema: bool = False,
    optical_compensation: float = 0.0,
) -> None:
    rad = math.radians(degrees)
    shear = math.tan(rad)
    # Optical compensation counteracts diagonal thickening on sheared curves by
    # slightly narrowing horizontal coordinates (~cos(theta) blend).
    comp_x = 1.0 - optical_compensation * (1.0 - math.cos(rad)) * 0.5

    def slant(x: float, y: float) -> GridPoint:
        return round(x * comp_x + shear * y), round(y)

    drawings: list[Drawing] = list(family.glyphs)
    for master in family.masters:
        drawings.extend(master.drawings.values())
    for drawing in drawings:
        for contour in drawing.contours:
            for point in contour.points:
                map_point(point, slant)
        for item in [*drawing.anchors, *drawing.components]:
            item.x, item.y = slant(item.x, item.y)
    new_angle = max(-90.0, min(90.0, round(family.face_info.italic_angle - degrees, 2)))
    family.face_info.italic_angle = new_angle
    if abs(new_angle) > 0.01:
        family.face_info.is_oblique = True
    _ = reinsert_extrema


def solid_path(contours: Iterable[Contour]) -> pathops.Path:
    """The union of the shapes, ignoring which ones are holes."""
    total = pathops.Path()
    for contour in contours:
        if contour.open:
            continue
        shape = pathops.Path()
        draw(contour, shape.getPen())
        total = pathops.op(total, shape, pathops.PathOp.UNION)
    return total


def imported_roles(contours: Sequence[Contour]) -> list[Literal["outline", "counter"]]:
    """Outline or counter for each contour of an imported glyph, as a font fills it.

    Font renderers fill with the nonzero rule, so a contour nested in another is
    a hole only where it cancels the winding around it. Nesting alone does not
    make a counter: a crossbar drawn in the same direction as the stem it starts
    inside is ink, and labelling it a counter would cut it out on export.
    """
    roles: list[Literal["outline", "counter"]] = ["outline"] * len(contours)
    closed = [i for i, c in enumerate(contours) if not c.open]
    if len(closed) < 2:
        return roles
    shapes: dict[int, pathops.Path] = {}
    everything = pathops.Path()
    for i in closed:
        shape = pathops.Path()
        draw(contours[i], shape.getPen())
        shapes[i] = shape
        everything.addPath(shape)
    areas = {i: abs(shapes[i].area) for i in closed}
    for i in closed:
        start = contours[i].points[0]
        nested = any(
            areas[other] > areas[i] and shapes[other].contains((start.x, start.y))
            for other in closed
        )
        if not nested or areas[i] == 0:
            continue
        others = pathops.Path()
        for j in closed:
            if j != i:
                others.addPath(shapes[j])
        own = pathops.simplify(shapes[i])
        ink_without = abs(pathops.op(own, others, pathops.PathOp.INTERSECTION).area)
        ink_with = abs(pathops.op(own, everything, pathops.PathOp.INTERSECTION).area)
        if ink_without - ink_with > max(1.0, 1e-3 * areas[i]):
            roles[i] = "counter"
    return roles


def ink_path(contours: Sequence[Contour]) -> pathops.Path:
    """The visible ink of outlines and counters, as the editor and exports fill it.

    A counter that reaches past every outline has nothing to cut there, so that
    part stays empty rather than turning into ink.
    """
    closed = [c for c in contours if not c.open]
    if not closed:
        return pathops.Path()
    wound = pathops.Path()
    for contour in closed:
        draw_wound(contour, wound.getPen())
    return pathops.op(
        pathops.simplify(wound),
        solid_path(c for c in closed if c.role == "outline"),
        pathops.PathOp.INTERSECTION,
    )


def _overlap(a: pathops.Path, b: pathops.Path) -> float:
    return abs(pathops.op(a, b, pathops.PathOp.INTERSECTION).area)


def combined_ink_path(contours: Sequence[Contour]) -> pathops.Path:
    """Clean union of outlines minus unioned counters, preserving nested islands.

    Unlike raw nonzero winding (`ink_path`), overlapping outlines do not fill
    counters and overlapping counters do not invert back into ink.

    An outline inside a counter is an island one level deeper than the shape
    around it. Each level is its outlines minus the counters at that level or
    deeper, so a ring inside a ring keeps its own hole, while the counter around
    an island never cuts it.
    """
    closed = [c for c in contours if not c.open]
    outlines = [i for i, c in enumerate(closed) if c.role == "outline"]
    counters = [i for i, c in enumerate(closed) if c.role == "counter"]
    if not counters:
        return solid_path(closed)
    if not outlines:
        return pathops.Path()
    shapes = [solid_path([c]) for c in closed]
    areas = [abs(shape.area) for shape in shapes]
    owners: dict[int, list[int]] = {c: [] for c in counters}
    around: dict[int, list[int]] = {o: [] for o in outlines}
    crossed: dict[int, list[int]] = {}
    for o in outlines:
        if areas[o] <= 0:
            continue
        shared = {c: _overlap(shapes[o], shapes[c]) for c in counters}
        owned = [
            c
            for c in counters
            if 0 < areas[c] < areas[o] and shared[c] > 0.9 * areas[c]
        ]
        for c in owned:
            owners[c].append(o)
        around[o] = [
            c for c in counters if areas[o] < areas[c] and shared[c] > 0.95 * areas[o]
        ]
        if not owned:
            crossed[o] = [c for c in counters if c < o and shared[c] > 0]

    # Every step out, to a counter around an outline or an outline that owns a
    # counter, reaches a larger shape, so going by falling area settles each
    # shape's level before anything inside it needs it.
    level = dict.fromkeys(range(len(closed)), 0)
    for i in sorted(level, key=lambda i: -areas[i]):
        if i in owners:
            level[i] = max((level[o] for o in owners[i]), default=0)
        else:
            level[i] = max((level[c] + 1 for c in around[i]), default=0)

    # A shape drawn over a hole after it, and not a ring itself, is ink there.
    strokes = [
        o for o, over in crossed.items() if any(level[c] >= level[o] for c in over)
    ]
    ink = pathops.Path()
    for depth in sorted({level[o] for o in outlines}):
        layer = pathops.op(
            solid_path(
                closed[o] for o in outlines if level[o] == depth and o not in strokes
            ),
            solid_path(closed[c] for c in counters if level[c] >= depth),
            pathops.PathOp.DIFFERENCE,
        )
        ink = pathops.op(ink, layer, pathops.PathOp.UNION)
    if strokes:
        ink = pathops.op(
            ink, solid_path(closed[o] for o in strokes), pathops.PathOp.UNION
        )
    return ink


def _cutters(chosen: Sequence[Contour]) -> list[list[Contour]]:
    """Group each counter with the outline just before it that it is a hole in.

    `copy_from` and `ring` list an outline and then its counters, so cutting with
    a copied O keeps the O open. A counter that no earlier outline surrounds is
    a shape of its own and cuts solid.
    """
    groups: list[list[Contour]] = []
    for contour in chosen:
        if contour.role == "counter":
            shape = solid_path([contour])
            area = abs(shape.area)
            owner = next(
                (
                    group
                    for group in reversed(groups)
                    if group[0].role == "outline"
                    and abs((around := solid_path([group[0]])).area) > area > 0
                    and _overlap(shape, around) > 0.9 * area
                ),
                None,
            )
            if owner is not None:
                owner.append(contour)
                continue
        groups.append([contour])
    return groups


def boolean(g: Drawing, op: BooleanOp) -> dict[str, str | None]:
    """Combine contours. Returns where each contour ID that disappeared went."""
    label = g.id if isinstance(g, Glyph) else op.glyph
    chosen = (
        [by_id(g.contours, i) for i in op.contours]
        if op.contours
        else [c for c in g.contours if not c.open]
    )
    if not chosen:
        raise ValueError(f"Glyph {label!r} has no contours to combine yet.")
    if op.action not in ("remove_overlap", "union") and len(chosen) < 2:
        raise ValueError(
            f"{op.action} needs at least two contours. Glyph {label!r} has "
            f"{', '.join(c.id for c in g.contours)}. Use remove_overlap for one."
        )
    if op.action == "union" and len(chosen) < 2 and op.contours:
        raise ValueError(
            f"{op.action} needs at least two contours. Glyph {label!r} has "
            f"{', '.join(c.id for c in g.contours)}. Use remove_overlap for one."
        )
    ids = [c.id for c in chosen]
    if len(ids) != len(set(ids)):
        raise ValueError("List each contour ID once.")
    first = chosen[0]
    position = g.contours.index(first)
    hole = first.role == "counter" and (
        op.action not in ("remove_overlap", "union")
        or all(c.role == "counter" for c in chosen)
    )
    consumed = list(chosen)
    if op.action in ("remove_overlap", "union"):
        out = solid_path(chosen) if hole else combined_ink_path(chosen)
    else:
        base = solid_path([first])
        if not hole:
            holes = [
                c
                for c in g.contours
                if not c.open
                and c.role == "counter"
                and c.id not in ids
                and _overlap(solid_path([c]), base) > 0
            ]
            consumed += holes
            base = combined_ink_path([first, *holes])
        operation = {
            "subtract": pathops.PathOp.DIFFERENCE,
            "intersect": pathops.PathOp.INTERSECTION,
            "xor": pathops.PathOp.XOR,
        }[op.action]
        for cutter in _cutters(chosen[1:]):
            shape = combined_ink_path(cutter) if len(cutter) > 1 else solid_path(cutter)
            base = pathops.op(base, shape, operation)
        out = base
    result = path_contours(out, consumed)
    if hole:
        for contour in result:
            contour.role = "outline" if contour.role == "counter" else "counter"
    if not result:
        raise ValueError(
            f"{op.action} on {', '.join(ids)} would leave no ink. "
            "Check that the contours overlap and that the shape to keep is listed first."
        )
    gone = {c.id for c in consumed}
    kept = {c.id for c in g.contours if c.id not in gone}
    _name_pieces(result, consumed, kept, op.action)
    where = _destinations(result, consumed)
    before = [c for c in g.contours[:position] if c.id not in gone]
    after = [c for c in g.contours[position:] if c.id not in gone]
    g.contours = before + result + after
    return where


def _name_pieces(
    result: list[Contour], chosen: Sequence[Contour], taken: set[str], action: str
) -> None:
    shapes = {id(c): solid_path([c]) for c in result}
    used = set(taken)
    names: dict[int, str] = {}
    for index, source in enumerate(chosen):
        roles = {source.role}
        if index and action in ("subtract", "xor"):
            roles = {"counter"}
        shape = solid_path([source])
        scored = [
            (_overlap(shape, shapes[id(c)]), c)
            for c in result
            if id(c) not in names and (c.role in roles or (not index and not names))
        ]
        area, piece = max(
            scored, key=lambda s: (s[1].role in roles, s[0]), default=(0.0, None)
        )
        if piece is not None and (area > 0 or not index) and source.id not in used:
            names[id(piece)] = source.id
            used.add(source.id)
    for piece in result:
        if id(piece) not in names:
            stem = (
                f"{chosen[0].id[:52]}-{'hole' if piece.role == 'counter' else 'part'}"
            )
            number = 2
            while f"{stem}{number}" in used:
                number += 1
            names[id(piece)] = f"{stem}{number}"
            used.add(names[id(piece)])
    for piece in result:
        piece.id = names[id(piece)]


def _destinations(
    result: Sequence[Contour], chosen: Sequence[Contour]
) -> dict[str, str | None]:
    present = {c.id for c in result}
    where: dict[str, str | None] = {}
    for source in chosen:
        if source.id in present:
            continue
        shape = solid_path([source])
        area, target = max(
            ((_overlap(shape, solid_path([c])), c.id) for c in result),
            default=(0.0, None),
        )
        where[source.id] = target if area > 0 else None
    return where


def contours_key(contours: Sequence[Contour]) -> tuple[Any, ...]:
    """Hashable geometric key for a sequence of contours (used for per-glyph caches)."""
    return tuple(
        (
            c.role,
            c.open,
            c.curve_type,
            tuple(
                (
                    p.x,
                    p.y,
                    p.incoming,
                    p.outgoing,
                    tuple(p.offcurves) if p.offcurves else None,
                )
                for p in c.points
            ),
        )
        for c in contours
    )


def path_contours(
    out: pathops.Path,
    chosen: Sequence[Contour] = (),
    *,
    fast_ids: bool = False,
) -> list[Contour]:
    originals: dict[tuple[float, float], list[tuple[str, str]]] = {}
    if not fast_ids:
        for c in chosen:
            for p in c.points:
                originals.setdefault((round(p.x), round(p.y)), []).append((p.id, c.id))
    used: set[str] = set()
    result: list[Contour] = []
    pt_seq = 0
    c_seq = 0

    def coords(v: XY) -> GridPoint:
        return round(v[0]), round(v[1])

    def segments(part: pathops.Path) -> Iterator[tuple[str, tuple[XY, ...]]]:
        for verb, args in part.segments:
            if verb == "qCurveTo" and args[-1] is None:
                start = tuple(
                    (a + b) / 2 for a, b in zip(args[0], args[-2], strict=True)
                )
                yield "moveTo", (start,)
                args = (*args[:-1], start)
            if verb == "qCurveTo" and len(args) > 2:
                for quadratic in decomposeQuadraticSegment(args):
                    yield verb, quadratic
            else:
                yield verb, args

    for part in out.contours:
        points: list[Point] = []
        owners: list[str] = []
        for verb, args in segments(part):
            if verb == "closePath":
                continue
            end = coords(args[-1])
            finish = bool(points and end == (points[0].x, points[0].y))
            if finish:
                target = points[0]
            elif fast_ids:
                pt_seq += 1
                target = Point(id=f"p{pt_seq}", x=end[0], y=end[1])
            else:
                matches = originals.get(end, [])
                pid, owner = matches.pop(0) if matches else (uid(), None)
                if owner:
                    owners.append(owner)
                target = Point(id=pid, x=end[0], y=end[1])
            if verb == "curveTo":
                points[-1].outgoing = coords(args[0])
                target.incoming = coords(args[1])
            elif verb == "qCurveTo":
                start = points[-1]
                q = args[0]
                start.outgoing = coords(
                    ((start.x + 2 * q[0]) / 3, (start.y + 2 * q[1]) / 3)
                )
                target.incoming = coords(
                    ((target.x + 2 * q[0]) / 3, (target.y + 2 * q[1]) / 3)
                )
            if not finish:
                points.append(target)
        if len(points) < 2:
            continue
        role: Literal["outline", "counter"] = "counter" if part.clockwise else "outline"
        if fast_ids:
            c_seq += 1
            contour = Contour.model_construct(
                id=f"c{c_seq}",
                role=role,
                points=points,
                open=False,
                curve_type="cubic",
            )
        else:
            cid = next(
                (
                    v
                    for v in sorted(set(owners), key=lambda k: (-owners.count(k), k))
                    if v not in used
                ),
                uid(),
            )
            used.add(cid)
            contour = Contour(id=cid, role=role, points=points)
        mark_smooth(contour)
        result.append(contour)
    return result


def mark_smooth(contour: Contour, limit: float = 3.0) -> None:
    """Flag curve points whose two sides meet in a straight line."""
    points = contour.points
    if contour.open or contour.curve_type == "quadratic":
        return
    for i, p in enumerate(points):
        if not (p.incoming or p.outgoing):
            p.smooth = False
            continue
        before, after = points[i - 1], points[(i + 1) % len(points)]
        arrive = p.incoming or before.outgoing or (before.x, before.y)
        leave = p.outgoing or after.incoming or (after.x, after.y)
        ax, ay = p.x - arrive[0], p.y - arrive[1]
        bx, by = leave[0] - p.x, leave[1] - p.y
        turn = math.degrees(math.atan2(abs(ax * by - ay * bx), ax * bx + ay * by))
        shortest = min(math.hypot(ax, ay), math.hypot(bx, by))
        slack = math.degrees(math.atan2(0.75, shortest)) if shortest else 0.0
        p.smooth = shortest > 0 and turn <= max(limit, min(slack, 8.0))


def decompose_components(
    family: Family, drawing: Drawing, comp_id: str | None = None
) -> int:
    """Expand one or all components in a drawing into editable contours."""
    lookup: dict[str, Drawing] = {g.id: g for g in family.glyphs}
    targets = (
        [by_id(drawing.components, comp_id)]
        if comp_id is not None
        else list(drawing.components)
    )
    if not targets:
        return 0
    resolved_map = resolved_drawings(lookup, [c.source for c in targets])
    remove_ids = {c.id for c in targets}
    added = 0
    for comp in targets:
        src = resolved_map[comp.source]
        contours = instance(src, comp, detach=True)
        drawing.contours.extend(contours)
        added += len(contours)
    drawing.components = [c for c in drawing.components if c.id not in remove_ids]
    return added
