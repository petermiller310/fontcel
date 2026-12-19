from __future__ import annotations

import base64
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from fontcel import server

PARAMETRIC_SCRIPT = """
CAP = 700
XH = 510
STEM = 92
BAR = 78
OV = 14

font.set_metrics(ascender=800, cap_height=CAP, x_height=XH, descender=-200)
font.set_info(name="Relay Sans", style="Regular", line_gap=180)

# H
h = font.glyph("H", advance=640, clear=True)
h.rect(60, 0, STEM, CAP)
h.rect(640 - 60 - STEM, 0, STEM, CAP)
h.rect(60, 320, 640 - 120, BAR)
h.boolean("remove_overlap")

# O (ring with overshoot & horizontal contrast)
o_cap = font.glyph("O", advance=700, clear=True)
o_cap.ring(48, -OV, 604, CAP + 2 * OV, stem_x=STEM + 4, stem_y=BAR, tension=0.68)

# A (for kerning analysis)
a_cap = font.glyph("A", advance=640, clear=True)
p = a_cap.pen()
p.move(40, 0).line(270, CAP).line(370, CAP).line(600, 0).line(500, 0).line(440, 190).line(200, 190).line(140, 0).close()
a_cap.contour([(320, 560), (225, 265), (415, 265)], role="counter")

# V (loose kerning pair with A)
v_cap = font.glyph("V", advance=640, clear=True)
pv = v_cap.pen()
pv.move(40, CAP).line(140, CAP).line(320, 130).line(500, CAP).line(600, CAP).line(370, 0).line(270, 0).close()

# n (arch via modulated calligraphic stroke + stem)
n = font.glyph("n", advance=560, clear=True)
n.rect(60, 0, STEM - 6, XH)
n.stroke(
    [(105, 360), (260, XH + OV - 36), (455, 340), (455, 0)],
    width=STEM - 6,
    contrast_width=BAR - 6,
    angle=15,
    cap="butt",
)
n.boolean("remove_overlap")
n.simplify(1.0)
n.harmonize()

# o
o = font.glyph("o", advance=560, clear=True)
o.ring(42, -OV, 476, XH + 2 * OV, stem_x=STEM - 2, stem_y=BAR - 4, tension=0.66)

font.auto_space(mode="proportional", straight_bearing=64, round_bearing=36, open_bearing=42)
font.set_preview("HOnO AV")
"""


def test_run_glyph_script_dry_run_commit_and_undo() -> None:
    pid = server.manage_project(action="create", name="ScriptTest")["project_id"]

    dry = server.run_glyph_script(
        project_id=pid,
        expected_revision=0,
        label="Dry build",
        script=PARAMETRIC_SCRIPT,
        dry_run=True,
    )
    assert dry["dry_run"] is True
    assert dry["revision"] == 0
    assert dry["touched_glyph_count"] == 6
    assert dry["critique"]["score"] > 50
    assert server.read_font(pid)["revision"] == 0

    committed = server.run_glyph_script(
        project_id=pid,
        expected_revision=0,
        label="Build Relay Sans",
        script=PARAMETRIC_SCRIPT,
    )
    assert committed["revision"] == 1
    assert server.read_font(pid)["glyph_count"] == 6

    undone = server.history_step(pid, expected_revision=1, direction="undo")
    assert undone["revision"] == 2
    assert server.read_font(pid)["glyph_count"] == 1


@pytest.mark.parametrize(
    "bad_script",
    [
        "import os\nos.system('echo nope')",
        "open('/etc/passwd')",
        "x = font.__class__.__mro__",
    ],
)
def test_run_glyph_script_sandbox_blocks_unsafe_code(bad_script: str) -> None:
    pid = server.manage_project(action="create", name="SandboxTest")["project_id"]
    with pytest.raises(ValueError, match="Script line"):
        server.run_glyph_script(pid, 0, "Unsafe", bad_script)


def test_critique_kerning_and_visual_renders() -> None:
    pid = server.manage_project(action="create", name="CritiqueTest")["project_id"]
    server.run_glyph_script(pid, 0, "Build", PARAMETRIC_SCRIPT)

    report = server.critique_family(pid, include_kerning=True)
    assert 0 <= report["score"] <= 100
    assert report["stem_metrics"]["uppercase_vertical_median"] is not None
    assert report["overshoot"]["cap_top_overshoot"] is not None
    assert report["overshoot"]["cap_top_overshoot"] >= 10

    kern = report["kerning_analysis"]
    assert kern["checked_pairs"] >= 1
    assert any(p["pair"] == "AV" for p in kern["pairs"])

    # Critique sheet and all 3 specimen sheet modes return real PNGs
    crit_img = server.render_critique(pid, glyph_ids=["H", "O", "n", "o"])
    assert crit_img.structured_content is not None
    assert crit_img.content[1].type == "image"
    png_bytes = base64.b64decode(crit_img.content[1].data)
    assert png_bytes[:8] == b"\x89PNG\r\n\x1a\n"

    for mode in ("full", "spacing", "text"):
        spec = server.render_specimen(pid, mode=mode, text="HOnO AV")
        assert spec.content[1].type == "image"
        assert base64.b64decode(spec.content[1].data)[:8] == b"\x89PNG\r\n\x1a\n"


def test_import_specimen_sheet_and_studio_state_polling(tmp_path: Path) -> None:
    # Synthesize a crisp 2x2 black-on-white specimen grid (H, O, I, L)
    sheet = Image.new("L", (800, 800), 255)
    draw = ImageDraw.Draw(sheet)
    # Cell (0,0): H
    draw.rectangle((80, 70, 145, 330), fill=0)
    draw.rectangle((255, 70, 320, 330), fill=0)
    draw.rectangle((80, 180, 320, 230), fill=0)
    # Cell (1,0): O
    draw.ellipse((470, 65, 730, 335), fill=0)
    draw.ellipse((535, 120, 665, 280), fill=255)
    # Cell (0,1): I
    draw.rectangle((165, 470, 235, 730), fill=0)
    # Cell (1,1): L
    draw.rectangle((500, 470, 565, 730), fill=0)
    draw.rectangle((500, 675, 700, 730), fill=0)

    sheet_path = tmp_path / "grid.png"
    sheet.save(sheet_path)

    pid = server.manage_project(action="create", name="Traced")["project_id"]
    res = server.import_specimen_sheet(
        project_id=pid,
        expected_revision=0,
        path=str(sheet_path),
        characters="HOIL",
        cols=2,
        auto_space_mode="proportional",
    )
    assert res["revision"] == 1
    assert res["imported_count"] == 4
    assert len(server.read_font(pid, glyph_id="O")["glyph"]["contours"]) == 2

    # App-private studio_state snapshot + fast unchanged polling path
    snap = server.studio_state(pid)
    assert snap["unchanged"] is False
    assert snap["font_otf_base64"] != ""
    assert snap["critique"]["score"] >= 0

    poll = server.studio_state(pid, since_sequence=snap["sequence"])
    assert poll["unchanged"] is True
    assert "family" not in poll
