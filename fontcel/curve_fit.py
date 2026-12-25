from __future__ import annotations

import itertools
import math
from collections.abc import Sequence

import pathops
from fontTools.pens.basePen import decomposeQuadraticSegment

from .model import Contour, Point, SourceDrawing
from .precision import clean_contours, controls, insert_extrema

AXIS_SIN = math.sin(math.radians(1.5))
Seg = tuple[complex, complex | None, complex | None, complex]


def _dot(a: complex, b: complex) -> float:
    return a.real * b.real + a.imag * b.imag


def _unit(v: complex) -> complex:
    d = abs(v)
    return v / d if d > 1e-9 else 0j


def _snap(v: complex) -> complex:
    u = _unit(v)
    if abs(u.imag) <= AXIS_SIN and u:
        return complex(1.0 if u.real >= 0 else -1.0, 0.0)
    if abs(u.real) <= AXIS_SIN and u:
        return complex(0.0, 1.0 if u.imag >= 0 else -1.0)
    return u


def _cubic(p0: complex, p1: complex, p2: complex, p3: complex, t: float) -> complex:
    u = 1.0 - t
    return u**3 * p0 + 3 * u * u * t * p1 + 3 * u * t * t * p2 + t**3 * p3


def _fit_one(
    pts: Sequence[complex], u: Sequence[float], tl: complex, tr: complex
) -> tuple[complex, complex, complex, complex]:
    p0, p3 = pts[0], pts[-1]
    p0r, p0i, p3r, p3i = p0.real, p0.imag, p3.real, p3.imag
    tlr, tli, trr, tri = tl.real, tl.imag, tr.real, tr.imag
    c00 = c01 = c11 = x0 = x1 = 0.0
    for pt, t in zip(pts, u, strict=True):
        om = 1.0 - t
        om2 = om * om
        t2 = t * t
        b0 = om2 * om
        b1 = 3.0 * om2 * t
        b2 = 3.0 * om * t2
        b3 = t2 * t
        a1r, a1i = tlr * b1, tli * b1
        a2r, a2i = trr * b2, tri * b2
        c00 += a1r * a1r + a1i * a1i
        c01 += a1r * a2r + a1i * a2i
        c11 += a2r * a2r + a2i * a2i
        s0 = b0 + b1
        s3 = b2 + b3
        dr = pt.real - (p0r * s0 + p3r * s3)
        di = pt.imag - (p0i * s0 + p3i * s3)
        x0 += a1r * dr + a1i * di
        x1 += a2r * dr + a2i * di
    det = c00 * c11 - c01 * c01
    al = (x0 * c11 - x1 * c01) / det if abs(det) > 1e-9 else 0.0
    ar = (c00 * x1 - c01 * x0) / det if abs(det) > 1e-9 else 0.0
    chord = abs(p3 - p0)
    eps = 1e-6 * max(chord, 1.0)
    if al < eps or ar < eps or al > chord * 1.5 or ar > chord * 1.5:
        al = ar = chord / 3.0
    return p0, p0 + tl * al, p3 + tr * ar, p3


def _reparam(
    pts: Sequence[complex],
    u: Sequence[float],
    bez: tuple[complex, complex, complex, complex],
) -> list[float]:
    p0, p1, p2, p3 = bez
    p0r, p0i = p0.real, p0.imag
    p1r, p1i = p1.real, p1.imag
    p2r, p2i = p2.real, p2.imag
    p3r, p3i = p3.real, p3.imag
    q0r, q0i = 3.0 * (p1r - p0r), 3.0 * (p1i - p0i)
    q1r, q1i = 6.0 * (p2r - p1r), 6.0 * (p2i - p1i)
    q2r, q2i = 3.0 * (p3r - p2r), 3.0 * (p3i - p2i)
    r0r, r0i = 6.0 * (p2r - 2.0 * p1r + p0r), 6.0 * (p2i - 2.0 * p1i + p0i)
    r1r, r1i = 6.0 * (p3r - 2.0 * p2r + p1r), 6.0 * (p3i - 2.0 * p2i + p1i)
    out = [0.0]
    for pt, t in zip(pts[1:-1], u[1:-1], strict=True):
        om = 1.0 - t
        om2 = om * om
        t2 = t * t
        b0 = om2 * om
        b1 = 3.0 * om2 * t
        b2 = 3.0 * om * t2
        b3 = t2 * t
        dr = b0 * p0r + b1 * p1r + b2 * p2r + b3 * p3r - pt.real
        di = b0 * p0i + b1 * p1i + b2 * p2i + b3 * p3i - pt.imag
        d1r = om2 * q0r + om * t * q1r + t2 * q2r
        d1i = om2 * q0i + om * t * q1i + t2 * q2i
        d2r = om * r0r + t * r1r
        d2i = om * r0i + t * r1i
        den = d1r * d1r + d1i * d1i + dr * d2r + di * d2i
        if abs(den) > 1e-9:
            nt = t - (dr * d1r + di * d1i) / den
            out.append(1.0 if nt > 1.0 else 0.0 if nt < 0.0 else nt)
        else:
            out.append(t)
    out.append(1.0)
    return out


