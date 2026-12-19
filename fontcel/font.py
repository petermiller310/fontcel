from __future__ import annotations

import math
import re
import threading
import unicodedata as ud
from collections import Counter
from collections.abc import Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from copy import deepcopy
from functools import lru_cache
from io import BytesIO
from typing import Any, TypedDict

import uharfbuzz as hb
from fontTools.feaLib.builder import addOpenTypeFeaturesFromString
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.cu2quPen import Cu2QuPen
from fontTools.pens.qu2cuPen import Qu2CuPen
from fontTools.pens.recordingPen import RecordingPen
from fontTools.pens.reverseContourPen import ReverseContourPen
from fontTools.pens.t2CharStringPen import T2CharStringPen
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont, newTable
from fontTools.ttLib.tables._c_m_a_p import CmapSubtable
from fontTools.ttLib.tables._g_l_y_f import OVERLAP_COMPOUND, flagOverlapSimple
from fontTools.ttLib.tables.DefaultTable import DefaultTable
from PIL import Image, ImageDraw, ImageFont

from .auto_features import auto_suffix_features
from .drawing import (
    bearings,
    bounds,
    combined_ink_path,
    contours_key,
    draw_wound,
    path_contours,
    resolved,
)
from .marks import gdef_table_fea, mark_features
from .model import Family, Glyph, ProofFeatures, all_unicodes, production_glyph_name
from .opentype import (
    add_color_tables,
    add_legacy_kern_table,
    add_vertical_tables,
    caret_slope,
    cff_private_dict,
    detect_languagesystems,
    encode_web_font,
    extract_languagesystems,
    gasp_table,
    header,
    hhea_table,
    merge_languagesystems,
    os2_table,
    panose,
    resolve_font_timestamp,
    ribbi_names,
    strip_fea_comments,
    unix_to_mac_timestamp,
)
from .spacing import flat_kern_pairs, kern_features


class ShapedGlyph(TypedDict):
    glyph: str | None
    name: str
    cluster: int
    index: int
    x: int
    y: int
    advance: int
    x_offset: int
    y_offset: int


class ShapedWord(TypedDict):
    items: list[ShapedGlyph]
    width: int
    direction: str


ProofRow = tuple[
    ImageFont.FreeTypeFont, list[tuple[float, float, str]], tuple[int, int, int, int]
]


def ps_name(family: Family) -> str:
    if family.face_info.postscript_name:
        return family.face_info.postscript_name
    stem = re.sub("[^A-Za-z0-9-]", "", family.name)[:40] or "Fontcel"
    style = re.sub("[^A-Za-z0-9-]", "", family.face_info.style)[:22] or "Regular"
    return stem + "-" + style


def ligature_text(ligatures: dict[str, str], names: dict[str, str]) -> str:
    if not ligatures:
        return ""
    # Sort longest source sequence first so `f f i` matches before `f i`.
    ordered = sorted(
        ligatures.items(),
        key=lambda item: (-len(item[0].split("/")), item[0]),
    )
    rows = [
        "  sub "
        + " ".join("\\" + names[i] for i in k.split("/"))
        + " by \\"
        + names[v]
        + ";"
        for k, v in ordered
        if v in names and all(part in names for part in k.split("/"))
    ]
    if not rows:
        return ""
    return (
        "feature liga {\n  lookupflag IgnoreMarks;\n" + "\n".join(rows) + "\n} liga;\n"
    )


_BLANK_WHITESPACE_CPS = frozenset(
    {
        0x0020,
        0x00A0,
        0x1680,
        0x2000,
        0x2001,
        0x2002,
        0x2003,
        0x2004,
        0x2005,
        0x2006,
        0x2007,
        0x2008,
        0x2009,
        0x200A,
        0x200B,
        0x200C,
        0x200D,
        0x200E,
        0x200F,
        0x2028,
        0x2029,
        0x202A,
        0x202B,
        0x202C,
        0x202D,
        0x202E,
        0x202F,
        0x205F,
        0x2060,
        0x3000,
        0xFEFF,
    }
)
_BLANK_WHITESPACE_NAMES = frozenset(
    {"space", "nbspace", "uni00A0", "nonbreakingspace", ".notdef"}
)


def is_blank_whitespace_glyph(glyph: Glyph) -> bool:
    """Return True if a glyph is intentionally blank (whitespace/format/.notdef)."""
    if production_glyph_name(glyph) in _BLANK_WHITESPACE_NAMES:
        return True
    codes = all_unicodes(glyph)
    if not codes:
        return False
    return all(
        cp in _BLANK_WHITESPACE_CPS or ud.category(chr(cp)) in ("Zs", "Cf")
        for cp in codes
    )


def is_undrawn_placeholder(glyph: Glyph, flat_glyph: Glyph | None = None) -> bool:
    """Return True for an empty non-whitespace glyph. Components count as drawn."""
    drawing = flat_glyph if flat_glyph is not None else glyph
    return not (
        drawing.contours
        or glyph.components
        or glyph.color_layers
        or is_blank_whitespace_glyph(glyph)
    )


