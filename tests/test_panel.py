"""The live panel: what it shows, which project it follows, and its off switch."""

from __future__ import annotations

import importlib.util
import json
import os
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import anyio
import pytest
from mcp import StdioServerParameters
from mcp.client.client import Client
from mcp.client.stdio import stdio_client
from pydantic import TypeAdapter

from fontcel import live, panel, server, store
from fontcel.model import Operation

OPS: TypeAdapter[list[Operation]] = TypeAdapter(list[Operation])
PANEL_TOOLS = {"live_panel", "panel_state"}
SCRIPT = 'font.glyph("E", advance=640).rect(80, 0, 90, 700)  # SECRET-SCRIPT'


@pytest.fixture(scope="module")
def studio() -> Any:
    """A second copy of the server module, started with the panel switched on."""
    spec = importlib.util.spec_from_file_location("fontcel.server_on", server.__file__)
    assert spec
    assert spec.loader
    module = importlib.util.module_from_spec(spec)
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("FONTCEL_PANEL", "1")
        spec.loader.exec_module(module)
    return module


async def call(
    client: Client, tool: str, chat: str | None = None, /, **arguments: Any
) -> dict[str, Any]:
    meta: Any = {"openai/session": chat} if chat else None
    result = await client.call_tool(tool, arguments, meta=meta)
    if result.is_error:
        return {"error": str(result.content)}
    return result.structured_content or {}


async def new_project(client: Client, name: str, chat: str | None = None) -> str:
    made = await call(client, "manage_project", chat, action="create", name=name)
    return str(made["project_id"])


def glyph_id(pid: str, char: str) -> str:
    glyphs = store.read_document(pid).family.glyphs
    return next(g.id for g in glyphs if g.char == char)


def rect(gid: str, width: int = 90) -> dict[str, Any]:
    corners = ((0, 0), (width, 0), (width, 700), (0, 700))
    points = [{"x": x, "y": y} for x, y in corners]
    glyph = {"id": gid, "char": gid, "contours": [{"id": "stem", "points": points}]}
    return {"op": "put_glyph", "glyph": glyph}


def edit(pid: str, revision: int, *gids: str, **extra: Any) -> dict[str, Any]:
    return {
        "project_id": pid,
        "expected_revision": revision,
        "label": f"Draw {' '.join(gids)}",
        "operations": [rect(g) for g in gids],
        **extra,
    }


def stdio(home: Path, switch: str | None) -> StdioServerParameters:
    env = {**os.environ, "FONTCEL_HOME": str(home)}
    env.pop("FONTCEL_PANEL", None)
    if switch is not None:
        env["FONTCEL_PANEL"] = switch
    return StdioServerParameters(
        command=sys.executable, args=["-m", "fontcel.server", "stdio"], env=env
    )


