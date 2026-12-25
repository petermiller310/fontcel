from __future__ import annotations

import atexit
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
from collections import deque
from collections.abc import Sequence
from contextlib import suppress
from pathlib import Path
from typing import Any, Literal

from pydantic import ValidationError

from . import (
    auto_features,
    catalog,
    curve_fit,
    edits,
    interpolation,
    masters,
    path_tools,
    precision,
    sources,
    spacing,
    strokes,
)
from .drawing import (
    bearings,
    boolean,
    bounds,
    decompose_components,
    map_point,
    mark_smooth,
    resolved_glyph,
    transform,
)
from .errors import NothingToDo
from .font import validate_fea
from .model import (
    Anchor,
    AutoSpace,
    Axis,
    BooleanOp,
    CleanOutline,
    ColorLayer,
    Component,
    Contour,
    ConvertCurves,
    CreateMaster,
    FaceInfo,
    Family,
    Glyph,
    GlyphLayer,
    Guideline,
    HarmonizeContour,
    KernGroup,
    KnifeCut,
    Master,
    NamedInstance,
    OffsetPath,
    Point,
    ReorderContours,
    ReverseContour,
    RoundCorners,
    SetStartPoint,
    Stroke,
    VariationRule,
    VerticalMetrics,
    by_id,
    readable_glyph_id,
    schema_fingerprint,
    uid,
)
from .model.operations import ShapeGeometry, Transform
from .safe_eval import MATH, Interpreter

SCRIPT_SECONDS = 20.0
WORKER = Path(__file__).with_name("script_worker.py")
_KEEP_ENV = ("PATH", "SYSTEMROOT", "TMPDIR", "TEMP", "TMP", "LANG")
_SUBPROCESS_RUN = subprocess.run


def _pt_with_smooth(raw: Any) -> tuple[Point, bool]:
    if isinstance(raw, Point):
        return raw.model_copy(deep=True), True
    if isinstance(raw, dict):
        return Point.model_validate(raw), "smooth" in raw
    if isinstance(raw, (list, tuple)) and len(raw) in (2, 4, 5):
        x, y = round(float(raw[0])), round(float(raw[1]))
        if len(raw) == 2:
            return Point(x=x, y=y), False
        inc = (round(float(raw[2][0])), round(float(raw[2][1]))) if raw[2] else None
        out = (round(float(raw[3][0])), round(float(raw[3][1]))) if raw[3] else None
        if inc == (x, y):
            inc = None
        if out == (x, y):
            out = None
        explicit = len(raw) == 5
        sm = bool(raw[4]) if explicit else bool(inc and out)
        return Point(x=x, y=y, incoming=inc, outgoing=out, smooth=sm), explicit
    raise ValueError(
        f"Unsupported point: {raw!r}. Use (x, y), (x, y, incoming, outgoing), "
        "(x, y, incoming, outgoing, smooth), or a point dict."
    )


def _pt(raw: Any) -> Point:
    return _pt_with_smooth(raw)[0]


def _role(role: str) -> Literal["outline", "counter"]:
    if role == "outline":
        return "outline"
    if role == "counter":
        return "counter"
    raise ValueError(f"Unsupported contour role {role!r}. Use 'outline' or 'counter'.")


def _choice[T: str](value: str, allowed: tuple[T, ...], label: str) -> T:
    for item in allowed:
        if value == item:
            return item
    raise ValueError(
        f"Unsupported {label} {value!r}. Choose one of: {', '.join(allowed)}."
    )


def _xy(args: tuple[Any, ...], method: str) -> tuple[float, float]:
    if len(args) == 1 and isinstance(args[0], (tuple, list)) and len(args[0]) == 2:
        return float(args[0][0]), float(args[0][1])
    if len(args) == 2:
        return float(args[0]), float(args[1])
    raise ValueError(f"{method}() expects (x, y) or ((x, y),).")


def _cubic_args(
    args: tuple[Any, ...], method: str
) -> tuple[float, float, float, float, float, float]:
    if len(args) == 3 and all(
        isinstance(p, (tuple, list)) and len(p) == 2 for p in args
    ):
        (c1x, c1y), (c2x, c2y), (x, y) = args
        return (
            float(c1x),
            float(c1y),
            float(c2x),
            float(c2y),
            float(x),
            float(y),
        )
    if len(args) == 6:
        c1x, c1y, c2x, c2y, x, y = args
        return (
            float(c1x),
            float(c1y),
            float(c2x),
            float(c2y),
            float(x),
            float(y),
        )
    raise ValueError(
        f"{method}() expects (c1x, c1y, c2x, c2y, x, y) or ((c1x, c1y), (c2x, c2y), (x, y))."
    )


def _quad_args(args: tuple[Any, ...], method: str) -> tuple[float, float, float, float]:
    if len(args) == 2 and all(
        isinstance(p, (tuple, list)) and len(p) == 2 for p in args
    ):
        (cx, cy), (x, y) = args
        return float(cx), float(cy), float(x), float(y)
    if len(args) == 4:
        cx, cy, x, y = args
        return float(cx), float(cy), float(x), float(y)
    raise ValueError(f"{method}() expects (cx, cy, x, y) or ((cx, cy), (x, y)).")


def _extract_contour_ids(contours: Any, more: tuple[Any, ...]) -> list[str]:
    out: list[str] = []

    def walk(item: Any) -> None:
        if item is None:
            return
        if isinstance(item, str):
            out.append(item)
            return
        if isinstance(item, dict) and isinstance(item.get("id"), str):
            out.append(item["id"])
            return
        if isinstance(item, (list, tuple)):
            for part in item:
                walk(part)
            return
        raise ValueError(
            f"Unsupported contour reference {item!r}. Pass contour IDs, g.contours, "
            "or return values from rect/ring/stroke."
        )

    walk(contours)
    for extra in more:
        walk(extra)
    return out


def _readable_id(family: Family, char: str, name: str | None) -> str:
    return readable_glyph_id(char, name, used=(g.id for g in family.glyphs))


