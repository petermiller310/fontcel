"""End-to-end tests for revision snapshots, Diffenator3 integration, and static/variable export diffs."""

from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path
from typing import Any

import pytest
from mcp.client.client import Client
from starlette.testclient import TestClient

from fontcel import diff, opentype, server, store


def _draw_starter_script(*, broken_h: bool = False) -> str:
    h_bar = "" if broken_h else "h.rect(60, 312, 480, 76); h.remove_overlap()"
    return f"""
h = font.glyph("H", advance=620, clear=True)
h.rect(60, 0, 88, 700)
h.rect(472, 0, 88, 700)
{h_bar}
o = font.glyph("O", advance=660, clear=True)
o.ring(40, -10, 580, 720, stem_x=88, stem_y=76)
a = font.glyph("A", advance=620, clear=True)
a.rect(60, 0, 88, 700)
a.rect(472, 0, 88, 700)
a.rect(60, 260, 480, 72)
a.remove_overlap()
v = font.glyph("V", advance=620, clear=True)
v.rect(60, 0, 88, 700)
v.rect(472, 0, 88, 700)
v.rect(60, 0, 480, 72)
v.remove_overlap()
"""


def test_revision_listing_retrieval_and_undo_branch_safety() -> None:
    pid = server.manage_project(action="create", name="RevTest", characters="HO")[
        "project_id"
    ]
    r1 = server.apply_edit(
        pid, 0, "Advance 620", [{"op": "metrics", "glyph": "H", "advance": 620}]
    )["revision"]
    r2 = server.apply_edit(
        pid, r1, "Advance 650", [{"op": "metrics", "glyph": "H", "advance": 650}]
    )["revision"]
    r3 = server.apply_edit(
        pid, r2, "Advance 690", [{"op": "metrics", "glyph": "H", "advance": 690}]
    )["revision"]
    assert (r1, r2, r3) == (1, 2, 3)

    # Undo r3 -> r4 (cursor back to step 2), then branch with a new edit r5 (overwrites step 3).
    r4 = server.history_step(pid, r3, "undo")["revision"]
    assert r4 == 4
    r5 = server.apply_edit(
        pid, r4, "Advance 710", [{"op": "metrics", "glyph": "H", "advance": 710}]
    )["revision"]
    assert r5 == 5

    revs = store.list_revisions(pid)
    rev_nums = [int(r["revision"]) for r in revs]
    assert rev_nums == [5, 2, 1, 0]
    assert revs[0]["current"] is True

    assert store.read_revision(pid, 0).family.glyphs[0].advance == 600
    assert store.read_revision(pid, 1).family.glyphs[0].advance == 620
    assert store.read_revision(pid, 2).family.glyphs[0].advance == 650
    assert store.read_revision(pid, 5).family.glyphs[0].advance == 710

    # Overwritten revision 3 must be refused clearly rather than returning r5's doc.
    with pytest.raises(ValueError, match="Revision 3 is not retained"):
        store.read_revision(pid, 3)