def _is_line(pts: Sequence[complex], tol: float) -> bool:
    p0, d = pts[0], pts[-1] - pts[0]
    length = abs(d)
    if length < 1e-6:
        return True
    return all(abs(((p - p0) * d.conjugate()).imag) / length <= tol for p in pts[1:-1])


def _fit_rec(
    pts: Sequence[complex], tl: complex, tr: complex, tol_sq: float, depth: int = 0
) -> list[Seg]:
    if len(pts) <= 2 or _is_line(pts, math.sqrt(tol_sq) * 0.5):
        return [(pts[0], None, None, pts[-1])]
    u = [0.0]
    for a, b in itertools.pairwise(pts):
        u.append(u[-1] + abs(b - a))
    total = u[-1]
    u = (
        [v / total for v in u]
        if total > 1e-9
        else [i / (len(pts) - 1) for i in range(len(pts))]
    )
    bez = _fit_one(pts, u, tl, tr)
    for step in range(5):
        errs = [abs(_cubic(*bez, u[i]) - pts[i]) ** 2 for i in range(1, len(pts) - 1)]
        max_sq = max(errs, default=0.0)
        split = errs.index(max_sq) + 1 if errs else len(pts) // 2
        if max_sq <= tol_sq:
            return [bez]
        if step == 4 or max_sq > tol_sq * 16.0:
            break
        u = _reparam(pts, u, bez)
        bez = _fit_one(pts, u, tl, tr)
    if depth >= 8 or split <= 0 or split >= len(pts) - 1:
        return [bez]
    center = _unit(
        _unit(pts[split - 1] - pts[split]) + _unit(pts[split] - pts[split + 1])
    )
    if not center:
        center = _unit(pts[split - 1] - pts[split + 1])
    return _fit_rec(pts[: split + 1], tl, center, tol_sq, depth + 1) + _fit_rec(
        pts[split:], -center, tr, tol_sq, depth + 1
    )


def _tangent_at(pts: Sequence[complex], start: bool, look: float = 5.0) -> complex:
    origin = pts[0] if start else pts[-1]
    chosen = pts[1] if start else pts[-2]
    for p in pts[1:] if start else reversed(pts[:-1]):
        chosen = p
        if abs(p - origin) >= look:
            break
    return _snap(chosen - origin)


def _neighbor(pts: Sequence[complex], i: int, step: int, window: float) -> complex:
    n, origin, dist, cur = len(pts), pts[i], 0.0, i
    for _ in range(n - 1):
        nxt = (cur + step) % n
        dist += abs(pts[nxt] - pts[cur])
        cur = nxt
        if dist >= window:
            break
    return _unit(pts[cur] - origin)


def _find_corners(pts: Sequence[complex], angle_deg: float) -> list[int]:
    n, thresh = len(pts), math.radians(angle_deg)
    angles = [
        math.acos(
            max(
                -1.0,
                min(1.0, _dot(-_neighbor(pts, i, -1, 5.0), _neighbor(pts, i, 1, 5.0))),
            )
        )
        for i in range(n)
    ]
    out: list[int] = []
    for i, a in enumerate(angles):
        if (
            a >= thresh
            and a >= angles[i - 1]
            and a >= angles[(i + 1) % n]
            and (not out or i - out[-1] > 1)
        ):
            out.append(i)
    return out


