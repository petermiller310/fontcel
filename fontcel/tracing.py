from __future__ import annotations

import re
from inspect import signature
from io import BytesIO
from xml.etree import ElementTree

import pathops
import vtracer
from fontTools.pens.transformPen import TransformPen
from fontTools.svgLib.path import parse_path
from PIL import Image


def vtrace_path(
    mono: Image.Image,
    sx: float,
    sy: float,
    origin_x: float,
    top_y: float,
    *,
    filter_speckle: int = 2,
    length_threshold: float = 3.5,
    corner_threshold: int | None = None,
    splice_threshold: int | None = None,
) -> pathops.Path:
    buf = BytesIO()
    mono.save(buf, format="PNG")
    kw: dict[str, object] = {
        "img_format": "png",
        "colormode": "binary",
        "mode": "spline",
        "filter_speckle": filter_speckle,
        "length_threshold": length_threshold,
        "path_precision": 2,
    }
    if corner_threshold is not None:
        kw["corner_threshold"] = corner_threshold
    if splice_threshold is not None:
        kw["splice_threshold"] = splice_threshold
    options = signature(vtracer.convert_raw_image_to_svg).bind(buf.getvalue(), **kw)
    options.apply_defaults()
    svg = vtracer.convert_raw_image_to_svg(*options.args)
    result = pathops.Path()
    for path in ElementTree.fromstring(svg).findall("{*}path"):
        translation = re.fullmatch(
            r"translate\(([-.\d]+)[ ,]+([-.\d]+)\)",
            path.get("transform", "translate(0,0)"),
        )
        if translation is None:
            raise ValueError("Unexpected transform in traced outlines.")
        tx, ty = map(float, translation.groups())
        pen = TransformPen(
            result.getPen(),
            (sx, 0, 0, -sy, origin_x + tx * sx, top_y - ty * sy),
        )
        parse_path(path.attrib["d"], pen)
    return pathops.simplify(result)
