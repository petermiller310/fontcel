"""What agents are doing right now, for the live panel.

The panel and the agent can be served by different Fontcel processes, so this
lives in its own small file in FONTCEL_HOME. It is a view of the work and never
a part of it: when it cannot be written, the tool call goes on without it.
"""

from __future__ import annotations

import functools
import hashlib
import json
import re
import sqlite3
import time
from collections.abc import Callable, Generator, Iterable
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from typing import Any

from mcp.server.mcpserver.exceptions import ToolError
from pydantic import ValidationError

from . import store

KEEP = 500
SHOWN = 60
SILENCE = 120
# These feed a view, so they say nothing about what an agent is doing.
VIEWS = {"studio_state", "panel_state", "live_panel"}
# Looking at a font moves the panel only until the conversation has a project.
LOOKS = {"read_font", "critique_family", "render_critique", "render_specimen"}

COLUMNS = {
    "tool": "TEXT",
    "status": "TEXT",
    "project": "TEXT",
    "author": "TEXT",
    "label": "TEXT",
    "glyphs": "TEXT",
    "revision": "INTEGER",
    "dry_run": "INTEGER",
    "note": "TEXT",
    "started": "REAL",
    "ended": "REAL",
}
TABLES = {
    "actions": "id INTEGER PRIMARY KEY AUTOINCREMENT, seq INTEGER UNIQUE, "
    + ", ".join(f"{name} {kind}" for name, kind in COLUMNS.items()),
    "uses": "conversation TEXT, project TEXT, at REAL, "
    "PRIMARY KEY(conversation, project)",
}
NEXT = "(SELECT COALESCE(MAX(seq),0)+1 FROM actions)"

conversation: ContextVar[str] = ContextVar("conversation", default="")
# The tools that reached the recorder during the current call.
reached: ContextVar[list[str] | None] = ContextVar("reached", default=None)
TOOLS: set[str] = set()


def fingerprint(session: object) -> str:
    """Tell conversations apart without keeping the host's id for them."""
    if not isinstance(session, str) or not session:
        return ""
    return hashlib.sha256(session.encode("utf-8")).hexdigest()


@contextmanager
def _database(write: bool = False) -> Generator[sqlite3.Connection, None, None]:
    # A short wait, because a tool call is worth more than its line in the panel.
    conn = sqlite3.connect(
        store.home() / "live.sqlite3", timeout=0.25, isolation_level=None
    )
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        for name, columns in TABLES.items():
            conn.execute(f"CREATE TABLE IF NOT EXISTS {name} ({columns})")
        if write:
            conn.execute("BEGIN IMMEDIATE")
        yield conn
        if write:
            conn.execute("COMMIT")
    finally:
        conn.close()


def _write(action: dict[str, Any]) -> None:
    """Save an action, or its newer state. Adds its id, so that it is saved once."""
    row = {
        **{name: action.get(name) for name in COLUMNS},
        "glyphs": json.dumps(list(dict.fromkeys(action.get("glyphs", ())))[:64]),
        "dry_run": bool(action.get("dry_run")),
    }
    with _database(True) as db:
        if "id" in action:
            changes = ", ".join(f"{name}=:{name}" for name in COLUMNS)
            db.execute(
                f"UPDATE actions SET seq={NEXT}, {changes} WHERE id=:id",
                {**row, "id": action["id"]},
            )
            found = action["id"]
        else:
            values = ", ".join(f":{name}" for name in COLUMNS)
            found = db.execute(
                f"INSERT INTO actions(seq, {', '.join(COLUMNS)}) VALUES({NEXT}, {values})",
                row,
            ).lastrowid
        # Each action takes two numbers, one when it starts and one when it ends.
        db.execute(
            "DELETE FROM actions WHERE seq <= (SELECT MAX(seq) FROM actions) - ?",
            (2 * KEEP,),
        )
        project = action.get("project")
        if project and project != action.get("used"):
            use = (action["conversation"], project, time.time())
            settled = db.execute(
                "SELECT 1 FROM uses WHERE conversation=?", use[:1]
            ).fetchone()
            if not (settled and action["tool"] in LOOKS):
                db.execute("INSERT OR REPLACE INTO uses VALUES(?,?,?)", use)
            db.execute(
                "DELETE FROM uses WHERE rowid IN "
                "(SELECT rowid FROM uses ORDER BY at DESC LIMIT -1 OFFSET ?)",
                (KEEP,),
            )
    action |= {"id": found, "used": project}


