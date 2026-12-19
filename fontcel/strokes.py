from __future__ import annotations

import itertools
import math

import pathops

from . import curve_fit
from .drawing import path_contours
from .model import Contour, Point, Stroke
from .precision import controls


def _nib(normal: complex, a: float, b: float, rot: complex) -> complex:
    local = normal * rot.conjugate()
    h = math.hypot(a * local.real, b * local.imag)
    if h < 1e-9:
        return 0j
    return complex(a * a * local.real / h, b * b * local.imag / h) * rot


def _poly(path: pathops.Path, pts: list[complex]) -> None:
    if len(pts) < 3:
        return
    area = sum(
        (a.conjugate() * b).imag for a, b in zip(pts, [*pts[1:], pts[0]], strict=True)
    )
    if abs(area) < 1e-4:
        return
    ordered = pts if area > 0 else list(reversed(pts))
    path.moveTo(ordered[0].real, ordered[0].imag)
    for p in ordered[1:]:
        path.lineTo(p.real, p.imag)
    path.close()


_CIRCLE_KAPPA = 0.5522847498307936


def _ellipse(
    path: pathops.Path, center: complex, a: float, b: float, rot: complex
) -> None:
    if a < 1e-4 or b < 1e-4:
        return
    u = complex(a, 0.0) * rot
    v = complex(0.0, b) * rot
    ku = u * _CIRCLE_KAPPA
    kv = v * _CIRCLE_KAPPA
    p0 = center + u
    p1 = center + v
    p2 = center - u
    p3 = center - v
    path.moveTo(p0.real, p0.imag)
    path.cubicTo(
        (p0 + kv).real, (p0 + kv).imag, (p1 + ku).real, (p1 + ku).imag, p1.real, p1.imag
    )
    path.cubicTo(
        (p1 - ku).real, (p1 - ku).imag, (p2 + kv).real, (p2 + kv).imag, p2.real, p2.imag
    )
    path.cubicTo(
        (p2 - kv).real, (p2 - kv).imag, (p3 - ku).real, (p3 - ku).imag, p3.real, p3.imag
    )
    path.cubicTo(
        (p3 + ku).real, (p3 + ku).imag, (p0 - kv).real, (p0 - kv).imag, p0.real, p0.imag
    )
    path.close()


def _sample(
    a: Point, b: Point, w0: float, w1: float
) -> list[tuple[complex, complex, float]]:
    p0, p1, p2, p3 = (complex(*v) for v in controls(a, b))
    is_c = bool(a.outgoing or b.incoming)
    chord = abs(p1 - p0) + abs(p2 - p1) + abs(p3 - p2) if is_c else abs(p3 - p0)
    steps = (
        max(12, min(160, math.ceil(chord / 4.0)))
        if is_c
        else max(2, min(120, math.ceil(chord / 8.0)))
        if w0 != w1
        else 1
    )
    out: list[tuple[complex, complex, float]] = []
    for k in range(steps + 1):
        t = k / steps
        om = 1.0 - t
        pos = om**3 * p0 + 3 * om * om * t * p1 + 3 * om * t * t * p2 + t**3 * p3
        tc = max(1e-4, min(1.0 - 1e-4, t))
        oc = 1.0 - tc
        d = 3 * oc * oc * (p1 - p0) + 6 * oc * tc * (p2 - p1) + 3 * tc * tc * (p3 - p2)
        tan = (
            d / abs(d)
            if abs(d) > 1e-8
            else ((p3 - p0) / abs(p3 - p0) if abs(p3 - p0) > 1e-8 else 1 + 0j)
        )
        sw = t * t * (3.0 - 2.0 * t) if is_c else t
        out.append((pos, tan, w0 + (w1 - w0) * sw))
    return out


def _expand_modulated(stroke: Stroke) -> pathops.Path:
    ratio = (stroke.contrast_width or stroke.width) / stroke.width
    rot = complex(
        math.cos(math.radians(stroke.angle)), math.sin(math.radians(stroke.angle))
    )
    widths = (
        [float(w) for w in stroke.widths]
        if stroke.widths is not None
        else [float(stroke.width)] * len(stroke.points)
    )
    path = pathops.Path()
    segs: list[list[tuple[complex, complex, float, complex, complex]]] = []
    for i, (pa, pb) in enumerate(itertools.pairwise(stroke.points)):
        seg = []
        for pos, tan, w in _sample(pa, pb, widths[i], widths[i + 1]):
            off = _nib(tan * 1j, w * 0.5, w * 0.5 * ratio, rot)
            seg.append((pos, tan, w, pos + off, pos - off))
        if len(seg) < 2:
            continue
        segs.append(seg)
        for s0, s1 in itertools.pairwise(seg):
            _poly(path, [s0[3], s1[3], s1[4], s0[4]])
    if not segs:
        return path
    for (pos, tan, w, left, right), sign in ((segs[0][0], -1.0), (segs[-1][-1], 1.0)):
        if stroke.cap == "round":
            _ellipse(path, pos, w * 0.5, w * 0.5 * ratio, rot)
        elif stroke.cap == "square":
            ext = sign * _nib(tan, w * 0.5, w * 0.5 * ratio, rot)
            _poly(path, [left, left + ext, right + ext, right])
    for prev_s, next_s in itertools.pairwise(segs):
        v_pos, _, v_w, pl, pr = prev_s[-1]
        _, _, _, nl, nr = next_s[0]
        if stroke.join == "round":
            _ellipse(path, v_pos, v_w * 0.5, v_w * 0.5 * ratio, rot)
        else:
            _poly(path, [v_pos, pl, nl])
            _poly(path, [v_pos, pr, nr])
    return pathops.simplify(path)


def expand(
    stroke: Stroke,
    allow_empty: bool = False,
    *,
    simplify: bool = False,
    tolerance: float = 0.5,
) -> list[Contour]:
    modulated = (
        stroke.contrast_width is not None
        or stroke.widths is not None
        or stroke.angle != 0
    )
    if modulated:
        out = _expand_modulated(stroke)
    else:
        p = pathops.Path()
        p.moveTo(stroke.points[0].x, stroke.points[0].y)
        for a, b in itertools.pairwise(stroke.points):
            if a.outgoing or b.incoming:
                p.cubicTo(
                    *(a.outgoing or (a.x, a.y)), *(b.incoming or (b.x, b.y)), b.x, b.y
                )
            else:
                p.lineTo(b.x, b.y)
        p.stroke(
            stroke.width,
            pathops.LineCap[stroke.cap.upper() + "_CAP"],
            pathops.LineJoin[stroke.join.upper() + "_JOIN"],
            4,
        )
        p.convertConicsToQuads(0.25)
        out = pathops.simplify(p)
    contours = (
        curve_fit.fit_pathops(out, tolerance=tolerance, insert_extrema_nodes=True)
        if (simplify or modulated)
        else path_contours(out)
    )
    if not contours and not allow_empty:
        raise ValueError("This centerline has no expandable length.")
    return contours
