from __future__ import annotations

import copy
import math
import re
from xml.etree import ElementTree as ET

import pathops
from fontTools.misc.transform import Identity, Transform
from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.pens.transformPen import TransformPen
from fontTools.svgLib.path import parse_path
from fontTools.svgLib.path.shapes import PathBuilder
from picosvg.svg import SVG as PicoSVG

from . import sources
from .drawing import bounds, draw_wound, path_contours
from .model import Family, Glyph, ImportSvg, by_id

NUMBER = r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[Ee][+-]?\d+)?"
_SVG_NS = "http://www.w3.org/2000/svg"
_XLINK_NS = "http://www.w3.org/1999/xlink"
_XLINK_HREF = f"{{{_XLINK_NS}}}href"
_MAX_DEPTH = 32
_HIDDEN_VISIBILITY = frozenset({"hidden", "collapse"})
_UNSUPPORTED_TEXT_TAGS = frozenset({"text", "tspan", "textPath"})
_UNSUPPORTED_OTHER_TAGS = frozenset(
    {"image", "foreignObject", "script", "animate", "animateTransform", "set"}
)
_PICO_TRIGGER_TAGS = frozenset({"line", "use", "clipPath", "symbol"})


def numbers(text: str) -> list[float]:
    if re.sub(NUMBER, "", text).strip(" ,\t\r\n"):
        raise ValueError("Invalid SVG numeric expression.")
    values = [float(v) for v in re.findall(NUMBER, text)]
    if not all(math.isfinite(v) for v in values):
        raise ValueError("SVG coordinates must be finite.")
    return values


def matrix(raw: str) -> Transform:
    current = Identity
    while raw.strip(" ,\t\n\r"):
        match = re.match(r"[\s,]*([a-zA-Z]+)\s*\(([^()]*)\)", raw)
        if not match:
            raise ValueError("Invalid SVG transform.")
        fn, body = match.groups()
        args = numbers(body)
        raw = raw[match.end() :]
        if fn == "matrix" and len(args) == 6:
            local = Transform(*args)
        elif fn == "translate" and len(args) in (1, 2):
            local = Identity.translate(*args)
        elif fn == "scale" and len(args) in (1, 2):
            local = Identity.scale(*args)
        elif fn == "rotate" and len(args) in (1, 3):
            x, y = args[1:] or (0, 0)
            local = (
                Identity.translate(x, y).rotate(math.radians(args[0])).translate(-x, -y)
            )
        elif fn in ("skewX", "skewY") and len(args) == 1:
            angle = math.radians(args[0])
            local = Identity.skew(
                angle if fn == "skewX" else 0, angle if fn == "skewY" else 0
            )
        else:
            raise ValueError("Unsupported SVG transform: " + fn)
        current = current.transform(local)
    return current


def _local_tag(node: ET.Element) -> str:
    return node.tag.split("}")[-1]


def _merged_attrs(
    node: ET.Element, inherited: dict[str, str] | None = None
) -> dict[str, str]:
    attrs = dict(inherited) if inherited else {}
    attrs.update(node.attrib)
    for entry in node.get("style", "").split(";"):
        if ":" in entry:
            k, v = entry.split(":", 1)
            attrs[k.strip()] = v.strip()
    return attrs


def _is_active_paint(value: str | None) -> bool:
    if value is None:
        return False
    return value.strip().lower() not in ("", "none")


def _inspect_svg(root: ET.Element) -> bool:
    """Validate unsupported SVG features upfront and return whether picosvg flattening is needed."""
    needs_pico = False

    def scan(node: ET.Element, depth: int) -> None:
        nonlocal needs_pico
        if depth > _MAX_DEPTH:
            raise ValueError("Too many nested SVG groups.")
        tag = _local_tag(node)
        attrs = _merged_attrs(node)

        if tag == "filter" or _is_active_paint(attrs.get("filter")):
            raise ValueError(
                "SVG filters are unsupported; flatten or remove filters before importing."
            )
        if tag == "mask" or _is_active_paint(attrs.get("mask")):
            raise ValueError(
                "SVG masks are unsupported; flatten or convert masks to vector paths before importing."
            )
        if tag == "style":
            raise ValueError(
                "SVG <style> stylesheets are unsupported; inline presentation attributes before importing."
            )
        if tag in _UNSUPPORTED_TEXT_TAGS:
            raise ValueError(
                "SVG <text> elements are unsupported; convert text to outlines before importing."
            )
        if tag in _UNSUPPORTED_OTHER_TAGS:
            raise ValueError(f"Unsupported SVG element: {tag}.")
        if tag == "use":
            href = (node.get("href") or node.get(_XLINK_HREF) or "").strip()
            if href and not href.startswith("#"):
                raise ValueError(
                    "External SVG <use> references are unsupported; only local #id fragments are allowed."
                )

        if (
            tag in _PICO_TRIGGER_TAGS
            or (tag == "svg" and depth > 0)
            or _is_active_paint(attrs.get("stroke"))
            or _is_active_paint(attrs.get("clip-path"))
            or "class" in attrs
        ):
            needs_pico = True

        for child in node:
            scan(child, depth + 1)

    scan(root, 0)
    return needs_pico