def test_compare_revisions_real_static_exports_and_critique_delta() -> None:
    pid = server.manage_project(action="create", name="DiffSans", characters="HOAV")[
        "project_id"
    ]
    r1 = server.run_glyph_script(
        pid, 0, "Initial broken H", _draw_starter_script(broken_h=True)
    )["revision"]

    # Fix H crossbar, widen O, add kerning A/V, add glyph T, and adjust cap height.
    r2 = server.run_glyph_script(
        pid,
        r1,
        "Fix H, widen O, add T",
        """
h = font.glyph("H")
h.rect(60, 312, 480, 76)
h.remove_overlap()
o = font.glyph("O", advance=700)
t = font.glyph("T", advance=580, clear=True)
t.rect(40, 624, 500, 76)
t.rect(246, 0, 88, 700)
t.remove_overlap()
""",
    )["revision"]
    r3 = server.apply_edit(
        pid,
        r2,
        "Kern AV and raise cap",
        [
            {"op": "kern_rule", "left": "A", "right": "V", "value": -65},
            {
                "op": "vertical_metrics",
                "metrics": {
                    "ascender": 820,
                    "cap_height": 720,
                    "x_height": 520,
                    "descender": -200,
                },
            },
        ],
    )["revision"]

    for fmt in ("ttf", "otf", "woff2"):
        rep = server.compare_revisions(
            project_id=pid,
            before_revision=r1,
            after_revision=r3,
            format=fmt,
            words=["AV", "HOAV"],
            engine="builtin",
            html_report=(fmt == "ttf"),
            include_preview_fonts=(fmt == "ttf"),
        )
        assert rep["engine"] == "builtin"
        assert rep["format"] == fmt
        assert rep["summary"]["changed"] is True
        assert rep["summary"]["counts"]["added_glyphs"] >= 1
        assert any(g["char"] == "T" for g in rep["cmap"]["added"])
        by_glyph = {g["glyph"]: g for g in rep["glyphs"]}
        assert "H" in by_glyph
        assert by_glyph["H"]["outline_changed"] is True
        assert by_glyph["H"]["differing_pixels"] > 0
        assert "O" in by_glyph
        assert by_glyph["O"]["advance_delta"] == 40
        assert rep["kerning"]["total_changes"] >= 1
        assert any(
            k["pair"] == "A/V" and k["value"] == -65 for k in rep["kerning"]["added"]
        )
        assert any(m["field"] == "OS/2.sCapHeight" for m in rep["metrics"])
        assert any(w["word"] == "AV" and w["width_delta"] == -65 for w in rep["words"])
        assert rep["critique_delta"]["score_delta"] >= 0
        assert any(
            it["kind"] == "disconnected_parts" and it["glyph"] == "H"
            for it in rep["critique_delta"]["resolved_issues"]
        )
        if fmt == "ttf":
            assert "preview_fonts" in rep
            assert rep["html_report"]["engine"] == "builtin"
            assert Path(rep["html_report"]["path"]).is_file()
            app = server.mcp.streamable_http_app()
            client = TestClient(app)
            dl = client.get(rep["html_report"]["download_url"])
            assert dl.status_code == 200
            assert "DiffSans" in dl.text

    # Comparing a revision against itself reports unchanged.
    same = server.compare_revisions(
        project_id=pid,
        before_revision=r3,
        after_revision=r3,
        format="ttf",
        engine="builtin",
    )
    assert same["summary"]["changed"] is False
    assert same["summary"]["counts"]["modified_glyphs"] == 0


