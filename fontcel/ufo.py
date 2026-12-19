"""Faithful UFO 3 (.ufo directory and .ufoz ZIP) importer and exporter."""

from __future__ import annotations

import json
import os
import re
import stat
from io import StringIO
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from typing import Any, Literal, cast
from zipfile import ZipFile

from fontTools.feaLib import ast
from fontTools.feaLib.parser import Parser
from fontTools.pens.areaPen import AreaPen
from fontTools.ufoLib import UFOFileStructure
from ufoLib2 import Font
from ufoLib2.objects import (
    Contour as UFOContour,
    Glyph as UFOGlyph,
    Guideline as UFOGuideline,
)

from . import store
from .auto_features import auto_suffix_features
from .drawing import align_components, draw, imported_roles, reverse_points
from .font import ligature_text
from .geometry_types import Drawing
from .marks import mark_features
from .model import (
    Anchor,
    Component,
    Contour,
    FaceInfo,
    Family,
    Glyph,
    GlyphLayer,
    Guideline,
    KernGroup,
    Point,
    Side,
    VerticalMetrics,
    all_unicodes,
    glyph_name,
    uid,
)
from .opentype import (
    detect_languagesystems,
    extract_languagesystems,
    merge_languagesystems,
    strip_fea_comments,
)

Assets = dict[str, tuple[str, str, bytes]]

NS = "org.fontcel."

SIDE: dict[Side, str] = {"left": "public.kern1.", "right": "public.kern2."}

_RESERVED_GLYPH_LIB_PREFIXES = (
    NS,
    "public.markColor",
    "public.verticalOrigin",
)
_RESERVED_FONT_LIB_KEYS = frozenset(
    {
        "public.glyphOrder",
        "public.skipExportGlyphs",
        "public.postscriptNames",
    }
)


def _num(v: float | int) -> int | float:
    return int(v) if isinstance(v, float) and v.is_integer() else round(v, 4)


def _hex_to_ufo_color(value: str | None) -> str | None:
    if not value:
        return None
    s = value.strip().lstrip("#")
    if len(s) == 6:
        r, g, b = (
            int(s[0:2], 16) / 255.0,
            int(s[2:4], 16) / 255.0,
            int(s[4:6], 16) / 255.0,
        )
        return f"{r:.4f},{g:.4f},{b:.4f},1"
    if len(s) == 8:
        r = int(s[0:2], 16) / 255.0
        g = int(s[2:4], 16) / 255.0
        b = int(s[4:6], 16) / 255.0
        a = int(s[6:8], 16) / 255.0
        return f"{r:.4f},{g:.4f},{b:.4f},{a:.4f}"
    return None


def _ufo_color_to_hex(value: str | None) -> str | None:
    if not value or not isinstance(value, str):
        return None
    parts = [p.strip() for p in value.split(",")]
    if len(parts) not in (3, 4):
        return None
    try:
        vals = [max(0, min(255, round(float(p) * 255))) for p in parts]
    except ValueError:
        return None
    if len(vals) == 4 and vals[3] < 255:
        return f"#{vals[0]:02X}{vals[1]:02X}{vals[2]:02X}{vals[3]:02X}"
    return f"#{vals[0]:02X}{vals[1]:02X}{vals[2]:02X}"


def _bits_from_mask(mask: int) -> list[int]:
    return [bit for bit in range(16) if mask & (1 << bit)]


def _mask_from_bits(bits: list[int] | None) -> int:
    if not bits:
        return 0
    mask = 0
    for bit in bits:
        if 0 <= bit < 16:
            mask |= 1 << bit
    return mask


def _write_guideline(gl: Guideline) -> UFOGuideline:
    return UFOGuideline(
        x=gl.x,
        y=gl.y,
        angle=gl.angle,
        name=gl.name or None,
        color=_hex_to_ufo_color(gl.color),
        identifier=gl.id,
    )


def _read_guideline(gl: UFOGuideline) -> Guideline:
    return Guideline(
        id=identifier(gl.identifier),
        name=gl.name or "",
        x=_num(gl.x or 0),
        y=_num(gl.y or 0),
        angle=float(gl.angle or 0.0),
        color=_ufo_color_to_hex(gl.color),
    )


