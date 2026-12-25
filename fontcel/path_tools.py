from __future__ import annotations

import itertools
import math
from collections.abc import Iterable, Sequence
from math import atan2, degrees, hypot, sqrt

import pathops
from fontTools.cu2qu import curve_to_quadratic
from fontTools.misc.bezierTools import splitCubicAtT
from fontTools.pens.basePen import decomposeQuadraticSegment

from . import curve_fit
from .drawing import (
    bounds,
    combined_ink_path,
    contour_area,
    draw,
    mark_smooth,
    path_contours,
    reverse_points,
    solid_path,
)
from .errors import NothingToDo
from .geometry_types import XY, Drawing
from .model import (
    Contour,
    ConvertCurves,
    Glyph,
    HarmonizeContour,
    KnifeCut,
    OffsetPath,
    Point,
    ReorderContours,
    ReverseContour,
    RoundCorners,
    RulerLine,
    SetStartPoint,
    by_id,
    uid,
)
from .precision import controls, measure


def direction(contour: Contour) -> str:
    val = contour_area(contour)
    return "counterclockwise" if val > 0 else "clockwise" if val < 0 else "degenerate"


def tangent(origin: Point, candidates: Iterable[XY], sign: int) -> XY | None:
    for x, y in candidates:
        dx, dy = sign * (x - origin.x), sign * (y - origin.y)
        length = hypot(dx, dy)
        if length:
            return dx / length, dy / length
    return None


def join(
    contour: Contour, index: int
) -> tuple[XY | None, XY | None, float | None, list[float]]:
    pts = contour.points
    a, p, b = pts[index - 1], pts[index], pts[(index + 1) % len(pts)]
    left = tangent(p, reversed(controls(a, p)[:3]), -1)
    right = tangent(p, controls(p, b)[1:], 1)
    angle = (
        degrees(
            atan2(
                abs(left[0] * right[1] - left[1] * right[0]),
                left[0] * right[0] + left[1] * right[1],
            )
        )
        if left and right
        else None
    )
    lengths = [
        hypot(h[0] - p.x, h[1] - p.y) if h else 0.0 for h in (p.incoming, p.outgoing)
    ]
    return left, right, angle, lengths


def _curvature_lengths(
    contour: Contour, index: int, tx: float, ty: float, lin: float, lout: float
) -> tuple[float, float]:
    """Solve G2 curvature continuity (kappa_L == kappa_R) while preserving total handle span."""
    pts = contour.points
    n = len(pts)
    prev_pt, node, next_pt = pts[index - 1], pts[index], pts[(index + 1) % n]
    c0 = prev_pt.outgoing or (prev_pt.x, prev_pt.y)
    c3 = next_pt.incoming or (next_pt.x, next_pt.y)
    nx, ny = -ty, tx
    dl = (c0[0] - node.x) * nx + (c0[1] - node.y) * ny
    dr = (c3[0] - node.x) * nx + (c3[1] - node.y) * ny
    if dl * dr <= 0 or abs(dl) < 1e-4 or abs(dr) < 1e-4:
        return lin, lout
    sl, sr = sqrt(abs(dl)), sqrt(abs(dr))
    total = lin + lout
    ratio = sl / (sl + sr)
    chord_l = hypot(node.x - prev_pt.x, node.y - prev_pt.y)
    chord_r = hypot(next_pt.x - node.x, next_pt.y - node.y)
    new_in = max(1.0, min(chord_l * 0.95, total * ratio))
    new_out = max(1.0, min(chord_r * 0.95, total * (1.0 - ratio)))
    return new_in, new_out


def _align_node(contour: Contour, index: int, mode: str) -> str | None:
    p = contour.points[index]
    left, right, _, (lin, lout) = join(contour, index)
    if left is None or right is None or not (lin or lout):
        return "Choose a join with a tangent and at least one nonzero handle."
    if mode in ("balance", "curvature") and not (lin and lout):
        return (
            "Handle balancing and curvature harmonization require two nonzero handles."
        )
    if lin and lout:
        tx, ty = left[0] + right[0], left[1] + right[1]
        length = hypot(tx, ty)
        if length < 1e-8:
            return "Opposing tangents form a cusp."
        tx, ty = tx / length, ty / length
        if mode == "balance":
            lin = lout = (lin + lout) / 2
        elif mode == "curvature":
            lin, lout = _curvature_lengths(contour, index, tx, ty, lin, lout)
    else:
        tx, ty = right if lin else left
    updates: dict[str, tuple[int, int]] = {}
    for key, distance, sign in (("incoming", lin, -1), ("outgoing", lout, 1)):
        if distance:
            handle = (
                round(p.x + sign * distance * tx),
                round(p.y + sign * distance * ty),
            )
            if handle == (p.x, p.y):
                return "Handle would collapse on the integer grid."
            updates[key] = handle
    for key, handle in updates.items():
        setattr(p, key, handle)
    p.smooth = True
    return None