def _prune_hidden_visibility(node: ET.Element, inherited_vis: str = "visible") -> bool:
    """Remove elements hidden via `visibility: hidden|collapse` unless overridden on a descendant.

    Returns True if this node should be pruned from its parent.
    """
    tag = _local_tag(node)
    if tag in ("defs", "clipPath", "symbol"):
        return False
    attrs = _merged_attrs(node)
    vis = attrs.get("visibility", inherited_vis).strip().lower() or inherited_vis
    children = list(node)
    if children:
        kept_any = False
        for child in children:
            if _prune_hidden_visibility(child, vis):
                node.remove(child)
            else:
                kept_any = True
        if vis in _HIDDEN_VISIBILITY:
            if not kept_any:
                return True
            # A descendant explicitly set visibility="visible"; clear hidden on container.
            node.attrib.pop("visibility", None)
            if "style" in node.attrib:
                parts = [
                    p
                    for p in node.attrib["style"].split(";")
                    if p.strip() and not p.strip().lower().startswith("visibility:")
                ]
                if parts:
                    node.attrib["style"] = ";".join(parts)
                else:
                    node.attrib.pop("style", None)
        return False
    return vis in _HIDDEN_VISIBILITY


def _prepare_for_picosvg(root: ET.Element) -> str:
    clone = copy.deepcopy(root)
    _prune_hidden_visibility(clone)

    def normalize(node: ET.Element) -> None:
        if "}" not in node.tag:
            node.tag = f"{{{_SVG_NS}}}{node.tag}"
        if _local_tag(node) == "use" and "href" in node.attrib:
            href = node.attrib.pop("href")
            if _XLINK_HREF not in node.attrib:
                node.attrib[_XLINK_HREF] = href
        for child in node:
            normalize(child)

    normalize(clone)
    ET.register_namespace("", _SVG_NS)
    ET.register_namespace("xlink", _XLINK_NS)
    return ET.tostring(clone, encoding="unicode")


def _import_via_picosvg(
    root: ET.Element, view: list[float], scale: float, baseline: float
) -> pathops.Path:
    xml_text = _prepare_for_picosvg(root)
    try:
        pico_str = PicoSVG.fromstring(xml_text).topicosvg().tostring()
    except Exception as exc:
        raise ValueError(f"Could not flatten SVG artwork: {exc}") from exc

    pico_root = ET.fromstring(pico_str)
    pico_view = numbers(pico_root.get("viewBox", ""))
    if view and pico_view and pico_view != view:
        sx = view[2] / pico_view[2]
        sy = view[3] / pico_view[3]
        tx = view[0] - pico_view[0] * sx
        ty = view[1] - pico_view[1] * sy
        remap = Transform(sx, 0, 0, sy, tx, ty)
    else:
        remap = Identity

    to_font = Transform(scale, 0, 0, -scale, 0, scale * baseline).transform(remap)
    total = pathops.Path()
    for node in pico_root.iter():
        if _local_tag(node) != "path":
            continue
        d = node.get("d", "").strip()
        if not d:
            continue
        attrs = _merged_attrs(node)
        if (
            attrs.get("display") == "none"
            or attrs.get("visibility") in _HIDDEN_VISIBILITY
            or attrs.get("opacity") in {"0", "0%"}
            or attrs.get("fill") == "none"
            or attrs.get("fill-opacity") in {"0", "0%"}
        ):
            continue
        part = pathops.Path()
        parse_path(d, TransformPen(part.getPen(), to_font))
        if not len(part):
            continue
        if attrs.get("fill-rule") == "evenodd":
            part.fillType = pathops.FillType.EVEN_ODD
        ink = pathops.simplify(part)
        total = pathops.op(total, ink, pathops.PathOp.UNION) if len(total) else ink
    return total


