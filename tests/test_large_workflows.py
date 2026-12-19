"""Work bounds and semantic checks, independent of machine timing."""

from __future__ import annotations

import base64
import gzip
import json
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from fontTools.ttLib import TTFont
from mcp.client.client import Client

from fontcel import drawing, font, masters, server, snapshot, spacing, store, structure
from fontcel.model import Component, Contour, Family, Glyph, KernGroup, Master, Point
from scripts.benchmark_font import dense_font


def dense_project(tmp_path: Path, size: int = 96) -> str:
    source = tmp_path / "dense.ttf"
    source.write_bytes(dense_font(size))
    result = server.manage_project("import", path=str(source))
    assert result["imported_pairs"] == size**2
    return result["project_id"]


@pytest.mark.anyio
async def test_snapshot_chunks_are_bounded_and_revision_consistent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid = dense_project(tmp_path)
    expected = server.studio_state(pid)
    monkeypatch.setattr(snapshot, "_CHUNK", 16384)
    async with Client(server.mcp) as client:

        async def part(token: str) -> dict[str, Any]:
            res = await client.call_tool(
                "studio_state", {"project_id": pid, "transport": token}
            )
            assert not res.is_error
            assert res.structured_content
            assert not res.content
            return res.structured_content

        value = await part("gzip")
        assert value["continuation"]
        server.apply_edit(
            pid, 0, "Widen H", [{"op": "metrics", "glyph": "H", "advance": 800}]
        )
        chunks = []
        while True:
            data = base64.b64decode(value["gzip_base64"])
            assert len(data) <= snapshot._CHUNK
            chunks.append(data)
            if not value["continuation"]:
                break
            value = await part(value["continuation"])
    assert json.loads(gzip.decompress(b"".join(chunks))) == json.loads(
        json.dumps(expected)
    )
    with pytest.raises(ValueError, match="expired"):
        server.studio_state(pid, transport="invalid_32")
    # Legacy clients always receive the complete kerning map.
    assert (
        server.studio_state(pid, 0, True)["family"]["kerning"]
        == expected["family"]["kerning"]
    )
    delta = server.studio_state(pid, 0, True, transport="gzip")
    assert "kerning" not in delta["family"]
    assert [g["id"] for g in delta["family"]["glyphs"]] == ["H"]
    server.apply_edit(
        pid, 1, "Kern", [{"op": "kern_rule", "left": "H", "right": "O", "value": -70}]
    )
    changed = server.studio_state(pid, 0, True, transport="gzip")
    data = base64.b64decode(changed["gzip_base64"])
    while changed["continuation"]:
        changed = server.studio_state(pid, transport=changed["continuation"])
        data += base64.b64decode(changed["gzip_base64"])
    assert json.loads(gzip.decompress(data))["family"]["kerning"]["H/O"] == -70


