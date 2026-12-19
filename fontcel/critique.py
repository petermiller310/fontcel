from __future__ import annotations

import copy
import math
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from io import BytesIO
from statistics import median
from typing import Any

from fontTools import unicodedata as ft_ud
from fontTools.ttLib import TTFont
from PIL import Image, ImageDraw, ImageFilter

from . import path_tools, precision, structure
from .drawing import bearings, bounds, contour_area, contours_key, resolved
from .font import font_bytes, get_cached_font_bytes, raster_font
from .geometry_types import Bounds
from .model import (
    Contour,
    Family,
    Glyph,
    RulerLine,
    glyph_name,
    production_glyph_name,
)
from .spacing import effective_pair

CAP_FLAT, CAP_ROUND = set("EFHILTZ"), set("CGOQSU")
X_FLAT, X_ROUND = set("vwxz"), set("acegopqsu")
ROUND_BASE, FLAT_BASE = set("CGOSUacdeosu03689"), set("EFHILTZmnvwxz147")
SYMMETRIC = set("HIMOTUVWXYovwx08")
UPPER_STEMS, LOWER_STEMS = set("BDEFHIKLMNPRTU"), set("bdhilmnpqu")
KERNING_WATCH = [
    "AV",
    "AW",
    "AT",
    "AY",
    "FA",
    "Fe",
    "Fo",
    "KO",
    "Ka",
    "Ko",
    "LT",
    "LV",
    "LY",
    "OK",
    "PA",
    "RA",
    "RO",
    "TA",
    "TO",
    "Te",
    "To",
    "Tr",
    "VA",
    "Ve",
    "Vo",
    "Wa",
    "We",
    "Ya",
    "Yo",
]
OPTICAL_SIZE = 64
OPTICAL_BLUR_RADIUS = 3.5


def _profile_edges(ink: Glyph, ys: list[int]) -> dict[int, tuple[float, float] | None]:
    box = bounds(ink)
    x0, x1 = math.floor(box[0]) - 2, math.ceil(box[2]) + 2
    span = x1 - x0
    lines = [RulerLine.model_construct(start=(x0, y), end=(x1, y)) for y in ys]
    out: dict[int, tuple[float, float] | None] = {}
    for y, measured in zip(ys, precision.measure_lines(ink, lines), strict=True):
        spans = [s for s in measured["spans"] if s["kind"] == "ink"]
        out[y] = (
            (x0 + spans[0]["from"] * span, x0 + spans[-1]["to"] * span)
            if spans
            else None
        )
    return out


