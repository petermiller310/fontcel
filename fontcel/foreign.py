"""Pure-Python importers and exporters for Glyphs (.glyphs/.glyphspackage), Babelfont (.babelfont), and Fontra (.fontra).

Provides lossless core interchange without requiring external packages (`glyphsLib`, `babelfont`),
emitting explicit `warnings` whenever source-specific constructs (such as Glyphs smart components
or custom filter plugins) cannot be directly represented.
"""

from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any

from . import store, ufo
from .model import (
    Anchor,
    Axis,
    Component,
    Contour,
    FaceInfo,
    Family,
    Glyph,
    Guideline,
    KernGroup,
    Master,
    NamedInstance,
    Point,
    SourceDrawing,
    VerticalMetrics,
    all_unicodes,
    default_location,
    effective_axes,
    glyph_name,
    readable_glyph_id,
)

# ---------------------------------------------------------------------------
# OpenStep Property List parser & writer (used by .glyphs / .glyphspackage)
# ---------------------------------------------------------------------------

_UNQUOTED_RE = re.compile(r"^[A-Za-z0-9_.$:/-]+$")


def parse_openstep_plist(text: str) -> Any:
    """Parse an OpenStep ASCII property list (Glyphs 2 & Glyphs 3 format)."""
    n = len(text)
    pos = 0

    def skip_ws() -> None:
        nonlocal pos
        while pos < n:
            ch = text[pos]
            if ch in " \t\r\n":
                pos += 1
            elif text.startswith("//", pos):
                nl = text.find("\n", pos)
                pos = n if nl == -1 else nl + 1
            elif text.startswith("/*", pos):
                end = text.find("*/", pos + 2)
                pos = n if end == -1 else end + 2
            else:
                break

    def parse_quoted() -> str:
        nonlocal pos
        pos += 1  # skip opening "
        out: list[str] = []
        while pos < n:
            ch = text[pos]
            pos += 1
            if ch == '"':
                return "".join(out)
            if ch == "\\" and pos < n:
                esc = text[pos]
                pos += 1
                if esc == "n":
                    out.append("\n")
                elif esc == "r":
                    out.append("\r")
                elif esc == "t":
                    out.append("\t")
                elif esc in ('"', "\\"):
                    out.append(esc)
                elif esc in "01234567":
                    oct_digits = esc
                    for _ in range(2):
                        if pos < n and text[pos] in "01234567":
                            oct_digits += text[pos]
                            pos += 1
                        else:
                            break
                    out.append(chr(int(oct_digits, 8)))
                else:
                    out.append(esc)
            else:
                out.append(ch)
        raise ValueError("Unterminated quoted string in OpenStep plist.")

    def parse_atom() -> Any:
        nonlocal pos
        start = pos
        while pos < n and text[pos] not in ' \t\r\n{}()=,;"':
            pos += 1
        token = text[start:pos]
        if not token:
            raise ValueError(
                f"Unexpected character {text[pos : pos + 1]!r} at offset {pos}."
            )
        if re.fullmatch(r"-?\d+", token):
            return int(token)
        if re.fullmatch(r"-?\d+\.\d+", token):
            return float(token)
        return token

    def parse_value() -> Any:
        nonlocal pos
        skip_ws()
        if pos >= n:
            raise ValueError("Unexpected end of OpenStep plist.")
        ch = text[pos]
        if ch == "{":
            pos += 1
            mapping: dict[str, Any] = {}
            while True:
                skip_ws()
                if pos >= n:
                    raise ValueError("Unterminated dictionary in OpenStep plist.")
                if text[pos] == "}":
                    pos += 1
                    return mapping
                key = str(parse_quoted() if text[pos] == '"' else parse_atom())
                skip_ws()
                if pos >= n or text[pos] != "=":
                    raise ValueError(f"Expected '=' after key {key!r} at offset {pos}.")
                pos += 1
                val = parse_value()
                mapping[key] = val
                skip_ws()
                if pos < n and text[pos] == ";":
                    pos += 1
        if ch == "(":
            pos += 1
            items: list[Any] = []
            while True:
                skip_ws()
                if pos >= n:
                    raise ValueError("Unterminated array in OpenStep plist.")
                if text[pos] == ")":
                    pos += 1
                    return items
                items.append(parse_value())
                skip_ws()
                if pos < n and text[pos] == ",":
                    pos += 1
        if ch == '"':
            return parse_quoted()
        return parse_atom()

    return parse_value()


def _plist_str(value: str) -> str:
    if (
        value
        and _UNQUOTED_RE.fullmatch(value)
        and not re.fullmatch(r"-?\d+(\.\d+)?", value)
    ):
        return value
    escaped = (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("\t", "\\t")
    )
    return f'"{escaped}"'


def dump_openstep_plist(obj: Any, indent: int = 0) -> str:
    """Serialize a Python dict/list/primitive into OpenStep ASCII plist format."""
    pad = "  " * indent
    if isinstance(obj, bool):
        return "1" if obj else "0"
    if isinstance(obj, int):
        return str(obj)
    if isinstance(obj, float):
        return (
            str(int(obj)) if obj.is_integer() else f"{obj:.4f}".rstrip("0").rstrip(".")
        )
    if isinstance(obj, str):
        return _plist_str(obj)
    if isinstance(obj, list):
        if not obj:
            return "()"
        if all(not isinstance(x, (dict, list)) for x in obj) and len(obj) <= 6:
            return "(" + ",".join(dump_openstep_plist(x) for x in obj) + ")"
        lines = ["("]
        for i, item in enumerate(obj):
            comma = "," if i < len(obj) - 1 else ""
            lines.append(f"{pad}  {dump_openstep_plist(item, indent + 1)}{comma}")
        lines.append(f"{pad})")
        return "\n".join(lines)
    if isinstance(obj, dict):
        if not obj:
            return "{}"
        lines = ["{"]
        for k, v in obj.items():
            if v is None:
                continue
            lines.append(
                f"{pad}  {_plist_str(str(k))} = {dump_openstep_plist(v, indent + 1)};"
            )
        lines.append(f"{pad}}}")
        return "\n".join(lines)
    return _plist_str(str(obj))