def test_compare_revisions_real_variable_ttf_and_cff2_multi_axis() -> None:
    pid = server.manage_project(action="create", name="VarDiff", characters="HOAV")[
        "project_id"
    ]
    r1 = server.run_glyph_script(
        pid,
        0,
        "Draw Regular and variable masters",
        """
for ch, adv in [("H", 620), ("O", 660), ("A", 620), ("V", 620)]:
    g = font.glyph(ch, advance=adv, clear=True)
    g.rect(60, 0, 88, 700)
    g.rect(adv - 148, 0, 88, 700)
""",
    )["revision"]
    r2 = server.apply_edit(
        pid,
        r1,
        "Add axes, masters, and instances",
        [
            {
                "op": "set_axes",
                "axes": [
                    {
                        "tag": "wght",
                        "name": "Weight",
                        "minimum": 400,
                        "default": 400,
                        "maximum": 700,
                    },
                    {
                        "tag": "wdth",
                        "name": "Width",
                        "minimum": 100,
                        "default": 100,
                        "maximum": 120,
                    },
                ],
            },
            {
                "op": "create_master",
                "name": "Bold",
                "weight": 700,
                "location": {"wght": 700, "wdth": 100},
            },
            {
                "op": "create_master",
                "name": "Wide",
                "weight": 400,
                "location": {"wght": 400, "wdth": 120},
            },
            {
                "op": "set_instances",
                "instances": [
                    {
                        "id": "reg",
                        "name": "Regular",
                        "style": "Regular",
                        "location": {"wght": 400, "wdth": 100},
                    },
                    {
                        "id": "bld",
                        "name": "Bold",
                        "style": "Bold",
                        "location": {"wght": 700, "wdth": 100},
                    },
                    {
                        "id": "wid",
                        "name": "Wide",
                        "style": "Wide",
                        "location": {"wght": 400, "wdth": 120},
                    },
                ],
            },
        ],
    )["revision"]

    fam2 = store.read_document(pid).family
    bold_id = next(m.id for m in fam2.masters if m.name == "Bold")
    wide_id = next(m.id for m in fam2.masters if m.name == "Wide")

    # Give initial real variation on Bold and Wide masters.
    r3 = server.run_glyph_script(
        pid,
        r2,
        "Initial Bold and Wide variation",
        f"""
for ch, adv in [("H", 620), ("O", 660), ("A", 620), ("V", 620)]:
    b = font.master({bold_id!r}).glyph(ch, advance=adv + 40, clear=True)
    b.rect(50, 0, 128, 700)
    b.rect(adv + 40 - 178, 0, 128, 700)
    w = font.master({wide_id!r}).glyph(ch, advance=adv + 100, clear=True)
    w.rect(60, 0, 88, 700)
    w.rect(adv + 100 - 148, 0, 88, 700)
""",
    )["revision"]

    # Now at r4, change ONLY Bold H (+80 advance & thicker stems), leaving Regular untouched!
    r4 = server.run_glyph_script(
        pid,
        r3,
        "Widen Bold H only",
        f"""
b = font.master({bold_id!r}).glyph("H", advance=740, clear=True)
b.rect(40, 0, 150, 700)
b.rect(550, 0, 150, 700)
""",
    )["revision"]

    # Auto format must pick variable_ttf when both revisions have compatible variation masters.
    rep_auto = server.compare_revisions(
        project_id=pid,
        before_revision=r3,
        after_revision=r4,
        format="auto",
        engine="builtin",
    )
    assert rep_auto["format"] == "variable_ttf"
    assert rep_auto["before"]["is_variable"] is True
    assert rep_auto["after"]["is_variable"] is True
    by_loc = {loc["location"]: loc for loc in rep_auto["locations"]}
    assert "Regular" in by_loc
    assert "Bold" in by_loc
    assert by_loc["Regular"]["modified_glyph_count"] == 0
    bold_glyphs = {g["glyph"]: g for g in by_loc["Bold"]["glyphs"]}
    assert bold_glyphs["H"]["advance_delta"] == 80
    assert bold_glyphs["H"]["outline_changed"] is True
    assert bold_glyphs["H"]["differing_pixels"] > 0

    # Variable CFF2 and Variable WOFF2 with explicit custom location coordinate.
    for fmt in ("variable_otf", "variable_woff2"):
        rep_loc = server.compare_revisions(
            project_id=pid,
            before_revision=r3,
            after_revision=r4,
            format=fmt,
            location={"wght": 700, "wdth": 100},
            engine="builtin",
        )
        assert rep_loc["format"] == fmt
        assert len(rep_loc["locations"]) == 1
        loc_glyphs = {g["glyph"]: g for g in rep_loc["locations"][0]["glyphs"]}
        assert loc_glyphs["H"]["advance_delta"] == 80


def test_compare_exported_font_files_and_file_to_revision() -> None:
    pid = server.manage_project(action="create", name="FileDiff", characters="HO")[
        "project_id"
    ]
    r1 = server.run_glyph_script(
        pid,
        0,
        "Draw HO",
        """
h = font.glyph("H", advance=600, clear=True)
h.rect(60, 0, 88, 700)
h.rect(452, 0, 88, 700)
h.rect(60, 312, 480, 76)
h.remove_overlap()
o = font.glyph("O", advance=640, clear=True)
o.ring(40, -10, 560, 720, stem_x=88, stem_y=76)
""",
    )["revision"]
    exp1 = server.export_font(pid, format="woff2")
    server.apply_edit(
        pid, r1, "Widen H", [{"op": "metrics", "glyph": "H", "advance": 680}]
    )
    exp2 = server.export_font(pid, format="woff2")

    # Compare two exported WOFF2 files directly
    rep_files = server.compare_revisions(
        before_path=exp1["path"],
        after_path=exp2["path"],
        engine="builtin",
    )
    assert rep_files["before"]["format"] == "woff2"
    assert rep_files["after"]["format"] == "woff2"
    assert any(
        g["glyph"] == "H" and g["advance_delta"] == 80 for g in rep_files["glyphs"]
    )

    # Compare older exported file against current project revision
    rep_mixed = server.compare_revisions(
        project_id=pid,
        before_path=exp1["path"],
        engine="builtin",
    )
    assert rep_mixed["project_id"] == pid
    assert any(
        g["glyph"] == "H" and g["advance_delta"] == 80 for g in rep_mixed["glyphs"]
    )