def _referenced_glyph_ids_and_names(family: Family) -> tuple[set[str], set[str]]:
    """Collect glyph IDs and production names referenced by layout/components/color."""
    ids: set[str] = set()
    for g in family.glyphs:
        for c in g.components:
            ids.add(c.source)
        for cl in g.color_layers:
            ids.add(cl.glyph)
    for k, v in family.ligatures.items():
        ids.add(v)
        for part in k.split("/"):
            ids.add(part)
    for grp in family.kern_groups:
        ids.update(grp.members)
    for k in family.kerning:
        for part in k.split("/"):
            if not part.startswith("@"):
                ids.add(part)
    for rule in family.variation_rules:
        ids.update(rule.substitutions.keys())
        ids.update(rule.substitutions.values())
    for m in family.masters:
        for gid, d in m.drawings.items():
            if d.contours or d.components:
                ids.add(gid)
            for c in d.components:
                ids.add(c.source)
    fea_tokens: set[str] = set()
    if family.features_fea.strip():
        fea_tokens = set(
            re.findall(
                r"[A-Za-z_][A-Za-z0-9_.-]*", strip_fea_comments(family.features_fea)
            )
        )
    return ids, fea_tokens


def exportable_glyphs(
    family: Family, flat_all: Mapping[str, Glyph] | None = None
) -> list[Glyph]:
    """Keep referenced placeholders, scanning layout only when needed."""
    glyphs = [g for g in family.glyphs if g.export]
    flat = resolved(family) if flat_all is None else flat_all
    placeholders = [g for g in glyphs if is_undrawn_placeholder(g, flat.get(g.id))]
    if not placeholders:
        return glyphs
    ref_ids, fea_tokens = _referenced_glyph_ids_and_names(family)
    omit = {
        g.id
        for g in placeholders
        if g.id not in ref_ids and production_glyph_name(g) not in fea_tokens
    }
    return [g for g in glyphs if g.id not in omit]


def _export_glyph_names(
    family: Family, exported: Sequence[Glyph] | None = None
) -> dict[str, str]:
    """Map exported glyph IDs to unique production glyph names."""
    used: set[str] = {".notdef"}
    names: dict[str, str] = {}
    glyphs_to_name = (
        exported if exported is not None else [g for g in family.glyphs if g.export]
    )
    for g in glyphs_to_name:
        if not g.export:
            continue
        candidate = production_glyph_name(g)
        if candidate == ".notdef":
            names[g.id] = ".notdef"
            continue
        final = candidate
        idx = 2
        while final in used:
            final = f"{candidate[:55]}.{idx}"
            idx += 1
        used.add(final)
        names[g.id] = final
    return names


def _has_feature_block(fea: str, tag: str) -> bool:
    return bool(
        re.search(rf"\bfeature\s+{re.escape(tag)}\s*\{{", strip_fea_comments(fea))
    )


def _has_table_block(fea: str, tag: str) -> bool:
    return bool(
        re.search(rf"\btable\s+{re.escape(tag)}\s*\{{", strip_fea_comments(fea))
    )


def _compose_fea(
    family: Family,
    names: dict[str, str],
    exported_glyphs: Sequence[Glyph],
    shared_rows: dict[str, str] | None = None,
) -> str:
    raw_user = family.features_fea.strip()
    user_langs, user_body = extract_languagesystems(raw_user)
    detected_langs = detect_languagesystems(family)
    merged_langs = merge_languagesystems(detected_langs, user_langs)

    parts: list[str] = []
    if not _has_table_block(user_body, "GDEF"):
        lig_targets = {v for v in family.ligatures.values() if v in names}
        if gdef := gdef_table_fea(exported_glyphs, names, lig_targets):
            parts.append(gdef)
    skip_mark_feats = {
        tag
        for tag in ("ccmp", "curs", "mark", "mkmk")
        if _has_feature_block(user_body, tag)
    }
    if marks := mark_features(exported_glyphs, names, skip_features=skip_mark_feats):
        parts.append(marks)
    if (
        family.ligatures
        and not _has_feature_block(user_body, "liga")
        and (liga := ligature_text(family.ligatures, names))
    ):
        parts.append(liga)
    if (
        family.kerning
        and not _has_feature_block(user_body, "kern")
        and (kern := kern_features(family, names, shared_rows=shared_rows))
    ):
        parts.append(kern)
    user_defined_feats = set(
        re.findall(r"\bfeature\s+([A-Za-z0-9]{4})\s*\{", strip_fea_comments(user_body))
    )
    if suffix_fea := auto_suffix_features(
        names,
        skip_features=user_defined_feats | {"liga", "kern", "mark", "mkmk", "ccmp"},
    ):
        parts.append(suffix_fea)
    if user_body:
        parts.append(user_body)
    if not parts:
        return ""
    lang_lines = [f"languagesystem {script} {lang};" for script, lang in merged_langs]
    header_block = "\n".join(lang_lines) + ("\n" if lang_lines else "")
    return header_block + "\n".join(parts) + "\n"


def validate_fea(family: Family) -> None:
    """Compile the family's composed AFDKO FEA against its glyph order; raise ValueError on errors."""
    if not family.features_fea.strip():
        return
    exported = exportable_glyphs(family)
    names = _export_glyph_names(family, exported)
    fea_text = _compose_fea(family, names, exported)
    if not fea_text.strip():
        return
    order = list(dict.fromkeys([".notdef", *names.values(), "space"]))
    builder = FontBuilder(family.units_per_em, isTTF=True)
    builder.setupGlyphOrder(order)
    try:
        addOpenTypeFeaturesFromString(builder.font, fea_text)
    except Exception as exc:
        msg = str(exc).strip()
        # Translate composed-FEA line numbers back toward user features_fea when possible.
        _, user_body = extract_languagesystems(family.features_fea.strip())
        if user_body and user_body in fea_text:
            prefix = fea_text[: fea_text.index(user_body)]
            prefix_lines = prefix.count("\n")
            m = re.search(r"<features>:(\d+):(\d+):", msg)
            if m and int(m.group(1)) > prefix_lines:
                user_line = int(m.group(1)) - prefix_lines
                msg = re.sub(
                    r"<features>:\d+:\d+:",
                    f"features_fea line {user_line}, col {m.group(2)}:",
                    msg,
                    count=1,
                )
        raise ValueError(f"Invalid OpenType FEA: {msg}") from None