# ---------------------------------------------------------------------------
# Glyphs 3 (.glyphs & .glyphspackage)
# ---------------------------------------------------------------------------


def _num(v: float | int) -> int | float:
    return int(v) if isinstance(v, float) and v.is_integer() else round(v, 4)


def _glyphs_nodes_to_contour(nodes: list[Any], *, closed: bool) -> Contour | None:
    """Convert Glyphs 3 `nodes` (`[x, y, type]` or `'x y TYPE'`) to a Fontcel Contour."""
    parsed: list[tuple[float, float, str, bool]] = []
    for node in nodes:
        if isinstance(node, str):
            parts = node.strip().split()
            if len(parts) < 3:
                continue
            x, y = float(parts[0]), float(parts[1])
            kind = parts[2].lower()
            smooth = len(parts) > 3 and parts[3].upper() == "SMOOTH"
            parsed.append((x, y, kind, smooth))
        elif isinstance(node, list) and len(node) >= 3:
            x, y = float(node[0]), float(node[1])
            kind = str(node[2]).lower()
            smooth = kind.endswith("s")
            if smooth and kind in ("ls", "cs", "qcs"):
                kind = kind[:-1]
            parsed.append((x, y, kind, smooth))
    if not parsed:
        return None
    has_quad = any(k in ("q", "qc", "qcurve") for _, _, k, _ in parsed)
    on_indices = [
        i for i, (_, _, k, _) in enumerate(parsed) if k not in ("o", "offcurve")
    ]
    if not on_indices:
        return None
    points = [
        Point(x=_num(parsed[i][0]), y=_num(parsed[i][1]), smooth=parsed[i][3])
        for i in on_indices
    ]
    n = len(parsed)
    for j, idx in enumerate(on_indices):
        kind = parsed[idx][2]
        if not closed and j == 0:
            continue
        prev_idx = on_indices[j - 1]
        offs: list[tuple[int | float, int | float]] = []
        cursor = (prev_idx + 1) % n
        while cursor != idx:
            offs.append((_num(parsed[cursor][0]), _num(parsed[cursor][1])))
            cursor = (cursor + 1) % n
        if kind in ("c", "curve") and len(offs) == 2:
            prev, cur = points[j - 1], points[j]
            if offs[0] != (prev.x, prev.y):
                prev.outgoing = offs[0]
            if offs[1] != (cur.x, cur.y):
                cur.incoming = offs[1]
        elif kind in ("q", "qc", "qcurve") and offs:
            points[j].offcurves = offs
    if not closed and len(points) < 1:
        return None
    if closed and len(points) < 2:
        return None
    return Contour(
        points=points,
        open=not closed,
        curve_type="quadratic" if has_quad else "cubic",
    )


def _contour_to_glyphs_shape(c: Contour) -> dict[str, Any]:
    nodes: list[list[Any]] = []
    pts = c.points
    for i, p in enumerate(pts):
        if i == 0 and c.open:
            nodes.append([p.x, p.y, "l"])
            continue
        prev = pts[i - 1]
        if c.curve_type == "quadratic":
            offs = list(p.offcurves or [])
            for ox, oy in offs:
                nodes.append([ox, oy, "o"])
            kind = (
                ("qcs" if p.smooth else "qc") if offs else ("ls" if p.smooth else "l")
            )
            nodes.append([p.x, p.y, kind])
        else:
            curved = bool(prev.outgoing or p.incoming)
            if curved:
                h1 = prev.outgoing or (prev.x, prev.y)
                h2 = p.incoming or (p.x, p.y)
                nodes.append([h1[0], h1[1], "o"])
                nodes.append([h2[0], h2[1], "o"])
                nodes.append([p.x, p.y, "cs" if p.smooth else "c"])
            else:
                nodes.append([p.x, p.y, "ls" if p.smooth else "l"])
    return {"closed": 0 if c.open else 1, "nodes": nodes}


