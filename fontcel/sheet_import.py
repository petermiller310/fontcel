"""Reference image segmentation, tracing, metric calibration, and visual comparison."""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from statistics import median
from typing import Any

from fontTools.ttLib import TTFont
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps

from . import curve_fit, path_tools, precision, spacing, structure
from .drawing import contour_area, resolved
from .font import font_bytes, raster_font
from .model import (
    AutoSpace,
    Contour,
    Family,
    Glyph,
    HarmonizeContour,
    VerticalMetrics,
    glyph_name,
    readable_glyph_id,
)
from .tracing import vtrace_path

DESCENDERS = set("gjpqy,;()[]{}")
ASCENDERS = set("bdfhklt")
FLOATING_ONLY = set("=-~^*'\"`°.,:;·")
FLAT_CAPS = set("ABDEFHIKLMNPRTVWXYZ")
FLAT_LOWER = set("fhklmnruvwxz")
FLAT_BASE = set("AEFHIKLMNRTVWXYZfhklmnruvwxz147")
ROUND_LOWER_TOP = set("acegmnorsu")

Box = tuple[int, int, int, int]


@dataclass(frozen=True)
class _Comp:
    x0: int
    y0: int
    x1: int
    y1: int
    area: int

    @property
    def width(self) -> int:
        return self.x1 - self.x0

    @property
    def height(self) -> int:
        return self.y1 - self.y0

    @property
    def cx(self) -> float:
        return (self.x0 + self.x1) * 0.5

    @property
    def cy(self) -> float:
        return (self.y0 + self.y1) * 0.5


@dataclass(frozen=True)
class SegmentedGlyph:
    char: str
    box: Box
    row_index: int
    baseline_px: float