def harmonize_contour(glyph: Drawing, op: HarmonizeContour) -> None:
    contours = [by_id(glyph.contours, op.contour)] if op.contour else glyph.contours
    changed = 0
    for contour in contours:
        if contour.open or contour.curve_type == "quadratic":
            continue
        for index in range(len(contour.points)):
            _, _, angle, (lin, lout) = join(contour, index)
            if angle is None:
                continue
            needs_g2 = (
                op.mode == "curvature"
                and lin > 0
                and lout > 0
                and angle <= op.max_angle
            )
            if (0.5 < angle <= op.max_angle or needs_g2) and _align_node(
                contour, index, op.mode
            ) is None:
                changed += 1
    if not changed:
        label = glyph.id if isinstance(glyph, Glyph) else op.glyph
        raise NothingToDo(
            f"Glyph {label!r} has no curved joins to fix between 0.5° and "
            f"{op.max_angle:g}°."
        )


def set_start_point(glyph: Drawing, op: SetStartPoint) -> None:
    contour = by_id(glyph.contours, op.contour)
    if contour.open:
        raise ValueError("Cannot rotate the start point of an open contour.")
    target = by_id(contour.points, op.point)
    idx = contour.points.index(target)
    if idx == 0:
        raise NothingToDo("Point is already the contour start point.")
    contour.points = contour.points[idx:] + contour.points[:idx]


def reverse_contour(glyph: Drawing, op: ReverseContour) -> None:
    targets = (
        [by_id(glyph.contours, op.contour)] if op.contour else list(glyph.contours)
    )
    if not targets:
        raise NothingToDo("Glyph has no contours to reverse.")
    for contour in targets:
        contour.points = reverse_points(
            contour.points, open_path=contour.open, curve_type=contour.curve_type
        )


def reorder_contours(glyph: Drawing, op: ReorderContours) -> None:
    if len(op.order) != len(glyph.contours) or set(op.order) != {
        c.id for c in glyph.contours
    }:
        raise ValueError("Contour order must list every contour ID exactly once.")
    by_cid = {c.id: c for c in glyph.contours}
    glyph.contours = [by_cid[cid] for cid in op.order]


def contour_to_quadratic(contour: Contour, max_error: float = 0.5) -> Contour:
    if contour.curve_type == "quadratic":
        return contour
    pts = contour.points
    if len(pts) < 2:
        return contour.model_copy(update={"curve_type": "quadratic"})
    new_points: list[Point] = []
    if contour.open:
        new_points.append(
            Point(id=pts[0].id, x=pts[0].x, y=pts[0].y, smooth=pts[0].smooth)
        )
        pairs = list(itertools.pairwise(pts))
    else:
        pairs = list(zip(pts, [*pts[1:], pts[0]], strict=True))
    seg_offcurves: list[list[tuple[int | float, int | float]] | None] = []
    for a, b in pairs:
        if a.outgoing or b.incoming:
            curve = controls(a, b)
            quad = curve_to_quadratic(curve, max_error)
            # curve_to_quadratic returns [p0, off1, ..., offk, p3]
            offs = [(round(p[0], 2), round(p[1], 2)) for p in quad[1:-1]]
            seg_offcurves.append(offs or None)
        else:
            seg_offcurves.append(None)
    if contour.open:
        for b, offs in zip(pts[1:], seg_offcurves, strict=True):
            new_points.append(
                Point(id=b.id, x=b.x, y=b.y, smooth=b.smooth, offcurves=offs)
            )
    else:
        # seg_offcurves[i] connects pts[i] -> pts[(i+1)%n], so it belongs on pts[(i+1)%n]
        n = len(pts)
        for i, p in enumerate(pts):
            new_points.append(
                Point(
                    id=p.id,
                    x=p.x,
                    y=p.y,
                    smooth=p.smooth,
                    offcurves=seg_offcurves[(i - 1) % n],
                )
            )
    return Contour(
        id=contour.id,
        role=contour.role,
        points=new_points,
        open=contour.open,
        curve_type="quadratic",
    )