def _parse_glyphs_layer(
    layer: dict[str, Any], name_to_id: dict[str, str]
) -> SourceDrawing:
    contours: list[Contour] = []
    components: list[Component] = []
    shapes = layer.get("shapes") or []
    # Glyphs 2 uses separate `paths` and `components`; Glyphs 3 merges both in `shapes`.
    for path in layer.get("paths") or []:
        c = _glyphs_nodes_to_contour(
            path.get("nodes") or [], closed=bool(path.get("closed", 1))
        )
        if c is not None:
            contours.append(c)
    for comp in layer.get("components") or []:
        ref = comp.get("name") or comp.get("ref")
        if ref in name_to_id:
            components.append(_parse_glyphs_component(comp, name_to_id[ref]))
    for shape in shapes:
        if "nodes" in shape:
            c = _glyphs_nodes_to_contour(
                shape.get("nodes") or [], closed=bool(shape.get("closed", 1))
            )
            if c is not None:
                contours.append(c)
        elif "ref" in shape or "name" in shape:
            ref = shape.get("ref") or shape.get("name")
            if ref in name_to_id:
                components.append(_parse_glyphs_component(shape, name_to_id[ref]))

    anchors: list[Anchor] = []
    for anc in layer.get("anchors") or []:
        pos = anc.get("pos") or anc.get("position")
        if isinstance(pos, str):
            m = re.findall(r"-?\d+(?:\.\d+)?", pos)
            ax, ay = (float(m[0]), float(m[1])) if len(m) >= 2 else (0.0, 0.0)
        elif isinstance(pos, list) and len(pos) >= 2:
            ax, ay = float(pos[0]), float(pos[1])
        else:
            ax, ay = 0.0, 0.0
        anchors.append(
            Anchor(name=str(anc.get("name") or "anchor")[:80], x=_num(ax), y=_num(ay))
        )

    guidelines: list[Guideline] = []
    for gl in layer.get("guides") or []:
        pos = gl.get("pos") or [0, 0]
        gx, gy = (
            (float(pos[0]), float(pos[1]))
            if isinstance(pos, list) and len(pos) >= 2
            else (0.0, 0.0)
        )
        guidelines.append(
            Guideline(
                name=str(gl.get("name") or "")[:80],
                x=_num(gx),
                y=_num(gy),
                angle=float(gl.get("angle") or 0.0),
            )
        )

    adv = max(0, _num(float(layer.get("width", 600))))
    v_adv = _num(float(layer["vertWidth"])) if "vertWidth" in layer else None
    v_org = _num(float(layer["vertOrigin"])) if "vertOrigin" in layer else None
    return SourceDrawing(
        advance=adv,
        vertical_advance=v_adv,
        vertical_origin=v_org,
        contours=contours,
        components=components,
        anchors=anchors,
        guidelines=guidelines,
    )


def _parse_glyphs_component(comp: dict[str, Any], source_id: str) -> Component:
    if "transform" in comp and isinstance(comp["transform"], str):
        nums = [float(x) for x in re.findall(r"-?\d+(?:\.\d+)?", comp["transform"])]
        if len(nums) == 6:
            return Component(
                source=source_id,
                xx=nums[0],
                xy=nums[1],
                yx=nums[2],
                yy=nums[3],
                x=_num(nums[4]),
                y=_num(nums[5]),
            )
    pos = comp.get("pos") or [0, 0]
    scale = comp.get("scale") or [1, 1]
    angle = float(comp.get("angle") or 0.0)
    rad = math.radians(angle)
    ca, sa = math.cos(rad), math.sin(rad)
    sx, sy = float(scale[0]), float(scale[1])
    return Component(
        source=source_id,
        x=_num(float(pos[0])),
        y=_num(float(pos[1])),
        xx=round(sx * ca, 6),
        xy=round(-sy * sa, 6),
        yx=round(sx * sa, 6),
        yy=round(sy * ca, 6),
    )