class PenBuilder:
    def __init__(self, glyph: Glyph, role: str = "outline") -> None:
        self._g = glyph
        self._role = _role(role)
        self._pts: list[Point] = []
        self._closed = False
        self._explicit_smooth: dict[int, bool] = {}

    def move(self, *args: Any) -> PenBuilder:
        x, y = _xy(args, "move")
        if self._pts:
            raise ValueError("Call close() before starting a new contour.")
        self._pts.append(Point(x=round(x), y=round(y)))
        return self

    def line(self, *args: Any) -> PenBuilder:
        x, y = _xy(args, "line")
        if not self._pts:
            return self.move(x, y)
        rx, ry = round(x), round(y)
        if (rx, ry) != (self._pts[-1].x, self._pts[-1].y):
            self._pts.append(Point(x=rx, y=ry))
        return self

    def cubic(self, *args: Any, smooth: bool | None = None) -> PenBuilder:
        c1x, c1y, c2x, c2y, x, y = _cubic_args(args, "cubic")
        if not self._pts:
            raise ValueError("Call move() before cubic().")
        prev = self._pts[-1]
        h1 = (round(c1x), round(c1y))
        prev.outgoing = None if h1 == (prev.x, prev.y) else h1
        rx, ry = round(x), round(y)
        raw_h2 = (round(c2x), round(c2y))
        h2 = None if raw_h2 == (rx, ry) else raw_h2
        if len(self._pts) >= 2 and (rx, ry) == (self._pts[0].x, self._pts[0].y):
            self._pts[0].incoming = h2
            if smooth is not None:
                self._explicit_smooth[0] = bool(smooth)
            self._closed = True
            return self
        idx = len(self._pts)
        self._pts.append(Point(x=rx, y=ry, incoming=h2, smooth=bool(smooth)))
        if smooth is not None:
            self._explicit_smooth[idx] = bool(smooth)
        return self

    def quad(self, *args: Any, smooth: bool | None = None) -> PenBuilder:
        cx, cy, x, y = _quad_args(args, "quad")
        if not self._pts:
            raise ValueError("Call move() before quad().")
        p0 = self._pts[-1]
        c1x = p0.x + (2.0 / 3.0) * (cx - p0.x)
        c1y = p0.y + (2.0 / 3.0) * (cy - p0.y)
        c2x = x + (2.0 / 3.0) * (cx - x)
        c2y = y + (2.0 / 3.0) * (cy - y)
        return self.cubic(c1x, c1y, c2x, c2y, x, y, smooth=smooth)

    def close(self) -> str:
        if len(self._pts) < 2:
            raise ValueError("A closed contour needs at least 2 distinct points.")
        if (
            len(self._pts) > 2
            and not self._closed
            and (self._pts[-1].x, self._pts[-1].y) == (self._pts[0].x, self._pts[0].y)
        ):
            last_idx = len(self._pts) - 1
            last = self._pts.pop()
            self._pts[0].incoming = last.incoming or self._pts[0].incoming
            if last_idx in self._explicit_smooth:
                self._explicit_smooth.setdefault(0, self._explicit_smooth.pop(last_idx))
        cid = uid()
        contour = Contour(id=cid, role=self._role, points=self._pts)
        mark_smooth(contour)
        for idx, value in self._explicit_smooth.items():
            if 0 <= idx < len(contour.points):
                contour.points[idx].smooth = value
        self._g.contours.append(contour)
        self._pts = []
        self._closed = False
        self._explicit_smooth = {}
        return cid

    # Standard Canvas / SVG / fontTools aliases so common pen idioms work first try.
    moveTo = move
    move_to = move
    lineTo = line
    line_to = line
    curveTo = cubic
    curve_to = cubic
    cubicTo = cubic
    cubic_to = cubic
    qCurveTo = quad
    quadTo = quad
    quad_to = quad
    closePath = close
    close_path = close


