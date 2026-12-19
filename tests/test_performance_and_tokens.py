"""Regression tests for MCP token efficiency, schema compactness, and caching."""

from __future__ import annotations

import io
import json
import subprocess
import sys
from typing import get_args

import pytest
from mcp.client.client import Client
from PIL import Image

from fontcel import critique, font, proofing, server, store
from fontcel.model import Operation, schema_fingerprint


@pytest.mark.anyio
async def test_mcp_tool_schemas_are_compact_and_operations_guide_is_complete() -> None:
    async with Client(server.mcp) as client:
        tools = (await client.list_tools()).tools
        by_name = {t.name: t for t in tools}
        assert "apply_edit" in by_name
        apply_schema = json.dumps(
            by_name["apply_edit"].model_dump(by_alias=True, exclude_none=True),
            separators=(",", ":"),
        )
        total_schema = sum(
            len(
                json.dumps(
                    t.model_dump(by_alias=True, exclude_none=True),
                    separators=(",", ":"),
                )
            )
            for t in tools
        )
        # Keep per-turn tool schema overhead tightly bounded and title-free.
        assert len(apply_schema) < 1_500
        assert total_schema < 15_000
        for tool in tools:
            dumped = tool.model_dump(by_alias=True, exclude_none=True)
            assert '"title":' not in json.dumps(dumped["inputSchema"])
            if "outputSchema" in dumped:
                assert '"title":' not in json.dumps(dumped["outputSchema"])
                assert "properties" in dumped["outputSchema"]

        guide = await client.call_tool("read_guide", {"topic": "operations"})
        assert not guide.is_error
        text = "".join(c.text for c in guide.content if c.type == "text")
        op_names = {
            get_args(model.model_fields["op"].annotation)[0]
            for model in get_args(get_args(Operation)[0])
        }
        for op_name in op_names:
            assert f"`{op_name}`" in text


@pytest.mark.anyio
async def test_mcp_wire_json_is_compact_and_preserves_structured_content() -> None:
    async with Client(server.mcp) as client:
        res = await client.call_tool("read_font", {"project_id": "forma"})
        assert not res.is_error
        assert res.structured_content is not None
        text_blocks = [c.text for c in res.content if c.type == "text"]
        assert len(text_blocks) == 1
        wire = text_blocks[0]
        assert "\n" not in wire
        assert wire == json.dumps(
            res.structured_content, separators=(",", ":"), ensure_ascii=False
        )


@pytest.mark.anyio
async def test_apply_edit_dict_validation_reports_op_and_fields() -> None:
    pid = server.manage_project(action="create", name="ValErr")["project_id"]
    async with Client(server.mcp) as client:
        bad_field = await client.call_tool(
            "apply_edit",
            {
                "project_id": pid,
                "expected_revision": 0,
                "label": "Bad metrics",
                "operations": [{"op": "metrics", "glyph": "H", "advance": -50}],
            },
        )
        assert bad_field.is_error
        msg = "".join(c.text for c in bad_field.content if c.type == "text")
        assert "Operation 1 ('metrics')" in msg
        assert "Fields for 'metrics':" in msg
        assert "Nothing in this batch was saved" in msg

        bad_op = await client.call_tool(
            "apply_edit",
            {
                "project_id": pid,
                "expected_revision": 0,
                "label": "Unknown op",
                "operations": [{"op": "not_a_real_op"}],
            },
        )
        assert bad_op.is_error
        msg2 = "".join(c.text for c in bad_op.content if c.type == "text")
        assert "read_guide(topic='operations')" in msg2
        assert store.read_document(pid).revision == 0


