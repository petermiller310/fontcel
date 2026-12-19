"""Agent ergonomics, drawing/boolean slips, variable inspection, and parallel calls."""

from __future__ import annotations

import asyncio
import base64
import errno
import os
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from fontTools.ttLib import TTFont
from mcp.client.client import Client
from mcp.types import ImageContent
from PIL import Image, ImageDraw
from pydantic import TypeAdapter

from fontcel import (
    compiled,
    critique,
    drawing,
    proofing,
    script_engine,
    server,
    sheet_import,
    store,
    structure,
)
from fontcel.model import Family, Glyph, Operation

OPS: TypeAdapter[list[Operation]] = TypeAdapter(list[Operation])


def _ops(items: list[dict[str, Any]]) -> list[Operation]:
    return OPS.validate_python(items)


def test_pen_aliases_tuples_quads_reuse_and_smooth_corners() -> None:
    family = Family(name="PenTest", glyphs=[Glyph(id="H", char="H")])
    script = """
# Canvas / fontTools camelCase + snake_case aliases, tuple points, and pen reuse after close()
g = font.glyph("D", advance=640)
p = g.pen()
p.moveTo(60, 0).lineTo((320, 0)).curveTo((520, 0), (580, 140), (580, 350))
p.cubicTo(580, 560, 520, 700, 320, 700).line_to(60, 700).closePath()
# Reuse same pen object for a second contour (was a bug before close() reset)
p.move_to((150, 90)).line(300, 90).quadTo(480, 90, 480, 350).qCurveTo((480, 610), (300, 610)).line(150, 610).close_path()

# Explicit smooth=False overrides auto-smooth; straight-to-curve corner stays non-smooth
q = font.glyph("Q", advance=640)
pq = q.pen()
pq.move(0, 0).line(200, 0).cubic(350, 0, 350, 400, 200, 400).line(0, 400).close()
"""
    after, _, _ = script_engine.interpret(family, script)
    d_glyph = next(g for g in after.glyphs if g.char == "D")
    assert len(d_glyph.contours) == 2
    assert len(d_glyph.contours[0].points) == 5
    # Quadratic segments elevate accurately to cubic curves
    assert any(pt.outgoing or pt.incoming for pt in d_glyph.contours[1].points)

    q_glyph = next(g for g in after.glyphs if g.char == "Q")
    corners = {(p.x, p.y): p.smooth for p in q_glyph.contours[0].points}
    assert corners[(0, 0)] is False
    assert corners[(0, 400)] is False


def test_boolean_accepts_contours_dicts_tuples_single_id_and_shorthands() -> None:
    family = Family(name="BoolTest", glyphs=[Glyph(id="H", char="H")])
    script = """
# Passing g.contours directly (list of dicts) previously raised raw BooleanOp ValidationError
h = font.glyph("H", advance=640)
h.rect(60, 0, 90, 700)
h.rect(490, 0, 90, 700)
h.rect(60, 310, 520, 80)
h.boolean("union", h.contours)

# Single string ID must NOT be split character-by-character
i_g = font.glyph("I", advance=300)
stem = i_g.rect(105, 0, 90, 700)
i_g.boolean("remove_overlap", stem)

# Tuple return from ring() + difference alias + shorthand subtract()
c = font.glyph("C", advance=620)
ring_ids = c.ring(40, -12, 540, 724, stem_x=90, stem_y=78)
cut = c.rect(360, 140, 260, 420)
c.boolean("difference", [ring_ids, cut])

# Shorthand union / subtract + ellipse + set_bearings + contour_ids
e = font.glyph("E", advance=600)
a = e.ellipse(40, 0, 400, 400)
b = e.rect(200, 150, 300, 100)
e.subtract(a, b)
assert len(e.contour_ids) == 1
e.set_bearings(left=50, right=60)
"""
    after, _, _ = script_engine.interpret(family, script)
    by_char = {g.char: g for g in after.glyphs if g.char}
    assert len(by_char["H"].contours) == 1
    assert len(by_char["I"].contours) == 1
    assert len(by_char["C"].contours) == 1
    assert by_char["C"].contours[0].role == "outline"
    assert drawing.bearings(by_char["E"]) == (50, 60)