class GlyphBuilder:
    def __init__(self, family: Family, glyph: Glyph) -> None:
        self._f, self._g = family, glyph

    @property
    def id(self) -> str:
        return self._g.id

    @property
    def advance(self) -> int | float:
        return self._g.advance

    @advance.setter
    def advance(self, value: float) -> None:
        self._g.advance = max(0, min(32768, round(value)))

    @property
    def unicodes(self) -> list[int]:
        return list(self._g.unicodes)

    @unicodes.setter
    def unicodes(self, codes: Sequence[int]) -> None:
        self._g.unicodes = [int(c) for c in codes]

    @property
    def export(self) -> bool:
        return self._g.export

    @export.setter
    def export(self, flag: bool) -> None:
        self._g.export = bool(flag)

    @property
    def category(self) -> str:
        return self._g.category

    @category.setter
    def category(self, value: str) -> None:
        self._g.category = _choice(
            value, ("auto", "base", "ligature", "mark", "component"), "glyph category"
        )

    @property
    def contours(self) -> list[dict[str, Any]]:
        """The current contours as dicts, accepted by boolean().

        `points` can go straight back into contour(). `point_ids` run alongside it.
        """
        return [
            {
                "id": c.id,
                "role": c.role,
                "points": [
                    (p.x, p.y, p.incoming, p.outgoing, p.smooth) for p in c.points
                ],
                "point_ids": [p.id for p in c.points],
            }
            for c in self._g.contours
        ]

    @property
    def contour_ids(self) -> list[str]:
        """The current contour IDs in drawing order."""
        return [c.id for c in self._g.contours]

    def clear(self) -> GlyphBuilder:
        self._g.contours.clear()
        return self

    def pen(self, role: str = "outline") -> PenBuilder:
        return PenBuilder(self._g, role)

    def contour(self, points: Sequence[Any], role: str = "outline") -> str:
        cid = uid()
        parsed = [_pt_with_smooth(p) for p in points]
        pts = [p for p, _ in parsed]
        contour = Contour(id=cid, role=_role(role), points=pts)
        explicit = {i: p.smooth for i, (p, is_exp) in enumerate(parsed) if is_exp}
        mark_smooth(contour)
        for i, val in explicit.items():
            contour.points[i].smooth = val
        self._g.contours.append(contour)
        return cid

    def _shape(
        self,
        shape: Literal["rectangle", "ellipse", "superellipse", "ring"],
        x: float,
        y: float,
        w: float,
        h: float,
        **kw: Any,
    ) -> tuple[str, str]:
        cid, kid = uid(), uid()
        op = ShapeGeometry(
            glyph=self._g.id,
            contour_id=cid,
            counter_id=kid,
            shape=shape,
            x=round(x),
            y=round(y),
            width=max(1, round(w)),
            height=max(1, round(h)),
            **kw,
        )
        precision.add_shape(self._g, op)
        return cid, kid

    def rect(
        self, x: float, y: float, w: float, h: float, role: str = "outline"
    ) -> str:
        return self._shape("rectangle", x, y, w, h, role=_role(role))[0]

    def ellipse(
        self, x: float, y: float, w: float, h: float, role: str = "outline"
    ) -> str:
        return self._shape("ellipse", x, y, w, h, role=_role(role))[0]

    def superellipse(
        self,
        x: float,
        y: float,
        w: float,
        h: float,
        tension: float = 0.65,
        role: str = "outline",
    ) -> str:
        return self._shape(
            "superellipse", x, y, w, h, tension=float(tension), role=_role(role)
        )[0]

    def ring(
        self,
        x: float,
        y: float,
        w: float,
        h: float,
        stem_x: float,
        stem_y: float | None = None,
        tension: float = 0.65,
    ) -> tuple[str, str]:
        sy = max(1, round(stem_y)) if stem_y is not None else None
        return self._shape(
            "ring",
            x,
            y,
            w,
            h,
            tension=float(tension),
            stem_x=max(1, round(stem_x)),
            stem_y=sy,
        )

    def stroke(
        self,
        points: Sequence[Any],
        width: float,
        *,
        contrast_width: float | None = None,
        angle: float = 0.0,
        widths: Sequence[float] | None = None,
        cap: str = "butt",
        join: str = "round",
        simplify: bool = True,
        tolerance: float = 0.8,
    ) -> list[str]:
        cw = max(1, round(contrast_width)) if contrast_width is not None else None
        ws = [max(1, round(w)) for w in widths] if widths is not None else None
        st = Stroke(
            glyph=self._g.id,
            points=[_pt(p) for p in points],
            width=max(1, round(width)),
            contrast_width=cw,
            angle=float(angle),
            widths=ws,
            cap=_choice(cap, ("round", "butt", "square"), "stroke cap"),
            join=_choice(join, ("round", "miter", "bevel"), "stroke join"),
        )
        added = strokes.expand(st, simplify=simplify, tolerance=float(tolerance))
        self._g.contours.extend(added)
        return [c.id for c in added]

    def copy_from(
        self,
        char_or_id: str,
        *,
        dx: float = 0,
        dy: float = 0,
        flip_x: bool = False,
        flip_y: bool = False,
        scale_x: float = 1.0,
        scale_y: float = 1.0,
        origin: tuple[float, float] | None = None,
    ) -> list[str]:
        src = next(
            (g for g in self._f.glyphs if g.char == char_or_id or g.id == char_or_id),
            None,
        )
        if src is None:
            raise ValueError(f"Unknown source glyph {char_or_id!r}.")
        sx, sy = (
            (-abs(scale_x) if flip_x else scale_x),
            (-abs(scale_y) if flip_y else scale_y),
        )
        box = bounds(src)
        cx, cy = origin or ((box[0] + box[2]) / 2, (box[1] + box[3]) / 2)
        ids: list[str] = []
        for orig in src.contours:
            copy = orig.model_copy(deep=True)
            copy.id = uid()
            for p in copy.points:
                p.id = uid()
                map_point(
                    p,
                    lambda x, y: (
                        round(cx + (x - cx) * sx + dx),
                        round(cy + (y - cy) * sy + dy),
                    ),
                )
            self._g.contours.append(copy)
            ids.append(copy.id)
        return ids

    def remove_overlap(self) -> GlyphBuilder:
        return self.boolean("remove_overlap") if self._g.contours else self

    def union(self, *contours: Any) -> GlyphBuilder:
        return self.boolean("union", contours) if self._g.contours else self

    def subtract(self, *contours: Any) -> GlyphBuilder:
        return self.boolean("subtract", contours)

    def intersect(self, *contours: Any) -> GlyphBuilder:
        return self.boolean("intersect", contours)

    def xor(self, *contours: Any) -> GlyphBuilder:
        return self.boolean("xor", contours)

    def boolean(
        self,
        action: str,
        contours: Any = (),
        *more: Any,
    ) -> GlyphBuilder:
        normalized_action = "subtract" if action in ("difference", "diff") else action
        valid_action = _choice(
            normalized_action,
            ("remove_overlap", "union", "subtract", "intersect", "xor"),
            "boolean action",
        )
        ids = _extract_contour_ids(contours, more)
        boolean(
            self._g,
            BooleanOp(
                op="boolean", glyph=self._g.id, action=valid_action, contours=ids
            ),
        )
        return self

    def transform(
        self,
        *,
        dx: float = 0,
        dy: float = 0,
        scale_x: float = 1.0,
        scale_y: float = 1.0,
        slant_degrees: float = 0.0,
        degrees: float = 0.0,
        origin: tuple[float, float] | None = None,
        contour: str | dict[str, Any] | None = None,
    ) -> GlyphBuilder:
        cid = contour["id"] if isinstance(contour, dict) else contour
        orig = (round(origin[0]), round(origin[1])) if origin else None
        op = Transform(
            op="transform",
            glyph=self._g.id,
            contour=cid,
            dx=round(dx),
            dy=round(dy),
            scale_x=float(scale_x),
            scale_y=float(scale_y),
            slant_degrees=float(slant_degrees),
            degrees=float(degrees),
            origin=orig,
        )
        transform(self._g, op)
        return self

    def set_bearings(
        self, left: float | None = None, right: float | None = None
    ) -> GlyphBuilder:
        flat = (
            resolved_glyph(self._f, self._g) if self._g in self._f.glyphs else self._g
        )
        lsb, rsb = bearings(flat)
        if left is not None:
            dx = round(left) - lsb
            for c in self._g.contours:
                for p in c.points:
                    map_point(p, lambda x, y, d=dx: (x + d, y))
            for a in self._g.anchors:
                a.x += dx
            for comp in self._g.components:
                comp.x += dx
            self._g.advance = max(0, min(12000, self._g.advance + dx))
        if right is not None:
            self._g.advance = max(0, min(12000, self._g.advance + (round(right) - rsb)))
        return self

    def simplify(
        self, tolerance: float = 1.2, corner_angle: float = 38.0, extrema: bool = True
    ) -> GlyphBuilder:
        self._g.contours = [
            curve_fit.simplify_contour(
                c,
                tolerance=float(tolerance),
                corner_angle=float(corner_angle),
                insert_extrema_nodes=bool(extrema),
            )
            for c in self._g.contours
        ]
        return self

    def harmonize(self, max_angle: float = 25.0, mode: str = "align") -> GlyphBuilder:
        valid_mode = _choice(mode, ("align", "balance", "curvature"), "harmonize mode")
        with suppress(NothingToDo):
            op = HarmonizeContour(
                op="harmonize_contour",
                glyph=self._g.id,
                max_angle=float(max_angle),
                mode=valid_mode,
            )
            path_tools.harmonize_contour(self._g, op)
        return self

    def set_start_point(self, contour: str, point: str) -> GlyphBuilder:
        path_tools.set_start_point(
            self._g,
            SetStartPoint(
                op="set_start_point",
                glyph=self._g.id,
                contour=contour,
                point=point,
            ),
        )
        return self

    def reverse(self, contour: str | None = None) -> GlyphBuilder:
        path_tools.reverse_contour(
            self._g,
            ReverseContour(op="reverse_contour", glyph=self._g.id, contour=contour),
        )
        return self

    def reorder_contours(self, order: Sequence[str]) -> GlyphBuilder:
        path_tools.reorder_contours(
            self._g,
            ReorderContours(op="reorder_contours", glyph=self._g.id, order=list(order)),
        )
        return self

    def convert_curves(
        self, to: str = "quadratic", contour: str | None = None
    ) -> GlyphBuilder:
        target = _choice(to, ("cubic", "quadratic"), "curve type")
        path_tools.convert_curves(
            self._g,
            ConvertCurves(
                op="convert_curves",
                glyph=self._g.id,
                contour=contour,
                to=target,
            ),
        )
        return self

    def knife_cut(
        self,
        x0: float,
        y0: float,
        x1: float,
        y1: float,
    ) -> GlyphBuilder:
        path_tools.knife_cut(
            self._g,
            KnifeCut(
                op="knife_cut",
                glyph=self._g.id,
                start=(round(x0), round(y0)),
                end=(round(x1), round(y1)),
            ),
        )
        return self

    def offset(
        self,
        delta: float,
        contour: str | None = None,
        join: str = "round",
        keep_points: bool = False,
    ) -> GlyphBuilder:
        valid_join = _choice(join, ("round", "miter", "bevel"), "offset join")
        path_tools.offset_path(
            self._g,
            OffsetPath(
                op="offset_path",
                glyph=self._g.id,
                contour=contour,
                delta=float(delta),
                join=valid_join,
                keep_points=bool(keep_points),
            ),
        )
        return self

    def round_corners(
        self,
        radius: float,
        contour: str | None = None,
        points: Sequence[str] | None = None,
    ) -> GlyphBuilder:
        path_tools.round_corners(
            self._g,
            RoundCorners(
                op="round_corners",
                glyph=self._g.id,
                contour=contour,
                radius=float(radius),
                points=list(points) if points else None,
            ),
        )
        return self

    def component(
        self,
        source: str,
        x: float = 0,
        y: float = 0,
        *,
        xx: float = 1.0,
        xy: float = 0.0,
        yx: float = 0.0,
        yy: float = 1.0,
        attach_to: str | None = None,
        anchor: str | None = None,
    ) -> str:
        src = next(
            (
                g
                for g in self._f.glyphs
                if g.id == source or g.char == source or g.name == source
            ),
            None,
        )
        if src is None:
            raise ValueError(f"Unknown component source glyph {source!r}.")
        comp = Component(
            source=src.id,
            x=round(x),
            y=round(y),
            xx=float(xx),
            xy=float(xy),
            yx=float(yx),
            yy=float(yy),
            attach_to=attach_to,
            anchor=anchor,
        )
        self._g.components.append(comp)
        return comp.id

    def decompose(self, component: str | None = None) -> GlyphBuilder:
        decompose_components(self._f, self._g, component)
        return self

    def set_metric_keys(
        self,
        *,
        left: str | None = None,
        right: str | None = None,
        width: str | None = None,
    ) -> GlyphBuilder:
        if left is not None:
            self._g.left_metric_key = left or None
        if right is not None:
            self._g.right_metric_key = right or None
        if width is not None:
            self._g.width_metric_key = width or None
        return self

    def save_layer(self, name: str = "background") -> GlyphBuilder:
        copied = GlyphLayer(
            name=name,
            contours=[c.model_copy(deep=True) for c in self._g.contours],
            components=[c.model_copy(deep=True) for c in self._g.components],
            anchors=[a.model_copy(deep=True) for a in self._g.anchors],
        )
        self._g.layers = [ly for ly in self._g.layers if ly.name != name] + [copied]
        return self

    def clean(self, extrema: bool = True, degenerates: bool = True) -> GlyphBuilder:
        with suppress(NothingToDo):
            precision.clean(
                self._g,
                CleanOutline(
                    op="clean_outline",
                    glyph=self._g.id,
                    extrema=bool(extrema),
                    degenerates=bool(degenerates),
                ),
            )
        return self

    def anchor(self, name: str, x: float, y: float) -> GlyphBuilder:
        self._g.anchors = [a for a in self._g.anchors if a.name != name] + [
            Anchor(name=name, x=round(x), y=round(y))
        ]
        return self

    def remove_contour(self, contour_id: str) -> GlyphBuilder:
        contour = by_id(self._g.contours, contour_id)
        self._g.contours.remove(contour)
        return self

    def remove_anchor(self, name_or_id: str) -> GlyphBuilder:
        before = len(self._g.anchors)
        self._g.anchors = [
            a for a in self._g.anchors if a.name != name_or_id and a.id != name_or_id
        ]
        if len(self._g.anchors) == before:
            raise ValueError(f"Unknown anchor {name_or_id!r} on glyph {self._g.id!r}.")
        return self

    def bounds(self) -> tuple[float, float, float, float]:
        return bounds(self._g)