def _resolve(pid: str, keys: list[str], characters: str) -> list[str]:
    """Glyph ids for ids or single characters, without loading the whole family."""
    if not keys and not characters:
        return []
    with store.database() as db:
        rows = db.execute(
            "SELECT json_extract(g.value,'$.id') AS id, "
            "json_extract(g.value,'$.char') AS char "
            "FROM projects, json_each(projects.doc,'$.glyphs') AS g WHERE projects.id=?",
            (pid,),
        ).fetchall()
    ids = {r["id"] for r in rows}
    drawn = {r["char"]: r["id"] for r in reversed(rows) if r["char"]}
    named = [key if key in ids else drawn.get(key) for key in keys]
    return [i for i in [*named, *map(drawn.get, characters)] if i]


def _edited(operations: Iterable[Any]) -> list[str]:
    """Glyph ids that a batch of operations names."""
    found: list[Any] = []
    for op in operations:
        if isinstance(op, dict):
            for field in ("glyph", "glyphs", "sources", "target", "members"):
                value = op.get(field)
                found += value if isinstance(value, list) else [value]
            if op.get("op") == "kern_rule":
                found += [op.get("left"), op.get("right")]
        else:
            for field in ("glyph", "glyphs", "sources", "target", "members"):
                value = getattr(op, field, None)
                found += value if isinstance(value, list) else [value]
            if op.op == "kern_rule":
                found += [op.left, op.right]
    ids = [
        item["id"] if isinstance(item, dict) else getattr(item, "id", item)
        for item in found
    ]
    return [i for i in ids if isinstance(i, str) and not i.startswith("@")]