def decode_glyphs(path: str | Path) -> tuple[Family, list[str]]:
    """Decode a Glyphs 2/3 `.glyphs` file or `.glyphspackage` directory into a Family."""
    p = Path(path).expanduser().resolve()
    warnings: list[str] = []
    if p.is_dir() and p.suffix.lower() == ".glyphspackage":
        fi_path = p / "fontinfo.plist"
        if not fi_path.is_file():
            raise ValueError("Invalid .glyphspackage: missing fontinfo.plist.")
        data: dict[str, Any] = parse_openstep_plist(fi_path.read_text("utf-8"))
        glyph_entries: list[dict[str, Any]] = []
        glyphs_dir = p / "glyphs"
        if glyphs_dir.is_dir():
            for gf in sorted(glyphs_dir.glob("*.glyph")):
                glyph_entries.append(parse_openstep_plist(gf.read_text("utf-8")))
        data["glyphs"] = glyph_entries
    elif p.is_file() and p.suffix.lower() == ".glyphs":
        data = parse_openstep_plist(p.read_text("utf-8"))
    else:
        raise ValueError("Choose a local .glyphs file or .glyphspackage directory.")

    fam_name = str(data.get("familyName") or p.stem)[:80]
    upm = max(16, min(16384, round(float(data.get("unitsPerEm", 1000)))))
    ver_maj = int(data.get("versionMajor", 1))
    ver_min = int(data.get("versionMinor", 0))

    raw_axes = data.get("axes") or []
    raw_masters: list[dict[str, Any]] = data.get("fontMaster") or []
    if not raw_masters:
        raw_masters = [{"id": "m0", "name": "Regular", "axesValues": [400]}]

    axes: list[Axis] = []
    if raw_axes:
        for i, ax in enumerate(raw_axes):
            tag = str(ax.get("tag") or "wght")[:4].ljust(4, "X")
            vals = [
                float((m.get("axesValues") or [400] * len(raw_axes))[i])
                for m in raw_masters
                if i < len(m.get("axesValues") or [])
            ] or [400.0]
            axes.append(
                Axis(
                    tag=tag,
                    name=str(ax.get("name") or tag)[:80],
                    minimum=min(vals),
                    default=vals[0],
                    maximum=max(vals),
                    hidden=bool(ax.get("hidden", False)),
                )
            )

    def _master_loc(m: dict[str, Any]) -> dict[str, float]:
        if axes:
            av = m.get("axesValues") or []
            return {
                ax.tag: float(av[i]) if i < len(av) else float(ax.default)
                for i, ax in enumerate(axes)
            }
        return {"wght": float(m.get("weightValue", 400))}

    default_master = raw_masters[0]
    def_master_id = str(default_master.get("id") or "m0")

    raw_glyphs = data.get("glyphs") or []
    if not raw_glyphs:
        raise ValueError("Glyphs source contains no glyphs.")

    name_to_id: dict[str, str] = {}
    used_ids: set[str] = set()
    for rg in raw_glyphs:
        gname = str(rg.get("glyphname") or "glyph")
        uni_raw = rg.get("unicode")
        ch = ""
        if uni_raw is not None:
            cp = int(str(uni_raw), 16) if isinstance(uni_raw, str) else int(uni_raw)
            if chr(cp).isprintable():
                ch = chr(cp)
        gid = readable_glyph_id(ch, gname, used=used_ids)
        used_ids.add(gid)
        name_to_id[gname] = gid

    glyphs: list[Glyph] = []
    master_drawings: dict[str, dict[str, SourceDrawing]] = {
        str(m.get("id") or f"m{i}"): {} for i, m in enumerate(raw_masters[1:], 1)
    }

    left_groups: dict[str, list[str]] = {}
    right_groups: dict[str, list[str]] = {}

    for rg in raw_glyphs:
        gname = str(rg.get("glyphname") or "glyph")
        gid = name_to_id[gname]
        codes: list[int] = []
        uni_raw = rg.get("unicode")
        if uni_raw is not None:
            raw_list = uni_raw if isinstance(uni_raw, list) else [uni_raw]
            for u in raw_list:
                cp = int(str(u), 16) if isinstance(u, str) else int(u)
                if cp not in codes:
                    codes.append(cp)
        primary_char = chr(codes[0]) if codes and chr(codes[0]).isprintable() else ""

        if rg.get("kernLeft"):
            right_groups.setdefault(str(rg["kernLeft"]), []).append(gid)
        if rg.get("kernRight"):
            left_groups.setdefault(str(rg["kernRight"]), []).append(gid)

        layers = rg.get("layers") or []
        base_drawing = SourceDrawing(advance=600)
        for layer in layers:
            lid = str(layer.get("layerId") or layer.get("associatedMasterId") or "")
            drawing = _parse_glyphs_layer(layer, name_to_id)
            if lid == def_master_id or (not lid and layer is layers[0]):
                base_drawing = drawing
            elif lid in master_drawings:
                master_drawings[lid][gid] = drawing

        glyphs.append(
            Glyph(
                id=gid,
                char=primary_char,
                unicodes=codes,
                name=gname,
                export=bool(rg.get("export", 1)),
                note=str(rg.get("note") or ""),
                advance=base_drawing.advance,
                vertical_advance=base_drawing.vertical_advance,
                vertical_origin=base_drawing.vertical_origin,
                contours=base_drawing.contours,
                components=base_drawing.components,
                anchors=base_drawing.anchors,
                guidelines=base_drawing.guidelines,
            )
        )

    kern_groups: list[KernGroup] = [
        KernGroup(name=k[:40], side="left", members=v)
        for k, v in left_groups.items()
        if v
    ] + [
        KernGroup(name=k[:40], side="right", members=v)
        for k, v in right_groups.items()
        if v
    ]

    def _parse_kern_map(raw_kern: dict[str, Any]) -> dict[str, int | float]:
        out: dict[str, int | float] = {}
        for lk, rights in raw_kern.items():
            if not isinstance(rights, dict):
                continue
            l_term = (
                "@" + lk[len("@MMK_L_") :]
                if lk.startswith("@MMK_L_")
                else name_to_id.get(lk)
            )
            if not l_term:
                continue
            for rk, val in rights.items():
                r_term = (
                    "@" + rk[len("@MMK_R_") :]
                    if rk.startswith("@MMK_R_")
                    else name_to_id.get(rk)
                )
                if r_term:
                    out[f"{l_term}/{r_term}"] = _num(float(val))
        return out

    raw_kerning = data.get("kerningLTR") or data.get("kerning") or {}
    base_kerning = _parse_kern_map(raw_kerning.get(def_master_id, {}))

    def _metrics_for(m: dict[str, Any]) -> VerticalMetrics:
        mv = m.get("metricValues") or []
        asc = m.get("ascender")
        desc = m.get("descender")
        cap = m.get("capHeight")
        xh = m.get("xHeight")
        if asc is None and mv and len(mv) >= 4:
            asc = mv[0].get("pos", round(upm * 0.8))
            cap = mv[1].get("pos", round(upm * 0.7))
            xh = mv[2].get("pos", round(upm * 0.5))
            desc = mv[3].get("pos", -round(upm * 0.2))
        a = max(1, round(float(asc if asc is not None else upm * 0.8)))
        d = min(-1, round(float(desc if desc is not None else -upm * 0.2)))
        c = max(1, min(a, round(float(cap if cap is not None else upm * 0.72))))
        x = max(1, min(c, round(float(xh if xh is not None else upm * 0.52))))
        return VerticalMetrics(ascender=a, descender=d, cap_height=c, x_height=x)

    base_vert = _metrics_for(default_master)
    masters_list: list[Master] = []
    for i, m in enumerate(raw_masters[1:], 1):
        mid = str(m.get("id") or f"m{i}")
        mloc = _master_loc(m)
        m_drawings = master_drawings[mid]
        is_sparse = len(m_drawings) < len(glyphs)
        mk = _parse_kern_map(raw_kerning.get(mid, {}))
        mv = _metrics_for(m)
        masters_list.append(
            Master(
                id=ufo.identifier(mid),
                name=str(m.get("name") or f"Master {i}")[:80],
                weight=max(1, min(1000, round(mloc.get("wght", 400.0)))),
                location=mloc,
                drawings=m_drawings,
                sparse=is_sparse,
                vertical=mv if mv != base_vert else None,
                kerning=mk if mk and mk != base_kerning else None,
                italic_angle=float(m["italicAngle"]) if "italicAngle" in m else None,
            )
        )

    instances: list[NamedInstance] = []
    for inst in data.get("instances") or []:
        iloc = _master_loc(inst)
        iname = str(inst.get("name") or "Regular")[:80]
        instances.append(NamedInstance(name=iname, style=iname, location=iloc))

    # Reassemble Glyphs featurePrefixes + features into standard AFDKO FEA
    fea_parts: list[str] = []
    for pref in data.get("featurePrefixes") or []:
        if code := str(pref.get("code") or "").strip():
            fea_parts.append(code)
    for feat in data.get("features") or []:
        tag = str(feat.get("tag") or "").strip()
        code = str(feat.get("code") or "").strip()
        if tag and code and not feat.get("disabled"):
            fea_parts.append(f"feature {tag} {{\n{code}\n}} {tag};")

    if any("smartComponentAxes" in rg or "customParameters" in rg for rg in raw_glyphs):
        warnings.append(
            "Glyphs smart components or customParameters are not directly modeled and were omitted."
        )

    info = FaceInfo(
        style=str(default_master.get("name") or "Regular")[:80],
        version=f"{ver_maj}.{ver_min:03d}",
        italic_angle=float(default_master.get("italicAngle") or 0.0),
    )
    family = Family(
        name=fam_name,
        units_per_em=upm,
        face_info=info,
        vertical=base_vert,
        glyphs=glyphs,
        axes=axes,
        masters=masters_list,
        instances=instances,
        kern_groups=kern_groups,
        kerning=base_kerning,
        features_fea="\n\n".join(fea_parts),
    )
    return family, warnings


