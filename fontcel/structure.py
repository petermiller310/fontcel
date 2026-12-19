"""Checks for how a glyph holds together: separate parts, open joins, stroke weight."""

from __future__ import annotations

import math
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from statistics import median
from typing import Any

import pathops
from fontTools.misc.bezierTools import cubicPointAtT

from .drawing import contours_key, ink_path, path_contours, resolved, solid_path
from .geometry_types import XY
from .model import Contour, Family, Glyph, Point, glyph_name
from .precision import controls, segments

# Only characters whose number of separate pieces does not vary by design.
PIECES = dict.fromkeys(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghklmnopqrstuvwxyz0123456789", 1
) | dict.fromkeys('ij!?:;="', 2)
KINDS = (
    "disconnected_parts",
    "merged_parts",
    "blocked_counter",
    "counter_outside",
    "open_join",
)
STEMMED = set("BDEFHIKLPRTUbdfhiklnpqrtu14")
DIAGONAL = set("AKMNRVWXYZkvwxyz247")


@dataclass(frozen=True)
class Stroke:
    direction: float
    width: float
    length: float
    at: tuple[int, int]

    @property
    def kind(self) -> str:
        if abs(self.direction - 90) <= 8:
            return "vertical"
        return (
            "horizontal"
            if min(self.direction, 180 - self.direction) <= 8
            else ("diagonal")
        )


def _line(a: Point, b: Point) -> bool:
    return not (a.outgoing or b.incoming)


def _polyline(contour: Contour, steps: int = 10) -> list[XY]:
    points: list[XY] = []
    for a, b in segments(contour):
        if _line(a, b):
            points.append((a.x, a.y))
        else:
            curve = controls(a, b)
            points += [cubicPointAtT(*curve, i / steps) for i in range(steps)]
    return points


def _edges(
    contours: Iterable[Contour],
) -> list[tuple[XY, XY, float, float, float, float]]:
    edges: list[tuple[XY, XY, float, float, float, float]] = []
    for contour in contours:
        points = _polyline(contour)
        for a, b in zip(points, [*points[1:], points[0]], strict=True):
            edges.append(
                (
                    a,
                    b,
                    min(a[0], b[0]),
                    max(a[0], b[0]),
                    min(a[1], b[1]),
                    max(a[1], b[1]),
                )
            )
    return edges


def _hit(
    origin: XY,
    way: XY,
    edges: list[tuple[XY, XY, float, float, float, float]],
    max_dist: float,
) -> tuple[float, float] | None:
    """Distance to the first edge along a ray, and that edge's direction."""
    ox0, oy0 = origin
    wx, wy = way
    best: tuple[float, float] | None = None
    limit = max_dist
    for (ax, ay), (bx, by), min_x, max_x, min_y, max_y in edges:
        if (
            (wx >= 0 and max_x < ox0)
            or (wx <= 0 and min_x > ox0)
            or (wy >= 0 and max_y < oy0)
            or (wy <= 0 and min_y > oy0)
        ):
            continue
        ex, ey = bx - ax, by - ay
        cross = wx * ey - wy * ex
        if abs(cross) < 1e-9:
            continue
        ox, oy = ax - ox0, ay - oy0
        distance = (ox * ey - oy * ex) / cross
        if not (0.5 < distance < limit):
            continue
        along = (ox * wy - oy * wx) / cross
        if -1e-9 <= along <= 1 + 1e-9:
            limit = distance
            best = distance, math.degrees(math.atan2(ey, ex)) % 180
    return best


_STROKE_CACHE: dict[tuple[tuple[Any, ...], float], list[Stroke]] = {}
InkCache = dict[str, tuple[pathops.Path, list[Contour]]]
_INK_CACHE: dict[tuple[Any, ...], tuple[pathops.Path, list[Contour]]] = {}
_CACHE_MAX = 4096


