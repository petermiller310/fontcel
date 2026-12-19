"""Multi-axis Variable Font (TrueType gvar & CFF2), Static Family, and Designspace 5 engine."""

from __future__ import annotations

import os
import re
import stat
import time
from io import BytesIO
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from typing import Any, Literal, cast
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from fontTools.cu2qu.ufo import fonts_to_quadratic
from fontTools.designspaceLib import (
    AxisDescriptor,
    AxisLabelDescriptor,
    DesignSpaceDocument,
)
from fontTools.otlLib.builder import buildStatTable
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont
from fontTools.varLib import build
from ufoLib2 import Font as UFOFont

from . import masters, sources, store, ufo
from .font import exportable_glyphs, font_bytes
from .model import (
    Axis,
    AxisLabel,
    Family,
    Glyph,
    Master,
    NamedInstance,
    VariationRule,
    VerticalMetrics,
    default_location,
    effective_axes,
    glyph_name,
    production_glyph_name,
)
from .opentype import (
    encode_web_font,
    header,
    resolve_font_timestamp,
    unix_to_mac_timestamp,
)

_WEIGHT_LABELS: dict[int, str] = {
    100: "Thin",
    200: "ExtraLight",
    300: "Light",
    400: "Regular",
    500: "Medium",
    600: "SemiBold",
    700: "Bold",
    800: "ExtraBold",
    900: "Black",
}

_WIDTH_CLASS_TO_PERCENT: dict[int, float] = {
    1: 50.0,
    2: 62.5,
    3: 75.0,
    4: 87.5,
    5: 100.0,
    6: 112.5,
    7: 125.0,
    8: 150.0,
    9: 200.0,
}


def _percent_to_width_class(pct: float) -> int:
    return min(
        _WIDTH_CLASS_TO_PERCENT,
        key=lambda cls: abs(_WIDTH_CLASS_TO_PERCENT[cls] - pct),
    )


def _design_loc(
    axes_by_tag: dict[str, AxisDescriptor], user_loc: dict[str, float]
) -> dict[str, float]:
    out: dict[str, float] = {}
    for tag, ax in axes_by_tag.items():
        ax_name = ax.name or tag
        uval = float(user_loc.get(tag, ax.default or 0.0))
        out[ax_name] = float(ax.map_forward(uval))
    return out


def _user_loc(
    doc: DesignSpaceDocument, design_loc: dict[str, float]
) -> dict[str, float]:
    by_name = {ax.name: ax for ax in doc.axes if ax.name}
    out: dict[str, float] = {}
    for ax in doc.axes:
        if not ax.tag:
            continue
        if ax.name and ax.name in design_loc:
            val = float(ax.map_backward(design_loc[ax.name]))
        else:
            val = float(ax.default or 0.0)
        out[str(ax.tag)] = (
            round(val, 4) if not float(val).is_integer() else float(int(val))
        )
    for name, val in design_loc.items():
        if name in by_name and by_name[name].tag:
            ax = by_name[name]
            uval = float(ax.map_backward(val))
            out[str(ax.tag)] = (
                round(uval, 4) if not float(uval).is_integer() else float(int(uval))
            )
    return out


def _build_axis_labels(axis: Axis, f: Family) -> list[AxisLabel]:
    if axis.labels:
        return list(axis.labels)
    stops: dict[float, str] = {
        float(axis.default): f.face_info.style if axis.tag == "wght" else "Normal"
    }
    for m in f.masters:
        if axis.tag in m.location:
            val = float(m.location[axis.tag])
            if val not in stops:
                stops[val] = (
                    _WEIGHT_LABELS.get(round(val), m.name)
                    if axis.tag == "wght"
                    else m.name
                )
    for inst in f.instances:
        if axis.tag in inst.location:
            val = float(inst.location[axis.tag])
            if val not in stops:
                stops[val] = (
                    _WEIGHT_LABELS.get(round(val), inst.style or inst.name)
                    if axis.tag == "wght"
                    else (inst.style or inst.name)
                )
    labels: list[AxisLabel] = []
    for val in sorted(stops):
        is_def = abs(val - axis.default) < 1e-4
        linked = (
            700.0
            if (
                axis.tag == "wght" and abs(val - 400.0) < 1e-4 and axis.maximum >= 700.0
            )
            else None
        )
        labels.append(
            AxisLabel(
                name=stops[val],
                value=val,
                linked_value=linked,
                elidable=is_def,
            )
        )
    return labels