def test_invalid_script_enums_and_validation_errors_are_readable() -> None:
    family = Family(name="ErrTest", glyphs=[Glyph(id="H", char="H")])
    for bad, fragment in (
        ('font.glyph("A").rect(0, 0, 100, 100, role="hole")', "outline"),
        ('font.glyph("A").stroke([(0, 0), (0, 100)], 50, cap="flat")', "stroke cap"),
        ('font.auto_space(mode="fixed")', "auto_space mode"),
        ('font.kern_class("l", "round", "H")', "kern_class side"),
        ('font.glyph("A").boolean("merge")', "boolean action"),
    ):
        with pytest.raises(ValueError, match=fragment):
            script_engine.interpret(family, bad)
    # Pydantic validation error inside script should be single-line and free of pydantic.dev URL
    with pytest.raises(ValueError, match="x-height") as exc_info:
        script_engine.interpret(
            family, "font.set_metrics(x_height=800, cap_height=700)"
        )
    assert "pydantic.dev" not in str(exc_info.value)


def test_overlapping_counters_do_not_invert_to_ink_on_remove_overlap() -> None:
    family = Family(name="CounterOverlap", glyphs=[Glyph(id="H", char="H")])
    f_counter, _, _ = script_engine.interpret(
        family,
        """
c = font.glyph("C", advance=640)
c.ring(40, -12, 560, 724, stem_x=90, stem_y=78)
c.rect(350, 150, 300, 400, role="counter")
c.remove_overlap()
""",
    )
    f_sub, _, _ = script_engine.interpret(
        family,
        """
c = font.glyph("C", advance=640)
outer, _ = c.ring(40, -12, 560, 724, stem_x=90, stem_y=78)
gap = c.rect(350, 150, 300, 400)
c.subtract(outer, gap)
""",
    )
    c1 = next(g for g in f_counter.glyphs if g.char == "C")
    c2 = next(g for g in f_sub.glyphs if g.char == "C")
    assert len(c1.contours) == 1
    assert c1.contours[0].role == "outline"
    assert abs(drawing.ink_path(c1.contours).area) == pytest.approx(
        abs(drawing.ink_path(c2.contours).area), rel=0.01
    )


def test_dotted_zero_is_valid_while_broken_zero_is_still_flagged() -> None:
    family = Family(name="ZeroTest", glyphs=[Glyph(id="H", char="H")])
    dotted, _, _ = script_engine.interpret(
        family,
        """
z = font.glyph("0", advance=600)
z.ring(60, -12, 480, 724, stem_x=88, stem_y=76)
z.superellipse(260, 310, 80, 80)
""",
    )
    g0 = next(g for g in dotted.glyphs if g.char == "0")
    assert "disconnected_parts" not in [
        i["kind"] for i in structure.glyph_issues(g0, g0)
    ]

    broken, _, _ = script_engine.interpret(
        family,
        """
z = font.glyph("0", advance=600)
z.rect(60, 0, 90, 700)
z.rect(450, 0, 90, 700)
""",
    )
    g0_bad = next(g for g in broken.glyphs if g.char == "0")
    assert "disconnected_parts" in [
        i["kind"] for i in structure.glyph_issues(g0_bad, g0_bad)
    ]


