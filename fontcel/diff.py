"""Font export and revision comparison powered by Google Fonts Diffenator3 with built-in binary fallback.

Compares compiled OpenType/TrueType/WOFF/WOFF2 binaries (static and variable) across
project revisions or local font paths, surfacing structured, token-compact differences
for agents and interactive comparison data for Fontcel Studio.
"""

from __future__ import annotations

import base64
import html as html_lib
import json
import math
import re
import subprocess
import tempfile
import unicodedata as ud
from collections.abc import Mapping, Sequence
from contextlib import suppress
from io import BytesIO
from pathlib import Path
from typing import Any, Literal

import uharfbuzz as hb
from fontTools.pens.boundsPen import BoundsPen
from fontTools.pens.recordingPen import RecordingPen
from fontTools.ttLib import TTFont
from fontTools.varLib.instancer import OverlapMode, instantiateVariableFont
from PIL import Image, ImageChops, ImageDraw

from . import critique, designspace, masters, store
from .font import (
    ShapedGlyph,
    ShapedWord,
    cached_font_bytes_for,
    proof_row,
    proof_size,
    raster_font,
)
from .model import Family, default_location, effective_axes
from .opentype import decode_web_font, find_diffenator3, header

DiffFormat = Literal[
    "auto", "otf", "ttf", "woff2", "variable_ttf", "variable_otf", "variable_woff2"
]
DiffEngine = Literal["auto", "diffenator3", "builtin"]

DIFFENATOR3_REPO = "https://github.com/googlefonts/diffenator3"
DIFFENATOR3_INSTALL_HINT = (
    "Install Google Fonts Diffenator3 from "
    "https://github.com/googlefonts/diffenator3/releases or run "
    "`cargo install diffenator3` (or point FONTCEL_DIFFENATOR3 to the binary)."
)

_VERSION_CACHE: dict[tuple[str, int], str | None] = {}
_KEY_NAME_IDS: dict[int, str] = {
    1: "familyName",
    2: "styleName",
    4: "fullName",
    5: "version",
    6: "psName",
    16: "typographicFamily",
    17: "typographicSubfamily",
    25: "variationsPostScriptNamePrefix",
}


def diffenator3_status() -> dict[str, Any]:
    """Inspect whether Google Fonts diffenator3 is installed and runnable."""
    bin_path = find_diffenator3()
    if not bin_path:
        return {
            "available": False,
            "path": None,
            "version": None,
            "repo": DIFFENATOR3_REPO,
            "install_hint": DIFFENATOR3_INSTALL_HINT,
        }
    try:
        mtime = Path(bin_path).stat().st_mtime_ns
    except OSError:
        mtime = 0
    cache_key = (bin_path, mtime)
    if cache_key not in _VERSION_CACHE:
        version: str | None = None
        try:
            res = subprocess.run(
                [bin_path, "--version"],
                capture_output=True,
                text=True,
                check=False,
                timeout=5,
            )
            if res.returncode == 0:
                line = (res.stdout or res.stderr).strip().splitlines()[0:1]
                version = line[0].strip() if line else None
        except Exception:
            version = None
        if len(_VERSION_CACHE) >= 16:
            _VERSION_CACHE.clear()
        _VERSION_CACHE[cache_key] = version
    return {
        "available": True,
        "path": bin_path,
        "version": _VERSION_CACHE[cache_key],
        "repo": DIFFENATOR3_REPO,
    }


def _sfnt_bytes(raw: bytes) -> tuple[bytes, str]:
    """Decode WOFF/WOFF2 to raw SFNT bytes and report container flavor."""
    magic = raw[:4]
    if magic == b"wOF2":
        return decode_web_font(raw), "woff2"
    if magic == b"wOFF":
        return decode_web_font(raw), "woff"
    if magic == b"OTTO":
        return raw, "otf"
    if magic in (b"\x00\x01\x00\x00", b"true"):
        return raw, "ttf"
    raise ValueError(f"Unsupported font binary header {magic!r}.")


def _sfnt_extension(sfnt: bytes) -> str:
    return ".otf" if sfnt[:4] == b"OTTO" else ".ttf"


def _format_location_arg(location: Mapping[str, float]) -> str:
    parts: list[str] = []
    for tag, val in sorted(location.items()):
        clean_tag = str(tag).strip()
        if not re.fullmatch(r"[A-Za-z0-9]{1,4}", clean_tag):
            raise ValueError(f"Invalid variation axis tag {tag!r}.")
        fval = float(val)
        if not math.isfinite(fval):
            raise ValueError(f"Non-finite axis coordinate for {clean_tag!r}.")
        parts.append(f"{clean_tag}={fval:g}")
    return ",".join(parts)


def _format_location_label(
    coords: Mapping[str, float], fallback: str = "default"
) -> str:
    if not coords:
        return fallback
    return ",".join(f"{tag}={float(val):g}" for tag, val in sorted(coords.items()))


def _unicode_name(cp: int) -> str:
    try:
        return ud.name(chr(cp))
    except ValueError:
        return f"U+{cp:04X}"


def _font_summary(
    sfnt: bytes, *, label: str, container: str, revision: int | None = None
) -> dict[str, Any]:
    with TTFont(BytesIO(sfnt), lazy=True) as tt:
        head: Any = tt["head"]
        name_tbl: Any = tt["name"]
        order = tt.getGlyphOrder()
        is_var = "fvar" in tt
        axes: list[dict[str, Any]] = []
        instances: list[dict[str, Any]] = []
        if is_var:
            fvar: Any = tt["fvar"]
            for ax in fvar.axes:
                axes.append(
                    {
                        "tag": ax.axisTag,
                        "min": round(float(ax.minValue), 3),
                        "default": round(float(ax.defaultValue), 3),
                        "max": round(float(ax.maxValue), 3),
                    }
                )
            for inst in fvar.instances:
                inst_name = name_tbl.getDebugName(inst.subfamilyNameID) or "Instance"
                instances.append(
                    {
                        "name": inst_name,
                        "coordinates": {
                            k: round(float(v), 3) for k, v in inst.coordinates.items()
                        },
                    }
                )
        outline = (
            "CFF2"
            if "CFF2" in tt
            else "CFF"
            if "CFF " in tt
            else "gvar/glyf"
            if is_var and "glyf" in tt
            else "glyf"
        )
        out: dict[str, Any] = {
            "label": label,
            "format": container,
            "outline": outline,
            "bytes": len(sfnt),
            "glyph_count": len(order),
            "units_per_em": int(head.unitsPerEm),
            "is_variable": is_var,
        }
        if revision is not None:
            out["revision"] = revision
        if axes:
            out["axes"] = axes
        if instances:
            out["instances"] = instances[:16]
        return out