def document(f: Family) -> DesignSpaceDocument:
    """Build a DesignSpace 5 document for all axes, masters, instances, and rules."""
    if not f.masters:
        raise ValueError("Create a second master first.")
    axes = effective_axes(f)
    if not axes:
        raise ValueError("Family has no variation axes.")

    doc = DesignSpaceDocument()
    doc.rulesProcessingLast = all(r.processing != "first" for r in f.variation_rules)
    axes_by_tag: dict[str, AxisDescriptor] = {}
    for axis in axes:
        labels = _build_axis_labels(axis, f)
        ds_labels = [
            AxisLabelDescriptor(
                name=lb.name,
                userValue=lb.value,
                userMinimum=lb.min_value,
                userMaximum=lb.max_value,
                linkedUserValue=lb.linked_value,
                elidable=lb.elidable,
                olderSibling=lb.older_sibling_font_attribute,
            )
            for lb in labels
        ]
        ax_desc = doc.addAxisDescriptor(
            name=axis.name,
            tag=axis.tag,
            minimum=axis.minimum,
            default=axis.default,
            maximum=axis.maximum,
            hidden=axis.hidden,
            map=list(axis.map),
            axisLabels=ds_labels,
        )
        axes_by_tag[axis.tag] = ax_desc

    def_loc = default_location(f)
    doc.addSourceDescriptor(
        name="foreground",
        filename="sources/master-0.ufo",
        familyName=f.name,
        styleName=f.face_info.style,
        location=_design_loc(axes_by_tag, def_loc),
        copyLib=True,
        copyInfo=True,
        copyGroups=True,
        copyFeatures=True,
    )
    for i, m in enumerate(f.masters, start=1):
        loc = {**def_loc, **m.location}
        doc.addSourceDescriptor(
            name=m.id,
            filename=f"sources/master-{i}.ufo",
            familyName=f.name,
            styleName=m.name,
            location=_design_loc(axes_by_tag, loc),
            layerName=m.layer_name,
        )

    # Named instances: use explicit family.instances if provided, else synthesize from masters
    ps_prefix = re.sub(r"[^A-Za-z0-9-]", "", f.name)[:40] or "Fontcel"

    def _inst_ps(style_name: str, explicit: str = "") -> str:
        if explicit:
            return explicit
        slug = re.sub(r"[^A-Za-z0-9-]", "", style_name)[:22] or "Regular"
        return f"{ps_prefix}-{slug}"

    if f.instances:
        for inst in f.instances:
            loc = {**def_loc, **inst.location}
            st_name = inst.style or inst.name
            doc.addInstanceDescriptor(
                name=inst.name,
                familyName=f.name,
                styleName=st_name,
                postScriptFontName=_inst_ps(st_name, inst.postscript_name),
                location=_design_loc(axes_by_tag, loc),
            )
    else:
        doc.addInstanceDescriptor(
            name=f.face_info.style,
            familyName=f.name,
            styleName=f.face_info.style,
            postScriptFontName=_inst_ps(f.face_info.style),
            location=_design_loc(axes_by_tag, def_loc),
        )
        for m in f.masters:
            if m.sparse:
                continue
            loc = {**def_loc, **m.location}
            doc.addInstanceDescriptor(
                name=m.name,
                familyName=f.name,
                styleName=m.name,
                postScriptFontName=_inst_ps(m.name),
                location=_design_loc(axes_by_tag, loc),
            )

    # Variation rules (`rvrn` / `rclt` FeatureVariations)
    export_names = {g.id: production_glyph_name(g) for g in f.glyphs if g.export}
    for rule in f.variation_rules:
        cond_sets: list[list[dict[str, Any]]] = []
        for cond_set in rule.condition_sets:
            conds: list[dict[str, Any]] = []
            for tag, (lo, hi) in cond_set.items():
                if tag not in axes_by_tag:
                    continue
                ax = axes_by_tag[tag]
                entry: dict[str, Any] = {"name": ax.name}
                if lo is not None:
                    entry["minimum"] = float(ax.map_forward(lo))
                if hi is not None:
                    entry["maximum"] = float(ax.map_forward(hi))
                conds.append(entry)
            if conds:
                cond_sets.append(conds)
        subs = [
            (export_names[src], export_names[dst])
            for src, dst in rule.substitutions.items()
            if src in export_names and dst in export_names
        ]
        if cond_sets and subs:
            doc.addRuleDescriptor(name=rule.name, conditionSets=cond_sets, subs=subs)

    return doc