class MasterBuilderAPI:
    def __init__(
        self,
        family: Family,
        master: Master,
        proxies: dict[tuple[str, str], Glyph],
        touched: list[str],
    ) -> None:
        self._f = family
        self._m = master
        self._proxies = proxies
        self._touched = touched

    @property
    def id(self) -> str:
        return self._m.id

    @property
    def name(self) -> str:
        return self._m.name

    @property
    def weight(self) -> int:
        return self._m.weight

    @property
    def location(self) -> dict[str, float]:
        return dict(self._m.location)

    @property
    def sparse(self) -> bool:
        return self._m.sparse

    def set_metrics(self, **kw: int) -> None:
        base = (self._m.vertical or self._f.vertical).model_dump()
        merged = {**base, **{k: int(v) for k, v in kw.items() if v is not None}}
        self._m.vertical = VerticalMetrics(**merged)

    def kern(self, left_char: str, right_char: str, value: float) -> None:
        by_c = {g.char: g.id for g in self._f.glyphs if g.char}
        by_gid = {g.id for g in self._f.glyphs}
        lt = (
            left_char
            if left_char.startswith("@") or left_char in by_gid
            else by_c.get(left_char)
        )
        rt = (
            right_char
            if right_char.startswith("@") or right_char in by_gid
            else by_c.get(right_char)
        )
        if not lt or not rt:
            raise ValueError(f"Unknown kerning pair ({left_char!r}, {right_char!r}).")
        if self._m.kerning is None:
            self._m.kerning = dict(self._f.kerning)
        key, val = f"{lt}/{rt}", round(value)
        if val == 0:
            self._m.kerning.pop(key, None)
        else:
            self._m.kerning[key] = val

    def glyph(
        self,
        char_or_id: str,
        *,
        advance: float | None = None,
        clear: bool = False,
    ) -> GlyphBuilder:
        base = next(
            (g for g in self._f.glyphs if g.char == char_or_id or g.id == char_or_id),
            None,
        )
        if base is None:
            raise ValueError(
                f"Unknown glyph {char_or_id!r}. Draw it in Regular before editing master {self._m.name!r}."
            )
        key = (self._m.id, base.id)
        proxy = self._proxies.get(key)
        if proxy is None:
            drawing = self._m.drawings.get(base.id) or sources.capture(base)
            proxy = Glyph(
                id=base.id,
                char=base.char,
                name=base.name,
                advance=drawing.advance,
                contours=[c.model_copy(deep=True) for c in drawing.contours],
                components=[c.model_copy(deep=True) for c in drawing.components],
                anchors=[a.model_copy(deep=True) for a in drawing.anchors],
            )
            self._proxies[key] = proxy
        if clear:
            proxy.contours.clear()
        if advance is not None:
            proxy.advance = max(0, min(12000, round(advance)))
        if base.id not in self._touched:
            self._touched.append(base.id)
        return GlyphBuilder(self._f, proxy)