def _stroke_widths_uncached(contours: list[Contour], shortest: float) -> list[Stroke]:
    edges = None
    found: list[Stroke] = []
    for contour in contours:
        for a, b in segments(contour):
            dx, dy = b.x - a.x, b.y - a.y
            length = math.hypot(dx, dy)
            if not _line(a, b) or length < shortest:
                continue
            if edges is None:
                edges = _edges(contours)
            inward = (-dy / length, dx / length)
            direction = math.degrees(math.atan2(dy, dx)) % 180
            max_dist = length * 1.5
            widths = []
            for t in (0.2, 0.35, 0.5, 0.65, 0.8):
                hit = _hit((a.x + dx * t, a.y + dy * t), inward, edges, max_dist)
                if hit is None:
                    continue
                turn = abs(hit[1] - direction)
                if min(turn, 180 - turn) <= 12:
                    widths.append(hit[0])
            if len(widths) >= 2:
                middle = round(a.x + dx / 2), round(a.y + dy / 2)
                found.append(
                    Stroke(direction, round(median(widths), 1), length, middle)
                )
    return found


def stroke_widths(contours: list[Contour], shortest: float) -> list[Stroke]:
    """Measure straight strokes square to their own direction, at any angle."""
    if not contours:
        return []
    key = (contours_key(contours), round(shortest, 2))
    cached = _STROKE_CACHE.get(key)
    if cached is not None:
        return list(cached)
    found = _stroke_widths_uncached(contours, shortest)
    if len(_STROKE_CACHE) >= _CACHE_MAX:
        _STROKE_CACHE.clear()
    _STROKE_CACHE[key] = found
    return list(found)


def _gap(one: Contour, two: Contour) -> tuple[float, tuple[int, int]]:
    a, b = _polyline(one, 8), _polyline(two, 8)
    best = min(
        (
            (_to_edge(p, edge), p)
            for points, edges in (
                (a, list(zip(b, [*b[1:], b[0]], strict=True))),
                (b, list(zip(a, [*a[1:], a[0]], strict=True))),
            )
            for p in points
            for edge in edges
        ),
        key=lambda item: item[0],
    )
    return best[0], (round(best[1][0]), round(best[1][1]))


def _to_edge(p: XY, edge: tuple[XY, XY]) -> float:
    (ax, ay), (bx, by) = edge
    dx, dy = bx - ax, by - ay
    size = dx * dx + dy * dy
    t = max(0.0, min(1.0, ((p[0] - ax) * dx + (p[1] - ay) * dy) / size)) if size else 0
    return math.hypot(p[0] - ax - t * dx, p[1] - ay - t * dy)


def _open_joins(contour: Contour, stem: float) -> Iterator[tuple[XY, float]]:
    """Find a square stroke end that shows beside the stroke it should run into.

    The sign is a sharp notch whose short side is a slanted, cut-off stroke end.
    Crotches in letters such as V have two long sides, and serif or bar ends are
    upright or level, so neither matches.
    """
    points = contour.points
    n = len(points)
    for i, c in enumerate(points):
        for step in (1, -1):
            v, far, other = (
                points[(i + step) % n],
                points[(i + 2 * step) % n],
                points[(i - step) % n],
            )
            pair = (c, v) if step == 1 else (v, c)
            if not _line(*pair):
                continue
            sx, sy = v.x - c.x, v.y - c.y
            ox, oy = other.x - c.x, other.y - c.y
            short, long = math.hypot(sx, sy), math.hypot(ox, oy)
            if not 25 <= short <= stem * 1.35 or long < short * 1.5:
                continue
            slope = math.degrees(math.atan2(sy, sx)) % 90
            if min(slope, 90 - slope) < 8:
                continue
            # Walking counterclockwise, ink is on the left, so a right turn is a notch.
            cross = sx * oy - sy * ox
            if (cross > 0) == (step == 1):
                continue
            notch = math.degrees(math.atan2(abs(cross), sx * ox + sy * oy))
            fx, fy = far.x - v.x, far.y - v.y
            end = math.degrees(math.atan2(abs(sx * fy - sy * fx), -(sx * fx + sy * fy)))
            opening = short * math.sin(math.radians(notch))
            if notch < 60 and 50 <= end <= 125 and opening >= 12:
                yield (c.x, c.y), opening