def _master_family(f: Family, master: Master | None) -> Family:
    """Build a static Family representing either the default master or a given Master."""
    if master is None:
        return f.model_copy(update={"masters": []})
    base_by_id = {g.id: g for g in f.glyphs}
    if master.sparse:
        glyphs: list[Glyph] = []
        for gid, d in master.drawings.items():
            if gid in base_by_id:
                g = base_by_id[gid].model_copy(deep=True)
                sources.assign(g, d)
                glyphs.append(g)
        # Ensure space is present if needed for valid TTFont compilation
        if not any(g.char == " " for g in glyphs):
            sp = next((g for g in f.glyphs if g.char == " "), None)
            if sp is not None:
                glyphs.insert(0, sp.model_copy(deep=True))
    else:
        glyphs = []
        for g in f.glyphs:
            cloned = g.model_copy(deep=True)
            if g.id in master.drawings:
                sources.assign(cloned, master.drawings[g.id])
            glyphs.append(cloned)

    loc = {**default_location(f), **master.location}
    info_updates: dict[str, Any] = {
        "style": master.name,
        "postscript_name": "",
    }
    if "wght" in loc:
        info_updates["weight_class"] = max(1, min(1000, round(loc["wght"])))
    if "wdth" in loc:
        info_updates["width_class"] = _percent_to_width_class(loc["wdth"])
    if master.italic_angle is not None:
        info_updates["italic_angle"] = master.italic_angle
    elif "slnt" in loc:
        info_updates["italic_angle"] = max(-90.0, min(90.0, float(loc["slnt"])))

    return f.model_copy(
        update={
            "masters": [],
            "axes": [],
            "instances": [],
            "variation_rules": [],
            "glyphs": glyphs,
            "vertical": (master.vertical or f.vertical).model_copy(deep=True),
            "kerning": (
                dict(master.kerning)
                if master.kerning is not None
                else ({} if master.sparse else dict(f.kerning))
            ),
            "face_info": f.face_info.model_copy(update=info_updates),
        }
    )


def _master_to_ufo_for_cu2qu(mf: Family) -> UFOFont:
    """Create a minimal UFOFont with exported production glyph names for compatible cu2qu."""
    font = UFOFont()
    font.info.unitsPerEm = mf.units_per_em
    exported = exportable_glyphs(mf)
    byid = {g.id: production_glyph_name(g) for g in exported}
    for g in exported:
        target = font.newGlyph(byid[g.id])
        ufo.write_drawing(g, target, byid)
    return font


def _ufo_to_tt_glyphs(ufo_font: UFOFont) -> dict[str, Any]:
    """Convert a cu2qu-converted UFOFont's glyphs into TTGlyph objects preserving composites."""
    tt_glyphs: dict[str, Any] = {}
    # Simple glyphs first
    for ug in ufo_font:
        if ug.name is None or (ug.components and not ug.contours):
            continue
        pen = TTGlyphPen(None)
        ug.draw(pen)
        tt_glyphs[ug.name] = pen.glyph()
    # Composite glyphs next
    for ug in ufo_font:
        if ug.name is None or not (ug.components and not ug.contours):
            continue
        pen = TTGlyphPen(tt_glyphs)
        for comp in ug.components:
            if comp.baseGlyph in tt_glyphs:
                pen.addComponent(comp.baseGlyph, comp.transformation)
        tt_glyphs[ug.name] = pen.glyph()
    return tt_glyphs


