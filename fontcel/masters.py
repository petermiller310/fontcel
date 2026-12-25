from __future__ import annotations

import math
from typing import Any

from fontTools.pens.areaPen import AreaPen
from fontTools.varLib.models import (
    VariationModel,
    normalizeLocation,
    piecewiseLinearMap,
)

from . import interpolation, sources
from .drawing import align_components, contour_area, draw, reverse_points
from .geometry_types import Drawing
from .model import (
    Axis,
    Contour,
    Coord,
    Family,
    Glyph,
    SourceDrawing,
    VerticalMetrics,
    by_id,
    default_location,
    effective_axes,
)


def _norm(v: float) -> int | float:
    r = round(v)
    return r if abs(v - r) < 1e-6 else round(v, 3)


def normalize_user_location(
    axes: list[Axis], location: dict[str, float]
) -> dict[str, float]:
    """Map user-space axis coordinates through `avar` piecewise maps into [-1, 1]."""
    mapped: dict[str, float] = {}
    triples: dict[str, tuple[float, float, float]] = {}
    for axis in axes:
        val = float(location.get(axis.tag, axis.default))
        val = max(axis.minimum, min(axis.maximum, val))
        if axis.map:
            mapping = dict(axis.map)
            design_min = piecewiseLinearMap(axis.minimum, mapping)
            design_def = piecewiseLinearMap(axis.default, mapping)
            design_max = piecewiseLinearMap(axis.maximum, mapping)
            mapped[axis.tag] = piecewiseLinearMap(val, mapping)
            triples[axis.tag] = (design_min, design_def, design_max)
        else:
            mapped[axis.tag] = val
            triples[axis.tag] = (axis.minimum, axis.default, axis.maximum)
    return normalizeLocation(mapped, triples)


def issues(base: Drawing, other: Drawing) -> list[dict[str, str]]:
    problems: list[dict[str, str]] = []

    def compare(left: object, right: object, field: str, where: str) -> None:
        if left != right:
            problems.append({"where": where, "reason": field})

    compare(
        [c.id for c in base.contours],
        [c.id for c in other.contours],
        "contour order or count",
        "glyph",
    )
    for a, b in zip(base.contours, other.contours, strict=False):
        compare(a.role, b.role, "contour role", a.id)
        compare(a.open, b.open, "contour open flag", a.id)
        compare(a.curve_type, b.curve_type, "curve type", a.id)
        if not a.open and not b.open:
            direction = []
            for contour in (a, b):
                area = AreaPen(None)
                draw(contour, area)
                direction.append(area.value > 0)
            compare(*direction, "contour direction", a.id)
        if len(a.points) != len(b.points):
            problems.append({"where": a.id, "reason": "point count"})
        else:
            compare(
                [p.id for p in a.points],
                [p.id for p in b.points],
                "point IDs or order",
                a.id,
            )
        for p, q in zip(a.points, b.points, strict=False):
            if a.curve_type == "quadratic":
                compare(
                    len(p.offcurves or ()),
                    len(q.offcurves or ()),
                    "quadratic offcurves",
                    p.id,
                )
            else:
                compare(
                    (bool(p.incoming), bool(p.outgoing)),
                    (bool(q.incoming), bool(q.outgoing)),
                    "control handles",
                    p.id,
                )
    compare(
        [(c.id, c.source, c.attach_to, c.anchor) for c in base.components],
        [(c.id, c.source, c.attach_to, c.anchor) for c in other.components],
        "component recipe",
        "glyph",
    )
    compare(
        sorted(a.name for a in base.anchors),
        sorted(a.name for a in other.anchors),
        "attachment anchors",
        "glyph",
    )
    return problems


def compatibility(family: Family, glyph: str | None = None) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for m in family.masters:
        for g in family.glyphs:
            if glyph is not None and glyph != g.id:
                continue
            if g.id not in m.drawings:
                if not m.sparse:
                    out.append(
                        {
                            "master": m.id,
                            "glyph": g.id,
                            "where": "glyph",
                            "reason": "missing",
                        }
                    )
                continue
            for issue in issues(g, m.drawings[g.id]):
                out.append({"master": m.id, "glyph": g.id, **issue})
    return out