def test_diffenator3_cli_integration_json_html_locations_and_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify exact Diffenator3 v1.1.4 CLI invocation, JSON parsing, HTML serving, and error handling."""
    pid = server.manage_project(action="create", name="D3Test", characters="HO")[
        "project_id"
    ]
    r1 = server.run_glyph_script(
        pid,
        0,
        "Initial HO",
        """
h = font.glyph("H", advance=600, clear=True)
h.rect(60, 0, 88, 700)
h.rect(452, 0, 88, 700)
h.rect(60, 312, 480, 76)
h.remove_overlap()
o = font.glyph("O", advance=640, clear=True)
o.ring(40, -10, 560, 720, stem_x=88, stem_y=76)
""",
    )["revision"]
    r2 = server.apply_edit(
        pid, r1, "Widen H", [{"op": "metrics", "glyph": "H", "advance": 660}]
    )["revision"]

    argv_log = tmp_path / "argv.json"
    fake_d3 = tmp_path / "diffenator3"
    fake_d3.write_text(
        f"""#!{sys.executable}
import json, pathlib, sys

args = sys.argv[1:]
if "--version" in args:
    print("diffenator3 1.1.4")
    raise SystemExit(0)

log_path = pathlib.Path({str(argv_log)!r})
recorded = json.loads(log_path.read_text()) if log_path.exists() else []
recorded.append(args)
log_path.write_text(json.dumps(recorded))

font1 = pathlib.Path(args[-2]).read_bytes()
font2 = pathlib.Path(args[-1]).read_bytes()
assert font1[:4] in (b"OTTO", b"\\x00\\x01\\x00\\x00"), f"expected SFNT, got {{font1[:4]!r}}"
assert font2[:4] in (b"OTTO", b"\\x00\\x01\\x00\\x00"), f"expected SFNT, got {{font2[:4]!r}}"

if "--html" in args:
    out_dir = pathlib.Path(args[args.index("--output") + 1])
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "diffenator.html").write_text("<html><body>Diffenator3 HTML Report</body></html>")
    (out_dir / "report.js").write_text("window.__d3 = true;")
    raise SystemExit(0)

if "--json" in args:
    loc = args[args.index("--location") + 1] if "--location" in args else "default"
    payload = {{
        "tables": {{"hmtx": {{"H": [600, 660]}}}},
        "signature_summary": {{
            "changed_glyphs": 1,
            "identical_glyphs": 1,
            "missing_glyphs": [],
            "new_glyphs": [],
            "uncertain_glyphs": 0,
            "single_adjustments": 0,
            "pair_adjustments": 0,
            "mark_adjustments": 0,
            "cursive_adjustments": 0,
            "positioning_unmodelled": False,
            "mapping_failed": False,
            "changed_locations": [loc],
            "overview": "1 glyph differs (H)",
            "points": ["1 glyph differs in outline or advance width: H."]
        }},
        "cmap_diff": {{"missing": [], "new": []}},
        "languages": {{
            "English": {{"level_a": "Supported", "score_a": 1.0, "fixes_a": 0, "level_b": "Supported", "score_b": 1.0, "fixes_b": 0}},
            "French": {{"level_a": "Incomplete", "score_a": 0.5, "fixes_a": 2, "level_b": "Supported", "score_b": 1.0, "fixes_b": 0}}
        }},
        "locations": [{{
            "location": loc,
            "coords": {{"wght": 700.0}} if "wght" in loc else {{}},
            "glyphs": [{{
                "string": "H",
                "name": "LATIN CAPITAL LETTER H",
                "unicode": "0048",
                "differing_pixels": 42,
                "location": loc,
                "has_overlap_difference": False
            }}],
            "words": {{
                "custom_words.txt": [{{
                    "word": "HO",
                    "buffer_a": "H:600|O:640",
                    "buffer_b": "H:660|O:640",
                    "differing_pixels": 55,
                    "ot_features": "",
                    "lang": "",
                    "location": loc,
                    "has_overlap_difference": False
                }}]
            }}
        }}]
    }}
    print(json.dumps(payload))
    raise SystemExit(0)