def _build_stat_axes(f: Family) -> list[dict[str, Any]]:
    stat_axes: list[dict[str, Any]] = []
    for axis in effective_axes(f):
        labels = _build_axis_labels(axis, f)
        values: list[dict[str, Any]] = []
        for lb in labels:
            entry: dict[str, Any] = {"name": lb.name, "value": lb.value}
            flags = 0
            if lb.older_sibling_font_attribute:
                flags |= 0x0001
            if lb.elidable:
                flags |= 0x0002
            if flags:
                entry["flags"] = flags
            if lb.linked_value is not None:
                entry["linkedValue"] = lb.linked_value
            if lb.min_value is not None and lb.max_value is not None:
                entry["nominalValue"] = lb.value
                entry["rangeMinValue"] = lb.min_value
                entry["rangeMaxValue"] = lb.max_value
                entry.pop("value", None)
            values.append(entry)
        stat_axes.append({"tag": axis.tag, "name": axis.name, "values": values})
    return stat_axes


def compile_variable(
    f: Family,
    *,
    outline_format: Literal["ttf", "cff2"] = "ttf",
    web_flavor: Literal["woff", "woff2"] | None = None,
    allow_no_variation: bool = False,
    timestamp: int | None = None,
) -> bytes:
    """Compile a multi-axis Variable Font (TrueType gvar or CFF2, optionally WOFF/WOFF2)."""
    if problems := masters.compatibility(f):
        raise ValueError(
            f"Resolve incompatible masters before variable export: {problems[0]}"
        )
    if not f.masters:
        raise ValueError("Create a second master first.")
    if not allow_no_variation:
        var_summary = masters.variation_summary(f)
        if not any(info["has_variation"] for info in var_summary.values()):
            unchanged = ", ".join(f"{m.name!r} (id={m.id!r})" for m in f.masters)
            raise ValueError(
                f"Cannot export variable font: master(s) {unchanged} are identical "
                f"to {f.face_info.style!r} and would produce zero variation. "
                "Edit master drawings via edit_source or run_glyph_script "
                "(font.master(...)) first."
            )
    doc = document(f)
    master_map: dict[str, Master | None] = {"foreground": None}
    for m in f.masters:
        master_map[m.id] = m

    master_families: list[Family] = [
        _master_family(f, master_map.get(src.name or "foreground"))
        for src in doc.sources
    ]
    resolved_ts = resolve_font_timestamp(timestamp)

    if outline_format == "ttf":
        # Convert all masters simultaneously via cu2qu so every contour has compatible quadratic topology!
        master_ufos = [_master_to_ufo_for_cu2qu(mf) for mf in master_families]
        max_err = max(0.5, f.units_per_em / 1000.0)
        fonts_to_quadratic(master_ufos, max_err=max_err, reverse_direction=True)
        for src, mf, mufo in zip(
            doc.sources, master_families, master_ufos, strict=True
        ):
            preconverted = _ufo_to_tt_glyphs(mufo)
            raw = font_bytes(
                mf,
                "ttf",
                remove_overlap=False,
                preserve_composites=True,
                preconverted_tt_glyphs=preconverted,
                timestamp=resolved_ts,
            )
            src.font = TTFont(BytesIO(raw), recalcTimestamp=False)
    else:
        for src, mf in zip(doc.sources, master_families, strict=True):
            raw = font_bytes(mf, "otf", remove_overlap=False, timestamp=resolved_ts)
            src.font = TTFont(BytesIO(raw), recalcTimestamp=False)

    vf, _, _ = build(doc, optimize=True)
    # varLib.build creates a bare STAT with AxisValueCount=0; populate full Fontcel STAT axis values.
    buildStatTable(
        vf,
        _build_stat_axes(f),
        elidedFallbackName=f.face_info.style or "Regular",
        macNames=False,
    )
    # Set nameID 25 (Variations PostScript Name Prefix) for Adobe/macOS variable font compliance.
    ps_prefix = re.sub(r"[^A-Za-z0-9-]", "", f.name)[:40] or "Fontcel"
    vf["name"].setName(ps_prefix, 25, 3, 1, 0x409)
    # Preserve deterministic head timestamps on variable output.
    vf.recalcTimestamp = False
    vf_head = header(vf)
    mac_ts = unix_to_mac_timestamp(resolved_ts)
    vf_head.created = mac_ts
    vf_head.modified = mac_ts
    out = BytesIO()
    vf.save(out)
    sfnt = out.getvalue()
    if web_flavor is not None:
        return encode_web_font(sfnt, web_flavor)
    return sfnt