class FontBuilderAPI:
    def __init__(self, family: Family) -> None:
        self._f = family
        self.touched: list[str] = []
        self._before_contours: dict[str, str] = {}
        self.master_proxies: dict[tuple[str, str], Glyph] = {}

    @property
    def metrics(self) -> dict[str, int]:
        return self._f.vertical.model_dump()

    @property
    def units_per_em(self) -> int:
        return self._f.units_per_em

    def set_upm(self, upm: int) -> None:
        val = int(upm)
        if not 16 <= val <= 16384:
            raise ValueError("units_per_em must be between 16 and 16384.")
        self._f.units_per_em = val

    @property
    def features(self) -> str:
        """The feature code set so far, without the features Fontcel adds itself."""
        return self._f.features_fea

    def add_features(self, fea: str, name: str = "custom") -> None:
        """Add feature code and keep the rest. The same name replaces its last block."""
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", name):
            raise ValueError(
                "add_features() needs a name of letters, digits, '-' or '_'."
            )
        auto_features.splice_features(self._f, f"block:{name}", str(fea))

    def set_features(
        self,
        fea: str,
        languagesystems: Sequence[Sequence[str]] | None = None,
    ) -> None:
        self._f.features_fea = str(fea)
        if languagesystems is not None:
            self._f.languagesystems = [
                (str(s), str(lang)) for s, lang in languagesystems
            ]

    def set_axes(self, axes: Sequence[dict[str, Any]]) -> None:
        self._f.axes = [Axis.model_validate(a) for a in axes]

    def set_instances(self, instances: Sequence[dict[str, Any]]) -> None:
        self._f.instances = [NamedInstance.model_validate(i) for i in instances]

    def set_variation_rules(self, rules: Sequence[dict[str, Any]]) -> None:
        self._f.variation_rules = [VariationRule.model_validate(r) for r in rules]

    def add_guideline(
        self,
        x: float,
        y: float,
        angle: float = 0.0,
        name: str = "",
        color: str | None = None,
    ) -> str:
        gl = Guideline(
            x=round(x), y=round(y), angle=float(angle), name=str(name), color=color
        )
        self._f.guidelines.append(gl)
        return gl.id

    def generate_repertoire(
        self, preset: str | None = None, characters: str | None = None
    ) -> list[str]:
        added = catalog.generate_repertoire(
            self._f, preset=preset, characters=characters
        )
        for gid in added:
            if gid not in self.touched:
                self.touched.append(gid)
        return added

    def build_accents(
        self, characters: str = "", recipes: Sequence[str] | None = None
    ) -> None:
        catalog.build_accents(
            self._f, characters=characters, recipes=list(recipes) if recipes else None
        )

    def recalculate_metrics(self, glyphs: Sequence[str] | None = None) -> list[str]:
        return spacing.recalculate_metrics(
            self._f, list(glyphs) if glyphs is not None else None
        )

    def fix_compatibility(self, glyph: str | None = None) -> dict[str, Any]:
        return masters.fix_compatibility(self._f, glyph)

    def set_color_palette(self, palettes: Sequence[Sequence[str]]) -> None:
        self._f.color_palettes = [[str(c) for c in pal] for pal in palettes]

    def set_color_layers(
        self, glyph_ref: str, layers: Sequence[dict[str, Any]]
    ) -> None:
        target = next(
            (g for g in self._f.glyphs if g.id == glyph_ref or g.char == glyph_ref),
            None,
        )
        if target is None:
            raise ValueError(f"Unknown glyph {glyph_ref!r}.")
        target.color_layers = [ColorLayer.model_validate(ly) for ly in layers]

    @property
    def glyphs(self) -> list[dict[str, Any]]:
        return [
            {"id": g.id, "char": g.char, "name": g.name, "advance": g.advance}
            for g in self._f.glyphs
        ]

    def set_metrics(self, **kw: int) -> None:
        merged = {
            **self._f.vertical.model_dump(),
            **{k: int(v) for k, v in kw.items() if v is not None},
        }
        self._f.vertical = VerticalMetrics(**merged)

    def set_info(self, **kw: Any) -> None:
        if "family_name" in kw:
            self._f.name = str(kw.pop("family_name"))
        elif "name" in kw:
            self._f.name = str(kw.pop("name"))
        valid = {k: v for k, v in kw.items() if k in FaceInfo.model_fields}
        self._f.face_info = self._f.face_info.model_copy(update=valid)

    def set_preview(self, text: str) -> None:
        self._f.preview = str(text).strip()[:200]

    def master(
        self,
        id_or_name: str,
        *,
        weight: int | None = None,
        name: str | None = None,
        location: dict[str, float] | None = None,
        sparse: bool = False,
    ) -> MasterBuilderAPI:
        found = next(
            (m for m in self._f.masters if m.id == id_or_name or m.name == id_or_name),
            None,
        )
        if found is None:
            if weight is None and location is None:
                available = ", ".join(
                    f"{m.id} ({m.name}, {m.weight})" for m in self._f.masters
                )
                raise ValueError(
                    f"Unknown master {id_or_name!r}. "
                    + (
                        f"Available: {available}."
                        if available
                        else "Pass weight=... or location=... to create one."
                    )
                )
            mid = (
                id_or_name
                if re.fullmatch(r"[A-Za-z0-9_-]{1,64}", id_or_name)
                else uid()
            )
            eff_weight = (
                int(weight)
                if weight is not None
                else max(1, min(1000, round((location or {}).get("wght", 400.0))))
            )
            sources.create_master(
                self._f,
                CreateMaster(
                    op="create_master",
                    id=mid,
                    name=name or id_or_name,
                    weight=eff_weight,
                    location={k: float(v) for k, v in location.items()}
                    if location is not None
                    else None,
                    sparse=bool(sparse),
                ),
            )
            found = self._f.masters[-1]
        return MasterBuilderAPI(self._f, found, self.master_proxies, self.touched)

    def glyph(
        self,
        char: str = "",
        *,
        advance: float | None = None,
        name: str | None = None,
        clear: bool = False,
    ) -> GlyphBuilder:
        g = next(
            (
                g
                for g in self._f.glyphs
                if (char and (g.char == char or g.id == char))
                or (not char and name and g.name == name)
            ),
            None,
        )
        if g is None:
            gid = _readable_id(self._f, char, name)
            g = Glyph(
                id=gid,
                char=char,
                name=name or ("space" if char == " " else None),
                advance=round(advance) if advance is not None else 600,
            )
            self._f.glyphs.append(g)
            self._before_contours[g.id] = ""
        else:
            if g.id not in self._before_contours:
                self._before_contours[g.id] = g.model_dump_json()
            if clear:
                g.contours.clear()
            if advance is not None:
                g.advance = round(advance)
            if name is not None:
                g.name = name
        if g.id not in self.touched:
            self.touched.append(g.id)
        return GlyphBuilder(self._f, g)

    def auto_space(
        self,
        *,
        mode: str = "proportional",
        advance: int = 600,
        straight_bearing: int = 65,
        round_bearing: int = 45,
        open_bearing: int = 30,
        characters: str | None = None,
    ) -> None:
        valid_mode = _choice(mode, ("proportional", "monospace"), "auto_space mode")
        by_c = {g.char: g.id for g in self._f.glyphs if g.char}
        gids = (
            [by_c[c] for c in characters if c in by_c]
            if characters is not None
            else None
        )
        op = AutoSpace(
            op="auto_space",
            glyphs=gids,
            mode=valid_mode,
            advance=int(advance),
            straight_bearing=int(straight_bearing),
            round_bearing=int(round_bearing),
            open_bearing=int(open_bearing),
        )
        spacing.auto_space(self._f, op)

    def kern(self, left_char: str, right_char: str, value: float | None) -> None:
        by_c = {g.char: g.id for g in self._f.glyphs if g.char}
        by_gid = {g.id for g in self._f.glyphs}
        lt = (
            left_char
            if left_char.startswith("@") or left_char in by_gid
            else by_c.get(left_char)
        )
        rt = (
            right_char
            if right_char.startswith("@") or right_char in by_gid
            else by_c.get(right_char)
        )
        if not lt or not rt:
            raise ValueError(f"Unknown kerning pair ({left_char!r}, {right_char!r}).")
        key = f"{lt}/{rt}"
        if value is None:
            self._f.kerning.pop(key, None)
            return
        val = round(value)
        if val == 0:
            without_self = {k: v for k, v in self._f.kerning.items() if k != key}
            if (
                not lt.startswith("@")
                and not rt.startswith("@")
                and spacing.effective_pair(self._f, lt, rt, kerning=without_self) != 0
            ):
                self._f.kerning[key] = 0
            else:
                self._f.kerning.pop(key, None)
        else:
            self._f.kerning[key] = val

    def build_calt_shuffler(
        self,
        *,
        suffixes: Sequence[str] | None = None,
        window: int = 2,
        feature_tag: str = "calt",
        apply: bool = True,
    ) -> str:
        """Generate cyclic OpenType `calt` FEA for multi-alternate glyphs and optionally apply it."""
        if apply:
            block = auto_features.apply_calt_shuffler(
                self._f, suffixes=suffixes, window=window, feature_tag=feature_tag
            )
            validate_fea(self._f)
            return block
        return auto_features.build_calt_shuffler(
            self._f, suffixes=suffixes, window=window, feature_tag=feature_tag
        )

    def kern_class(self, side: str, name: str, characters: Sequence[str] | str) -> None:
        s = _choice(side, ("left", "right"), "kern_class side")
        by_c = {g.char: g.id for g in self._f.glyphs if g.char}
        by_gid = {g.id for g in self._f.glyphs}
        raw = list(dict.fromkeys(characters))
        if not raw:
            self._f.kern_groups = [
                grp
                for grp in self._f.kern_groups
                if not (grp.side == s and grp.name == name)
            ]
            tag = f"@{name}"
            idx = 0 if s == "left" else 1
            self._f.kerning = {
                k: v for k, v in self._f.kerning.items() if k.split("/")[idx] != tag
            }
            return
        members = [
            gid
            for item in raw
            if (gid := item if item in by_gid else by_c.get(item)) is not None
        ]
        if not members:
            raise ValueError(f"No known glyphs for kerning class {name!r}.")
        cleaned: list[KernGroup] = []
        for grp in self._f.kern_groups:
            if grp.side == s and grp.name == name:
                continue
            rem = [m for m in grp.members if not (grp.side == s and m in members)]
            if rem:
                cleaned.append(KernGroup(name=grp.name, side=grp.side, members=rem))
        cleaned.append(KernGroup(name=name, side=s, members=members))
        self._f.kern_groups = cleaned

    def remove_glyph(self, char_or_id: str) -> str:
        target = next(
            (g for g in self._f.glyphs if g.id == char_or_id or g.char == char_or_id),
            None,
        )
        if target is None:
            raise ValueError(f"Unknown glyph {char_or_id!r}.")
        gid = target.id
        edits._remove_glyph(self._f, gid)
        self.master_proxies = {
            k: v for k, v in self.master_proxies.items() if k[1] != gid
        }
        self._before_contours.pop(gid, None)
        self.touched = [t for t in self.touched if t != gid]
        return gid

    def remove_master(self, id_or_name: str) -> str:
        if id_or_name == "default":
            raise ValueError(
                "Cannot remove the default master. Choose a non-default master ID or name."
            )
        found = next(
            (m for m in self._f.masters if m.id == id_or_name or m.name == id_or_name),
            None,
        )
        if found is None:
            raise ValueError(f"Unknown master {id_or_name!r}.")
        mid = found.id
        self._f.masters.remove(found)
        self.master_proxies = {
            k: v for k, v in self.master_proxies.items() if k[0] != mid
        }
        return mid