def analyze_kerning(
    family: Family, pairs: list[str] | None = None, target_gap: int | None = None
) -> dict[str, Any]:
    by_char = {g.char: g for g in family.glyphs if g.char}
    cand = pairs or [p for p in KERNING_WATCH if p[0] in by_char and p[1] in by_char]
    chars = set("Hn" + "".join(cand))
    flat = resolved(family, (g.id for ch, g in by_char.items() if ch in chars))
    v = family.vertical
    ys = sorted(
        {
            round(v.cap_height * f)
            for f in (0.06, 0.16, 0.28, 0.42, 0.56, 0.70, 0.84, 0.94)
        }
        | {round(v.x_height * f) for f in (0.12, 0.50, 0.88)}
    )
    profs: dict[str, dict[int, tuple[float, float] | None]] = {}

    def prof(g: Glyph) -> dict[int, tuple[float, float] | None]:
        if g.id not in profs:
            profs[g.id] = _profile_edges(flat[g.id], ys) if flat[g.id].contours else {}
        return profs[g.id]

    if target_gap is None:
        refs = [
            float(sum(bearings(flat[by_char[c].id])))
            for c in ("H", "n")
            if c in by_char and flat[by_char[c].id].contours
        ]
        ref_gap = round(median(refs)) if refs else 120
    else:
        ref_gap = target_gap
    rows: list[dict[str, Any]] = []
    for pair in cand:
        if len(pair) != 2 or pair[0] not in by_char or pair[1] not in by_char:
            continue
        gl, gr = by_char[pair[0]], by_char[pair[1]]
        pl, pr = prof(gl), prof(gr)
        kern = effective_pair(family, gl.id, gr.id)
        gaps = [
            (gl.advance + kern + er[0]) - el[1]
            for y in ys
            if (el := pl.get(y)) is not None and (er := pr.get(y)) is not None
        ]
        if not gaps:
            continue
        min_g, mean_g = min(gaps), sum(gaps) / len(gaps)
        opt_g = 0.45 * min_g + 0.55 * mean_g
        min_ok = max(18.0, ref_gap * 0.35)
        delta = round(ref_gap - opt_g)
        if min_g + delta < min_ok:
            delta = round(min_ok - min_g)
        delta = delta if abs(delta) >= 8 else 0
        status = (
            "collision"
            if min_g < 5
            else "too_tight"
            if min_g < min_ok * 0.75
            else "too_loose"
            if opt_g > ref_gap * 1.65 and delta <= -8
            else "ok"
        )
        row: dict[str, Any] = {
            "pair": pair,
            "current_kern": kern,
            "min_clearance": round(min_g, 1),
            "mean_gap": round(mean_g, 1),
            "optical_gap": round(opt_g, 1),
            "suggested_delta": delta,
            "suggested_kern": kern + delta,
            "status": status,
        }
        if gl.id != pair[0]:
            row["left_id"] = gl.id
        if gr.id != pair[1]:
            row["right_id"] = gr.id
        rows.append(row)
    rows.sort(key=lambda r: (r["status"] == "ok", -abs(r["suggested_delta"])))
    needing = sum(r["status"] != "ok" for r in rows)
    if pairs is None:
        shown = [r for r in rows if r["status"] != "ok"][:24] if needing else rows[:5]
    else:
        shown = rows
    return {
        "reference_gap": ref_gap,
        "checked_pairs": len(rows),
        "needing_adjustment": needing,
        "pairs": shown,
    }


def _bad_handles(c: Contour) -> list[str]:
    out: list[str] = []
    for i, a in enumerate(c.points):
        b = c.points[(i + 1) % len(c.points)]
        if (
            not (a.outgoing or b.incoming)
            or (chord := math.hypot(b.x - a.x, b.y - a.y)) < 1e-6
        ):
            continue
        for node, h in ((a, a.outgoing), (b, b.incoming)):
            if not h:
                continue
            hl = math.hypot(h[0] - node.x, h[1] - node.y)
            if 0 < hl <= 2.0 and chord >= 20:
                out.append(f"tiny {hl:.1f}u handle on {chord:.0f}u segment")
            elif hl > chord * 1.15 and chord >= 12:
                out.append(f"overshot {hl:.0f}u handle exceeds {chord:.0f}u chord")
    return out


def optical_blur(font: Any, ch_pua: str) -> tuple[Image.Image, float, float] | None:
    """Render one glyph at the shared optical-color scale and return (blur, coverage, peak)."""
    bb = font.getbbox(ch_pua, anchor="ls")
    bw, bh = math.ceil(bb[2] - bb[0]), math.ceil(bb[3] - bb[1])
    if bw <= 0 or bh <= 0:
        return None
    pad = 10
    img = Image.new("L", (max(8, bw + 2 * pad), max(8, bh + 2 * pad)), 0)
    ImageDraw.Draw(img).text(
        (pad - bb[0], pad - bb[1]), ch_pua, font=font, fill=255, anchor="ls"
    )
    hist = img.histogram()
    cov = sum(i * count for i, count in enumerate(hist)) / 255.0 / max(1, bw * bh)
    blurred = img.filter(ImageFilter.GaussianBlur(radius=OPTICAL_BLUR_RADIUS))
    extrema = blurred.getextrema()
    hi = extrema[1] if isinstance(extrema, tuple) else extrema
    peak = (float(hi) if isinstance(hi, (int, float)) else 0.0) / 255.0
    return blurred, cov, peak


def _detect_scripts(family: Family) -> list[str]:
    found: list[str] = []
    for g in family.glyphs:
        if not g.char:
            continue
        sc = ft_ud.script(g.char)
        if sc not in ("Zyyy", "Zinh", "Zzzz") and sc not in found:
            found.append(sc)
    return found or ["Latn"]