def test_overshoot_ignores_ascenders_and_descenders_and_blur_matches() -> None:
    pid = server.manage_project(action="create", name="MetricsTest")["project_id"]
    script = """
font.set_metrics(ascender=780, cap_height=700, x_height=500, descender=-220)
h = font.glyph("H", advance=620)
h.rect(60, 0, 88, 700); h.rect(472, 0, 88, 700); h.rect(60, 310, 500, 76); h.remove_overlap()
font.glyph("O", advance=680).ring(45, -14, 590, 728, stem_x=90, stem_y=76)
font.glyph("o", advance=540).ring(40, -12, 460, 524, stem_x=82, stem_y=70)
# d has ascender at 780; g has descender at -220; neither should skew x_round_top or baseline_overshoot
d = font.glyph("d", advance=560)
d.ring(40, -12, 440, 524, stem_x=82, stem_y=70)
d.rect(418, 0, 82, 780)
d.remove_overlap()
g = font.glyph("g", advance=560)
g.ring(40, -12, 440, 524, stem_x=82, stem_y=70)
g.rect(418, -220, 82, 720)
g.remove_overlap()
"""
    server.run_glyph_script(pid, 0, "Build metrics test glyphs", script)
    report = server.critique_family(pid, include_kerning=False)
    assert report["overshoot"]["x_round_top"] == 512.0
    assert report["overshoot"]["baseline_overshoot"] == 12.0

    crit = server.render_critique(pid, glyph_ids=["H", "O", "o"])
    assert crit.structured_content is not None
    by_char_sheet = {
        row["char"]: row["optical_peak_darkness"]
        for row in crit.structured_content["glyphs"]
    }
    darkest = {
        row["char"]: row["peak_darkness"]
        for row in (
            report["optical_color"]["darkest_glyphs"]
            + report["optical_color"]["lightest_glyphs"]
        )
    }
    for ch in ("H", "O", "o"):
        if ch in darkest:
            assert by_char_sheet[ch] == pytest.approx(darkest[ch], abs=0.002)


def test_readable_ids_punctuation_addressing_and_monospace_notdef() -> None:
    pid = server.manage_project(action="create", name="Signal Test")["project_id"]
    long_label = "Build monospace glyphs including punctuation and brackets with a descriptive label exceeding eighty characters"
    assert len(long_label) > 80
    reply = server.run_glyph_script(
        pid,
        0,
        long_label,
        """
font.set_info(is_monospace=True)
font.glyph("H", advance=600).rect(60, 0, 84, 700)
font.glyph("O", advance=600).ring(50, -12, 500, 724, stem_x=84, stem_y=72)
font.glyph("(", advance=600).rect(240, -100, 80, 860)
font.glyph("=", advance=600).rect(90, 200, 420, 70)
font.glyph(" ", advance=600)
""",
    )
    assert "O" in reply["touched_glyph_ids"]
    assert "u0028" in reply["touched_glyph_ids"]

    # Punctuation characters work directly in read_font, render_critique, export_font, history_step
    paren = server.read_font(pid, glyph_id="(")
    assert paren["glyph"]["char"] == "("
    crit_res = server.render_critique(pid, glyph_ids=["(", "="])
    assert crit_res.content[1].type == "image"
    svg_res = server.export_font(pid, format="svg", glyph_id="=")
    assert "<path" in svg_res["svg"]

    # Monospace export sets .notdef advance to 600 so re-import has zero monospace_advance errors
    otf = server.export_font(pid, format="otf")
    tt = TTFont(BytesIO(Path(otf["path"]).read_bytes()))
    assert tt["hmtx"][".notdef"][0] == 600
    reimported = compiled.load(otf["path"])
    fam = store.read_document(reimported["project_id"]).family
    assert "monospace_advance" not in critique.critique(fam)["counts"]
    # Imported glyphs also receive readable IDs
    assert any(g.id == "O" for g in fam.glyphs)


def test_auto_space_preserves_accented_composites_and_build_accents_refreshes() -> None:
    pid = server.manage_project(action="create", name="Accents")["project_id"]
    rev = server.run_glyph_script(
        pid,
        0,
        "Draw base o and acute mark",
        """
o = font.glyph("o", advance=560)
o.ring(40, -12, 480, 524, stem_x=82, stem_y=70)
o.anchor("top", 280, 520)
m = font.glyph("\\u0301", advance=0, name="acutecomb")
m.rect(240, 560, 80, 140)
m.anchor("_top", 280, 560)
""",
    )["revision"]
    rev = server.apply_edit(
        pid, rev, "Build oacute", _ops([{"op": "build_accents", "characters": "ó"}])
    )["revision"]
    rev = server.run_glyph_script(
        pid,
        rev,
        "Auto space proportional",
        'font.auto_space(mode="proportional", straight_bearing=65, round_bearing=48)',
    )["revision"]
    scoped = server.read_font(pid, characters="oó")
    by_ch = {g["char"]: g for g in scoped["glyphs"]}
    assert by_ch["ó"]["advance"] == by_ch["o"]["advance"]
    assert by_ch["ó"]["bearings"] == by_ch["o"]["bearings"]

    # Refreshing an existing pure-component composite succeeds without manual remove_glyph
    rev = server.apply_edit(
        pid, rev, "Refresh oacute", _ops([{"op": "build_accents", "characters": "ó"}])
    )["revision"]
    assert rev == 4


