"""Regression tests for Claude Desktop test findings, export validation, and guarded delete/recovery."""

from __future__ import annotations

import json
import subprocess
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
import uharfbuzz as hb
from fontTools.ttLib import TTFont
from pydantic import TypeAdapter

from fontcel import designspace, script_engine, server, store, validate
from fontcel.model import Operation

_OP_LIST: TypeAdapter[list[Operation]] = TypeAdapter(list[Operation])


def _ops(items: list[dict[str, Any]]) -> list[Operation]:
    return _OP_LIST.validate_python(items)


def test_run_glyph_script_fresh_build_dry_run_and_schema_mismatch_guard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created = server.manage_project(
        action="create", name="Script Repro", characters="HOno"
    )
    pid = created["project_id"]

    # Fresh build dry_run with simple rect/ring shapes succeeds cleanly
    dry = server.run_glyph_script(
        project_id=pid,
        expected_revision=0,
        label="Dry test H",
        script="""
g = font.glyph("H", advance=640, clear=True)
g.rect(70, 0, 160, 700)
g.rect(480, 0, 570, 700)
g.rect(160, 310, 480, 390)
g.remove_overlap()
""",
        dry_run=True,
    )
    assert dry["dry_run"] is True
    assert dry["revision"] == 0
    assert dry["touched_glyph_ids"] == ["H"]

    # Live script execution also succeeds and updates revision
    live = server.run_glyph_script(
        project_id=pid,
        expected_revision=0,
        label="Draw H O n o",
        script="""
h = font.glyph("H", advance=640, clear=True)
h.rect(70, 0, 160, 700)
h.rect(480, 0, 570, 700)
h.rect(160, 310, 480, 390)
h.remove_overlap()

o_cap = font.glyph("O", advance=720, clear=True)
o_cap.ring(40, -14, 640, 728, stem_x=90, stem_y=78)

n = font.glyph("n", advance=560, clear=True)
n.rect(70, 0, 155, 500)
n.rect(405, 0, 490, 500)
n.rect(155, 420, 405, 500)
n.remove_overlap()

o_low = font.glyph("o", advance=580, clear=True)
o_low.ring(35, -12, 510, 524, stem_x=82, stem_y=70)
""",
        dry_run=False,
    )
    assert live["revision"] == 1
    assert set(live["touched_glyph_ids"]) == {"H", "O", "n", "o"}

    # Simulate parent-vs-worker schema drift (the exact stale editable-install failure mode)
    real_run = subprocess.run

    def _stale_worker_run(
        *args: Any, **kwargs: Any
    ) -> subprocess.CompletedProcess[bytes]:
        job = json.loads(kwargs["input"].decode("utf-8"))
        job["schema_fingerprint"] = "0000000000000000"
        kwargs = {**kwargs, "input": json.dumps(job).encode("utf-8")}
        return real_run(*args, **kwargs)

    monkeypatch.setattr(subprocess, "run", _stale_worker_run)
    with pytest.raises(ValueError, match="SCHEMA_MISMATCH"):
        script_engine.execute_script(
            store.read_document(pid).family,
            'g = font.glyph("H"); g.rect(70, 0, 100, 700)',
        )


def test_project_creation_characters_and_consistent_readable_glyph_ids() -> None:
    created = server.manage_project(
        action="create", name="Multi Starter", characters="HOno"
    )
    pid = created["project_id"]
    assert created["glyph_count"] == 4
    assert created["characters"] == "HOno"
    assert created["glyph_ids"] == {"H": "H", "O": "O", "n": "n", "o": "o"}

    summary = server.read_font(pid)
    assert summary["characters"] == "HOno"
    assert summary["glyph_ids"] == {"H": "H", "O": "O", "n": "n", "o": "o"}

    # put_glyph without explicit id assigns a readable ID instead of a 32-char hex UUID
    rev = server.apply_edit(
        project_id=pid,
        expected_revision=0,
        label="Add A via put_glyph without id",
        operations=_ops([{"op": "put_glyph", "glyph": {"char": "A", "advance": 660}}]),
    )["revision"]
    summary2 = server.read_font(pid)
    assert summary2["glyph_ids"]["A"] == "A"
    assert server.read_font(pid, glyph_id="A")["glyph"]["id"] == "A"
    assert rev == 1


