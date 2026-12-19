"""Regression tests for SVG import with picosvg flattening and explicit feature rejections."""

from __future__ import annotations

import pytest

from fontcel import font as fc_font, sample, validate, vector_io
from fontcel.drawing import bounds
from fontcel.model import Family, Glyph, ImportSvg


def _import(
    svg: str,
    *,
    scale: float = 1.0,
    baseline: float | None = None,
    mode: str = "replace",
    existing: Glyph | None = None,
) -> Glyph:
    glyph = existing or Glyph(id="A", char="A", advance=640)
    fam = Family(
        name="SvgTest", glyphs=[Glyph(id="space", char=" ", advance=260), glyph]
    )
    vector_io.import_art(
        fam,
        ImportSvg(
            op="import_svg",
            glyph=glyph.id,
            svg=svg,
            scale=scale,
            baseline=baseline,
            mode="append" if mode == "append" else "replace",
        ),
    )
    return glyph


def test_stroked_monoline_path_imports_and_compiles_cleanly() -> None:
    svg = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 600 800">
      <path d="M 460 180 C 460 90 380 60 300 60 C 200 60 140 120 140 200 C 140 310 260 340 330 370 C 420 410 470 460 470 570 C 470 670 390 730 290 730 C 190 730 130 680 120 600"
            fill="none" stroke="#000" stroke-width="64" stroke-linecap="round" stroke-linejoin="round"/>
    </svg>"""
    g = _import(svg)
    assert len(g.contours) == 1
    x0, y0, x1, y1 = bounds(g)
    assert 80 <= x0 <= 96
    assert 30 <= y0 <= 46
    assert 494 <= x1 <= 510
    assert 764 <= y1 <= 780

    fam = Family(name="MonoSvg", glyphs=[Glyph(id="space", char=" ", advance=260), g])
    for fmt in ("otf", "ttf"):
        raw = fc_font.font_bytes(fam, fmt)
        assert validate.validate_bytes(raw, family=fam, run_external=False)["ok"]


def test_stroked_primitives_nested_transforms_and_nonuniform_scale() -> None:
    # Rotated & scaled circle + line (<line> + stroke + nested transforms)
    q_svg = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 600 800">
      <g transform="translate(300, 380) rotate(-10) scale(1.05, 0.95) translate(-300, -380)">
        <circle cx="300" cy="360" r="210" fill="none" stroke="black" stroke-width="56"/>
        <line x1="360" y1="480" x2="510" y2="660" stroke="black" stroke-width="56" stroke-linecap="round"/>
      </g>
    </svg>"""
    g_q = _import(q_svg)
    assert len(g_q.contours) == 2  # outer silhouette + inner counter

    # Non-uniform scale preserves true elliptical stroke contrast:
    # circle r=180, stroke-width=50 -> outer radius 205 -> x=300±205*1.3=[33.5,566.5], y=400±205*0.75=[246.25,553.75]
    ellip_svg = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 600 800">
      <g transform="translate(300, 400) scale(1.3, 0.75)">
        <circle cx="0" cy="0" r="180" fill="none" stroke="#000" stroke-width="50"/>
      </g>
    </svg>"""
    g_e = _import(ellip_svg)
    assert len(g_e.contours) == 2
    x0, y0, x1, y1 = bounds(g_e)
    assert abs(x0 - 33.5) <= 2
    assert abs(x1 - 566.5) <= 2
    assert abs(y0 - 246.25) <= 2
    assert abs(y1 - 553.75) <= 2


def test_mixed_fill_and_stroke_currentcolor_and_no_xmlns() -> None:
    svg = """<svg viewBox="0 0 600 800">
      <rect x="100" y="100" width="90" height="580" fill="currentColor"/>
      <path d="M 190 130 L 350 130 C 460 130 500 210 500 290 C 500 370 460 440 350 440 L 190 440"
            fill="none" stroke="currentColor" stroke-width="60"/>
    </svg>"""
    g = _import(svg)
    assert len(g.contours) == 2
    assert bounds(g) == (100, 120, 530, 700)


def test_defs_use_svg2_href_and_xlink_href() -> None:
    svg2 = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 600 800">
      <defs>
        <rect id="stem" x="0" y="0" width="90" height="600"/>
      </defs>
      <use href="#stem" x="90" y="100"/>
      <use href="#stem" x="420" y="100"/>
      <rect x="180" y="360" width="240" height="72" fill="#000"/>
    </svg>"""
    g2 = _import(svg2)
    assert len(g2.contours) == 1
    assert bounds(g2) == (90, 100, 510, 700)

    svg11 = """<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" viewBox="0 0 600 800">
      <defs><rect id="stem" x="0" y="0" width="90" height="600"/></defs>
      <use xlink:href="#stem" x="90" y="100"/>
      <use xlink:href="#stem" x="420" y="100"/>
      <rect x="180" y="360" width="240" height="72" fill="#000"/>
    </svg>"""
    g11 = _import(svg11)
    assert bounds(g11) == bounds(g2)