def contour_to_cubic(contour: Contour) -> Contour:
    if contour.curve_type == "cubic":
        return contour
    pts = contour.points
    if len(pts) < 2:
        return contour.model_copy(update={"curve_type": "cubic"})
    out_pts: list[Point] = [
        Point(id=pts[0].id, x=pts[0].x, y=pts[0].y, smooth=pts[0].smooth)
    ]
    pairs = (
        list(itertools.pairwise(pts))
        if contour.open
        else list(zip(pts, [*pts[1:], pts[0]], strict=True))
    )
    for idx, (a, b) in enumerate(pairs):
        is_closing = not contour.open and idx == len(pairs) - 1
        if b.offcurves:
            quad_args = [*b.offcurves, (b.x, b.y)]
            decomposed = list(decomposeQuadraticSegment(tuple(quad_args)))
            cur_x, cur_y = float(a.x), float(a.y)
            for s_idx, (q_pt, end_pt) in enumerate(decomposed):
                c1 = (
                    round((cur_x + 2 * q_pt[0]) / 3),
                    round((cur_y + 2 * q_pt[1]) / 3),
                )
                c2 = (
                    round((end_pt[0] + 2 * q_pt[0]) / 3),
                    round((end_pt[1] + 2 * q_pt[1]) / 3),
                )
                out_pts[-1].outgoing = c1
                last_sub = s_idx == len(decomposed) - 1
                if last_sub and is_closing:
                    out_pts[0].incoming = c2
                elif last_sub:
                    out_pts.append(
                        Point(
                            id=b.id,
                            x=b.x,
                            y=b.y,
                            smooth=b.smooth,
                            incoming=c2,
                        )
                    )
                else:
                    out_pts.append(
                        Point(
                            x=round(end_pt[0]),
                            y=round(end_pt[1]),
                            smooth=True,
                            incoming=c2,
                        )
                    )
                cur_x, cur_y = float(end_pt[0]), float(end_pt[1])
        elif not is_closing:
            out_pts.append(Point(id=b.id, x=b.x, y=b.y, smooth=b.smooth))
    result = Contour(
        id=contour.id,
        role=contour.role,
        points=out_pts,
        open=contour.open,
        curve_type="cubic",
    )
    mark_smooth(result)
    return result


def convert_curves(glyph: Drawing, op: ConvertCurves) -> None:
    targets = (
        [by_id(glyph.contours, op.contour)] if op.contour else list(glyph.contours)
    )
    changed = False
    for contour in targets:
        if contour.curve_type == op.to:
            continue
        idx = glyph.contours.index(contour)
        glyph.contours[idx] = (
            contour_to_quadratic(contour, op.max_error)
            if op.to == "quadratic"
            else contour_to_cubic(contour)
        )
        changed = True
    if not changed:
        raise NothingToDo(f"Contours are already {op.to}.")


def _half_plane_poly(start: XY, end: XY, side: float, extent: float) -> pathops.Path:
    dx, dy = end[0] - start[0], end[1] - start[1]
    length = hypot(dx, dy)
    ux, uy = dx / length, dy / length
    nx, ny = -uy * side, ux * side
    p0 = (start[0] - ux * extent, start[1] - uy * extent)
    p1 = (end[0] + ux * extent, end[1] + uy * extent)
    p2 = (p1[0] + nx * extent, p1[1] + ny * extent)
    p3 = (p0[0] + nx * extent, p0[1] + ny * extent)
    pts = [p0, p1, p2, p3] if side > 0 else [p0, p3, p2, p1]
    poly = pathops.Path()
    poly.moveTo(*pts[0])
    for pt in pts[1:]:
        poly.lineTo(*pt)
    poly.close()
    return poly