def _is_complex_script_char(ch: str) -> bool:
    if not ch:
        return False
    return ft_ud.script(ch) in {
        "Hani",
        "Hira",
        "Kana",
        "Hang",
        "Deva",
        "Beng",
        "Taml",
        "Arab",
        "Thai",
        "Khmr",
        "Mymr",
    }


_DENSITY_CACHE: dict[tuple[int, tuple[Any, ...]], dict[str, float] | None] = {}
_DENSITY_CACHE_MAX = 2048


def _density_map(
    family: Family,
    ink_glyphs: list[Glyph],
    flat: dict[str, Glyph],
    otf_bytes: bytes | None = None,
) -> dict[str, dict[str, float]]:
    exported = [g for g in ink_glyphs if g.export]
    if not exported:
        return {}
    upm = family.units_per_em
    out: dict[str, dict[str, float]] = {}
    missing: list[tuple[Glyph, tuple[int, tuple[Any, ...]]]] = []
    for g in exported:
        key = (upm, contours_key(flat[g.id].contours))
        if key in _DENSITY_CACHE:
            hit = _DENSITY_CACHE[key]
            if hit is not None:
                out[g.id] = hit
        else:
            missing.append((g, key))
    if not missing:
        return out
    if otf_bytes is not None:
        data = otf_bytes
    elif len(missing) < len(exported) and len(missing) <= 12:
        mini = Family(
            name=family.name,
            units_per_em=family.units_per_em,
            face_info=family.face_info,
            vertical=family.vertical,
            glyphs=[
                flat[g.id].model_copy(update={"components": []}) for g, _ in missing
            ],
        )
        data = font_bytes(mini, "otf")
    else:
        data = font_bytes(family, "otf")
    with TTFont(BytesIO(data), lazy=True) as tt:
        glyph_ids = {name: i for i, name in enumerate(tt.getGlyphOrder())}
    font = raster_font(data, OPTICAL_SIZE)
    if len(_DENSITY_CACHE) + len(missing) > _DENSITY_CACHE_MAX:
        _DENSITY_CACHE.clear()
    for g, key in missing:
        gname = production_glyph_name(g)
        if gname not in glyph_ids:
            continue
        ch = chr(0xF0000 + glyph_ids[gname])
        measured = optical_blur(font, ch)
        if measured is None:
            _DENSITY_CACHE[key] = None
            continue
        _, cov, peak = measured
        entry = {"coverage": round(cov, 3), "peak_darkness": round(peak, 3)}
        _DENSITY_CACHE[key] = entry
        out[g.id] = entry
    return out


_OUTLINE_AUDIT_CACHE: dict[
    tuple[str, str, float, tuple[Any, ...]], tuple[dict[str, int], list[dict[str, Any]]]
] = {}
_OUTLINE_AUDIT_MAX = 4096