_PEN_PRIMARY = frozenset(["move", "line", "cubic", "quad", "close"])
_PEN_ALIASES = frozenset(
    [
        "moveTo",
        "move_to",
        "lineTo",
        "line_to",
        "curveTo",
        "curve_to",
        "cubicTo",
        "cubic_to",
        "qCurveTo",
        "quadTo",
        "quad_to",
        "closePath",
        "close_path",
    ]
)

ALLOWED: dict[type, frozenset[str]] = {
    PenBuilder: _PEN_PRIMARY | _PEN_ALIASES,
    GlyphBuilder: frozenset(
        [
            "id",
            "advance",
            "unicodes",
            "export",
            "category",
            "contours",
            "contour_ids",
            "clear",
            "pen",
            "contour",
            "rect",
            "ellipse",
            "superellipse",
            "ring",
            "stroke",
            "copy_from",
            "remove_overlap",
            "union",
            "subtract",
            "intersect",
            "xor",
            "boolean",
            "transform",
            "set_bearings",
            "simplify",
            "harmonize",
            "set_start_point",
            "reverse",
            "reorder_contours",
            "convert_curves",
            "knife_cut",
            "offset",
            "round_corners",
            "component",
            "decompose",
            "set_metric_keys",
            "save_layer",
            "clean",
            "anchor",
            "remove_contour",
            "remove_anchor",
            "bounds",
        ]
    ),
    MasterBuilderAPI: frozenset(
        ["id", "name", "weight", "location", "sparse", "glyph", "set_metrics", "kern"]
    ),
    FontBuilderAPI: frozenset(
        [
            "metrics",
            "units_per_em",
            "glyphs",
            "set_upm",
            "set_metrics",
            "set_info",
            "set_preview",
            "features",
            "set_features",
            "add_features",
            "build_calt_shuffler",
            "set_axes",
            "set_instances",
            "set_variation_rules",
            "add_guideline",
            "generate_repertoire",
            "build_accents",
            "recalculate_metrics",
            "fix_compatibility",
            "set_color_palette",
            "set_color_layers",
            "master",
            "glyph",
            "remove_glyph",
            "remove_master",
            "auto_space",
            "kern",
            "kern_class",
        ]
    ),
}
SHOWN: dict[type, frozenset[str]] = {
    PenBuilder: _PEN_PRIMARY,
}