def knife_cut(glyph: Drawing, op: KnifeCut) -> None:
    if op.start == op.end:
        raise ValueError("Knife cut needs two distinct endpoints.")
    closed = [c for c in glyph.contours if not c.open]
    if not closed:
        raise ValueError("Glyph has no closed contours to cut.")
    line = RulerLine(start=op.start, end=op.end)
    measured = measure(glyph, line)
    if not any(span["kind"] == "ink" for span in measured["spans"]):
        raise NothingToDo("Knife line does not cross any ink.")
    box = bounds(glyph)
    span_w = max(
        2000.0,
        hypot(box[2] - box[0], box[3] - box[1]) * 4.0,
        hypot(op.end[0] - op.start[0], op.end[1] - op.start[1]) * 4.0,
    )
    ink = combined_ink_path(closed)
    left_half = _half_plane_poly(op.start, op.end, 1.0, span_w)
    right_half = _half_plane_poly(op.start, op.end, -1.0, span_w)
    left_ink = pathops.op(ink, left_half, pathops.PathOp.INTERSECTION)
    right_ink = pathops.op(ink, right_half, pathops.PathOp.INTERSECTION)
    pieces = path_contours(left_ink) + path_contours(right_ink)
    if not pieces:
        raise NothingToDo("Knife cut left no contours.")
    open_kept = [c for c in glyph.contours if c.open]
    glyph.contours = open_kept + pieces


_MITER_LIMIT = 4.0


def _offset_ring(
    ring: list[XY], delta: float, *, clip: bool
) -> list[tuple[float, float]] | None:
    """Move every edge of a counterclockwise polygon outward and meet at corners.

    Repeated points move together. Returns None at a corner sharper than the
    miter limit, unless `clip` holds the corner at that limit.
    """
    n = len(ring)
    normals: list[XY] = []
    for i, (x0, y0) in enumerate(ring):
        x1, y1 = next(
            (p for k in range(1, n) if (p := ring[(i + k) % n]) != (x0, y0)), (x0, y0)
        )
        length = hypot(x1 - x0, y1 - y0)
        if not length:
            return None
        normals.append(((y1 - y0) / length, (x0 - x1) / length))
    out: list[tuple[float, float]] = []
    for i, (x, y) in enumerate(ring):
        k = i - 1
        while ring[k] == (x, y):
            k -= 1
        (ax, ay), (bx, by) = normals[k], normals[i]
        sx, sy = ax + bx, ay + by
        half = hypot(sx, sy) / 2
        grows = (ax * by - ay * bx) * delta > 0
        if grows and half < 1 / _MITER_LIMIT:
            if not clip:
                return None
            half = 1 / _MITER_LIMIT
        half = max(half, 1e-3)
        size = delta / (2 * half * half)
        out.append((x + sx * size, y + sy * size))
    return out


def _offset_points(
    targets: Sequence[Contour], ink: pathops.Path, op: OffsetPath
) -> list[list[Point]] | None:
    """Offset without adding, dropping or reordering points, or None if it can't.

    Handles move with the edges of their control polygon, so tangents hold and
    two weights offset from one drawing still match. Curves are close rather than
    exact, so they only take this path when keep_points asks for it.
    """
    curved = any(p.incoming or p.outgoing for c in targets for p in c.points)
    if any(c.curve_type != "cubic" or len(c.points) < 3 for c in targets) or (
        curved and not op.keep_points
    ):
        return None
    if len(list(ink.contours)) != len(targets):
        return None
    result: list[list[Point]] = []
    for contour in targets:
        area = contour_area(contour)
        if not area:
            return None
        ring: list[XY] = []
        for p in contour.points:
            ring += [h for h in (p.incoming, (p.x, p.y), p.outgoing) if h]
        turned = ring if area > 0 else ring[::-1]
        outward = op.delta if contour.role == "outline" else -op.delta
        moved = _offset_ring(turned, outward, clip=op.keep_points)
        if moved is None or _folds(turned, moved):
            return None
        places = iter(moved if area > 0 else moved[::-1])
        points = []
        for p in contour.points:
            spots = [
                None if at is None else tuple(round(v) for v in next(places))
                for at in (p.incoming, (p.x, p.y), p.outgoing)
            ]
            x, y = spots[1] or (p.x, p.y)
            points.append(
                p.model_copy(
                    update={"x": x, "y": y, "incoming": spots[0], "outgoing": spots[2]}
                )
            )
        shape = contour.model_copy(update={"points": points})
        solid = solid_path([shape])
        after = abs(contour_area(shape))
        if (
            len(list(solid.contours)) != 1
            or abs(abs(solid.area) - after) > 0.01 * after + 4
        ):
            return None
        result.append(points)
    return result