def test_clip_path_nested_svg_decorative_class_and_visibility() -> None:
    clipped = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 600 800">
      <defs><clipPath id="left"><rect x="0" y="0" width="290" height="800"/></clipPath></defs>
      <circle cx="300" cy="400" r="240" fill="#000" clip-path="url(#left)"/>
    </svg>"""
    g_clip = _import(clipped)
    assert len(g_clip.contours) == 1
    assert bounds(g_clip) == (60, 160, 290, 640)

    nested = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 600 800">
      <svg x="100" y="100" width="400" height="600" viewBox="0 0 100 150">
        <rect class="icon-fill" x="10" y="10" width="80" height="130" fill="#000"/>
        <rect x="0" y="0" width="100" height="150" fill="#000" visibility="hidden"/>
      </svg>
    </svg>"""
    g_nested = _import(nested)
    assert len(g_nested.contours) == 1
    assert bounds(g_nested) == (140, 140, 460, 660)


def test_scale_baseline_append_and_direct_roundtrip_unchanged() -> None:
    # Existing Fontcel SVG export roundtrips identically via the direct path.
    orig_o = next(g for g in sample.starter().glyphs if g.id == "o")
    roundtrip = _import(vector_io.svg_text(orig_o))
    assert len(roundtrip.contours) == len(orig_o.contours)
    assert bounds(roundtrip) == bounds(orig_o)

    # Scale, explicit baseline, and append mode work consistently with picosvg path.
    line_svg = '<svg viewBox="0 0 200 200"><line x1="20" y1="100" x2="180" y2="100" stroke="#000" stroke-width="20"/></svg>'
    g_scaled = _import(line_svg, scale=2.0, baseline=150.0)
    # y=100 ± 10 -> y_svg in [90, 110] -> y_font = 2 * (150 - y_svg) in [80, 120]; x in [40, 360]
    assert bounds(g_scaled) == (40, 80, 360, 120)

    bar_svg = '<svg viewBox="0 0 200 200"><line x1="100" y1="20" x2="100" y2="180" stroke="#000" stroke-width="20"/></svg>'
    _import(bar_svg, scale=2.0, baseline=150.0, mode="append", existing=g_scaled)
    assert len(g_scaled.contours) == 2

    # filter="none" and mask="none" (common editor defaults) are allowed.
    benign = '<svg viewBox="0 0 100 100"><rect x="10" y="10" width="80" height="80" fill="#000" filter="none" mask="none"/></svg>'
    assert bounds(_import(benign)) == (10, 10, 90, 90)


@pytest.mark.parametrize(
    ("svg", "pattern"),
    [
        (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
            '<defs><filter id="b"><feGaussianBlur stdDeviation="4"/></filter></defs>'
            '<rect x="10" y="10" width="80" height="80" fill="#000" filter="url(#b)"/></svg>',
            "filters are unsupported",
        ),
        (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
            '<rect x="10" y="10" width="80" height="80" style="fill:#000;filter:blur(4px)"/></svg>',
            "filters are unsupported",
        ),
        (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
            '<defs><mask id="m"><rect width="100" height="100" fill="#fff"/></mask></defs>'
            '<rect x="10" y="10" width="80" height="80" fill="#000" mask="url(#m)"/></svg>',
            "masks are unsupported",
        ),
        (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
            '<rect x="10" y="10" width="80" height="80" style="fill:#000;mask:url(#m)"/></svg>',
            "masks are unsupported",
        ),
        (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
            "<style>.a{fill:#000}</style>"
            '<rect class="a" x="10" y="10" width="80" height="80"/></svg>',
            "<style> stylesheets are unsupported",
        ),
        (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
            '<text x="10" y="80" font-size="60">A</text></svg>',
            "<text> elements are unsupported",
        ),
        (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">'
            '<use href="https://example.com/icons.svg#a"/></svg>',
            "External SVG <use>",
        ),
        (
            '<!DOCTYPE svg [<!ENTITY x "y">]><svg viewBox="0 0 10 10"><rect width="5" height="5"/></svg>',
            "entity declarations",
        ),
    ],
)
def test_unsupported_svg_features_are_rejected_explicitly(
    svg: str, pattern: str
) -> None:
    with pytest.raises(ValueError, match=pattern):
        _import(svg)
