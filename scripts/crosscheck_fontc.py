#!/usr/bin/env python3
"""Targeted dev/CI cross-check comparing Fontcel exports against Google Fonts `fontc`.

Strictly a development and CI verification harness — `fontc` is NOT a runtime
dependency of Fontcel. Compiles representative static (UFO 3) and variable
(Designspace 5) Fontcel exports with both Fontcel and `fontc`, validates both
outputs (including OTS), and classifies differences into expected/benign
compiler conventions vs. actionable discrepancies.

Usage:
    .venv/bin/python scripts/crosscheck_fontc.py [--fontc /path/to/fontc] [--json]
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from io import BytesIO
from pathlib import Path
from typing import Any

import uharfbuzz as hb
from fontTools.pens.boundsPen import BoundsPen
from fontTools.ttLib import TTFont
from PIL import Image, ImageDraw, ImageFont

from fontcel import designspace, font as fc_font, sample, sources, store, ufo, validate
from fontcel.model import (
    Anchor,
    Axis,
    AxisLabel,
    Component,
    Contour,
    FaceInfo,
    Family,
    Glyph,
    KernGroup,
    Master,
    NamedInstance,
    Point,
    SourceDrawing,
    VariationRule,
    VerticalMetrics,
)


def find_fontc(explicit: str | None = None) -> str | None:
    """Locate an installed `fontc` binary (CLI arg > FONTC_BIN > PATH > ~/.cargo/bin)."""
    for candidate_str in (explicit, os.environ.get("FONTC_BIN", "").strip() or None):
        if candidate_str:
            cand = Path(candidate_str).expanduser()
            if cand.is_file() and os.access(cand, os.X_OK):
                return str(cand)
    if found := shutil.which("fontc"):
        return found
    cargo_bin = Path.home() / ".cargo" / "bin" / "fontc"
    if cargo_bin.is_file() and os.access(cargo_bin, os.X_OK):
        return str(cargo_bin)
    return None


def _rect(x0: float, y0: float, x1: float, y1: float) -> Contour:
    return Contour(
        points=[
            Point(x=x0, y=y0),
            Point(x=x0, y=y1),
            Point(x=x1, y=y1),
            Point(x=x1, y=y0),
        ]
    )


def _curved_o(x0: float, y0: float, x1: float, y1: float) -> Contour:
    mx = (x0 + x1) / 2
    my = (y0 + y1) / 2
    rx = (x1 - x0) / 2
    ry = (y1 - y0) / 2
    k = 0.5522
    return Contour(
        points=[
            Point(
                x=mx,
                y=y0,
                smooth=True,
                incoming=(mx + rx * k, y0),
                outgoing=(mx - rx * k, y0),
            ),
            Point(
                x=x0,
                y=my,
                smooth=True,
                incoming=(x0, my - ry * k),
                outgoing=(x0, my + ry * k),
            ),
            Point(
                x=mx,
                y=y1,
                smooth=True,
                incoming=(mx - rx * k, y1),
                outgoing=(mx + rx * k, y1),
            ),
            Point(
                x=x1,
                y=my,
                smooth=True,
                incoming=(x1, my + ry * k),
                outgoing=(x1, my - ry * k),
            ),
        ]
    )


def build_rich_static_family() -> Family:
    """Build a representative static Latin family with marks, composites, kerning, and ligatures."""
    return Family(
        name="CrossCheck Sans",
        units_per_em=1000,
        vertical=VerticalMetrics(
            ascender=800, descender=-200, cap_height=700, x_height=500
        ),
        face_info=FaceInfo(
            style="Regular",
            weight_class=400,
            width_class=5,
            vendor_id="FCL1",
            version="1.020",
            copyright="Copyright 2026 Fontcel",
            designer="Fontcel Team",
            manufacturer="Fontcel Foundry",
            license_text="OFL-1.1",
            line_gap=100,
            underline_position=-100,
            underline_thickness=50,
        ),
        glyphs=[
            Glyph(id="space", char=" ", name="space", advance=260),
            Glyph(
                id="A",
                char="A",
                advance=640,
                contours=[
                    _rect(60, 0, 160, 700),
                    _rect(480, 0, 580, 700),
                    _rect(160, 260, 480, 350),
                    _rect(160, 610, 480, 700),
                ],
                anchors=[Anchor(name="top", x=320, y=720)],
            ),
            Glyph(
                id="V",
                char="V",
                advance=640,
                contours=[
                    _rect(60, 0, 160, 700),
                    _rect(480, 0, 580, 700),
                    _rect(160, 0, 480, 100),
                ],
            ),
            Glyph(
                id="O",
                char="O",
                advance=680,
                contours=[_curved_o(60, 0, 620, 700)],
            ),
            Glyph(
                id="f",
                char="f",
                advance=380,
                contours=[
                    _rect(80, 0, 180, 720),
                    _rect(40, 460, 320, 540),
                    _rect(180, 640, 340, 720),
                ],
            ),
            Glyph(
                id="i",
                char="i",
                advance=280,
                contours=[_rect(90, 0, 190, 500), _rect(90, 580, 190, 680)],
            ),
            Glyph(
                id="f_i",
                name="f_i",
                advance=620,
                contours=[
                    _rect(80, 0, 180, 720),
                    _rect(40, 460, 320, 540),
                    _rect(420, 0, 520, 500),
                    _rect(180, 640, 520, 720),
                ],
            ),
            Glyph(
                id="acutecomb",
                char="\u0301",
                name="acutecomb",
                advance=0,
                category="mark",
                contours=[_rect(-50, 560, 50, 680)],
                anchors=[Anchor(name="_top", x=0, y=540)],
            ),
            Glyph(
                id="Aacute",
                char="\u00c1",
                name="Aacute",
                advance=640,
                components=[
                    Component(source="A", x=0, y=0),
                    Component(source="acutecomb", x=320, y=180),
                ],
            ),
        ],
        kern_groups=[
            KernGroup(name="A_left", side="left", members=["A", "Aacute"]),
        ],
        kerning={"@A_left/V": -60, "A/O": -25},
        ligatures={"f/i": "f_i"},
    )


def build_two_axis_variable_family() -> Family:
    """Build a 2-axis (wght + wdth) variable family with avar, STAT, rvrn, sparse master, and variable kerning."""
    g_space = Glyph(id="space", char=" ", advance=260)
    g_H = Glyph(id="H", char="H", advance=640, contours=[_rect(60, 0, 580, 720)])
    g_O = Glyph(id="O", char="O", advance=660, contours=[_curved_o(60, 0, 600, 720)])
    g_A = Glyph(id="A", char="A", advance=640, contours=[_rect(50, 0, 590, 720)])
    g_V = Glyph(id="V", char="V", advance=640, contours=[_rect(50, 0, 590, 720)])
    g_dollar = Glyph(
        id="dollar", char="$", advance=600, contours=[_rect(100, -40, 500, 760)]
    )
    g_dollar_heavy = Glyph(
        id="dollar_heavy",
        name="dollar.heavy",
        advance=620,
        contours=[_rect(80, 0, 540, 720)],
    )
    base_glyphs = [g_space, g_H, g_O, g_A, g_V, g_dollar, g_dollar_heavy]

    def _scaled_drawings(sx: float, bold_dx: float) -> dict[str, SourceDrawing]:
        out: dict[str, SourceDrawing] = {}
        for g in base_glyphs:
            d = sources.capture(g)
            d.advance = round(g.advance * sx + bold_dx)
            for c in d.contours:
                for p in c.points:
                    p.x = round(p.x * sx + (bold_dx if p.x > 300 else 0))
                    if p.incoming:
                        p.incoming = (
                            round(
                                p.incoming[0] * sx
                                + (bold_dx if p.incoming[0] > 300 else 0)
                            ),
                            p.incoming[1],
                        )
                    if p.outgoing:
                        p.outgoing = (
                            round(
                                p.outgoing[0] * sx
                                + (bold_dx if p.outgoing[0] > 300 else 0)
                            ),
                            p.outgoing[1],
                        )
            out[g.id] = d
        return out

    medium_o = sources.capture(g_O)
    medium_o.advance = 710
    for c in medium_o.contours:
        for p in c.points:
            if p.x > 300:
                p.x += 50

    return Family(
        name="VarSans",
        units_per_em=1000,
        vertical=VerticalMetrics(
            ascender=800, descender=-200, cap_height=720, x_height=520
        ),
        face_info=FaceInfo(
            style="Regular",
            weight_class=400,
            width_class=5,
            vendor_id="FCL1",
            version="1.000",
            copyright="Copyright 2026 Fontcel",
            license_text="OFL-1.1",
            underline_position=-100,
            underline_thickness=50,
        ),
        axes=[
            Axis(
                tag="wght",
                name="Weight",
                minimum=400,
                default=400,
                maximum=700,
                map=[(400, 0), (550, 40), (700, 100)],
                labels=[
                    AxisLabel(
                        name="Regular",
                        value=400,
                        elidable=True,
                        linked_value=700,
                    ),
                    AxisLabel(name="Bold", value=700),
                ],
            ),
            Axis(
                tag="wdth",
                name="Width",
                minimum=75,
                default=100,
                maximum=100,
                labels=[
                    AxisLabel(name="Condensed", value=75),
                    AxisLabel(name="Normal", value=100, elidable=True),
                ],
            ),
        ],
        glyphs=base_glyphs,
        kerning={"A/V": -50},
        masters=[
            Master(
                id="bold",
                name="Bold",
                weight=700,
                location={"wght": 700, "wdth": 100},
                drawings=_scaled_drawings(1.0, 90),
                kerning={"A/V": -95},
            ),
            Master(
                id="cond",
                name="Condensed",
                weight=400,
                location={"wght": 400, "wdth": 75},
                drawings=_scaled_drawings(0.78, 0),
                kerning={"A/V": -35},
            ),
            Master(
                id="bold_cond",
                name="Bold Condensed",
                weight=700,
                location={"wght": 700, "wdth": 75},
                drawings=_scaled_drawings(0.78, 70),
                kerning={"A/V": -65},
            ),
            Master(
                id="medium_o",
                name="Medium O",
                weight=550,
                location={"wght": 550, "wdth": 100},
                sparse=True,
                drawings={"O": medium_o},
            ),
        ],
        instances=[
            NamedInstance(
                name="Regular", style="Regular", location={"wght": 400, "wdth": 100}
            ),
            NamedInstance(
                name="Medium", style="Medium", location={"wght": 550, "wdth": 100}
            ),
            NamedInstance(
                name="Bold", style="Bold", location={"wght": 700, "wdth": 100}
            ),
            NamedInstance(
                name="Condensed", style="Condensed", location={"wght": 400, "wdth": 75}
            ),
        ],
        variation_rules=[
            VariationRule(
                name="heavy_dollar",
                condition_sets=[{"wght": (600.0, 700.0)}],
                substitutions={"dollar": "dollar_heavy"},
            )
        ],
    )


def _shape(
    font_raw: bytes, text: str, variations: dict[str, float] | None = None
) -> list[tuple[str, int, int, int]]:
    face = hb.Face(font_raw)
    font: Any = hb.Font(face)
    if variations:
        font.set_variations(variations)
    buf = hb.Buffer()
    buf.add_str(text)
    buf.guess_segment_properties()
    hb.shape(font, buf)
    infos = buf.glyph_infos or []
    positions = buf.glyph_positions or []
    return [
        (
            str(font.glyph_to_string(info.codepoint)),
            int(pos.x_advance),
            int(pos.x_offset),
            int(pos.y_offset),
        )
        for info, pos in zip(infos, positions, strict=True)
    ]


def _raster_iou(fc_bytes: bytes, rc_bytes: bytes, text: str, size: int = 256) -> float:
    def _render(raw: bytes) -> bytes:
        font = ImageFont.truetype(BytesIO(raw), size)
        img = Image.new("L", (size * 3, size * 2), 255)
        ImageDraw.Draw(img).text(
            (size // 3, int(size * 1.4)), text, fill=0, font=font, anchor="ls"
        )
        return img.tobytes()

    a = _render(fc_bytes)
    b = _render(rc_bytes)
    inter = union = 0
    for pa, pb in zip(a, b, strict=True):
        ia = pa < 128
        ib = pb < 128
        if ia and ib:
            inter += 1
        if ia or ib:
            union += 1
    return (inter / union) if union else 1.0


def compare_compiled_pair(
    name: str,
    fc_bytes: bytes,
    rc_bytes: bytes,
    *,
    shape_texts: list[str],
    locations: list[dict[str, float]] | None = None,
    explicit_underline: bool = True,
) -> dict[str, Any]:
    """Compare Fontcel and fontc TTF outputs and classify every difference."""
    expected: list[dict[str, Any]] = []
    unexpected: list[dict[str, Any]] = []

    qa_fc = validate.validate_bytes(fc_bytes, run_external=False)
    qa_rc = validate.validate_bytes(rc_bytes, run_external=False)
    fc_ots = next(
        (c for c in qa_fc["checks"] if c["id"] == "ots_sanitize"),
        {"status": "missing"},
    )
    rc_ots = next(
        (c for c in qa_rc["checks"] if c["id"] == "ots_sanitize"),
        {"status": "missing"},
    )
    if fc_ots["status"] == "fail":
        unexpected.append({"area": "ots", "detail": f"Fontcel failed OTS: {fc_ots}"})
    if rc_ots["status"] == "fail":
        unexpected.append({"area": "ots", "detail": f"fontc failed OTS: {rc_ots}"})

    with TTFont(BytesIO(fc_bytes)) as t1, TTFont(BytesIO(rc_bytes)) as t2:
        # 1. Table sets
        k1 = set(t1.keys()) - {"GlyphOrder"}
        k2 = set(t2.keys()) - {"GlyphOrder"}
        only_fc = sorted(k1 - k2)
        only_rc = sorted(k2 - k1)
        benign_fc_tables = {"gasp", "GDEF"}
        if only_fc:
            unexpected_fc = [t for t in only_fc if t not in benign_fc_tables]
            benign_present = [t for t in only_fc if t in benign_fc_tables]
            if benign_present:
                expected.append(
                    {
                        "area": "tables",
                        "reason": "Fontcel proactively emits symmetric-smoothing `gasp` and `GDEF` glyph classes; fontc omits them when unspecified.",
                        "fontcel_only": benign_present,
                    }
                )
            if unexpected_fc:
                unexpected.append({"area": "tables", "fontcel_only": unexpected_fc})
        if only_rc:
            unexpected.append({"area": "tables", "fontc_only": only_rc})

        # 2. Core metric fields
        h1: Any = t1["head"]
        h2: Any = t2["head"]
        hh1: Any = t1["hhea"]
        hh2: Any = t2["hhea"]
        o1: Any = t1["OS/2"]
        o2: Any = t2["OS/2"]
        p1: Any = t1["post"]
        p2: Any = t2["post"]

        exact_fields: dict[str, tuple[Any, Any]] = {
            "head.unitsPerEm": (h1.unitsPerEm, h2.unitsPerEm),
            "head.macStyle": (h1.macStyle, h2.macStyle),
            "hhea.metrics": (
                (hh1.ascent, hh1.descent, hh1.lineGap),
                (hh2.ascent, hh2.descent, hh2.lineGap),
            ),
            "OS/2.weight_width": (
                (o1.usWeightClass, o1.usWidthClass),
                (o2.usWeightClass, o2.usWidthClass),
            ),
            "OS/2.typo": (
                (o1.sTypoAscender, o1.sTypoDescender, o1.sTypoLineGap),
                (o2.sTypoAscender, o2.sTypoDescender, o2.sTypoLineGap),
            ),
            "OS/2.heights": (
                (getattr(o1, "sxHeight", None), getattr(o1, "sCapHeight", None)),
                (getattr(o2, "sxHeight", None), getattr(o2, "sCapHeight", None)),
            ),
            "OS/2.fsSelection": (o1.fsSelection, o2.fsSelection),
            "OS/2.achVendID": (o1.achVendID, o2.achVendID),
            "post.italicAngle": (p1.italicAngle, p2.italicAngle),
        }
        for key, (v1, v2) in exact_fields.items():
            if v1 != v2:
                unexpected.append({"area": key, "fontcel": v1, "fontc": v2})

        win1 = (o1.usWinAscent, o1.usWinDescent)
        win2 = (o2.usWinAscent, o2.usWinDescent)
        if win1 != win2:
            # When openTypeOS2WinAscent is unspecified in UFO, Fontcel uses
            # max(ascender, yMax) while fontc uses max(ascender + lineGap, yMax).
            if win1[1] == win2[1] and win2[0] == max(hh2.ascent + hh2.lineGap, win1[0]):
                expected.append(
                    {
                        "area": "OS/2.win",
                        "reason": "When win_ascent is unspecified, Fontcel sets usWinAscent=max(ascender, yMax) while fontc includes lineGap (max(ascender+lineGap, yMax)).",
                        "fontcel": win1,
                        "fontc": win2,
                    }
                )
            else:
                unexpected.append({"area": "OS/2.win", "fontcel": win1, "fontc": win2})

        ul1 = (p1.underlinePosition, p1.underlineThickness)
        ul2 = (p2.underlinePosition, p2.underlineThickness)
        if ul1 != ul2:
            if explicit_underline:
                unexpected.append(
                    {"area": "post.underline", "fontcel": ul1, "fontc": ul2}
                )
            else:
                expected.append(
                    {
                        "area": "post.underline",
                        "reason": "Unspecified underlinePosition defaults to -10% UPM (-100) in Fontcel vs -75 in fontc.",
                        "fontcel": ul1,
                        "fontc": ul2,
                    }
                )

        # 3. Name records (Windows Unicode platform 3)
        n1 = {r.nameID: r.toUnicode() for r in t1["name"].names if r.platformID == 3}
        n2 = {r.nameID: r.toUnicode() for r in t2["name"].names if r.platformID == 3}
        for nid in sorted(set(n1) | set(n2)):
            if n1.get(nid) == n2.get(nid):
                continue
            if nid == 5 and (n2.get(5) or "").startswith(f"{n1.get(5)};fontc"):
                expected.append(
                    {
                        "area": "name[5]",
                        "reason": "fontc appends its compiler version suffix to nameID 5.",
                        "fontcel": n1.get(5),
                        "fontc": n2.get(5),
                    }
                )
            elif nid == 25 and "fvar" in t1 and n2.get(25) is None:
                expected.append(
                    {
                        "area": "name[25]",
                        "reason": "Fontcel emits Variations PostScript Name Prefix (nameID 25); fontc omits it when unspecified.",
                        "fontcel": n1.get(25),
                    }
                )
            elif nid >= 256 and "fvar" in t1:
                expected.append(
                    {
                        "area": f"name[{nid}]",
                        "reason": "Fontcel compiles Designspace 5 <labels> into STAT AxisValues (which reference custom nameIDs >= 256); fontc leaves STAT AxisValues to gftools gen-stat.",
                        "fontcel": n1.get(nid),
                        "fontc": n2.get(nid),
                    }
                )
            else:
                unexpected.append(
                    {
                        "area": f"name[{nid}]",
                        "fontcel": n1.get(nid),
                        "fontc": n2.get(nid),
                    }
                )

        # 4. cmap coverage
        c1 = t1.getBestCmap() or {}
        c2 = t2.getBestCmap() or {}
        if c1 != c2:
            extra_fc = {cp: g for cp, g in c1.items() if cp not in c2}
            extra_rc = {cp: g for cp, g in c2.items() if cp not in c1}
            mismatched = {
                cp: (c1[cp], c2[cp]) for cp in set(c1) & set(c2) if c1[cp] != c2[cp]
            }
            benign_cps = {0x0020, 0x00A0}
            if set(extra_fc) <= benign_cps and not extra_rc and not mismatched:
                expected.append(
                    {
                        "area": "cmap",
                        "reason": "Fontcel automatically synthesizes U+0020 space and maps U+00A0 NBSP -> space for cross-platform compatibility.",
                        "fontcel_extra": {
                            f"U+{cp:04X}": g for cp, g in extra_fc.items()
                        },
                    }
                )
            else:
                unexpected.append(
                    {
                        "area": "cmap",
                        "fontcel_extra": {
                            f"U+{cp:04X}": g for cp, g in extra_fc.items()
                        },
                        "fontc_extra": {f"U+{cp:04X}": g for cp, g in extra_rc.items()},
                        "mismatched": {
                            f"U+{cp:04X}": v for cp, v in mismatched.items()
                        },
                    }
                )

        # 5. Per-glyph hmtx, glyf.xMin alignment, and curve bounds
        gs1, gs2 = t1.getGlyphSet(), t2.getGlyphSet()
        glyf1: Any = t1["glyf"]
        hmtx1: Any = t1["hmtx"]
        hmtx2: Any = t2["hmtx"]
        for gname in sorted(set(t1.getGlyphOrder()) & set(t2.getGlyphOrder())):
            w1, l1 = hmtx1[gname]
            w2, l2 = hmtx2[gname]
            tg1 = glyf1[gname]
            if tg1.numberOfContours != 0 and l1 != tg1.xMin:
                unexpected.append(
                    {
                        "area": f"glyf_lsb[{gname}]",
                        "detail": f"Fontcel hmtx.lsb ({l1}) != glyf.xMin ({tg1.xMin})",
                    }
                )
            if gname == ".notdef":
                if (w1, l1) != (w2, l2):
                    expected.append(
                        {
                            "area": "glyph[.notdef]",
                            "reason": "Synthesized fallback .notdef outline/advance differs by compiler default (Fontcel 300w vs fontc 500w).",
                            "fontcel": (w1, l1),
                            "fontc": (w2, l2),
                        }
                    )
                continue
            if w1 != w2:
                unexpected.append(
                    {"area": f"advance[{gname}]", "fontcel": w1, "fontc": w2}
                )
            b1 = BoundsPen(gs1)
            gs1[gname].draw(b1)
            b2 = BoundsPen(gs2)
            gs2[gname].draw(b2)
            if b1.bounds != b2.bounds:
                if b1.bounds and b2.bounds:
                    max_delta = max(
                        abs(a - b) for a, b in zip(b1.bounds, b2.bounds, strict=True)
                    )
                else:
                    max_delta = 9999.0
                if max_delta <= 1.5:
                    expected.append(
                        {
                            "area": f"bounds[{gname}]",
                            "reason": "Sub-2-unit cubic-to-quadratic (cu2qu vs kurbo) curve extrema tolerance.",
                            "fontcel": b1.bounds,
                            "fontc": b2.bounds,
                            "hmtx_lsb": (l1, l2),
                        }
                    )
                else:
                    unexpected.append(
                        {
                            "area": f"bounds[{gname}]",
                            "fontcel": b1.bounds,
                            "fontc": b2.bounds,
                            "hmtx_lsb": (l1, l2),
                        }
                    )

        # 6. Variable tables (fvar, avar, STAT)
        if "fvar" in t1 or "fvar" in t2:
            fvar1: Any = t1["fvar"]
            fvar2: Any = t2["fvar"]
            a1 = [
                (a.axisTag, a.minValue, a.defaultValue, a.maxValue) for a in fvar1.axes
            ]
            a2 = [
                (a.axisTag, a.minValue, a.defaultValue, a.maxValue) for a in fvar2.axes
            ]
            if a1 != a2:
                unexpected.append({"area": "fvar.axes", "fontcel": a1, "fontc": a2})
            i1 = [dict(i.coordinates) for i in fvar1.instances]
            i2 = [dict(i.coordinates) for i in fvar2.instances]
            if i1 != i2:
                unexpected.append(
                    {"area": "fvar.instances", "fontcel": i1, "fontc": i2}
                )
            av1 = getattr(t1.get("avar"), "segments", None)
            av2 = getattr(t2.get("avar"), "segments", None)
            if av1 != av2:
                unexpected.append({"area": "avar", "fontcel": av1, "fontc": av2})
            st1 = getattr(t1.get("STAT"), "table", None)
            st2 = getattr(t2.get("STAT"), "table", None)
            c_st1 = getattr(st1, "AxisValueCount", 0)
            c_st2 = getattr(st2, "AxisValueCount", 0)
            if c_st1 != c_st2:
                if c_st1 > 0 and c_st2 == 0:
                    expected.append(
                        {
                            "area": "STAT.AxisValueCount",
                            "reason": "Fontcel compiles Designspace 5 <labels> into STAT AxisValues directly; fontc leaves STAT AxisValue records to gftools gen-stat.",
                            "fontcel": c_st1,
                            "fontc": c_st2,
                        }
                    )
                else:
                    unexpected.append(
                        {
                            "area": "STAT.AxisValueCount",
                            "fontcel": c_st1,
                            "fontc": c_st2,
                        }
                    )

    # 7. HarfBuzz shaping parity across all texts and variable locations
    locs = locations or [None]
    shaping_checked = 0
    for loc in locs:
        for txt in shape_texts:
            sh1 = _shape(fc_bytes, txt, loc)
            sh2 = _shape(rc_bytes, txt, loc)
            shaping_checked += 1
            if sh1 != sh2:
                unexpected.append(
                    {
                        "area": "shaping",
                        "location": loc,
                        "text": txt,
                        "fontcel": sh1,
                        "fontc": sh2,
                    }
                )

    # 8. FreeType raster pixel IoU on static default text
    raster_iou = {
        txt: round(_raster_iou(fc_bytes, rc_bytes, txt), 4) for txt in shape_texts
    }
    for txt, iou in raster_iou.items():
        if iou < 0.97:
            unexpected.append({"area": "raster_iou", "text": txt, "iou": iou})

    return {
        "scenario": name,
        "ok": len(unexpected) == 0,
        "fontcel_bytes": len(fc_bytes),
        "fontc_bytes": len(rc_bytes),
        "fontcel_ots": fc_ots["status"],
        "fontc_ots": rc_ots["status"],
        "shaping_checks": shaping_checked,
        "raster_iou": raster_iou,
        "expected_differences": expected,
        "unexpected_differences": unexpected,
    }


def run_crosscheck(fontc_bin: str) -> dict[str, Any]:
    """Export representative Fontcel families and cross-check against `fontc`."""
    ver_res = subprocess.run(
        [fontc_bin, "--version"],
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    fontc_version = (ver_res.stdout or ver_res.stderr).strip()

    with tempfile.TemporaryDirectory(prefix="fontcel-fontc-home-") as tmp_home:
        old_home = os.environ.get("FONTCEL_HOME")
        os.environ["FONTCEL_HOME"] = tmp_home
        try:
            store.init()
            work = Path(tmp_home) / "work"
            work.mkdir()
            scenarios: list[dict[str, Any]] = []

            def _compile_fontc(
                src: Path, out: Path, bdir: Path
            ) -> subprocess.CompletedProcess[str]:
                return subprocess.run(
                    [fontc_bin, str(src), "-o", str(out), "-b", str(bdir)],
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=60,
                )

            # 1) Rich static family (UFO 3 -> TTF)
            rich = build_rich_static_family()
            rich_ufo = work / "CrossCheckSans.ufo"
            ufo.make_font(rich).save(rich_ufo, overwrite=True)
            rich_rc = work / "rich-fontc.ttf"
            res1 = _compile_fontc(rich_ufo, rich_rc, work / "b1")
            if res1.returncode != 0:
                scenarios.append(
                    {
                        "scenario": "static_rich",
                        "ok": False,
                        "unexpected_differences": [
                            {
                                "area": "fontc_compile",
                                "returncode": res1.returncode,
                                "output": (res1.stdout + "\n" + res1.stderr).strip(),
                            }
                        ],
                    }
                )
            else:
                scenarios.append(
                    compare_compiled_pair(
                        "static_rich",
                        fc_font.font_bytes(rich, "ttf"),
                        rich_rc.read_bytes(),
                        shape_texts=["AV", "AO", "fi", "A\u0301", "\u00c1V"],
                        explicit_underline=True,
                    )
                )

            # 2) Starter Forma family (UFO 3 -> TTF, tests curved cu2qu & hmtx.lsb)
            forma = sample.starter()
            forma_ufo = work / "Forma.ufo"
            ufo.make_font(forma).save(forma_ufo, overwrite=True)
            forma_rc = work / "forma-fontc.ttf"
            res2 = _compile_fontc(forma_ufo, forma_rc, work / "b2")
            if res2.returncode != 0:
                scenarios.append(
                    {
                        "scenario": "starter_forma",
                        "ok": False,
                        "unexpected_differences": [
                            {
                                "area": "fontc_compile",
                                "returncode": res2.returncode,
                                "output": (res2.stdout + "\n" + res2.stderr).strip(),
                            }
                        ],
                    }
                )
            else:
                scenarios.append(
                    compare_compiled_pair(
                        "starter_forma",
                        fc_font.font_bytes(forma, "ttf"),
                        forma_rc.read_bytes(),
                        shape_texts=["ano", "noon", "nan"],
                        explicit_underline=False,
                    )
                )

            # 3) Two-axis Variable Font (Designspace 5 -> VF TTF)
            vf = build_two_axis_variable_family()
            with store.database(True) as db:
                vf_pid = store.insert(db, store.uid(), vf)
            ds_res = designspace.export(vf_pid, format="designspace")
            ds_dir = work / "vf_ds"
            with zipfile.ZipFile(ds_res["path"]) as zf:
                zf.extractall(ds_dir)
            ds_file = next(ds_dir.glob("*.designspace"))
            vf_rc = work / "vf-fontc.ttf"
            res3 = _compile_fontc(ds_file, vf_rc, work / "b3")
            if res3.returncode != 0:
                scenarios.append(
                    {
                        "scenario": "variable_2axis",
                        "ok": False,
                        "unexpected_differences": [
                            {
                                "area": "fontc_compile",
                                "returncode": res3.returncode,
                                "output": (res3.stdout + "\n" + res3.stderr).strip(),
                            }
                        ],
                    }
                )
            else:
                scenarios.append(
                    compare_compiled_pair(
                        "variable_2axis",
                        designspace.compile_variable(vf, outline_format="ttf"),
                        vf_rc.read_bytes(),
                        shape_texts=["HO", "AV", "$H"],
                        locations=[
                            {"wght": 400, "wdth": 100},
                            {"wght": 700, "wdth": 100},
                            {"wght": 400, "wdth": 75},
                            {"wght": 700, "wdth": 75},
                            {"wght": 650, "wdth": 100},
                        ],
                        explicit_underline=True,
                    )
                )

            return {
                "ok": all(s["ok"] for s in scenarios),
                "fontc_binary": fontc_bin,
                "fontc_version": fontc_version,
                "scenarios": scenarios,
            }
        finally:
            if old_home is None:
                os.environ.pop("FONTCEL_HOME", None)
            else:
                os.environ["FONTCEL_HOME"] = old_home


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fontc", help="Path to fontc binary (or set FONTC_BIN)")
    parser.add_argument("--json", action="store_true", help="Emit JSON summary")
    args = parser.parse_args(argv)

    fontc_bin = find_fontc(args.fontc)
    if not fontc_bin:
        print(
            "fontc binary not found. Pass --fontc /path/to/fontc, set FONTC_BIN, "
            "or install Google Fonts fontc (https://github.com/googlefonts/fontc/releases).",
            file=sys.stderr,
        )
        return 2

    report = run_crosscheck(fontc_bin)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(f"Fontcel <-> {report['fontc_version']} cross-check ({fontc_bin})")
        for s in report["scenarios"]:
            status = "PASS" if s["ok"] else "FAIL"
            print(
                f"  [{status}] {s['scenario']}: "
                f"Fontcel {s.get('fontcel_bytes', 0)}B (OTS {s.get('fontcel_ots')}) vs "
                f"fontc {s.get('fontc_bytes', 0)}B (OTS {s.get('fontc_ots')}) | "
                f"{s.get('shaping_checks', 0)} shaping checks | "
                f"expected={len(s.get('expected_differences', []))} "
                f"unexpected={len(s.get('unexpected_differences', []))}"
            )
            for diff in s.get("expected_differences", []):
                print(f"    expected  ({diff['area']}): {diff['reason']}")
            for diff in s.get("unexpected_differences", []):
                print(f"    UNEXPECTED ({diff['area']}): {diff}")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