def interpolation_kinks(
    family: Family, glyph: str | None = None, *, threshold_deg: float = 5.0
) -> list[dict[str, Any]]:
    """Detect smooth diagonal joins whose handle-length ratios diverge across masters.

    Even when every master is individually smooth (G1), differing incoming/outgoing
    handle ratios across masters cause a visible kink at intermediate locations.
    """
    found: list[dict[str, Any]] = []
    for m in family.masters:
        for g in family.glyphs:
            if glyph is not None and glyph != g.id:
                continue
            other = m.drawings.get(g.id)
            if other is None or issues(g, other):
                continue
            for ca, cb in zip(g.contours, other.contours, strict=True):
                if ca.open or ca.curve_type != "cubic":
                    continue
                for pa, pb in zip(ca.points, cb.points, strict=True):
                    if not (
                        pa.smooth
                        and pb.smooth
                        and pa.incoming
                        and pa.outgoing
                        and pb.incoming
                        and pb.outgoing
                    ):
                        continue
                    # Evaluate midpoint (t=0.5) tangent turn
                    mx = (pa.x + pb.x) * 0.5
                    my = (pa.y + pb.y) * 0.5
                    inx = (pa.incoming[0] + pb.incoming[0]) * 0.5
                    iny = (pa.incoming[1] + pb.incoming[1]) * 0.5
                    outx = (pa.outgoing[0] + pb.outgoing[0]) * 0.5
                    outy = (pa.outgoing[1] + pb.outgoing[1]) * 0.5
                    v1x, v1y = mx - inx, my - iny
                    v2x, v2y = outx - mx, outy - my
                    l1, l2 = math.hypot(v1x, v1y), math.hypot(v2x, v2y)
                    if l1 < 2.0 or l2 < 2.0:
                        continue
                    cos_a = max(-1.0, min(1.0, (v1x * v2x + v1y * v2y) / (l1 * l2)))
                    deg = math.degrees(math.acos(cos_a))
                    if deg > threshold_deg:
                        found.append(
                            {
                                "master": m.id,
                                "glyph": g.id,
                                "contour": ca.id,
                                "point": pa.id,
                                "midpoint_angle": round(deg, 1),
                                "at": [round(mx), round(my)],
                            }
                        )
    return found


def _contour_cost(base: Contour, cand: Contour) -> float:
    return sum(
        math.hypot(p.x - q.x, p.y - q.y)
        for p, q in zip(base.points, cand.points, strict=True)
    )


def _best_aligned_contour(base: Contour, cand: Contour) -> Contour:
    """Match direction and start-point rotation of `cand` to minimize distance to `base`."""
    n = len(base.points)
    if len(cand.points) != n or base.open or cand.open:
        return cand
    base_ccw = contour_area(base) > 0
    cand_ccw = contour_area(cand) > 0
    pts = (
        reverse_points(cand.points, curve_type=cand.curve_type)
        if base_ccw != cand_ccw
        else [p.model_copy(deep=True) for p in cand.points]
    )
    best_shift = 0
    best_score = float("inf")
    for shift in range(n):
        rotated = pts[shift:] + pts[:shift]
        # Prefer handle structure match strongly, then geometric proximity
        mismatch = sum(
            10000.0
            for p, q in zip(base.points, rotated, strict=True)
            if (bool(p.incoming), bool(p.outgoing))
            != (bool(q.incoming), bool(q.outgoing))
        )
        dist = sum(
            math.hypot(p.x - q.x, p.y - q.y)
            for p, q in zip(base.points, rotated, strict=True)
        )
        score = mismatch + dist
        if score < best_score:
            best_score = score
            best_shift = shift
    aligned_pts = pts[best_shift:] + pts[:best_shift]
    for p, q in zip(base.points, aligned_pts, strict=True):
        q.id = p.id
        # Promote missing handles on straight-vs-curve transitions to zero-length handles
        if base.curve_type == "cubic":
            if p.incoming and not q.incoming:
                q.incoming = (q.x, q.y)
            if p.outgoing and not q.outgoing:
                q.outgoing = (q.x, q.y)
    return Contour(
        id=base.id,
        role=base.role,
        points=aligned_pts,
        open=base.open,
        curve_type=base.curve_type,
    )