def _run_interpret(
    working: Family, source: str, seconds: float
) -> tuple[str, Family, list[str], list[str]]:
    api = FontBuilderAPI(working)
    runner = Interpreter(
        {**MATH.members, "font": api, "math": MATH},
        ALLOWED,
        shown=SHOWN,
        settable={
            GlyphBuilder: frozenset({"advance", "unicodes", "export", "category"})
        },
        seconds=seconds,
    )
    features_before = working.features_fea
    runner.run(source)
    for gid in api.touched:
        g = by_id(working.glyphs, gid)
        if g.contours and api._before_contours.get(gid) != g.model_dump_json():
            precision.clean_contours(
                g, list(g.contours), extrema=False, degenerates=True
            )
    for (mid, gid), proxy in api.master_proxies.items():
        if proxy.contours:
            precision.clean_contours(
                proxy, list(proxy.contours), extrema=False, degenerates=True
            )
        base = by_id(working.glyphs, gid)
        drawing = sources.align_to_base(base, sources.capture(proxy))
        if not masters.issues(base, drawing):
            # Sharing IDs only says the counts agree. Line the points up too.
            interpolation.unscramble(base, drawing)
        by_id(working.masters, mid).drawings[gid] = drawing
    sources.cover_glyphs(working)
    if working.features_fea != features_before:
        validate_fea(working)
    raw = working.model_dump_json()
    validated = Family.model_validate_json(raw)
    return raw, validated, api.touched, runner.printed


def interpret(
    family: Family,
    source: str,
    seconds: float = SCRIPT_SECONDS,
    *,
    copy: bool = True,
) -> tuple[Family, list[str], list[str]]:
    """Run a script on a copy of the family. Called inside the worker process."""
    working = family.model_copy(deep=True) if copy else family
    _, validated, touched, printed = _run_interpret(working, source, seconds)
    return validated, touched, printed


def interpret_to_json(
    family_json: str, source: str, seconds: float = SCRIPT_SECONDS
) -> tuple[str, list[str], list[str]]:
    """Run a script on a freshly parsed family JSON and return validated JSON directly."""
    working = Family.model_validate_json(family_json)
    raw, _, touched, printed = _run_interpret(working, source, seconds)
    return raw, touched, printed