def _before(tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    pid = arguments.get("project_id")
    action: dict[str, Any] = {
        "project": pid,
        "author": arguments.get("author"),
        "label": arguments.get("label"),
        "dry_run": arguments.get("dry_run", False),
    }
    if tool == "apply_edit":
        return {**action, "glyphs": _edited(arguments["operations"])}
    keys = [*(arguments.get("glyph_ids") or ()), arguments.get("glyph_id")]
    characters = [arguments.get("characters"), arguments.get("text")]
    characters += arguments.get("pairs") or arguments.get("kerning_pairs") or ()
    if pid:
        action["glyphs"] = _resolve(
            pid, [k for k in keys if k], "".join(c for c in characters if c)
        )
    return action


def _after(action: dict[str, Any], result: Any) -> dict[str, Any]:
    data = getattr(result, "structured_content", result)
    if not isinstance(data, dict):
        return {}
    pid = data.get("project_id") or action.get("project")
    revision = data.get("revision")
    changed = data.get("changed_glyph_ids")
    label = action.get("label")
    if changed is None and isinstance(data.get("glyphs"), list):
        changed = [
            g if isinstance(g, str) else g.get("id") or g.get("glyph")
            for g in data["glyphs"]
        ]
    if action["tool"] == "history_step" and pid:
        save = next((e for e in store.activity(pid) if e["revision"] == revision), None)
        if save:
            changed, label = save["glyphs"], save["label"]
    return {
        "project": pid,
        "revision": revision,
        "label": label,
        "glyphs": [*action.get("glyphs", ()), *(i for i in changed or () if i)],
    }


def _reason(error: Exception, arguments: dict[str, Any]) -> str:
    """The first line of an expected failure, cut off before any file path."""
    cause = error.__cause__ or error
    if isinstance(cause, ValidationError) or isinstance(
        getattr(cause, "__cause__", None), ValidationError
    ):
        return "The request was not filled in correctly."
    if isinstance(cause, OSError):
        return "Could not open the file."
    if not isinstance(error, (ToolError, ValueError)):
        return "Fontcel hit an unexpected error."
    text = (str(error).splitlines() or [""])[0]
    if path := arguments.get("path"):
        text = text.split(path)[0]
    shown = re.split(r"\S*[/\\]", text, maxsplit=1)[0].strip()
    return shown[:200] or "The call was refused."


def refused(tool: str, arguments: dict[str, Any]) -> None:
    """Show a call that was turned away before the tool ran."""
    if tool not in TOOLS:
        return
    now = time.time()
    words = {
        name: value[:160] if isinstance(value := arguments.get(name), str) else None
        for name in ("project_id", "author", "label")
    }
    with suppress(Exception):
        _write(
            {
                "tool": tool,
                "status": "failed",
                "project": words["project_id"],
                "author": words["author"],
                "label": words["label"],
                "dry_run": arguments.get("dry_run") is True,
                "note": "The request was not filled in correctly.",
                "started": now,
                "ended": now,
                "conversation": conversation.get(),
            }
        )


def recorded[CallableT: Callable[..., Any]](fn: CallableT) -> CallableT:
    """Show each call of a tool in the live panel while it runs and when it ends."""
    tool = getattr(fn, "__name__", "")
    if tool in VIEWS:
        return fn
    TOOLS.add(tool)

    @functools.wraps(fn)
    def wrapped(*args: Any, **kwargs: Any) -> Any:
        if (calls := reached.get()) is not None:
            calls.append(tool)
        action: dict[str, Any] = {
            "tool": tool,
            "status": "running",
            "started": time.time(),
            "conversation": conversation.get(),
        }
        with suppress(Exception):
            action |= _before(tool, kwargs)
        with suppress(Exception):
            _write(action)
        try:
            result = fn(*args, **kwargs)
        except Exception as exc:
            action |= {"status": "failed", "ended": time.time()}
            with suppress(Exception):
                action["note"] = _reason(exc, kwargs)
            with suppress(Exception):
                _write(action)
            raise
        action |= {"status": "done", "ended": time.time()}
        with suppress(Exception):
            action |= _after(action, result)
        with suppress(Exception):
            _write(action)
        return result

    return wrapped  # ty: ignore[invalid-explicit-return]


def _give_up(db: sqlite3.Connection, now: float) -> None:
    """Close actions whose process went away before they ended."""
    lost = db.execute(
        "SELECT id FROM actions WHERE status='running' AND started<? ORDER BY id",
        (now - SILENCE,),
    ).fetchall()
    for row in lost:
        db.execute(
            f"UPDATE actions SET seq={NEXT}, status='failed', ended=started+?, "
            "note='No answer for two minutes.' WHERE id=? AND status='running'",
            (SILENCE, row["id"]),
        )


def actions(since: int = 0) -> tuple[list[dict[str, Any]], int]:
    """The newest actions after a sequence number, oldest first, and the last number."""
    with _database() as db:
        with suppress(sqlite3.OperationalError):
            _give_up(db, time.time())
        last = db.execute("SELECT COALESCE(MAX(seq),0) FROM actions").fetchone()[0]
        rows = db.execute(
            "SELECT * FROM actions WHERE seq>? ORDER BY seq DESC LIMIT ?",
            # A higher number than the last one comes from a file that is gone.
            (since if since <= last else 0, SHOWN),
        ).fetchall()
    shown = []
    for row in reversed(rows):
        action = {"id": row["id"], "seq": row["seq"], **dict(row)}
        action["project_id"] = action.pop("project")
        action["glyphs"] = json.loads(row["glyphs"])
        action["dry_run"] = bool(row["dry_run"])
        shown.append(action)
    return shown, last


def focus(projects: list[dict[str, Any]], pin: str | None = None) -> dict[str, Any]:
    """The project to show, and why. A project nobody has used is never chosen."""
    with store.database() as db:
        saved = dict(
            db.execute("SELECT project, MAX(stamp) FROM events GROUP BY project")
        )
    mine: dict[str, float] = {}
    with suppress(sqlite3.Error), _database() as db:
        for row in db.execute("SELECT * FROM uses"):
            pid, at = row["project"], row["at"]
            saved[pid] = max(at, saved.get(pid, 0))
            if row["conversation"] and row["conversation"] == conversation.get():
                mine[pid] = at
    names = {p["id"]: p["name"] for p in projects}
    pinned = {pin: 0.0} if pin else {}
    choices = {"pinned": pinned, "conversation": mine, "recent": saved}
    for matched_by, used in choices.items():
        known = {pid: at for pid, at in used.items() if pid in names}
        if known:
            pid = max(known, key=known.__getitem__)
            return {"project_id": pid, "name": names[pid], "matched_by": matched_by}
    return {"project_id": None, "name": None, "matched_by": "none"}
