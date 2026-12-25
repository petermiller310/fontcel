from __future__ import annotations

import base64
import html
import math
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from io import BytesIO
from typing import Any, Literal

from fontTools import unicodedata as ft_ud
from fontTools.misc.bezierTools import calcCubicParameters, cubicPointAtT
from fontTools.ttLib import TTFont
from PIL import Image, ImageDraw

from . import critique, path_tools, precision, structure
from .drawing import bearings, bounds, resolved
from .font import (
    ShapingFont,
    compiled_feature_tags,
    font_bytes,
    proof_row,
    proof_size,
    raster_font,
    render_rows,
)
from .geometry_types import GridPoint
from .model import (
    Family,
    Glyph,
    GlyphStatus,
    Point,
    all_unicodes,
    by_id,
    effective_axes,
    glyph_name,
    production_glyph_name,
)
from .precision import controls

_HEX_UUID = re.compile(r"^[0-9a-f]{32}$")
_HEAT_R = [
    round(230 - 30 * min(1.0, (v / 255 - 0.72) / 0.25))
    if v / 255 > 0.72
    else round(250 - v / 255 * 230)
    for v in range(256)
]
_HEAT_G = [
    round(90 * (1.0 - min(1.0, (v / 255 - 0.72) / 0.25)))
    if v / 255 > 0.72
    else round(250 - v / 255 * 230)
    for v in range(256)
]


def encode_png(img: Image.Image, *, colors: int = 64) -> bytes:
    """Encode a proof or critique raster cleanly as an indexed PNG (fast & ~60% smaller)."""
    out = BytesIO()
    if img.mode == "RGB":
        pal = img.quantize(
            colors=colors,
            method=Image.Quantize.FASTOCTREE,
            dither=Image.Dither.NONE,
        )
        pal.save(out, format="PNG", compress_level=6)
    else:
        img.save(out, format="PNG", compress_level=6)
    return out.getvalue()


def _glyph_order_map(data: bytes) -> dict[str, int]:
    with TTFont(BytesIO(data), lazy=True) as tt:
        return {name: i for i, name in enumerate(tt.getGlyphOrder())}


def _ascii_header(g: Glyph) -> str:
    gname = glyph_name(g)
    if g.char and not g.char.isspace():
        if g.char.isascii():
            return f"{g.char} ({gname})"
        return f"U+{ord(g.char):04X} ({gname})"
    return gname


def _tile_label(g: Glyph) -> str:
    readable_id = g.id if g.id.isascii() and not _HEX_UUID.fullmatch(g.id) else ""
    if g.char and not g.char.isspace():
        if g.char.isascii():
            return (
                f"{g.char} ({readable_id})"
                if readable_id and readable_id != g.char
                else g.char
            )[:26]
        tag = readable_id or glyph_name(g)
        return f"U+{ord(g.char):04X} {tag}"[:26]
    return (readable_id or glyph_name(g))[:26]


def _heat_luts(hot: float) -> tuple[list[int], list[int]]:
    if abs(hot - 0.72) < 1e-6:
        return _HEAT_R, _HEAT_G
    span = max(0.05, 1.0 - hot)
    r = [
        round(230 - 30 * min(1.0, (v / 255 - hot) / span))
        if v / 255 > hot
        else round(250 - (v / 255 / max(0.01, hot)) * 220)
        for v in range(256)
    ]
    g = [
        round(90 * (1.0 - min(1.0, (v / 255 - hot) / span)))
        if v / 255 > hot
        else round(250 - (v / 255 / max(0.01, hot)) * 220)
        for v in range(256)
    ]
    return r, g