def _extract_metadata(tt: TTFont) -> dict[str, Any]:
    head: Any = tt["head"]
    hhea: Any = tt["hhea"]
    os2: Any = tt.get("OS/2")
    post: Any = tt.get("post")
    name_tbl: Any = tt.get("name")
    names: dict[str, str] = {}
    if name_tbl is not None:
        for nid, key in _KEY_NAME_IDS.items():
            val = name_tbl.getDebugName(nid)
            if val:
                names[key] = val

    def _feat_tags(tag: str) -> list[str]:
        if tag not in tt:
            return []
        tbl: Any = tt[tag]
        fl = getattr(tbl.table, "FeatureList", None)
        if not fl or not fl.FeatureRecord:
            return []
        return sorted({rec.FeatureTag for rec in fl.FeatureRecord})

    fvar_axes: dict[str, tuple[float, float, float]] = {}
    fvar_instances: dict[str, dict[str, float]] = {}
    if "fvar" in tt:
        fvar: Any = tt["fvar"]
        for ax in fvar.axes:
            fvar_axes[ax.axisTag] = (
                round(float(ax.minValue), 3),
                round(float(ax.defaultValue), 3),
                round(float(ax.maxValue), 3),
            )
        for inst in fvar.instances:
            iname = (
                name_tbl.getDebugName(inst.subfamilyNameID)
                if name_tbl is not None
                else None
            ) or _format_location_label(inst.coordinates)
            fvar_instances[iname] = {
                k: round(float(v), 3) for k, v in sorted(inst.coordinates.items())
            }

    stat_axes: list[str] = []
    if "STAT" in tt:
        stat_tbl: Any = tt["STAT"].table
        design_axes = getattr(stat_tbl, "DesignAxisRecord", None)
        if design_axes and getattr(design_axes, "Axis", None):
            stat_axes = [ax.AxisTag for ax in design_axes.Axis]

    return {
        "head.unitsPerEm": int(head.unitsPerEm),
        "head.fontRevision": round(float(head.fontRevision), 3),
        "head.macStyle": int(head.macStyle),
        "head.bbox": [int(head.xMin), int(head.yMin), int(head.xMax), int(head.yMax)],
        "hhea.ascent": int(hhea.ascent),
        "hhea.descent": int(hhea.descent),
        "hhea.lineGap": int(hhea.lineGap),
        "OS/2.usWeightClass": int(os2.usWeightClass) if os2 is not None else None,
        "OS/2.usWidthClass": int(os2.usWidthClass) if os2 is not None else None,
        "OS/2.fsSelection": int(os2.fsSelection) if os2 is not None else None,
        "OS/2.sTypoAscender": int(os2.sTypoAscender) if os2 is not None else None,
        "OS/2.sTypoDescender": int(os2.sTypoDescender) if os2 is not None else None,
        "OS/2.sTypoLineGap": int(os2.sTypoLineGap) if os2 is not None else None,
        "OS/2.usWinAscent": int(os2.usWinAscent) if os2 is not None else None,
        "OS/2.usWinDescent": int(os2.usWinDescent) if os2 is not None else None,
        "OS/2.sxHeight": int(getattr(os2, "sxHeight", 0)) if os2 is not None else None,
        "OS/2.sCapHeight": int(getattr(os2, "sCapHeight", 0))
        if os2 is not None
        else None,
        "post.italicAngle": round(float(post.italicAngle), 3)
        if post is not None
        else None,
        "post.isFixedPitch": int(post.isFixedPitch) if post is not None else None,
        "GSUB.features": _feat_tags("GSUB"),
        "GPOS.features": _feat_tags("GPOS"),
        "fvar.axes": fvar_axes,
        "fvar.instances": fvar_instances,
        "STAT.axes": stat_axes,
        **{f"name.{k}": v for k, v in names.items()},
    }


def _extract_kerning_pairs(tt: TTFont) -> dict[tuple[str, str], int]:
    """Extract effective horizontal kerning pairs from GPOS PairPos and legacy kern."""
    pairs: dict[tuple[str, str], int] = {}
    if "kern" in tt:
        kern_tbl: Any = tt["kern"]
        for sub in getattr(kern_tbl, "kernTables", ()):
            if getattr(sub, "format", None) == 0 and getattr(sub, "kernTable", None):
                for (left, right), val in sub.kernTable.items():
                    if val:
                        pairs[(str(left), str(right))] = int(val)

    if "GPOS" not in tt:
        return pairs
    gpos: Any = tt["GPOS"].table
    fl = getattr(gpos, "FeatureList", None)
    ll = getattr(gpos, "LookupList", None)
    if not fl or not ll or not fl.FeatureRecord or not ll.Lookup:
        return pairs
    kern_lookup_indices: set[int] = set()
    for rec in fl.FeatureRecord:
        if rec.FeatureTag == "kern":
            kern_lookup_indices.update(rec.Feature.LookupListIndex or ())

    # Walk lookups in order; first non-zero match per pair wins (OpenType precedence).
    gpos_pairs: dict[tuple[str, str], int] = {}
    for idx in sorted(kern_lookup_indices):
        if not (0 <= idx < len(ll.Lookup)):
            continue
        lookup = ll.Lookup[idx]
        for sub in lookup.SubTable or ():
            if hasattr(sub, "ExtSubTable"):
                sub = sub.ExtSubTable
            fmt = getattr(sub, "Format", None)
            if fmt == 1 and hasattr(sub, "PairSet") and getattr(sub, "Coverage", None):
                for left_g, pset in zip(
                    sub.Coverage.glyphs or (), sub.PairSet or (), strict=False
                ):
                    for pv in getattr(pset, "PairValueRecord", ()) or ():
                        v1 = getattr(pv, "Value1", None)
                        xadv = int(getattr(v1, "XAdvance", 0) or 0) if v1 else 0
                        key = (str(left_g), str(pv.SecondGlyph))
                        if key not in gpos_pairs:
                            gpos_pairs[key] = xadv
            elif (
                fmt == 2
                and hasattr(sub, "ClassDef1")
                and hasattr(sub, "ClassDef2")
                and hasattr(sub, "Class1Record")
                and getattr(sub, "Coverage", None)
            ):
                cov_glyphs = list(sub.Coverage.glyphs or ())
                c1_map = getattr(sub.ClassDef1, "classDefs", {}) or {}
                c2_map = getattr(sub.ClassDef2, "classDefs", {}) or {}
                by_c1: dict[int, list[str]] = {}
                for g in cov_glyphs:
                    by_c1.setdefault(int(c1_map.get(g, 0)), []).append(str(g))
                by_c2: dict[int, list[str]] = {}
                for g, cls_idx in c2_map.items():
                    by_c2.setdefault(int(cls_idx), []).append(str(g))
                # Cap class expansion for huge CJK/all-glyph classes.
                for c1_idx, rec1 in enumerate(sub.Class1Record or ()):
                    lefts = by_c1.get(c1_idx)
                    if not lefts:
                        continue
                    for c2_idx, rec2 in enumerate(
                        getattr(rec1, "Class2Record", ()) or ()
                    ):
                        v1 = getattr(rec2, "Value1", None)
                        xadv = int(getattr(v1, "XAdvance", 0) or 0) if v1 else 0
                        if xadv == 0:
                            continue
                        rights = by_c2.get(c2_idx)
                        if not rights:
                            continue
                        for lg in lefts:
                            for rg in rights:
                                key = (lg, rg)
                                if key not in gpos_pairs:
                                    gpos_pairs[key] = xadv
                                if len(gpos_pairs) >= 12000:
                                    break
                            if len(gpos_pairs) >= 12000:
                                break
    if gpos_pairs:
        return {k: v for k, v in gpos_pairs.items() if v != 0}
    return pairs