def _cached_ink_entry(contours: list[Contour]) -> tuple[pathops.Path, list[Contour]]:
    key = contours_key(contours)
    entry = _INK_CACHE.get(key)
    if entry is None:
        path = ink_path(contours)
        entry = (path, path_contours(path, fast_ids=True))
        if len(_INK_CACHE) >= _CACHE_MAX:
            _INK_CACHE.clear()
        _INK_CACHE[key] = entry
    return entry


def ink_contours_for(
    flat: dict[str, Glyph],
    cache: InkCache | None = None,
    glyph_id: str | None = None,
) -> dict[str, tuple[pathops.Path, list[Contour]]]:
    store_map = cache if cache is not None else {}
    ids = [glyph_id] if glyph_id is not None else list(flat)
    for gid in ids:
        if gid not in store_map and gid in flat:
            contours = flat[gid].contours
            if contours:
                store_map[gid] = _cached_ink_entry(contours)
            else:
                store_map[gid] = (pathops.Path(), [])
    return store_map


_GLYPH_ISSUES_CACHE: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
_GLYPH_ISSUES_MAX = 4096


def glyph_issues(
    g: Glyph,
    flat: Glyph,
    stem: float | None = None,
    *,
    ink_entry: tuple[pathops.Path, list[Contour]] | None = None,
) -> list[dict[str, Any]]:
    """Faults in one drawing. `flat` is the same glyph with components resolved."""
    if not flat.contours:
        return []
    wanted = PIECES.get(g.char)
    counters = [c for c in flat.contours if c.role == "counter"]
    if not counters and wanted is None and g.char not in DIAGONAL:
        return []
    key = (
        g.id,
        g.char,
        glyph_name(g),
        tuple(c.id for c in flat.contours),
        contours_key(flat.contours),
        round(stem, 2) if stem is not None else None,
    )
    cached = _GLYPH_ISSUES_CACHE.get(key)
    if cached is not None:
        return [dict(item) for item in cached]
    label = g.char or glyph_name(g)
    issues: list[dict[str, Any]] = []

    def add(severity: str, kind: str, text: str, at: XY, fix: str) -> None:
        issues.append(
            {
                "severity": severity,
                "kind": kind,
                "glyph": g.id,
                "char": g.char,
                "message": f"{label}: {text}",
                "at": [round(at[0]), round(at[1])],
                "suggested_fix": fix,
            }
        )

    if ink_entry is None:
        ink_p, ink = _cached_ink_entry(flat.contours)
    else:
        ink_p, ink = ink_entry
    pieces = (
        [c for c in ink if c.role == "outline" and _size(c) >= 50]
        if wanted is not None or g.char in DIAGONAL
        else []
    )
    effective_pieces = pieces
    if g.char == "0" and len(pieces) == 2:
        counters_in_ink = [c for c in ink if c.role == "counter" and _size(c) >= 50]
        # A dotted zero has a small center dot strictly nested inside its counter.
        ordered = sorted(pieces, key=_size, reverse=True)
        dot_shape = solid_path([ordered[1]])
        dot_area = abs(dot_shape.area)
        if dot_area > 0 and any(
            abs(_overlap(dot_shape, solid_path([ctr]))) > 0.95 * dot_area
            for ctr in counters_in_ink
        ):
            effective_pieces = [ordered[0]]
    if wanted is not None and len(effective_pieces) > wanted:
        ordered = sorted(effective_pieces, key=_size, reverse=True)
        loose = ordered[-1]
        gap, at = min(_gap(loose, other) for other in ordered if other is not loose)
        add(
            "high",
            "disconnected_parts",
            f"drawn as {len(effective_pieces)} separate parts where {wanted} "
            f"{'is' if wanted == 1 else 'are'} expected. The closest gap is "
            f"{gap:.0f}u near ({at[0]}, {at[1]}).",
            at,
            "Extend one stroke well inside the other, then union them. Ignore this "
            "only for a stencil design.",
        )
    if wanted is not None and len(effective_pieces) < wanted:
        box = _polyline(effective_pieces[0]) if effective_pieces else [(0.0, 0.0)]
        at = max(box, key=lambda p: p[1])
        add(
            "high",
            "merged_parts",
            f"drawn as {len(effective_pieces)} part where {wanted} are expected.",
            at,
            "Open a clear gap between the parts.",
        )
    if counters:
        outlines = [c for c in flat.contours if c.role == "outline"]
        solid = solid_path(outlines)
        outline_shapes = [(o, solid_path([o])) for o in outlines]
        for c in counters:
            shape = solid_path([c])
            area = abs(shape.area)
            inside = abs(_overlap(shape, solid))
            blocked = abs(_overlap(shape, ink_p))
            nested = any(
                o.id != c.id
                and (o_size := abs(o_shape.area)) < area
                and abs(_overlap(o_shape, shape)) > 0.95 * o_size
                for o, o_shape in outline_shapes
            )
            x, y = c.points[0].x, c.points[0].y
            if area and inside < area * 0.97:
                add(
                    "high" if inside < area * 0.5 else "medium",
                    "counter_outside",
                    f"counter {c.id!r} reaches outside the ink it should cut.",
                    (x, y),
                    "Use a boolean subtract with the outline listed first.",
                )
            elif area and blocked > area * 0.1 and not nested:
                add(
                    "high",
                    "blocked_counter",
                    f"counter {c.id!r} is {blocked / area:.0%} filled, because more than "
                    "one outline overlaps there.",
                    (x, y),
                    "Union those outlines first, then subtract the counter shape.",
                )
    if stem and g.char in DIAGONAL:
        for piece in pieces:
            for at, opening in _open_joins(piece, stem):
                add(
                    "high",
                    "open_join",
                    f"a cut-off stroke end shows at ({at[0]:.0f}, {at[1]:.0f}). It leaves "
                    f"a {opening:.0f}u wedge, so the stroke looks detached.",
                    at,
                    "Run that stroke further into the one it meets, so its square end "
                    "is hidden, then union again.",
                )
    if len(_GLYPH_ISSUES_CACHE) >= _GLYPH_ISSUES_MAX:
        _GLYPH_ISSUES_CACHE.clear()
    _GLYPH_ISSUES_CACHE[key] = [dict(item) for item in issues]
    return issues