def test_masters_script_api_weight_renders_and_non_crashing_read_font() -> None:
    pid = server.manage_project(action="create", name="Linden Var")["project_id"]
    rev = server.run_glyph_script(
        pid,
        0,
        "Draw Regular and Bold masters",
        """
h = font.glyph("H", advance=600)
h.rect(60, 0, 84, 700)
o = font.glyph("O", advance=660)
o.ring(45, -12, 570, 724, stem_x=88, stem_y=76)

bold = font.master("bold", weight=700, name="Bold")
bh = bold.glyph("H", advance=640, clear=True)
bh.rect(55, 0, 130, 700)
bo = bold.glyph("O", advance=700, clear=True)
bo.ring(40, -14, 620, 728, stem_x=136, stem_y=112)
""",
    )["revision"]

    # Compatible across 400, 550, 700
    checked = server.read_font(pid, characters="HO", weights=[400, 550, 700])
    for row in checked["glyphs"]:
        assert row["master_issues"] == []
        assert (
            row["weights"]["400"]["advance"]
            < row["weights"]["550"]["advance"]
            < row["weights"]["700"]["advance"]
        )

    # Visual critique, specimen, and critique_family all accept weight=
    crit_bold = server.critique_family(pid, weight=700, include_kerning=False)
    assert crit_bold["weight"] == 700
    sheet_bold = server.render_specimen(pid, mode="review", weight=700)
    assert sheet_bold.structured_content is not None
    assert sheet_bold.structured_content["weight"] == 700
    assert isinstance(sheet_bold.content[1], ImageContent)
    assert base64.b64decode(sheet_bold.content[1].data)[:8] == b"\x89PNG\r\n\x1a\n"
    rc_mid = server.render_critique(pid, glyph_ids=["H", "O"], weight=550)
    assert rc_mid.structured_content is not None
    assert rc_mid.structured_content["weight"] == 550

    # Variable export filename uses family stem
    var = server.export_font(pid, format="variable", expected_revision=rev)
    assert var["filename"] == f"Linden-Var-r{rev}-Variable.otf"

    # Intentionally break Bold H topology: read_font(weights=...) must report master_issues instead of crashing
    bad_rev = server.run_glyph_script(
        pid,
        rev,
        "Break Bold H topology",
        """
bold = font.master("bold")
bh = bold.glyph("H", clear=True)
bh.rect(55, 0, 130, 700)
bh.rect(400, 0, 130, 700)
""",
    )["revision"]
    broken = server.read_font(pid, characters="H", weights=[400, 550, 700])
    assert broken["glyphs"][0]["master_issues"] != []
    assert "error" in broken["glyphs"][0]["weights"]["550"]
    summary_only = server.read_font(pid, weights=[400, 700])
    assert summary_only["revision"] == bad_rev
    assert summary_only["master_issues"] != []