def _still_scrambled(master: str, glyph: Glyph, other: Drawing) -> list[dict[str, str]]:
    return [
        {"master": master, "glyph": glyph.id, "where": where, "reason": reason}
        for where, reason in interpolation.scrambled(glyph, other)
    ]


def fix_compatibility(family: Family, glyph: str | None = None) -> dict[str, Any]:
    """Auto-repair contour order, winding direction, start points, and IDs across masters."""
    fixed_glyphs: list[str] = []
    remaining: list[dict[str, str]] = []
    for g in family.glyphs:
        if glyph is not None and g.id != glyph:
            continue
        changed_any = False
        for m in family.masters:
            other = m.drawings.get(g.id)
            if other is None:
                continue
            if not issues(g, other):
                changed_any |= interpolation.unscramble(g, other)
                remaining.extend(_still_scrambled(m.id, g, other))
                continue
            if len(g.contours) == len(other.contours):
                pool = list(other.contours)
                matched: list[Contour] = []
                ok = True
                for base_c in g.contours:
                    candidates = [
                        c
                        for c in pool
                        if len(c.points) == len(base_c.points)
                        and c.open == base_c.open
                        and c.curve_type == base_c.curve_type
                    ]
                    if not candidates:
                        ok = False
                        break
                    aligned_opts = [
                        (c, _best_aligned_contour(base_c, c)) for c in candidates
                    ]
                    orig_c, best_c = min(
                        aligned_opts, key=lambda pair: _contour_cost(base_c, pair[1])
                    )
                    pool.remove(orig_c)
                    matched.append(best_c)
                if ok:
                    other.contours = matched
                    changed_any = True
            # Synchronize component IDs when recipe sources match
            if len(g.components) == len(other.components) and [
                (c.source, c.anchor) for c in g.components
            ] == [(c.source, c.anchor) for c in other.components]:
                id_map = {
                    c.id: b.id
                    for c, b in zip(other.components, g.components, strict=True)
                }
                for c, b in zip(other.components, g.components, strict=True):
                    c.id = b.id
                    c.attach_to = (
                        id_map.get(c.attach_to, b.attach_to)
                        if c.attach_to is not None
                        else None
                    )
                changed_any = True
            # Synchronize missing anchors from base
            other_anchors = {a.name for a in other.anchors}
            for anc in g.anchors:
                if anc.name not in other_anchors:
                    other.anchors.append(anc.model_copy(deep=True))
                    changed_any = True
            if left := issues(g, other):
                for item in left:
                    remaining.append({"master": m.id, "glyph": g.id, **item})
            else:
                changed_any |= interpolation.unscramble(g, other)
                remaining.extend(_still_scrambled(m.id, g, other))
        if changed_any:
            fixed_glyphs.append(g.id)
    return {"fixed_glyphs": fixed_glyphs, "remaining_issues": remaining}


def _interpolate_scalars(
    model: VariationModel, values: list[float], norm_loc: dict[str, float]
) -> float:
    return float(model.interpolateFromMasters(norm_loc, values))