def _audit_glyph_outline(
    g: Glyph, upm_scale: float
) -> tuple[dict[str, int], list[dict[str, Any]]]:
    if not g.contours:
        return {}, []
    lbl = g.char or glyph_name(g)
    key = (
        g.id,
        lbl,
        round(upm_scale, 4),
        contours_key(g.contours),
    )
    cached = _OUTLINE_AUDIT_CACHE.get(key)
    if cached is not None:
        return cached
    local_counts: Counter[str] = Counter()
    local_issues: list[dict[str, Any]] = []

    def add_local(
        sev: str,
        kind: str,
        msg: str,
        fix: str,
    ) -> None:
        local_counts[kind] += 1
        local_issues.append(
            {
                "severity": sev,
                "kind": kind,
                "glyph": g.id,
                "char": g.char,
                "message": msg,
                "suggested_fix": fix,
            }
        )

    for f in precision.findings(g.contours):
        k = "zero_length" if f["kind"] == "zero-length" else "extremum"
        add_local(
            "medium" if k == "zero_length" else "low",
            k,
            f"{lbl}: {f['kind']} at {f['at']}.",
            "Run clean_outline.",
        )
    gk = 0
    for c in g.contours:
        if c.open:
            continue
        if (area := abs(contour_area(c))) < 50.0 * upm_scale * upm_scale or len(
            {(p.x, p.y) for p in c.points}
        ) < 3:
            add_local(
                "high",
                "sliver_contour",
                f"{lbl}: sliver contour ({area:.1f} sq units, {len(c.points)} pts).",
                "Remove stray contour.",
            )
        if (
            len(c.points) > 40
            and g.char
            and not _is_complex_script_char(g.char)
            and (g.char.isalnum() or g.char in ".,:;!?-")
        ):
            add_local(
                "medium",
                "node_bloat",
                f"{lbl}: contour has {len(c.points)} nodes.",
                "Run simplify_outline.",
            )
        for j, node in enumerate(c.points):
            _, _, gap, arms = path_tools.join(c, j)
            if gap is not None and 5.0 < gap < 45.0 and any(arms):
                gk += 1
                if gk <= 3:
                    add_local(
                        "high" if gap > 10 else "medium",
                        "tangent_kink",
                        f"{lbl}: {gap:.1f}° kink at ({node.x}, {node.y}).",
                        "Run harmonize_contour.",
                    )
                else:
                    local_counts["tangent_kink"] += 1
        for reason in _bad_handles(c)[:2]:
            add_local(
                "medium",
                "bad_handle",
                f"{lbl}: {reason}.",
                "Adjust handle or simplify_outline.",
            )
    res = (dict(local_counts), local_issues)
    if len(_OUTLINE_AUDIT_CACHE) >= _OUTLINE_AUDIT_MAX:
        _OUTLINE_AUDIT_CACHE.clear()
    _OUTLINE_AUDIT_CACHE[key] = res
    return res


_STEM_CACHE: dict[tuple[Any, ...], tuple[float | None, float | None]] = {}


def _measure_stems(
    glyph: Glyph, box: Bounds, py: int
) -> tuple[float | None, float | None]:
    key = (contours_key(glyph.contours), py)
    cached = _STEM_CACHE.get(key)
    if cached is not None:
        return cached
    lo, b, r, t = box
    g_path = precision.glyph_path(glyph)
    hs = [
        s
        for s in precision.ink_spans(
            glyph,
            (math.floor(lo) - 2, py),
            (math.ceil(r) + 2, py),
            path=g_path,
        )
        if 4 <= s <= (r - lo) * 0.55
    ]
    mx = round((lo + r) * 0.5)
    vs = [
        s
        for s in precision.ink_spans(
            glyph, (mx, math.floor(b) - 2), (mx, math.ceil(t) + 2), path=g_path
        )
        if 4 <= s <= (t - b) * 0.55
    ]
    result = (
        round(median(hs), 1) if hs else None,
        round(median(vs), 1) if vs else None,
    )
    if len(_STEM_CACHE) >= 4096:
        _STEM_CACHE.clear()
    _STEM_CACHE[key] = result
    return result


@dataclass(frozen=True)
class ReviewData:
    """Measurements used by the review sheet, in unsorted drawing order."""

    boxes: dict[str, Bounds]
    stems: dict[str, float]
    issues: list[dict[str, Any]]


def critique(
    family: Family,
    max_issues: int = 40,
    *,
    otf_bytes: bytes | None = None,
    flat: dict[str, Glyph] | None = None,
) -> dict[str, Any]:
    return analyze(family, max_issues, otf_bytes, flat)[0]


