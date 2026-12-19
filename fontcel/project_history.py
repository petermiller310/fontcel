from __future__ import annotations

import sqlite3
import time
import zlib
from collections.abc import Iterable
from typing import Any

from . import changes
from .edits import PreparedEdit
from .model import Family


def pack_doc(document: str) -> bytes:
    """Compress a JSON document for fast, compact SQLite history storage."""
    return zlib.compress(document.encode("utf-8"), level=1)


def unpack_doc(raw: str | bytes) -> str:
    """Decode either a legacy plain-text JSON row or a compressed history blob."""
    if isinstance(raw, bytes):
        return zlib.decompress(raw).decode("utf-8")
    return raw


def available(
    db: sqlite3.Connection, project: sqlite3.Row
) -> tuple[str | None, str | None]:
    cursor = project["cursor"]
    labels = dict(
        db.execute(
            "SELECT step, label FROM history WHERE project=? AND step BETWEEN ? AND ?",
            (project["id"], cursor - 1, cursor + 1),
        )
    )
    return (labels.get(cursor) if cursor - 1 in labels else None), labels.get(
        cursor + 1
    )


def _write_revision(
    db: sqlite3.Connection,
    project: sqlite3.Row,
    cursor: int,
    document: str,
    name: str,
    label: str,
    author: str,
) -> int:
    pid = project["id"]
    revision = project["rev"] + 1
    db.execute(
        "UPDATE projects SET doc=?, name=?, rev=?, seq=seq+1, cursor=? WHERE id=?",
        (document, name, revision, cursor, pid),
    )
    db.execute(
        "INSERT INTO events(project, rev, label, author, stamp) VALUES(?,?,?,?,?)",
        (pid, revision, label, author, time.time()),
    )
    db.execute("DELETE FROM events WHERE project=? AND rev<=?", (pid, revision - 200))
    return revision


def append(
    db: sqlite3.Connection,
    project: sqlite3.Row,
    change: PreparedEdit,
    label: str,
    author: str,
    units: Iterable[str],
) -> dict[str, Any]:
    pid = project["id"]
    step = project["cursor"] + 1
    document = change.document
    db.execute("DELETE FROM history WHERE project=? AND step>=?", (pid, step))
    db.execute(
        "INSERT INTO history VALUES(?,?,?,?)", (pid, step, label, pack_doc(document))
    )
    db.execute("DELETE FROM history WHERE project=? AND step<?", (pid, step - 100))
    revision = _write_revision(
        db, project, step, document, change.family.name, label, author
    )
    changes.record(db, pid, revision, step, author, units)
    undo_steps = db.execute(
        "SELECT COUNT(*) - 1 FROM history WHERE project=?", (pid,)
    ).fetchone()[0]
    return {"revision": revision, "action": label, "_undo_steps": undo_steps}


def step(
    db: sqlite3.Connection,
    project: sqlite3.Row,
    direction: str,
    author: str,
    include_others: bool = False,
) -> dict[str, Any]:
    cursor = project["cursor"]
    if direction == "undo":
        target, action_step = cursor - 1, cursor
    elif direction == "redo":
        target = action_step = cursor + 1
    else:
        raise ValueError("Choose undo or redo.")
    entry = db.execute(
        """SELECT saved.doc, action.label FROM history AS saved
           JOIN history AS action ON action.project=saved.project AND action.step=?
           WHERE saved.project=? AND saved.step=?""",
        (action_step, project["id"], target),
    ).fetchone()
    if entry is None:
        raise ValueError(f"Nothing to {direction}.")
    owner = changes.step_author(db, project["id"], action_step)
    if owner is not None and owner != author and not include_others:
        raise ValueError(
            f"NOT_YOURS: the next step to {direction}, {entry['label']!r}, is by "
            f"{owner}, and you are {author}. Nothing was changed. To take back only "
            "your own drawing, pass glyph_ids. Pass include_others=true only when "
            "the user asked for this."
        )
    doc_text = unpack_doc(entry["doc"])
    family = Family.model_validate_json(doc_text)
    revision = _write_revision(
        db,
        project,
        target,
        doc_text,
        family.name,
        f"{direction.title()} {entry['label']}",
        author,
    )
    units = changes.units_between(Family.model_validate_json(project["doc"]), family)
    changes.record(db, project["id"], revision, None, author, units)
    return {"revision": revision, "action": direction, "label": entry["label"]}