def test_regular_master_listed_and_zero_variation_rejected_then_validated() -> None:
    created = server.manage_project(
        action="create", name="Axis Check", characters="HOno"
    )
    pid = created["project_id"]
    rev = server.run_glyph_script(
        project_id=pid,
        expected_revision=0,
        label="Draw Regular HOno",
        script="""
h = font.glyph("H", advance=640, clear=True)
h.rect(70, 0, 90, 700)
h.rect(480, 0, 90, 700)
h.rect(160, 310, 320, 80)
h.remove_overlap()
o_cap = font.glyph("O", advance=720, clear=True)
o_cap.ring(40, -14, 640, 728, stem_x=90, stem_y=78)
n = font.glyph("n", advance=560, clear=True)
n.rect(70, 0, 85, 500)
n.rect(405, 0, 85, 500)
n.rect(155, 420, 250, 80)
n.remove_overlap()
o_low = font.glyph("o", advance=580, clear=True)
o_low.ring(35, -12, 510, 524, stem_x=82, stem_y=70)
""",
    )["revision"]

    # Even with only Regular, read_font lists the default Regular master explicitly
    before = server.read_font(pid)
    assert len(before["masters"]) == 1
    assert before["masters"][0]["id"] == "default"
    assert before["masters"][0]["is_default"] is True
    assert before["masters"][0]["name"] == "Regular"

    # Creating Bold without explicit ID gives readable master ID 'bold' + guidance note
    added = server.apply_edit(
        project_id=pid,
        expected_revision=rev,
        label="Create Bold master",
        operations=_ops([{"op": "create_master", "name": "Bold", "weight": 700}]),
    )
    rev = added["revision"]
    assert any("copy of" in note.lower() for note in added.get("notes", []))

    after_add = server.read_font(pid)
    assert len(after_add["masters"]) == 2
    assert after_add["masters"][0]["is_default"] is True
    bold_row = after_add["masters"][1]
    assert bold_row["id"] == "bold"
    assert bold_row["is_default"] is False
    assert bold_row["has_variation"] is False
    assert bold_row["changed_glyph_count"] == 0
    assert bold_row["unchanged_glyph_count"] == 4

    # Exporting a variable font while Bold is identical to Regular fails clearly
    with pytest.raises(ValueError, match="zero variation"):
        server.export_font(pid, format="variable_ttf", expected_revision=rev)

    # Even if forced via compile_variable(allow_no_variation=True), validate_bytes catches zero deltas!
    zero_vf = designspace.compile_variable(
        store.read_document(pid).family,
        outline_format="ttf",
        allow_no_variation=True,
    )
    zero_report = validate.validate_bytes(zero_vf, run_external=False)
    assert zero_report["ok"] is False
    var_check = next(c for c in zero_report["checks"] if c["id"] == "variable_tables")
    assert var_check["status"] == "fail"
    assert "zero outline" in var_check["message"]

    # Differentiate Bold via script, verify has_variation=True and validated variable export
    rev = server.run_glyph_script(
        project_id=pid,
        expected_revision=rev,
        label="Make Bold heavier",
        script="""
b = font.master("bold")
for ch in "HOno":
    g = b.glyph(ch)
    g.transform(scale_x=1.12)
    g.advance = round(g.advance * 1.12)
""",
    )["revision"]
    after_edit = server.read_font(pid)
    assert after_edit["masters"][1]["has_variation"] is True
    assert after_edit["masters"][1]["changed_glyph_count"] == 4

    var_ttf = server.export_font(pid, format="variable_ttf", expected_revision=rev)
    assert var_ttf["validation"]["ok"] is True
    vf_bytes = Path(var_ttf["path"]).read_bytes()
    hb_face = hb.Face(vf_bytes)
    hb_font = hb.Font(hb_face)
    widths: list[int] = []
    for w in (400.0, 700.0):
        hb_font.set_variations({"wght": w})
        buf = hb.Buffer()
        buf.add_str("HOno")
        buf.guess_segment_properties()
        hb.shape(hb_font, buf)
        widths.append(sum(p.x_advance for p in (buf.glyph_positions or ())))
    assert widths[1] > widths[0]