def write_drawing(g: Drawing, target: UFOGlyph, byid: dict[str, str]) -> None:
    target.width = g.advance
    if getattr(g, "vertical_advance", None) is not None:
        target.height = cast(Any, g.vertical_advance)
    if getattr(g, "vertical_origin", None) is not None:
        target.lib["public.verticalOrigin"] = g.vertical_origin
    target.lib[NS + "roles"] = {c.id: c.role for c in g.contours}
    pen = target.getPointPen()
    target.lib[NS + "reverse"] = []
    target.lib[NS + "handlePresence"] = {}
    for c in g.contours:
        points = c.points
        if not c.open:
            area = AreaPen(None)
            draw(c, area)
            reverse = (area.value > 0) != (c.role == "outline")
            if reverse:
                points = reverse_points(points)
                target.lib[NS + "reverse"].append(c.id)
            for p in points:
                if p.incoming == (p.x, p.y) or p.outgoing == (p.x, p.y):
                    target.lib[NS + "handlePresence"][p.id] = [
                        p.incoming is not None,
                        p.outgoing is not None,
                    ]
        pen.beginPath(identifier=c.id)
        for i, p in enumerate(points):
            if c.open and i == 0:
                pen.addPoint(
                    (p.x, p.y),
                    segmentType="move",
                    smooth=p.smooth,
                    identifier=p.id,
                )
                continue
            prev = points[i - 1]
            if c.curve_type == "quadratic":
                offs = list(p.offcurves or [])
                if not offs and (prev.outgoing or p.incoming):
                    if prev.outgoing:
                        offs.append(prev.outgoing)
                    if p.incoming:
                        offs.append(p.incoming)
                for off in offs:
                    pen.addPoint(off)
                pen.addPoint(
                    (p.x, p.y),
                    segmentType="qcurve" if offs else "line",
                    smooth=p.smooth,
                    identifier=p.id,
                )
            else:
                curved = bool(p.incoming or prev.outgoing)
                if curved:
                    pen.addPoint(prev.outgoing or (prev.x, prev.y))
                    pen.addPoint(p.incoming or (p.x, p.y))
                pen.addPoint(
                    (p.x, p.y),
                    segmentType="curve" if curved else "line",
                    smooth=p.smooth,
                    identifier=p.id,
                )
        pen.endPath()
    for a in g.anchors:
        target.appendAnchor({"x": a.x, "y": a.y, "name": a.name, "identifier": a.id})
    for c in g.components:
        if c.source in byid:
            pen.addComponent(
                byid[c.source],
                (c.xx, c.xy, c.yx, c.yy, c.x, c.y),
                identifier=c.id,
            )
    target.lib[NS + "attachments"] = {
        c.id: [c.attach_to, c.anchor] for c in g.components if c.attach_to
    }
    guidelines = getattr(g, "guidelines", None)
    if guidelines:
        target.guidelines = [_write_guideline(gl) for gl in guidelines]