def _otsu_threshold(gray: Image.Image) -> int:
    """Compute global Otsu binarization threshold from a grayscale image.

    Returns the midpoint of the maximal-variance plateau so flat-colour ink on
    uniform paper splits midway between ink and background rather than at the
    ink level itself.
    """
    hist = gray.histogram()[:256]
    total = sum(hist)
    if total == 0:
        return 165
    sum_all = sum(i * h for i, h in enumerate(hist))
    sum_bg = 0.0
    w_bg = 0
    best_var = -1.0
    best_lo = 165
    best_hi = 165
    for t in range(256):
        w_bg += hist[t]
        if w_bg == 0:
            continue
        w_fg = total - w_bg
        if w_fg == 0:
            break
        sum_bg += t * hist[t]
        m_bg = sum_bg / w_bg
        m_fg = (sum_all - sum_bg) / w_fg
        var = w_bg * w_fg * (m_bg - m_fg) ** 2
        tol = max(1e-9, best_var * 1e-12)
        if var > best_var + tol:
            best_var = var
            best_lo = t
            best_hi = t
        elif var >= best_var - tol:
            best_hi = t
    return max(40, min(225, (best_lo + best_hi) // 2))


def _is_dark_background(gray: Image.Image) -> bool:
    """Detect light-on-dark imagery from border luminance."""
    w, h = gray.size
    data = gray.tobytes()
    samples: list[int] = []
    step_x = max(1, w // 64)
    step_y = max(1, h // 64)
    for x in range(0, w, step_x):
        samples.append(data[x])
        samples.append(data[(h - 1) * w + x])
    for y in range(0, h, step_y):
        samples.append(data[y * w])
        samples.append(data[y * w + (w - 1)])
    return bool(samples and median(samples) < 128)


def prepare_reference_image(
    path: str | Path,
    *,
    crop: Sequence[int] | None = None,
    threshold: int | None = None,
    invert: bool | None = None,
) -> tuple[Image.Image, Image.Image, int, bool, tuple[int, int], Box]:
    """Load, optionally crop, auto-orient polarity, and binarize a reference image."""
    src = Path(path).expanduser()
    if not src.is_file():
        raise ValueError(f"Specimen sheet image not found: {src}")
    with Image.open(src) as img:
        rgba = img.convert("RGBA")
        white = Image.new("RGB", rgba.size, "white")
        white.paste(rgba, mask=rgba.getchannel("A"))
        orig_size = white.size
        if crop is not None:
            if len(crop) != 4:
                raise ValueError("crop must be [x0, y0, x1, y1] in image pixels.")
            x0, y0, x1, y1 = (int(v) for v in crop)
            x0 = max(0, min(orig_size[0] - 1, x0))
            y0 = max(0, min(orig_size[1] - 1, y0))
            x1 = max(x0 + 1, min(orig_size[0], x1))
            y1 = max(y0 + 1, min(orig_size[1], y1))
            white = white.crop((x0, y0, x1, y1))
            crop_box = (x0, y0, x1, y1)
        else:
            crop_box = (0, 0, orig_size[0], orig_size[1])
        raw_gray = ImageOps.grayscale(white)
    resolved_invert = _is_dark_background(raw_gray) if invert is None else bool(invert)
    gray = ImageOps.invert(raw_gray) if resolved_invert else raw_gray
    resolved_threshold = (
        _otsu_threshold(gray) if threshold is None else max(1, min(255, int(threshold)))
    )
    cutoff = min(254, resolved_threshold)
    mono = gray.point(lambda v: 0 if v <= cutoff else 255)
    return gray, mono, resolved_threshold, resolved_invert, orig_size, crop_box


def _strip_page_gridlines(mono: Image.Image, data: bytearray, w: int, h: int) -> None:
    """Erase only thin full-page table borders spanning >85% of the whole image."""
    max_line_w = max(4, min(w, h) // 45)
    # Horizontal full-width rules
    h_rows = [y for y in range(h) if data[y * w : (y + 1) * w].count(0) > w * 0.85]
    _erase_thin_runs(h_rows, max_line_w, lambda y: _clear_row(data, w, y))
    # Vertical full-height rules: fast C-level column mean prefilter, then exact count
    col_means = mono.resize((w, 1), Image.Resampling.BOX).tobytes()
    v_cols = [
        x
        for x, mean in enumerate(col_means)
        if mean < 48 and data[x::w].count(0) > h * 0.85
    ]
    _erase_thin_runs(v_cols, max_line_w, lambda x: _clear_col(data, w, h, x))


def _clear_row(data: bytearray, w: int, y: int) -> None:
    start = y * w
    data[start : start + w] = b"\xff" * w


def _clear_col(data: bytearray, w: int, h: int, x: int) -> None:
    for y in range(h):
        data[y * w + x] = 255


def _erase_thin_runs(
    indices: list[int], max_thickness: int, clear: Callable[[int], None]
) -> None:
    if not indices:
        return
    run = [indices[0]]
    for idx in indices[1:]:
        if idx == run[-1] + 1:
            run.append(idx)
        else:
            if len(run) <= max_thickness:
                for pos in run:
                    clear(pos)
            run = [idx]
    if len(run) <= max_thickness:
        for pos in run:
            clear(pos)


def _find_components(mono: Image.Image) -> list[_Comp]:
    """Find 8-connected black-ink components via run-length union-find."""
    w, h = mono.size
    data = bytearray(mono.tobytes())
    _strip_page_gridlines(mono, data, w, h)

    parent: list[int] = []
    boxes: list[list[int]] = []  # [x0, y0, x1, y1, area]

    def find(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    def union(a: int, b: int) -> int:
        ra, rb = find(a), find(b)
        if ra == rb:
            return ra
        if ra > rb:
            ra, rb = rb, ra
        parent[rb] = ra
        ba, bb = boxes[ra], boxes[rb]
        if bb[0] < ba[0]:
            ba[0] = bb[0]
        if bb[1] < ba[1]:
            ba[1] = bb[1]
        if bb[2] > ba[2]:
            ba[2] = bb[2]
        if bb[3] > ba[3]:
            ba[3] = bb[3]
        ba[4] += bb[4]
        return ra

    prev_runs: list[tuple[int, int, int]] = []
    for y in range(h):
        row = data[y * w : (y + 1) * w]
        cur_runs: list[tuple[int, int, int]] = []
        x = 0
        while x < w:
            pos = row.find(0, x)
            if pos == -1:
                break
            end = pos + 1
            while end < w and row[end] == 0:
                end += 1
            cid = len(parent)
            parent.append(cid)
            boxes.append([pos, y, end, y + 1, end - pos])
            cur_runs.append((pos, end, cid))
            x = end
        # Two-pointer merge with previous row (8-connectivity: overlap within 1px)
        p_idx = 0
        for cx0, cx1, cid in cur_runs:
            while p_idx < len(prev_runs) and prev_runs[p_idx][1] < cx0:
                p_idx += 1
            scan = p_idx
            while scan < len(prev_runs) and prev_runs[scan][0] <= cx1:
                cid = union(cid, prev_runs[scan][2])
                scan += 1
        prev_runs = cur_runs

    min_area = max(9, int(w * h * 0.00002))
    out: list[_Comp] = []
    for idx, p in enumerate(parent):
        if p == idx:
            x0, y0, x1, y1, area = boxes[idx]
            if area >= min_area and (x1 - x0 >= 3 or y1 - y0 >= 3):
                out.append(_Comp(x0, y0, x1, y1, area))
    return out


def _box_union(a: Box, b: Box) -> Box:
    return (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))


def _cluster_rows(comps: list[_Comp]) -> list[list[_Comp]]:
    """Group components into text rows while keeping diacritics and dots with their row."""
    if not comps:
        return []
    heights = sorted(c.height for c in comps)
    tall_ref = heights[int(len(heights) * 0.7)]
    body_thresh = max(6.0, tall_ref * 0.42)
    bodies = sorted([c for c in comps if c.height >= body_thresh], key=lambda c: c.y0)
    floating = [c for c in comps if c.height < body_thresh]
    if not bodies:
        bodies = sorted(comps, key=lambda c: c.y0)
        floating = []

    rows: list[list[_Comp]] = []
    row_spans: list[list[int]] = []  # [y0, y1]
    for c in bodies:
        placed = False
        for i, span in enumerate(row_spans):
            overlap = min(span[1], c.y1) - max(span[0], c.y0)
            if overlap >= -max(2.0, tall_ref * 0.06):
                rows[i].append(c)
                span[0] = min(span[0], c.y0)
                span[1] = max(span[1], c.y1)
                placed = True
                break
        if not placed:
            rows.append([c])
            row_spans.append([c.y0, c.y1])

    # Assign smaller components (tittles of i/j, dots of !/?, accents, = bars) to nearest row
    unassigned: list[_Comp] = []
    for c in floating:
        best_i = -1
        best_dist = float("inf")
        for i, span in enumerate(row_spans):
            row_h = max(1, span[1] - span[0])
            if span[0] <= c.cy <= span[1]:
                dist = 0.0
            else:
                dist = min(abs(c.y1 - span[0]), abs(c.y0 - span[1]))
            if dist <= row_h * 0.65 and dist < best_dist:
                best_dist = dist
                best_i = i
        if best_i >= 0:
            rows[best_i].append(c)
        else:
            unassigned.append(c)

    # Any floating components far from all body rows form their own row(s)
    if unassigned:
        unassigned.sort(key=lambda c: c.y0)
        extra_rows: list[list[_Comp]] = []
        extra_spans: list[list[int]] = []
        for c in unassigned:
            if extra_spans and c.y0 - extra_spans[-1][1] <= max(8.0, tall_ref * 0.5):
                extra_rows[-1].append(c)
                extra_spans[-1][1] = max(extra_spans[-1][1], c.y1)
            else:
                extra_rows.append([c])
                extra_spans.append([c.y0, c.y1])
        rows.extend(extra_rows)
        row_spans.extend(extra_spans)

    order = sorted(range(len(rows)), key=lambda i: row_spans[i][0])
    return [rows[i] for i in order]


def _merge_row_boxes(
    row: list[_Comp], mono_bytes: bytes, img_w: int, expected: int | None
) -> list[Box]:
    """Merge vertically stacked parts of a glyph (i, j, !, ?, =, :) into one box."""
    if not row:
        return []
    row_h = max(c.y1 for c in row) - min(c.y0 for c in row)
    # Start with component boxes sorted left-to-right
    boxes: list[Box] = [
        (c.x0, c.y0, c.x1, c.y1) for c in sorted(row, key=lambda c: c.x0)
    ]

    # Phase 1: Merge boxes with horizontal overlap (covers i, j, !, ?, =, :, ;, accents)
    changed = True
    while changed:
        changed = False
        boxes.sort(key=lambda b: b[0])
        merged: list[Box] = []
        for b in boxes:
            if merged:
                prev = merged[-1]
                x_ov = min(prev[2], b[2]) - max(prev[0], b[0])
                min_w = max(1, min(prev[2] - prev[0], b[2] - b[0]))
                y_ov = min(prev[3], b[3]) - max(prev[1], b[1])
                # Merge if horizontally overlapping substantially, OR stacked vertically (y_ov <= 0) with near-aligned X
                stacked_close = y_ov <= 2 and (
                    x_ov > 0
                    or (
                        (b[0] - prev[2]) <= max(3.0, row_h * 0.08)
                        and min(prev[3] - prev[1], b[3] - b[1]) < row_h * 0.45
                    )
                )
                overlap_significant = x_ov >= min_w * 0.35
                if stacked_close or overlap_significant:
                    merged[-1] = _box_union(prev, b)
                    changed = True
                    continue
            merged.append(b)
        boxes = merged

    if expected is None or expected <= 0:
        return boxes

    # Phase 2: Reconcile box count when row character count is known
    while len(boxes) > expected and len(boxes) >= 2:
        # Merge the horizontally closest pair (e.g., quotes " or stencil parts)
        best_i = min(range(len(boxes) - 1), key=lambda i: boxes[i + 1][0] - boxes[i][2])
        boxes[best_i : best_i + 2] = [_box_union(boxes[best_i], boxes[best_i + 1])]

    while len(boxes) < expected and boxes:
        # Split the widest box at its lowest vertical-ink-count valley in the middle 50%
        widest_i = max(range(len(boxes)), key=lambda i: boxes[i][2] - boxes[i][0])
        bx0, by0, bx1, by1 = boxes[widest_i]
        bw = bx1 - bx0
        if bw < 8:
            break
        lo, hi = bx0 + max(2, bw // 4), bx1 - max(2, bw // 4)
        split_x = min(
            range(lo, hi),
            key=lambda x: sum(
                1 for y in range(by0, by1) if mono_bytes[y * img_w + x] == 0
            ),
        )
        left_b = _tight_box(mono_bytes, img_w, bx0, by0, split_x, by1)
        right_b = _tight_box(mono_bytes, img_w, split_x, by0, bx1, by1)
        if left_b and right_b:
            boxes[widest_i : widest_i + 1] = [left_b, right_b]
        else:
            break

    return boxes


def _tight_box(data: bytes, w: int, x0: int, y0: int, x1: int, y1: int) -> Box | None:
    min_x, max_x = w, -1
    min_y, max_y = y1, -1
    for y in range(y0, y1):
        row = data[y * w + x0 : y * w + x1]
        first = row.find(0)
        if first != -1:
            last = row.rfind(0)
            if y < min_y:
                min_y = y
            max_y = y
            if x0 + first < min_x:
                min_x = x0 + first
            if x0 + last > max_x:
                max_x = x0 + last
    if max_x < min_x or max_y < min_y:
        return None
    return (min_x, min_y, max_x + 1, max_y + 1)


def _parse_character_rows(
    characters: str | None, cols: int | None
) -> tuple[list[str], list[str] | None]:
    """Split characters into flat reading list and optional explicit row strings."""
    if not characters:
        return [], None
    raw_lines = [
        "".join(ch for ch in ln if not ch.isspace())
        for ln in characters.splitlines()
        if any(not ch.isspace() for ch in ln)
    ]
    flat = [ch for ln in raw_lines for ch in ln]
    if len(raw_lines) > 1:
        return flat, raw_lines
    if cols is not None and cols > 0 and flat:
        chunked = ["".join(flat[i : i + cols]) for i in range(0, len(flat), cols)]
        return flat, chunked
    return flat, None


def _row_baseline(items: list[tuple[str, Box]]) -> float:
    """Estimate baseline Y in pixels for one row, preferring flat-bottom letters."""
    flat = [b[3] for ch, b in items if ch in FLAT_BASE]
    if flat:
        return float(median(flat))
    grounded = [
        b[3] for ch, b in items if ch not in DESCENDERS and ch not in FLOATING_ONLY
    ]
    if grounded:
        row_h = max(1.0, median([b[3] - b[1] for _, b in items]))
        # Round letters overshoot ~1.8% below the flat baseline
        return float(median(grounded)) - row_h * 0.018
    return float(median([b[3] for _, b in items]))


def segment_reference(
    mono: Image.Image,
    characters: str | None = None,
    *,
    cols: int | None = None,
) -> list[SegmentedGlyph]:
    """Segment a binarized reference image into reading-order glyph boxes + baselines."""
    w, h = mono.size
    mono_bytes = mono.tobytes()
    comps = _find_components(mono)
    if not comps:
        raise ValueError(
            "No ink found in specimen sheet. Adjust threshold, crop, or invert."
        )

    flat_chars, explicit_rows = _parse_character_rows(characters, cols)
    rows = _cluster_rows(comps)

    # Determine expected box count per detected row when available
    row_boxes: list[list[Box]] = []
    if explicit_rows is not None and len(explicit_rows) == len(rows):
        for row, expected_line in zip(rows, explicit_rows, strict=True):
            row_boxes.append(_merge_row_boxes(row, mono_bytes, w, len(expected_line)))
    elif flat_chars and len(rows) == 1:
        row_boxes.append(_merge_row_boxes(rows[0], mono_bytes, w, len(flat_chars)))
    else:
        for row in rows:
            row_boxes.append(_merge_row_boxes(row, mono_bytes, w, None))

    total_boxes = sum(len(rb) for rb in row_boxes)

    # If explicit row layout was requested (e.g. cols=2 grid) and CC rows didn't match,
    # fall back cleanly to uniform grid ONLY when cols was explicitly requested.
    if flat_chars and total_boxes != len(flat_chars) and cols is not None and cols > 0:
        sheet = _tight_box(mono_bytes, w, 0, 0, w, h)
        if sheet is not None:
            sx0, sy0, sx1, sy1 = sheet
            grows = max(1, math.ceil(len(flat_chars) / cols))
            cw, ch_h = (sx1 - sx0) / cols, (sy1 - sy0) / grows
            grid_rows: dict[int, list[tuple[str, Box]]] = {}
            for idx, ch in enumerate(flat_chars):
                r, c = divmod(idx, cols)
                cx0, cx1 = (
                    max(0, math.floor(sx0 + c * cw)),
                    min(w, math.ceil(sx0 + (c + 1) * cw)),
                )
                cy0, cy1 = (
                    max(0, math.floor(sy0 + r * ch_h)),
                    min(h, math.ceil(sy0 + (r + 1) * ch_h)),
                )
                if b := _tight_box(mono_bytes, w, cx0, cy0, cx1, cy1):
                    grid_rows.setdefault(r, []).append((ch, b))
            out: list[SegmentedGlyph] = []
            for r_idx in sorted(grid_rows):
                base_y = _row_baseline(grid_rows[r_idx])
                for ch, b in grid_rows[r_idx]:
                    out.append(SegmentedGlyph(ch, b, r_idx, base_y))
            return out

    # Pair detected boxes with characters in reading order (preserving repeats!)
    paired_rows: list[list[tuple[str, Box]]] = []
    cursor = 0
    for r_boxes in row_boxes:
        row_items: list[tuple[str, Box]] = []
        for b in r_boxes:
            if flat_chars:
                if cursor >= len(flat_chars):
                    break
                ch = flat_chars[cursor]
                cursor += 1
            else:
                cursor += 1
                ch = f"#{cursor}"
            row_items.append((ch, b))
        if row_items:
            paired_rows.append(row_items)

    result: list[SegmentedGlyph] = []
    for r_idx, items in enumerate(paired_rows):
        base_y = _row_baseline(items)
        for ch, b in items:
            result.append(SegmentedGlyph(ch, b, r_idx, base_y))
    return result


def _compute_scale(cells: Sequence[SegmentedGlyph], vertical: VerticalMetrics) -> float:
    """Compute font units per image pixel from flat uppercase or lowercase heights."""
    flat_uc = [
        c.baseline_px - c.box[1]
        for c in cells
        if c.char in FLAT_CAPS and c.baseline_px - c.box[1] > 5
    ]
    if flat_uc:
        return vertical.cap_height / float(median(flat_uc))
    any_uc = [
        c.baseline_px - c.box[1]
        for c in cells
        if len(c.char) == 1 and c.char.isupper() and c.baseline_px - c.box[1] > 5
    ]
    if any_uc:
        return (vertical.cap_height + 12) / float(median(any_uc))
    flat_lc = [
        c.baseline_px - c.box[1]
        for c in cells
        if c.char in FLAT_LOWER
        and c.char not in ASCENDERS
        and c.baseline_px - c.box[1] > 5
    ]
    if flat_lc:
        return vertical.x_height / float(median(flat_lc))
    any_lc = [
        c.baseline_px - c.box[1]
        for c in cells
        if len(c.char) == 1
        and c.char.islower()
        and c.char not in ASCENDERS | DESCENDERS
        and c.baseline_px - c.box[1] > 5
    ]
    if any_lc:
        return (vertical.x_height + 10) / float(median(any_lc))
    return vertical.cap_height / float(
        median([max(1.0, c.box[3] - c.box[1]) for c in cells])
    )


def _calibrate_metrics(
    cells: Sequence[SegmentedGlyph], scale: float, current: VerticalMetrics
) -> tuple[VerticalMetrics, list[str]]:
    """Update vertical metrics from observed reference ink and report which were measured."""
    cap = current.cap_height
    measured: list[str] = []
    if any(len(c.char) == 1 and c.char.isupper() for c in cells):
        measured.append("cap_height")
    x_flat = [
        (c.baseline_px - c.box[1]) * scale
        for c in cells
        if c.char in {"v", "w", "x", "z"} and c.baseline_px - c.box[1] > 5
    ]
    x_round = [
        (c.baseline_px - c.box[1]) * scale - 12.0
        for c in cells
        if c.char in ROUND_LOWER_TOP and c.baseline_px - c.box[1] > 5
    ]
    if x_flat:
        x_height = round(median(x_flat))
        measured.append("x_height")
    elif x_round:
        x_height = round(median(x_round))
        measured.append("x_height")
    else:
        x_height = current.x_height
    x_height = max(100, min(cap, x_height))

    asc_vals = [
        (c.baseline_px - c.box[1]) * scale
        for c in cells
        if c.char in ASCENDERS and c.baseline_px - c.box[1] > 5
    ]
    if asc_vals:
        ascender = max(cap, round(median(asc_vals)))
        measured.append("ascender")
    else:
        ascender = max(cap, current.ascender)

    desc_vals = [
        (c.baseline_px - c.box[3]) * scale
        for c in cells
        if c.char in set("gjpqy") and c.box[3] - c.baseline_px > 4
    ]
    if desc_vals:
        descender = min(-50, round(median(desc_vals)))
        measured.append("descender")
    else:
        descender = current.descender
    return (
        VerticalMetrics(
            ascender=min(12000, max(cap, ascender)),
            cap_height=cap,
            x_height=x_height,
            descender=max(-12000, min(-1, descender)),
        ),
        measured,
    )


def _strip_tiny_handles(contours: Sequence[Contour]) -> None:
    """Remove sub-3u degenerate handle stubs produced by raster tracing."""
    for c in contours:
        for p in c.points:
            if (
                p.incoming
                and math.hypot(p.incoming[0] - p.x, p.incoming[1] - p.y) < 3.0
            ):
                p.incoming = None
            if (
                p.outgoing
                and math.hypot(p.outgoing[0] - p.x, p.outgoing[1] - p.y) < 3.0
            ):
                p.outgoing = None


def _trace_cell(
    gray: Image.Image,
    box: Box,
    scale: float,
    baseline_px: float,
    threshold: int,
    tolerance: float,
) -> list[Contour]:
    w, h = gray.size
    x0, y0, x1, y1 = (
        max(0, box[0] - 4),
        max(0, box[1] - 4),
        min(w, box[2] + 4),
        min(h, box[3] + 4),
    )
    crop = gray.crop((x0, y0, x1, y1))
    up = (
        max(2, min(4, math.ceil(360 / max(1, max(crop.size)))))
        if max(crop.size) < 360
        else 1
    )
    if up > 1:
        crop = crop.resize(
            (crop.width * up, crop.height * up), Image.Resampling.BICUBIC
        ).filter(ImageFilter.GaussianBlur(radius=0.9))
    cutoff = min(254, threshold)
    mono = crop.point(lambda v: 0 if v <= cutoff else 255)
    eff = scale / up
    path = vtrace_path(
        mono,
        eff,
        eff,
        0.0,
        (baseline_px - y0) * scale,
        filter_speckle=8,
        length_threshold=8.0,
        corner_threshold=60,
        splice_threshold=45,
    )
    fit_tol = max(tolerance, min(3.2, scale * 0.40))
    contours = [
        c
        for c in curve_fit.fit_pathops(
            path, tolerance=fit_tol, corner_angle=40.0, insert_extrema_nodes=True
        )
        if abs(contour_area(c)) >= 120.0
    ][:64]
    _strip_tiny_handles(contours)
    return contours


def _dedupe_cells(cells: Sequence[SegmentedGlyph]) -> list[SegmentedGlyph]:
    """When characters repeat (e.g. 'KESTREL SANS'), keep the largest/cleanest box per char."""
    best: dict[str, SegmentedGlyph] = {}
    order: list[str] = []
    for cell in cells:
        area = (cell.box[2] - cell.box[0]) * (cell.box[3] - cell.box[1])
        prev = best.get(cell.char)
        if prev is None:
            order.append(cell.char)
            best[cell.char] = cell
        else:
            prev_area = (prev.box[2] - prev.box[0]) * (prev.box[3] - prev.box[1])
            if area > prev_area:
                best[cell.char] = cell
    return [best[ch] for ch in order]


def import_sheet(
    family: Family,
    path: str | Path,
    characters: str,
    *,
    cols: int | None = None,
    crop: Sequence[int] | None = None,
    threshold: int | None = None,
    invert: bool | None = None,
    simplify_tolerance: float = 1.5,
    auto_space_mode: str | None = "proportional",
    monospace_advance: int = 600,
    update_metrics: bool = True,
) -> tuple[Family, dict[str, Any]]:
    if not any(not c.isspace() for c in characters):
        raise ValueError("Provide at least one non-space character to import.")
    gray, mono, used_thresh, used_invert, _, crop_box = prepare_reference_image(
        path, crop=crop, threshold=threshold, invert=invert
    )
    all_cells = segment_reference(mono, characters, cols=cols)
    if not all_cells:
        raise ValueError("Could not segment any glyph ink from the specimen sheet.")
    cells = _dedupe_cells(all_cells)
    scale = _compute_scale(cells, family.vertical)
    working = family.model_copy(deep=True)
    measured_metrics: list[str] = []
    if update_metrics:
        working.vertical, measured_metrics = _calibrate_metrics(
            cells, scale, working.vertical
        )

    imported: list[str] = []
    skipped: list[str] = []
    used_ids = {g.id for g in working.glyphs}
    for cell in cells:
        contours = _trace_cell(
            gray, cell.box, scale, cell.baseline_px, used_thresh, simplify_tolerance
        )
        if not contours:
            skipped.append(cell.char)
            continue
        g = next((g for g in working.glyphs if g.char == cell.char), None)
        if g is None:
            gid = readable_glyph_id(cell.char, used=used_ids)
            used_ids.add(gid)
            g = Glyph(id=gid, char=cell.char, contours=contours)
            working.glyphs.append(g)
        else:
            g.contours = contours
        with suppress(ValueError):
            path_tools.harmonize_contour(
                g,
                HarmonizeContour(
                    op="harmonize_contour", glyph=g.id, max_angle=28.0, mode="align"
                ),
            )
        precision.clean_contours(g, list(g.contours), extrema=True, degenerates=True)
        imported.append(cell.char)
    if not imported:
        raise ValueError(
            "Tracing produced no usable contours. Check threshold, crop, or invert."
        )
    if auto_space_mode in ("proportional", "monospace"):
        by_char = {g.char: g.id for g in working.glyphs if g.char}
        spacing.auto_space(
            working,
            AutoSpace(
                op="auto_space",
                glyphs=[by_char[c] for c in imported if c in by_char],
                mode="monospace" if auto_space_mode == "monospace" else "proportional",
                advance=monospace_advance,
            ),
        )
    validated = Family.model_validate_json(working.model_dump_json())
    flat = resolved(validated)
    stems = structure.reference_stems(validated, flat)
    return validated, {
        "imported_count": len(imported),
        "imported_characters": "".join(imported),
        "skipped_characters": "".join(skipped),
        "scale_units_per_px": round(scale, 3),
        "threshold": used_thresh,
        "inverted": used_invert,
        "crop": list(crop_box),
        "reference_profile": {
            "cap_height": validated.vertical.cap_height,
            "x_height": validated.vertical.x_height,
            "ascender": validated.vertical.ascender,
            "descender": validated.vertical.descender,
            "x_to_cap_ratio": round(
                validated.vertical.x_height / max(1, validated.vertical.cap_height), 3
            ),
            "measured_metrics": measured_metrics,
            "measured_stems": {k: round(v, 1) for k, v in stems.items()},
        },
    }


def _tight_mask_from_image(mono_crop: Image.Image, box_size: int = 84) -> Image.Image:
    inv = mono_crop.point(lambda v: 255 if v < 128 else 0)
    bb = inv.getbbox()
    out = Image.new("L", (box_size, box_size), 0)
    if not bb:
        return out
    tight = inv.crop(bb)
    scale = (box_size - 8) / max(1, max(tight.size))
    nw, nh = max(1, round(tight.width * scale)), max(1, round(tight.height * scale))
    resized = tight.resize((nw, nh), Image.Resampling.BILINEAR).point(
        lambda v: 255 if v >= 128 else 0
    )
    out.paste(resized, ((box_size - nw) // 2, (box_size - nh) // 2))
    return out


def _mask_bits(mask: Image.Image) -> int:
    return int.from_bytes(mask.convert("1", dither=Image.Dither.NONE).tobytes(), "big")


def _shift_mask(mask: Image.Image, dx: int, dy: int) -> Image.Image:
    if dx == 0 and dy == 0:
        return mask
    shifted = Image.new("L", mask.size, 0)
    shifted.paste(mask, (dx, dy))
    return shifted


def _align_masks(
    ref_mask: Image.Image, font_mask: Image.Image
) -> tuple[Image.Image, float]:
    """Align within +-1 px to eliminate integer centering jitter in IoU/diff tiles."""
    ref_bits = _mask_bits(ref_mask)

    def score_for(mask: Image.Image) -> float:
        cand_bits = _mask_bits(mask)
        union = (ref_bits | cand_bits).bit_count()
        return round((ref_bits & cand_bits).bit_count() / union, 4) if union else 0.0

    best_mask = font_mask
    best_iou = score_for(font_mask)
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            if dx == 0 and dy == 0:
                continue
            cand = _shift_mask(font_mask, dx, dy)
            score = score_for(cand)
            if score > best_iou:
                best_iou = score
                best_mask = cand
    return best_mask, best_iou


_DIFF_BG = (0xFA, 0xF9, 0xF5)
_DIFF_REF_ONLY = (0xDC, 0x26, 0x26)
_DIFF_FONT_ONLY = (0x25, 0x63, 0xEB)
_DIFF_OVERLAP = (0x26, 0x2A, 0x30)


def _diff_tile(ref_mask: Image.Image, font_mask: Image.Image) -> Image.Image:
    """Render overlap=dark gray, missing-from-font=red, extra-in-font=blue."""
    out = Image.new("RGB", ref_mask.size, _DIFF_BG)
    out.paste(_DIFF_REF_ONLY, mask=ref_mask)
    out.paste(_DIFF_FONT_ONLY, mask=font_mask)
    overlap = ImageChops.darker(ref_mask, font_mask)
    out.paste(_DIFF_OVERLAP, mask=overlap)
    return out


def render_reference_sheet(
    family: Family,
    reference_path: str | Path,
    *,
    characters: str | None = None,
    crop: Sequence[int] | None = None,
    threshold: int | None = None,
    invert: bool | None = None,
    cols: int | None = None,
    otf_bytes: bytes | None = None,
) -> tuple[bytes, dict[str, Any]]:
    """Render a visual reference inspection sheet with segmentation overlay and side-by-side diff."""
    gray, mono, used_thresh, used_invert, orig_size, crop_box = prepare_reference_image(
        reference_path, crop=crop, threshold=threshold, invert=invert
    )
    cells = segment_reference(mono, characters, cols=cols)
    deduped = _dedupe_cells(cells)

    # Top panel: annotated reference image with pixel coordinate rulers and boxes
    rw, rh = gray.size
    max_w = 1080
    preview_scale = min(1.0, max_w / max(1, rw))
    pw, ph = max(1, round(rw * preview_scale)), max(1, round(rh * preview_scale))
    pad_l, pad_t = 48, 28
    top_h = ph + pad_t + 16

    # Check matching glyphs in current family for side-by-side + diff comparison
    by_char = {g.char: g for g in family.glyphs if g.char and g.contours}
    all_matches = [c for c in deduped if c.char in by_char]
    matches = all_matches[:16]
    omitted_matches = max(0, len(all_matches) - len(matches))

    tile_w, tile_h = 286, 118
    grid_cols = 3
    grid_rows = math.ceil(len(matches) / grid_cols) if matches else 0
    comp_h = (32 + grid_rows * tile_h + 12) if matches else 0

    total_w = max(pw + pad_l + 24, grid_cols * tile_w + 32 if matches else 640)
    total_h = 40 + top_h + comp_h
    canvas = Image.new("RGB", (total_w, total_h), "#f7f6f1")
    draw = ImageDraw.Draw(canvas)
    draw.rectangle((0, 0, total_w, 38), fill="#20262c")
    header = (
        f"Reference · {Path(reference_path).name} · {orig_size[0]}x{orig_size[1]}px · "
        f"thresh={used_thresh} · invert={used_invert} · {len(cells)} boxes"
    )
    draw.text((16, 12), header, fill="#f7f6f1")

    ref_rgb = gray.convert("RGB").resize((pw, ph), Image.Resampling.BILINEAR)
    canvas.paste(ref_rgb, (pad_l, 40 + pad_t))
    draw.rectangle((pad_l, 40 + pad_t, pad_l + pw, 40 + pad_t + ph), outline="#94a3b8")

    # Pixel coordinate ticks
    step_x = max(100, (rw // 6 // 50) * 50 or 100)
    for gx in range(0, rw + 1, step_x):
        sx = pad_l + round(gx * preview_scale)
        draw.line([(sx, 40 + pad_t - 5), (sx, 40 + pad_t)], fill="#475569")
        draw.text((sx + 2, 40 + 6), str(crop_box[0] + gx), fill="#475569")
    step_y = max(50, (rh // 4 // 50) * 50 or 50)
    for gy in range(0, rh + 1, step_y):
        sy = 40 + pad_t + round(gy * preview_scale)
        draw.line([(pad_l - 5, sy), (pad_l, sy)], fill="#475569")
        draw.text((4, sy - 6), str(crop_box[1] + gy), fill="#475569")

    # Overlay baselines and boxes
    seen_rows: set[int] = set()
    for cell in cells:
        if cell.row_index not in seen_rows:
            seen_rows.add(cell.row_index)
            by = 40 + pad_t + round(cell.baseline_px * preview_scale)
            draw.line([(pad_l, by), (pad_l + pw, by)], fill="#2563eb", width=1)
        x0, y0, x1, y1 = (
            pad_l + round(cell.box[0] * preview_scale),
            40 + pad_t + round(cell.box[1] * preview_scale),
            pad_l + round(cell.box[2] * preview_scale),
            40 + pad_t + round(cell.box[3] * preview_scale),
        )
        draw.rectangle((x0, y0, x1, y1), outline="#16a34a", width=2)
        draw.text((x0 + 2, max(40 + pad_t, y0 - 13)), cell.char, fill="#15803d")

    comparison: list[dict[str, Any]] = []
    if matches:
        data = otf_bytes if otf_bytes is not None else font_bytes(family, "otf")
        with TTFont(BytesIO(data), lazy=True) as tt:
            gid_map = {name: i for i, name in enumerate(tt.getGlyphOrder())}
        rf = raster_font(data, 150)

        cy0 = 40 + top_h
        draw.rectangle((0, cy0, total_w, cy0 + 26), fill="#e2e8f0")
        draw.text(
            (16, cy0 + 6),
            "Comparison · [Reference] [Fontcel] [Diff: red=missing ref, blue=extra font]",
            fill="#0f172a",
        )
        box_sz = 84
        for idx, cell in enumerate(matches):
            r, c = divmod(idx, grid_cols)
            tx = 16 + c * tile_w
            ty = cy0 + 32 + r * tile_h
            draw.rectangle(
                (tx, ty, tx + tile_w - 8, ty + tile_h - 8),
                fill="#faf9f5",
                outline="#cbd5e1",
            )
            ref_crop = mono.crop(cell.box)
            ref_mask = _tight_mask_from_image(ref_crop, box_sz)

            g = by_char[cell.char]
            gname = glyph_name(g)
            if gname not in gid_map:
                continue
            pua = chr(0xF0000 + gid_map[gname])
            f_canvas = Image.new("L", (360, 280), 255)
            ImageDraw.Draw(f_canvas).text((48, 210), pua, font=rf, fill=0, anchor="ls")
            font_mask = _tight_mask_from_image(f_canvas, box_sz)

            aligned_font_mask, iou = _align_masks(ref_mask, font_mask)
            comparison.append(
                {
                    "char": cell.char,
                    "iou": iou,
                    "ref_box": list(cell.box),
                }
            )
            ref_tile = ImageOps.invert(ref_mask).convert("RGB")
            font_tile = ImageOps.invert(aligned_font_mask).convert("RGB")
            diff_tile = _diff_tile(ref_mask, aligned_font_mask)
            canvas.paste(ref_tile, (tx + 6, ty + 20))
            canvas.paste(font_tile, (tx + 96, ty + 20))
            canvas.paste(diff_tile, (tx + 186, ty + 20))
            label = f"{cell.char}  IoU {round(iou * 100)}%"
            col = "#15803d" if iou >= 0.85 else "#b45309" if iou >= 0.7 else "#b91c1c"
            draw.text((tx + 8, ty + 4), label, fill=col)

    buf = BytesIO()
    canvas.quantize(
        colors=128,
        method=Image.Quantize.FASTOCTREE,
        dither=Image.Dither.NONE,
    ).save(buf, format="PNG", compress_level=6)
    mean_iou = (
        round(sum(x["iou"] for x in comparison) / len(comparison), 4)
        if comparison
        else None
    )
    info: dict[str, Any] = {
        "mode": "reference",
        "image_size": list(orig_size),
        "crop": list(crop_box),
        "threshold": used_thresh,
        "inverted": used_invert,
        "detected_count": len(cells),
        "rows": len({c.row_index for c in cells}),
        "boxes": [
            {"char": c.char, "row": c.row_index, "box": list(c.box)} for c in cells[:64]
        ],
    }
    if comparison:
        info["mean_iou"] = mean_iou
        info["comparison"] = comparison
    if omitted_matches:
        info["omitted_matches"] = omitted_matches
    return buf.getvalue(), info