class _WorkerPool:
    """Keeps up to 2 fresh, untouched one-shot worker processes warm for fast scripts.

    Every script still runs in a brand-new isolated OS process that handles one
    job and exits, so there is zero cross-script state or privilege leakage.
    """

    def __init__(self, limit: int = 2) -> None:
        self._limit = limit
        self._lock = threading.Lock()
        self._idle: deque[
            tuple[tuple[tuple[str, str], ...], subprocess.Popen[bytes]]
        ] = deque()
        self._spawning = 0

    def _spawn(self, env: dict[str, str]) -> subprocess.Popen[bytes]:
        flags = ["-I", "-B"] if sys.dont_write_bytecode else ["-I"]
        return subprocess.Popen(
            [sys.executable, *flags, str(WORKER)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=tempfile.gettempdir(),
            env=env,
        )

    def _refill(
        self, env: dict[str, str], env_key: tuple[tuple[str, str], ...]
    ) -> None:
        try:
            proc = self._spawn(env)
        except OSError:
            with self._lock:
                self._spawning = max(0, self._spawning - 1)
            return
        with self._lock:
            self._spawning = max(0, self._spawning - 1)
            if len(self._idle) < self._limit and proc.poll() is None:
                self._idle.append((env_key, proc))
            else:
                _reap(proc)

    def _schedule_refill(
        self, env: dict[str, str], env_key: tuple[tuple[str, str], ...]
    ) -> None:
        with self._lock:
            need = self._limit - (len(self._idle) + self._spawning)
            if need <= 0:
                return
            self._spawning += need
        for _ in range(need):
            thread = threading.Thread(
                target=self._refill, args=(env, env_key), daemon=True
            )
            thread.start()

    def run(
        self, payload: bytes, env: dict[str, str], timeout: float
    ) -> tuple[int, bytes]:
        env_key = tuple(sorted(env.items()))
        proc: subprocess.Popen[bytes] | None = None
        with self._lock:
            while self._idle:
                saved_key, candidate = self._idle.popleft()
                if saved_key == env_key and candidate.poll() is None:
                    proc = candidate
                    break
                _reap(candidate)
        if proc is None:
            proc = self._spawn(env)
        self._schedule_refill(env, env_key)
        try:
            stdout, _ = proc.communicate(input=payload, timeout=timeout)
        except subprocess.TimeoutExpired:
            _reap(proc)
            raise
        return proc.returncode or 0, stdout

    def close(self) -> None:
        with self._lock:
            while self._idle:
                _, proc = self._idle.popleft()
                _reap(proc)


def _reap(proc: subprocess.Popen[bytes]) -> None:
    with suppress(OSError):
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=1)
    for stream in (proc.stdin, proc.stdout, proc.stderr):
        if stream is not None:
            with suppress(OSError):
                stream.close()


_POOL = _WorkerPool(limit=4)
atexit.register(_POOL.close)


def warm_pool() -> None:
    """Pre-warm isolated script workers in the background so the first script is fast."""
    env = {k: os.environ[k] for k in _KEEP_ENV if k in os.environ}
    _POOL._schedule_refill(env, tuple(sorted(env.items())))


def execute_script_prepared(
    family: Family,
    source: str,
    seconds: float = SCRIPT_SECONDS,
    *,
    family_json: str | None = None,
) -> tuple[edits.PreparedEdit, list[str], list[str]]:
    """Interpret a script in a separate, time-limited process and keep canonical JSON.

    The interpreter is what keeps a script away from this computer. The process
    adds a hard stop for work that runs long inside a single geometry call.
    """
    if len(source.encode("utf-8")) > 200_000:
        raise ValueError("Script exceeds the 200,000 byte limit.")
    parent_fp = schema_fingerprint()
    raw_fam_in = family_json if family_json is not None else family.model_dump_json()
    env = {k: os.environ[k] for k in _KEEP_ENV if k in os.environ}
    timeout = seconds + 10
    try:
        if subprocess.run is _SUBPROCESS_RUN:
            header = json.dumps(
                {
                    "script": source,
                    "seconds": seconds,
                    "schema_fingerprint": parent_fp,
                },
                separators=(",", ":"),
            ).encode("utf-8")
            job = header + b"\n" + raw_fam_in.encode("utf-8")
            returncode, stdout = _POOL.run(job, env, timeout)
        else:
            job = json.dumps(
                {
                    "family": raw_fam_in,
                    "script": source,
                    "seconds": seconds,
                    "schema_fingerprint": parent_fp,
                },
                separators=(",", ":"),
            ).encode("utf-8")
            flags = ["-I", "-B"] if sys.dont_write_bytecode else ["-I"]
            done = subprocess.run(
                [sys.executable, *flags, str(WORKER)],
                input=job,
                capture_output=True,
                timeout=timeout,
                cwd=tempfile.gettempdir(),
                env=env,
                check=False,
            )
            returncode, stdout = done.returncode, done.stdout
    except subprocess.TimeoutExpired:
        raise ValueError(
            f"The script was stopped after {timeout:g} seconds. Nothing was "
            "saved. Build fewer glyphs per call."
        ) from None
    if returncode != 0 or not stdout:
        raise ValueError(
            "The script runner stopped before finishing. Nothing was saved. "
            "Try a smaller script, or use apply_edit."
        )
    head_line, sep, tail_bytes = stdout.partition(b"\n")
    reply = json.loads(head_line)
    if "error" in reply:
        raise ValueError(reply["error"])
    worker_fp = reply.get("schema_fingerprint")
    if worker_fp is not None and worker_fp != parent_fp:
        raise ValueError(
            "SCHEMA_MISMATCH: The running Fontcel MCP server process is running a "
            f"different build ({parent_fp}) than the Fontcel files on disk ({worker_fp}). "
            "Restart or reconnect the Fontcel MCP server so it loads the latest build."
        )
    raw_family: str = tail_bytes.decode("utf-8") if sep else reply["family"]
    try:
        validated = Family.model_validate_json(raw_family)
    except ValidationError as exc:
        raise ValueError(
            "SCHEMA_MISMATCH: Script worker output did not match the running Fontcel server "
            "schema. Restart or reconnect the Fontcel MCP server if files on disk were updated. "
            f"Details: {exc.errors()[0].get('msg', str(exc))}"
        ) from None
    return (
        edits.PreparedEdit(validated, _raw=raw_family),
        reply["touched"],
        reply["printed"],
    )


def execute_script(
    family: Family,
    source: str,
    seconds: float = SCRIPT_SECONDS,
    *,
    family_json: str | None = None,
) -> tuple[Family, list[str], list[str]]:
    """Interpret a script in a separate, time-limited process."""
    prepared, touched, printed = execute_script_prepared(
        family, source, seconds, family_json=family_json
    )
    return prepared.family, touched, printed


_EXECUTE_SCRIPT = execute_script