@pytest.mark.anyio
async def test_parallel_mcp_calls_merge_and_render_cleanly() -> None:
    pid = server.manage_project(action="create", name="Parallel Studio")["project_id"]
    async with Client(server.mcp) as client:
        # Four disjoint glyph groups sent in parallel from the same expected_revision=0
        draws = await asyncio.gather(
            *[
                client.call_tool(
                    "run_glyph_script",
                    {
                        "project_id": pid,
                        "expected_revision": 0,
                        "label": f"Draw {ch}",
                        "script": f'font.glyph("{ch}", advance=620).rect(60, 0, 88, 700)',
                        "include_critique": False,
                    },
                )
                for ch in ("A", "B", "C", "D")
            ]
        )
        assert all(not r.is_error for r in draws)
        counts = sorted(
            r.structured_content["glyph_count"]
            for r in draws
            if r.structured_content is not None
        )
        # Rebased parallel commits must report post-merge glyph counts (2, 3, 4, 5)
        assert counts == [2, 3, 4, 5]

        # Parallel read + critique + review + anatomy render on the same revision
        reads = await asyncio.gather(
            client.call_tool("read_font", {"project_id": pid}),
            client.call_tool("critique_family", {"project_id": pid}),
            client.call_tool("render_specimen", {"project_id": pid, "mode": "review"}),
            client.call_tool(
                "render_critique", {"project_id": pid, "glyph_ids": ["A", "B"]}
            ),
        )
        assert all(not r.is_error for r in reads)
        assert reads[0].structured_content is not None
        assert set("ABCD") <= set(reads[0].structured_content["characters"])


def test_kern_class_sides_independent_and_clearable() -> None:
    pid = server.manage_project(action="create", name="Kern Sides")["project_id"]
    # Initial first_character="H" receives readable glyph ID "H"
    assert store.read_document(pid).family.glyphs[0].id == "H"
    rev = server.run_glyph_script(
        pid,
        0,
        "Draw O, T, K and assign both left and right kerning classes",
        """
for ch in ("O", "T", "K"):
    font.glyph(ch, advance=620).rect(60, 0, 88, 700)
font.kern_class("right", "O_right", "O")
font.kern_class("left", "O_left", "O")
font.kern("T", "@O_right", -80)
font.kern("@O_left", "K", -20)
""",
    )["revision"]
    scoped = server.read_font(pid, characters="OTK", pairs=["TO", "OK"])
    assert scoped["pairs"]["TO"]["effective"] == -80
    assert scoped["pairs"]["OK"]["effective"] == -20
    # Clearing a class via empty string/list removes only that side's class
    server.run_glyph_script(
        pid,
        rev,
        "Clear left class only",
        'font.kern_class("left", "O_left", [])',
    )
    after = server.read_font(pid, characters="OTK", pairs=["TO", "OK"])
    assert after["pairs"]["TO"]["effective"] == -80
    assert after["pairs"]["OK"]["effective"] == 0


def test_remove_overlap_preserves_slash_inside_ring_and_build_accents_readable_id() -> (
    None
):
    pid = server.manage_project(action="create", name="Slashed Zero")["project_id"]
    rev = server.run_glyph_script(
        pid,
        0,
        "Draw slashed zero and o acute",
        """
z = font.glyph("0", advance=600)
z.ring(60, -14, 480, 748, stem_x=84, stem_y=74)
slash = z.rect(275, 40, 50, 640)
z.transform(degrees=-32, contour=slash)
z.remove_overlap()

o = font.glyph("o", advance=560)
o.ring(40, -12, 480, 524, stem_x=82, stem_y=70)
o.anchor("top", 280, 520)
m = font.glyph("\\u0301", advance=0, name="acutecomb")
m.rect(240, 560, 80, 140)
m.anchor("_top", 280, 560)
""",
    )["revision"]
    fam = store.read_document(pid).family
    zero = next(g for g in fam.glyphs if g.char == "0")
    # Slashed 0 splits the ring's counter into two counters around the diagonal slash
    assert sum(1 for c in zero.contours if c.role == "outline") == 1
    assert sum(1 for c in zero.contours if c.role == "counter") == 2

    server.apply_edit(
        pid, rev, "Build oacute", _ops([{"op": "build_accents", "characters": "ó"}])
    )
    oacute = next(g for g in store.read_document(pid).family.glyphs if g.char == "ó")
    assert oacute.id == "u00f3"