def _folds(before: Sequence[XY], after: Sequence[XY]) -> bool:
    """Whether any edge turned around, which means the offset ate it."""
    n = len(before)
    for i in range(n):
        j = (i + 1) % n
        ax, ay = before[j][0] - before[i][0], before[j][1] - before[i][1]
        bx, by = after[j][0] - after[i][0], after[j][1] - after[i][1]
        if (ax or ay) and ax * bx + ay * by <= 0:
            return True
    return False


def _keep_identity(targets: Sequence[Contour], results: Sequence[Contour]) -> None:
    """Give rebuilt contours the ID, direction and start of the ones they replace."""
    shapes = {c.id: solid_path([c]) for c in targets}
    free = list(targets)
    for contour in results:
        shape = solid_path([contour])
        source = max(
            (c for c in free if c.role == contour.role),
            key=lambda c: abs(
                pathops.op(shapes[c.id], shape, pathops.PathOp.INTERSECTION).area
            ),
            default=None,
        )
        if source is None:
            continue
        free.remove(source)
        contour.id = source.id
        if (contour_area(source) > 0) != (contour_area(contour) > 0):
            contour.points = reverse_points(contour.points)
        start = source.points[0]
        first = min(
            range(len(contour.points)),
            key=lambda i: hypot(
                contour.points[i].x - start.x, contour.points[i].y - start.y
            ),
        )
        contour.points = contour.points[first:] + contour.points[:first]


def offset_path(glyph: Drawing, op: OffsetPath) -> None:
    if abs(op.delta) < 1e-6:
        raise NothingToDo("Offset delta is 0.")
    targets = (
        [by_id(glyph.contours, op.contour)]
        if op.contour
        else [c for c in glyph.contours if not c.open]
    )
    if not targets:
        raise ValueError("Glyph has no closed contours to offset.")
    ink = combined_ink_path(targets)
    if op.keep_points or op.join == "miter":
        moved = _offset_points(targets, ink, op)
        if moved is not None:
            for contour, points in zip(targets, moved, strict=True):
                contour.points = points
            return
        if op.keep_points:
            raise ValueError(
                f"Offsetting by {op.delta:g} with keep_points would fold or merge a "
                "contour. Use a smaller delta, run remove_overlap first, or drop "
                "keep_points."
            )
    stroked = pathops.Path()
    for c in targets:
        draw(c, stroked.getPen())
    stroked.stroke(
        abs(op.delta) * 2.0,
        pathops.LineCap.ROUND_CAP,
        pathops.LineJoin[op.join.upper() + "_JOIN"],
        4,
    )
    stroked.convertConicsToQuads(0.25)
    stroked = pathops.simplify(stroked)
    out = pathops.op(
        ink,
        stroked,
        pathops.PathOp.UNION if op.delta > 0 else pathops.PathOp.DIFFERENCE,
    )
    if op.join != "round" and not any(
        p.incoming or p.outgoing or p.offcurves for c in targets for p in c.points
    ):
        fitted = [
            curve_fit.simplify_contour(c, tolerance=0.8) for c in path_contours(out)
        ]
    else:
        fitted = curve_fit.fit_pathops(out, tolerance=0.8, insert_extrema_nodes=True)
    if not fitted:
        raise ValueError("Offset collapsed the contour completely.")
    _keep_identity(targets, fitted)
    target_ids = {c.id for c in targets}
    pos = glyph.contours.index(targets[0])
    before = [c for c in glyph.contours[:pos] if c.id not in target_ids]
    after = [c for c in glyph.contours[pos:] if c.id not in target_ids]
    glyph.contours = before + fitted + after


def _lerp(a: XY, b: XY, t: float) -> XY:
    return a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t