def _write_font_info(font: Font, f: Family, style: str | None) -> None:
    info = f.face_info
    fi: Any = font.info
    fi.familyName = f.name
    fi.styleName = style or info.style
    if info.style_map_family:
        fi.styleMapFamilyName = info.style_map_family
    if info.style_map_style:
        fi.styleMapStyleName = info.style_map_style
    fi.versionMajor, fi.versionMinor = map(int, info.version.split("."))
    fi.unitsPerEm = f.units_per_em
    fi.ascender = f.vertical.ascender
    fi.descender = f.vertical.descender
    fi.capHeight = f.vertical.cap_height
    fi.xHeight = f.vertical.x_height
    fi.italicAngle = info.italic_angle
    fi.postscriptFontName = info.postscript_name or None
    fi.postscriptIsFixedPitch = info.is_monospace
    fi.copyright = info.copyright or None
    fi.trademark = info.trademark or None
    fi.openTypeNameDesigner = info.designer or None
    fi.openTypeNameDesignerURL = info.designer_url or None
    fi.openTypeNameManufacturer = info.manufacturer or None
    fi.openTypeNameManufacturerURL = info.manufacturer_url or None
    fi.openTypeNameLicense = info.license_text or None
    fi.openTypeNameLicenseURL = info.license_url or None
    fi.openTypeNameDescription = info.description or None
    fi.openTypeNameSampleText = info.sample_text or None
    if info.wws_family:
        fi.openTypeNameWWSFamilyName = info.wws_family
    if info.wws_style:
        fi.openTypeNameWWSSubfamilyName = info.wws_style
    fi.openTypeOS2WeightClass = info.weight_class
    fi.openTypeOS2WidthClass = info.width_class
    fi.openTypeOS2VendorID = (info.vendor_id or "FNCL").ljust(4)[:4]
    fi.openTypeOS2Type = _bits_from_mask(info.fs_type)
    if info.panose:
        fi.openTypeOS2Panose = list(info.panose)
    typo_asc = (
        info.typo_ascender if info.typo_ascender is not None else f.vertical.ascender
    )
    typo_desc = (
        info.typo_descender if info.typo_descender is not None else f.vertical.descender
    )
    typo_gap = info.typo_line_gap if info.typo_line_gap is not None else info.line_gap
    hhea_asc = info.hhea_ascender if info.hhea_ascender is not None else typo_asc
    hhea_desc = info.hhea_descender if info.hhea_descender is not None else typo_desc
    hhea_gap = info.hhea_line_gap if info.hhea_line_gap is not None else typo_gap
    fi.openTypeOS2TypoAscender = typo_asc
    fi.openTypeOS2TypoDescender = typo_desc
    fi.openTypeOS2TypoLineGap = typo_gap
    fi.openTypeHheaAscender = hhea_asc
    fi.openTypeHheaDescender = hhea_desc
    fi.openTypeHheaLineGap = hhea_gap
    if info.win_ascent is not None:
        fi.openTypeOS2WinAscent = info.win_ascent
    if info.win_descent is not None:
        fi.openTypeOS2WinDescent = info.win_descent
    selection: list[int] = []
    if info.use_typo_metrics:
        selection.append(7)
    if info.wws_family or info.wws_style:
        selection.append(8)
    if info.is_oblique:
        selection.append(9)
    fi.openTypeOS2Selection = selection
    if info.underline_position is not None:
        fi.postscriptUnderlinePosition = info.underline_position
    if info.underline_thickness is not None:
        fi.postscriptUnderlineThickness = info.underline_thickness
    if info.strikeout_position is not None:
        fi.openTypeOS2StrikeoutPosition = info.strikeout_position
    if info.strikeout_size is not None:
        fi.openTypeOS2StrikeoutSize = info.strikeout_size
    if info.subscript_x_size is not None:
        fi.openTypeOS2SubscriptXSize = info.subscript_x_size
    if info.subscript_y_size is not None:
        fi.openTypeOS2SubscriptYSize = info.subscript_y_size
    if info.subscript_x_offset is not None:
        fi.openTypeOS2SubscriptXOffset = info.subscript_x_offset
    if info.subscript_y_offset is not None:
        fi.openTypeOS2SubscriptYOffset = info.subscript_y_offset
    if info.superscript_x_size is not None:
        fi.openTypeOS2SuperscriptXSize = info.superscript_x_size
    if info.superscript_y_size is not None:
        fi.openTypeOS2SuperscriptYSize = info.superscript_y_size
    if info.superscript_x_offset is not None:
        fi.openTypeOS2SuperscriptXOffset = info.superscript_x_offset
    if info.superscript_y_offset is not None:
        fi.openTypeOS2SuperscriptYOffset = info.superscript_y_offset
    if info.blue_values:
        fi.postscriptBlueValues = list(info.blue_values)
    if info.other_blues:
        fi.postscriptOtherBlues = list(info.other_blues)
    if info.stem_snap_h:
        fi.postscriptStemSnapH = list(info.stem_snap_h)
    if info.stem_snap_v:
        fi.postscriptStemSnapV = list(info.stem_snap_v)


def _compose_ufo_fea(f: Family, byid: dict[str, str]) -> str:
    raw_user = f.features_fea.strip()
    user_langs, user_body = extract_languagesystems(raw_user)
    stripped = strip_fea_comments(user_body)
    auto_blocks: list[str] = []
    if (
        f.ligatures
        and not re.search(r"\bfeature\s+liga\s*\{", stripped)
        and (liga := ligature_text(f.ligatures, byid))
    ):
        auto_blocks.append(liga.strip())
    skip_marks = {
        tag
        for tag in ("ccmp", "curs", "mark", "mkmk")
        if re.search(rf"\bfeature\s+{tag}\s*\{{", stripped)
    }
    if marks := mark_features(f.glyphs, byid, skip_features=skip_marks):
        auto_blocks.append(marks.strip())
    user_defined_feats = set(re.findall(r"\bfeature\s+([A-Za-z0-9]{4})\s*\{", stripped))
    if suffix_fea := auto_suffix_features(
        byid,
        skip_features=user_defined_feats | {"liga", "kern", "mark", "mkmk", "ccmp"},
    ):
        auto_blocks.append(suffix_fea.strip())
    has_features = bool(user_body or auto_blocks)
    base_langs = detect_languagesystems(f) if has_features else list(f.languagesystems)
    merged_langs = merge_languagesystems(base_langs, user_langs)
    parts: list[str] = [
        f"languagesystem {script} {lang};" for script, lang in merged_langs
    ]
    if user_body:
        parts.append(user_body)
    if auto_blocks:
        parts.append("# fontcel:auto\n" + "\n\n".join(auto_blocks))
    return ("\n\n".join(parts) + "\n") if parts else ""


