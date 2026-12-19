"""Failures seen in a real Claude Desktop run, replayed through an MCP client."""

from __future__ import annotations

import sqlite3
from typing import Any

import pytest
from mcp.client.client import Client

from fontcel import drawing, errors, server, store, structure
from fontcel.model import Family, Glyph


def rect(
    cid: str, x: int, y: int, w: int, h: int, role: str = "outline"
) -> dict[str, Any]:
    corners = [(x, y), (x + w, y), (x + w, y + h), (x, y + h)]
    return {
        "id": cid,
        "role": role,
        "points": [
            {"id": f"{cid}-{i}", "x": px, "y": py} for i, (px, py) in enumerate(corners)
        ],
    }


def put(
    gid: str, char: str, *contours: dict[str, Any], name: str | None = None
) -> dict[str, Any]:
    return {
        "op": "put_glyph",
        "glyph": {
            "id": gid,
            "char": char,
            "name": name,
            "advance": 600,
            "contours": list(contours),
        },
    }


def combine(glyph: str, action: str, *contours: str) -> dict[str, Any]:
    return {
        "op": "boolean",
        "glyph": glyph,
        "action": action,
        "contours": list(contours),
    }


async def call(name: str, **args: Any) -> tuple[bool, str, dict[str, Any]]:
    async with Client(server.mcp) as client:
        result = await client.call_tool(name, args)
    text = "".join(c.text for c in result.content if c.type == "text")
    return bool(result.is_error), text, result.structured_content or {}


async def save(
    pid: str, rev: int, *ops: dict[str, Any], author: str = "Assistant"
) -> tuple[bool, str, dict[str, Any]]:
    return await call(
        "apply_edit",
        project_id=pid,
        expected_revision=rev,
        label="Test",
        operations=list(ops),
        author=author,
    )


@pytest.fixture
def pid() -> str:
    return server.manage_project(action="create", name="Replay")["project_id"]


def ink(contours: Any) -> float:
    return abs(drawing.ink_path(contours).area)


def glyph(pid: str, gid: str) -> Glyph:
    family = store.read_document(pid).family
    return next(g for g in family.glyphs if g.id == gid)


# Error text


@pytest.mark.anyio
async def test_stale_revision_reaches_the_agent(pid: str) -> None:
    await save(pid, 0, put("uc_E", "E", rect("stem", 0, 0, 90, 700)))
    failed, text, _ = await save(pid, 0, put("uc_E", "E", rect("bar", 0, 0, 9, 9)))
    assert failed
    assert "STALE_REVISION" in text
    assert "uc_E" in text
    assert "revision 1" in text
    assert "expected_revision=1" in text


@pytest.mark.anyio
async def test_unknown_contour_names_the_step_and_the_choices(pid: str) -> None:
    failed, text, _ = await save(
        pid,
        0,
        put("uc_B", "B", rect("t1", 0, 0, 90, 700), rect("b1", 50, 0, 90, 300)),
        combine("uc_B", "union", "t1", "b1"),
        combine("uc_B", "subtract", "t1", "b1"),
    )
    assert failed
    assert "Operation 3 (boolean)" in text
    assert "'b1'" in text
    assert "Available: t1 (outline)" in text
    assert "Operation 2 merged 'b1' into 't1'" in text
    assert "Nothing in this batch was saved" in text
    assert store.read_document(pid).revision == 0


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("operation", "expected"),
    [
        (put("probe", "", rect("a", 0, 0, 9, 9)), ["'probe'", "glyph.name"]),
        (
            put("uc_E", "E", rect("a", 0, 0, 9, 9), rect("a", 0, 0, 5, 5)),
            ["'uc_E'", "'a'", "twice"],
        ),
        (put("second", "H"), ["'H'", "already belongs"]),
        (combine("uc_0", "union"), ["Unknown glyph ID 'uc_0'", "Did you mean"]),
    ],
)
async def test_invalid_glyphs_say_which_and_why(
    pid: str, operation: dict[str, Any], expected: list[str]
) -> None:
    fine = put("uc_O", "O", rect("o", 0, 0, 90, 700))
    failed, text, _ = await save(pid, 0, fine, operation)
    assert failed
    for part in ("Operation 2", *expected):
        assert part in text


@pytest.mark.anyio
async def test_unknown_project_and_missing_file_are_explained() -> None:
    failed, text, _ = await call("read_font", project_id="nope")
    assert failed
    assert "manage_project(action='list')" in text
    failed, text, _ = await call("manage_project", action="import", path="/no/x.ttf")
    assert failed
    assert "/no/x.ttf" in text