def at_location(family: Family, gid: str, location: dict[str, float]) -> SourceDrawing:
    """Interpolate a glyph at any multi-axis location using fontTools VariationModel."""
    g = by_id(family.glyphs, gid)
    axes = effective_axes(family)
    if not axes or not family.masters:
        return sources.capture(g)
    def_loc = default_location(family)
    full_target = {**def_loc, **location}
    for axis in axes:
        val = full_target[axis.tag]
        if not axis.minimum <= val <= axis.maximum:
            raise ValueError(
                f"Axis {axis.tag!r} value {val:g} is outside [{axis.minimum:g}, {axis.maximum:g}]."
            )

    # Check exact master match first
    if all(abs(full_target[a.tag] - def_loc[a.tag]) < 1e-6 for a in axes):
        return sources.capture(g)
    for m in family.masters:
        mloc = {**def_loc, **m.location}
        if (
            not m.layer_name
            and g.id in m.drawings
            and all(abs(full_target[a.tag] - mloc[a.tag]) < 1e-6 for a in axes)
        ):
            return sources.capture(m.drawings[g.id])

    # Collect compatible masters participating in this glyph (supports sparse masters!)
    entries: list[tuple[dict[str, float], Drawing]] = [(def_loc, g)]
    for m in family.masters:
        if g.id not in m.drawings:
            continue
        other = m.drawings[g.id]
        if failures := issues(g, other):
            raise ValueError(f"Incompatible glyph {gid}: {failures[0]}")
        entries.append(({**def_loc, **m.location}, other))
    if len(entries) == 1:
        return sources.capture(g)

    norm_locs = [normalize_user_location(axes, loc) for loc, _ in entries]
    drawings = [d for _, d in entries]
    model = VariationModel(norm_locs, axisOrder=[a.tag for a in axes])
    target_norm = normalize_user_location(axes, full_target)

    def mix(vals: list[float], *, keep_float: bool = False) -> int | float:
        res = _interpolate_scalars(model, vals, target_norm)
        return round(res, 4) if keep_float else round(res)

    out = sources.capture(g)
    out.advance = max(0, mix([float(d.advance) for d in drawings]))
    if all(d.vertical_advance is not None for d in drawings):
        out.vertical_advance = max(
            0, mix([float(d.vertical_advance or 0) for d in drawings])
        )
    if all(d.vertical_origin is not None for d in drawings):
        out.vertical_origin = mix([float(d.vertical_origin or 0) for d in drawings])

    for ci, contour in enumerate(out.contours):
        for pi, pt in enumerate(contour.points):
            pt.x = mix([float(d.contours[ci].points[pi].x) for d in drawings])
            pt.y = mix([float(d.contours[ci].points[pi].y) for d in drawings])
            for h in ("incoming", "outgoing"):
                if getattr(pt, h) is not None:
                    hx = mix(
                        [
                            float(getattr(d.contours[ci].points[pi], h)[0])
                            for d in drawings
                        ]
                    )
                    hy = mix(
                        [
                            float(getattr(d.contours[ci].points[pi], h)[1])
                            for d in drawings
                        ]
                    )
                    setattr(pt, h, (hx, hy))
            if pt.offcurves:
                pt.offcurves = [
                    (
                        mix(
                            [
                                float(
                                    (d.contours[ci].points[pi].offcurves or [])[oi][0]
                                )
                                for d in drawings
                            ]
                        ),
                        mix(
                            [
                                float(
                                    (d.contours[ci].points[pi].offcurves or [])[oi][1]
                                )
                                for d in drawings
                            ]
                        ),
                    )
                    for oi in range(len(pt.offcurves))
                ]
    for ci, comp in enumerate(out.components):
        comp.x = mix([float(d.components[ci].x) for d in drawings])
        comp.y = mix([float(d.components[ci].y) for d in drawings])
        comp.xx = float(
            mix([float(d.components[ci].xx) for d in drawings], keep_float=True)
        )
        comp.xy = float(
            mix([float(d.components[ci].xy) for d in drawings], keep_float=True)
        )
        comp.yx = float(
            mix([float(d.components[ci].yx) for d in drawings], keep_float=True)
        )
        comp.yy = float(
            mix([float(d.components[ci].yy) for d in drawings], keep_float=True)
        )
    anchor_maps = [{a.name: a for a in d.anchors} for d in drawings]
    for anc in out.anchors:
        anc.x = mix([float(am[anc.name].x) for am in anchor_maps])
        anc.y = mix([float(am[anc.name].y) for am in anchor_maps])
    return out


def at(family: Family, gid: str, weight: float) -> SourceDrawing:
    """Interpolate a glyph at a weight coordinate (single-axis convenience)."""
    loc = {**default_location(family), "wght": float(weight)}
    return at_location(family, gid, loc)