def make_font(
    f: Family,
    style: str | None = None,
    *,
    include_workspace: bool = True,
) -> Font:
    font = Font()
    _write_font_info(font, f, style)
    if f.guidelines:
        font.guidelines = [_write_guideline(gl) for gl in f.guidelines]
    for k, v in f.lib.items():
        if k not in _RESERVED_FONT_LIB_KEYS:
            font.lib[k] = v

    byid = {g.id: glyph_name(g) for g in f.glyphs}
    font.glyphOrder = list(byid.values())
    skip_export = [byid[g.id] for g in f.glyphs if not g.export]
    if skip_export:
        font.lib["public.skipExportGlyphs"] = skip_export
    ps_names = {byid[g.id]: g.production_name for g in f.glyphs if g.production_name}
    if ps_names:
        font.lib["public.postscriptNames"] = ps_names

    for g in f.glyphs:
        gname = byid[g.id]
        target = font.newGlyph(gname)
        target.unicodes = all_unicodes(g)
        target.lib[NS + "id"] = g.id
        if g.name is None:
            target.lib[NS + "generatedName"] = True
        if g.note:
            target.note = g.note
        if g.mark_color and (ufo_col := _hex_to_ufo_color(g.mark_color)):
            target.lib["public.markColor"] = ufo_col
        for k, v in g.lib.items():
            if not any(k.startswith(pref) for pref in _RESERVED_GLYPH_LIB_PREFIXES):
                target.lib[k] = v
        write_drawing(g, target, byid)

        # Write named background / auxiliary layers into UFO 3 `font.layers`.
        for glayer in g.layers:
            if glayer.name == "public.default":
                continue
            ufo_layer = (
                font.layers[glayer.name]
                if glayer.name in font.layers
                else font.layers.newLayer(glayer.name)
            )
            lg = ufo_layer.newGlyph(gname)
            lg.width = g.advance
            write_drawing(
                Glyph(
                    id=g.id,
                    char=g.char,
                    name=g.name,
                    advance=g.advance,
                    contours=glayer.contours,
                    components=glayer.components,
                    anchors=glayer.anchors,
                    guidelines=glayer.guidelines,
                ),
                lg,
                byid,
            )

    for grp_name, members in f.groups.items():
        if not grp_name.startswith(("public.kern1.", "public.kern2.")):
            font.groups[grp_name] = [byid[i] for i in members if i in byid]
    for group in f.kern_groups:
        font.groups[SIDE[group.side] + group.name] = [
            byid[i] for i in group.members if i in byid
        ]

    def term(k: str, side: Side) -> str | None:
        return SIDE[side] + k[1:] if k.startswith("@") else byid.get(k)

    for key, v in f.kerning.items():
        left, right = key.split("/")
        tl, tr = term(left, "left"), term(right, "right")
        if tl and tr:
            font.kerning[tl, tr] = v

    font.features.text = _compose_ufo_fea(f, byid)

    if include_workspace:
        extra = f.model_dump(
            mode="json",
            exclude={
                "glyphs",
                "kerning",
                "kern_groups",
                "vertical",
                "ligatures",
                "name",
                "units_per_em",
                "features_fea",
                "languagesystems",
                "guidelines",
                "groups",
                "lib",
            },
        )
        font.data["org.fontcel/workspace.json"] = json.dumps(extra).encode()
    return font


def save(pid: str, *, structure: Literal["zip", "package"] = "zip") -> dict[str, Any]:
    project = store.read_document(pid)
    font = make_font(project.family)
    dest = store.home() / "exports" / pid
    dest.mkdir(parents=True, exist_ok=True)
    stem = (
        re.sub(r"[^A-Za-z0-9_-]+", "-", font.info.familyName or "Fontcel").strip("-")
        or "Fontcel"
    )
    if structure == "package":
        path = dest / f"{stem}-r{project.revision}.ufo"
        font.save(path, structure=UFOFileStructure.PACKAGE, overwrite=True)
        total_size = sum(p.stat().st_size for p in path.rglob("*") if p.is_file())
        return {
            "path": str(path),
            "filename": path.name,
            "revision": project.revision,
            "size": total_size,
        }
    path = dest / f"{stem}-r{project.revision}.ufoz"
    with TemporaryDirectory(dir=dest) as tmp:
        tmpfile = Path(tmp) / path.name
        font.save(tmpfile, structure=UFOFileStructure.ZIP)
        os.chmod(tmpfile, 0o644)
        tmpfile.replace(path)
    return {
        "path": str(path),
        "filename": path.name,
        "revision": project.revision,
        "size": path.stat().st_size,
    }


