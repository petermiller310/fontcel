from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

import pytest

from fontcel import script_engine, server, store
from fontcel.sample import starter

ESCAPES = {
    # The route that reached `os` through a generator's frames.
    "generator frames": (
        "g = None\ng = (g.gi_frame.f_back.f_back.f_globals for _ in [1])\n"
        "print(list(g))"
    ),
    "yield": "def f():\n    yield 1\nf().gi_frame",
    "function globals": "font.glyph.__globals__",
    "function code": "def f():\n    pass\nf.__code__",
    "class in f-string": "f'{font.__class__}'",
    "class in format": "'{0.__class__}'.format(font)",
    "import": "import os",
    "import function": "__import__('os')",
    "open": "open('/etc/passwd')",
    "getattr": "getattr(font, '_f')",
    "private field": "font._f",
    "traceback": "try:\n    1/0\nexcept Exception as e:\n    e.__traceback__",
    "type object": "int.mro()",
    "set a method": "font.glyph = 1",
    "decorator": "@font.glyph\ndef f():\n    pass",
}
RUNAWAYS = {
    "endless loop": "while True:\n    pass",
    "huge power": "9 ** 9 ** 9",
    "huge list": "[0] * 10 ** 9",
    "memory": "kept = []\nfor i in range(200000):\n    kept.append([0] * 200000)",
    "huge text": "s = 'x' * 200000\ns.join(['y'] * 100000)",
    "huge replace": "('a' * 200000).replace('a', 'b' * 200000)",
    "huge format": "f'{1:999999999}'",
    "recursion": "def f(n):\n    return f(n + 1)\nf(0)",
    "nested compare": "a = [1]\nfor i in range(80):\n    a = [a, a]\na == [a, a]",
}


@pytest.mark.parametrize("source", ESCAPES.values(), ids=ESCAPES.keys())
def test_scripts_cannot_reach_python_or_this_computer(source: str) -> None:
    with pytest.raises(ValueError, match="Script line"):
        script_engine.interpret(starter(), source)


@pytest.mark.parametrize("source", RUNAWAYS.values(), ids=RUNAWAYS.keys())
def test_runaway_scripts_stop(source: str) -> None:
    started = time.monotonic()
    with pytest.raises(ValueError, match="Script line"):
        script_engine.interpret(starter(), source, seconds=5)
    assert time.monotonic() - started < 8


def test_work_stuck_inside_one_call_is_killed() -> None:
    # Equal-hash, distinct-identity DAG tuples force C-level tuple equality inside
    # dict insertion across Python 3.12-3.14 (even with cached tuple hashes), so
    # only the worker process CPU limit can stop it.
    source = (
        "a = (1,)\nb = (1,)\nfor i in range(60):\n"
        "    a = (a, a)\n    b = (b, b)\nd = {a: 1, b: 2}"
    )
    with pytest.raises(ValueError, match="Nothing was saved"):
        script_engine.execute_script(starter(), source, seconds=1)


def test_the_worker_gets_no_private_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SECRET_TOKEN", "hidden")
    seen: dict[str, str] = {}
    real = script_engine.subprocess.run

    def spy(*args: Any, **kwargs: Any) -> Any:
        seen.update(kwargs["env"])
        return real(*args, **kwargs)

    monkeypatch.setattr(script_engine.subprocess, "run", spy)
    script_engine.execute_script(starter(), "print(1)")
    assert "PATH" in seen or os.name == "nt"
    assert not {"SECRET_TOKEN", "FONTCEL_HOME", "HOME"} & seen.keys()


def test_ordinary_scripts_still_work() -> None:
    source = """
STEM, CAP = 90, 700
def bar(g, y, h=STEM, *, x=60):
    return g.rect(x, y, 480, h)
marks = {name: i * 10 for i, name in enumerate("EF") if name != "F"}
e = font.glyph("E", advance=600)
ids = [e.rect(60, 0, STEM, CAP)] + [bar(e, y) for y in (0, 305, CAP - STEM)]
first, *rest = ids
assert len(rest) == 3, "three bars"
e.boolean("union", ids)
e.advance += round(math.sqrt(16)) if marks["E"] == 0 else 0
print(f"{len(ids)} parts", [c["id"] == first for c in e.contours], isinstance(1, (int, float)))
total = 0
for n in range(10):
    if n == 3:
        continue
    if n == 6:
        break
    total += n
print(total, max([3, 1], key=lambda v: -v), sorted("ba"))
"""
    family, touched, printed = script_engine.execute_script(starter(), source)
    e = next(g for g in family.glyphs if g.id == touched[0])
    assert (e.char, e.advance, len(e.contours)) == ("E", 604, 1)
    assert printed == ["4 parts [True] True", "12 1 [a, b]"]


def test_a_failed_script_names_the_line_and_saves_nothing(home: Path) -> None:
    pid = server.manage_project(action="create", name="Line")["project_id"]
    with pytest.raises(ValueError, match="Script line 2: the name 'x' is not defined"):
        server.run_glyph_script(
            pid, 0, "Bad", 'g = font.glyph("E")\ng.rect(x, 0, 1, 1)'
        )
    assert store.read_document(pid).revision == 0