def _import_direct(root: ET.Element, scale: float, baseline: float) -> pathops.Path:
    total = pathops.Path()

    def visit(
        node: ET.Element, transform: Transform, style: dict[str, str], depth: int
    ) -> None:
        nonlocal total
        if depth > _MAX_DEPTH:
            raise ValueError("Too many nested SVG groups.")
        tag = _local_tag(node)
        if tag in ("title", "desc", "metadata", "defs"):
            return
        attrs = _merged_attrs(node, style)
        if (
            attrs.get("display") == "none"
            or attrs.get("visibility") in _HIDDEN_VISIBILITY
            or attrs.get("opacity") in {"0", "0%"}
        ):
            return
        transform = transform.transform(matrix(node.get("transform", "")))
        if tag in ("svg", "g"):
            carry = {
                k: attrs[k]
                for k in ("fill-rule", "fill", "fill-opacity", "stroke", "visibility")
                if k in attrs
            }
            for child in node:
                visit(child, transform, carry, depth + 1)
            return
        if tag not in ("path", "rect", "polygon", "polyline", "ellipse", "circle"):
            raise ValueError("Unsupported SVG element: " + tag)
        if attrs.get("fill") == "none" or attrs.get("fill-opacity") in {"0", "0%"}:
            return
        builder = PathBuilder()
        clean = ET.Element(
            tag, {k: v for k, v in node.attrib.items() if k != "transform"}
        )
        builder.add_path_from_element(clean)
        part = pathops.Path()
        for data in builder.paths:
            parse_path(data, TransformPen(part.getPen(), transform))
        if not len(part):
            return
        if attrs.get("fill-rule") == "evenodd":
            part.fillType = pathops.FillType.EVEN_ODD
        ink = pathops.simplify(part)
        total = pathops.op(total, ink, pathops.PathOp.UNION) if len(total) else ink

    visit(root, Transform(scale, 0, 0, -scale, 0, scale * baseline), {}, 0)
    return total


def import_art(f: Family, op: ImportSvg) -> None:
    if re.search(r"<!\s*(?:DOCTYPE|ENTITY)", op.svg, re.IGNORECASE):
        raise ValueError("SVG entity declarations are unsupported.")
    root = ET.fromstring(op.svg)
    if _local_tag(root) != "svg":
        raise ValueError("Supply a complete SVG document.")
    view = numbers(root.get("viewBox", ""))
    if view and (len(view) != 4 or min(view[2:]) <= 0):
        raise ValueError("Invalid SVG viewBox.")
    baseline = op.baseline
    if baseline is None:
        if (saved_baseline := root.get("data-fontcel-baseline")) is not None:
            baseline = float(saved_baseline)
        elif view:
            baseline = view[1] + view[3]
        else:
            baseline = float(root.get("height", "0").removesuffix("px"))
    if not math.isfinite(baseline):
        raise ValueError("SVG baseline must be finite.")

    needs_pico = _inspect_svg(root)
    total = (
        _import_via_picosvg(root, view, op.scale, baseline)
        if needs_pico
        else _import_direct(root, op.scale, baseline)
    )
    contours = path_contours(total)
    if not contours:
        raise ValueError("SVG contains no filled outlines.")
    g = (
        sources.get(f, op.glyph, op.source)
        if op.source is not None
        else by_id(f.glyphs, op.glyph)
    )
    g.contours = (g.contours if op.mode == "append" else []) + contours


def svg_text(g: Glyph) -> str:
    pen = SVGPathPen(None)
    for c in g.contours:
        draw_wound(c, TransformPen(pen, (1, 0, 0, -1, 0, 0)))
    left, bottom, right, top = bounds(g)
    view = " ".join(
        f"{v:g}" for v in (left, -top, max(right - left, 1), max(top - bottom, 1))
    )
    root = ET.Element(
        "svg",
        xmlns=_SVG_NS,
        viewBox=view,
        attrib={"data-fontcel-baseline": "0"},
    )
    ET.SubElement(root, "path", d=pen.getCommands(), fill="black")
    return ET.tostring(root, encoding="unicode")