def vertical_at(family: Family, location: dict[str, float]) -> VerticalMetrics:
    axes = effective_axes(family)
    if not axes or not any(m.vertical is not None for m in family.masters):
        return family.vertical.model_copy(deep=True)
    def_loc = default_location(family)
    entries = [(def_loc, family.vertical)]
    for m in family.masters:
        if m.vertical is not None:
            entries.append(({**def_loc, **m.location}, m.vertical))
    norm_locs = [normalize_user_location(axes, loc) for loc, _ in entries]
    model = VariationModel(norm_locs, axisOrder=[a.tag for a in axes])
    target = normalize_user_location(axes, {**def_loc, **location})
    verts = [v for _, v in entries]
    asc = max(
        1,
        round(_interpolate_scalars(model, [float(v.ascender) for v in verts], target)),
    )
    cap = min(
        asc,
        max(
            1,
            round(
                _interpolate_scalars(
                    model, [float(v.cap_height) for v in verts], target
                )
            ),
        ),
    )
    xh = min(
        cap,
        max(
            1,
            round(
                _interpolate_scalars(model, [float(v.x_height) for v in verts], target)
            ),
        ),
    )
    desc = min(
        -1,
        round(_interpolate_scalars(model, [float(v.descender) for v in verts], target)),
    )
    return VerticalMetrics(ascender=asc, cap_height=cap, x_height=xh, descender=desc)


def kerning_at(family: Family, location: dict[str, float]) -> dict[str, Coord]:
    axes = effective_axes(family)
    if not axes or not any(m.kerning is not None for m in family.masters):
        return dict(family.kerning)
    def_loc = default_location(family)
    entries = [(def_loc, family.kerning)]
    for m in family.masters:
        if m.kerning is not None:
            entries.append(({**def_loc, **m.location}, m.kerning))
    # Keep explicit zero exceptions (and distinguish them from missing rules).
    full_target = {**def_loc, **location}
    for loc, rules in entries:
        if loc == full_target:
            return dict(rules)
    norm_locs = [normalize_user_location(axes, loc) for loc, _ in entries]
    model = VariationModel(norm_locs, axisOrder=[a.tag for a in axes])
    target = normalize_user_location(axes, full_target)
    all_keys = sorted({k for _, km in entries for k in km})
    out: dict[str, Coord] = {}
    for key in all_keys:
        val = round(
            _interpolate_scalars(
                model, [float(km.get(key, 0)) for _, km in entries], target
            )
        )
        if val or all(key in km for _, km in entries):
            out[key] = val
    return out


def instance_at(f: Family, location: dict[str, float]) -> Family:
    """Instantiate a static Family at any multi-axis location."""
    result = f.model_copy(deep=True)
    for g in result.glyphs:
        sources.assign(g, at_location(f, g.id, location))
    result.vertical = vertical_at(f, location)
    result.kerning = kerning_at(f, location)
    result.masters = []
    result.axes = []
    result.instances = []
    result.variation_rules = []
    align_components(result)
    return result


def instance(f: Family, weight: float) -> Family:
    return instance_at(f, {**default_location(f), "wght": float(weight)})


def _drawing_signature(d: Drawing) -> tuple[Any, ...]:
    return (
        d.advance,
        d.vertical_advance,
        d.vertical_origin,
        tuple(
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
            for c in d.contours
        ),
        tuple(
            (c.source, c.x, c.y, c.xx, c.xy, c.yx, c.yy, c.anchor) for c in d.components
        ),
        tuple((a.name, a.x, a.y) for a in sorted(d.anchors, key=lambda a: a.name)),
    )


def variation_summary(family: Family) -> dict[str, dict[str, Any]]:
    """Compare every non-default master against the default master to detect real variation."""
    base_sigs = {g.id: _drawing_signature(g) for g in family.glyphs}
    summary: dict[str, dict[str, Any]] = {}
    for m in family.masters:
        changed: list[str] = []
        unchanged: list[str] = []
        for g in family.glyphs:
            drawing = m.drawings.get(g.id)
            if drawing is None:
                if not m.sparse:
                    unchanged.append(g.id)
                continue
            if _drawing_signature(drawing) != base_sigs[g.id]:
                changed.append(g.id)
            else:
                unchanged.append(g.id)
        vertical_changed = m.vertical is not None and m.vertical != family.vertical
        kerning_changed = m.kerning is not None and m.kerning != family.kerning
        summary[m.id] = {
            "changed_glyphs": changed,
            "changed_glyph_count": len(changed),
            "unchanged_glyph_count": len(unchanged),
            "vertical_changed": vertical_changed,
            "kerning_changed": kerning_changed,
            "has_variation": bool(changed or vertical_changed or kerning_changed),
        }
    return summary