def _overlap(a: pathops.Path, b: pathops.Path) -> float:
    return float(pathops.op(a, b, pathops.PathOp.INTERSECTION).area)


def _size(contour: Contour) -> float:
    return abs(solid_path([contour]).area)


_STEM_LETTERS = {"upper": "HIEFLTNDBPR", "lower": "nhmulidbpqr", "digit": "14"}
_STEM_CHARS = frozenset("".join(_STEM_LETTERS.values()))


def reference_stems(
    family: Family,
    flat: dict[str, Glyph],
    *,
    ink_cache: InkCache | None = None,
) -> dict[str, float]:
    """The usual upright stem for each case, from letters that have plain stems."""
    found: dict[str, float] = {}
    by_char = {g.char: g for g in family.glyphs if g.char}
    cache = ink_cache if ink_cache is not None else {}
    for case, letters in _STEM_LETTERS.items():
        widths = []
        for letter in letters:
            if letter in by_char and flat[by_char[letter].id].contours:
                gid = by_char[letter].id
                _, ink = ink_contours_for(flat, cache, gid)[gid]
                widths += [
                    s.width
                    for s in stroke_widths(ink, 90)
                    if s.kind == "vertical" and s.width < s.length
                ]
        if widths:
            found[case] = round(median(widths), 1)
    return found