def analyze(
    family: Family,
    max_issues: int,
    otf_bytes: bytes | None,
    flat: dict[str, Glyph] | None,
) -> tuple[dict[str, Any], ReviewData]:
    if flat is None:
        flat = resolved(family)
    upm_scale = family.units_per_em / 1000.0
    scripts = _detect_scripts(family)
    has_bicameral = bool({"Latn", "Grek", "Cyrl"} & set(scripts))
    by_char = {g.char: g for g in family.glyphs if g.char}
    ink_glyphs = [g for g in family.glyphs if flat[g.id].contours]
    issues: list[dict[str, Any]] = []
    counts: Counter[str] = Counter()

    def add(
        sev: str,
        kind: str,
        msg: str,
        g: Glyph | None = None,
        fix: str = "",
    ) -> None:
        counts[kind] += 1
        issues.append(
            {
                "severity": sev,
                "kind": kind,
                "glyph": g.id if g else None,
                "char": g.char if g else None,
                "message": msg,
                "suggested_fix": fix,
            }
        )

    for g in family.glyphs:
        g_counts, g_issues = _audit_glyph_outline(g, upm_scale)
        if g_counts:
            counts.update(g_counts)
            issues.extend(g_issues)

    boxes = {g.id: bounds(flat[g.id]) for g in ink_glyphs}

    def med_b(chars: set[str], idx: int) -> float | None:
        vals = [
            boxes[by_char[c].id][idx]
            for c in chars
            if c in by_char and by_char[c].id in boxes
        ]
        return round(median(vals), 1) if vals else None

    cap_f, cap_r, x_f, x_r, base_f, base_r = (
        med_b(CAP_FLAT, 3),
        med_b(CAP_ROUND, 3),
        med_b(X_FLAT, 3),
        med_b(X_ROUND, 3),
        med_b(FLAT_BASE, 1),
        med_b(ROUND_BASE, 1),
    )
    cap_ov = (
        round(cap_r - cap_f, 1) if cap_f is not None and cap_r is not None else None
    )
    x_ov = round(x_r - x_f, 1) if x_f is not None and x_r is not None else None
    base_ov = (
        round(base_f - base_r, 1) if base_f is not None and base_r is not None else None
    )
    for ov, msg, ref_ch in (
        (cap_ov, "cap height", "O"),
        (x_ov, "x-height", "o"),
        (base_ov, "baseline", "o"),
    ):
        if ov is not None and ov < 4.0 * upm_scale:
            add(
                "high",
                "missing_overshoot",
                f"Round glyphs overshoot {msg} by only {ov:.1f}u (expected ~8-16u).",
                by_char.get(ref_ch),
                fix="Extend round bowls 8-16u past flat metrics.",
            )

    v_stems, h_bars = {}, {}
    cap_y, x_y = (
        round(family.vertical.cap_height * 0.36),
        round(family.vertical.x_height * 0.48),
    )
    for g in ink_glyphs:
        lo, b, r, t = boxes[g.id]
        if r - lo < 4 or t - b < 4:
            continue
        py = (
            cap_y
            if g.char.isupper()
            else x_y
            if g.char.islower()
            else round((b + t) * 0.5)
        )
        vertical, horizontal = _measure_stems(flat[g.id], boxes[g.id], py)
        if vertical is not None:
            v_stems[g.id] = vertical
        if horizontal is not None:
            h_bars[g.id] = horizontal
    u_med = (
        round(median(v), 1)
        if (
            v := [
                v_stems[by_char[c].id]
                for c in UPPER_STEMS
                if c in by_char and by_char[c].id in v_stems
            ]
        )
        else None
    )
    l_med = (
        round(median(v), 1)
        if (
            v := [
                v_stems[by_char[c].id]
                for c in LOWER_STEMS
                if c in by_char and by_char[c].id in v_stems
            ]
        )
        else None
    )
    v_med = round(median(v_stems.values()), 1) if v_stems else None
    h_med = round(median(h_bars.values()), 1) if h_bars else None
    contrast = round(h_med / v_med, 3) if v_med and h_med else None
    if (
        has_bicameral
        and contrast is not None
        and contrast >= 0.98
        and len(ink_glyphs) >= 6
    ):
        add(
            "medium",
            "monoline_flatness",
            f"Horizontal bars ({h_med}u) match vertical stems ({v_med}u); thin horizontals 8-15% for optical balance.",
            fix="Set contrast_width ~0.85-0.92 * width.",
        )
    ink_cache: structure.InkCache = {}
    stems = structure.reference_stems(family, flat, ink_cache=ink_cache)
    fallback = next(iter(stems.values()), None)
    shape_issues = [
        issue
        for g in ink_glyphs
        for issue in structure.glyph_issues(
            g,
            flat[g.id],
            stems.get(structure.case_of(g.char), fallback),
            ink_entry=ink_cache.get(g.id),
        )
    ]
    weights_found, weights = structure.weight_issues(
        family, flat, stems=stems, ink_cache=ink_cache
    )
    review = ReviewData(boxes, stems, shape_issues + weights_found)
    for issue in review.issues:
        counts[issue["kind"]] += 1
        issues.append(dict(issue))

    density = _density_map(family, ink_glyphs, flat, otf_bytes=otf_bytes)
    refs = [
        density[by_char[c].id]["peak_darkness"]
        for c in "noHO"
        if c in by_char and by_char[c].id in density
    ]
    ref_peak = (
        median(refs)
        if refs
        else (median(d["peak_darkness"] for d in density.values()) if density else None)
    )
    if ref_peak is not None:
        for g in ink_glyphs:
            if (
                g.id in density
                and g.char.isalnum()
                and (pk := density[g.id]["peak_darkness"]) > max(0.72, ref_peak + 0.14)
            ):
                add(
                    "medium",
                    "dark_spot",
                    f"{g.char}: dark optical hotspot ({pk:.2f} vs {ref_peak:.2f}).",
                    g,
                    fix="Thin joining strokes or open counters.",
                )

    advs = [g.advance for g in ink_glyphs]
    mono_adv, frequency = Counter(advs).most_common(1)[0] if advs else (None, 0)
    is_mono = len(advs) >= 6 and frequency >= len(advs) * 0.85
    for g in ink_glyphs:
        lsb, rsb = bearings(flat[g.id], boxes[g.id])
        if g.char in SYMMETRIC and abs(lsb - rsb) > 8:
            add(
                "low",
                "asymmetric_bearings",
                f"{g.char}: uneven bearings (LSB={lsb}, RSB={rsb}).",
                g,
                fix="Center with auto_space.",
            )
        if is_mono and mono_adv is not None:
            if g.advance != mono_adv:
                add(
                    "high",
                    "monospace_advance",
                    f"{g.char or glyph_name(g)}: advance {g.advance}u != {mono_adv}u.",
                    g,
                    fix=f"Set advance={mono_adv}.",
                )
            elif abs(lsb - rsb) > 40 and g.char.isalnum():
                add(
                    "low",
                    "monospace_centering",
                    f"{g.char}: off-center in {mono_adv}u cell (LSB={lsb}, RSB={rsb}).",
                    g,
                    fix="Run auto_space(mode='monospace').",
                )
    if not is_mono:
        # Check digit advance-width balance (catches narrow '0' or broken tabular alignment)
        drawn_digits = [
            by_char[d] for d in "0123456789" if d in by_char and by_char[d].id in boxes
        ]
        if len(drawn_digits) >= 6:
            digit_advs = [float(g.advance) for g in drawn_digits]
            med_d = median(digit_advs)
            tabular_mode, tabular_cnt = Counter(
                round(a) for a in digit_advs
            ).most_common(1)[0]
            near_tabular = tabular_cnt >= max(5, len(drawn_digits) - 3)
            for dg in drawn_digits:
                if near_tabular:
                    if abs(dg.advance - tabular_mode) > 6:
                        add(
                            "medium",
                            "uneven_digit_widths",
                            f"{dg.char}: advance {dg.advance}u breaks tabular digit width ({tabular_mode}u).",
                            dg,
                            fix=f"Match tabular digit width ({tabular_mode}u) or adjust sidebearings.",
                        )
                elif (
                    med_d > 0
                    and abs(dg.advance - med_d) / med_d > 0.22
                    and dg.char != "1"
                ):
                    add(
                        "low",
                        "uneven_digit_widths",
                        f"{dg.char}: advance {dg.advance}u deviates sharply from digit median ({med_d:.0f}u).",
                        dg,
                        fix="Balance digit advance widths for clean numerical columns.",
                    )

        # Check paired bracket symmetry: (), [], {}
        for left_ch, right_ch in (("(", ")"), ("[", "]"), ("{", "}")):
            if (
                left_ch in by_char
                and right_ch in by_char
                and by_char[left_ch].id in boxes
                and by_char[right_ch].id in boxes
            ):
                lg, rg = by_char[left_ch], by_char[right_ch]
                lb, rb = boxes[lg.id], boxes[rg.id]
                l_lsb, l_rsb = bearings(flat[lg.id], lb)
                r_lsb, r_rsb = bearings(flat[rg.id], rb)
                l_w, r_w = lb[2] - lb[0], rb[2] - rb[0]
                if abs(lg.advance - rg.advance) > 8:
                    add(
                        "medium",
                        "asymmetric_brackets",
                        f"{left_ch}{right_ch}: mismatched advance widths ({left_ch}={lg.advance}u vs {right_ch}={rg.advance}u).",
                        rg,
                        fix=f"Mirror {left_ch}/{right_ch} advance widths and sidebearings.",
                    )
                elif abs(l_w - r_w) > 10:
                    add(
                        "low",
                        "asymmetric_brackets",
                        f"{left_ch}{right_ch}: mismatched ink widths ({left_ch}={l_w:.0f}u vs {right_ch}={r_w:.0f}u).",
                        rg,
                        fix=f"Mirror {left_ch}/{right_ch} glyph widths.",
                    )
                elif (
                    l_lsb is not None
                    and l_rsb is not None
                    and r_lsb is not None
                    and r_rsb is not None
                    and (abs(l_lsb - r_rsb) > 12 or abs(l_rsb - r_lsb) > 12)
                ):
                    add(
                        "low",
                        "asymmetric_brackets",
                        f"{left_ch}{right_ch}: mirrored sidebearings do not match ({left_ch}={l_lsb}/{l_rsb} vs {right_ch}={r_lsb}/{r_rsb}).",
                        rg,
                        fix=f"Match outer/inner bearings of {left_ch} and {right_ch}.",
                    )

        for flat_c, rnd_c in (("H", "O"), ("n", "o")):
            if (
                flat_c in by_char
                and rnd_c in by_char
                and by_char[flat_c].id in boxes
                and by_char[rnd_c].id in boxes
            ):
                fsb = (
                    sum(bearings(flat[by_char[flat_c].id], boxes[by_char[flat_c].id]))
                    / 2
                )
                rsb_a = (
                    sum(bearings(flat[by_char[rnd_c].id], boxes[by_char[rnd_c].id])) / 2
                )
                if rsb_a >= fsb - 2 and fsb > 15:
                    add(
                        "medium",
                        "round_bearing_too_wide",
                        f"{rnd_c} bearing ({rsb_a:.0f}u) is not tighter than {flat_c} ({fsb:.0f}u).",
                        by_char[rnd_c],
                        fix="Tighten round bearings.",
                    )
        miss_k = [
            p
            for p in KERNING_WATCH
            if p[0] in by_char
            and p[1] in by_char
            and effective_pair(family, by_char[p[0]].id, by_char[p[1]].id) == 0
        ]
        if len(miss_k) >= 5:
            add(
                "medium",
                "missing_kerning_pairs",
                f"{len(miss_k)} key pairs have zero kerning ({', '.join(miss_k[:8])}).",
                fix="Use critique_family(include_kerning=true) and add kern rules.",
            )
    if is_mono and not family.face_info.is_monospace:
        add(
            "medium",
            "export_readiness",
            "Fixed-width advances detected, but face_info.is_monospace is False.",
            fix="Set is_monospace=True.",
        )
    if " " not in by_char and len(family.glyphs) >= 10:
        add(
            "low",
            "export_readiness",
            "No explicit space glyph (U+0020).",
            fix="Add a space glyph.",
        )

    rank = {"high": 0, "medium": 1, "low": 2}
    issues.sort(
        key=lambda i: (
            rank[i["severity"]],
            i["kind"] not in structure.KINDS,
            i["kind"],
        )
    )
    score = max(
        0,
        100
        - min(25, counts["tangent_kink"])
        - min(15, counts["missing_overshoot"] * 5)
        - min(10, counts["monoline_flatness"] * 10)
        - min(15, counts["node_bloat"] * 2)
        - min(15, counts["sliver_contour"] * 5)
        - min(10, counts["bad_handle"] * 2)
        - min(10, counts["dark_spot"] * 2)
        - min(10, counts["stem_inconsistency"] * 2)
        - min(30, sum(counts[k] for k in structure.KINDS) * 8)
        - min(10, counts["uneven_weight"] * 2)
        - min(10, counts["zero_length"] * 2 + counts["extremum"] // 5)
        - min(
            10,
            counts["missing_kerning_pairs"] * 5 + counts["round_bearing_too_wide"] * 3,
        ),
    )
    sd = sorted(
        (
            {"glyph": g.id, "char": g.char or glyph_name(g), **density[g.id]}
            for g in ink_glyphs
            if g.id in density and g.char.isalnum()
        ),
        key=lambda r: r["peak_darkness"],
    )
    flagged = list(
        dict.fromkeys(
            i["glyph"] for i in issues if i["glyph"] and i["severity"] != "low"
        )
    )
    report = {
        "score": score,
        "scripts": scripts,
        "units_per_em": family.units_per_em,
        "score_means": (
            "Counts measurable faults only, and does not rate design. Georgia scores "
            "about 50 here. Do not chase the number. Look at the rendered letters."
        ),
        "look_at": flagged[:12],
        "glyph_count": len(family.glyphs),
        "ink_glyph_count": len(ink_glyphs),
        "is_monospace_detected": is_mono,
        "is_monospace_flag": family.face_info.is_monospace,
        "counts": dict(counts),
        "total_issues": sum(counts.values()),
        "stem_metrics": {
            "uppercase_vertical_median": u_med,
            "lowercase_vertical_median": l_med,
            "horizontal_bar_median": h_med,
            "contrast_ratio": contrast,
            "measured_stems": weights["stems"],
            "diagonal_to_stem": weights["diagonal_to_stem"],
        },
        "overshoot": {
            "cap_flat_top": cap_f,
            "cap_round_top": cap_r,
            "cap_top_overshoot": cap_ov,
            "x_flat_top": x_f,
            "x_round_top": x_r,
            "x_top_overshoot": x_ov,
            "flat_baseline": base_f,
            "round_baseline": base_r,
            "baseline_overshoot": base_ov,
        },
        "optical_color": {
            "reference_peak_darkness": round(ref_peak, 3)
            if ref_peak is not None
            else None,
            "darkest_glyphs": list(reversed(sd[-5:])),
            "lightest_glyphs": sd[:5],
        },
        "top_issues": issues[:max_issues],
    }

    return report, review


_CRITIQUE_CACHE: dict[str, tuple[dict[str, Any], ReviewData]] = {}
_KERNING_CACHE: dict[tuple[str, tuple[str, ...] | None], dict[str, Any]] = {}


def cached_review(document: str) -> ReviewData | None:
    hit = _CRITIQUE_CACHE.get(document)
    return hit[1] if hit else None


def cached_analysis(
    document: str,
    family: Family | None = None,
    flat: dict[str, Glyph] | None = None,
) -> tuple[dict[str, Any], ReviewData]:
    """Keep measurements with their report, without retaining expanded drawings."""
    cached = _CRITIQUE_CACHE.get(document)
    if cached is None:
        fam = family if family is not None else Family.model_validate_json(document)
        otf = get_cached_font_bytes(document, "otf")
        cached = analyze(fam, 100, otf, flat)
        if len(_CRITIQUE_CACHE) >= 16:
            _CRITIQUE_CACHE.pop(next(iter(_CRITIQUE_CACHE)))
        _CRITIQUE_CACHE[document] = cached
    return cached


def cached_critique(
    document: str,
    max_issues: int = 40,
    *,
    family: Family | None = None,
    flat: dict[str, Glyph] | None = None,
) -> dict[str, Any]:
    cached = cached_analysis(document, family, flat)
    report = dict(cached[0])
    report["top_issues"] = report["top_issues"][:max_issues]
    return report


def cached_analyze_kerning(
    document: str,
    family: Family,
    pairs: Sequence[str] | None = None,
) -> dict[str, Any]:
    pair_key = tuple(pairs) if pairs is not None else None
    key = (document, pair_key)
    cached = _KERNING_CACHE.get(key)
    if cached is None:
        cached = analyze_kerning(
            family, pairs=list(pairs) if pairs is not None else None
        )
        if len(_KERNING_CACHE) >= 16:
            _KERNING_CACHE.pop(next(iter(_KERNING_CACHE)))
        _KERNING_CACHE[key] = cached
    return copy.deepcopy(cached)