def compiled_feature_tags(sfnt_bytes: bytes) -> list[str]:
    """Return sorted unique OpenType feature tags compiled into GSUB and GPOS."""
    tags: set[str] = set()
    try:
        with TTFont(BytesIO(sfnt_bytes), lazy=True) as tt:
            for table_tag in ("GSUB", "GPOS"):
                if table_tag not in tt:
                    continue
                fl = getattr(tt[table_tag].table, "FeatureList", None)
                if fl and fl.FeatureRecord:
                    tags.update(rec.FeatureTag for rec in fl.FeatureRecord)
    except Exception:
        return []
    return sorted(tags)


_RECORDED_CONTOUR_CACHE: dict[tuple[tuple[Any, ...], bool], tuple[list[Any], bool]] = {}
_RECORDED_CONTOUR_MAX = 4096


def _record_glyph_contours(
    glyph: Glyph, *, do_remove_overlap: bool
) -> tuple[RecordingPen, bool]:
    """Record contours onto a RecordingPen; returns (pen, has_quadratic)."""
    closed = [c for c in glyph.contours if not c.open]
    if not closed:
        return RecordingPen(), False
    key = (contours_key(closed), do_remove_overlap)
    cached = _RECORDED_CONTOUR_CACHE.get(key)
    if cached is not None:
        pen = RecordingPen()
        pen.value = list(cached[0])
        return pen, cached[1]
    has_quad = any(c.curve_type == "quadratic" for c in closed)
    pen = RecordingPen()
    if do_remove_overlap and len(closed) > 1 and not has_quad:
        cleaned = path_contours(combined_ink_path(closed), fast_ids=True)
        for c in cleaned:
            draw_wound(c, pen)
        has_quad = False
    else:
        for c in closed:
            draw_wound(c, pen)
    if len(_RECORDED_CONTOUR_CACHE) >= _RECORDED_CONTOUR_MAX:
        _RECORDED_CONTOUR_CACHE.clear()
    _RECORDED_CONTOUR_CACHE[key] = (list(pen.value), has_quad)
    return pen, has_quad


def _can_emit_ttf_composite(glyph: Glyph, names: Mapping[str, str]) -> bool:
    return bool(
        not glyph.contours
        and glyph.components
        and all(comp.source in names for comp in glyph.components)
    )


def _mark_tt_overlap_flags(tt_glyph: Any) -> None:
    if tt_glyph.isComposite():
        for comp in tt_glyph.components:
            comp.flags |= OVERLAP_COMPOUND
    elif getattr(tt_glyph, "flags", None):
        tt_glyph.flags[0] |= flagOverlapSimple