def test_review_sheet_hides_hex_uuids_and_spacing_covers_over_24_glyphs() -> None:
    glyphs = [
        Glyph(
            id=f"{i:032x}",
            char=ch,
            advance=600,
            contours=[
                {
                    "points": [
                        {"x": 60, "y": 0},
                        {"x": 150, "y": 0},
                        {"x": 150, "y": 700},
                        {"x": 60, "y": 700},
                    ]
                }
            ],
        )
        for i, ch in enumerate("ABCDEFGHIJKLMNOPQRSTUVWXYZ01")
    ]
    fam = Family(name="UUIDFree", glyphs=glyphs)
    assert proofing._tile_label(glyphs[0]) == "A"
    _, spacing_info = proofing.specimen_sheet(fam, mode="spacing")
    assert len(spacing_info["lines"]) == 28


def test_reference_import_preserves_stems_handles_dark_mode_repeats_and_renders_diff(
    tmp_path: Path,
) -> None:
    # 1. Dark-mode word banner with repeating 'H' and multi-part '=' plus subtitle noise
    img = Image.new("RGB", (760, 300), (20, 22, 26))
    draw = ImageDraw.Draw(img)
    # Subtitle outside crop
    draw.rectangle((40, 18, 220, 34), fill=(180, 180, 180))
    # Row inside crop [20, 70, 740, 260]: H, O, =, H (repeating H + two-bar =)
    for ox in (60, 560):
        draw.rectangle((ox, 100, ox + 22, 230), fill=(242, 242, 242))
        draw.rectangle((ox + 78, 100, ox + 100, 230), fill=(242, 242, 242))
        draw.rectangle((ox, 155, ox + 100, 175), fill=(242, 242, 242))
    # O with hollow counter
    draw.ellipse((220, 96, 330, 234), fill=(242, 242, 242))
    draw.ellipse((245, 118, 305, 212), fill=(20, 22, 26))
    # Two-bar '='
    draw.rectangle((390, 138, 495, 156), fill=(242, 242, 242))
    draw.rectangle((390, 178, 495, 196), fill=(242, 242, 242))

    ref_path = tmp_path / "dark_banner.png"
    img.save(ref_path)

    pid = server.manage_project(action="create", name="Ref Test")["project_id"]
    imp = server.import_specimen_sheet(
        project_id=pid,
        expected_revision=0,
        path=str(ref_path),
        characters="HO=H",
        crop=[20, 70, 740, 260],
    )
    assert imp["inverted"] is True
    assert imp["imported_count"] == 3
    assert set(imp["imported_characters"]) == {"H", "O", "="}
    assert "reference_profile" in imp
    assert imp["reference_profile"]["measured_metrics"] == ["cap_height"]

    # H must keep full-height vertical stems (never stripped as gridlines)
    h_info = server.read_font(pid, characters="HO=")
    by_ch = {g["char"]: g for g in h_info["glyphs"]}
    hb = by_ch["H"]["contours"][0]["bounds"]
    assert hb[3] - hb[1] > 650
    assert by_ch["="]["id"] == "u003d"
    assert len(server.read_font(pid, glyph_id="=")["glyph"]["contours"]) == 2

    # mode='reference' renders PNG + comparison IoU metrics
    comp = server.render_specimen(
        pid,
        mode="reference",
        reference_path=str(ref_path),
        characters="HO=H",
        crop=[20, 70, 740, 260],
    )
    assert comp.structured_content is not None
    assert comp.structured_content["mode"] == "reference"
    assert comp.structured_content["mean_iou"] > 0.85
    assert isinstance(comp.content[1], ImageContent)
    assert base64.b64decode(comp.content[1].data)[:8] == b"\x89PNG\r\n\x1a\n"

    # ±1 px raster parity jitter must not artificially depress IoU
    mask = Image.new("L", (40, 40), 0)
    ImageDraw.Draw(mask).rectangle((10, 8, 28, 32), fill=255)
    shifted = Image.new("L", (40, 40), 0)
    shifted.paste(mask, (1, -1))
    _, aligned_iou = sheet_import._align_masks(mask, shifted)
    assert aligned_iou == 1.0

    # mode='full' uses family.preview on partial character sets instead of mangled pangrams
    rev = imp["revision"]
    server.apply_edit(
        pid,
        rev,
        "Set preview string",
        [{"op": "specimen", "text": "HO HO = OH"}],
    )
    full = server.render_specimen(pid, mode="full")
    assert full.structured_content is not None
    assert full.structured_content["proof_lines"] == ["HO HO = OH"]