def encode_glyphs(f: Family) -> str:
    """Serialize a Family to a Glyphs 3 `.glyphs` OpenStep plist string."""
    axes = effective_axes(f)
    def_loc = default_location(f)
    byid = {g.id: glyph_name(g) for g in f.glyphs}

    left_group_of = {
        m: grp.name for grp in f.kern_groups if grp.side == "left" for m in grp.members
    }
    right_group_of = {
        m: grp.name for grp in f.kern_groups if grp.side == "right" for m in grp.members
    }

    ver_maj, ver_min = map(int, f.face_info.version.split("."))
    master_entries: list[dict[str, Any]] = [
        {
            "id": "m0",
            "name": f.face_info.style,
            "ascender": f.vertical.ascender,
            "capHeight": f.vertical.cap_height,
            "xHeight": f.vertical.x_height,
            "descender": f.vertical.descender,
            "italicAngle": f.face_info.italic_angle,
            "axesValues": [def_loc.get(a.tag, a.default) for a in axes]
            if axes
            else [f.face_info.weight_class],
        }
    ]
    for m in f.masters:
        mv = m.vertical or f.vertical
        mloc = {**def_loc, **m.location}
        master_entries.append(
            {
                "id": m.id,
                "name": m.name,
                "ascender": mv.ascender,
                "capHeight": mv.cap_height,
                "xHeight": mv.x_height,
                "descender": mv.descender,
                "italicAngle": m.italic_angle
                if m.italic_angle is not None
                else f.face_info.italic_angle,
                "axesValues": [mloc.get(a.tag, a.default) for a in axes]
                if axes
                else [m.weight],
            }
        )

    def _encode_layer(layer_id: str, d: Any) -> dict[str, Any]:
        shapes = [_contour_to_glyphs_shape(c) for c in d.contours]
        for comp in d.components:
            if comp.source in byid:
                entry: dict[str, Any] = {
                    "ref": byid[comp.source],
                    "pos": [comp.x, comp.y],
                }
                if not comp.is_translated_only:
                    entry["transform"] = (
                        f"{{{comp.xx}, {comp.xy}, {comp.yx}, {comp.yy}, {comp.x}, {comp.y}}}"
                    )
                shapes.append(entry)
        layer_dict: dict[str, Any] = {
            "layerId": layer_id,
            "width": d.advance,
            "shapes": shapes,
        }
        if d.anchors:
            layer_dict["anchors"] = [
                {"name": a.name, "pos": [a.x, a.y]} for a in d.anchors
            ]
        if getattr(d, "guidelines", None):
            layer_dict["guides"] = [
                {"name": gl.name, "pos": [gl.x, gl.y], "angle": gl.angle}
                for gl in d.guidelines
            ]
        if getattr(d, "vertical_advance", None) is not None:
            layer_dict["vertWidth"] = d.vertical_advance
        if getattr(d, "vertical_origin", None) is not None:
            layer_dict["vertOrigin"] = d.vertical_origin
        return layer_dict

    glyph_entries: list[dict[str, Any]] = []
    for g in f.glyphs:
        layers = [_encode_layer("m0", g)]
        for m in f.masters:
            if g.id in m.drawings:
                layers.append(_encode_layer(m.id, m.drawings[g.id]))
        ge: dict[str, Any] = {
            "glyphname": byid[g.id],
            "layers": layers,
        }
        codes = all_unicodes(g)
        if len(codes) == 1:
            ge["unicode"] = f"{codes[0]:04X}"
        elif len(codes) > 1:
            ge["unicode"] = [f"{cp:04X}" for cp in codes]
        if not g.export:
            ge["export"] = 0
        if g.note:
            ge["note"] = g.note
        if g.id in right_group_of:
            ge["kernLeft"] = right_group_of[g.id]
        if g.id in left_group_of:
            ge["kernRight"] = left_group_of[g.id]
        glyph_entries.append(ge)

    def _encode_kern(
        kern_map: dict[str, int | float],
    ) -> dict[str, dict[str, int | float]]:
        nested: dict[str, dict[str, int | float]] = {}
        for k, v in kern_map.items():
            l_part, r_part = k.split("/")
            lk = "@MMK_L_" + l_part[1:] if l_part.startswith("@") else byid[l_part]
            rk = "@MMK_R_" + r_part[1:] if r_part.startswith("@") else byid[r_part]
            nested.setdefault(lk, {})[rk] = v
        return nested

    kerning_ltr: dict[str, Any] = {}
    if f.kerning:
        kerning_ltr["m0"] = _encode_kern(f.kerning)
    for m in f.masters:
        if m.kerning:
            kerning_ltr[m.id] = _encode_kern(m.kerning)

    doc: dict[str, Any] = {
        ".formatVersion": 3,
        "familyName": f.name,
        "unitsPerEm": f.units_per_em,
        "versionMajor": ver_maj,
        "versionMinor": ver_min,
        "fontMaster": master_entries,
        "glyphs": glyph_entries,
    }
    if axes:
        doc["axes"] = [
            {"name": a.name, "tag": a.tag, "hidden": 1 if a.hidden else 0} for a in axes
        ]
    if f.instances:
        doc["instances"] = [
            {
                "name": inst.style or inst.name,
                "axesValues": [inst.location.get(a.tag, a.default) for a in axes]
                if axes
                else [inst.location.get("wght", 400)],
            }
            for inst in f.instances
        ]
    if kerning_ltr:
        doc["kerningLTR"] = kerning_ltr
    if f.features_fea.strip():
        doc["featurePrefixes"] = [{"name": "Fontcel", "code": f.features_fea.strip()}]
    return dump_openstep_plist(doc) + "\n"