def test_enum_pairs_match_explicit_gpos(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    family = store.read_document(dense_project(tmp_path, 40)).family
    family = family.model_copy(deep=True)
    family.kerning.update({"H/O": -80, "O/H": 0, "A/B": -1.6})
    names = font._export_glyph_names(family)
    packed = spacing.kern_features(family, names)
    assert "enum pos" in packed
    assert len(packed) < 2000
    raw = font.font_bytes(family, timestamp=1700000000)

    def expanded(f: Family, names: dict[str, str], **kwargs: Any) -> str:
        lines = []
        for pair, val in sorted(f.kerning.items()):
            a, b = pair.split("/")
            if val:
                lines.append(f"pos \\{names[a]} \\{names[b]} {round(val)};")
        return "feature kern {\n" + "\n".join(lines) + "\n} kern;"

    monkeypatch.setattr(font, "kern_features", expanded)
    reference = font.font_bytes(family, timestamp=1700000000)
    with TTFont(BytesIO(raw)) as actual, TTFont(BytesIO(reference)) as wanted:
        assert actual.getTableData("GPOS") == wanted.getTableData("GPOS")
    assert font.ShapingFont(family, raw).shape("HOH")["width"] == 3 * 620 - 80


def test_scoped_reads_and_metric_edits_isolate_shared_geometry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    component = Component(source="a", x=20, y=10)
    composite = Glyph(id="A", char="A", components=[component])
    family = store.read_document("forma").family.model_copy(deep=True)
    family.glyphs.append(composite)
    with store.database(True) as db:
        pid = store.insert(db, store.uid(), family)
    shared = store.read_document(pid).family
    before = shared.model_dump_json()
    calls = []
    original = drawing.instance

    def count(*args: Any, **kwargs: Any) -> list[Contour]:
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(drawing, "instance", count)
    server.read_font(pid, characters="no")
    assert not calls
    assert (
        server.read_font(pid, characters="AA")["glyphs"][0]["bearings"]
        == server.read_font(pid, glyph_id="A")["bearings"]
    )
    assert len(calls) == 2
    server.apply_edit(
        pid, 0, "Dry run", [{"op": "metrics", "glyph": "a", "left": 92}], dry_run=True
    )
    with pytest.raises(ValueError, match="Operation 2"):
        server.apply_edit(
            pid,
            0,
            "Bad edit",
            [
                {"op": "metrics", "glyph": "a", "left": 92},
                {"op": "metrics", "glyph": "gone", "advance": 400},
            ],
        )
    assert shared.model_dump_json() == before
    assert store.read_document(pid).revision == 0
    q = Glyph(
        id="q",
        char="q",
        contours=[
            Contour(
                curve_type="quadratic",
                points=[Point(x=0, y=0), Point(x=50, y=10, offcurves=[(10, 40)])],
            )
        ],
    )
    transformed = original(q, component)[0].points[1]
    assert transformed.offcurves == [(30, 50)]
    assert transformed.offcurves is not None
    transformed.offcurves.clear()
    assert q.contours[0].points[1].offcurves == [(10, 40)]


def test_compact_summary_omits_lists_without_changing_default(tmp_path: Path) -> None:
    pid = dense_project(tmp_path, 180)
    full = server.read_font(pid)
    short = server.read_font(pid, compact=True)
    assert short["sample_characters"] == full["characters"][:64]
    assert short["glyph_count"] == full["glyph_count"]
    assert short["unencoded_count"] == len(full["unencoded_glyphs"])
    assert len(server._compact_json(short)) < len(server._compact_json(full)) / 2


def test_shared_kerning_rows_match_unabridged_compilation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    f = store.read_document(dense_project(tmp_path, 130)).family.model_copy(deep=True)
    # Equal rows can contain multiple values. Zeros, aliases and unique
    # exceptions must survive re-sorting into glyph order.
    f.kerning.update({"H/O": -81, "O/H": 0, "A/B": -11, "C/B": -11})
    names = font._export_glyph_names(f)
    aliases: dict[str, str] = {}
    spacing.kern_features(f, names, shared_rows=aliases)
    assert len(aliases) == 126
    assert aliases[names["C"]] == names["A"]
    assert names["H"] not in aliases
    assert names["O"] not in aliases
    compiled = font.font_bytes(f, timestamp=1700000000)
    assert font.font_bytes(f, timestamp=1700000000) == compiled

    def original_rows(family: Family, names: dict[str, str], **kwargs: Any) -> str:
        return spacing.kern_features(family, names)

    monkeypatch.setattr(font, "kern_features", original_rows)
    assert font.font_bytes(f, timestamp=1700000000) == compiled
    with pytest.raises(ValueError, match="Unknown right kerning"):
        Family.model_validate_json(
            f.model_copy(update={"kerning": {"A/noSuchGlyph": -20}}).model_dump_json()
        )


def test_web_exports_reuse_only_matching_ttf_builds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = font.font_bytes
    builds = []
    family = store.read_document("forma").family.model_copy(
        update={"name": "Format cache"}
    )
    document = family.model_dump_json()
    reference = original(family, "woff2", timestamp=1700000000)

    def count(*args: Any, **kwargs: Any) -> bytes:
        builds.append(args[1])
        return original(*args, **kwargs)

    monkeypatch.setattr(font, "font_bytes", count)
    font.cached_font_bytes_for(document, family, "ttf", timestamp=1700000000)
    assert (
        font.cached_font_bytes_for(document, family, "woff2", timestamp=1700000000)
        == reference
    )
    assert builds == ["ttf"]


def test_compact_script_retains_diagnostics_and_revision() -> None:
    pid = store.create("Batch", characters="HO")
    args = {
        "project_id": pid,
        "expected_revision": 0,
        "label": "Draw",
        "include_critique": False,
        "script": """h = font.glyph("H")
h.rect(60, 0, 88, 700)
h.rect(492, 0, 88, 700)
font.glyph("O")
print("ready")""",
    }
    full = server.run_glyph_script(**args, dry_run=True)
    assert full["changed_glyph_ids"] == ["H"]
    assert full["touched_glyph_ids"] == ["H", "O"]
    short = server.run_glyph_script(**args, compact=True)
    assert short["revision"] == 1
    assert short["changed_glyph_count"] == 1
    assert short["touched_glyph_count"] == 2
    assert "changed_glyph_ids" not in short
    assert "touched_glyph_ids" not in short
    assert short["printed"] == ["ready"]
    assert short["look_again"] == full["look_again"]
    assert short["look_again"][0]["kind"] == "disconnected_parts"


def test_document_key_shared_across_reads_but_not_edits() -> None:
    initial = store.read_document("forma")
    assert initial.family.glyphs
    current = store.studio_bundle("forma").project
    assert current.data is store.read_document("forma").data
    server.apply_edit(
        "forma", 0, "Widen", [{"op": "metrics", "glyph": "a", "advance": 811}]
    )
    assert store.read_document("forma").data != current.data


def test_review_and_reopen_reuse_analysis_until_geometry_changes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    family = store.read_document("forma").family.model_copy(deep=True)
    family.glyphs.append(
        Glyph(id="A", char="A", components=[Component(source="a", x=60, y=20)])
    )
    with store.database(True) as db:
        pid = store.insert(db, store.uid(), family)
    standalone = server.render_specimen(pid, mode="review")
    cold = server.studio_state(pid)
    assert cold["bearings"]["A"][0] == cold["bearings"]["a"][0] + 60

    def redundant(*args: Any, **kwargs: Any) -> None:
        pytest.fail("A warm review or reopen expanded components again")

    with monkeypatch.context() as m:
        m.setattr(drawing, "instance", redundant)
        assert server.studio_state(pid) == cold
        warm = server.render_specimen(pid, mode="review")
        assert warm.content == standalone.content
        assert warm.structured_content == standalone.structured_content

    server.apply_edit(pid, 0, "Shift", [{"op": "metrics", "glyph": "a", "left": 90}])
    changed = server.studio_state(pid, 0, True)
    assert changed["bearings"]["A"][0] == 150
    assert server.render_specimen(pid, mode="review").content != warm.content


@pytest.mark.anyio
async def test_agent_review_past_page_32_and_targeted_queue(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base = store.read_document("forma").family.glyphs[0]
    glyphs = [
        Glyph(id=f"g{i}", char=chr(0x4E00 + i), contours=base.contours)
        for i in range(896)
    ]
    glyphs[0].unicodes = [ord("H")]
    glyphs.append(
        Glyph(id="alt", name="H.alt", contours=base.contours, status="review")
    )
    with store.database(True) as db:
        pid = store.insert(db, store.uid(), Family(name="Review", glyphs=glyphs))
    async with Client(server.mcp) as client:

        async def review(**args: Any) -> dict[str, Any]:
            result = await client.call_tool(
                "render_specimen", {"project_id": pid, "mode": "review", **args}
            )
            assert not result.is_error
            assert result.structured_content
            return result.structured_content

        first = await review()
        assert (first["pages"], first["next_page"], first["total_glyphs"]) == (
            33,
            2,
            897,
        )
        assert (await review(characters="H一"))["glyphs"] == ["g0"]
        assert server.read_font(pid, characters="H一")["glyphs"][0]["id"] == "g0"
        last = await review(page=33)
        assert last["glyphs"] == ["alt"]
        assert last["next_page"] is None

        def redundant(*args: Any, **kwargs: Any) -> None:
            pytest.fail("Pagination repeated whole-family measurements")

        with monkeypatch.context() as m:
            m.setattr(structure, "weight_issues", redundant)
            assert (await review(page=32))["next_page"] == 33
            assert (await review(review_status="review"))["glyphs"] == ["alt"]
            assert (await review(glyph_ids=["alt", "alt"]))["glyphs"] == ["alt"]
        server.apply_edit(
            pid,
            0,
            "Finish alternate",
            [
                {"op": "set_glyph_info", "glyph": "alt", "status": "approved"},
                {"op": "set_glyph_info", "glyph": "g0", "export": False},
            ],
        )
        assert (await review(review_status="approved"))["glyphs"] == ["alt"]
        assert (await review())["total_glyphs"] == 896
        for invalid in (
            {"page": 33},
            {"review_status": "review"},
            {"glyph_ids": ["absent"]},
            {"characters": "H", "glyph_ids": ["alt"]},
        ):
            result = await client.call_tool(
                "render_specimen", {"project_id": pid, "mode": "review", **invalid}
            )
            assert result.is_error


def test_instance_proofs_and_kern_comparison_are_read_only() -> None:
    pid = store.create("Proof", characters="HO")
    server.run_glyph_script(
        pid,
        0,
        "Draw",
        """for c in "HO":
    font.glyph(c, advance=600).rect(50,0,100,700)""",
    )
    server.apply_edit(
        pid,
        1,
        "Black",
        [
            {"op": "create_master", "id": "black", "name": "Black", "weight": 900},
            {
                "op": "kern_rule",
                "left": "H",
                "right": "O",
                "value": -120,
                "source": "black",
            },
            {
                "op": "set_proof_features",
                "features": {"kern": False, "extra": {"liga": False}},
            },
        ],
    )
    before = store.read_document(pid)
    for w, delta in [(400, 0), (650, -60), (900, -120)]:
        preview = server.studio_state(pid, proof_location={"wght": w})
        assert preview["mode"] == "proof"
        assert preview["revision"] == 2
        assert "family" not in preview
        raw = base64.b64decode(preview["font_otf_base64"])
        shaper = font.ShapingFont(before.family, raw)
        assert shaper.shape("HO")["width"] == 1200
        assert (
            shaper.shape("HO", shaper.features.model_copy(update={"kern": True}))[
                "width"
            ]
            == 1200 + delta
        )
        result = server.render_specimen(pid, mode="spacing", text="HOHO", weight=w)
        info = result.structured_content
        assert info
        assert info["delta"] == 2 * delta
        assert info["kern_off"] == 2400
    assert store.read_document(pid).data == before.data
    assert store.read_document(pid).revision == 2


def test_master_and_intermediate_proofs_keep_zero_kerning_exceptions() -> None:
    drawing = store.read_document("forma").family.glyphs[0]
    family = Family(
        name="Exceptions",
        glyphs=[Glyph(id=c, char=c, contours=drawing.contours) for c in "HOT"],
        kern_groups=[KernGroup(name="round", side="right", members=["O", "T"])],
        kerning={"H/@round": -90, "H/O": 0},
        masters=[
            Master(
                id="b",
                name="Black",
                weight=900,
                sparse=True,
                kerning={"H/@round": -110, "H/O": 0},
            )
        ],
    )
    for weight, adjusted in ((400, 1110), (650, 1100), (900, 1090)):
        instance = masters.instance(family, weight)
        assert font.shape(instance, "HO")["width"] == 1200
        assert font.shape(instance, "HT")["width"] == adjusted