def test_incremental_studio_state_filters_masters_and_script_ergonomics() -> None:
    pid = server.manage_project(action="create", name="Inc Masters")["project_id"]
    rev = server.run_glyph_script(
        pid,
        0,
        "Seed H and O with positional set_bearings",
        """
h = font.glyph("H", advance=620)
h.rect(60, 0, 90, 700)
h.set_bearings(72, 72)
font.glyph("O", advance=660).ring(50, -14, 560, 728, stem_x=90, stem_y=78)
""",
    )["revision"]
    h_info = server.read_font(pid, characters="H")["glyphs"][0]
    assert h_info["bearings"] == (72, 72)

    s0 = server.studio_state(pid, since_sequence=None, only_changes=False)
    rev = server.apply_edit(
        pid,
        rev,
        "Add Bold master",
        [{"op": "create_master", "id": "bold", "name": "Bold", "weight": 700}],
    )["revision"]
    # Creating a master forces a full snapshot even with only_changes=True
    s_master = server.studio_state(
        pid, since_sequence=s0["sequence"], only_changes=True
    )
    assert s_master["glyph_order"] is None
    assert set(s_master["family"]["masters"][0]["drawings"]) == {"H", "O"}

    # Editing just H filters BOTH family.glyphs and master.drawings to {"H"}
    rev = server.apply_edit(
        pid,
        rev,
        "Nudge H advance",
        [{"op": "metrics", "glyph": "H", "advance": 640}],
    )["revision"]
    s_inc = server.studio_state(
        pid, since_sequence=s_master["sequence"], only_changes=True
    )
    assert s_inc["glyph_order"] == ["H", "O"]
    assert [g["id"] for g in s_inc["family"]["glyphs"]] == ["H"]
    assert list(s_inc["family"]["masters"][0]["drawings"]) == ["H"]

    # UFO export + re-import exposes consistent glyph_count alongside glyphs
    exported = server.export_font(pid, format="ufo", expected_revision=rev)
    reopened = server.manage_project(action="import", path=exported["path"])
    assert reopened["glyph_count"] == 2
    assert reopened["glyphs"] == 2


def test_run_glyph_script_preserves_existing_contours_and_warns_if_emptied() -> None:
    pid = server.manage_project(action="create", name="Script Preserve")["project_id"]
    rev = server.run_glyph_script(
        pid,
        0,
        "Draw H",
        'font.glyph("H", advance=640, clear=True).rect(60, 0, 90, 700)',
    )["revision"]

    # Adjusting advance/bearings without clear=True preserves existing contours
    kept = server.run_glyph_script(
        pid,
        rev,
        "Widen H advance",
        'font.glyph("H", advance=720)',
    )
    assert "warnings" not in kept
    h_after = server.read_font(pid, glyph_id="H")["glyph"]
    assert h_after["advance"] == 720
    assert len(h_after["contours"]) == 1
    rev = kept["revision"]

    # Explicitly clearing without redrawing emits a warning naming the emptied glyph
    emptied = server.run_glyph_script(
        pid,
        rev,
        "Accidentally clear H",
        'font.glyph("H", clear=True)',
    )
    assert any("H" in w and "no contours (had 1)" in w for w in emptied["warnings"])
    assert len(server.read_font(pid, glyph_id="H")["glyph"]["contours"]) == 0
    rev = emptied["revision"]

    # Redrawing cleanly with clear=True emits no warning; clearing a master warns
    redrawn = server.run_glyph_script(
        pid,
        rev,
        "Redraw H",
        'font.glyph("H", advance=640, clear=True).rect(70, 0, 90, 700)',
    )
    assert "warnings" not in redrawn
    rev = redrawn["revision"]

    master_empty = server.run_glyph_script(
        pid,
        rev,
        "Empty Bold H",
        'font.master("bold", weight=700).glyph("H", clear=True)',
    )
    assert any(
        "bold" in w.lower() and "H" in w and "no contours" in w
        for w in master_empty["warnings"]
    )