# ---------------------------------------------------------------------------
# Babelfont (.babelfont JSON) & Fontra (.fontra JSON/directory)
# ---------------------------------------------------------------------------


def encode_babelfont(f: Family) -> str:
    """Export a Family as a Babelfont JSON document."""
    axes = effective_axes(f)
    def_loc = default_location(f)
    byid = {g.id: glyph_name(g) for g in f.glyphs}
    ver_maj, ver_min = map(int, f.face_info.version.split("."))

    def _layer_dict(master_id: str, d: Any) -> dict[str, Any]:
        shapes: list[dict[str, Any]] = []
        for c in d.contours:
            nodes = []
            pts = c.points
            for i, p in enumerate(pts):
                prev = pts[i - 1]
                if i > 0 or not c.open:
                    if c.curve_type == "quadratic" and p.offcurves:
                        for ox, oy in p.offcurves:
                            nodes.append([ox, oy, "o"])
                        nodes.append([p.x, p.y, "q" + ("s" if p.smooth else "")])
                        continue
                    if prev.outgoing or p.incoming:
                        h1 = prev.outgoing or (prev.x, prev.y)
                        h2 = p.incoming or (p.x, p.y)
                        nodes.append([h1[0], h1[1], "o"])
                        nodes.append([h2[0], h2[1], "o"])
                        nodes.append([p.x, p.y, "c" + ("s" if p.smooth else "")])
                        continue
                nodes.append([p.x, p.y, "l" + ("s" if p.smooth else "")])
            shapes.append({"closed": not c.open, "nodes": nodes})
        for comp in d.components:
            if comp.source in byid:
                shapes.append(
                    {
                        "reference": byid[comp.source],
                        "transform": [
                            comp.xx,
                            comp.xy,
                            comp.yx,
                            comp.yy,
                            comp.x,
                            comp.y,
                        ],
                    }
                )
        return {
            "master": master_id,
            "width": d.advance,
            "shapes": shapes,
            "anchors": [{"name": a.name, "x": a.x, "y": a.y} for a in d.anchors],
        }

    masters_json = [
        {
            "id": "m0",
            "name": {"dflt": f.face_info.style},
            "location": def_loc,
            "metrics": {
                "ascender": f.vertical.ascender,
                "descender": f.vertical.descender,
                "capHeight": f.vertical.cap_height,
                "xHeight": f.vertical.x_height,
            },
            "kerning": dict(f.kerning),
        },
        *[
            {
                "id": m.id,
                "name": {"dflt": m.name},
                "location": {**def_loc, **m.location},
                "metrics": {
                    "ascender": (m.vertical or f.vertical).ascender,
                    "descender": (m.vertical or f.vertical).descender,
                    "capHeight": (m.vertical or f.vertical).cap_height,
                    "xHeight": (m.vertical or f.vertical).x_height,
                },
                "kerning": dict(m.kerning or {}),
            }
            for m in f.masters
        ],
    ]
    payload = {
        "upm": f.units_per_em,
        "version": [ver_maj, ver_min],
        "names": {"familyName": {"dflt": f.name}},
        "axes": [
            {
                "tag": a.tag,
                "name": {"dflt": a.name},
                "min": a.minimum,
                "default": a.default,
                "max": a.maximum,
                "map": [list(pair) for pair in a.map],
            }
            for a in axes
        ],
        "masters": masters_json,
        "instances": [
            {
                "name": {"dflt": inst.style or inst.name},
                "location": inst.location,
            }
            for inst in f.instances
        ],
        "glyphs": [
            {
                "name": byid[g.id],
                "codepoints": all_unicodes(g),
                "exported": g.export,
                "layers": [
                    _layer_dict("m0", g),
                    *[
                        _layer_dict(m.id, m.drawings[g.id])
                        for m in f.masters
                        if g.id in m.drawings
                    ],
                ],
            }
            for g in f.glyphs
        ],
        "features": f.features_fea,
    }
    return json.dumps(payload, indent=2) + "\n"