def parse_ufo_features(
    source: str, identifiers: dict[str, str]
) -> tuple[dict[str, str], str, list[tuple[str, str]]]:
    """Extract simple ligatures, languagesystems, and preserve full arbitrary AFDKO FEA."""
    if not source.strip():
        return {}, "", []
    # Strip Fontcel's own auto-generated suffix when re-importing a Fontcel UFO.
    auto_marker = "\n# fontcel:auto\n"
    if auto_marker in source:
        user_part, auto_part = source.split(auto_marker, 1)
    elif source.startswith("# fontcel:auto\n"):
        user_part, auto_part = "", source[len("# fontcel:auto\n") :]
    else:
        user_part, auto_part = source, ""

    ligatures: dict[str, str] = {}
    languagesystems: list[tuple[str, str]] = []

    def _extract_from_text(text: str, *, extract_user_liga: bool) -> str:
        if not text.strip():
            return ""
        try:
            doc = Parser(
                StringIO(text), glyphNames=list(identifiers), followIncludes=False
            ).parse()
        except Exception:
            return text.strip()
        kept_blocks = False
        for stmt in doc.statements:
            if isinstance(stmt, ast.LanguageSystemStatement):
                pair = (stmt.script, stmt.language)
                if pair not in languagesystems:
                    languagesystems.append(pair)
                continue
            if isinstance(stmt, ast.Comment):
                continue
            if (
                isinstance(stmt, ast.FeatureBlock)
                and stmt.name == "liga"
                and extract_user_liga
            ):
                simple_rules: list[tuple[str, str]] = []
                all_simple = True
                for rule in stmt.statements:
                    if isinstance(rule, ast.Comment) or (
                        isinstance(rule, ast.LookupFlagStatement) and rule.value == 8
                    ):
                        continue
                    if (
                        isinstance(rule, ast.LigatureSubstStatement)
                        and not rule.prefix
                        and not rule.suffix
                        and all(
                            isinstance(g, ast.GlyphName) and g.glyph in identifiers
                            for g in rule.glyphs
                        )
                        and rule.replacement in identifiers
                    ):
                        key = "/".join(
                            identifiers[cast(ast.GlyphName, g).glyph]
                            for g in rule.glyphs
                        )
                        simple_rules.append((key, identifiers[rule.replacement]))
                    else:
                        all_simple = False
                        break
                if all_simple and simple_rules:
                    for k, v in simple_rules:
                        ligatures[k] = v
                    continue
            kept_blocks = True
        return text.strip() if kept_blocks else ""

    if auto_part:
        _extract_from_text(auto_part, extract_user_liga=True)
        # Keep the entire user_part verbatim when it contains non-languagesystem rules.
        preserved = _extract_from_text(user_part, extract_user_liga=False)
        return ligatures, preserved, languagesystems

    preserved = _extract_from_text(user_part, extract_user_liga=True)
    return ligatures, preserved, languagesystems