def _diff_kerning(
    pairs_a: Mapping[tuple[str, str], int],
    pairs_b: Mapping[tuple[str, str], int],
    *,
    limit: int = 24,
) -> dict[str, Any]:
    added: list[dict[str, Any]] = []
    removed: list[dict[str, Any]] = []
    modified: list[dict[str, Any]] = []
    for pair in pairs_a.keys() | pairs_b.keys():
        va = pairs_a.get(pair)
        vb = pairs_b.get(pair)
        if va == vb:
            continue
        label = f"{pair[0]}/{pair[1]}"
        if va is None and vb is not None:
            added.append({"pair": label, "value": vb})
        elif vb is None and va is not None:
            removed.append({"pair": label, "value": va})
        elif va is not None and vb is not None:
            modified.append(
                {"pair": label, "before": va, "after": vb, "delta": vb - va}
            )
    added.sort(key=lambda item: (-abs(int(item["value"])), item["pair"]))
    removed.sort(key=lambda item: (-abs(int(item["value"])), item["pair"]))
    modified.sort(key=lambda item: (-abs(int(item["delta"])), item["pair"]))
    total = len(added) + len(removed) + len(modified)
    return {
        "total_changes": total,
        "added_count": len(added),
        "removed_count": len(removed),
        "modified_count": len(modified),
        "modified": modified[:limit],
        "added": added[: max(8, limit // 2)],
        "removed": removed[: max(8, limit // 2)],
    }


def _collect_target_locations(
    tt_a: TTFont,
    tt_b: TTFont,
    explicit_location: Mapping[str, float] | None,
    *,
    max_locations: int = 6,
) -> list[tuple[str, dict[str, float]]]:
    if explicit_location:
        clean = {str(k): float(v) for k, v in sorted(explicit_location.items())}
        return [(_format_location_label(clean), clean)]

    has_var_a = "fvar" in tt_a
    has_var_b = "fvar" in tt_b
    if not (has_var_a or has_var_b):
        return [("default", {})]

    candidates: list[tuple[str, dict[str, float]]] = []
    seen_keys: set[tuple[tuple[str, float], ...]] = set()

    def _add(name: str, coords: Mapping[str, float]) -> None:
        norm = {str(k): round(float(v), 3) for k, v in sorted(coords.items())}
        key = tuple(norm.items())
        if key in seen_keys:
            return
        seen_keys.add(key)
        candidates.append((name, norm))

    # Prefer named instances from the after font (then before font).
    for tt in (tt_b, tt_a):
        if "fvar" not in tt:
            continue
        fvar: Any = tt["fvar"]
        name_tbl: Any = tt.get("name")
        for inst in fvar.instances:
            label = (
                name_tbl.getDebugName(inst.subfamilyNameID)
                if name_tbl is not None
                else None
            ) or _format_location_label(inst.coordinates)
            _add(label, inst.coordinates)

    # Ensure default and axis extremes are represented if few instances exist.
    ref_tt = tt_b if has_var_b else tt_a
    fvar_ref: Any = ref_tt["fvar"]
    defaults = {ax.axisTag: float(ax.defaultValue) for ax in fvar_ref.axes}
    _add(_format_location_label(defaults, "default"), defaults)
    for ax in fvar_ref.axes:
        if len(candidates) >= max_locations:
            break
        for end_val in (float(ax.minValue), float(ax.maxValue)):
            if abs(end_val - float(ax.defaultValue)) < 1e-4:
                continue
            loc = {**defaults, ax.axisTag: end_val}
            _add(_format_location_label(loc), loc)
            if len(candidates) >= max_locations:
                break

    return candidates[:max_locations]


def _instantiate_for_location(sfnt: bytes, coords: Mapping[str, float]) -> bytes:
    """Pin a variable font to exact user-space axis coordinates; pass static fonts through."""
    if not coords:
        return sfnt
    with TTFont(BytesIO(sfnt), recalcTimestamp=False) as tt:
        if "fvar" not in tt:
            return sfnt
        fvar: Any = tt["fvar"]
        axis_limits: dict[str, float] = {}
        for ax in fvar.axes:
            if ax.axisTag in coords:
                clamped = max(
                    float(ax.minValue),
                    min(float(ax.maxValue), float(coords[ax.axisTag])),
                )
                axis_limits[ax.axisTag] = clamped
            else:
                axis_limits[ax.axisTag] = float(ax.defaultValue)
        inst = instantiateVariableFont(
            tt,
            axis_limits,
            inplace=False,
            overlap=OverlapMode.KEEP_AND_SET_FLAGS,
        )
        buf = BytesIO()
        inst.recalcTimestamp = False
        inst.save(buf)
        return buf.getvalue()


def _glyph_signature(
    glyph_set: Any, gname: str
) -> tuple[tuple[Any, ...], tuple[float, float, float, float] | None]:
    rec = RecordingPen()
    bp = BoundsPen(glyph_set)
    try:
        glyph_set[gname].draw(rec)
        glyph_set[gname].draw(bp)
    except Exception:
        return (), None
    rounded: list[tuple[str, tuple[Any, ...]]] = []
    for op, pts in rec.value:
        clean_pts: list[Any] = []
        for p in pts:
            if isinstance(p, tuple) and len(p) == 2:
                clean_pts.append((round(float(p[0]), 2), round(float(p[1]), 2)))
            else:
                clean_pts.append(p)
        rounded.append((op, tuple(clean_pts)))
    return tuple(rounded), bp.bounds


def _pixel_diff_glyph(
    sfnt_a: bytes, sfnt_b: bytes, gid_a: int, gid_b: int, size: int = 96
) -> int:
    try:
        fa = raster_font(sfnt_a, size)
        fb = raster_font(sfnt_b, size)
        ca, cb = chr(0xF0000 + gid_a), chr(0xF0000 + gid_b)
        ba = fa.getbbox(ca, anchor="ls") or (0, -size, size, 0)
        bb = fb.getbbox(cb, anchor="ls") or (0, -size, size, 0)
        lo = math.floor(min(0, ba[0], bb[0])) - 4
        top = math.floor(min(-size, ba[1], bb[1])) - 4
        hi = math.ceil(max(size, ba[2], bb[2])) + 4
        bot = math.ceil(max(16, ba[3], bb[3])) + 4
        w = max(8, min(384, hi - lo))
        h = max(8, min(384, bot - top))
        ia = Image.new("L", (w, h), 255)
        ib = Image.new("L", (w, h), 255)
        ImageDraw.Draw(ia).text((-lo, -top), ca, font=fa, fill=0, anchor="ls")
        ImageDraw.Draw(ib).text((-lo, -top), cb, font=fb, fill=0, anchor="ls")
        diff = ImageChops.difference(ia, ib)
        return sum(1 for px in diff.tobytes() if px >= 16)
    except Exception:
        return 0


def _shape_sfnt(
    sfnt: bytes, order: Sequence[str], text: str
) -> tuple[list[tuple[str, int, int, int]], int]:
    face = hb.Face(sfnt)
    hfont = hb.Font(face)
    buf = hb.Buffer()
    buf.add_str(text)
    buf.guess_segment_properties()
    hb.shape(hfont, buf, {"kern": True, "liga": True, "mark": True, "mkmk": True})
    items: list[tuple[str, int, int, int]] = []
    total_x = 0
    for info, pos in zip(buf.glyph_infos or (), buf.glyph_positions or (), strict=True):
        gname = (
            order[info.codepoint]
            if 0 <= info.codepoint < len(order)
            else f"gid{info.codepoint}"
        )
        items.append((gname, int(pos.x_advance), int(pos.x_offset), int(pos.y_offset)))
        total_x += int(pos.x_advance)
    return items, total_x


def _pixel_diff_word(
    sfnt_a: bytes,
    order_a: Sequence[str],
    upm_a: int,
    sfnt_b: bytes,
    order_b: Sequence[str],
    upm_b: int,
    text: str,
) -> int:
    try:

        def _run_dict(sfnt: bytes, order: Sequence[str]) -> ShapedWord:
            face = hb.Face(sfnt)
            hfont = hb.Font(face)
            buf = hb.Buffer()
            buf.add_str(text)
            buf.guess_segment_properties()
            hb.shape(
                hfont, buf, {"kern": True, "liga": True, "mark": True, "mkmk": True}
            )
            x = 0
            y = 0
            items: list[ShapedGlyph] = []
            for info, pos in zip(
                buf.glyph_infos or (), buf.glyph_positions or (), strict=True
            ):
                items.append(
                    {
                        "glyph": None,
                        "name": order[info.codepoint]
                        if info.codepoint < len(order)
                        else "",
                        "cluster": info.cluster,
                        "index": info.codepoint,
                        "x": x + pos.x_offset,
                        "y": y + pos.y_offset,
                        "advance": pos.x_advance,
                        "x_offset": pos.x_offset,
                        "y_offset": pos.y_offset,
                    }
                )
                x += pos.x_advance
                y += pos.y_advance
            return {"items": items, "width": x, "direction": str(buf.direction)}

        ra = _run_dict(sfnt_a, order_a)
        rb = _run_dict(sfnt_b, order_b)
        size = min(
            72,
            proof_size(ra["width"], upm_a),
            proof_size(rb["width"], upm_b),
        )
        fa, items_a, box_a = proof_row(sfnt_a, ra, size, upm_a)
        fb, items_b, box_b = proof_row(sfnt_b, rb, size, upm_b)
        left = min(box_a[0], box_b[0])
        top = min(box_a[1], box_b[1])
        right = max(box_a[2], box_b[2])
        bottom = max(box_a[3], box_b[3])
        w = max(8, min(900, right - left + 16))
        h = max(8, min(220, bottom - top + 16))
        ia = Image.new("L", (w, h), 255)
        ib = Image.new("L", (w, h), 255)
        da = ImageDraw.Draw(ia)
        db = ImageDraw.Draw(ib)
        for x, y, ch in items_a:
            da.text((8 - left + x, 8 - top + y), ch, font=fa, fill=0, anchor="ls")
        for x, y, ch in items_b:
            db.text((8 - left + x, 8 - top + y), ch, font=fb, fill=0, anchor="ls")
        diff = ImageChops.difference(ia, ib)
        return sum(1 for px in diff.tobytes() if px >= 16)
    except Exception:
        return 0


def _select_sample_words(
    cmap_common: Mapping[int, str],
    explicit_words: Sequence[str] | None,
    preview_text: str | None,
    kern_modified: Sequence[dict[str, Any]],
    tt_ref: TTFont,
) -> list[str]:
    words: list[str] = []
    seen: set[str] = set()

    def _push(w: str) -> None:
        clean = w.strip()
        if clean and clean not in seen:
            seen.add(clean)
            words.append(clean)

    for w in explicit_words or ():
        _push(w)
    if preview_text:
        covered = "".join(
            ch for ch in preview_text if ch == " " or ord(ch) in cmap_common
        )
        if covered.strip():
            _push(covered.strip()[:48])
        for tok in preview_text.split():
            if len(tok) >= 2 and all(ord(ch) in cmap_common for ch in tok):
                _push(tok)
                if len(words) >= 8:
                    break

    # Include kerning-affected character pairs so kerning shifts always appear in word diffs.
    gname_to_char: dict[str, str] = {}
    for cp, gn in cmap_common.items():
        if gn not in gname_to_char and chr(cp).isprintable():
            gname_to_char[gn] = chr(cp)
    for entry in kern_modified[:6]:
        parts = str(entry["pair"]).split("/")
        if len(parts) == 2 and parts[0] in gname_to_char and parts[1] in gname_to_char:
            _push(gname_to_char[parts[0]] + gname_to_char[parts[1]])

    for stock in (
        "Hamburgefontsiv",
        "AVATAR",
        "To Wa Yo",
        "HOno noon",
        "0123456789",
    ):
        if all(ch == " " or ord(ch) in cmap_common for ch in stock):
            _push(stock)
        if len(words) >= 12:
            break

    if not words and cmap_common:
        sample_chars = [
            chr(cp)
            for cp in sorted(cmap_common)
            if 0x21 <= cp <= 0x10FFFF and chr(cp).isprintable()
        ][:12]
        if sample_chars:
            _push("".join(sample_chars))
    _ = tt_ref
    return words[:16]


def _builtin_diff_at_location(
    sfnt_a: bytes,
    sfnt_b: bytes,
    loc_label: str,
    coords: Mapping[str, float],
    *,
    explicit_words: Sequence[str] | None,
    preview_text: str | None,
    max_glyphs: int = 32,
    max_words: int = 16,
) -> dict[str, Any]:
    inst_a = _instantiate_for_location(sfnt_a, coords)
    inst_b = _instantiate_for_location(sfnt_b, coords)
    with TTFont(BytesIO(inst_a)) as tt_a, TTFont(BytesIO(inst_b)) as tt_b:
        order_a = tt_a.getGlyphOrder()
        order_b = tt_b.getGlyphOrder()
        idx_a = {g: i for i, g in enumerate(order_a)}
        idx_b = {g: i for i, g in enumerate(order_b)}
        cmap_a = tt_a.getBestCmap() or {}
        cmap_b = tt_b.getBestCmap() or {}
        common_cps = {cp: cmap_a[cp] for cp in cmap_a.keys() & cmap_b.keys()}
        hmtx_a = tt_a["hmtx"].metrics
        hmtx_b = tt_b["hmtx"].metrics
        gset_a = tt_a.getGlyphSet()
        gset_b = tt_b.getGlyphSet()
        upm_a = int(header(tt_a).unitsPerEm)
        upm_b = int(header(tt_b).unitsPerEm)

        # Compare all shared glyphs (encoded by codepoint first, plus shared unencoded names).
        pairs_to_check: list[tuple[str, str, int | None]] = []
        seen_names: set[tuple[str, str]] = set()
        for cp in sorted(common_cps):
            ga, gb = cmap_a[cp], cmap_b[cp]
            if (ga, gb) not in seen_names:
                seen_names.add((ga, gb))
                pairs_to_check.append((ga, gb, cp))
        for gn in order_a:
            if gn in idx_b and gn != ".notdef" and (gn, gn) not in seen_names:
                seen_names.add((gn, gn))
                pairs_to_check.append((gn, gn, None))

        modified_glyphs: list[dict[str, Any]] = []
        identical_count = 0
        for ga, gb, cp in pairs_to_check:
            adv_a, lsb_a = hmtx_a.get(ga, (0, 0))
            adv_b, lsb_b = hmtx_b.get(gb, (0, 0))
            sig_a, box_a = _glyph_signature(gset_a, ga)
            sig_b, box_b = _glyph_signature(gset_b, gb)
            adv_delta = int(adv_b) - int(adv_a)
            lsb_delta = int(lsb_b) - int(lsb_a)
            rsb_a = (int(adv_a) - round(box_a[2])) if box_a is not None else None
            rsb_b = (int(adv_b) - round(box_b[2])) if box_b is not None else None
            rsb_delta = (
                (rsb_b - rsb_a) if (rsb_a is not None and rsb_b is not None) else 0
            )
            outline_changed = sig_a != sig_b
            bbox_changed = box_a != box_b
            if (
                adv_delta == 0
                and lsb_delta == 0
                and not outline_changed
                and not bbox_changed
            ):
                identical_count += 1
                continue
            px_diff = _pixel_diff_glyph(inst_a, inst_b, idx_a[ga], idx_b[gb])
            entry: dict[str, Any] = {
                "glyph": gb,
                "char": chr(cp) if cp is not None else "",
                "unicode": f"U+{cp:04X}" if cp is not None else "",
                "advance_before": int(adv_a),
                "advance_after": int(adv_b),
                "advance_delta": adv_delta,
                "lsb_delta": lsb_delta,
                "rsb_delta": rsb_delta,
                "outline_changed": outline_changed,
                "bbox_changed": bbox_changed,
                "differing_pixels": px_diff,
            }
            if ga != gb:
                entry["glyph_before"] = ga
            modified_glyphs.append(entry)

        modified_glyphs.sort(
            key=lambda g: (
                -int(g["differing_pixels"]),
                -abs(int(g["advance_delta"])),
                g["glyph"],
            )
        )

        kern_diff = _diff_kerning(
            _extract_kerning_pairs(tt_a),
            _extract_kerning_pairs(tt_b),
        )

        sample_words = _select_sample_words(
            common_cps, explicit_words, preview_text, kern_diff["modified"], tt_b
        )
        word_diffs: list[dict[str, Any]] = []
        for word in sample_words:
            items_a, width_a = _shape_sfnt(inst_a, order_a, word)
            items_b, width_b = _shape_sfnt(inst_b, order_b, word)
            buf_a = "|".join(f"{n}:{adv}" for n, adv, _, _ in items_a)
            buf_b = "|".join(f"{n}:{adv}" for n, adv, _, _ in items_b)
            px = _pixel_diff_word(inst_a, order_a, upm_a, inst_b, order_b, upm_b, word)
            if buf_a != buf_b or width_a != width_b or px > 0:
                word_diffs.append(
                    {
                        "word": word,
                        "width_before": width_a,
                        "width_after": width_b,
                        "width_delta": width_b - width_a,
                        "buffer_changed": buf_a != buf_b,
                        "buffer_a": buf_a,
                        "buffer_b": buf_b if buf_b != buf_a else None,
                        "differing_pixels": px,
                    }
                )
        word_diffs.sort(
            key=lambda w: (
                -int(w["differing_pixels"]),
                -abs(int(w["width_delta"])),
                w["word"],
            )
        )

    return {
        "location": loc_label,
        "coords": dict(coords),
        "modified_glyph_count": len(modified_glyphs),
        "identical_glyph_count": identical_count,
        "glyphs": modified_glyphs[:max_glyphs],
        "kerning": kern_diff,
        "word_diff_count": len(word_diffs),
        "words": word_diffs[:max_words],
    }


def _builtin_diff_bytes(
    sfnt_a: bytes,
    sfnt_b: bytes,
    *,
    location: Mapping[str, float] | None = None,
    words: Sequence[str] | None = None,
    preview_text: str | None = None,
) -> dict[str, Any]:
    with TTFont(BytesIO(sfnt_a)) as tt_a, TTFont(BytesIO(sfnt_b)) as tt_b:
        cmap_a = tt_a.getBestCmap() or {}
        cmap_b = tt_b.getBestCmap() or {}
        added_cps = sorted(cmap_b.keys() - cmap_a.keys())
        removed_cps = sorted(cmap_a.keys() - cmap_b.keys())
        meta_a = _extract_metadata(tt_a)
        meta_b = _extract_metadata(tt_b)
        metric_diffs: list[dict[str, Any]] = []
        for field in sorted(meta_a.keys() | meta_b.keys()):
            if meta_a.get(field) != meta_b.get(field):
                metric_diffs.append(
                    {
                        "field": field,
                        "before": meta_a.get(field),
                        "after": meta_b.get(field),
                    }
                )

        tags_a = {t for t in list(tt_a.keys()) if t != "GlyphOrder"}
        tags_b = {t for t in list(tt_b.keys()) if t != "GlyphOrder"}
        changed_tables: list[dict[str, Any]] = []
        for tag in sorted(tags_a | tags_b):
            if tag not in tags_a:
                changed_tables.append({"table": tag, "change": "added"})
            elif tag not in tags_b:
                changed_tables.append({"table": tag, "change": "removed"})
            else:
                ra = tt_a.getTableData(tag)
                rb = tt_b.getTableData(tag)
                if ra != rb:
                    changed_tables.append(
                        {
                            "table": tag,
                            "change": "modified",
                            "bytes_before": len(ra),
                            "bytes_after": len(rb),
                            "bytes_delta": len(rb) - len(ra),
                        }
                    )

        target_locs = _collect_target_locations(tt_a, tt_b, location)

    loc_results = [
        _builtin_diff_at_location(
            sfnt_a,
            sfnt_b,
            loc_label,
            coords,
            explicit_words=words,
            preview_text=preview_text,
        )
        for loc_label, coords in target_locs
    ]

    all_mod_glyphs = {g["glyph"] for loc in loc_results for g in loc["glyphs"]}
    max_kern_changes = max(
        (loc["kerning"]["total_changes"] for loc in loc_results), default=0
    )
    total_word_diffs = sum(int(loc["word_diff_count"]) for loc in loc_results)
    changed_locs = [
        loc["location"]
        for loc in loc_results
        if loc["modified_glyph_count"] > 0
        or loc["kerning"]["total_changes"] > 0
        or loc["word_diff_count"] > 0
    ]

    points: list[str] = []
    if added_cps:
        sample = ", ".join(f"{chr(cp)} (U+{cp:04X})" for cp in added_cps[:10])
        points.append(f"Added {len(added_cps)} encoded glyph(s): {sample}.")
    if removed_cps:
        sample = ", ".join(f"{chr(cp)} (U+{cp:04X})" for cp in removed_cps[:10])
        points.append(f"Removed {len(removed_cps)} encoded glyph(s): {sample}.")
    if all_mod_glyphs:
        top_g = sorted(all_mod_glyphs)[:12]
        points.append(
            f"{len(all_mod_glyphs)} glyph(s) changed in outline or metrics: {', '.join(top_g)}."
        )
    if max_kern_changes:
        points.append(f"{max_kern_changes} kerning pair difference(s) detected.")
    if metric_diffs:
        fields = ", ".join(m["field"] for m in metric_diffs[:8])
        points.append(
            f"{len(metric_diffs)} metadata/metric field(s) changed: {fields}."
        )
    if len(target_locs) > 1 and changed_locs:
        points.append(
            f"Changes observed across {len(changed_locs)}/{len(target_locs)} variable location(s): {', '.join(changed_locs)}."
        )
    if not points:
        points.append("No outline, metric, kerning, or table differences detected.")

    changed = bool(
        added_cps
        or removed_cps
        or all_mod_glyphs
        or max_kern_changes
        or metric_diffs
        or total_word_diffs
    )

    def _pl(count: int, singular: str, plural: str | None = None) -> str:
        return (
            f"{count} {singular}"
            if count == 1
            else f"{count} {plural or (singular + 's')}"
        )

    overview_parts: list[str] = []
    if added_cps:
        overview_parts.append(f"+{_pl(len(added_cps), 'glyph')}")
    if removed_cps:
        overview_parts.append(f"-{_pl(len(removed_cps), 'glyph')}")
    if all_mod_glyphs:
        overview_parts.append(_pl(len(all_mod_glyphs), "modified glyph"))
    if max_kern_changes:
        overview_parts.append(_pl(max_kern_changes, "kerning change"))
    if metric_diffs:
        overview_parts.append(_pl(len(metric_diffs), "metric/metadata change"))
    overview = (
        ", ".join(overview_parts)
        if overview_parts
        else "Identical compiled output across checked locations"
    )

    primary_loc = loc_results[0] if loc_results else None
    return {
        "summary": {
            "changed": changed,
            "overview": overview,
            "points": points,
            "counts": {
                "added_glyphs": len(added_cps),
                "removed_glyphs": len(removed_cps),
                "modified_glyphs": len(all_mod_glyphs),
                "kerning_changes": max_kern_changes,
                "metric_changes": len(metric_diffs),
                "table_changes": len(changed_tables),
                "word_diffs": total_word_diffs,
                "locations_checked": len(loc_results),
            },
            "changed_locations": changed_locs,
        },
        "cmap": {
            "added": [
                {
                    "char": chr(cp),
                    "unicode": f"U+{cp:04X}",
                    "glyph": cmap_b[cp],
                    "name": _unicode_name(cp),
                }
                for cp in added_cps[:40]
            ],
            "removed": [
                {
                    "char": chr(cp),
                    "unicode": f"U+{cp:04X}",
                    "glyph": cmap_a[cp],
                    "name": _unicode_name(cp),
                }
                for cp in removed_cps[:40]
            ],
        },
        "metrics": metric_diffs[:40],
        "tables": changed_tables[:32],
        "glyphs": primary_loc["glyphs"] if primary_loc else [],
        "kerning": primary_loc["kerning"] if primary_loc else _diff_kerning({}, {}),
        "words": primary_loc["words"] if primary_loc else [],
        "locations": loc_results,
    }


def _run_diffenator3(
    bin_path: str,
    before_path: Path,
    after_path: Path,
    *,
    location: Mapping[str, float] | None,
    words: Sequence[str] | None,
    include_languages: bool,
    out_dir: Path | None = None,
) -> str:
    if out_dir is None:
        cmd = [bin_path, "--json", "--quiet"]
        limit = 32
    else:
        out_dir.mkdir(parents=True, exist_ok=True)
        cmd = [bin_path, "--html", "--quiet", "--output", str(out_dir)]
        limit = 64
    cmd.extend(["--max-changes", "64", "--limit", str(limit)])
    if location:
        cmd.extend(["--location", _format_location_arg(location)])
    if not include_languages:
        cmd.append("--no-languages")

    with tempfile.TemporaryDirectory(prefix="fontcel-d3-wl-") as wl_tmp:
        if words:
            wl_file = Path(wl_tmp) / "custom_words.txt"
            wl_file.write_text(
                "\n".join(w.strip() for w in words if w.strip()) + "\n",
                encoding="utf-8",
            )
            cmd.extend(["--custom-wordlists", str(wl_file)])
        cmd.extend([str(before_path), str(after_path)])
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            check=False,
            timeout=90,
        )
    if res.returncode != 0:
        err = (res.stderr or res.stdout).strip()[:400]
        label = "diffenator3" if out_dir is None else "diffenator3 --html"
        raise RuntimeError(f"{label} exited with code {res.returncode}: {err}")
    return res.stdout.strip()


def _parse_diffenator3_json(raw_out: str) -> dict[str, Any]:
    if not raw_out:
        raise RuntimeError("diffenator3 returned empty JSON output.")
    parsed = json.loads(raw_out)
    if not isinstance(parsed, dict):
        raise RuntimeError("diffenator3 JSON output was not a JSON object.")
    return parsed


def _diffenator3_html_path(out_dir: Path) -> Path:
    index = out_dir / "diffenator.html"
    if not index.is_file():
        html_files = sorted(out_dir.glob("*.html"))
        if not html_files:
            raise RuntimeError("diffenator3 --html did not produce an HTML report.")
        return html_files[0]
    return index


def _merge_diffenator3_into_report(
    builtin: dict[str, Any], d3_raw: Mapping[str, Any]
) -> dict[str, Any]:
    """Combine Diffenator3's authoritative Report with Fontcel's numeric metric/kerning deltas."""
    merged = dict(builtin)
    sig = d3_raw.get("signature_summary")
    if isinstance(sig, dict):
        merged["signature_summary"] = sig
        if sig.get("overview"):
            merged["summary"]["overview"] = str(sig["overview"])
        if isinstance(sig.get("points"), list) and sig["points"]:
            merged["summary"]["points"] = [str(p) for p in sig["points"][:12]]
        if isinstance(sig.get("changed_locations"), list):
            merged["summary"]["changed_locations"] = [
                str(loc) for loc in sig["changed_locations"][:16]
            ]

    cmap_raw = d3_raw.get("cmap_diff")
    if isinstance(cmap_raw, dict):
        added_raw = cmap_raw.get("new") or []
        missing_raw = cmap_raw.get("missing") or []
        merged["summary"]["counts"]["added_glyphs"] = len(added_raw)
        merged["summary"]["counts"]["removed_glyphs"] = len(missing_raw)
        if added_raw and not merged["cmap"]["added"]:
            merged["cmap"]["added"] = [
                {
                    "char": str(item.get("string", "")),
                    "name": item.get("name"),
                }
                for item in added_raw[:40]
                if isinstance(item, dict)
            ]
        if missing_raw and not merged["cmap"]["removed"]:
            merged["cmap"]["removed"] = [
                {
                    "char": str(item.get("string", "")),
                    "name": item.get("name"),
                }
                for item in missing_raw[:40]
                if isinstance(item, dict)
            ]

    d3_tables = d3_raw.get("tables")
    if isinstance(d3_tables, dict) and d3_tables:
        merged["diffenator3_tables"] = sorted(d3_tables.keys())[:32]

    d3_langs = d3_raw.get("languages")
    if isinstance(d3_langs, dict):
        changed_langs = [
            {"language": lang, **vals}
            for lang, vals in sorted(d3_langs.items())
            if isinstance(vals, dict)
            and (
                vals.get("level_a") != vals.get("level_b")
                or vals.get("fixes_a") != vals.get("fixes_b")
            )
        ]
        merged["languages"] = changed_langs[:24]

    d3_locs = d3_raw.get("locations")
    if isinstance(d3_locs, list) and d3_locs:
        d3_loc_summaries: list[dict[str, Any]] = []
        total_d3_words = 0
        d3_glyph_names: set[str] = set()
        for loc in d3_locs[:12]:
            if not isinstance(loc, dict):
                continue
            raw_glyphs = [g for g in (loc.get("glyphs") or []) if isinstance(g, dict)]
            raw_glyphs.sort(key=lambda g: -int(g.get("differing_pixels", 0)))
            for g in raw_glyphs:
                d3_glyph_names.add(
                    str(g.get("string") or g.get("unicode") or g.get("name"))
                )
            flat_words: list[dict[str, Any]] = []
            words_map = loc.get("words")
            if isinstance(words_map, dict):
                for wl_name, entries in words_map.items():
                    if not isinstance(entries, list):
                        continue
                    for w in entries:
                        if isinstance(w, dict):
                            flat_words.append({"wordlist": wl_name, **w})
            flat_words.sort(key=lambda w: -int(w.get("differing_pixels", 0)))
            total_d3_words += len(flat_words)
            d3_loc_summaries.append(
                {
                    "location": str(loc.get("location") or "default"),
                    "coords": loc.get("coords") or {},
                    "error": loc.get("error"),
                    "modified_glyph_count": len(raw_glyphs),
                    "glyphs": [
                        {
                            "char": str(g.get("string", "")),
                            "name": str(g.get("name", "")),
                            "unicode": str(g.get("unicode", "")),
                            "differing_pixels": int(g.get("differing_pixels", 0)),
                            "has_overlap_difference": bool(
                                g.get("has_overlap_difference", False)
                            ),
                        }
                        for g in raw_glyphs[:24]
                    ],
                    "word_diff_count": len(flat_words),
                    "words": [
                        {
                            "wordlist": str(w.get("wordlist", "")),
                            "word": str(w.get("word", "")),
                            "buffer_a": str(w.get("buffer_a", "")),
                            "buffer_b": w.get("buffer_b"),
                            "differing_pixels": int(w.get("differing_pixels", 0)),
                            "ot_features": str(w.get("ot_features", "")),
                            "lang": str(w.get("lang", "")),
                            "has_overlap_difference": bool(
                                w.get("has_overlap_difference", False)
                            ),
                        }
                        for w in flat_words[:16]
                    ],
                }
            )
        merged["diffenator3_locations"] = d3_loc_summaries
        if total_d3_words > 0:
            merged["summary"]["counts"]["word_diffs"] = total_d3_words
            merged["summary"]["changed"] = True
        if d3_glyph_names:
            merged["summary"]["counts"]["modified_glyphs"] = max(
                int(merged["summary"]["counts"]["modified_glyphs"]),
                len(d3_glyph_names),
            )
            merged["summary"]["changed"] = True
    return merged


def _write_builtin_html_report(
    out_file: Path,
    sfnt_a: bytes,
    sfnt_b: bytes,
    report: Mapping[str, Any],
    specimen: str,
) -> Path:
    """Generate a self-contained offline visual comparison HTML report when diffenator3 is absent."""
    b64_a = base64.b64encode(sfnt_a).decode("ascii")
    b64_b = base64.b64encode(sfnt_b).decode("ascii")
    mime_a = "font/otf" if sfnt_a[:4] == b"OTTO" else "font/ttf"
    mime_b = "font/otf" if sfnt_b[:4] == b"OTTO" else "font/ttf"
    before_lbl = html_lib.escape(str(report["before"]["label"]))
    after_lbl = html_lib.escape(str(report["after"]["label"]))
    overview = html_lib.escape(str(report["summary"]["overview"]))
    safe_spec = html_lib.escape(specimen or "Hamburgefontsiv 0123456789")
    glyph_rows = "".join(
        f"<tr><td>{html_lib.escape(g.get('char') or g['glyph'])}</td>"
        f"<td>{html_lib.escape(g['glyph'])}</td>"
        f"<td>{g['advance_before']} &rarr; {g['advance_after']} ({g['advance_delta']:+d})</td>"
        f"<td>{g['differing_pixels']}</td></tr>"
        for g in report.get("glyphs", [])[:32]
    )
    kern_rows = "".join(
        f"<tr><td>{html_lib.escape(k['pair'])}</td>"
        f"<td>{k['before']} &rarr; {k['after']} ({k['delta']:+d})</td></tr>"
        for k in report.get("kerning", {}).get("modified", [])[:24]
    )
    doc = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Fontcel Diff — {before_lbl} vs {after_lbl}</title>
<style>
@font-face{{font-family:"FCBefore";src:url("data:{mime_a};base64,{b64_a}");}}
@font-face{{font-family:"FCAfter";src:url("data:{mime_b};base64,{b64_b}");}}
body{{font-family:system-ui,-apple-system,sans-serif;max-width:1100px;margin:24px auto;padding:0 20px;color:#111;background:#fff}}
header{{border-bottom:2px solid #000;padding-bottom:12px;margin-bottom:18px}}
h1{{margin:0 0 6px;font-size:22px}}
.meta{{color:#444;font-size:13px}}
.controls{{display:flex;gap:12px;align-items:center;margin:14px 0}}
.controls input{{flex:1;padding:6px 10px;border:1px solid #000;font-size:14px}}
.specimen{{border:1px solid #000;padding:20px;margin:12px 0;font-size:56px;line-height:1.2;word-break:break-word}}
.overlay{{position:relative}}.overlay .a{{font-family:"FCBefore",sans-serif;color:rgba(220,38,38,0.55)}}
.overlay .b{{font-family:"FCAfter",sans-serif;color:rgba(0,0,0,0.85);position:absolute;inset:20px;pointer-events:none}}
.side{{display:grid;grid-template-columns:1fr 1fr;gap:16px}}.side .a{{font-family:"FCBefore",sans-serif}}.side .b{{font-family:"FCAfter",sans-serif}}
table{{width:100%;border-collapse:collapse;margin:14px 0;font-size:13px}}th,td{{text-align:left;padding:6px 8px;border-bottom:1px solid #ddd}}
</style></head><body>
<header><h1>{before_lbl} &rarr; {after_lbl}</h1><div class="meta">{overview} &middot; Built-in Fontcel binary diff</div></header>
<div class="controls"><input id="txt" value="{safe_spec}" aria-label="Specimen text"></div>
<div class="specimen overlay"><div class="a" id="oa">{safe_spec}</div><div class="b" id="ob">{safe_spec}</div></div>
<div class="side"><div class="specimen a" id="sa">{safe_spec}</div><div class="specimen b" id="sb">{safe_spec}</div></div>
<h2>Modified glyphs</h2><table><thead><tr><th>Char</th><th>Glyph</th><th>Advance</th><th>Diff px</th></tr></thead><tbody>{glyph_rows or '<tr><td colspan="4">None</td></tr>'}</tbody></table>
<h2>Modified kerning</h2><table><thead><tr><th>Pair</th><th>Delta</th></tr></thead><tbody>{kern_rows or '<tr><td colspan="2">None</td></tr>'}</tbody></table>
<script>const t=document.getElementById("txt");t.addEventListener("input",()=>{{for(const id of["oa","ob","sa","sb"])document.getElementById(id).textContent=t.value;}});</script>
</body></html>"""
    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.write_text(doc, encoding="utf-8")
    return out_file


def _compile_family_for_diff(
    doc: store.ProjectDocument,
    fmt: Literal[
        "otf", "ttf", "woff2", "variable_ttf", "variable_otf", "variable_woff2"
    ],
) -> bytes:
    fam = doc.family
    rev_ts = store.revision_timestamp(doc.id, doc.revision)
    if fmt in ("variable_ttf", "variable_otf", "variable_woff2"):
        outline: Literal["ttf", "cff2"] = "cff2" if fmt == "variable_otf" else "ttf"
        flavor: Literal["woff", "woff2"] | None = (
            "woff2" if fmt == "variable_woff2" else None
        )
        return designspace.compile_variable(
            fam,
            outline_format=outline,
            web_flavor=flavor,
            allow_no_variation=True,
            timestamp=rev_ts,
        )
    return cached_font_bytes_for(doc.data, fam, fmt, timestamp=rev_ts)


def _can_compile_variable(fam: Family) -> bool:
    if not fam.masters or not effective_axes(fam):
        return False
    return not masters.compatibility(fam)


def _critique_delta(
    before_doc: store.ProjectDocument, after_doc: store.ProjectDocument
) -> dict[str, Any]:
    cb = critique.cached_critique(
        before_doc.data, max_issues=32, family=before_doc.family
    )
    ca = critique.cached_critique(
        after_doc.data, max_issues=32, family=after_doc.family
    )

    def _issue_key(item: Mapping[str, Any]) -> tuple[str, str]:
        return (str(item.get("glyph") or ""), str(item.get("kind") or ""))

    keys_b = {_issue_key(i): i for i in cb.get("top_issues", ())}
    keys_a = {_issue_key(i): i for i in ca.get("top_issues", ())}
    resolved = [
        {
            "glyph": k[0] or None,
            "kind": k[1],
            "message": str(keys_b[k].get("message", "")),
        }
        for k in sorted(keys_b.keys() - keys_a.keys())[:12]
    ]
    introduced = [
        {
            "glyph": k[0] or None,
            "kind": k[1],
            "message": str(keys_a[k].get("message", "")),
        }
        for k in sorted(keys_a.keys() - keys_b.keys())[:12]
    ]
    return {
        "score_before": int(cb["score"]),
        "score_after": int(ca["score"]),
        "score_delta": int(ca["score"]) - int(cb["score"]),
        "issues_before": int(cb["total_issues"]),
        "issues_after": int(ca["total_issues"]),
        "resolved_issues": resolved,
        "new_issues": introduced,
    }


def compare_bytes(
    before_bytes: bytes,
    after_bytes: bytes,
    *,
    before_label: str = "before",
    after_label: str = "after",
    before_revision: int | None = None,
    after_revision: int | None = None,
    location: Mapping[str, float] | None = None,
    words: Sequence[str] | None = None,
    preview_text: str | None = None,
    engine: DiffEngine = "auto",
    html_report: bool = False,
    html_dir: Path | None = None,
    html_url_prefix: str | None = None,
    include_languages: bool = False,
    include_preview_fonts: bool = False,
) -> dict[str, Any]:
    """Compare two compiled font binaries using Diffenator3 when installed, else built-in binary diff."""
    sfnt_a, container_a = _sfnt_bytes(before_bytes)
    sfnt_b, container_b = _sfnt_bytes(after_bytes)
    d3_info = diffenator3_status()

    if engine == "diffenator3" and not d3_info["available"]:
        raise ValueError(
            "Google Fonts diffenator3 binary is not installed on PATH. "
            f"{DIFFENATOR3_INSTALL_HINT}"
        )

    builtin = _builtin_diff_bytes(
        sfnt_a,
        sfnt_b,
        location=location,
        words=words,
        preview_text=preview_text,
    )
    report: dict[str, Any] = {
        "engine": "builtin",
        "diffenator3": {**d3_info, "used": False},
        "before": _font_summary(
            sfnt_a, label=before_label, container=container_a, revision=before_revision
        ),
        "after": _font_summary(
            sfnt_b, label=after_label, container=container_b, revision=after_revision
        ),
        **builtin,
    }

    want_d3 = engine in ("auto", "diffenator3") and bool(d3_info["available"])
    d3_bin = str(d3_info["path"]) if want_d3 else None
    if d3_bin:
        with tempfile.TemporaryDirectory(prefix="fontcel-d3-") as tmp:
            p_a = Path(tmp) / f"before{_sfnt_extension(sfnt_a)}"
            p_b = Path(tmp) / f"after{_sfnt_extension(sfnt_b)}"
            p_a.write_bytes(sfnt_a)
            p_b.write_bytes(sfnt_b)
            try:
                raw_json = _run_diffenator3(
                    d3_bin,
                    p_a,
                    p_b,
                    location=location,
                    words=words,
                    include_languages=include_languages,
                )
                report = _merge_diffenator3_into_report(
                    report, _parse_diffenator3_json(raw_json)
                )
                report["engine"] = "diffenator3"
                report["diffenator3"] = {**d3_info, "used": True}
                if html_report and html_dir is not None:
                    _run_diffenator3(
                        d3_bin,
                        p_a,
                        p_b,
                        out_dir=html_dir,
                        location=location,
                        words=words,
                        include_languages=include_languages,
                    )
                    html_file = _diffenator3_html_path(html_dir)
                    report["html_report"] = {
                        "path": str(html_file),
                        "filename": html_file.name,
                        "engine": "diffenator3",
                        **(
                            {"download_url": f"{html_url_prefix}/{html_file.name}"}
                            if html_url_prefix
                            else {}
                        ),
                    }
            except Exception as exc:
                if engine == "diffenator3":
                    raise ValueError(f"diffenator3 failed: {exc}") from None
                report["diffenator3"] = {
                    **d3_info,
                    "used": False,
                    "error": str(exc),
                }

    if html_report and "html_report" not in report and html_dir is not None:
        html_file = _write_builtin_html_report(
            html_dir / "diff.html",
            sfnt_a,
            sfnt_b,
            report,
            preview_text or "Hamburgefontsiv 0123456789",
        )
        report["html_report"] = {
            "path": str(html_file),
            "filename": html_file.name,
            "engine": "builtin",
            **(
                {"download_url": f"{html_url_prefix}/{html_file.name}"}
                if html_url_prefix
                else {}
            ),
        }

    if (
        include_preview_fonts
        and len(sfnt_a) <= 4 * 1024 * 1024
        and len(sfnt_b) <= 4 * 1024 * 1024
    ):
        # Keep Studio preview compact (cap at 4 MiB each).
        report["preview_fonts"] = {
            "before_mime": "font/otf" if sfnt_a[:4] == b"OTTO" else "font/ttf",
            "before_base64": base64.b64encode(sfnt_a).decode("ascii"),
            "after_mime": "font/otf" if sfnt_b[:4] == b"OTTO" else "font/ttf",
            "after_base64": base64.b64encode(sfnt_b).decode("ascii"),
        }

    return report


def compare_project_revisions(
    project_id: str,
    *,
    before_revision: int | None = None,
    after_revision: int | None = None,
    format: DiffFormat = "auto",
    location: Mapping[str, float] | None = None,
    words: Sequence[str] | None = None,
    engine: DiffEngine = "auto",
    html_report: bool = False,
    include_languages: bool = False,
    include_preview_fonts: bool = False,
) -> dict[str, Any]:
    """Compile and diff two retained revisions of a Fontcel project."""
    revs = store.list_revisions(project_id, limit=30)
    if not revs:
        raise ValueError(f"Project {project_id!r} has no retained revisions.")

    resolved_after = (
        after_revision if after_revision is not None else int(revs[0]["revision"])
    )
    if before_revision is not None:
        resolved_before = before_revision
    else:
        older = [
            int(r["revision"]) for r in revs if int(r["revision"]) < resolved_after
        ]
        resolved_before = older[0] if older else resolved_after

    before_doc = store.read_revision(project_id, resolved_before)
    after_doc = store.read_revision(project_id, resolved_after)

    chosen_fmt: Literal[
        "otf", "ttf", "woff2", "variable_ttf", "variable_otf", "variable_woff2"
    ]
    if format == "auto":
        if _can_compile_variable(before_doc.family) and _can_compile_variable(
            after_doc.family
        ):
            chosen_fmt = "variable_ttf"
        else:
            chosen_fmt = "ttf"
    else:
        chosen_fmt = format

    bytes_a = _compile_family_for_diff(before_doc, chosen_fmt)
    bytes_b = _compile_family_for_diff(after_doc, chosen_fmt)

    subdir = f"diff-r{resolved_before}-r{resolved_after}-{chosen_fmt}"
    html_dir = (store.home() / "exports" / project_id / subdir) if html_report else None
    html_url_prefix = f"/exports/{project_id}/{subdir}" if html_report else None

    result = compare_bytes(
        bytes_a,
        bytes_b,
        before_label=f"{before_doc.family.name} r{resolved_before}",
        after_label=f"{after_doc.family.name} r{resolved_after}",
        before_revision=resolved_before,
        after_revision=resolved_after,
        location=location,
        words=words,
        preview_text=after_doc.family.preview or before_doc.family.preview,
        engine=engine,
        html_report=html_report,
        html_dir=html_dir,
        html_url_prefix=html_url_prefix,
        include_languages=include_languages,
        include_preview_fonts=include_preview_fonts,
    )
    result["project_id"] = project_id
    result["format"] = chosen_fmt
    result["before_revision"] = resolved_before
    result["after_revision"] = resolved_after
    result["available_revisions"] = revs[:24]
    result["critique_delta"] = _critique_delta(before_doc, after_doc)
    if after_doc.family.masters:
        result["default_location"] = default_location(after_doc.family)
    return result


def compare_font_files(
    before_path: str | Path,
    after_path: str | Path,
    *,
    location: Mapping[str, float] | None = None,
    words: Sequence[str] | None = None,
    engine: DiffEngine = "auto",
    html_report: bool = False,
    include_languages: bool = False,
    include_preview_fonts: bool = False,
) -> dict[str, Any]:
    """Compare two local font binaries (.ttf, .otf, .woff, .woff2)."""
    pa = Path(before_path).expanduser()
    pb = Path(after_path).expanduser()
    if not pa.is_file():
        raise ValueError(f"Before font file not found: {before_path}")
    if not pb.is_file():
        raise ValueError(f"After font file not found: {after_path}")
    html_dir = (
        store.home()
        / "exports"
        / "_diffs"
        / f"{re.sub(r'[^A-Za-z0-9_-]+', '-', pa.stem)}-{re.sub(r'[^A-Za-z0-9_-]+', '-', pb.stem)}"
        if html_report
        else None
    )
    with suppress(OSError):
        if html_dir is not None:
            html_dir.mkdir(parents=True, exist_ok=True)
    return compare_bytes(
        pa.read_bytes(),
        pb.read_bytes(),
        before_label=pa.name,
        after_label=pb.name,
        location=location,
        words=words,
        engine=engine,
        html_report=html_report,
        html_dir=html_dir,
        include_languages=include_languages,
        include_preview_fonts=include_preview_fonts,
    )