def decode_babelfont(path: str | Path) -> tuple[Family, list[str]]:
    """Decode a `.babelfont` JSON source into a Family."""
    p = Path(path).expanduser().resolve()
    raw = json.loads(p.read_text("utf-8"))
    warnings: list[str] = []
    upm = max(16, min(16384, round(float(raw.get("upm", 1000)))))
    names_obj = raw.get("names") or {}
    fn = names_obj.get("familyName", p.stem)
    fam_name = str(
        fn.get("dflt", next(iter(fn.values()), p.stem)) if isinstance(fn, dict) else fn
    )[:80]

    axes = [
        Axis(
            tag=str(a["tag"])[:4],
            name=str(
                a["name"].get("dflt", a["tag"])
                if isinstance(a.get("name"), dict)
                else a.get("name", a["tag"])
            )[:80],
            minimum=float(a["min"]),
            default=float(a["default"]),
            maximum=float(a["max"]),
            map=[(float(x), float(y)) for x, y in (a.get("map") or [])],
        )
        for a in (raw.get("axes") or [])
    ]

    raw_masters: list[dict[str, Any]] = raw.get("masters") or [
        {"id": "m0", "name": {"dflt": "Regular"}, "location": {"wght": 400}}
    ]
    def_id = str(raw_masters[0].get("id") or "m0")
    raw_glyphs = raw.get("glyphs") or []
    if not raw_glyphs:
        raise ValueError("Babelfont file contains no glyphs.")

    name_to_id: dict[str, str] = {}
    used_ids: set[str] = set()
    for rg in raw_glyphs:
        gn = str(rg["name"])
        cps = [int(c) for c in (rg.get("codepoints") or [])]
        ch = chr(cps[0]) if cps and chr(cps[0]).isprintable() else ""
        gid = readable_glyph_id(ch, gn, used=used_ids)
        used_ids.add(gid)
        name_to_id[gn] = gid

    def _parse_bf_layer(layer: dict[str, Any]) -> SourceDrawing:
        contours: list[Contour] = []
        components: list[Component] = []
        for shape in layer.get("shapes") or []:
            if "nodes" in shape:
                c = _glyphs_nodes_to_contour(
                    shape["nodes"], closed=bool(shape.get("closed", True))
                )
                if c is not None:
                    contours.append(c)
            elif "reference" in shape and shape["reference"] in name_to_id:
                t = shape.get("transform") or [1, 0, 0, 1, 0, 0]
                components.append(
                    Component(
                        source=name_to_id[shape["reference"]],
                        xx=float(t[0]),
                        xy=float(t[1]),
                        yx=float(t[2]),
                        yy=float(t[3]),
                        x=_num(float(t[4])),
                        y=_num(float(t[5])),
                    )
                )
        anchors = [
            Anchor(
                name=str(a.get("name") or "anchor")[:80],
                x=_num(float(a["x"])),
                y=_num(float(a["y"])),
            )
            for a in (layer.get("anchors") or [])
        ]
        return SourceDrawing(
            advance=max(0, _num(float(layer.get("width", 600)))),
            contours=contours,
            components=components,
            anchors=anchors,
        )

    glyphs: list[Glyph] = []
    master_drawings: dict[str, dict[str, SourceDrawing]] = {
        str(m["id"]): {} for m in raw_masters[1:]
    }
    for rg in raw_glyphs:
        gn = str(rg["name"])
        gid = name_to_id[gn]
        cps = [int(c) for c in (rg.get("codepoints") or [])]
        ch = chr(cps[0]) if cps and chr(cps[0]).isprintable() else ""
        base_d = SourceDrawing(advance=600)
        for layer in rg.get("layers") or []:
            mid = str(layer.get("master") or "")
            d = _parse_bf_layer(layer)
            if mid == def_id:
                base_d = d
            elif mid in master_drawings:
                master_drawings[mid][gid] = d
        glyphs.append(
            Glyph(
                id=gid,
                char=ch,
                unicodes=cps,
                name=gn,
                export=bool(rg.get("exported", True)),
                advance=base_d.advance,
                contours=base_d.contours,
                components=base_d.components,
                anchors=base_d.anchors,
            )
        )

    def _m_vert(m: dict[str, Any]) -> VerticalMetrics:
        met = m.get("metrics") or {}
        a = max(1, round(float(met.get("ascender", upm * 0.8))))
        d = min(-1, round(float(met.get("descender", -upm * 0.2))))
        c = max(1, min(a, round(float(met.get("capHeight", upm * 0.72)))))
        x = max(1, min(c, round(float(met.get("xHeight", upm * 0.52)))))
        return VerticalMetrics(ascender=a, descender=d, cap_height=c, x_height=x)

    base_vert = _m_vert(raw_masters[0])
    masters_list: list[Master] = []
    for i, m in enumerate(raw_masters[1:], 1):
        mid = str(m["id"])
        mname = m.get("name", f"Master {i}")
        if isinstance(mname, dict):
            mname = mname.get("dflt", f"Master {i}")
        mloc = {k: float(v) for k, v in (m.get("location") or {}).items()}
        md = master_drawings[mid]
        mv = _m_vert(m)
        masters_list.append(
            Master(
                id=ufo.identifier(mid),
                name=str(mname)[:80],
                weight=max(1, min(1000, round(mloc.get("wght", 400.0)))),
                location=mloc,
                drawings=md,
                sparse=len(md) < len(glyphs),
                vertical=mv if mv != base_vert else None,
            )
        )

    instances = [
        NamedInstance(
            name=str(
                inst["name"].get("dflt", "Instance")
                if isinstance(inst.get("name"), dict)
                else inst.get("name", "Instance")
            )[:80],
            style=str(
                inst["name"].get("dflt", "Instance")
                if isinstance(inst.get("name"), dict)
                else inst.get("name", "Instance")
            )[:80],
            location={k: float(v) for k, v in (inst.get("location") or {}).items()},
        )
        for inst in (raw.get("instances") or [])
    ]

    ver = raw.get("version") or [1, 0]
    info = FaceInfo(version=f"{int(ver[0])}.{int(ver[1]):03d}")
    family = Family(
        name=fam_name,
        units_per_em=upm,
        face_info=info,
        vertical=base_vert,
        glyphs=glyphs,
        axes=axes,
        masters=masters_list,
        instances=instances,
        features_fea=str(raw.get("features") or ""),
    )
    return family, warnings