""",
        encoding="utf-8",
    )
    os.chmod(fake_d3, 0o755)
    monkeypatch.setenv("FONTCEL_DIFFENATOR3", str(fake_d3))
    diff._VERSION_CACHE.clear()

    assert opentype.available_external_tools()["diffenator3"] == str(fake_d3)

    rep = server.compare_revisions(
        project_id=pid,
        before_revision=r1,
        after_revision=r2,
        format="woff2",  # Must transparently unpack to SFNT for diffenator3!
        location={"wght": 700},
        words=["HO"],
        engine="auto",
        html_report=True,
        include_languages=True,
    )
    assert rep["engine"] == "diffenator3"
    assert rep["diffenator3"]["used"] is True
    assert rep["diffenator3"]["version"] == "diffenator3 1.1.4"
    assert rep["summary"]["overview"] == "1 glyph differs (H)"
    assert rep["diffenator3_tables"] == ["hmtx"]
    # Only changed languages are kept (English unchanged filtered out, French kept).
    assert [lang["language"] for lang in rep["languages"]] == ["French"]
    assert rep["diffenator3_locations"][0]["glyphs"][0]["differing_pixels"] == 42
    assert rep["diffenator3_locations"][0]["words"][0]["word"] == "HO"
    assert rep["html_report"]["engine"] == "diffenator3"

    invocations: list[list[str]] = json.loads(argv_log.read_text())
    assert len(invocations) == 2
    assert "--json" in invocations[0]
    assert "--quiet" in invocations[0]
    assert "--location" in invocations[0]
    assert "wght=700" in invocations[0]
    assert "--custom-wordlists" in invocations[0]
    assert "--no-languages" not in invocations[0]
    assert "--html" in invocations[1]
    assert "--output" in invocations[1]

    # Verify both HTML and sibling JS asset serve cleanly over /exports/... and traversal is blocked.
    app = server.mcp.streamable_http_app()
    client = TestClient(app)
    html_url = rep["html_report"]["download_url"]
    assert client.get(html_url).status_code == 200
    js_url = html_url.rsplit("/", 1)[0] + "/report.js"
    js_resp = client.get(js_url)
    assert js_resp.status_code == 200
    assert "window.__d3" in js_resp.text
    assert client.get(f"/exports/{pid}/../studio.sqlite3").status_code in (400, 404)

    # Failing binary: engine="auto" falls back cleanly to builtin; engine="diffenator3" raises clearly.
    fake_d3.write_text("#!/bin/sh\necho 'boom' >&2\nexit 2\n", encoding="utf-8")
    os.chmod(fake_d3, stat.S_IRWXU)
    fallback = server.compare_revisions(
        project_id=pid, before_revision=r1, after_revision=r2, engine="auto"
    )
    assert fallback["engine"] == "builtin"
    assert fallback["diffenator3"]["used"] is False
    assert "boom" in fallback["diffenator3"]["error"]

    with pytest.raises(ValueError, match="diffenator3 failed"):
        server.compare_revisions(
            project_id=pid, before_revision=r1, after_revision=r2, engine="diffenator3"
        )

    # Missing binary: engine="diffenator3" gives clear setup hint.
    monkeypatch.delenv("FONTCEL_DIFFENATOR3")
    monkeypatch.setattr(diff, "find_diffenator3", lambda: None)
    with pytest.raises(ValueError, match="googlefonts/diffenator3"):
        server.compare_revisions(
            project_id=pid, before_revision=r1, after_revision=r2, engine="diffenator3"
        )


@pytest.mark.anyio
async def test_compare_revisions_mcp_wire_call() -> None:
    pid = server.manage_project(action="create", name="McpDiff", characters="HO")[
        "project_id"
    ]
    server.apply_edit(
        pid, 0, "Widen H", [{"op": "metrics", "glyph": "H", "advance": 660}]
    )
    async with Client(server.mcp) as client:
        res = await client.call_tool(
            "compare_revisions", {"project_id": pid, "engine": "builtin"}
        )
        assert not res.is_error
        assert res.structured_content is not None
        payload: dict[str, Any] = res.structured_content
        assert payload["project_id"] == pid
        assert payload["before_revision"] == 0
        assert payload["after_revision"] == 1
        assert payload["summary"]["counts"]["locations_checked"] >= 1