def test_edit_undo_redo_and_independently_validated_static_exports() -> None:
    created = server.manage_project(
        action="create", name="Validated Exports", characters="HOno"
    )
    pid = created["project_id"]
    rev = server.run_glyph_script(
        project_id=pid,
        expected_revision=0,
        label="Draw starter glyphs",
        script="""
h = font.glyph("H", advance=640, clear=True)
h.rect(70, 0, 90, 700)
h.rect(480, 0, 90, 700)
h.rect(160, 310, 320, 80)
h.remove_overlap()
o = font.glyph("O", advance=720, clear=True)
o.ring(40, -14, 640, 728, stem_x=90, stem_y=78)
n = font.glyph("n", advance=560, clear=True)
n.rect(70, 0, 85, 500)
n.rect(405, 0, 85, 500)
n.rect(155, 420, 250, 80)
n.remove_overlap()
lo = font.glyph("o", advance=580, clear=True)
lo.ring(35, -12, 510, 524, stem_x=82, stem_y=70)
""",
    )["revision"]

    # Edit advance, undo, verify restored, redo, verify reapplied
    rev2 = server.apply_edit(
        project_id=pid,
        expected_revision=rev,
        label="Widen H",
        operations=_ops([{"op": "metrics", "glyph": "H", "advance": 720}]),
    )["revision"]
    assert server.read_font(pid, glyph_id="H")["glyph"]["advance"] == 720

    rev3 = server.history_step(
        project_id=pid, expected_revision=rev2, direction="undo"
    )["revision"]
    assert server.read_font(pid, glyph_id="H")["glyph"]["advance"] == 640

    rev4 = server.history_step(
        project_id=pid, expected_revision=rev3, direction="redo"
    )["revision"]
    assert server.read_font(pid, glyph_id="H")["glyph"]["advance"] == 720

    # Every static binary export carries independent validation proof and parses cleanly
    for fmt in ("otf", "ttf", "woff", "woff2"):
        res = server.export_font(pid, format=fmt, expected_revision=rev4)
        assert res["validation"]["ok"] is True
        assert res["validation"]["format"] == fmt
        raw = Path(res["path"]).read_bytes()
        assert len(raw) > 200
        if fmt in ("otf", "ttf"):
            tt = TTFont(BytesIO(raw))
            assert "H" in tt.getGlyphOrder()
            assert tt["hmtx"]["H"][0] == 720


def test_guarded_project_delete_and_restore_preserves_history() -> None:
    created = server.manage_project(
        action="create", name="Disposable Demo", characters="HOno"
    )
    pid = created["project_id"]
    rev = server.apply_edit(
        project_id=pid,
        expected_revision=0,
        label="Widen H",
        operations=_ops([{"op": "metrics", "glyph": "H", "advance": 700}]),
    )["revision"]

    # Safeguard 1: confirm=False is refused
    with pytest.raises(ValueError, match="confirm=True"):
        server.manage_project(action="delete", project_id=pid, confirm=False)

    # Safeguard 2: stale expected_revision is refused
    with pytest.raises(ValueError, match="STALE_REVISION"):
        server.manage_project(
            action="delete", project_id=pid, expected_revision=0, confirm=True
        )

    # Delete with confirm=True moves project to recoverable trash
    deleted = server.manage_project(
        action="delete", project_id=pid, expected_revision=rev, confirm=True
    )
    assert deleted["deleted"] is True
    assert deleted["recoverable"] is True
    assert all(p["id"] != pid for p in server.manage_project(action="list")["projects"])
    trash = server.manage_project(action="list_deleted")["deleted_projects"]
    assert any(p["id"] == pid and p["name"] == "Disposable Demo" for p in trash)

    # Safeguard 3: cannot delete the last remaining active project ('forma')
    with pytest.raises(ValueError, match="only remaining project"):
        server.manage_project(action="delete", project_id="forma", confirm=True)

    # Restore brings back exact project, glyphs, revision, AND full undo history!
    restored = server.manage_project(action="restore", project_id=pid)
    assert restored["restored"] is True
    assert restored["revision"] == rev
    assert restored["glyph_count"] == 4
    assert server.read_font(pid, glyph_id="H")["glyph"]["advance"] == 700

    # Undo history survived delete + restore!
    undone = server.history_step(
        project_id=pid, expected_revision=rev, direction="undo"
    )
    assert server.read_font(pid, glyph_id="H")["glyph"]["advance"] == 600
    assert undone["action"] == "undo"