def _zip_date_time(unix_ts: int) -> tuple[int, int, int, int, int, int]:
    tm = time.gmtime(max(315532800, unix_ts))
    return (tm.tm_year, tm.tm_mon, tm.tm_mday, tm.tm_hour, tm.tm_min, tm.tm_sec)


def export_static_family_bytes(
    f: Family,
    *,
    formats: tuple[Literal["otf", "ttf", "woff2"], ...] = ("otf", "ttf", "woff2"),
    timestamp: int | None = None,
) -> bytes:
    """Compile static OTF/TTF/WOFF2 binaries for all named instances (or master stops) into a ZIP."""
    stem = re.sub(r"[^A-Za-z0-9_-]+", "-", f.name).strip("-") or "Fontcel"
    def_loc = default_location(f)
    resolved_ts = resolve_font_timestamp(timestamp)
    zdt = _zip_date_time(resolved_ts)
    stops: list[tuple[str, dict[str, float], dict[str, Any]]] = []
    if f.instances:
        for inst in f.instances:
            loc = {**def_loc, **inst.location}
            meta: dict[str, Any] = {
                "style": inst.style or inst.name,
                "postscript_name": inst.postscript_name,
            }
            if inst.weight_class is not None:
                meta["weight_class"] = inst.weight_class
            elif "wght" in loc:
                meta["weight_class"] = max(1, min(1000, round(loc["wght"])))
            if inst.width_class is not None:
                meta["width_class"] = inst.width_class
            elif "wdth" in loc:
                meta["width_class"] = _percent_to_width_class(loc["wdth"])
            if inst.italic_angle is not None:
                meta["italic_angle"] = inst.italic_angle
            stops.append((inst.style or inst.name, loc, meta))
    else:
        stops.append((f.face_info.style, def_loc, {}))
        for m in f.masters:
            if m.sparse:
                continue
            loc = {**def_loc, **m.location}
            meta = {"style": m.name, "postscript_name": ""}
            if "wght" in loc:
                meta["weight_class"] = max(1, min(1000, round(loc["wght"])))
            if "wdth" in loc:
                meta["width_class"] = _percent_to_width_class(loc["wdth"])
            if m.italic_angle is not None:
                meta["italic_angle"] = m.italic_angle
            stops.append((m.name, loc, meta))

    buf = BytesIO()
    with ZipFile(buf, "w", ZIP_DEFLATED) as zf:
        for style_name, loc, meta in stops:
            inst_fam = (
                masters.instance_at(f, loc) if f.masters else f.model_copy(deep=True)
            )
            if meta:
                inst_fam.face_info = inst_fam.face_info.model_copy(update=meta)
            slug = re.sub(r"[^A-Za-z0-9_-]+", "", style_name) or "Regular"
            for fmt in formats:
                data = font_bytes(inst_fam, fmt, timestamp=resolved_ts)
                zi = ZipInfo(f"{fmt}/{stem}-{slug}.{fmt}", date_time=zdt)
                zi.compress_type = ZIP_DEFLATED
                zf.writestr(zi, data)
    return buf.getvalue()