@pytest.mark.anyio
async def test_unexpected_crashes_stay_private(
    pid: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def crash(*_args: object) -> None:
        raise RuntimeError("secret path")

    monkeypatch.setattr(store, "read_document", crash)
    failed, text, _ = await call("read_font", project_id=pid)
    assert failed
    assert "secret" not in text


def test_a_locked_database_tells_the_agent_to_resend() -> None:
    text = errors.explain(sqlite3.OperationalError("database is locked"))
    assert text is not None
    assert text.startswith("BUSY")
    assert "again" in text


# Batches that should simply work


@pytest.mark.anyio
async def test_contour_ids_may_repeat_in_different_glyphs(pid: str) -> None:
    failed, text, _ = await save(
        pid,
        0,
        put("uc_E", "E", rect("stem", 0, 0, 90, 700)),
        put("uc_F", "F", rect("stem", 0, 0, 90, 700)),
    )
    assert not failed, text
    exported = server.export_font(pid, format="ufo")
    again = server.manage_project(action="import", path=exported["path"])
    assert server.read_font(again["project_id"])["glyph_count"] == 3


@pytest.mark.anyio
async def test_the_starter_glyph_can_be_replaced_in_any_order(pid: str) -> None:
    starter = store.read_document(pid).family.glyphs[0].id
    remove = {"op": "remove_glyph", "glyph": starter}
    failed, text, _ = await save(pid, 0, remove, put("uc_E", "E"))
    assert not failed, text
    failed, text, _ = await save(pid, 1, {"op": "remove_glyph", "glyph": "uc_E"})
    assert failed
    assert "no glyphs" in text


@pytest.mark.anyio
async def test_nothing_to_clean_does_not_fail_the_batch(pid: str) -> None:
    clean = {"op": "clean_outline", "glyph": "uc_E"}
    failed, text, reply = await save(
        pid, 0, put("uc_E", "E", rect("stem", 0, 0, 90, 700)), clean
    )
    assert not failed, text
    assert "already clean" in reply["notes"][0]
    failed, _, reply = await save(pid, 1, clean)
    assert not failed
    assert reply["saved"] is False
    assert reply["revision"] == 1


# Contour IDs after combining


@pytest.mark.anyio
async def test_union_then_subtract_works_in_one_batch(pid: str) -> None:
    """The shape of the rejected "Uppercase B C D" batch."""
    failed, text, reply = await save(
        pid,
        0,
        put(
            "uc_B",
            "B",
            rect("t1", 60, 0, 120, 700),
            rect("t2", 60, 580, 300, 120),
            rect("b1", 60, 0, 320, 400),
            rect("b2", 60, 300, 280, 400),
            rect("ctr", 180, 100, 100, 180),
        ),
        combine("uc_B", "union", "t1", "t2", "b1", "b2"),
        combine("uc_B", "subtract", "t1", "ctr"),
        put("uc_C", "C", rect("o", 40, 0, 400, 700), rect("i", 160, 110, 300, 480)),
        combine("uc_C", "subtract", "o", "i"),
    )
    assert not failed, text
    assert [(c["id"], c["role"]) for c in reply["contours"]["uc_B"]] == [
        ("t1", "outline"),
        ("ctr", "counter"),
    ]
    assert [c["id"] for c in reply["contours"]["uc_C"]] == ["o"]


def shape(*contours: dict[str, Any]) -> Glyph:
    return Glyph.model_validate({"id": "g", "char": "B", "contours": list(contours)})


def run(g: Glyph, action: str, *contours: str) -> Glyph:
    store.edits.apply(
        Family(name="T", glyphs=[g]),
        store.edits._OP_ADAPTER.validate_python(combine("g", action, *contours)),
    )
    return g


def test_pieces_keep_their_own_ids_and_extra_pieces_get_readable_ones() -> None:
    apart = shape(rect("dot", 0, 600, 100, 100), rect("stem", 0, 0, 100, 500))
    assert {c.id for c in run(apart, "remove_overlap").contours} == {"dot", "stem"}
    cut = shape(rect("bar", 0, 0, 100, 700), rect("knife", -50, 300, 200, 60))
    assert [c.id for c in run(cut, "subtract", "bar", "knife").contours] == [
        "bar",
        "bar-part2",
    ]


# Counters


def test_holes_survive_union_and_remove_overlap() -> None:
    for action in ("union", "remove_overlap"):
        g = shape(
            rect("body", 0, 0, 400, 700),
            rect("hole", 100, 100, 200, 300, "counter"),
            rect("tail", 350, 0, 200, 100),
        )
        before = ink(g.contours)
        run(g, action)
        assert ink(g.contours) == pytest.approx(before)
        assert ("hole", "counter") in [(c.id, c.role) for c in g.contours]


def test_a_counter_outside_the_shape_never_becomes_ink() -> None:
    g = shape(rect("a", 0, 0, 300, 300), rect("c", 200, 100, 300, 100, "counter"))
    run(g, "remove_overlap")
    assert ink(g.contours) == pytest.approx(300 * 300 - 100 * 100)
    assert all(c.role == "outline" for c in g.contours)


def test_cutting_through_a_hole_takes_the_hole_along() -> None:
    g = shape(
        rect("ring", 0, 0, 400, 400),
        rect("hole", 100, 100, 200, 200, "counter"),
        rect("knife", 200, -10, 300, 420),
    )
    run(g, "subtract", "ring", "knife")
    assert ink(g.contours) == pytest.approx(200 * 400 - 100 * 200)
    assert {c.role for c in g.contours} == {"outline"}


def test_combining_counters_gives_a_counter() -> None:
    g = shape(
        rect("body", 0, 0, 600, 600),
        rect("one", 100, 100, 200, 100, "counter"),
        rect("two", 200, 100, 200, 100, "counter"),
    )
    run(g, "union", "one", "two")
    assert [(c.id, c.role) for c in g.contours] == [
        ("body", "outline"),
        ("one", "counter"),
    ]


def test_blocked_and_stray_counters_are_reported() -> None:
    blocked = shape(
        rect("a", 0, 0, 300, 300),
        rect("b", 0, 0, 300, 300),
        rect("c", 100, 100, 100, 100, "counter"),
    )
    stray = shape(rect("a", 0, 0, 300, 300), rect("c", 400, 0, 90, 90, "counter"))
    island = shape(
        rect("a", 0, 0, 500, 500),
        rect("c", 100, 100, 300, 300, "counter"),
        rect("dot", 200, 200, 100, 100),
    )
    for g, kind in ((blocked, "blocked_counter"), (stray, "counter_outside")):
        assert kind in [i["kind"] for i in structure.glyph_issues(g, g)]
    kinds = {i["kind"] for i in structure.glyph_issues(island, island)}
    assert not kinds & {"blocked_counter", "counter_outside"}


# Smooth points


def oval(cid: str, x: int, y: int, w: int, h: int) -> dict[str, Any]:
    kx, ky = round(w * 0.275), round(h * 0.275)
    mx, my = x + w // 2, y + h // 2
    spots = [
        (mx, y, (-kx, 0)),
        (x + w, my, (0, -ky)),
        (mx, y + h, (kx, 0)),
        (x, my, (0, ky)),
    ]
    return {
        "id": cid,
        "points": [
            {
                "x": px,
                "y": py,
                "incoming": [px + dx, py + dy],
                "outgoing": [px - dx, py - dy],
            }
            for px, py, (dx, dy) in spots
        ],
    }


@pytest.mark.anyio
async def test_curves_are_marked_smooth_when_drawn_and_after_combining(
    pid: str,
) -> None:
    await save(pid, 0, put("uc_O", "O", oval("o", 0, 0, 400, 700)))
    assert all(p.smooth for p in glyph(pid, "uc_O").contours[0].points)
    failed, text, _ = await save(
        pid,
        1,
        put("uc_D", "D", oval("o", 0, 0, 400, 700), rect("stem", 0, 0, 200, 700)),
        combine("uc_D", "union", "o", "stem"),
    )
    assert not failed, text
    points = glyph(pid, "uc_D").contours[0].points
    smooth = {(p.x, p.y) for p in points if p.smooth}
    assert (400, 350) in smooth
    assert not smooth & {(0, 0), (0, 700)}


@pytest.mark.anyio
async def test_an_explicit_smooth_value_wins(pid: str) -> None:
    drawn = oval("o", 0, 0, 400, 700)
    drawn["points"][0]["smooth"] = False
    await save(pid, 0, put("uc_O", "O", drawn))
    points = glyph(pid, "uc_O").contours[0].points
    assert [p.smooth for p in points] == [False, True, True, True]