def font_bytes(
    family: Family,
    format: str = "otf",
    *,
    remove_overlap: bool | None = None,
    preserve_composites: bool = True,
    preconverted_tt_glyphs: Mapping[str, Any] | None = None,
    _flat: dict[str, Glyph] | None = None,
    timestamp: int | None = None,
) -> bytes:
    if format in ("woff", "woff2"):
        sfnt = font_bytes(
            family,
            "ttf",
            remove_overlap=remove_overlap,
            preserve_composites=preserve_composites,
            preconverted_tt_glyphs=preconverted_tt_glyphs,
            timestamp=timestamp,
        )
        return encode_web_font(sfnt, format)
    if format not in ("otf", "ttf"):
        raise ValueError(f"Unsupported static font format: {format!r}.")

    is_ttf = format == "ttf"
    info = family.face_info
    upm = family.units_per_em
    do_remove_overlap = (
        info.remove_overlap_on_export if remove_overlap is None else remove_overlap
    )
    flat_all = resolved(family) if _flat is None else _flat
    exported = exportable_glyphs(family, flat_all)
    names = _export_glyph_names(family, exported)
    chars: dict[int, str] = {}
    for g in exported:
        if is_undrawn_placeholder(g, flat_all[g.id]):
            continue
        gname = names[g.id]
        for cp in all_unicodes(g):
            chars[cp] = gname
    if 32 not in chars:
        chars[32] = "space"
    if 160 not in chars:
        chars[160] = chars[32]
    order = list(dict.fromkeys([".notdef", *names.values(), *chars.values()]))
    builder = FontBuilder(upm, isTTF=is_ttf)
    builder.font.recalcTimestamp = False
    builder.setupGlyphOrder(order)
    builder.setupCharacterMap(chars)

    advances = [round(g.advance) for g in exported if g.advance > 0]
    default_width = round(
        Counter(advances).most_common(1)[0][0]
        if info.is_monospace and advances
        else round(upm * 0.6)
        if info.is_monospace
        else round(upm * 0.3)
    )
    widths: dict[str, tuple[int, int]] = dict.fromkeys(order, (default_width, 0))
    outlines: dict[str, tuple[RecordingPen, bool]] = {
        name: (RecordingPen(), False) for name in order
    }

    max_ink_y = float(family.vertical.ascender)
    min_ink_y = float(family.vertical.descender)

    bounds_map: dict[str, tuple[float, float, float, float]] = {}
    composite_glyphs: dict[str, Glyph] = {}

    # Draw standard .notdef rectangle if the family does not supply its own .notdef
    if ".notdef" not in set(names.values()):
        nd_pen = outlines[".notdef"][0]
        box_w = min(
            round(upm * 0.23),
            max(round(upm * 0.12), default_width - round(upm * 0.07)),
        )
        box_l = max(round(upm * 0.02), (default_width - box_w) // 2)
        box_r = box_l + box_w
        nd_h = min(family.vertical.ascender, max(200, family.vertical.cap_height))
        nd_t = max(10, round(nd_h * 0.06))
        for rect in [
            [(box_l, 0), (box_r, 0), (box_r, nd_h), (box_l, nd_h)],
            [
                (box_l + nd_t, nd_t),
                (box_l + nd_t, nd_h - nd_t),
                (box_r - nd_t, nd_h - nd_t),
                (box_r - nd_t, nd_t),
            ],
        ]:
            nd_pen.moveTo(rect[0])
            for pt in rect[1:]:
                nd_pen.lineTo(pt)
            nd_pen.closePath()
        widths[".notdef"] = (default_width, box_l)
        bounds_map[".notdef"] = (float(box_l), 0.0, float(box_r), float(nd_h))
        max_ink_y = max(max_ink_y, float(nd_h))

    for g in exported:
        gname = names[g.id]
        flat_g = flat_all[g.id]
        if flat_g.contours:
            box = bounds(flat_g)
            bounds_map[gname] = box
            min_ink_y = min(min_ink_y, box[1])
            max_ink_y = max(max_ink_y, box[3])
            lsb = bearings(flat_g, box)[0]
        else:
            lsb = 0
        widths[gname] = (round(g.advance), lsb)
        if is_ttf and preserve_composites and _can_emit_ttf_composite(g, names):
            composite_glyphs[gname] = g
        else:
            outlines[gname] = _record_glyph_contours(
                flat_g, do_remove_overlap=do_remove_overlap
            )

    ps = ps_name(family)
    ribbi = ribbi_names(family.name, info)

    if is_ttf:
        tt_glyphs: dict[str, Any] = {}
        # Build simple glyphs first
        for gname in order:
            if preconverted_tt_glyphs is not None and gname in preconverted_tt_glyphs:
                tt_g = deepcopy(preconverted_tt_glyphs[gname])
                if not do_remove_overlap:
                    _mark_tt_overlap_flags(tt_g)
                tt_glyphs[gname] = tt_g
                continue
            if gname in composite_glyphs:
                continue
            shape, has_quad = outlines[gname]
            pen = TTGlyphPen(None)
            if has_quad:
                shape.replay(ReverseContourPen(pen))
            else:
                shape.replay(Cu2QuPen(pen, max_err=0.5, reverse_direction=True))
            tt_g = pen.glyph()
            if not do_remove_overlap:
                _mark_tt_overlap_flags(tt_g)
            tt_glyphs[gname] = tt_g
        # Build composite glyphs referencing already-created simple/composite glyphs
        for gname, g in composite_glyphs.items():
            if preconverted_tt_glyphs is not None and gname in preconverted_tt_glyphs:
                tt_g = deepcopy(preconverted_tt_glyphs[gname])
                if not do_remove_overlap:
                    _mark_tt_overlap_flags(tt_g)
                tt_glyphs[gname] = tt_g
                continue
            pen = TTGlyphPen(tt_glyphs)
            for comp in g.components:
                pen.addComponent(
                    names[comp.source],
                    (
                        comp.xx,
                        comp.xy,
                        comp.yx,
                        comp.yy,
                        round(comp.x),
                        round(comp.y),
                    ),
                )
            tt_g = pen.glyph()
            if not do_remove_overlap:
                _mark_tt_overlap_flags(tt_g)
            tt_glyphs[gname] = tt_g
        builder.setupGlyf(tt_glyphs)
        # TrueType spec (head.flags bit 1): hmtx LSB must equal glyf xMin so
        # rasterizers do not shift curved outlines whose quadratic control points
        # extend past the original cubic extrema.
        glyf_tbl: Any = builder.font["glyf"]
        for gname in order:
            tt_g = glyf_tbl[gname]
            tt_g.recalcBounds(glyf_tbl)
            if tt_g.numberOfContours != 0:
                widths[gname] = (widths[gname][0], int(tt_g.xMin))
                bounds_map[gname] = (
                    float(tt_g.xMin),
                    float(tt_g.yMin),
                    float(tt_g.xMax),
                    float(tt_g.yMax),
                )
    else:
        strings: dict[str, Any] = {}
        for gname in order:
            shape, has_quad = outlines[gname]
            pen = T2CharStringPen(widths[gname][0], None)
            if has_quad:
                shape.replay(Qu2CuPen(pen, max_err=0.5, reverse_direction=False))
            else:
                shape.replay(pen)
            strings[gname] = pen.getCharString()
        cff_family = family.name.encode("ascii", "ignore").decode().strip() or "Fontcel"
        cff_style = info.style.encode("ascii", "ignore").decode().strip() or "Regular"
        builder.setupCFF(
            ps,
            {
                "FullName": cff_family + " " + cff_style,
                "FamilyName": cff_family,
                "Weight": cff_style,
                "version": info.version,
                "ItalicAngle": info.italic_angle,
                "isFixedPitch": info.is_monospace,
                "UnderlinePosition": (
                    info.underline_position
                    if info.underline_position is not None
                    else -round(upm * 0.1)
                ),
                "UnderlineThickness": (
                    info.underline_thickness
                    if info.underline_thickness is not None
                    else max(1, round(upm * 0.05))
                ),
            },
            strings,
            cff_private_dict(family),
        )

    builder.setupHorizontalMetrics(widths)

    # Unified cross-platform vertical metrics (Google Fonts / Adobe / MS best practice)
    typo_asc = (
        info.typo_ascender
        if info.typo_ascender is not None
        else family.vertical.ascender
    )
    typo_desc = (
        info.typo_descender
        if info.typo_descender is not None
        else family.vertical.descender
    )
    typo_gap = info.typo_line_gap if info.typo_line_gap is not None else info.line_gap
    hhea_asc = info.hhea_ascender if info.hhea_ascender is not None else typo_asc
    hhea_desc = info.hhea_descender if info.hhea_descender is not None else typo_desc
    hhea_gap = info.hhea_line_gap if info.hhea_line_gap is not None else typo_gap
    win_ascent = (
        info.win_ascent
        if info.win_ascent is not None
        else max(typo_asc, math.ceil(max_ink_y))
    )
    win_descent = (
        info.win_descent
        if info.win_descent is not None
        else max(-typo_desc, math.ceil(-min_ink_y))
    )

    builder.setupHorizontalHeader(
        ascent=hhea_asc,
        descent=hhea_desc,
        lineGap=hhea_gap,
    )
    rise, run = caret_slope(info.italic_angle, upm)
    hh = hhea_table(builder.font)
    hh.caretSlopeRise = rise
    hh.caretSlopeRun = run
    hh.caretOffset = 0

    vendor = (info.vendor_id or "FNCL").ljust(4)[:4]
    names_table: dict[str, Any] = {
        "familyName": ribbi.family_name,
        "styleName": ribbi.style_name,
        "fullName": ribbi.full_name,
        "psName": ps,
        "version": "Version " + info.version,
        "uniqueFontIdentifier": f"{info.version};{vendor.strip() or 'FNCL'};{ps}",
    }
    if ribbi.typographic_family:
        names_table["typographicFamily"] = ribbi.typographic_family
    if ribbi.typographic_subfamily:
        names_table["typographicSubfamily"] = ribbi.typographic_subfamily
    if info.wws_family:
        names_table["wwsFamilyName"] = info.wws_family
    if info.wws_style:
        names_table["wwsSubfamilyName"] = info.wws_style
    for field_name, value in {
        "designer": info.designer,
        "manufacturer": info.manufacturer,
        "copyright": info.copyright,
        "licenseDescription": info.license_text,
        "trademark": info.trademark,
        "designerURL": info.designer_url,
        "vendorURL": info.manufacturer_url,
        "licenseInfoURL": info.license_url,
        "description": info.description,
        "sampleText": info.sample_text,
    }.items():
        if value:
            names_table[field_name] = value
    builder.setupNameTable(names_table, mac=False)
    for loc_name in info.localized_names:
        builder.font["name"].setName(
            loc_name.string, loc_name.name_id, 3, 1, loc_name.language_id
        )

    head_tbl = header(builder.font)
    head_tbl.macStyle = int(ribbi.is_bold) | (int(ribbi.is_italic) << 1)
    head_tbl.fontRevision = float(info.version)
    head_tbl.flags |= (1 << 0) | (1 << 1) | (1 << 3)
    mac_ts = unix_to_mac_timestamp(resolve_font_timestamp(timestamp))
    head_tbl.created = mac_ts
    head_tbl.modified = mac_ts

    use_typo = (1 << 7) if info.use_typo_metrics else 0
    wws_bit = (1 << 8) if (info.wws_family or info.wws_style) else 0
    oblique_bit = (1 << 9) if ribbi.is_oblique else 0
    fs_selection = (
        int(ribbi.is_italic)
        | (int(ribbi.is_bold) << 5)
        | (int(ribbi.is_regular) << 6)
        | use_typo
        | wws_bit
        | oblique_bit
    )

    nonzero_adv = [w for name, (w, _) in widths.items() if name != ".notdef" and w > 0]
    avg_width = (
        widths[chars[32]][0]
        if info.is_monospace and 32 in chars
        else round(sum(nonzero_adv) / len(nonzero_adv))
        if nonzero_adv
        else round(upm * 0.5)
    )
    strike_size = (
        info.strikeout_size
        if info.strikeout_size is not None
        else max(1, round(upm * 0.05))
    )
    strike_pos = (
        info.strikeout_position
        if info.strikeout_position is not None
        else round(family.vertical.x_height * 0.52)
    )
    sub_size = round(upm * 0.65)
    builder.setupOS2(
        version=4,
        achVendID=vendor,
        fsType=info.fs_type,
        usWeightClass=info.weight_class,
        usWidthClass=info.width_class,
        xAvgCharWidth=avg_width,
        fsSelection=fs_selection,
        sTypoAscender=typo_asc,
        sTypoDescender=typo_desc,
        sTypoLineGap=typo_gap,
        usWinAscent=win_ascent,
        usWinDescent=win_descent,
        sxHeight=family.vertical.x_height,
        sCapHeight=family.vertical.cap_height,
        ySubscriptXSize=(
            info.subscript_x_size if info.subscript_x_size is not None else sub_size
        ),
        ySubscriptYSize=(
            info.subscript_y_size if info.subscript_y_size is not None else sub_size
        ),
        ySubscriptXOffset=(
            info.subscript_x_offset if info.subscript_x_offset is not None else 0
        ),
        ySubscriptYOffset=(
            info.subscript_y_offset
            if info.subscript_y_offset is not None
            else round(upm * 0.075)
        ),
        ySuperscriptXSize=(
            info.superscript_x_size if info.superscript_x_size is not None else sub_size
        ),
        ySuperscriptYSize=(
            info.superscript_y_size if info.superscript_y_size is not None else sub_size
        ),
        ySuperscriptXOffset=(
            info.superscript_x_offset if info.superscript_x_offset is not None else 0
        ),
        ySuperscriptYOffset=(
            info.superscript_y_offset
            if info.superscript_y_offset is not None
            else round(upm * 0.35)
        ),
        yStrikeoutSize=strike_size,
        yStrikeoutPosition=strike_pos,
    )
    os2 = os2_table(builder.font)
    os2.recalcUnicodeRanges(builder.font)
    os2.recalcCodePageRanges(builder.font)
    os2_panose = panose(builder.font)
    if info.panose:
        (
            os2_panose.bFamilyType,
            os2_panose.bSerifStyle,
            os2_panose.bWeight,
            os2_panose.bProportion,
            os2_panose.bContrast,
            os2_panose.bStrokeVariation,
            os2_panose.bArmStyle,
            os2_panose.bLetterForm,
            os2_panose.bMidline,
            os2_panose.bXHeight,
        ) = info.panose
    else:
        os2_panose.bFamilyType = 2
        if info.is_monospace:
            os2_panose.bProportion = 9

    underline_pos = (
        info.underline_position
        if info.underline_position is not None
        else -round(upm * 0.1)
    )
    underline_thick = (
        info.underline_thickness
        if info.underline_thickness is not None
        else max(1, round(upm * 0.05))
    )
    builder.setupPost(
        italicAngle=info.italic_angle,
        underlinePosition=underline_pos,
        underlineThickness=underline_thick,
        isFixedPitch=1 if info.is_monospace else 0,
    )
    if is_ttf:
        gasp = newTable("gasp")
        gasp_view = gasp_table(gasp)
        gasp_view.version = 1
        gasp_view.gaspRange = {0xFFFF: 0x000A}
        builder.font["gasp"] = gasp

    shared_rows: dict[str, str] | None = (
        {} if len(family.kerning) >= 16384 and not family.features_fea else None
    )
    if fea_text := _compose_fea(family, names, exported, shared_rows):
        _apply_cached_fea_tables(
            builder.font, tuple(order), fea_text, shared_rows or {}
        )

    if info.emit_legacy_kern and family.kerning:
        add_legacy_kern_table(builder.font, flat_kern_pairs(family, names))

    add_color_tables(builder.font, family, names)
    add_vertical_tables(builder.font, family, names, bounds_map)

    if not is_ttf:
        _populate_cff_bounds_and_hhea(builder.font, bounds_map, widths)
        builder.font.recalcBBoxes = False

    stream = BytesIO()
    builder.save(stream)
    return stream.getvalue()


_FEA_TABLE_CACHE: dict[
    tuple[tuple[str, ...], str, tuple[tuple[str, str], ...]],
    tuple[dict[str, bytes], int],
] = {}
_FEA_TABLE_CACHE_MAX = 16


def _restore_kern_rows(tt_font: TTFont, shared_rows: dict[str, str]) -> None:
    """Share identical PairSets in the generated LTR lookup, in glyph ID order."""
    gpos: Any = tt_font["GPOS"].table
    kern = next(
        f.Feature for f in gpos.FeatureList.FeatureRecord if f.FeatureTag == "kern"
    )
    lookup = gpos.LookupList.Lookup[kern.LookupListIndex[0]]
    for sub in lookup.SubTable:
        pairs = dict(zip(sub.Coverage.glyphs, sub.PairSet, strict=True))
        pairs.update(
            (alias, pairs[original])
            for alias, original in shared_rows.items()
            if original in pairs
        )
        sub.Coverage.glyphs = sorted(pairs, key=tt_font.getGlyphID)
        sub.PairSet = [pairs[g] for g in sub.Coverage.glyphs]
        sub.PairSetCount = len(pairs)


def _apply_cached_fea_tables(
    tt_font: TTFont,
    order_key: tuple[str, ...],
    fea_text: str,
    shared_rows: dict[str, str],
) -> None:
    key = (order_key, fea_text, tuple(shared_rows.items()))
    cached = _FEA_TABLE_CACHE.get(key)
    if cached is None:
        addOpenTypeFeaturesFromString(tt_font, fea_text)
        if shared_rows:
            _restore_kern_rows(tt_font, shared_rows)
        tables = {
            tag: tt_font[tag].compile(tt_font)
            for tag in ("GDEF", "GPOS", "GSUB")
            if tag in tt_font
        }
        max_ctx = (
            int(getattr(os2_table(tt_font), "usMaxContext", 0))
            if "OS/2" in tt_font
            else 0
        )
        if len(_FEA_TABLE_CACHE) >= _FEA_TABLE_CACHE_MAX:
            _FEA_TABLE_CACHE.pop(next(iter(_FEA_TABLE_CACHE)))
        _FEA_TABLE_CACHE[key] = (tables, max_ctx)
    else:
        tables, max_ctx = cached
        if "OS/2" in tt_font:
            os2 = os2_table(tt_font)
            os2.usMaxContext = max(getattr(os2, "usMaxContext", 0), max_ctx)
    # Saving a live layout table compiles it again, including every pair.
    for tag, raw in tables.items():
        tbl = DefaultTable(tag)
        tbl.data = raw
        tt_font[tag] = tbl


def _populate_cff_bounds_and_hhea(
    tt_font: TTFont,
    bounds_map: Mapping[str, tuple[float, float, float, float]],
    widths: Mapping[str, tuple[int, int]],
) -> None:
    """Populate exact CFF FontBBox, head bbox, and hhea extents from known bounds."""
    hh = hhea_table(tt_font)
    hh.advanceWidthMax = max((adv for adv, _ in widths.values()), default=0)
    if bounds_map:
        min_x = math.floor(min(b[0] for b in bounds_map.values()))
        min_y = math.floor(min(b[1] for b in bounds_map.values()))
        max_x = math.ceil(max(b[2] for b in bounds_map.values()))
        max_y = math.ceil(max(b[3] for b in bounds_map.values()))
        bbox = [min_x, min_y, max_x, max_y]
        min_lsb = float("inf")
        min_rsb = float("inf")
        max_ext = -float("inf")
        for gname, box in bounds_map.items():
            adv, lsb = widths[gname]
            bw = int(math.ceil(box[2]) - math.floor(box[0]))
            min_lsb = min(min_lsb, lsb)
            min_rsb = min(min_rsb, adv - lsb - bw)
            max_ext = max(max_ext, lsb + bw)
        hh.minLeftSideBearing = int(min_lsb)
        hh.minRightSideBearing = int(min_rsb)
        hh.xMaxExtent = int(max_ext)
    else:
        bbox = [0, 0, 0, 0]
        hh.minLeftSideBearing = 0
        hh.minRightSideBearing = 0
        hh.xMaxExtent = 0
    if "CFF " in tt_font:
        cff_tbl: Any = tt_font["CFF "]
        cff_tbl.cff.topDictIndex[0].FontBBox = bbox
    head_tbl = header(tt_font)
    head_tbl.xMin, head_tbl.yMin, head_tbl.xMax, head_tbl.yMax = bbox


class ShapingFont:
    def __init__(self, family: Family, data: bytes) -> None:
        self.data = data
        self.upm = family.units_per_em
        self.face = hb.Face(data)
        with TTFont(BytesIO(data)) as font:
            self.names = font.getGlyphOrder()
        export_names = _export_glyph_names(family)
        self.ids = {gname: gid for gid, gname in export_names.items()}
        self.features = family.proof_features

    def shape(
        self,
        text: str,
        features: ProofFeatures | None = None,
        *,
        variations: Mapping[str, float] | None = None,
        direction: str | None = None,
        language: str | None = None,
    ) -> ShapedWord:
        feat = features or self.features
        buffer = hb.Buffer()
        buffer.add_str(text)
        buffer.guess_segment_properties()
        chosen_dir = direction or feat.direction
        if chosen_dir in ("ltr", "rtl", "ttb"):
            buffer.direction = chosen_dir
        chosen_lang = language or feat.language
        if chosen_lang:
            buffer.language = chosen_lang
        hb_font = hb.Font(self.face)
        if variations:
            hb_font.set_variations(dict(variations))
        hb.shape(hb_font, buffer, feat.to_harfbuzz())
        items: list[ShapedGlyph] = []
        x, y = 0, 0
        for info, pos in zip(
            buffer.glyph_infos or (), buffer.glyph_positions or (), strict=True
        ):
            name = self.names[info.codepoint]
            items.append(
                {
                    "glyph": self.ids.get(name),
                    "name": name,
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
        return {"items": items, "width": x, "direction": str(buffer.direction)}


# Keep enough completed builds for the comparison view. Pending builds must
# never be evicted: the editor and exporters join the same work as previews.
type BuildKey = tuple[str, str, int]
_FONT_BYTES_CACHE: dict[BuildKey, bytes] = {}
_FONT_BUILDS: dict[BuildKey, Future[bytes]] = {}
_FONT_BUILD_FAILURES: dict[BuildKey, str] = {}
_FONT_BUILDS_LOCK = threading.Lock()
_PREVIEW_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="fontcel-preview")
_SHAPING_CACHE: dict[str, ShapingFont] = {}


def get_cached_font_bytes(
    document: str,
    format: str = "otf",
    *,
    timestamp: int | None = None,
) -> bytes | None:
    """Return cached font bytes if already built, without triggering compilation."""
    key = (document, format, resolve_font_timestamp(timestamp))
    with _FONT_BUILDS_LOCK:
        return _FONT_BYTES_CACHE.get(key)


def font_build(
    document: str,
    family: Family,
    format: str = "otf",
    *,
    timestamp: int | None = None,
    background: bool = False,
    flat: dict[str, Glyph] | None = None,
) -> Future[bytes]:
    """Share a single compile per document, format and reproducible timestamp."""
    stamp = resolve_font_timestamp(timestamp)
    key = (document, format, stamp)
    future: Future[bytes] = Future()
    with _FONT_BUILDS_LOCK:
        if (data := _FONT_BYTES_CACHE.pop(key, None)) is not None:
            _FONT_BYTES_CACHE[key] = data
            future.set_result(data)
            return future
        if (pending := _FONT_BUILDS.get(key)) is not None:
            return pending
        if background and (failure := _FONT_BUILD_FAILURES.get(key)):
            future.set_exception(ValueError(failure))
            return future
        _FONT_BUILDS[key] = future

    def run() -> None:
        try:
            if format in ("woff", "woff2") and not background:
                ttf = cached_font_bytes_for(document, family, "ttf", timestamp=stamp)
                data = encode_web_font(ttf, format)
            else:
                data = font_bytes(family, format, timestamp=stamp, _flat=flat)
        except Exception as exc:
            with _FONT_BUILDS_LOCK:
                del _FONT_BUILDS[key]
                # Cache messages only. Tracebacks retain the entire compiler graph.
                if len(_FONT_BUILD_FAILURES) >= 12:
                    _FONT_BUILD_FAILURES.pop(next(iter(_FONT_BUILD_FAILURES)))
                _FONT_BUILD_FAILURES[key] = str(exc).strip() or type(exc).__name__
            future.set_exception(exc)
            return
        with _FONT_BUILDS_LOCK:
            del _FONT_BUILDS[key]
            _FONT_BUILD_FAILURES.pop(key, None)
            if len(_FONT_BYTES_CACHE) >= 12:
                _FONT_BYTES_CACHE.pop(next(iter(_FONT_BYTES_CACHE)))
            _FONT_BYTES_CACHE[key] = data
        future.set_result(data)

    if background:
        _PREVIEW_POOL.submit(run)
    else:
        run()
    return future


def cached_font_bytes_for(
    document: str,
    family: Family,
    format: str = "otf",
    *,
    timestamp: int | None = None,
    flat: dict[str, Glyph] | None = None,
) -> bytes:
    return font_build(document, family, format, timestamp=timestamp, flat=flat).result()


def font_bytes_within(
    document: str,
    family: Family,
    wait_seconds: float,
    format: str = "otf",
    *,
    timestamp: int | None = None,
) -> bytes | None:
    """Return None only while the shared preview build is still pending."""
    future = font_build(document, family, format, timestamp=timestamp, background=True)
    try:
        return future.result(timeout=max(0.0, wait_seconds))
    except TimeoutError:
        if future.done():
            return future.result()
        return None


def saved_shaping_font_for(document: str, family: Family) -> ShapingFont:
    shaper = _SHAPING_CACHE.get(document)
    if shaper is None:
        shaper = ShapingFont(family, cached_font_bytes_for(document, family, "otf"))
        if len(_SHAPING_CACHE) >= 4:
            _SHAPING_CACHE.pop(next(iter(_SHAPING_CACHE)))
        _SHAPING_CACHE[document] = shaper
    return shaper


def shape(
    family: Family,
    text: str,
    data: bytes | None = None,
    *,
    variations: Mapping[str, float] | None = None,
) -> ShapedWord:
    return ShapingFont(family, data or font_bytes(family)).shape(
        text, variations=variations
    )


@lru_cache(maxsize=16)
def _pua_font_bytes(data: bytes) -> bytes:
    with TTFont(
        BytesIO(data), lazy=True, recalcBBoxes=False, recalcTimestamp=False
    ) as tt:
        order = tt.getGlyphOrder()
        tt.tables.pop("CFF ", None)
        tt.tables.pop("CFF2", None)
        table = CmapSubtable.newSubtable(12)
        table.platformID, table.platEncID, table.language = 3, 10, 0
        table.cmap = {0xF0000 + i: name for i, name in enumerate(order)}
        tt["cmap"].tables = [table]
        out = BytesIO()
        tt.save(out)
        return out.getvalue()


def raster_font(data: bytes, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(BytesIO(_pua_font_bytes(data)), size)


def proof_row(data: bytes, run: ShapedWord, size: int, upm: int = 1000) -> ProofRow:
    font = raster_font(data, size)
    scale = size / max(1, upm)
    items = [
        (p["x"] * scale, -p["y"] * scale, chr(0xF0000 + p["index"]))
        for p in run["items"]
    ]
    boxes = [(x, y, font.getbbox(c, anchor="ls")) for x, y, c in items]
    lo = math.floor(min([0] + [x + b[0] for x, y, b in boxes]))
    hi = math.ceil(max([0, run["width"] * scale] + [x + b[2] for x, y, b in boxes]))
    top = math.floor(min([-80] + [y + b[1] for x, y, b in boxes]))
    bottom = math.ceil(max([20] + [y + b[3] for x, y, b in boxes]))
    return font, items, (lo, top, hi, bottom)


def render_rows(rows: Sequence[ProofRow], captions: Sequence[str] = ()) -> bytes:
    left = min(box[0] for _, _, box in rows)
    top = min(box[1] for _, _, box in rows)
    right = max(box[2] for _, _, box in rows)
    bottom = max(box[3] for _, _, box in rows)
    header_h = 20 if captions else 0
    height = bottom - top + 24 + header_h
    image = Image.new("RGB", (right - left + 24, height * len(rows)), "#f5f4e9")
    painter = ImageDraw.Draw(image)
    for i, (font, items, _) in enumerate(rows):
        if captions:
            painter.text((12, i * height + 6), captions[i], fill="#555d57")
        baseline = i * height + header_h + 12 - top
        for x, y, char in items:
            painter.text(
                (12 - left + x, baseline + y),
                char,
                font=font,
                fill="#242922",
                anchor="ls",
            )
    image.thumbnail((1800, 600 * len(rows)))
    out = BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


def proof_size(width: float, upm: int = 1000) -> int:
    return min(96, max(8, round(1600.0 * upm / max(1, abs(width)))))