def test_read_font_compacts_face_info_and_large_glyph_id_maps() -> None:
    chars = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    pid = server.manage_project(action="create", name="CompactRF", characters=chars)[
        "project_id"
    ]
    summary = server.read_font(pid)
    # Default-empty metadata fields are omitted while core fields stay present.
    assert summary["face_info"]["style"] == "Regular"
    assert summary["face_info"]["weight_class"] == 400
    assert "copyright" not in summary["face_info"]
    assert "license_url" not in summary["face_info"]
    # >16 glyphs with 1:1 char==id omits redundant glyph_ids map.
    assert "glyph_ids" not in summary
    assert "non_matching_glyph_ids" not in summary
    assert "axes" not in summary
    assert "instances" not in summary

    # Non-default face_info fields and mismatched glyph IDs still surface.
    rev = server.apply_edit(
        pid,
        0,
        "Set designer and rename A",
        [
            {
                "op": "set_font_info",
                "info": {"designer": "Ada Lovelace", "copyright": "2026 Studio"},
            },
            {"op": "rename_glyph", "glyph": "A", "new_id": "uc_A"},
        ],
    )["revision"]
    assert rev == 1
    summary2 = server.read_font(pid)
    assert summary2["face_info"]["designer"] == "Ada Lovelace"
    assert summary2["face_info"]["copyright"] == "2026 Studio"
    assert summary2["non_matching_glyph_ids"] == {"A": "uc_A"}


def test_no_internal_undo_steps_leak_and_per_glyph_caches_invalidate() -> None:
    pid = server.manage_project(action="create", name="CacheCheck", characters="HO")[
        "project_id"
    ]
    r1 = server.run_glyph_script(
        pid,
        0,
        "Draw broken H and clean O",
        """
h = font.glyph("H", advance=640, clear=True)
h.rect(60, 0, 88, 700)
h.rect(492, 0, 88, 700)
o = font.glyph("O", advance=680, clear=True)
o.ring(40, -12, 600, 724, stem_x=88, stem_y=76)
""",
    )
    assert "_undo_steps" not in r1
    assert any(
        issue["kind"] == "disconnected_parts" and issue["glyph"] == "H"
        for issue in r1["critique"]["top_issues"]
    )

    # Fix H (connect crossbar); cache must reflect the updated H immediately.
    r2 = server.run_glyph_script(
        pid,
        r1["revision"],
        "Connect H crossbar",
        """
h = font.glyph("H")
h.rect(60, 312, 520, 76)
h.remove_overlap()
""",
    )
    assert "_undo_steps" not in r2
    assert not any(
        issue["kind"] == "disconnected_parts" and issue["glyph"] == "H"
        for issue in r2["critique"]["top_issues"]
    )

    # apply_edit receipt must also never expose internal _undo_steps.
    r3 = server.apply_edit(
        pid,
        r2["revision"],
        "Adjust advance",
        [{"op": "metrics", "glyph": "O", "advance": 690}],
    )
    assert "_undo_steps" not in r3
    assert r3["history"]["undo_steps"] == 3


def test_kerning_analysis_compacts_ok_pairs_but_honors_explicit_pairs() -> None:
    pid = server.manage_project(
        action="create", name="KernCompact", characters="HOAVTWYo"
    )["project_id"]
    server.run_glyph_script(
        pid,
        0,
        "Draw letters",
        """
for ch in "HOAVTWYo":
    g = font.glyph(ch, advance=600, clear=True)
    h = 700 if ch.isupper() else 510
    g.rect(60, 0, 88, h)
    g.rect(452, 0, 88, h)
    g.rect(60, h // 2 - 38, 480, 76)
    g.remove_overlap()
""",
        include_critique=False,
    )
    fam = store.read_document(pid).family
    auto = critique.analyze_kerning(fam)
    assert auto["checked_pairs"] >= 6
    if auto["needing_adjustment"] == 0:
        assert len(auto["pairs"]) <= 5
    explicit = critique.analyze_kerning(fam, pairs=["AV", "AW", "AT", "AY", "TO", "To"])
    assert len(explicit["pairs"]) == 6


def test_studio_state_fast_unchanged_poll_and_incremental_update() -> None:
    pid = server.manage_project(action="create", name="PollFast", characters="HOno")[
        "project_id"
    ]
    full = server.studio_state(pid)
    assert full["unchanged"] is False
    unchanged = server.studio_state(
        pid, since_sequence=full["sequence"], only_changes=True
    )
    assert unchanged == {
        "unchanged": True,
        "project_id": pid,
        "revision": full["revision"],
        "sequence": full["sequence"],
    }
    server.apply_edit(
        pid,
        full["revision"],
        "Widen H",
        [{"op": "metrics", "glyph": "H", "advance": 720}],
    )
    inc = server.studio_state(pid, since_sequence=full["sequence"], only_changes=True)
    assert inc["unchanged"] is False
    assert [g["id"] for g in inc["family"]["glyphs"]] == ["H"]
    assert inc["glyph_order"] == ["H", "O", "n", "o"]