def export(
    pid: str,
    variable: bool = False,
    *,
    format: str | None = None,
    timestamp: int | None = None,
) -> dict[str, Any]:
    """Export variable font (OTF/TTF/WOFF2), static family ZIP, or Designspace 5 bundle."""
    project = store.read_document(pid)
    f = project.family
    folder = store.home() / "exports" / pid
    folder.mkdir(parents=True, exist_ok=True)
    stem = re.sub(r"[^A-Za-z0-9_-]+", "-", f.name).strip("-") or "Fontcel"
    rev_ts = (
        timestamp
        if timestamp is not None
        else store.revision_timestamp(pid, project.revision)
    )

    kind = format or ("variable_otf" if variable else "designspace")
    if kind == "variable":
        kind = "variable_otf"

    if kind in ("variable_otf", "variable_ttf", "variable_woff2"):
        outline: Literal["ttf", "cff2"] = "cff2" if kind == "variable_otf" else "ttf"
        flavor: Literal["woff", "woff2"] | None = (
            "woff2" if kind == "variable_woff2" else None
        )
        ext = (
            ".woff2"
            if kind == "variable_woff2"
            else (".ttf" if kind == "variable_ttf" else ".otf")
        )
        name = f"{stem}-r{project.revision}-Variable{ext}"
        data = compile_variable(
            f, outline_format=outline, web_flavor=flavor, timestamp=rev_ts
        )
        path = folder / name
        with TemporaryDirectory(dir=folder) as temp:
            tmp = Path(temp) / name
            tmp.write_bytes(data)
            os.chmod(tmp, 0o644)
            tmp.replace(path)
        return {
            "path": str(path),
            "filename": name,
            "size": path.stat().st_size,
            "revision": project.revision,
        }

    if kind == "static_family":
        name = f"{stem}-r{project.revision}-StaticFamily.zip"
        data = export_static_family_bytes(f, timestamp=rev_ts)
        path = folder / name
        with TemporaryDirectory(dir=folder) as temp:
            tmp = Path(temp) / name
            tmp.write_bytes(data)
            os.chmod(tmp, 0o644)
            tmp.replace(path)
        return {
            "path": str(path),
            "filename": name,
            "size": path.stat().st_size,
            "revision": project.revision,
        }

    # Designspace 5 bundle (.designspace.zip)
    doc = document(f)
    name = f"{stem}-r{project.revision}.designspace.zip"
    master_map: dict[str, Master | None] = {"foreground": None}
    for m in f.masters:
        master_map[m.id] = m
    with TemporaryDirectory(dir=folder) as temp:
        root = Path(temp)
        artifact = root / name
        for src in doc.sources:
            mf = _master_family(f, master_map.get(src.name or "foreground"))
            ufo_path = root / src.filename
            ufo_path.parent.mkdir(exist_ok=True, parents=True)
            font = ufo.make_font(mf, src.styleName, include_workspace=False)
            font.save(ufo_path)
        doc.write(root / "Family.designspace")
        items = [p for p in root.rglob("*") if p.is_file()]
        with ZipFile(artifact, "w", ZIP_DEFLATED) as archive:
            for file in items:
                archive.write(file, file.relative_to(root))
        os.chmod(artifact, 0o644)
        artifact.replace(folder / name)
    path = folder / name
    return {
        "path": str(path),
        "filename": name,
        "size": path.stat().st_size,
        "revision": project.revision,
    }