def weight_issues(
    family: Family,
    flat: dict[str, Glyph],
    *,
    stems: dict[str, float] | None = None,
    ink_cache: InkCache | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Compare every straight stroke with the usual stem for its case.

    The limits come from measuring Arial, DIN, Verdana, Trebuchet, Impact, Courier,
    Georgia and Times. Their diagonals run 0.65 to 1.09 times the upright stem, and
    mostly 0.88 to 0.98. Faces with thin and thick strokes are judged only on their
    heavier strokes.
    """
    cache = ink_cache if ink_cache is not None else {}
    stems = (
        stems if stems is not None else reference_stems(family, flat, ink_cache=cache)
    )
    rows: list[tuple[Glyph, str, float, list[Stroke]]] = []
    for g in family.glyphs:
        case = case_of(g.char)
        if not g.char.isalnum() or case not in stems or not flat[g.id].contours:
            continue
        stem = stems[case]
        _, ink = ink_contours_for(flat, cache, g.id)[g.id]
        strokes = stroke_widths(ink, max(60.0, stem * 0.9))
        kept = [
            s
            for s in strokes
            if s.kind != "horizontal"
            and s.width < s.length * 1.2
            and s.width < stem * 1.8
        ]
        rows.append((g, case, stem, kept))
    slants = [
        s.width / stem
        for _, _, stem, kept in rows
        for s in kept
        if s.kind == "diagonal"
    ]
    thick_and_thin = len(slants) >= 4 and min(slants) < 0.55
    issues: list[dict[str, Any]] = []

    def add(severity: str, kind: str, g: Glyph | None, text: str, fix: str) -> None:
        issues.append(
            {
                "severity": severity,
                "kind": kind,
                "glyph": g.id if g else None,
                "char": g.char if g else None,
                "message": text,
                "suggested_fix": fix,
            }
        )

    for g, case, stem, kept in rows:
        heavy = [s for s in kept if s.kind == "diagonal" and s.width > stem * 1.12]
        if heavy:
            s = max(heavy, key=lambda item: item.width)
            add(
                "medium",
                "uneven_weight",
                g,
                f"{g.char}: the diagonal at {s.at} is {s.width:.0f}u thick, "
                f"{s.width / stem:.2f} times the {stem:.0f}u stem.",
                f"Redraw it at about {stem * 0.9:.0f}-{stem:.0f}u, measured square to "
                "the stroke.",
            )
        if g.char not in STEMMED:
            continue
        uprights = [
            s
            for s in kept
            if s.kind == "vertical" and s.length >= family.vertical.x_height * 0.3
        ]
        if thick_and_thin and uprights:
            uprights = [max(uprights, key=lambda item: item.width)]
        odd = [s for s in uprights if not 0.88 <= s.width / stem <= 1.12]
        if odd:
            s = max(odd, key=lambda item: abs(item.width - stem))
            add(
                "medium",
                "stem_inconsistency",
                g,
                f"{g.char}: the stem at {s.at} is {s.width:.0f}u, and {case}case stems "
                f"are usually {stem:.0f}u."
                if case != "digit"
                else f"{g.char}: the stem at {s.at} is {s.width:.0f}u, and figure stems "
                f"are usually {stem:.0f}u.",
                f"Match the {stem:.0f}u stem, or keep it if the difference is deliberate.",
            )
    middle = round(median(slants), 2) if slants else None
    if middle is not None and len(slants) >= 8 and middle > 1.03 and not thick_and_thin:
        add(
            "low",
            "heavy_diagonals",
            None,
            f"Diagonals run {middle:.2f} times the stem across the family, so they can "
            "look darker than H and n.",
            "Diagonals usually look even at 0.88-0.98 of the stem.",
        )
    return issues, {"stems": stems, "diagonal_to_stem": middle}


def case_of(char: str) -> str:
    return "upper" if char.isupper() else "digit" if char.isdigit() else "lower"


def check_glyphs(
    family: Family,
    ids: Iterable[str],
    *,
    flat: dict[str, Glyph] | None = None,
    stems: dict[str, float] | None = None,
    ink_cache: InkCache | None = None,
) -> list[dict[str, Any]]:
    """The quick checks that run on just-saved glyphs."""
    wanted = set(ids)
    if not wanted:
        return []
    if flat is None:
        flat = resolved(
            family,
            (
                g.id
                for g in family.glyphs
                if g.id in wanted or (stems is None and g.char in _STEM_CHARS)
            ),
        )
    cache = ink_cache if ink_cache is not None else {}
    stems = (
        stems if stems is not None else reference_stems(family, flat, ink_cache=cache)
    )
    fallback = next(iter(stems.values()), None)
    return [
        issue
        for g in family.glyphs
        if g.id in wanted
        for issue in glyph_issues(
            g,
            flat[g.id],
            stems.get(case_of(g.char), fallback),
            ink_entry=ink_contours_for(flat, cache, g.id).get(g.id),
        )
    ]