def _align_smooth(contour: Contour) -> None:
    pts, n = contour.points, len(contour.points)
    for i, node in enumerate(pts):
        if not node.smooth:
            continue
        p = complex(node.x, node.y)
        inc = complex(*node.incoming) if node.incoming else None
        out = complex(*node.outgoing) if node.outgoing else None
        lin, lout = (
            (abs(inc - p) if inc is not None else 0.0),
            (abs(out - p) if out is not None else 0.0),
        )
        if not (lin or lout):
            continue
        if inc is not None and out is not None and lin and lout:
            t = _snap(_unit(p - inc) + _unit(out - p))
            if not t:
                continue
        elif lin:
            nxt = pts[(i + 1) % n]
            t = _snap(complex(nxt.x, nxt.y) - p)
        else:
            prev = pts[i - 1]
            t = _snap(p - complex(prev.x, prev.y))
        if lin and (h := (round((p - t * lin).real), round((p - t * lin).imag))) != (
            node.x,
            node.y,
        ):
            node.incoming = h
        if lout and (h := (round((p + t * lout).real), round((p + t * lout).imag))) != (
            node.x,
            node.y,
        ):
            node.outgoing = h


def fit_closed_polyline(
    pts: Sequence[complex],
    *,
    role: str = "outline",
    contour_id: str | None = None,
    tolerance: float = 1.5,
    corner_angle: float = 38.0,
    insert_extrema_nodes: bool = True,
    forced_splits: Sequence[int] = (),
    tangent_out: dict[int, complex] | None = None,
    tangent_in: dict[int, complex] | None = None,
) -> Contour | None:
    ring: list[complex] = []
    idx_map: dict[int, int] = {}
    for orig_i, p in enumerate(pts):
        if not ring or abs(p - ring[-1]) > 0.25:
            idx_map[orig_i] = len(ring)
            ring.append(p)
        else:
            idx_map[orig_i] = len(ring) - 1
    if len(ring) > 1 and abs(ring[0] - ring[-1]) <= 0.25:
        dropped = len(ring) - 1
        ring.pop()
        for k, v in list(idx_map.items()):
            if v == dropped:
                idx_map[k] = 0
    if len(ring) < 3:
        return None
    mapped_forced: set[int] = {
        idx_map[i]
        for i in forced_splits
        if i in idx_map and 0 <= idx_map[i] < len(ring)
    }
    mapped_tout: dict[int, complex] = {}
    if tangent_out:
        for i, v in tangent_out.items():
            if i in idx_map and v:
                mapped_tout[idx_map[i]] = v
    mapped_tin: dict[int, complex] = {}
    if tangent_in:
        for i, v in tangent_in.items():
            if i in idx_map and v:
                mapped_tin[idx_map[i]] = v

    corners = _find_corners(ring, corner_angle)
    splits = sorted(set(corners) | mapped_forced)
    for key in (
        lambda i: ring[i].real,
        lambda i: -ring[i].real,
        lambda i: ring[i].imag,
        lambda i: -ring[i].imag,
    ):
        ei = min(range(len(ring)), key=key)
        if all(abs(ring[ei] - ring[s]) > 4.0 for s in splits):
            splits.append(ei)
    splits = sorted(splits) if len(splits) >= 2 else [0, len(ring) // 2]
    tol_sq = max(0.25, tolerance) ** 2
    segs: list[Seg] = []
    for idx, start in enumerate(splits):
        end = splits[(idx + 1) % len(splits)]
        sub = ring[start : end + 1] if end > start else ring[start:] + ring[: end + 1]
        tl = (
            _snap(mapped_tout[start])
            if start in mapped_tout
            else _tangent_at(sub, True)
        )
        tr = _snap(-mapped_tin[end]) if end in mapped_tin else _tangent_at(sub, False)
        segs.extend(_fit_rec(sub, tl, tr, tol_sq))
    # Merge adjacent collinear straight segments
    merged: list[Seg] = []
    for s in segs:
        if (
            merged
            and merged[-1][1] is None
            and merged[-1][2] is None
            and s[1] is None
            and s[2] is None
            and _is_line([merged[-1][0], merged[-1][3], s[3]], tolerance * 0.5)
        ):
            merged[-1] = (merged[-1][0], None, None, s[3])
        else:
            merged.append(s)
    if (
        len(merged) > 1
        and merged[0][1] is None
        and merged[0][2] is None
        and merged[-1][1] is None
        and merged[-1][2] is None
        and _is_line([merged[-1][0], merged[-1][3], merged[0][3]], tolerance * 0.5)
    ):
        merged[0] = (merged[-1][0], None, None, merged[0][3])
        merged.pop()
    if len(merged) < 2:
        return None
    corner_xy = {(round(ring[i].real), round(ring[i].imag)) for i in corners}
    nodes: list[Point] = []
    for s in merged:
        xy = (round(s[0].real), round(s[0].imag))
        ho = (round(s[1].real), round(s[1].imag)) if s[1] is not None else None
        nodes.append(Point(x=xy[0], y=xy[1], outgoing=None if ho == xy else ho))
    for i, s in enumerate(merged):
        nxt = nodes[(i + 1) % len(nodes)]
        hi = (round(s[2].real), round(s[2].imag)) if s[2] is not None else None
        nxt.incoming = None if hi == (nxt.x, nxt.y) else hi
    for p in nodes:
        if (p.x, p.y) not in corner_xy and (p.incoming or p.outgoing):
            p.smooth = True
    kwargs: dict[str, object] = {"role": role, "points": nodes}
    if contour_id is not None:
        kwargs["id"] = contour_id
    contour = Contour.model_validate(kwargs)
    temp = SourceDrawing.model_construct(contours=[contour])
    clean_contours(temp, [contour], extrema=False, degenerates=True)
    if not temp.contours or len(contour.points) < 2:
        return None
    _align_smooth(contour)
    if insert_extrema_nodes:
        while insert_extrema(contour):
            pass
    return contour


def _sample_seg(
    p0: complex, p1: complex | None, p2: complex | None, p3: complex, step: float
) -> list[complex]:
    if p1 is None and p2 is None:
        n = max(1, math.ceil(abs(p3 - p0) / step))
        return [p0 + (p3 - p0) * (k / n) for k in range(n)]
    c1, c2 = p1 or p0, p2 or p3
    n = max(4, min(128, math.ceil((abs(c1 - p0) + abs(c2 - c1) + abs(p3 - c2)) / step)))
    return [_cubic(p0, c1, c2, p3, k / n) for k in range(n)]


def _cubic_tangents(
    p0: complex, p1: complex, p2: complex, p3: complex
) -> tuple[complex, complex]:
    t0 = _unit(p1 - p0) or _unit(p2 - p0) or _unit(p3 - p0)
    t1 = _unit(p3 - p2) or _unit(p3 - p1) or _unit(p3 - p0)
    return t0, t1


def _collect_line_curve_splits(
    primitives: Sequence[tuple[str, list[complex], complex, complex, float]],
) -> tuple[list[complex], list[int], dict[int, complex], dict[int, complex]]:
    """Flatten primitives while preserving exact line-to-curve transitions and tangents."""
    has_curve = any(kind == "curve" for kind, *_ in primitives)
    pts: list[complex] = []
    forced_splits: list[int] = []
    tangent_out: dict[int, complex] = {}
    tangent_in: dict[int, complex] = {}
    n = len(primitives)
    if not n:
        return pts, forced_splits, tangent_out, tangent_in

    # Coalesce adjacent collinear straight runs so long stems don't lose line identity.
    merged: list[tuple[str, list[complex], complex, complex, float]] = []
    for prim in primitives:
        kind, samples, t0, t1, length = prim
        if (
            merged
            and merged[-1][0] == "line"
            and kind == "line"
            and _dot(merged[-1][3], t0) > 0.9995
        ):
            prev_samples = merged[-1][1]
            merged[-1] = (
                "line",
                prev_samples + samples,
                merged[-1][2],
                t1,
                merged[-1][4] + length,
            )
        else:
            merged.append(prim)
    if (
        len(merged) > 1
        and merged[0][0] == "line"
        and merged[-1][0] == "line"
        and _dot(merged[-1][3], merged[0][2]) > 0.9995
    ):
        merged[0] = (
            "line",
            merged[-1][1] + merged[0][1],
            merged[-1][2],
            merged[0][3],
            merged[-1][4] + merged[0][4],
        )
        merged.pop()

    m = len(merged)
    starts: list[int] = []
    for _kind, samples, _t0, _t1, _length in merged:
        starts.append(len(pts))
        pts.extend(samples)

    if has_curve:
        for i, (kind, _samples, t0, t1, length) in enumerate(merged):
            if kind != "line" or length < 4.0:
                continue
            start_idx = starts[i]
            end_idx = starts[(i + 1) % m]
            prev_kind, _, _, prev_t1, _ = merged[(i - 1) % m]
            next_kind, _, next_t0, _, _ = merged[(i + 1) % m]
            forced_splits.append(start_idx)
            forced_splits.append(end_idx)
            tangent_out[start_idx] = t0
            tangent_in[end_idx] = t1
            if prev_kind == "curve" and prev_t1:
                tangent_in[start_idx] = prev_t1
            if next_kind == "curve" and next_t0:
                tangent_out[end_idx] = next_t0

    return pts, forced_splits, tangent_out, tangent_in


def _bends(points: Sequence[complex]) -> list[float]:
    """Signed turn at each corner of a closed polygon, in radians."""
    turns = []
    for i, p in enumerate(points):
        before = p - points[i - 1]
        after = points[(i + 1) % len(points)] - p
        turns.append(math.atan2((before.conjugate() * after).imag, _dot(before, after)))
    return turns


def _flattened_curve(
    points: Sequence[complex], tolerance: float, corner_angle: float
) -> bool:
    """Whether some of the corners trace a curve instead of being drawn as corners.

    A traced curve turns the same way several times in a row, in steps so short
    that an arc through them stays on the edges. Drawn facets are longer: an arc
    would leave them, and fitting one adds stray handles at every corner.
    """
    turns, n = _bends(points), len(points)
    limit = math.radians(corner_angle)

    def follows(i: int) -> bool:
        a, b = turns[i], turns[(i + 1) % n]
        if a * b <= 0 or max(abs(a), abs(b)) >= limit:
            return False
        edge = abs(points[(i + 1) % n] - points[i])
        return edge * max(abs(a), abs(b)) / 8 <= 2 * tolerance

    run = 0
    for i in range(2 * n):
        run = run + 1 if follows(i % n) else 0
        if run >= 3:
            return True
    return False


def _drop_flat(points: Sequence[complex], tolerance: float) -> list[int]:
    """Corners of a closed polygon that matter at this tolerance, in order."""
    first = min(range(len(points)), key=lambda i: (points[i].real, points[i].imag))
    ring = [*range(first, len(points)), *range(first)]
    far = max(range(len(ring)), key=lambda k: abs(points[ring[k]] - points[first]))
    kept = {0, far}
    spans = [(0, far), (far, len(ring))]
    while spans:
        start, end = spans.pop()
        a, b = points[ring[start]], points[ring[end % len(ring)]]
        chord = b - a
        length = abs(chord)

        def gap(
            k: int, a: complex = a, chord: complex = chord, length: float = length
        ) -> float:
            offset = points[ring[k]] - a
            if length < 1e-9:
                return abs(offset)
            along = max(0.0, min(1.0, _dot(offset, chord) / length**2))
            return abs(offset - chord * along)

        if end - start < 2:
            continue
        split = max(range(start + 1, end), key=gap)
        if gap(split) > tolerance:
            kept.add(split)
            spans += [(start, split), (split, end)]
    return sorted(ring[k] for k in kept)


def simplify_contour(
    contour: Contour,
    *,
    tolerance: float = 1.5,
    corner_angle: float = 38.0,
    insert_extrema_nodes: bool = True,
) -> Contour:
    corners = [complex(p.x, p.y) for p in contour.points]
    if (
        contour.curve_type == "cubic"
        and len(corners) >= 3
        and not any(p.incoming or p.outgoing for p in contour.points)
        and not _flattened_curve(corners, tolerance, corner_angle)
    ):
        kept = _drop_flat(corners, tolerance)
        if len(kept) < 3:
            return contour
        return contour.model_copy(
            update={"points": [contour.points[i].model_copy() for i in kept]}
        )
    step = max(2.0, min(6.0, tolerance * 2.5))
    primitives: list[tuple[str, list[complex], complex, complex, float]] = []
    for i, a in enumerate(contour.points):
        b = contour.points[(i + 1) % len(contour.points)]
        p0, p1, p2, p3 = (complex(*v) for v in controls(a, b))
        is_c = bool(a.outgoing or b.incoming)
        if is_c:
            t0, t1 = _cubic_tangents(p0, p1, p2, p3)
            primitives.append(
                ("curve", _sample_seg(p0, p1, p2, p3, step), t0, t1, abs(p3 - p0))
            )
        else:
            d = abs(p3 - p0)
            if d > 1e-6:
                t = (p3 - p0) / d
                primitives.append(
                    ("line", _sample_seg(p0, None, None, p3, step), t, t, d)
                )
    pts, forced, tout, tin = _collect_line_curve_splits(primitives)
    return (
        fit_closed_polyline(
            pts,
            role=contour.role,
            contour_id=contour.id,
            tolerance=tolerance,
            corner_angle=corner_angle,
            insert_extrema_nodes=insert_extrema_nodes,
            forced_splits=forced,
            tangent_out=tout,
            tangent_in=tin,
        )
        or contour
    )


def fit_pathops(
    out: pathops.Path,
    *,
    tolerance: float = 1.0,
    corner_angle: float = 38.0,
    insert_extrema_nodes: bool = True,
) -> list[Contour]:
    step = max(2.0, min(5.0, tolerance * 2.5))
    result: list[Contour] = []
    for part in out.contours:
        primitives: list[tuple[str, list[complex], complex, complex, float]] = []
        cur = start = None
        for verb, args in part.segments:
            if verb == "moveTo":
                cur = start = complex(*args[0])
            elif verb == "lineTo" and cur is not None:
                end = complex(*args[0])
                d = abs(end - cur)
                if d > 1e-6:
                    t = (end - cur) / d
                    primitives.append(
                        ("line", _sample_seg(cur, None, None, end, step), t, t, d)
                    )
                cur = end
            elif verb == "curveTo" and cur is not None:
                c1, c2, end = complex(*args[0]), complex(*args[1]), complex(*args[2])
                t0, t1 = _cubic_tangents(cur, c1, c2, end)
                primitives.append(
                    (
                        "curve",
                        _sample_seg(cur, c1, c2, end, step),
                        t0,
                        t1,
                        abs(end - cur),
                    )
                )
                cur = end
            elif verb == "qCurveTo":
                segs = list(args)
                if segs[-1] is None:
                    cur = start = (complex(*segs[0]) + complex(*segs[-2])) / 2
                    segs = [*segs[:-1], (cur.real, cur.imag)]
                if cur is None:
                    continue
                for q_raw, end_raw in decomposeQuadraticSegment(tuple(segs)):
                    q, end = complex(*q_raw), complex(*end_raw)
                    c1, c2 = (cur + 2 * q) / 3, (end + 2 * q) / 3
                    t0, t1 = _cubic_tangents(cur, c1, c2, end)
                    primitives.append(
                        (
                            "curve",
                            _sample_seg(cur, c1, c2, end, step),
                            t0,
                            t1,
                            abs(end - cur),
                        )
                    )
                    cur = end
            elif (
                verb == "closePath"
                and cur is not None
                and start is not None
                and abs(start - cur) > 0.25
            ):
                d = abs(start - cur)
                t = (start - cur) / d
                primitives.append(
                    ("line", _sample_seg(cur, None, None, start, step), t, t, d)
                )
                cur = start
        pts, forced, tout, tin = _collect_line_curve_splits(primitives)
        if fitted := fit_closed_polyline(
            pts,
            role="counter" if part.clockwise else "outline",
            tolerance=tolerance,
            corner_angle=corner_angle,
            insert_extrema_nodes=insert_extrema_nodes,
            forced_splits=forced,
            tangent_out=tout,
            tangent_in=tin,
        ):
            result.append(fitted)
    return result