def _decode_designspace_doc(ds_path: Path, root: Path | None) -> Family:
    doc = DesignSpaceDocument.fromfile(ds_path)
    if not doc.axes:
        raise ValueError("Designspace has no axes.")
    if not doc.sources:
        raise ValueError("Designspace has no master sources.")

    axes: list[Axis] = []
    for ax in doc.axes:
        if not ax.tag or len(ax.tag) != 4:
            raise ValueError(f"Invalid axis tag {ax.tag!r} in designspace.")
        labels = [
            AxisLabel(
                name=lb.name or str(lb.userValue),
                value=float(lb.userValue),
                linked_value=float(lb.linkedUserValue)
                if lb.linkedUserValue is not None
                else None,
                min_value=float(lb.userMinimum) if lb.userMinimum is not None else None,
                max_value=float(lb.userMaximum) if lb.userMaximum is not None else None,
                elidable=bool(lb.elidable),
                older_sibling_font_attribute=bool(lb.olderSibling),
            )
            for lb in (ax.axisLabels or ())
        ]
        axes.append(
            Axis(
                tag=ax.tag,
                name=(ax.name or ax.tag)[:80],
                minimum=float(ax.minimum),
                default=float(ax.default),
                maximum=float(ax.maximum),
                hidden=bool(ax.hidden),
                map=[(float(a), float(b)) for a, b in (ax.map or ())],
                labels=labels,
            )
        )

    def_loc = {a.tag: float(a.default) for a in axes}

    loaded_sources: list[
        tuple[dict[str, float], Any, Family, dict[str, Any] | None]
    ] = []
    for src in doc.sources:
        if not src.path:
            raise ValueError("Missing UFO source path in designspace.")
        p = Path(src.path).resolve()
        if root is not None and not p.is_relative_to(root):
            raise ValueError("Designspace source path escapes archive root.")
        if not p.exists():
            raise ValueError(f"Designspace source UFO not found: {src.filename}")
        u_loc = _user_loc(doc, dict(src.location or {}))
        layer_override: dict[str, Any] | None = None
        fam = ufo.decode(p)
        if src.layerName:
            with UFOFont.open(p, lazy=False) as uf:
                if src.layerName in uf.layers:
                    layer_obj = uf.layers[src.layerName]
                    ids = {glyph_name(g): g.id for g in fam.glyphs}
                    layer_override = {
                        ids[lg.name]: ufo.read_drawing(lg, ids)
                        for lg in layer_obj
                        if lg.name in ids
                    }
        loaded_sources.append((u_loc, src, fam, layer_override))

    # Locate default master: exact match to default axis coordinates (and no layerName)
    default_entry = None
    for entry in loaded_sources:
        u_loc, src, _fam, _lo = entry
        if not src.layerName and all(
            abs(u_loc.get(tag, def_loc[tag]) - def_loc[tag]) < 1e-4 for tag in def_loc
        ):
            default_entry = entry
            break
    if default_entry is None:
        default_entry = loaded_sources[0]

    _, _, base, _ = default_entry
    base.axes = axes
    base.masters = []
    base_by_name = {glyph_name(g): g for g in base.glyphs}
    base_names = set(base_by_name)

    for u_loc, src, mf, layer_override in loaded_sources:
        if src is default_entry[1]:
            continue
        other_by_name = {glyph_name(g): g for g in mf.glyphs}
        id_map = {
            other_by_name[gn].id: base_by_name[gn].id
            for gn in other_by_name
            if gn in base_by_name
        }
        drawings = {}
        is_sparse = bool(layer_override) or not (base_names <= set(other_by_name))
        if layer_override:
            for gid, raw_d in layer_override.items():
                base_g = next((g for g in base.glyphs if g.id == gid), None)
                if base_g is None:
                    continue
                d = sources.SourceDrawing(
                    advance=raw_d["advance"],
                    contours=raw_d["contours"],
                    components=raw_d["components"],
                    anchors=raw_d["anchors"],
                    guidelines=raw_d.get("guidelines", []),
                )
                drawings[base_g.id] = d
        else:
            for g in base.glyphs:
                gn = glyph_name(g)
                if gn not in other_by_name:
                    continue
                other = other_by_name[gn]
                d = sources.capture(other)
                for c, b in zip(d.contours, g.contours, strict=False):
                    c.id = b.id
                    for p, q in zip(c.points, b.points, strict=False):
                        p.id = q.id
                comp_ids = {
                    c.id: b.id for c, b in zip(d.components, g.components, strict=False)
                }
                for c in d.components:
                    c.id = comp_ids.get(c.id, c.id)
                    c.attach_to = comp_ids.get(c.attach_to)
                    if c.source in id_map:
                        c.source = id_map[c.source]
                drawings[g.id] = d

        # Map per-master kerning into base glyph IDs when present and different
        m_kern: dict[str, int | float] | None = None
        if mf.kerning and not is_sparse:
            mapped_kern: dict[str, int | float] = {}
            for k, val in mf.kerning.items():
                l_part, r_part = k.split("/")
                ml = l_part if l_part.startswith("@") else id_map.get(l_part)
                mr = r_part if r_part.startswith("@") else id_map.get(r_part)
                if ml and mr:
                    mapped_kern[f"{ml}/{mr}"] = val
            if mapped_kern != base.kerning:
                m_kern = mapped_kern

        m_vert: VerticalMetrics | None = (
            mf.vertical if (not is_sparse and mf.vertical != base.vertical) else None
        )
        weight = max(1, min(1000, round(u_loc.get("wght", 400.0))))
        m_name = (src.styleName or src.name or f"Master {len(base.masters) + 1}")[:80]
        # Ensure master name doesn't collide with base style or prior masters
        existing_names = {base.face_info.style, *(m.name for m in base.masters)}
        if m_name in existing_names:
            idx = 2
            while f"{m_name} {idx}" in existing_names:
                idx += 1
            m_name = f"{m_name} {idx}"[:80]

        base.masters.append(
            Master(
                id=ufo.identifier(src.name),
                name=m_name,
                weight=weight,
                location=u_loc,
                drawings=drawings,
                sparse=is_sparse,
                vertical=m_vert,
                kerning=m_kern,
                italic_angle=mf.face_info.italic_angle
                if mf.face_info.italic_angle != base.face_info.italic_angle
                else None,
                layer_name=src.layerName,
            )
        )

    # Named instances
    instances: list[NamedInstance] = []
    for inst in doc.instances:
        u_loc = _user_loc(doc, dict(inst.location or {}))
        instances.append(
            NamedInstance(
                name=(inst.name or inst.styleName or "Instance")[:80],
                style=(inst.styleName or inst.name or "")[:80],
                location=u_loc,
                postscript_name=(inst.postScriptFontName or "")[:63]
                if re.fullmatch(r"[A-Za-z0-9_.-]*", inst.postScriptFontName or "")
                else "",
            )
        )
    base.instances = instances

    # Variation rules (`rvrn` / `rclt`)
    by_name_or_prod: dict[str, str] = {}
    for g in base.glyphs:
        by_name_or_prod[glyph_name(g)] = g.id
        by_name_or_prod[production_glyph_name(g)] = g.id
    ax_by_name = {ax.name: ax for ax in doc.axes}
    rules: list[VariationRule] = []
    for r in doc.rules:
        cond_sets: list[dict[str, tuple[float | None, float | None]]] = []
        for cset in r.conditionSets or ():
            mapped: dict[str, tuple[float | None, float | None]] = {}
            for cond in cset:
                ax = ax_by_name.get(cond.get("name", ""))
                if ax is None:
                    continue
                lo = (
                    float(ax.map_backward(cond["minimum"]))
                    if cond.get("minimum") is not None
                    else None
                )
                hi = (
                    float(ax.map_backward(cond["maximum"]))
                    if cond.get("maximum") is not None
                    else None
                )
                mapped[cast(str, ax.tag)] = (lo, hi)
            if mapped:
                cond_sets.append(mapped)
        subs = {
            by_name_or_prod[src]: by_name_or_prod[dst]
            for src, dst in (r.subs or ())
            if src in by_name_or_prod and dst in by_name_or_prod
        }
        if cond_sets and subs:
            rules.append(
                VariationRule(
                    name=(r.name or "rule")[:80],
                    condition_sets=cond_sets,
                    substitutions=subs,
                    processing="last" if doc.rulesProcessingLast else "first",
                )
            )
    base.variation_rules = rules
    return Family.model_validate(base.model_dump())


def import_bundle(path: str | Path) -> dict[str, Any]:
    """Import either an unpacked .designspace file or a .designspace.zip bundle."""
    p = Path(path).expanduser().resolve()
    if p.suffix.lower() == ".designspace" and p.is_file():
        return ufo.register(_decode_designspace_doc(p, None))

    with TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        with ZipFile(p) as archive:
            files = archive.infolist()
            if len(files) > 50000 or sum(f.file_size for f in files) > 512 * 1024**2:
                raise ValueError("Designspace bundle is too large.")
            for file in files:
                fp = PurePosixPath(file.filename)
                if (
                    fp.is_absolute()
                    or ".." in fp.parts
                    or "\\" in file.filename
                    or stat.S_ISLNK(file.external_attr >> 16)
                ):
                    raise ValueError("Invalid bundle path.")
                dest = (root / Path(*fp.parts)).resolve()
                if dest != root and not dest.is_relative_to(root):
                    raise ValueError("Invalid bundle path.")
            archive.extractall(root)
        docs = list(root.rglob("*.designspace"))
        if len(docs) != 1:
            raise ValueError("Choose a bundle containing one designspace.")
        fam = _decode_designspace_doc(docs[0], root)
        return ufo.register(fam)