def test_schema_fingerprint_is_deterministic_across_subprocesses() -> None:
    expected = schema_fingerprint()
    other = subprocess.check_output(
        [
            sys.executable,
            "-c",
            "from fontcel.model import schema_fingerprint; print(schema_fingerprint())",
        ],
        text=True,
    ).strip()
    assert other == expected
    assert len(expected) == 16


def test_scoped_read_font_and_raw_glyph_omit_redundant_metadata() -> None:
    raw = server.read_font("forma", glyph_id="a")
    glyph = raw["glyph"]
    assert glyph["id"] == "a"
    assert "anchors" in glyph
    assert "components" in glyph
    for omitted in ("note", "layers", "guidelines", "color_layers", "lib", "category"):
        assert omitted not in glyph

    scoped = server.read_font("forma", characters="ao")
    assert "face_info" not in scoped
    assert "preview" not in scoped
    assert [g["char"] for g in scoped["glyphs"]] == ["a", "o"]
    for g in scoped["glyphs"]:
        for c in g["contours"]:
            for coord in c["bounds"]:
                assert round(coord, 1) == coord


def test_critique_omits_dead_selection_and_validate_omits_pass_details() -> None:
    rep = server.critique_family("forma")
    for issue in rep["top_issues"]:
        assert "selection" not in issue

    qa = server.validate_font("forma", format="otf", run_external=False)
    for chk in qa["checks"]:
        if chk["status"] == "pass":
            assert "details" not in chk


def test_otf_build_fea_cache_and_fast_preview_width_match_harfbuzz() -> None:
    pid = server.manage_project(action="create", name="OtfEquiv", characters="AVHO")[
        "project_id"
    ]
    r1 = server.run_glyph_script(
        pid,
        0,
        "Draw AVHO and kern",
        """
for ch in "AVHO":
    g = font.glyph(ch, advance=640, clear=True)
    g.rect(60, 0, 88, 700)
    g.rect(492, 0, 88, 700)
    g.rect(60, 312, 520, 76)
    g.remove_overlap()
font.kern("A", "V", -60)
font.set_preview("AVHO")
""",
    )
    fam = store.read_document(pid).family
    raw1 = font.font_bytes(fam, "otf", timestamp=1700000000)
    raw2 = font.font_bytes(fam, "otf", timestamp=1700000000)
    assert raw1 == raw2

    # apply_edit fast preview width must match HarfBuzz shaping exactly.
    edit_res = server.apply_edit(
        pid,
        r1["revision"],
        "Widen H",
        [{"op": "metrics", "glyph": "H", "advance": 680}],
    )
    doc = store.read_document(pid)
    shaped = font.ShapingFont(doc.family, font.font_bytes(doc.family, "otf")).shape(
        doc.family.preview
    )
    assert edit_res["proof"]["width"] == shaped["width"]
    assert edit_res["proof"]["error"] is None

    # Kerning analysis cache must invalidate when a kern pair changes.
    k1 = server.critique_family(pid, kerning_pairs=["AV"])["kerning_analysis"]
    rev = server.apply_edit(
        pid,
        edit_res["revision"],
        "Tighten AV",
        [{"op": "kern_rule", "left": "A", "right": "V", "value": -90}],
    )["revision"]
    assert rev == edit_res["revision"] + 1
    k2 = server.critique_family(pid, kerning_pairs=["AV"])["kerning_analysis"]
    assert k1["pairs"][0]["current_kern"] == -60
    assert k2["pairs"][0]["current_kern"] == -90


def test_proofing_sheets_encode_as_indexed_palette_png() -> None:
    fam = store.read_document("forma").family
    review_png, _ = proofing.review_sheet(fam)
    crit_png, _ = proofing.critique_sheet(fam, ["a"])
    for raw in (review_png, crit_png):
        with Image.open(io.BytesIO(raw)) as im:
            assert im.format == "PNG"
            assert im.mode == "P"