def _heatmap_tile(
    blurred: Image.Image, box: int = 140, hot: float = 0.72
) -> Image.Image:
    hr, hg = _heat_luts(hot)
    colored = Image.merge(
        "RGB",
        (blurred.point(hr), blurred.point(hg), blurred.point(hg)),
    )
    pad = 8
    limit = box - 2 * pad
    scale = min(limit / max(1, colored.width), limit / max(1, colored.height), 2.0)
    nw = max(1, round(colored.width * scale))
    nh = max(1, round(colored.height * scale))
    resized = colored.resize((nw, nh), Image.Resampling.BILINEAR)
    tile = Image.new("RGB", (box, box), (250, 250, 250))
    tile.paste(resized, ((box - nw) // 2, (box - nh) // 2))
    return tile


def _cubic_polyline(
    a: Point, b: Point, xy: Callable[[float, float], GridPoint]
) -> list[GridPoint]:
    if not a.outgoing and not b.incoming:
        return [xy(a.x, a.y), xy(b.x, b.y)]
    curve = controls(a, b)
    return [xy(*cubicPointAtT(*curve, i / 24)) for i in range(25)]


def _draw_comb(
    draw: ImageDraw.ImageDraw,
    glyph: Glyph,
    xy: Callable[[float, float], GridPoint],
    scale: float,
) -> None:
    comb_s = 3200.0 * scale
    for c in glyph.contours:
        for i, a in enumerate(c.points):
            b = c.points[(i + 1) % len(c.points)]
            if not a.outgoing and not b.incoming:
                continue
            curve = controls(a, b)
            aa, bb, cc, _ = calcCubicParameters(*curve)
            tips: list[GridPoint] = []
            for s in range(1, 16):
                t = s / 16.0
                dx, dy = (
                    3 * aa[0] * t * t + 2 * bb[0] * t + cc[0],
                    3 * aa[1] * t * t + 2 * bb[1] * t + cc[1],
                )
                ddx, ddy = 6 * aa[0] * t + 2 * bb[0], 6 * aa[1] * t + 2 * bb[1]
                spd = math.hypot(dx, dy)
                if spd < 1e-6:
                    continue
                tooth = max(-36.0, min(36.0, ((dx * ddy - dy * ddx) / spd**3) * comb_s))
                base = xy(*cubicPointAtT(*curve, t))
                tip = (
                    round(base[0] - dy / spd * tooth),
                    round(base[1] - dx / spd * tooth),
                )
                draw.line([base, tip], fill="#60a5fa", width=1)
                tips.append(tip)
            if len(tips) >= 2:
                draw.line(tips, fill="#2563eb", width=1)


def _shaped_line(
    draw: ImageDraw.ImageDraw,
    shaper: ShapingFont,
    font: Any,
    text: str,
    size: int,
    ox: int,
    by: int,
    fill: str,
    max_x: int | None = None,
) -> None:
    scale = size / float(shaper.upm or 1000)
    for item in shaper.shape(text)["items"]:
        x = ox + item["x"] * scale
        if max_x is not None and x + item["advance"] * scale > max_x:
            break
        draw.text(
            (x, by - item["y"] * scale),
            chr(0xF0000 + item["index"]),
            font=font,
            fill=fill,
            anchor="ls",
        )


def _control_string(ch: str, avail: set[str]) -> str:
    if ch.isupper() or ch.isdigit():
        f = "H" if "H" in avail else "I" if "I" in avail else ch
        r = "O" if "O" in avail else "0" if "0" in avail else ch
    else:
        f = "n" if "n" in avail else "H" if "H" in avail else ch
        r = "o" if "o" in avail else "O" if "O" in avail else ch
    return f"{f}{f}{ch}{f}{f}  {r}{r}{ch}{r}{r}"


def _draw_polarity_columns(
    draw: ImageDraw.ImageDraw,
    data: bytes,
    shaper: ShapingFont,
    lines: list[str],
    sizes: list[int],
    y0: int,
    width: int,
    height: int,
) -> None:
    mid = width // 2
    draw.rectangle((0, y0, mid, height), fill="#ffffff")
    draw.rectangle((mid, y0, width, height), fill="#181c21")
    font_cache: dict[int, Any] = {}

    def font_at(px: int) -> Any:
        if px not in font_cache:
            font_cache[px] = raster_font(data, px)
        return font_cache[px]

    for bx, fg, lfg, mx in (
        (20, "#191e23", "#64748b", mid - 18),
        (mid + 20, "#edf1f5", "#94a3b8", width - 18),
    ):
        y = y0 + 18
        avail_w = mx - bx
        for sz in sizes:
            draw.text((bx, y), f"{sz} px", fill=lfg)
            y += 18
            for ln in lines:
                run_w = shaper.shape(ln)["width"] * sz / float(shaper.upm or 1000)
                eff = (
                    max(12, math.floor(sz * avail_w / run_w))
                    if run_w > avail_w and run_w > 0
                    else sz
                )
                _shaped_line(
                    draw,
                    shaper,
                    font_at(eff),
                    ln,
                    eff,
                    bx,
                    y + round(sz * 0.9),
                    fg,
                    max_x=mx,
                )
                y += round(sz * 1.5)
            y += 8


def critique_sheet(
    family: Family,
    glyph_ids: Sequence[str] | None = None,
    *,
    compare_controls: bool = True,
    show_comb: bool = True,
    otf_bytes: bytes | None = None,
) -> tuple[bytes, dict[str, Any]]:
    flat = resolved(family)
    targets = (
        [by_id(family.glyphs, gid) for gid in dict.fromkeys(glyph_ids)][:6]
        if glyph_ids
        else (
            [g for g in family.glyphs if flat[g.id].contours][:4] or family.glyphs[:1]
        )
    )
    data = otf_bytes if otf_bytes is not None else font_bytes(family)
    gid_map = _glyph_order_map(data)
    shaper = ShapingFont(family, data)
    avail = {g.char for g in family.glyphs if g.char}
    row_h, lw, rw = 340, 520, 420
    tw = lw + rw
    ctrl = [
        _control_string(g.char, avail)
        for g in targets
        if compare_controls and g.char and not g.char.isspace()
    ]
    th = 38 + len(targets) * row_h + ((36 + len(ctrl) * 64) if ctrl else 0)
    img = Image.new("RGB", (tw, th), "#f7f6f1")
    draw = ImageDraw.Draw(img)
    draw.rectangle((0, 0, tw, 38), fill="#20262c")
    draw.text(
        (16, 12),
        f"{family.name} · Glyph Anatomy & Optical Critique ({len(targets)} glyphs)",
        fill="#f7f6f1",
    )
    v = family.vertical
    upm = family.units_per_em
    y_min = min(v.descender - round(upm * 0.06), -round(upm * 0.26))
    y_max = max(v.ascender + round(upm * 0.06), round(upm * 0.86))
    scale = (row_h - 56) / (y_max - y_min)
    big_font, solid_font, blur_font = (
        raster_font(data, max(12, round(upm * scale))),
        raster_font(data, 120),
        raster_font(data, critique.OPTICAL_SIZE),
    )
    ink_cache = structure.ink_contours_for(flat)
    stems = structure.reference_stems(family, flat, ink_cache=ink_cache)
    weights = [
        i
        for i in structure.weight_issues(
            family, flat, stems=stems, ink_cache=ink_cache
        )[0]
        if i["glyph"]
    ]
    ref_peaks: list[float] = []
    for ref_g in family.glyphs:
        ref_gn = production_glyph_name(ref_g)
        if (
            ref_g.export
            and ref_gn in gid_map
            and ref_g.char in {"H", "O", "n", "o"}
            and flat[ref_g.id].contours
        ):
            ref_m = critique.optical_blur(blur_font, chr(0xF0000 + gid_map[ref_gn]))
            if ref_m is not None:
                ref_peaks.append(ref_m[2])
    ref_peak = sorted(ref_peaks)[len(ref_peaks) // 2] if ref_peaks else 0.60
    heat_hot = min(0.96, max(0.72, round(ref_peak + 0.12, 2)))
    rows: list[dict[str, Any]] = []
    for idx, g in enumerate(targets):
        y0 = 38 + idx * row_h
        draw.rectangle((0, y0, tw, y0 + row_h), fill="#faf9f5", outline="#d8dde2")
        draw.line([(lw, y0), (lw, y0 + row_h)], fill="#d8dde2")
        ink = flat[g.id]
        box = bounds(ink)
        lsb, rsb = bearings(ink, box)
        sx = min(
            scale,
            (lw - 48)
            / max(
                1.0,
                max(g.advance + 80.0, box[2] + 80.0, 720.0) - min(-80.0, box[0] - 80.0),
            ),
        )
        ox, oy = (
            lw / 2.0 - (min(0.0, box[0]) + max(float(g.advance), box[2])) / 2.0 * sx,
            y0 + 28 + y_max * sx,
        )

        def xy(
            wx: float, wy: float, ox: float = ox, oy: float = oy, s: float = sx
        ) -> GridPoint:
            return round(ox + wx * s), round(oy - wy * s)

        for by in (0, v.x_height, v.cap_height):
            draw.rectangle(
                (12, xy(0, by + 14)[1], lw - 12, xy(0, by - 14)[1]), fill="#eef6f2"
            )
        for gy, col in (
            (v.descender, "#cbd5e1"),
            (0, "#475569"),
            (v.x_height, "#94a3b8"),
            (v.cap_height, "#94a3b8"),
            (v.ascender, "#cbd5e1"),
        ):
            draw.line([(12, xy(0, gy)[1]), (lw - 12, xy(0, gy)[1])], fill=col)
        for gx in (0, g.advance):
            draw.line(
                [(xy(gx, 0)[0], y0 + 18), (xy(gx, 0)[0], y0 + row_h - 14)],
                fill="#cbd5e1",
            )
        gn_idx = gid_map.get(production_glyph_name(g))
        ch_pua = chr(0xF0000 + gn_idx) if gn_idx is not None else ""
        pfont = (
            big_font
            if abs(sx - scale) < 1e-4
            else raster_font(data, max(12, round(upm * sx)))
        )
        if ch_pua:
            draw.text(xy(0, 0), ch_pua, font=pfont, fill="#dde6ee", anchor="ls")
        if show_comb:
            _draw_comb(draw, g, xy, sx)
        kinks: list[dict[str, Any]] = []
        for c in g.contours:
            for i, a in enumerate(c.points):
                draw.line(
                    _cubic_polyline(a, c.points[(i + 1) % len(c.points)], xy),
                    fill="#1e293b",
                    width=2,
                )
            for i, p in enumerate(c.points):
                nx, ny = xy(p.x, p.y)
                for h in (p.incoming, p.outgoing):
                    if h:
                        hx, hy = xy(*h)
                        draw.line([(nx, ny), (hx, hy)], fill="#94a3b8")
                        draw.ellipse(
                            (hx - 2, hy - 2, hx + 2, hy + 2),
                            fill="#ffffff",
                            outline="#64748b",
                        )
                _, _, gap, arms = path_tools.join(c, i)
                if gap is not None and 2.0 < gap < 45.0 and any(arms):
                    kinks.append(
                        {"point": p.id, "angle": round(gap, 1), "at": (p.x, p.y)}
                    )
                    draw.ellipse(
                        (nx - 7, ny - 7, nx + 7, ny + 7), outline="#dc2626", width=2
                    )
                    draw.text((nx + 9, ny - 6), f"{gap:.0f}°", fill="#b91c1c")
                if p.smooth:
                    draw.ellipse(
                        (nx - 3, ny - 3, nx + 3, ny + 3),
                        fill="#10b981",
                        outline="#065f46",
                    )
                else:
                    draw.rectangle(
                        (nx - 3, ny - 3, nx + 3, ny + 3),
                        fill="#1d4ed8",
                        outline="#1e3a8a",
                    )
        exts = [f for f in precision.findings(g.contours) if f["kind"] == "extremum"]
        for ex in exts:
            ex_x, ex_y = xy(*ex["at"])
            draw.polygon(
                [
                    (ex_x, ex_y - 5),
                    (ex_x + 5, ex_y),
                    (ex_x, ex_y + 5),
                    (ex_x - 5, ex_y),
                ],
                fill="#f59e0b",
                outline="#92400e",
            )
        found = structure.glyph_issues(
            g,
            ink,
            stems.get(structure.case_of(g.char), next(iter(stems.values()), None)),
            ink_entry=ink_cache.get(g.id),
        ) + [i for i in weights if i["glyph"] == g.id]
        for number, issue in enumerate(found, start=1):
            if "at" not in issue:
                continue
            ix, iy = xy(*issue["at"])
            draw.ellipse(
                (ix - 15, iy - 15, ix + 15, iy + 15), outline="#dc2626", width=3
            )
            draw.text((ix + 18, iy - 18), str(number), fill="#b91c1c")
        draw.text((16, y0 + 8), _ascii_header(g), fill="#1e293b")
        rx0 = lw + 18
        draw.text((rx0, y0 + 10), "Solid ink", fill="#64748b")
        if ch_pua:
            draw.text(
                (rx0 + 24, y0 + 150),
                ch_pua,
                font=solid_font,
                fill="#111827",
                anchor="ls",
            )
        draw.text((rx0 + 200, y0 + 10), "Optical color (blur)", fill="#64748b")
        peak = 0.0
        if ink.contours and ch_pua:
            measured = critique.optical_blur(blur_font, ch_pua)
            if measured is not None:
                blurred, _, peak = measured
                img.paste(
                    _heatmap_tile(blurred, 140, hot=heat_hot), (rx0 + 200, y0 + 30)
                )
                draw.rectangle(
                    (rx0 + 200, y0 + 30, rx0 + 340, y0 + 170), outline="#cbd5e1"
                )
        py = (
            round(v.cap_height * 0.36) if g.char.isupper() else round(v.x_height * 0.48)
        )
        g_path = precision.glyph_path(ink) if ink.contours else None
        hs = (
            precision.ink_spans(
                ink,
                (math.floor(box[0]) - 2, py),
                (math.ceil(box[2]) + 2, py),
                path=g_path,
            )
            if ink.contours
            else []
        )
        mx = round((box[0] + box[2]) / 2)
        vs = (
            precision.ink_spans(
                ink,
                (mx, math.floor(box[1]) - 2),
                (mx, math.ceil(box[3]) + 2),
                path=g_path,
            )
            if ink.contours
            else []
        )
        nc = sum(len(c.points) for c in g.contours)
        ink_entry = ink_cache.get(g.id)
        strokes = sorted(
            {
                f"{s.width:.0f} {s.kind}"
                for s in structure.stroke_widths(ink_entry[1] if ink_entry else [], 90)
                if s.kind != "horizontal" and s.width < s.length * 1.2
            }
        )
        for li, line in enumerate(
            (
                f"Advance: {g.advance}   LSB: {lsb}   RSB: {rsb}",
                f"Bounds: [{box[0]:.0f}, {box[1]:.0f}, {box[2]:.0f}, {box[3]:.0f}]",
                f"Contours: {len(g.contours)}   Nodes: {nc}   Kinks: {len(kinks)}   Extrema: {len(exts)}",
                f"Strokes, square to edge: {', '.join(strokes[:4]) or 'none straight'}",
                f"Level cut @y={py}: {hs[:3]}   upright cut @x={mx}: {vs[:3]}",
                f"Optical peak darkness: {peak:.2f} (red > {heat_hot:.2f})",
            )
        ):
            draw.text((rx0, y0 + 180 + li * 18), line, fill="#334155")
        for number, issue in enumerate(found[:2], start=1):
            draw.text(
                (rx0, y0 + 292 + (number - 1) * 18),
                f"{number}. {issue['kind'].replace('_', ' ')}"
                + (f" at {tuple(issue['at'])}" if "at" in issue else ""),
                fill="#b91c1c",
            )
        rows.append(
            {
                "glyph": g.id,
                "char": g.char,
                "advance": g.advance,
                "bearings": [lsb, rsb],
                "bounds": [round(x, 1) for x in box],
                "nodes": nc,
                "kinks": kinks,
                "missing_extrema": len(exts),
                "stroke_widths": strokes,
                "level_cut": hs,
                "upright_cut": vs,
                "problems": [i["message"] for i in found],
                "optical_peak_darkness": round(peak, 3),
            }
        )
    if ctrl:
        cy = 38 + len(targets) * row_h
        draw.rectangle((0, cy, tw, th), fill="#ffffff", outline="#d8dde2")
        draw.text(
            (16, cy + 10), "Control-glyph rhythm & weight check (54 px)", fill="#475569"
        )
        cf = raster_font(data, 54)
        for li, txt in enumerate(ctrl):
            _shaped_line(draw, shaper, cf, txt, 54, 24, cy + 78 + li * 64, "#111827")
    return encode_png(img, colors=96), {"glyphs": rows, "width": tw, "height": th}


_SCRIPT_SAMPLES: dict[str, list[str]] = {
    "Cyrl": ["АБВГДЕЖЗИЙКЛМНОПРСТУФХЦЧШЩЫЭЮЯ", "абвгдежзийклмнопрстуфхцчшщыэюя"],
    "Grek": ["ΑΒΓΔΕΖΗΘΙΚΛΜΝΞΟΠΡΣΤΥΦΧΨΩ", "αβγδεζηθικλμνξοπρστυφχψω"],
    "Arab": ["ابجدهوزحطيكلمنسعفصقرشتثخذضظغ", "سلام عليكم العربية"],
    "Hebr": ["אבגדהוזחטיכלמנסעפצקרשת", "שלום עולם"],
    "Deva": ["कखगघङचछजझञटठडढणतथदधनपफबभमयरलवशषसह", "नमस्ते देवनागरी"],
    "Hani": ["一二三四五六七八九十〇", "永東國文字體設計"],
}


def _default_lines(avail: set[str], mono: bool, preview: str = "") -> list[str]:
    scripts = {
        ft_ud.script(c)
        for c in avail
        if c and not c.isspace() and ft_ud.script(c) not in ("Zyyy", "Zinh", "Zzzz")
    }
    src = (
        [
            "if (items[i] != 0) read_code(items[i]);",
            "minimum rn/m 0O1Il []{}() +-=<>",
            'return { ratio: 0.5, id: "Il1" };',
        ]
        if mono
        else [
            "Hamburgefontsiv · minimum handgloves",
            "The quick brown fox jumps over 0123456789.",
            "AVATAR WAY To Tr Va Ve Vo Wa We Ya Yo",
        ]
    )
    if "Latn" not in scripts:
        script_lines = [
            ln for sc in sorted(scripts) for ln in _SCRIPT_SAMPLES.get(sc, ())
        ]
        if script_lines:
            src = script_lines + src

    def _keep(lines: Sequence[str]) -> tuple[list[str], float]:
        kept: list[str] = []
        best_cov = 0.0
        for ln in lines:
            raw_chars = [c for c in ln if not c.isspace()]
            if not raw_chars:
                continue
            filtered = "".join(c for c in ln if c == " " or c in avail).strip()
            kept_chars = [c for c in filtered if not c.isspace()]
            cov = len(kept_chars) / len(raw_chars)
            best_cov = max(best_cov, cov)
            if len(kept_chars) >= 4:
                kept.append(filtered)
        return kept, best_cov

    src_kept, src_cov = _keep(src)
    if src_cov < 0.75 and preview.strip():
        prev_lines = [ln for ln in preview.splitlines() if ln.strip()]
        prev_kept, prev_cov = _keep(prev_lines)
        if prev_kept and prev_cov >= 0.75:
            return prev_kept[:3]
    return src_kept[:3] or [
        "".join(sorted(c for c in avail if not c.isspace()))[:40] or "anona"
    ]


REVIEW_COLUMNS, REVIEW_ROWS = 7, 4


@dataclass(frozen=True)
class _ReviewIndex:
    """Only the cross-glyph work needed for paging without a full critique."""

    document: str
    drawn: set[str]
    stems: dict[str, float]
    weights: list[dict[str, Any]]


# Keep one exact document, never its expanded drawings or an interpolated instance.
_last_review: _ReviewIndex | None = None


def review_sheet(
    family: Family,
    characters: str | None = None,
    page: int = 1,
    *,
    otf_bytes: bytes | None = None,
    review: critique.ReviewData | None = None,
    document: str | None = None,
    glyph_ids: Sequence[str] | None = None,
    review_status: GlyphStatus | None = None,
) -> tuple[bytes, dict[str, Any]]:
    """Every letter large enough to judge by eye, with measured faults ringed."""
    selected = set(glyph_ids) if glyph_ids is not None else None
    if selected is not None:
        unknown = selected.difference(g.id for g in family.glyphs)
        if unknown:
            raise ValueError(f"Unknown glyph ID {min(unknown)!r}.")
    codes = set(map(ord, characters)) if characters is not None else None
    global _last_review
    if review is None and document is not None:
        review = critique.cached_review(document)
    index = _last_review
    flat: dict[str, Glyph] = {}
    if review is not None:
        drawn = review.boxes.keys()
    elif index is not None and index.document == document:
        drawn = index.drawn
    else:
        flat = resolved(family)
        drawn = {gid for gid, g in flat.items() if g.contours}
        index = None
    glyphs = [
        g
        for g in family.glyphs
        if g.export
        and g.id in drawn
        and (selected is None or g.id in selected)
        and (review_status is None or g.status == review_status)
        and (codes is None or not codes.isdisjoint(all_unicodes(g)))
    ]
    glyphs.sort(key=lambda g: (not g.char, not g.char.isalpha(), g.char, glyph_name(g)))
    if not glyphs:
        raise ValueError("No matching exported drawings to review.")
    size = REVIEW_COLUMNS * REVIEW_ROWS
    pages = math.ceil(len(glyphs) / size)
    if not 1 <= page <= pages:
        raise ValueError(f"Choose a page from 1 to {pages}.")
    shown = glyphs[(page - 1) * size : page * size]
    data = otf_bytes if otf_bytes is not None else font_bytes(family)
    gid_map = _glyph_order_map(data)
    shown_ids = {g.id for g in shown}
    if review is not None:
        stems = review.stems
        issues = [i for i in review.issues if i["glyph"] in shown_ids]
    else:
        ink_cache: structure.InkCache = {}
        if index is None:
            stems = structure.reference_stems(family, flat, ink_cache=ink_cache)
            weights, _ = structure.weight_issues(
                family, flat, stems=stems, ink_cache=ink_cache
            )
            if document is not None:
                _last_review = _ReviewIndex(document, set(drawn), stems, weights)
        else:
            stems, weights = index.stems, index.weights
            flat = resolved(family, shown_ids)
        issues = structure.check_glyphs(
            family, shown_ids, flat=flat, stems=stems, ink_cache=ink_cache
        )
        issues.extend(i for i in weights if i["glyph"] in shown_ids)
    v = family.vertical
    cell_w, cell_h, head = 176, 214, 40
    width = REVIEW_COLUMNS * cell_w
    height = head + math.ceil(len(shown) / REVIEW_COLUMNS) * cell_h
    img = Image.new("RGB", (width, height), "#ffffff")
    draw = ImageDraw.Draw(img)
    draw.rectangle((0, 0, width, head), fill="#20262c")
    draw.text(
        (16, 13),
        f"{family.name} · Review, page {page} of {pages} · red = measured fault",
        fill="#faf9f5",
    )
    em = (cell_h - 44) / (v.ascender - v.descender)
    font_cache: dict[int, Any] = {}
    for index, g in enumerate(shown):
        row, column = divmod(index, REVIEW_COLUMNS)
        x0, y0 = column * cell_w, head + row * cell_h
        box = review.boxes[g.id] if review is not None else bounds(flat[g.id])
        scale = min(em, (cell_w - 28) / max(1.0, box[2] - box[0]))
        ox = x0 + cell_w / 2 - (box[0] + box[2]) / 2 * scale
        oy = y0 + 18 + v.ascender * em
        mine = [i for i in issues if i["glyph"] == g.id]
        draw.rectangle((x0, y0, x0 + cell_w, y0 + cell_h), outline="#e2e8f0")
        for level in (0, v.x_height if g.char.islower() else v.cap_height):
            at = round(oy - level * scale)
            draw.line([(x0 + 6, at), (x0 + cell_w - 6, at)], fill="#dbeafe")
        px_size = max(12, round(family.units_per_em * scale))
        if px_size not in font_cache:
            font_cache[px_size] = raster_font(data, px_size)
        g_idx = gid_map.get(production_glyph_name(g))
        if g_idx is not None:
            draw.text(
                (ox, oy),
                chr(0xF0000 + g_idx),
                font=font_cache[px_size],
                fill="#111827",
                anchor="ls",
            )
        for issue in mine:
            if "at" in issue:
                ix, iy = ox + issue["at"][0] * scale, oy - issue["at"][1] * scale
                draw.ellipse(
                    (ix - 12, iy - 12, ix + 12, iy + 12), outline="#dc2626", width=3
                )
        note = ", ".join(dict.fromkeys(i["kind"].replace("_", " ") for i in mine))
        draw.text(
            (x0 + 8, y0 + cell_h - 18),
            note[:28] or _tile_label(g),
            fill="#b91c1c" if mine else "#94a3b8",
        )
    return encode_png(img, colors=64), {
        "mode": "review",
        "page": page,
        "pages": pages,
        "total_glyphs": len(glyphs),
        "next_page": page + 1 if page < pages else None,
        "glyphs": [g.id for g in shown],
        "usual_stems": stems,
        "problems": [i["message"] for i in issues],
        "width": width,
        "height": height,
    }


def _spacing_comparison(shaper: ShapingFont, text: str) -> tuple[bytes, dict[str, Any]]:
    """Shape one line twice with only the kern feature changed."""
    if len(text.splitlines()) != 1 or not text.strip():
        raise ValueError("Use one line of text for a spacing comparison.")
    settings = shaper.features
    runs = [
        shaper.shape(
            text,
            settings.model_copy(update={"extra": {**settings.extra, "kern": enabled}}),
        )
        for enabled in (False, True)
    ]
    widths = [run["width"] for run in runs]
    size = min(proof_size(width, shaper.upm) for width in widths)
    rows = [proof_row(shaper.data, run, size, shaper.upm) for run in runs]
    boxes = [box for _, _, box in rows]
    if (
        max(b[2] for b in boxes) - min(b[0] for b in boxes) > 2400
        or max(b[3] for b in boxes) - min(b[1] for b in boxes) > 600
    ):
        raise ValueError(
            "Spacing sample too large. Choose a shorter line or check the glyph bounds."
        )
    png = render_rows(rows, ["Kern off", "Kern on"])
    with Image.open(BytesIO(png)) as image:
        return png, {
            "mode": "spacing",
            "lines": [text],
            "width": image.width,
            "height": image.height,
            "units_per_em": shaper.upm,
            "kern_off": widths[0],
            "kern_on": widths[1],
            "delta": widths[1] - widths[0],
        }


def specimen_sheet(
    family: Family,
    *,
    mode: Literal["full", "spacing", "text"] = "full",
    characters: str | None = None,
    text: str | None = None,
    otf_bytes: bytes | None = None,
    features: dict[str, bool] | None = None,
) -> tuple[bytes, dict[str, Any]]:
    data = otf_bytes if otf_bytes is not None else font_bytes(family)
    shaper = ShapingFont(family, data)
    if features:
        available = compiled_feature_tags(data)
        if unknown := sorted(set(features).difference(available)):
            raise ValueError(
                f"This font has no {', '.join(unknown)} feature. "
                f"It has: {', '.join(available) or 'none'}."
            )
        settings = shaper.features
        shaper.features = settings.model_copy(
            update={"extra": {**settings.extra, **features}}
        )
    if mode == "spacing" and text and not characters:
        return _spacing_comparison(shaper, text)
    avail = {g.char for g in family.glyphs if g.char}
    if mode == "spacing":
        flat = resolved(family)
        chosen = (
            list(dict.fromkeys(c for c in characters if c in avail))
            if characters
            else [
                g.char
                for g in family.glyphs
                if g.char and not g.char.isspace() and flat[g.id].contours
            ]
        )[:36]
        lines = [_control_string(c, avail) for c in chosen] or [family.preview]
        w, h = 960, 56 + len(lines) * 62
        img = Image.new("RGB", (w, h), "#faf9f5")
        draw = ImageDraw.Draw(img)
        draw.rectangle((0, 0, w, 40), fill="#20262c")
        draw.text(
            (16, 12), f"{family.name} · Spacing & Rhythm Proof (44 px)", fill="#faf9f5"
        )
        font = raster_font(data, 44)
        for i, ln in enumerate(lines):
            _shaped_line(draw, shaper, font, ln, 44, 24, 90 + i * 62, "#181d22")
        return encode_png(img, colors=64), {
            "mode": mode,
            "lines": lines,
            "width": w,
            "height": h,
        }
    if mode == "text":
        lines = [ln for ln in (text or family.preview).splitlines() if ln.strip()] or [
            "anona"
        ]
        sizes = [14, 18, 28, 44]
        w, h = 1120, 76 + sum(round(s * 1.5) * len(lines) + 26 for s in sizes)
        img = Image.new("RGB", (w, h), "#ffffff")
        draw = ImageDraw.Draw(img)
        draw.rectangle((0, 0, w, 44), fill="#20262c")
        draw.text(
            (16, 14), f"{family.name} · Light & Dark Multi-Size Proof", fill="#faf9f5"
        )
        _draw_polarity_columns(draw, data, shaper, lines, sizes, 44, w, h)
        return encode_png(img, colors=64), {
            "mode": mode,
            "sizes": sizes,
            "lines": lines,
            "width": w,
            "height": h,
        }
    gid_map = _glyph_order_map(data)
    printable = sorted(
        (g for g in family.glyphs if g.export and g.char), key=lambda g: ord(g.char)
    )[:120]
    cols, cw, ch = 16, 64, 74
    w, header_h, grid_h = (
        max(1080, 48 + cols * cw),
        84,
        max(1, math.ceil(len(printable) / cols)) * ch + 24,
    )
    lines = (
        [ln for ln in text.splitlines() if ln.strip()][:4]
        if text
        else _default_lines(avail, family.face_info.is_monospace, family.preview)
    )
    sizes = [14, 18, 28]
    h = header_h + grid_h + 36 + sum(round(s * 1.5) * len(lines) + 26 for s in sizes)
    img = Image.new("RGB", (w, h), "#f9f8f3")
    draw = ImageDraw.Draw(img)
    if all(c.isspace() or c in avail for c in family.name):
        _shaped_line(
            draw, shaper, raster_font(data, 42), family.name, 42, 24, 48, "#181d22"
        )
    else:
        draw.text((24, 18), family.name, fill="#181d22")
    tag = "Monospace" if family.face_info.is_monospace else "Proportional"
    draw.text(
        (24, 62),
        f"{family.face_info.style} · {tag} · {len(family.glyphs)} glyphs · cap {family.vertical.cap_height} / x {family.vertical.x_height} / desc {family.vertical.descender}",
        fill="#555d65",
    )
    draw.line([(24, header_h - 4), (w - 24, header_h - 4)], fill="#d8dcd4")
    gf = raster_font(data, 38)
    for idx, g in enumerate(printable):
        r, c = divmod(idx, cols)
        cx, cy = 24 + c * cw, header_h + 10 + r * ch
        g_idx = gid_map.get(production_glyph_name(g))
        if g_idx is not None:
            draw.text(
                (cx + 12, cy + 44),
                chr(0xF0000 + g_idx),
                font=gf,
                fill="#1b2025",
                anchor="ls",
            )
        draw.text((cx + 12, cy + 56), f"{ord(g.char):02X}", fill="#7c858e")
    py0 = header_h + grid_h
    _draw_polarity_columns(draw, data, shaper, lines, sizes, py0, w, h)
    draw.line([(0, py0), (w, py0)], fill="#d8dcd4")
    return encode_png(img, colors=64), {
        "mode": mode,
        "glyphs_shown": len(printable),
        "proof_sizes": sizes,
        "proof_lines": lines,
        "width": w,
        "height": h,
    }


def html_specimen(
    family: Family,
    *,
    font_data: bytes | None = None,
    font_mime: str = "font/otf",
    font_format: str = "opentype",
) -> str:
    """Generate a self-contained, interactive, printable HTML type specimen."""
    raw = font_data if font_data is not None else font_bytes(family, "otf")
    b64 = base64.b64encode(raw).decode("ascii")
    esc_name = html.escape(family.name)
    esc_style = html.escape(family.face_info.style)
    avail = {g.char for g in family.glyphs if g.export and g.char}
    sample_lines = _default_lines(avail, family.face_info.is_monospace, family.preview)
    sample_text = "\n".join(sample_lines)
    axes = effective_axes(family)

    axis_controls = ""
    if axes:
        sliders = []
        for ax in axes:
            sliders.append(
                f'<label class="axis-ctrl"><span>{html.escape(ax.name)} ({html.escape(ax.tag)})</span>'
                f'<input type="range" data-axis="{html.escape(ax.tag)}" '
                f'min="{ax.minimum}" max="{ax.maximum}" step="1" value="{ax.default}">'
                f"<output>{ax.default:g}</output></label>"
            )
        axis_controls = f'<div class="controls axes-bar">{"".join(sliders)}</div>'

    feat_tags = ["kern", "liga", "mark", "mkmk", "smcp", "onum", "ss01", "calt"]
    feat_toggles = "".join(
        f'<label class="chip"><input type="checkbox" data-feat="{tag}" '
        f"{'checked' if tag in ('kern', 'liga', 'mark', 'mkmk') else ''}> {tag}</label>"
        for tag in feat_tags
    )

    glyph_cells = []
    for g in sorted(
        (g for g in family.glyphs if g.export and g.char), key=lambda x: ord(x.char)
    ):
        cp = ord(g.char)
        glyph_cells.append(
            f'<div class="cell"><div class="ch">{html.escape(g.char)}</div>'
            f'<div class="meta">U+{cp:04X} · {g.advance:g}</div></div>'
        )

    waterfall_sizes = [14, 18, 24, 36, 54, 72]
    waterfall_rows = "".join(
        f'<div class="wf-row"><span class="wf-sz">{sz}px</span>'
        f'<div class="specimen-text" style="font-size:{sz}px">{html.escape(sample_lines[0])}</div></div>'
        for sz in waterfall_sizes
    )

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{esc_name} — {esc_style} Type Specimen</title>
<style>
@font-face {{
  font-family: "FontcelSpecimen";
  src: url("data:{font_mime};base64,{b64}") format("{font_format}");
  font-weight: 1 1000;
  font-stretch: 25% 200%;
}}
* {{ box-sizing: border-box; }}
body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; margin: 0; color: #181c21; background: #faf9f5; }}
header {{ background: #181c21; color: #faf9f5; padding: 28px 36px; }}
header h1 {{ font-family: "FontcelSpecimen", sans-serif; font-size: 56px; font-weight: normal; margin: 0 0 8px; line-height: 1.1; }}
header .sub {{ font-size: 13px; opacity: 0.78; }}
main {{ max-width: 1120px; margin: 0 auto; padding: 24px 36px 56px; }}
.controls {{ display: flex; flex-wrap: wrap; gap: 12px; align-items: center; margin: 16px 0; padding: 12px 16px; background: #fff; border: 1px solid #d8dde2; border-radius: 8px; }}
.chip {{ display: inline-flex; align-items: center; gap: 4px; font-size: 12px; font-family: ui-monospace, monospace; cursor: pointer; }}
.axis-ctrl {{ display: inline-flex; align-items: center; gap: 8px; font-size: 12px; }}
.specimen-text {{ font-family: "FontcelSpecimen", sans-serif; }}
.playground {{ width: 100%; min-height: 110px; padding: 16px; font-size: 40px; line-height: 1.3; border: 1px solid #d8dde2; border-radius: 8px; background: #fff; color: #181c21; resize: vertical; }}
.polarity {{ display: grid; grid-template-columns: 1fr 1fr; gap: 16px; margin: 20px 0; }}
.pane {{ padding: 20px; border-radius: 8px; border: 1px solid #d8dde2; }}
.pane.light {{ background: #fff; color: #181c21; }}
.pane.dark {{ background: #181c21; color: #edf1f5; }}
.wf-row {{ display: grid; grid-template-columns: 48px 1fr; align-items: baseline; gap: 12px; margin: 10px 0; overflow-wrap: anywhere; }}
.wf-sz {{ font-size: 11px; opacity: 0.6; font-family: ui-monospace, monospace; }}
.grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(76px, 1fr)); gap: 8px; margin-top: 16px; }}
.cell {{ background: #fff; border: 1px solid #e2e8f0; border-radius: 6px; padding: 8px 4px; text-align: center; }}
.cell .ch {{ font-family: "FontcelSpecimen", sans-serif; font-size: 32px; line-height: 1.3; }}
.cell .meta {{ font-size: 10px; color: #64748b; font-family: ui-monospace, monospace; }}
h2 {{ font-size: 14px; text-transform: uppercase; letter-spacing: 0.08em; color: #475569; margin: 28px 0 8px; }}
@media print {{ .controls {{ display: none; }} body {{ background: #fff; }} }}
</style>
</head>
<body>
<header>
  <h1 class="specimen-text">{esc_name}</h1>
  <div class="sub">{esc_style} · UPM {family.units_per_em} · {len(family.glyphs)} glyphs · Asc {family.vertical.ascender} / Cap {family.vertical.cap_height} / x {family.vertical.x_height} / Desc {family.vertical.descender} · v{html.escape(family.face_info.version)}</div>
</header>
<main>
  <div class="controls">
    <strong>OpenType:</strong> {feat_toggles}
    <label class="chip"><input type="checkbox" id="rtl-toggle"> RTL</label>
  </div>
  {axis_controls}
  <h2>Interactive Proof</h2>
  <textarea id="playground" class="specimen-text playground" spellcheck="false">{html.escape(sample_text)}</textarea>
  <h2>Waterfall (Light &amp; Dark)</h2>
  <div class="polarity">
    <div class="pane light">{waterfall_rows}</div>
    <div class="pane dark">{waterfall_rows}</div>
  </div>
  <h2>Character Map ({len(glyph_cells)} encoded)</h2>
  <div class="grid">{"".join(glyph_cells)}</div>
</main>
<script>
const targets = () => document.querySelectorAll('.specimen-text');
function syncStyles() {{
  const feats = [...document.querySelectorAll('[data-feat]')].map(el => `"${{el.dataset.feat}}" ${{el.checked ? 1 : 0}}`).join(', ');
  const axes = [...document.querySelectorAll('[data-axis]')].map(el => {{
    el.nextElementSibling.textContent = el.value;
    return `"${{el.dataset.axis}}" ${{el.value}}`;
  }}).join(', ');
  const dir = document.getElementById('rtl-toggle').checked ? 'rtl' : 'ltr';
  for (const el of targets()) {{
    el.style.fontFeatureSettings = feats;
    if (axes) el.style.fontVariationSettings = axes;
    el.dir = dir;
  }}
}}
document.addEventListener('input', syncStyles);
document.addEventListener('change', syncStyles);
syncStyles();
</script>
</body>
</html>
"""
