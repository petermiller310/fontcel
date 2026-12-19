"""Production binary font importer (OTF, TTF, WOFF, WOFF2, TTC, OTC)."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Mapping
from io import BytesIO
from pathlib import Path
from typing import Any

from fontTools.pens.qu2cuPen import Qu2CuPen
from fontTools.pens.recordingPen import DecomposingRecordingPen, RecordingPen
from fontTools.pens.transformPen import TransformPen
from fontTools.ttLib import TTCollection, TTFont, TTLibError
from fontTools.ttLib.tables._k_e_r_n import KernTable_format_0

from fontcel.opentype import decode_web_font, header

from . import ufo
from .drawing import imported_roles
from .model import (
    Axis,
    ColorLayer,
    Component,
    Contour,
    FaceInfo,
    Family,
    Glyph,
    NamedInstance,
    Point,
    VerticalMetrics,
)

LIMIT = 64 * 1024**2

_SUPPORTED_SUFFIXES = frozenset({".ttf", ".otf", ".woff", ".woff2", ".ttc", ".otc"})


def _num(v: float | int) -> int | float:
    return int(v) if isinstance(v, float) and v.is_integer() else round(v, 4)


def font_data(path: str | Path) -> tuple[bytes, str]:
    """Read and validate font binary bytes; returns (sfnt_or_ttc_bytes, container)."""
    p = Path(path).expanduser()
    if p.suffix.lower() not in _SUPPORTED_SUFFIXES or not p.is_file():
        raise ValueError(
            f"No supported font binary (.ttf, .otf, .woff, .woff2, .ttc, .otc) at {path}."
        )
    with p.open("rb") as stream:
        data = stream.read(LIMIT + 1)
    if len(data) > LIMIT:
        raise ValueError("Choose a font of 64 MiB or smaller.")
    magic = data[:4]
    if magic == b"ttcf":
        return data, "ttc"
    if magic == b"wOFF":
        try:
            return decode_web_font(data), "woff"
        except Exception as ex:
            raise ValueError(f"Could not decode WOFF font: {ex}") from ex
    if magic == b"wOF2":
        try:
            return decode_web_font(data), "woff2"
        except Exception as ex:
            raise ValueError(f"Could not decode WOFF2 font: {ex}") from ex
    if magic == b"OTTO":
        return data, "otf"
    if magic in {b"\x00\x01\x00\x00", b"true"}:
        return data, "ttf"
    raise ValueError("Invalid OpenType, TrueType, WOFF/WOFF2, or TTC font file.")


def names(font: TTFont) -> tuple[str, FaceInfo]:
    table: Any = font["name"]

    def record(n: int) -> str:
        return table.getDebugName(n) or ""

    family = table.getBestFamilyName() or "Imported family"
    version = re.search(r"(?<!\d)(\d+)\.(\d+)", record(5))
    ps = record(6)
    os2: Any = font.get("OS/2")
    post: Any = font.get("post")
    hhea: Any = font.get("hhea")
    fs_sel = int(getattr(os2, "fsSelection", 0) or 0)

    panose_obj = getattr(os2, "panose", None)
    panose_list: list[int] | None = None
    if panose_obj is not None:
        vals = [
            int(getattr(panose_obj, attr, 0) or 0)
            for attr in (
                "bFamilyType",
                "bSerifStyle",
                "bWeight",
                "bProportion",
                "bContrast",
                "bStrokeVariation",
                "bArmStyle",
                "bLetterForm",
                "bMidline",
                "bXHeight",
            )
        ]
        if any(vals):
            panose_list = vals

    vendor_raw = str(getattr(os2, "achVendID", "FNCL") or "FNCL").strip() or "FNCL"

    blue_values: list[int] = []
    other_blues: list[int] = []
    std_hw: int | None = None
    std_vw: int | None = None
    stem_snap_h: list[int] = []
    stem_snap_v: list[int] = []
    if "CFF " in font:
        cff_tbl: Any = font["CFF "]
        priv = getattr(cff_tbl.cff.topDictIndex[0], "Private", None)
        if priv is not None:
            blue_values = [round(v) for v in (getattr(priv, "BlueValues", None) or [])][
                :14
            ]
            other_blues = [round(v) for v in (getattr(priv, "OtherBlues", None) or [])][
                :10
            ]
            if getattr(priv, "StdHW", None):
                std_hw = max(1, round(priv.StdHW))
            if getattr(priv, "StdVW", None):
                std_vw = max(1, round(priv.StdVW))
            stem_snap_h = [round(v) for v in (getattr(priv, "StemSnapH", None) or [])][
                :12
            ]
            stem_snap_v = [round(v) for v in (getattr(priv, "StemSnapV", None) or [])][
                :12
            ]

    underline_pos = getattr(post, "underlinePosition", None)
    underline_thick = getattr(post, "underlineThickness", None)

    return family[:80], FaceInfo(
        style=(table.getBestSubFamilyName() or "Regular")[:80],
        postscript_name=ps if re.fullmatch(r"[A-Za-z0-9_.-]{1,63}", ps) else "",
        version=(
            str(int(version[1])) + "." + version[2][:3].ljust(3, "0")
            if version and len(version[1]) <= 5 and int(version[1]) <= 32767
            else f"{max(0, header(font).fontRevision):.3f}"
        ),
        copyright=record(0),
        trademark=record(7)[:512],
        manufacturer=record(8)[:255],
        designer=record(9)[:255],
        description=record(10)[:4096],
        manufacturer_url=record(11)[:512],
        designer_url=record(12)[:512],
        license_text=record(13),
        license_url=record(14)[:512],
        sample_text=record(19)[:512],
        wws_family=record(21)[:80],
        wws_style=record(22)[:80],
        weight_class=max(1, min(1000, int(getattr(os2, "usWeightClass", 400) or 400))),
        width_class=max(1, min(9, int(getattr(os2, "usWidthClass", 5) or 5))),
        vendor_id=vendor_raw[:4],
        fs_type=max(0, min(0xFFFF, int(getattr(os2, "fsType", 0) or 0))),
        panose=panose_list,
        italic_angle=max(-90.0, min(90.0, float(getattr(post, "italicAngle", 0) or 0))),
        is_oblique=bool(fs_sel & (1 << 9)),
        is_monospace=bool(getattr(post, "isFixedPitch", 0)),
        line_gap=max(0, min(8000, int(getattr(os2, "sTypoLineGap", 0) or 0))),
        typo_ascender=int(os2.sTypoAscender) if os2 is not None else None,
        typo_descender=int(os2.sTypoDescender) if os2 is not None else None,
        typo_line_gap=max(0, int(os2.sTypoLineGap)) if os2 is not None else None,
        hhea_ascender=int(hhea.ascent) if hhea is not None else None,
        hhea_descender=int(hhea.descent) if hhea is not None else None,
        hhea_line_gap=max(0, int(hhea.lineGap)) if hhea is not None else None,
        win_ascent=max(0, int(os2.usWinAscent)) if os2 is not None else None,
        win_descent=max(0, int(os2.usWinDescent)) if os2 is not None else None,
        use_typo_metrics=bool(fs_sel & (1 << 7)) if os2 is not None else True,
        underline_position=round(underline_pos) if underline_pos is not None else None,
        underline_thickness=max(1, round(underline_thick))
        if underline_thick is not None and underline_thick > 0
        else None,
        strikeout_position=int(os2.yStrikeoutPosition) if os2 is not None else None,
        strikeout_size=max(1, int(os2.yStrikeoutSize))
        if os2 is not None and getattr(os2, "yStrikeoutSize", 0) > 0
        else None,
        subscript_x_size=max(0, int(os2.ySubscriptXSize)) if os2 is not None else None,
        subscript_y_size=max(0, int(os2.ySubscriptYSize)) if os2 is not None else None,
        subscript_x_offset=int(os2.ySubscriptXOffset) if os2 is not None else None,
        subscript_y_offset=int(os2.ySubscriptYOffset) if os2 is not None else None,
        superscript_x_size=max(0, int(os2.ySuperscriptXSize))
        if os2 is not None
        else None,
        superscript_y_size=max(0, int(os2.ySuperscriptYSize))
        if os2 is not None
        else None,
        superscript_x_offset=int(os2.ySuperscriptXOffset) if os2 is not None else None,
        superscript_y_offset=int(os2.ySuperscriptYOffset) if os2 is not None else None,
        blue_values=blue_values,
        other_blues=other_blues,
        std_hw=std_hw,
        std_vw=std_vw,
        stem_snap_h=stem_snap_h,
        stem_snap_v=stem_snap_v,
    )


def kern_lookups(font: TTFont) -> list[Any]:
    if "GPOS" not in font:
        return []
    gpos: Any = font["GPOS"]
    layout = gpos.table
    if not layout.FeatureList or not layout.LookupList:
        return []
    scripts = (
        {entry.ScriptTag: entry.Script for entry in layout.ScriptList.ScriptRecord}
        if layout.ScriptList
        else {}
    )
    ordered = dict.fromkeys(["DFLT", "latn", *scripts])
    lookup_ids: set[int] = set()
    for script_tag in ordered:
        script = scripts.get(script_tag)
        language = script.DefaultLangSys if script else None
        if language is None:
            continue
        features = list(language.FeatureIndex)
        if language.ReqFeatureIndex != 0xFFFF:
            features.append(language.ReqFeatureIndex)
        records = [layout.FeatureList.FeatureRecord[i] for i in features]
        for record in records:
            if record.FeatureTag == "kern":
                lookup_ids.update(record.Feature.LookupListIndex)
    return [layout.LookupList.Lookup[i] for i in sorted(lookup_ids)]


def kerning(
    font: TTFont, selected: Mapping[str, list[Glyph]], scale: float
) -> tuple[dict[str, int], bool]:
    result: defaultdict[tuple[str, str], int] = defaultdict(int)
    sources = kern_lookups(font)
    skipped = False
    if not sources and "kern" in font:
        kern_tbl: Any = font["kern"]
        for sub in kern_tbl.kernTables:
            if not isinstance(sub, KernTable_format_0):
                skipped = True
                continue
            horizontal = sub.coverage == 0 if sub.apple else sub.coverage in (1, 9)
            if not horizontal:
                skipped = True
                continue
            for (left, right), amount in sub.kernTable.items():
                if left in selected and right in selected:
                    if not sub.apple and sub.coverage & 8:
                        result[left, right] = amount
                    else:
                        result[left, right] += amount
    for lookup in sources:
        # A Format 2 row covers every right glyph, even a zero adjustment.
        # Track the whole row once instead of materializing a Cartesian set.
        complete: set[str] = set()
        seen: defaultdict[str, set[str]] = defaultdict(set)
        for sub in lookup.SubTable:
            kind = lookup.LookupType
            if kind == 9:
                kind, sub = sub.ExtensionLookupType, sub.ExtSubTable
            # Accept LTR (XAdvance bit 4) and RTL (XPlacement|XAdvance bits 1|4)
            if kind != 2 or sub.ValueFormat1 & ~5 or sub.ValueFormat2:
                skipped = True
                continue
            for i, left in enumerate(sub.Coverage.glyphs):
                if left not in selected or left in complete:
                    continue
                if sub.Format == 1:
                    pairs = (
                        (v.SecondGlyph, v.Value1)
                        for v in sub.PairSet[i].PairValueRecord
                        if v.SecondGlyph in selected
                    )
                elif sub.Format == 2:
                    row = sub.Class1Record[sub.ClassDef1.classDefs.get(left, 0)]
                    pairs = (
                        (
                            right,
                            row.Class2Record[
                                sub.ClassDef2.classDefs.get(right, 0)
                            ].Value1,
                        )
                        for right in selected
                    )
                else:
                    skipped = True
                    continue
                prior = seen[left]
                for right, record in pairs:
                    if right in prior:
                        continue
                    if sub.Format == 1:
                        prior.add(right)
                    if adjustment := getattr(record, "XAdvance", 0):
                        result[left, right] += adjustment
                if sub.Format == 2:
                    complete.add(left)
                    del seen[left]
    pairs_out = {
        a.id + "/" + b.id: round(value * scale)
        for (left, right), value in result.items()
        if round(value * scale)
        for a in selected[left]
        for b in selected[right]
    }
    return pairs_out, skipped


def _recording_to_contours(rec: RecordingPen, scale: float) -> list[Contour]:
    """Convert recorded cubic/quadratic outline operations directly without destructive simplification."""
    cubic_rec = RecordingPen()
    pen: Any = cubic_rec
    if abs(scale - 1.0) > 1e-6:
        pen = TransformPen(cubic_rec, (scale, 0, 0, scale, 0, 0))
    # Convert any TrueType qCurveTo cleanly to cubic via Qu2CuPen while leaving curveTo untouched
    q2c = Qu2CuPen(pen, max_err=0.5, all_cubic=True)
    rec.replay(q2c)

    raw_contours: list[Contour] = []
    pts: list[Point] = []
    cur_open = False

    def _flush(*, is_open: bool) -> None:
        nonlocal pts
        if not pts:
            return
        if (
            not is_open
            and len(pts) > 1
            and (pts[-1].x, pts[-1].y) == (pts[0].x, pts[0].y)
        ):
            pts[0].incoming = pts[-1].incoming
            pts.pop()
        if (is_open and len(pts) >= 1) or (not is_open and len(pts) >= 2):
            raw_contours.append(Contour(points=pts, open=is_open))
        pts = []

    for op, args in cubic_rec.value:
        if op == "moveTo":
            _flush(is_open=cur_open)
            cur_open = False
            x, y = args[0]
            pts = [Point(x=_num(x), y=_num(y))]
        elif op == "lineTo":
            x, y = args[0]
            nx, ny = _num(x), _num(y)
            if not pts or (nx, ny) != (pts[-1].x, pts[-1].y):
                pts.append(Point(x=nx, y=ny))
        elif op == "curveTo":
            (x1, y1), (x2, y2), (x3, y3) = args
            if pts:
                h1 = (_num(x1), _num(y1))
                if h1 != (pts[-1].x, pts[-1].y):
                    pts[-1].outgoing = h1
            p3 = (_num(x3), _num(y3))
            h2 = (_num(x2), _num(y2))
            pts.append(
                Point(
                    x=p3[0],
                    y=p3[1],
                    incoming=h2 if h2 != p3 else None,
                )
            )
        elif op == "closePath":
            _flush(is_open=False)
        elif op == "endPath":
            _flush(is_open=True)
    _flush(is_open=True)

    for contour, role in zip(raw_contours, imported_roles(raw_contours), strict=True):
        contour.role = role
    return raw_contours


def _extract_fvar(font: TTFont) -> tuple[list[Axis], list[NamedInstance]]:
    if "fvar" not in font:
        return [], []
    fvar: Any = font["fvar"]
    name_tbl: Any = font["name"]
    axes: list[Axis] = []
    for ax in fvar.axes:
        ax_name = name_tbl.getDebugName(ax.axisNameID) or ax.axisTag
        axes.append(
            Axis(
                tag=ax.axisTag,
                name=ax_name[:80],
                minimum=float(ax.minValue),
                default=float(ax.defaultValue),
                maximum=float(ax.maxValue),
                hidden=bool(ax.flags & 0x0001),
            )
        )
    instances: list[NamedInstance] = []
    for inst in fvar.instances:
        style = name_tbl.getDebugName(inst.subfamilyNameID) or "Instance"
        ps = (
            name_tbl.getDebugName(inst.postscriptNameID) or ""
            if inst.postscriptNameID != 0xFFFF
            else ""
        )
        instances.append(
            NamedInstance(
                name=style[:80],
                style=style[:80],
                location={k: float(v) for k, v in inst.coordinates.items()},
                postscript_name=ps[:63] if re.fullmatch(r"[A-Za-z0-9_.-]*", ps) else "",
            )
        )
    return axes, instances


def _extract_color_v0(
    font: TTFont, selected_by_name: Mapping[str, Glyph]
) -> tuple[list[list[str]], bool]:
    if "CPAL" not in font or "COLR" not in font:
        return [], False
    cpal: Any = font["CPAL"]
    colr: Any = font["COLR"]
    palettes: list[list[str]] = []
    for pal in cpal.palettes:
        palettes.append(
            [
                f"#{c.red:02X}{c.green:02X}{c.blue:02X}"
                + (f"{c.alpha:02X}" if c.alpha < 255 else "")
                for c in pal
            ]
        )
    if colr.version == 0:
        for base_name, layers in colr.ColorLayers.items():
            target = selected_by_name.get(base_name)
            if target is None:
                continue
            target.color_layers = [
                ColorLayer(
                    glyph=selected_by_name[layer.name].id,
                    palette_index=layer.colorID,
                )
                for layer in layers
                if layer.name in selected_by_name
            ]
        return palettes, False
    return palettes, True  # COLR v1 paint graph partial warning


def load(
    path: str | Path,
    characters: str | None = None,
    project_name: str | None = None,
    inspect: bool = False,
    *,
    face_index: int = 0,
    preserve_upm: bool = True,
    preserve_composites: bool = True,
) -> dict[str, Any]:
    data, container = font_data(path)
    ttc_faces: list[dict[str, Any]] | None = None
    try:
        if container == "ttc":
            coll = TTCollection(BytesIO(data))
            ttc_faces = [
                {
                    "index": idx,
                    "family": f["name"].getBestFamilyName() or f"Face {idx}",
                    "style": f["name"].getBestSubFamilyName() or "Regular",
                }
                for idx, f in enumerate(coll.fonts)
            ]
            if not 0 <= face_index < len(coll.fonts):
                raise ValueError(
                    f"face_index {face_index} out of range for collection with {len(coll.fonts)} faces."
                )
            font = TTFont(BytesIO(data), fontNumber=face_index, lazy=True)
        else:
            font = TTFont(BytesIO(data), lazy=True)
    except (TTLibError, Exception) as ex:
        if isinstance(ex, ValueError):
            raise
        raise ValueError(f"Could not read this font: {ex}") from ex

    with font:
        outline = next((k for k in ("glyf", "CFF ", "CFF2") if k in font), None)
        if not outline:
            raise ValueError("This face has no supported vector outlines.")
        if not {"name", "head", "hmtx", "hhea", "cmap"} <= set(font.keys()):
            raise ValueError(
                "This face lacks required naming, metrics or Unicode tables."
            )

        best_cmap = font.getBestCmap() or {}
        # Group ALL Unicode codepoints per glyph (preserves multi-Unicode mappings!)
        glyph_unicodes: dict[str, list[int]] = defaultdict(list)
        char_to_glyph: dict[str, str] = {}
        for cp, gname in sorted(best_cmap.items()):
            glyph_unicodes[gname].append(cp)
            ch = chr(cp)
            if ch.isprintable() and ch not in char_to_glyph:
                char_to_glyph[ch] = gname

        family_name, info = names(font)
        upm = header(font).unitsPerEm
        target_upm = upm if preserve_upm else 1000
        scale = target_upm / upm

        warnings: list[str] = []
        if not preserve_upm and upm != 1000:
            warnings.append(
                f"Coordinates and advances rescaled from {upm} UPM to 1000 UPM."
            )
        if "fpgm" in font or "prep" in font or "cvt " in font:
            warnings.append(
                "TrueType bytecode hinting (fpgm/prep/cvt) is not editable and was omitted."
            )
        if "fvar" in font:
            warnings.append(
                "Variable font fvar axes/instances imported; outlines represent the default master (import Designspace/UFO for multi-master deltas)."
            )
        if "GSUB" in font:
            gsub_fl = getattr(font["GSUB"].table, "FeatureList", None)
            gsub_tags = sorted(
                {rec.FeatureTag for rec in (gsub_fl.FeatureRecord if gsub_fl else [])}
            )
            tag_list = ", ".join(gsub_tags[:12]) + (
                f" (+{len(gsub_tags) - 12} more)" if len(gsub_tags) > 12 else ""
            )
            warnings.append(
                f"All GSUB substitutions ({tag_list or 'present'}) were dropped on binary import; "
                "re-author in features_fea or import UFO/Designspace for lossless OpenType features."
            )
        if "GPOS" in font:
            gpos_fl = getattr(font["GPOS"].table, "FeatureList", None)
            gpos_tags = sorted(
                {rec.FeatureTag for rec in (gpos_fl.FeatureRecord if gpos_fl else [])}
            )
            non_kern = [t for t in gpos_tags if t != "kern"]
            extra = (
                f" Dropped non-kern GPOS features: {', '.join(non_kern[:12])}."
                if non_kern
                else ""
            )
            warnings.append(
                "Only flat horizontal kerning pairs were imported from GPOS; kerning classes, "
                f"anchors, mark/mkmk, and contextual GPOS lookups were not imported.{extra}"
            )
        if "GDEF" in font:
            warnings.append(
                "GDEF glyph classes and ligature carets were not imported (regenerated on export)."
            )
        if "STAT" in font:
            warnings.append("STAT axis labels were not imported from binary font.")
        if any(tag in font for tag in ("SVG ", "CBDT", "sbix")):
            warnings.append("Bitmap/SVG color tables were not imported.")

        order = font.getGlyphOrder()
        summary: dict[str, Any] = {
            "name": family_name,
            "container": container,
            "face_info": info.model_dump(),
            "source_upm": upm,
            "target_upm": target_upm,
            "outline_format": outline.strip(),
            "glyph_count": len(order),
            "encoded_characters": len(char_to_glyph),
            "sample_characters": "".join(list(char_to_glyph)[:120]),
            "warnings": warnings,
        }
        if ttc_faces is not None:
            summary["faces"] = ttc_faces
            summary["face_index"] = face_index
        if inspect:
            return summary

        if characters is None or characters == "":
            selected_source_names = list(order)
        else:
            chars = list(dict.fromkeys(characters))
            missing = [c for c in chars if c not in char_to_glyph]
            if missing:
                raise ValueError(
                    "Characters absent from this face: "
                    + " ".join(f"U+{ord(c):04X}" for c in missing)
                )
            selected_source_names = list(dict.fromkeys(char_to_glyph[c] for c in chars))
            # Also pull composite dependencies when preserving TrueType composites
            if preserve_composites and "glyf" in font:
                glyf_tbl: Any = font["glyf"]
                queue = list(selected_source_names)
                seen_src = set(selected_source_names)
                while queue:
                    cur = queue.pop()
                    tg = glyf_tbl[cur]
                    if tg.isComposite():
                        for comp in tg.components:
                            if comp.glyphName not in seen_src:
                                seen_src.add(comp.glyphName)
                                selected_source_names.append(comp.glyphName)
                                queue.append(comp.glyphName)

        if not 1 <= len(selected_source_names) <= 65535:
            raise ValueError("Imported font must contain between 1 and 65,535 glyphs.")

        gs = font.getGlyphSet()
        hmtx: Any = font["hmtx"]
        vmtx: Any = font.get("vmtx")
        vorg: Any = font.get("VORG")
        glyf_table: Any = font.get("glyf")

        # Pre-assign stable glyph IDs & names across selected glyphs so composites can reference them
        src_to_id: dict[str, str] = {}
        src_to_name: dict[str, str] = {}
        used_names: set[str] = set()
        used_ids: set[str] = set()
        for source in selected_source_names:
            codes = glyph_unicodes.get(source, [])
            primary_char = (
                chr(codes[0]) if codes and chr(codes[0]).isprintable() else ""
            )
            name = source
            if (
                not re.fullmatch(r"[A-Za-z_.][A-Za-z0-9_.-]{0,62}", name)
                or name in used_names
                or (name == "space" and 0x20 not in codes)
                or (name == ".notdef" and bool(codes))
            ):
                name = (
                    f"uni{codes[0]:04X}"
                    if codes and codes[0] <= 0xFFFF
                    else (f"u{codes[0]:04X}" if codes else "glyph")
                )
            stem = name
            idx = 2
            while name in used_names:
                name = f"{stem[:54]}.{idx}"
                idx += 1
            used_names.add(name)
            src_to_name[source] = name

            preferred = (
                primary_char
                if primary_char and primary_char.isascii() and primary_char.isalnum()
                else name
            )
            if (
                re.fullmatch(r"[A-Za-z0-9_-]{1,64}", preferred)
                and preferred not in used_ids
            ):
                gid = preferred
            elif re.fullmatch(r"[A-Za-z0-9_-]{1,64}", name) and name not in used_ids:
                gid = name
            else:
                gid = ufo.identifier(None)
            used_ids.add(gid)
            src_to_id[source] = gid

        glyphs: list[Glyph] = []
        selected: dict[str, list[Glyph]] = defaultdict(list)
        selected_by_name: dict[str, Glyph] = {}

        for source in selected_source_names:
            codes = glyph_unicodes.get(source, [])
            primary_char = (
                chr(codes[0]) if codes and chr(codes[0]).isprintable() else ""
            )
            name = src_to_name[source]
            gid = src_to_id[source]

            components: list[Component] = []
            contours: list[Contour] = []

            can_composite = (
                preserve_composites
                and glyf_table is not None
                and glyf_table[source].isComposite()
                and all(
                    comp.glyphName in src_to_id
                    for comp in glyf_table[source].components
                )
            )
            if can_composite:
                for comp in glyf_table[source].components:
                    t = getattr(comp, "transform", None)
                    if t is not None:
                        xx, xy = float(t[0][0]), float(t[0][1])
                        yx, yy = float(t[1][0]), float(t[1][1])
                    else:
                        xx, xy, yx, yy = 1.0, 0.0, 0.0, 1.0
                    cx = _num(getattr(comp, "x", 0) * scale)
                    cy = _num(getattr(comp, "y", 0) * scale)
                    components.append(
                        Component(
                            source=src_to_id[comp.glyphName],
                            x=cx,
                            y=cy,
                            xx=xx,
                            xy=xy,
                            yx=yx,
                            yy=yy,
                        )
                    )
            else:
                rec = DecomposingRecordingPen(gs)
                gs[source].draw(rec)
                contours = _recording_to_contours(rec, scale)

            v_adv: int | float | None = None
            v_org: int | float | None = None
            if vmtx is not None and source in vmtx.metrics:
                v_adv = max(0, _num(vmtx.metrics[source][0] * scale))
            if vorg is not None:
                raw_vorg = vorg.VOriginRecords.get(source, vorg.defaultVertOriginY)
                v_org = _num(raw_vorg * scale)

            g = Glyph(
                id=gid,
                char=primary_char,
                unicodes=codes,
                name=name,
                advance=max(0, _num(hmtx[source][0] * scale)),
                vertical_advance=v_adv,
                vertical_origin=v_org,
                contours=contours,
                components=components,
            )
            glyphs.append(g)
            selected[source].append(g)
            selected_by_name[source] = g

        pairs, skipped = kerning(font, selected, scale)
        if skipped:
            warnings.append("Complex GPOS pair adjustments could not be represented.")

        palettes, colr_v1_warn = _extract_color_v0(font, selected_by_name)
        if colr_v1_warn:
            warnings.append(
                "COLR v1 gradient paint graphs were not imported into editable color layers."
            )

        axes, instances = _extract_fvar(font)

        hh: Any = font["hhea"]
        os2: Any = font.get("OS/2")
        asc = max(1, round(hh.ascent * scale))
        desc = min(-1, round(hh.descent * scale))
        cap = min(
            asc,
            max(1, round((getattr(os2, "sCapHeight", 0) or 0.7 * upm) * scale)),
        )
        xheight = min(
            cap,
            max(1, round((getattr(os2, "sxHeight", 0) or 0.5 * upm) * scale)),
        )
        if project_name and project_name != family_name:
            info = info.model_copy(update={"postscript_name": ""})
        preview_chars = (
            "".join(g.char for g in glyphs if g.char)[:24] or "Hamburgefontsiv"
        )
        family = Family(
            name=project_name or family_name,
            units_per_em=target_upm,
            face_info=info,
            glyphs=glyphs,
            axes=axes,
            instances=instances,
            kerning=pairs,
            color_palettes=palettes,
            vertical=VerticalMetrics(
                ascender=asc, descender=desc, cap_height=cap, x_height=xheight
            ),
            preview=preview_chars,
        )
        return {
            **summary,
            **ufo.register(family),
            "imported_pairs": len(pairs),
            "revision": 0,
        }
