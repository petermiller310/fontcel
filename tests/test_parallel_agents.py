"""Several agents and processes working on one temporary project."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from pydantic import TypeAdapter

from fontcel import server, store
from fontcel.model import Operation

OPS: TypeAdapter[list[Operation]] = TypeAdapter(list[Operation])


def letter(gid: str, char: str, width: int) -> dict[str, Any]:
    return {
        "op": "put_glyph",
        "glyph": {
            "id": gid,
            "char": char,
            "advance": 600,
            "contours": [
                {
                    "id": "stem",
                    "points": [
                        {"x": x, "y": y}
                        for x, y in ((0, 0), (width, 0), (width, 700), (0, 700))
                    ],
                }
            ],
        },
    }


def save(
    pid: str, rev: int, *ops: dict[str, Any], author: str = "Assistant"
) -> dict[str, Any]:
    return server.apply_edit(pid, rev, "Draw", OPS.validate_python(list(ops)), author)


def width(pid: str, gid: str) -> int | float:
    family = store.read_document(pid).family
    g = next(g for g in family.glyphs if g.id == gid)
    return max(p.x for p in g.contours[0].points)


@pytest.fixture
def pid() -> str:
    pid = server.manage_project(action="create", name="Shared")["project_id"]
    save(pid, 0, letter("E", "E", 90), letter("F", "F", 90), author="Lead")
    return pid


def test_different_glyphs_save_side_by_side_from_the_same_revision(pid: str) -> None:
    one = save(pid, 1, letter("E", "E", 100), author="A")
    two = save(pid, 1, letter("F", "F", 110), author="B")
    assert (one["revision"], two["revision"]) == (2, 3)
    assert (width(pid, "E"), width(pid, "F")) == (100, 110)
    assert two["also_changed_since_you_read"] == [
        {"revision": 2, "author": "A", "what": "glyphs E"}
    ]


def test_the_same_glyph_is_refused_and_names_the_other_agent(pid: str) -> None:
    save(pid, 1, letter("E", "E", 100), author="A")
    with pytest.raises(ValueError, match=r"STALE_REVISION.*A changed glyphs E"):
        save(pid, 1, letter("E", "E", 120), author="B")
    assert width(pid, "E") == 100


def test_new_metrics_make_older_drawings_stale_but_kerning_does_not(pid: str) -> None:
    kern = {"op": "kern_rule", "left": "E", "right": "F", "value": -20}
    save(pid, 1, kern, author="Lead")
    assert save(pid, 1, letter("E", "E", 95), author="A")["revision"] == 3
    metrics = {"op": "vertical_metrics", "metrics": {"x_height": 520}}
    save(pid, 3, metrics, author="Lead")
    with pytest.raises(ValueError, match="Lead changed vertical"):
        save(pid, 3, letter("F", "F", 95), author="B")


def test_revisions_from_an_older_fontcel_fall_back_to_a_full_reread(
    pid: str, home: Path
) -> None:
    save(pid, 1, letter("E", "E", 100), author="A")
    with sqlite3.connect(home / "studio.sqlite3") as db:
        db.execute("DELETE FROM changes WHERE rev=2")
    with pytest.raises(ValueError, match="STALE_REVISION"):
        save(pid, 1, letter("F", "F", 110), author="B")


def test_undo_keeps_other_agents_work(pid: str) -> None:
    save(pid, 1, letter("E", "E", 100), author="A")
    save(pid, 2, letter("F", "F", 110), author="B")
    with pytest.raises(ValueError, match=r"NOT_YOURS.*by B, and you are A"):
        server.history_step(pid, 3, "undo", author="A")
    server.history_step(pid, 3, "undo", glyph_ids=["E"], author="A")
    assert (width(pid, "E"), width(pid, "F")) == (90, 110)
    with pytest.raises(ValueError, match="F was last changed by B"):
        server.history_step(pid, 4, "undo", glyph_ids=["F"], author="A")
    server.history_step(pid, 4, "undo", glyph_ids=["E"], author="A")
    assert width(pid, "E") == 100
    server.history_step(pid, 5, "undo", include_others=True, author="Designer")
    assert width(pid, "E") == 90


def test_a_slow_script_does_not_hold_up_other_work(
    pid: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    started, finish = threading.Event(), threading.Event()
    real = server.script_engine.execute_script

    def slow(*args: Any) -> Any:
        started.set()
        assert finish.wait(10)
        return real(*args)

    monkeypatch.setattr(server.script_engine, "execute_script", slow)
    source = 'font.glyph("E", clear=True).rect(0, 0, 130, 700)'
    with ThreadPoolExecutor() as pool:
        script = pool.submit(server.run_glyph_script, pid, 1, "Slow", source)
        assert started.wait(5)
        clock = time.monotonic()
        save(pid, 1, letter("F", "F", 110), author="B")
        server.read_font(pid)
        assert time.monotonic() - clock < 1
        finish.set()
        assert script.result(15)["revision"] == 3
    assert (width(pid, "E"), width(pid, "F")) == (130, 110)


def test_reads_work_while_another_process_is_saving(pid: str, home: Path) -> None:
    other = sqlite3.connect(home / "studio.sqlite3", isolation_level=None)
    other.execute("BEGIN IMMEDIATE")
    try:
        clock = time.monotonic()
        assert server.read_font(pid)["revision"] == 1
        assert server.studio_state(pid)["revision"] == 1
        assert time.monotonic() - clock < 2
    finally:
        other.execute("ROLLBACK")
        other.close()


AGENT = """
import json, sys
from fontcel import server
from test_parallel_agents import OPS, letter
pid, name, char = sys.argv[1:]
rev, tries = 1, 0
for step in range(8):
    while True:
        tries += 1
        try:
            ops = OPS.validate_python([letter(name, char, 100 + step)])
            rev = server.apply_edit(pid, rev, f"{name} {step}", ops, name)["revision"]
            break
        except ValueError as exc:
            assert "STALE" in str(exc), exc
            rev = server.read_font(pid)["revision"]
print(json.dumps(tries))
"""


def test_four_processes_save_everything_without_retries(pid: str) -> None:
    root = Path(__file__).parent
    env = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join([str(root.parent), str(root)]),
    }
    agents = [
        subprocess.Popen(
            [sys.executable, "-c", AGENT, pid, name, name],
            env=env,
            stdout=subprocess.PIPE,
            text=True,
        )
        for name in "ABCD"
    ]
    tries = [json.loads(a.communicate(timeout=60)[0]) for a in agents]
    assert tries == [8, 8, 8, 8]
    assert store.read_document(pid).revision == 1 + 32
    assert [width(pid, name) for name in "ABCD"] == [107] * 4


def test_live_view_sends_only_changed_glyphs_and_who_changed_them(pid: str) -> None:
    full = server.studio_state(pid)
    save(pid, 1, letter("E", "E", 100), author="Agent caps")
    part = server.studio_state(pid, since_sequence=full["sequence"], only_changes=True)
    assert [g["id"] for g in part["family"]["glyphs"]] == ["E"]
    assert part["glyph_order"] == [g["id"] for g in full["family"]["glyphs"]]
    latest = part["activity"][0]
    assert (latest["author"], latest["glyphs"]) == ("Agent caps", ["E"])