def test_in_project_entity_deletions_with_safeguards_and_undo() -> None:
    created = server.manage_project(
        action="create", name="Entity Delete", characters="HOno"
    )
    pid = created["project_id"]
    rev = server.run_glyph_script(
        project_id=pid,
        expected_revision=0,
        label="Draw H and O with anchor and Bold",
        script="""
h = font.glyph("H", advance=640, clear=True)
h.rect(70, 0, 90, 700)
h.rect(480, 0, 90, 700)
h.anchor("top", 320, 700)
o = font.glyph("O", advance=720, clear=True)
o.ring(40, -14, 640, 728, stem_x=90, stem_y=78)
font.kern("H", "O", -20)
b = font.master("bold", weight=700, name="Bold")
bh = b.glyph("H")
bh.transform(scale_x=1.1)
""",
    )["revision"]

    h_glyph = server.read_font(pid, glyph_id="H")["glyph"]
    c0_id = h_glyph["contours"][0]["id"]
    p0_id = h_glyph["contours"][0]["points"][0]["id"]

    # 1. Remove point (undoable)
    rev = server.apply_edit(
        project_id=pid,
        expected_revision=rev,
        label="Delete point",
        operations=_ops(
            [{"op": "remove_point", "glyph": "H", "contour": c0_id, "point": p0_id}]
        ),
    )["revision"]
    assert (
        len(server.read_font(pid, glyph_id="H")["glyph"]["contours"][0]["points"]) == 3
    )
    rev = server.history_step(pid, rev, "undo")["revision"]
    assert (
        len(server.read_font(pid, glyph_id="H")["glyph"]["contours"][0]["points"]) == 4
    )

    # 2. Remove contour (undoable)
    rev = server.apply_edit(
        project_id=pid,
        expected_revision=rev,
        label="Delete contour",
        operations=_ops([{"op": "remove_contour", "glyph": "H", "contour": c0_id}]),
    )["revision"]
    assert len(server.read_font(pid, glyph_id="H")["glyph"]["contours"]) == 1
    rev = server.history_step(pid, rev, "undo")["revision"]
    assert len(server.read_font(pid, glyph_id="H")["glyph"]["contours"]) == 2

    # 3. Cannot remove default master
    with pytest.raises(ValueError, match="default master"):
        server.apply_edit(
            project_id=pid,
            expected_revision=rev,
            label="Bad master delete",
            operations=_ops([{"op": "remove_master", "source": "default"}]),
        )

    # 4. Remove non-default master via script + undo
    rev = server.run_glyph_script(
        project_id=pid,
        expected_revision=rev,
        label="Remove Bold and anchor and glyph n",
        script="""
font.remove_master("bold")
font.glyph("H").remove_anchor("top")
font.remove_glyph("n")
""",
    )["revision"]
    after_script = server.read_font(pid)
    assert len(after_script["masters"]) == 1
    assert "n" not in after_script["characters"]
    assert server.read_font(pid, glyph_id="H")["glyph"]["anchors"] == []

    # Undo restores Bold, anchor, and glyph n cleanly!
    rev = server.history_step(pid, rev, "undo")["revision"]
    restored = server.read_font(pid)
    assert len(restored["masters"]) == 2
    assert "n" in restored["characters"]
    assert len(server.read_font(pid, glyph_id="H")["glyph"]["anchors"]) == 1

    # 5. Component dependency guard when removing glyph
    rev = server.apply_edit(
        project_id=pid,
        expected_revision=rev,
        label="Reference H from o",
        operations=_ops(
            [
                {
                    "op": "set_component",
                    "glyph": "o",
                    "component": {"source": "H", "x": 0, "y": 0},
                }
            ]
        ),
    )["revision"]
    with pytest.raises(ValueError, match="referenced by"):
        server.apply_edit(
            project_id=pid,
            expected_revision=rev,
            label="Blocked delete H",
            operations=_ops([{"op": "remove_glyph", "glyph": "H"}]),
        )