def decode_fontra(path: str | Path) -> tuple[Family, list[str]]:
    """Decode a `.fontra` directory package (`font-data.json` + `glyphs/*.json`)."""
    p = Path(path).expanduser().resolve()
    if p.is_dir() and (p / "font-data.json").is_file():
        meta = json.loads((p / "font-data.json").read_text("utf-8"))
        glyph_files = (
            sorted((p / "glyphs").glob("*.json")) if (p / "glyphs").is_dir() else []
        )
    else:
        raise ValueError(
            "Choose a local .fontra package directory containing font-data.json."
        )

    upm = max(16, min(16384, round(float(meta.get("unitsPerEm", 1000)))))
    fam_name = p.stem[:80]
    axes = [
        Axis(
            tag=str(a["tag"])[:4],
            name=str(a.get("name") or a["tag"])[:80],
            minimum=float(a["minValue"]),
            default=float(a["defaultValue"]),
            maximum=float(a["maxValue"]),
            hidden=bool(a.get("hidden", False)),
        )
        for a in (meta.get("axes", {}).get("axes") or [])
    ]

    glyph_map = meta.get("glyphMap") or {}
    glyphs: list[Glyph] = []
    used_ids: set[str] = set()
    for gf in glyph_files:
        gdata = json.loads(gf.read_text("utf-8"))
        gn = str(gdata.get("name") or gf.stem)
        cps = [int(c) for c in (glyph_map.get(gn) or [])]
        ch = chr(cps[0]) if cps and chr(cps[0]).isprintable() else ""
        gid = readable_glyph_id(ch, gn, used=used_ids)
        used_ids.add(gid)
        layers = gdata.get("layers") or {}
        first_layer = next(iter(layers.values()), {}).get("glyph", {})
        adv = max(0, _num(float(first_layer.get("xAdvance", 600))))
        contours: list[Contour] = []
        path_obj = first_layer.get("path") or {}
        coords = path_obj.get("coordinates") or []
        pt_types = path_obj.get("pointTypes") or []
        c_info = path_obj.get("contourInfo") or []
        start = 0
        for ci in c_info:
            end = int(ci["endPoint"]) + 1
            closed = bool(ci.get("isClosed", True))
            nodes = []
            for idx in range(start, end):
                x, y = coords[idx * 2], coords[idx * 2 + 1]
                pt_flag = int(pt_types[idx]) if idx < len(pt_types) else 0
                is_off = bool(pt_flag & 0x01)
                is_quad = bool(pt_flag & 0x02)
                is_smooth = bool(pt_flag & 0x08)
                if is_off:
                    kind = "o"
                elif is_quad:
                    kind = "qcs" if is_smooth else "qc"
                else:
                    kind = "cs" if is_smooth else "c"
                nodes.append([x, y, kind])
            c = _glyphs_nodes_to_contour(nodes, closed=closed)
            if c is not None:
                contours.append(c)
            start = end
        glyphs.append(
            Glyph(
                id=gid,
                char=ch,
                unicodes=cps,
                name=gn,
                advance=adv,
                contours=contours,
            )
        )
    if not glyphs:
        raise ValueError("Fontra package contains no glyphs.")
    family = Family(
        name=fam_name,
        units_per_em=upm,
        glyphs=glyphs,
        axes=axes,
    )
    return family, ["Fontra package imported (default layer outlines and axes)."]


def save(pid: str, fmt: str) -> dict[str, Any]:
    """Export project to `.glyphs` or `.babelfont` in the project exports folder."""
    project = store.read_document(pid)
    f = project.family
    dest = store.home() / "exports" / pid
    dest.mkdir(parents=True, exist_ok=True)
    stem = re.sub(r"[^A-Za-z0-9_-]+", "-", f.name).strip("-") or "Fontcel"
    if fmt == "glyphs":
        filename = f"{stem}-r{project.revision}.glyphs"
        content = encode_glyphs(f)
    elif fmt == "babelfont":
        filename = f"{stem}-r{project.revision}.babelfont"
        content = encode_babelfont(f)
    else:
        raise ValueError(f"Unsupported foreign export format {fmt!r}.")
    path = dest / filename
    path.write_text(content, encoding="utf-8")
    return {
        "path": str(path),
        "filename": filename,
        "size": path.stat().st_size,
        "revision": project.revision,
    }


def load(path: str | Path) -> dict[str, Any]:
    """Import `.glyphs`, `.glyphspackage`, `.babelfont`, or `.fontra` into a new project."""
    p = Path(path).expanduser().resolve()
    suf = p.suffix.lower()
    if suf in (".glyphs", ".glyphspackage"):
        family, warnings = decode_glyphs(p)
    elif suf == ".babelfont":
        family, warnings = decode_babelfont(p)
    elif suf == ".fontra":
        family, warnings = decode_fontra(p)
    else:
        raise ValueError(f"Unsupported font source format: {p.suffix!r}.")
    result = ufo.register(family)
    if warnings:
        result["warnings"] = warnings
    return result