def test_svg_export_sanitizes_slash_confines_paths_and_cleans_temp_files(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pid = server.manage_project(action="create", name="Slash Export")["project_id"]
    rev = server.run_glyph_script(
        pid,
        0,
        "Draw slash",
        'font.glyph("/", advance=420).rect(170, -40, 80, 780)',
    )["revision"]

    exports_dir = (store.home() / "exports" / pid).resolve()
    res = server.export_font(pid, format="svg", glyph_id="/")
    out_path = Path(res["path"]).resolve()
    assert out_path.parent == exports_dir
    assert out_path.name == f"u002f-r{rev}.svg"
    assert out_path.is_file()
    assert "<svg" in res["svg"]
    assert not [p for p in exports_dir.iterdir() if p.name.startswith("tmp")]

    # Path traversal and absolute paths are rejected before creating any temp file
    for bad in ("../escape.svg", "/abs.svg", "sub/dir.svg", "..", ".", ""):
        with pytest.raises(ValueError, match="Invalid export filename"):
            server._write_export(pid, bad, b"<svg/>", rev)
    assert not [p for p in exports_dir.iterdir() if p.name.startswith("tmp")]

    # Failed atomic replace cleans up temp file and surfaces a readable ValueError
    def fail_replace(
        _src: str | os.PathLike[str], _dst: str | os.PathLike[str]
    ) -> None:
        raise OSError(errno.EXDEV, "Cross-device link")

    monkeypatch.setattr(server.os, "replace", fail_replace)
    with pytest.raises(ValueError, match="Could not write export"):
        server._write_export(pid, "clean.svg", b"<svg/>", rev)
    assert not [p for p in exports_dir.iterdir() if p.name.startswith("tmp")]


def test_flat_ink_reference_auto_threshold_traces_lettering_fixture() -> None:
    # Pure flat-colour ink (gray 80 on white 255) splits at the plateau midpoint
    flat = Image.new("L", (64, 64), 255)
    ImageDraw.Draw(flat).rectangle((16, 16, 48, 48), fill=80)
    assert sheet_import._otsu_threshold(flat) == (80 + 254) // 2

    # Repo's own flat-ink fixture (ink 54, guide 211, paper 237) works with threshold=None
    fixture = Path(__file__).parent / "fixtures" / "lettering.png"
    pid = server.manage_project(action="create", name="Flat Ink")["project_id"]
    imp = server.import_specimen_sheet(
        project_id=pid,
        expected_revision=0,
        path=str(fixture),
        characters="a",
    )
    assert imp["imported_count"] == 1
    assert imp["imported_characters"] == "a"
    assert 54 < imp["threshold"] < 211
    a_glyph = server.read_font(pid, glyph_id="a")["glyph"]
    assert len(a_glyph["contours"]) >= 1

    ref = server.render_specimen(
        pid,
        mode="reference",
        reference_path=str(fixture),
        characters="a",
    )
    assert ref.structured_content is not None
    assert ref.structured_content["mean_iou"] > 0.85
    assert isinstance(ref.content[1], ImageContent)


def test_compiled_import_rejects_non_font_and_corrupt_containers_clearly(
    tmp_path: Path,
) -> None:
    cases = [
        (
            "not-a-font.ttf",
            b"This is plain text, not a font.",
            "Invalid OpenType, TrueType, WOFF/WOFF2, or TTC font file",
        ),
        (
            "corrupt-collection.ttc",
            b"ttcf\x00\x01\x00\x00\x00\x00\x00\x01",
            "Could not read",
        ),
        ("corrupt-woff.woff", b"wOFF\x00\x01\x00\x00\x00\x00\x00\x00", "WOFF"),
        ("corrupt-woff2.woff2", b"wOF2\x00\x01\x00\x00\x00\x00\x00\x00", "WOFF2"),
    ]
    for filename, payload, expected in cases:
        bad = tmp_path / filename
        bad.write_bytes(payload)
        with pytest.raises(ValueError, match=expected):
            compiled.load(bad)