def round_corners(glyph: Drawing, op: RoundCorners) -> None:
    targets = (
        [by_id(glyph.contours, op.contour)]
        if op.contour
        else [c for c in glyph.contours if not c.open and c.curve_type == "cubic"]
    )
    selected = set(op.points) if op.points else None
    changed = 0
    for contour in targets:
        pts = contour.points
        n = len(pts)
        if n < 3:
            continue
        new_pts: list[Point] = []
        for i, p in enumerate(pts):
            if p.smooth or (selected is not None and p.id not in selected):
                new_pts.append(p)
                continue
            prev_p = pts[(i - 1) % n]
            next_p = pts[(i + 1) % n]
            in_is_line = not (prev_p.outgoing or p.incoming)
            out_is_line = not (p.outgoing or next_p.incoming)
            if not (in_is_line and out_is_line):
                # Trim cubic segments near corner by small parameter fraction
                in_curve = controls(prev_p, p)
                out_curve = controls(p, next_p)
                len_in = hypot(p.x - prev_p.x, p.y - prev_p.y)
                len_out = hypot(next_p.x - p.x, next_p.y - p.y)
                if len_in < 4 or len_out < 4:
                    new_pts.append(p)
                    continue
                t_in = max(0.55, 1.0 - min(op.radius / len_in, 0.4))
                t_out = min(0.45, min(op.radius / len_out, 0.4))
                left_seg, _ = splitCubicAtT(*in_curve, t_in)
                _, right_seg = splitCubicAtT(*out_curve, t_out)
                tin = (round(left_seg[3][0]), round(left_seg[3][1]))
                tout = (round(right_seg[0][0]), round(right_seg[0][1]))
                c1 = _lerp(tin, (p.x, p.y), 0.55)
                c2 = _lerp(tout, (p.x, p.y), 0.55)
                new_pts.append(
                    Point(
                        id=uid(),
                        x=tin[0],
                        y=tin[1],
                        smooth=True,
                        incoming=(round(left_seg[2][0]), round(left_seg[2][1])),
                        outgoing=(round(c1[0]), round(c1[1])),
                    )
                )
                new_pts.append(
                    Point(
                        id=uid(),
                        x=tout[0],
                        y=tout[1],
                        smooth=True,
                        incoming=(round(c2[0]), round(c2[1])),
                        outgoing=(round(right_seg[1][0]), round(right_seg[1][1])),
                    )
                )
                changed += 1
                continue
            vx1, vy1 = prev_p.x - p.x, prev_p.y - p.y
            vx2, vy2 = next_p.x - p.x, next_p.y - p.y
            l1, l2 = hypot(vx1, vy1), hypot(vx2, vy2)
            if l1 < 2 or l2 < 2:
                new_pts.append(p)
                continue
            cos_a = max(-1.0, min(1.0, (vx1 * vx2 + vy1 * vy2) / (l1 * l2)))
            interior = math.acos(cos_a)
            if interior > math.radians(175) or interior < math.radians(5):
                new_pts.append(p)
                continue
            turn = math.pi - interior
            trim = min(
                op.radius / max(1e-6, math.tan(interior / 2)), l1 * 0.45, l2 * 0.45
            )
            if trim < 1.0:
                new_pts.append(p)
                continue
            tin_pt = (p.x + vx1 / l1 * trim, p.y + vy1 / l1 * trim)
            tout_pt = (p.x + vx2 / l2 * trim, p.y + vy2 / l2 * trim)
            arc_r = trim * math.tan(interior / 2)
            handle_len = (4.0 / 3.0) * math.tan(turn / 4.0) * arc_r
            h1 = (
                round(tin_pt[0] - vx1 / l1 * handle_len),
                round(tin_pt[1] - vy1 / l1 * handle_len),
            )
            h2 = (
                round(tout_pt[0] - vx2 / l2 * handle_len),
                round(tout_pt[1] - vy2 / l2 * handle_len),
            )
            new_pts.append(
                Point(
                    id=uid(),
                    x=round(tin_pt[0]),
                    y=round(tin_pt[1]),
                    smooth=True,
                    incoming=None,
                    outgoing=h1,
                )
            )
            new_pts.append(
                Point(
                    id=uid(),
                    x=round(tout_pt[0]),
                    y=round(tout_pt[1]),
                    smooth=True,
                    incoming=h2,
                    outgoing=None,
                )
            )
            changed += 1
        contour.points = new_pts
    if not changed:
        raise NothingToDo("No eligible corners found to round.")