def from_contour(source: UFOContour, role: Literal["outline", "counter"]) -> Contour:
    pts = list(source.points)
    if not pts:
        raise ValueError("UFO contour has no points.")
    is_open = pts[0].type == "move"
    has_qcurve = any(p.type == "qcurve" for p in pts)
    on = [i for i, p in enumerate(pts) if p.type]

    # Handle TrueType all-offcurve quadratic contours (implied midpoint between last and first)
    if not on:
        n = len(pts)
        mid_x = _num((pts[-1].x + pts[0].x) / 2)
        mid_y = _num((pts[-1].y + pts[0].y) / 2)
        return Contour(
            id=identifier(source.identifier),
            role=role,
            open=False,
            curve_type="quadratic",
            points=[
                Point(
                    x=mid_x,
                    y=mid_y,
                    smooth=True,
                    offcurves=[(_num(p.x), _num(p.y)) for p in pts],
                ),
                Point(
                    x=_num((pts[n // 2 - 1].x + pts[n // 2].x) / 2),
                    y=_num((pts[n // 2 - 1].y + pts[n // 2].y) / 2),
                    smooth=True,
                ),
            ],
        )

    points = [
        Point(
            id=identifier(pts[i].identifier),
            x=_num(pts[i].x),
            y=_num(pts[i].y),
            smooth=pts[i].smooth,
        )
        for i in on
    ]
    n_pts = len(pts)
    for j, i in enumerate(on):
        seg_type = pts[i].type
        if seg_type in ("move", "line"):
            continue
        prev_on_idx = on[j - 1]
        if is_open and j == 0:
            continue
        # Collect off-curve points strictly between prev_on_idx and i
        offs: list[tuple[int | float, int | float]] = []
        cursor = (prev_on_idx + 1) % n_pts
        while cursor != i:
            offs.append((_num(pts[cursor].x), _num(pts[cursor].y)))
            cursor = (cursor + 1) % n_pts
        if seg_type == "qcurve":
            if offs:
                points[j].offcurves = offs
        elif seg_type == "curve":
            if len(offs) != 2:
                raise ValueError("A cubic segment needs two control points.")
            prev, p = points[j - 1], points[j]
            if offs[0] != (prev.x, prev.y):
                prev.outgoing = offs[0]
            if offs[1] != (p.x, p.y):
                p.incoming = offs[1]

    return Contour(
        id=identifier(source.identifier),
        role=role,
        open=is_open,
        curve_type="quadratic" if has_qcurve else "cubic",
        points=points,
    )


def identifier(value: str | None) -> str:
    return value if value and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value) else uid()


def read_drawing(src: UFOGlyph, ids: dict[str, str]) -> dict[str, Any]:
    contours: list[Contour] = []
    stored_roles = src.lib.get(NS + "roles", {})
    for c in src.contours:
        role = stored_roles.get(c.identifier)
        editable = from_contour(c, role or "outline")
        for p in editable.points:
            flags = src.lib.get(NS + "handlePresence", {}).get(p.id, [])
            for field, flag in zip(("incoming", "outgoing"), flags, strict=False):
                if flag and getattr(p, field) is None:
                    setattr(p, field, (p.x, p.y))
        if c.identifier in src.lib.get(NS + "reverse", []):
            editable.points = reverse_points(editable.points)
        contours.append(editable)

    missing = [
        i
        for i, c in enumerate(src.contours)
        if c.identifier not in stored_roles and not contours[i].open
    ]
    if missing:
        roles = imported_roles(contours)
        for i in missing:
            contours[i].role = roles[i]

    comps: list[Component] = []
    for c in src.components:
        if c.baseGlyph not in ids:
            continue
        xx, xy, yx, yy, x, y = c.transformation
        attach = src.lib.get(NS + "attachments", {}).get(c.identifier, [None, None])
        comps.append(
            Component(
                id=identifier(c.identifier),
                source=ids[c.baseGlyph],
                x=_num(x),
                y=_num(y),
                xx=float(xx),
                xy=float(xy),
                yx=float(yx),
                yy=float(yy),
                attach_to=attach[0],
                anchor=attach[1],
            )
        )
    out: dict[str, Any] = {
        "advance": max(0, _num(src.width)),
        "contours": contours,
        "components": comps,
        "anchors": [
            Anchor(
                id=identifier(a.identifier),
                name=a.name or "anchor",
                x=_num(a.x),
                y=_num(a.y),
            )
            for a in src.anchors
        ],
        "guidelines": [_read_guideline(gl) for gl in src.guidelines],
    }
    if src.height:
        out["vertical_advance"] = max(0, _num(src.height))
    if "public.verticalOrigin" in src.lib and isinstance(
        src.lib["public.verticalOrigin"], (int, float)
    ):
        out["vertical_origin"] = _num(src.lib["public.verticalOrigin"])
    return out


def _read_face_info(font: Font, base_info: dict[str, Any]) -> dict[str, Any]:
    info: Any = font.info
    sel = set(info.openTypeOS2Selection or ())
    updates: dict[str, Any] = {
        "style": info.styleName,
        "style_map_family": info.styleMapFamilyName,
        "style_map_style": info.styleMapStyleName
        if info.styleMapStyleName in ("regular", "italic", "bold", "bold italic")
        else None,
        "postscript_name": info.postscriptFontName,
        "designer": info.openTypeNameDesigner,
        "designer_url": info.openTypeNameDesignerURL,
        "manufacturer": info.openTypeNameManufacturer,
        "manufacturer_url": info.openTypeNameManufacturerURL,
        "license_text": info.openTypeNameLicense,
        "license_url": info.openTypeNameLicenseURL,
        "description": info.openTypeNameDescription,
        "sample_text": info.openTypeNameSampleText,
        "wws_family": info.openTypeNameWWSFamilyName,
        "wws_style": info.openTypeNameWWSSubfamilyName,
        "copyright": info.copyright,
        "trademark": info.trademark,
        "weight_class": info.openTypeOS2WeightClass,
        "width_class": info.openTypeOS2WidthClass,
        "vendor_id": info.openTypeOS2VendorID,
        "fs_type": _mask_from_bits(info.openTypeOS2Type)
        if info.openTypeOS2Type is not None
        else None,
        "panose": list(info.openTypeOS2Panose)
        if info.openTypeOS2Panose and len(info.openTypeOS2Panose) == 10
        else None,
        "italic_angle": info.italicAngle,
        "is_monospace": info.postscriptIsFixedPitch,
        "line_gap": info.openTypeOS2TypoLineGap,
        "typo_ascender": info.openTypeOS2TypoAscender,
        "typo_descender": info.openTypeOS2TypoDescender,
        "typo_line_gap": info.openTypeOS2TypoLineGap,
        "hhea_ascender": info.openTypeHheaAscender,
        "hhea_descender": info.openTypeHheaDescender,
        "hhea_line_gap": info.openTypeHheaLineGap,
        "win_ascent": info.openTypeOS2WinAscent,
        "win_descent": info.openTypeOS2WinDescent,
        "underline_position": round(info.postscriptUnderlinePosition)
        if info.postscriptUnderlinePosition is not None
        else None,
        "underline_thickness": max(1, round(info.postscriptUnderlineThickness))
        if info.postscriptUnderlineThickness is not None
        else None,
        "strikeout_position": info.openTypeOS2StrikeoutPosition,
        "strikeout_size": info.openTypeOS2StrikeoutSize,
        "subscript_x_size": info.openTypeOS2SubscriptXSize,
        "subscript_y_size": info.openTypeOS2SubscriptYSize,
        "subscript_x_offset": info.openTypeOS2SubscriptXOffset,
        "subscript_y_offset": info.openTypeOS2SubscriptYOffset,
        "superscript_x_size": info.openTypeOS2SuperscriptXSize,
        "superscript_y_size": info.openTypeOS2SuperscriptYSize,
        "superscript_x_offset": info.openTypeOS2SuperscriptXOffset,
        "superscript_y_offset": info.openTypeOS2SuperscriptYOffset,
        "blue_values": [round(v) for v in info.postscriptBlueValues]
        if info.postscriptBlueValues
        else None,
        "other_blues": [round(v) for v in info.postscriptOtherBlues]
        if info.postscriptOtherBlues
        else None,
        "stem_snap_h": [round(v) for v in info.postscriptStemSnapH]
        if info.postscriptStemSnapH
        else None,
        "stem_snap_v": [round(v) for v in info.postscriptStemSnapV]
        if info.postscriptStemSnapV
        else None,
        "version": f"{info.versionMajor or 0}.{info.versionMinor or 0:03d}"
        if info.versionMajor is not None
        else None,
    }
    if info.openTypeOS2Selection is not None:
        updates["use_typo_metrics"] = 7 in sel
        if 9 in sel:
            updates["is_oblique"] = True
    merged = {**base_info, **{k: v for k, v in updates.items() if v is not None}}
    return FaceInfo.model_validate(merged).model_dump()


def decode(path: str | Path) -> Family:
    path = Path(path).expanduser()
    if path.suffix.lower() not in (".ufo", ".ufoz") or not path.exists():
        raise ValueError("Choose a local .ufo directory or .ufoz file.")
    if path.is_file():
        with ZipFile(path) as z:
            infos = z.infolist()
            if len(infos) > 50000 or sum(i.file_size for i in infos) > 256 * 1024**2:
                raise ValueError(
                    "UFO archive exceeds safety limits (256 MiB / 50k entries)."
                )
            for info in infos:
                fp = PurePosixPath(info.filename)
                if (
                    fp.is_absolute()
                    or ".." in fp.parts
                    or "\\" in info.filename
                    or stat.S_ISLNK(info.external_attr >> 16)
                ):
                    raise ValueError("Invalid entry path in UFO archive.")
    with Font.open(path, lazy=False) as font:
        upm = max(16, min(16384, round(font.info.unitsPerEm or 1000)))
        order = list(
            dict.fromkeys([n for n in font.glyphOrder if n in font] + list(font.keys()))
        )
        ids = {n: identifier(font[n].lib.get(NS + "id")) for n in order}
        skip_export = set(font.lib.get("public.skipExportGlyphs") or ())
        ps_names = dict(font.lib.get("public.postscriptNames") or {})

        glyphs: list[Glyph] = []
        for name in order:
            src = font[name]
            codes = list(src.unicodes)
            primary_char = (
                chr(codes[0]) if codes and chr(codes[0]).isprintable() else ""
            )
            generated_flag = bool(src.lib.get(NS + "generatedName"))
            glyph_layers: list[GlyphLayer] = []
            for ufo_layer in font.layers:
                if ufo_layer.name == font.layers.defaultLayer.name:
                    continue
                if name in ufo_layer:
                    ld = read_drawing(ufo_layer[name], ids)
                    glyph_layers.append(
                        GlyphLayer(
                            name=ufo_layer.name,
                            visible=False,
                            contours=ld["contours"],
                            components=ld["components"],
                            anchors=ld["anchors"],
                            guidelines=ld["guidelines"],
                        )
                    )
            extra_lib = {
                k: v
                for k, v in src.lib.items()
                if not any(k.startswith(pref) for pref in _RESERVED_GLYPH_LIB_PREFIXES)
            }
            glyphs.append(
                Glyph(
                    id=ids[name],
                    name=None if (generated_flag and codes) else name,
                    production_name=ps_names.get(name),
                    char=primary_char,
                    unicodes=codes,
                    export=name not in skip_export,
                    note=src.note or "",
                    mark_color=_ufo_color_to_hex(src.lib.get("public.markColor")),
                    layers=glyph_layers,
                    lib=extra_lib,
                    **read_drawing(src, ids),
                )
            )

        kern_groups: list[KernGroup] = []
        plain_groups: dict[str, list[str]] = {}
        for k, members in font.groups.items():
            matched_side: Side | None = None
            for side, prefix in SIDE.items():
                if k.startswith(prefix):
                    matched_side = side
                    kern_groups.append(
                        KernGroup(
                            name=k[len(prefix) :],
                            side=side,
                            members=[ids[n] for n in members if n in ids],
                        )
                    )
                    break
            if matched_side is None:
                plain_groups[k] = [ids[n] for n in members if n in ids]

        def term(k: str, side: Side) -> str | None:
            if k.startswith(SIDE[side]):
                return "@" + k[len(SIDE[side]) :]
            return ids.get(k)

        kern: dict[str, int | float] = {}
        for (a, b), v in font.kerning.items():
            ta, tb = term(a, "left"), term(b, "right")
            if ta and tb:
                kern[f"{ta}/{tb}"] = _num(v)

        ligatures, features_fea, languagesystems = parse_ufo_features(
            font.features.text or "", ids
        )

        extra = json.loads(font.data.get("org.fontcel/workspace.json", b"{}"))
        extra["face_info"] = _read_face_info(font, extra.get("face_info", {}))
        font_lib = {
            k: v
            for k, v in font.lib.items()
            if k not in _RESERVED_FONT_LIB_KEYS and not k.startswith(NS)
        }

        asc = (
            round(font.info.ascender)
            if font.info.ascender is not None
            else round(upm * 0.8)
        )
        desc = (
            round(font.info.descender)
            if font.info.descender is not None
            else -round(upm * 0.2)
        )
        cap = (
            round(font.info.capHeight)
            if font.info.capHeight is not None
            else min(asc, round(upm * 0.72))
        )
        xh = (
            round(font.info.xHeight)
            if font.info.xHeight is not None
            else min(cap, round(upm * 0.52))
        )
        family = Family(
            name=(font.info.familyName or path.stem)[:80],
            units_per_em=upm,
            glyphs=glyphs,
            kern_groups=kern_groups,
            kerning=kern,
            ligatures=ligatures,
            features_fea=features_fea,
            languagesystems=languagesystems,
            guidelines=[_read_guideline(gl) for gl in font.guidelines],
            groups=plain_groups,
            lib=font_lib,
            vertical=VerticalMetrics(
                ascender=max(1, asc),
                descender=min(-1, desc),
                cap_height=max(1, min(asc, cap)),
                x_height=max(1, min(cap, xh)),
            ),
            **extra,
        )
        return family


def register(family: Family) -> dict[str, Any]:
    align_components(family)
    store.init()
    with store.database(True) as db:
        pid = store.insert(db, uid(), family)
    return {
        "project_id": pid,
        "glyph_count": len(family.glyphs),
        "glyphs": len(family.glyphs),
        "name": family.name,
    }


def load(path: str | Path) -> dict[str, Any]:
    return register(decode(path))