@contextmanager
def browser(home: Path, switch: str) -> Generator[str, None, None]:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    process = subprocess.Popen(
        [sys.executable, "-m", "fontcel.server", "browser", "--port", str(port)],
        env={**os.environ, "FONTCEL_HOME": str(home), "FONTCEL_PANEL": switch},
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(200):
            try:
                urllib.request.urlopen(base, timeout=0.5).close()
                break
            except OSError:
                time.sleep(0.05)
        yield base
    finally:
        process.terminate()
        process.wait(timeout=5)


async def surface(client: Client) -> dict[str, Any]:
    tools = (await client.list_tools()).tools
    resources = (await client.list_resources()).resources
    capabilities = client.server_capabilities
    return {
        "tools": {t.name: t.model_dump(mode="json") for t in tools},
        "resources": {str(r.uri): r.model_dump(mode="json") for r in resources},
        "capabilities": capabilities.model_dump(mode="json"),
        "instructions": client.instructions,
    }


@pytest.mark.anyio
@pytest.mark.parametrize("switch", [None, "0"])
async def test_switched_off_nothing_changes(
    switch: str | None, tmp_path: Path, studio: Any
) -> None:
    home = tmp_path / "off"
    async with Client(stdio_client(stdio(home, switch))) as client:
        off = await surface(client)
        await call(client, "open_editor")
        done = await call(client, "apply_edit", "chat", **edit("forma", 0, "E"))
        assert done["revision"] == 1
        with pytest.raises(Exception, match=r"Unknown resource|not found"):
            await client.read_resource(panel.URI)
    assert {p.name for p in home.iterdir()} <= {
        "studio.sqlite3",
        "studio.sqlite3-wal",
        "studio.sqlite3-shm",
    }
    async with Client(studio.mcp) as client:
        on = await surface(client)
    assert not PANEL_TOOLS & set(off["tools"])
    assert on["resources"].pop(panel.URI)
    assert {on["tools"].pop(name)["name"] for name in PANEL_TOOLS} == PANEL_TOOLS
    assert on.pop("instructions") == off["instructions"] + panel.INSTRUCTIONS
    assert off.pop("instructions")
    assert on == off


def test_the_page_is_served_only_when_switched_on(tmp_path: Path) -> None:
    def fetch(url: str) -> tuple[int, str, dict[str, str]]:
        try:
            with urllib.request.urlopen(url, timeout=5) as reply:
                kept = ("cache-control", "x-content-type-options", "content-type")
                headers = {k: reply.headers[k] for k in kept}
                return reply.status, reply.read().decode("utf-8"), headers
        except urllib.error.HTTPError as error:
            return error.code, "", {}

    with browser(tmp_path / "on", "1") as base:
        status, text, headers = fetch(f"{base}/panel")
        assert (status, text) == (200, panel.html())
        assert headers == fetch(f"{base}/")[2]
        assert headers["cache-control"] == "no-store"
    with browser(tmp_path / "off", "0") as base:
        assert fetch(f"{base}/panel")[0] == 404
        assert fetch(f"{base}/")[0] == 200


def test_the_page_says_so_when_it_is_not_built(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(panel, "HTML", tmp_path / "panel.html")
    assert "not built yet" in panel.html()
    (tmp_path / "panel.html").write_text("<!doctype html>é", encoding="utf-8")
    assert panel.html() == "<!doctype html>é"


@pytest.mark.anyio
@pytest.mark.parametrize("mode", ["legacy", "auto"])
async def test_what_the_host_reads(mode: Any, studio: Any) -> None:
    async with Client(studio.mcp, mode=mode) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
        opens = tools["live_panel"]
        assert opens.title == "Fontcel live"
        assert opens.input_schema.get("required", []) == []
        assert opens.meta == {
            "ui": {
                "resourceUri": "ui://fontcel/panel.html",
                "visibility": ["model", "app"],
            },
            "openai/ui": {"entrypoints": [{"type": "thread"}]},
        }
        feed = tools["panel_state"]
        assert feed.meta == {
            "ui": {"resourceUri": "ui://fontcel/panel.html", "visibility": ["app"]}
        }
        assert feed.input_schema.get("required", []) == []
        for tool in (opens, feed):
            assert tool.annotations
            assert tool.annotations.read_only_hint
        (page,) = (await client.read_resource("ui://fontcel/panel.html")).contents
        assert page.mime_type == "text/html;profile=mcp-app"
        assert page.meta == {
            "ui": {
                "csp": {"connectDomains": [], "resourceDomains": []},
                "prefersBorder": False,
                "preferredDisplayMode": "fullscreen",
            },
            "openai/ui": {
                "availableDisplayModes": ["fullscreen"],
                "preferredDisplayMode": "fullscreen",
            },
        }


@pytest.mark.anyio
async def test_a_fresh_studio_waits_for_the_first_letter(studio: Any) -> None:
    nothing = {"project_id": None, "name": None, "matched_by": "none"}
    async with Client(studio.mcp) as client:
        assert await call(client, "live_panel") == {**nothing, "view": "panel"}
        state = await call(client, "panel_state")
        assert state["focus"] == nothing
        assert state["snapshot"] is None
        assert (state["actions"], state["last_action"]) == ([], 0)
        assert [p["id"] for p in state["projects"]] == ["forma"]
        assert abs(state["now"] - time.time()) < 5


@pytest.mark.anyio
async def test_each_conversation_follows_its_own_project(studio: Any) -> None:
    async with Client(studio.mcp) as client:

        async def follows(chat: str | None, **arguments: Any) -> tuple[str, str]:
            focus = (await call(client, "panel_state", chat, **arguments))["focus"]
            return focus["name"], focus["matched_by"]

        one = await new_project(client, "One", "chat-1")
        await new_project(client, "Two", "chat-2")
        assert await follows("chat-1") == ("One", "conversation")
        assert await follows("chat-2") == ("Two", "conversation")
        opened = await call(client, "live_panel", "chat-1")
        assert (opened["project_id"], opened["matched_by"]) == (one, "conversation")
        assert await follows("chat-3") == ("Two", "recent")
        assert await follows(None) == ("Two", "recent")
        await call(client, "read_font", None, project_id=one)
        assert await follows("chat-3") == ("One", "recent")
        assert await follows("chat-2") == ("Two", "conversation")
        assert await follows("chat-2", pin=one) == ("One", "pinned")
        assert await follows("chat-2", pin="gone") == ("Two", "conversation")
        await call(client, "read_font", "chat-2", project_id="gone")
        assert await follows("chat-2") == ("Two", "conversation")
        await call(client, "read_font", "chat-2", project_id=one)
        assert await follows("chat-2") == ("Two", "conversation")
        await call(client, "open_editor", "chat-2", project_id=one)
        assert await follows("chat-2") == ("One", "conversation")
        await call(client, "read_font", "chat-4", project_id=one)
        assert await follows("chat-4") == ("One", "conversation")


@pytest.mark.anyio
async def test_a_save_made_without_the_panel_counts_as_recent(studio: Any) -> None:
    quiet = store.create("Quiet")
    async with Client(studio.mcp) as client:
        assert (await call(client, "live_panel"))["matched_by"] == "none"
        # Called as plain Python, which no panel hears about.
        server.apply_edit(quiet, 0, "Draw E", OPS.validate_python([rect("E")]))
        opened = await call(client, "live_panel")
        assert (opened["project_id"], opened["matched_by"]) == (quiet, "recent")
        assert (await call(client, "panel_state"))["actions"] == []


@pytest.mark.anyio
async def test_two_server_processes_share_one_home(tmp_path: Path) -> None:
    home = tmp_path / "shared"
    async with (
        Client(stdio_client(stdio(home, "1"))) as agent,
        Client(stdio_client(stdio(home, "1"))) as viewer,
    ):
        assert (await call(viewer, "live_panel", "chat"))["matched_by"] == "none"
        pid = await new_project(agent, "Shared", "chat")
        await call(agent, "apply_edit", "chat", **edit(pid, 0, "E", author="A"))
        state = await call(viewer, "panel_state", "chat")
        assert state["focus"] == {
            "project_id": pid,
            "name": "Shared",
            "matched_by": "conversation",
        }
        assert [(a["tool"], a["glyphs"]) for a in state["actions"]] == [
            ("manage_project", []),
            ("apply_edit", ["E"]),
        ]
        glyphs = [g["id"] for g in state["snapshot"]["family"]["glyphs"]]
        assert "E" in glyphs


@pytest.mark.anyio
async def test_an_action_keeps_its_id_while_its_number_grows(
    studio: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    started, finish = threading.Event(), threading.Event()
    real = studio.script_engine.execute_script

    def slow(*args: Any) -> Any:
        started.set()
        assert finish.wait(10)
        return real(*args)

    async with Client(studio.mcp) as client:
        pid = await new_project(client, "Slow")
        seen = (await call(client, "panel_state"))["last_action"]
        monkeypatch.setattr(studio.script_engine, "execute_script", slow)
        script = {
            "project_id": pid,
            "expected_revision": 0,
            "label": "Draw E",
            "script": SCRIPT,
            "author": "Caps",
        }
        state: dict[str, Any] = {}
        async with anyio.create_task_group() as tasks:
            tasks.start_soon(lambda: call(client, "run_glyph_script", **script))
            assert await anyio.to_thread.run_sync(started.wait, 5)
            state = await call(client, "panel_state", since_action=seen)
            finish.set()
        (running,) = state["actions"]
        assert running["status"] == "running"
        assert (running["author"], running["label"]) == ("Caps", "Draw E")
        assert (running["ended"], running["revision"]) == (None, None)
        assert running["seq"] == state["last_action"] == seen + 1
        state = await call(client, "panel_state", since_action=running["seq"])
        (done,) = state["actions"]
        assert (done["id"], done["seq"]) == (running["id"], running["seq"] + 1)
        drawn = glyph_id(pid, "E")
        assert (done["status"], done["revision"]) == ("done", 1)
        assert (done["glyphs"], done["note"]) == ([drawn], None)
        assert done["started"] == running["started"] <= done["ended"]

        wrong = script | {"script": "nope", "expected_revision": 1}
        assert "error" in await call(client, "run_glyph_script", **wrong)
        state = await call(client, "panel_state", since_action=done["seq"])
        (failed,) = state["actions"]
        assert failed["status"] == "failed"
        assert failed["note"] == "Script line 1: the name 'nope' is not defined."
        assert set(failed) == {
            "id",
            "seq",
            "tool",
            "status",
            "project_id",
            "author",
            "label",
            "glyphs",
            "revision",
            "dry_run",
            "note",
            "started",
            "ended",
        }


@pytest.mark.anyio
async def test_every_kind_of_work_is_shown_with_its_glyphs(studio: Any) -> None:
    async with Client(studio.mcp) as client:
        pid = await new_project(client, "Work")
        at = {"project_id": pid}
        await call(client, "apply_edit", **edit(pid, 0, "E", "F", author="Designer"))
        script = {"expected_revision": 1, "label": "Try E", "script": SCRIPT}
        await call(client, "run_glyph_script", **at, **script, dry_run=True)
        kern = {"op": "kern_rule", "left": "E", "right": "F", "value": -20}
        await call(client, "apply_edit", **edit(pid, 1) | {"operations": [kern]})
        await call(client, "history_step", **at, expected_revision=2, direction="undo")
        await call(client, "render_critique", **at, glyph_ids=["F"])
        await call(client, "render_specimen", **at, mode="text", text="FEE")
        await call(client, "render_specimen", **at, mode="review")
        await call(client, "critique_family", **at, kerning_pairs=["EF"])
        await call(client, "read_font", **at, characters="E?")
        await call(client, "read_guide")
        await call(client, "studio_state", **at)
        state = await call(client, "panel_state")
    shown = [
        (a["tool"], a["author"], a["label"], a["glyphs"], a["revision"], a["dry_run"])
        for a in state["actions"][1:]
    ]
    assert shown == [
        ("apply_edit", "Designer", "Draw E F", ["E", "F"], 1, False),
        ("run_glyph_script", "Assistant", "Try E", ["E"], 1, True),
        ("apply_edit", "Assistant", "Draw ", ["E", "F"], 2, False),
        ("history_step", "Assistant", "Undo Draw ", [], 3, False),
        ("render_critique", None, None, ["F"], 3, False),
        ("render_specimen", None, None, ["F", "E"], 3, False),
        ("render_specimen", None, None, ["E", "F"], 3, False),
        ("critique_family", None, None, ["E", "F"], 3, False),
        ("read_font", None, None, ["E"], 3, False),
        ("read_guide", None, None, [], None, False),
    ]
    assert {a["status"] for a in state["actions"]} == {"done"}


@pytest.mark.anyio
async def test_a_call_turned_away_by_its_arguments_is_shown(studio: Any) -> None:
    async with Client(studio.mcp) as client:
        pid = await new_project(client, "Odd", "chat")
        wrong = edit(pid, 0, "A", author="Caps agent")
        wrong["operations"] = [{"op": "/Users/somebody/secret"}]
        meta: Any = {"openai/session": "chat"}
        for name, arguments in (
            ("apply_edit", wrong),
            ("apply_edit", {"project_id": ["x"], "label": {"a": 1}}),
            ("panel_state", {"since_action": -1}),
            ("no_such_tool", {}),
        ):
            assert (await client.call_tool(name, arguments, meta=meta)).is_error
        shown = (await call(client, "panel_state", "chat"))["actions"][1:]
        assert [(a["tool"], a["status"]) for a in shown] == [
            ("apply_edit", "failed")
        ] * 2
        assert (shown[0]["author"], shown[0]["label"]) == ("Caps agent", "Draw A")
        assert (shown[1]["project_id"], shown[1]["label"]) == (None, None)
        assert shown[0]["note"] == "The request was not filled in correctly."


@pytest.mark.anyio
async def test_undo_names_the_letters_it_brought_back(studio: Any) -> None:
    async with Client(studio.mcp) as client:
        pid = await new_project(client, "Undo")
        await call(client, "apply_edit", **edit(pid, 0, "E", "F"))
        step = {"project_id": pid, "expected_revision": 1, "direction": "undo"}
        await call(client, "history_step", **step)
        last = (await call(client, "panel_state"))["actions"][-1]
        assert (last["label"], last["glyphs"]) == ("Undo Draw E F", ["E", "F"])


@pytest.mark.anyio
async def test_the_snapshot_holds_only_what_the_client_lacks(studio: Any) -> None:
    async with Client(studio.mcp) as client:
        pid = await new_project(client, "Parts")
        await call(client, "apply_edit", **edit(pid, 0, "E", "F"))
        full = (await call(client, "panel_state"))["snapshot"]
        assert full["glyph_order"] is None
        assert len(full["family"]["glyphs"]) == 3
        held = {"known_project": pid, "since_sequence": full["sequence"]}
        same = (await call(client, "panel_state", **held))["snapshot"]
        assert same["unchanged"] is True
        await call(client, "apply_edit", **edit(pid, 1, "O"))
        part = (await call(client, "panel_state", **held))["snapshot"]
        assert [g["id"] for g in part["family"]["glyphs"]] == ["O"]
        assert len(part["glyph_order"]) == 4
        other = {"known_project": "forma", "since_sequence": full["sequence"]}
        again = (await call(client, "panel_state", **other))["snapshot"]
        assert again["project_id"] == pid
        assert len(again["family"]["glyphs"]) == 4


@pytest.mark.anyio
async def test_nothing_private_is_written_down(studio: Any, home: Path) -> None:
    chat = "anonymous-chat-id"
    missing = "/Users/some body/My Secret Fonts/Draft One.ttf"
    async with Client(studio.mcp) as client:
        pid = await new_project(client, "Private", chat)
        at = {"project_id": pid}
        script = {"expected_revision": 0, "label": "Draw E", "script": SCRIPT}
        await call(client, "run_glyph_script", chat, **at, **script)
        svg = '<svg viewBox="0 0 10 10"><path d="M0 0h7.125v9H0z"/></svg>'
        drawing = {"op": "import_svg", "glyph": glyph_id(pid, "E"), "svg": svg}
        drawn = await call(
            client, "apply_edit", chat, **edit(pid, 1) | {"operations": [drawing]}
        )
        assert drawn["saved"]
        saved = await call(client, "export_font", chat, **at)
        await call(client, "manage_project", chat, action="import", path=missing)
        sheet = {"expected_revision": 2, "path": missing, "characters": "AB"}
        await call(client, "import_specimen_sheet", chat, **at, **sheet)
        actions = (await call(client, "panel_state", chat))["actions"]
    failed = [a for a in actions if a["status"] == "failed"]
    assert [a["tool"] for a in failed] == ["manage_project", "import_specimen_sheet"]
    with sqlite3.connect(home / "live.sqlite3") as db:
        text = "\n".join(db.iterdump())
    assert "Draw E" in text
    assert live.fingerprint(chat) in text
    for private in (
        chat,
        "SECRET-SCRIPT",
        "7.125",
        "some body",
        "Secret Fonts",
        "Draft One",
        str(home),
        saved["filename"],
    ):
        assert private not in text
        assert private not in json.dumps(actions)


@pytest.mark.parametrize(
    ("error", "note"),
    [
        (ValueError("Choose a name.\nMore detail"), "Choose a name."),
        (ValueError("No font at ~/My Fonts/a b.ttf. Try again."), "No font at"),
        (ValueError(r"Bad file C:\fonts\a b.ttf"), "Bad file"),
        (ValueError("No font at my own.ttf, so stop."), "No font at"),
        (ValueError("/private/tmp/a"), "The call was refused."),
        (ValueError("x" * 900), "x" * 200),
        (KeyError("internal"), "Fontcel hit an unexpected error."),
        (FileNotFoundError(2, "No file", "a.ttf"), "Could not open the file."),
    ],
)
def test_a_failure_is_explained_in_one_short_line(error: Exception, note: str) -> None:
    assert live._reason(error, {"path": "my own.ttf"}) == note


@pytest.mark.anyio
async def test_work_left_by_a_dead_process_is_closed_once(
    studio: Any, home: Path
) -> None:
    async with Client(studio.mcp) as client:
        pid = await new_project(client, "Left")
        began = time.time() - 60
        action = {"tool": "run_glyph_script", "status": "running", "project": pid}
        live._write(action := {**action, "started": began, "conversation": ""})
        state = await call(client, "panel_state")
        assert state["actions"][-1]["status"] == "running"
        seen = state["last_action"]
        with sqlite3.connect(home / "live.sqlite3") as db:
            db.execute("UPDATE actions SET started=started-100 WHERE status='running'")
        state = await call(client, "panel_state", since_action=seen)
        (lost,) = state["actions"]
        assert (lost["id"], lost["status"]) == (action["id"], "failed")
        assert lost["note"] == "No answer for two minutes."
        assert lost["ended"] == lost["started"] + 120
        again = await call(client, "panel_state", since_action=lost["seq"])
        assert (again["actions"], again["last_action"]) == ([], lost["seq"])


def test_the_log_stays_short_and_remembers_each_conversation(home: Path) -> None:
    row = {"tool": "read_font", "status": "running", "started": 1.0}
    live._write({**row, "project": "forma", "conversation": "early"})
    for step in range(live.KEEP + 60):
        action = {**row, "project": "other", "conversation": "busy", "label": str(step)}
        live._write(action)
        live._write(action | {"status": "done"})
    with sqlite3.connect(home / "live.sqlite3") as db:
        assert db.execute("SELECT COUNT(*) FROM actions").fetchone()[0] == live.KEEP
    shown, last = live.actions()
    assert len(shown) == live.SHOWN
    assert shown[-1]["seq"] == last == 2 * (live.KEEP + 60) + 1
    assert [a["seq"] for a in shown] == sorted(a["seq"] for a in shown)
    token = live.conversation.set("early")
    try:
        assert live.focus(store.projects())["matched_by"] == "conversation"
    finally:
        live.conversation.reset(token)
    assert len(live.actions(since=last + 5)[0]) == live.SHOWN


@pytest.mark.anyio
async def test_work_goes_on_when_the_log_cannot_be_written(
    studio: Any, home: Path
) -> None:
    (home / "live.sqlite3").mkdir()
    async with Client(studio.mcp) as client:
        pid = await new_project(client, "Unlogged")
        saved = await call(client, "apply_edit", **edit(pid, 0, "E"))
        assert saved["revision"] == 1
        state = await call(client, "panel_state", since_action=4)
        assert (state["actions"], state["last_action"]) == ([], 4)
        assert state["focus"]["project_id"] == pid
        assert state["snapshot"]["revision"] == 1


@pytest.mark.anyio
async def test_a_busy_log_does_not_hold_up_a_call(studio: Any, home: Path) -> None:
    async with Client(studio.mcp) as client:
        pid = await new_project(client, "Busy")
        other = sqlite3.connect(home / "live.sqlite3", isolation_level=None)
        other.execute("BEGIN IMMEDIATE")
        try:
            clock = time.monotonic()
            saved = await call(client, "apply_edit", **edit(pid, 0, "E"))
            assert saved["revision"] == 1
            assert time.monotonic() - clock < 2
        finally:
            other.execute("ROLLBACK")
            other.close()
