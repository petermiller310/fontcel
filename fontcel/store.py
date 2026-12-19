from __future__ import annotations

import base64
import json
import os
import sqlite3
import threading
import time
import unicodedata as ud
from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from functools import cached_property
from pathlib import Path
from typing import Any

from . import changes, edits, project_history, spacing, structure
from .edits import PreparedEdit
from .errors import explain
from .font import get_cached_font_bytes, saved_shaping_font_for
from .model import (
    Family,
    Glyph,
    Operation,
    by_id,
    readable_glyph_id,
    uid,
)
from .sample import starter


def home() -> Path:
    root = Path(os.environ.get("FONTCEL_HOME") or Path.home() / ".fontcel")
    root.mkdir(parents=True, exist_ok=True)
    return root


@contextmanager
def database(write: bool = False) -> Generator[sqlite3.Connection, None, None]:
    conn = sqlite3.connect(home() / "studio.sqlite3", timeout=10, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=10000")
    try:
        if write:
            conn.execute("BEGIN IMMEDIATE")
        yield conn
        if write:
            conn.execute("COMMIT")
    except Exception:
        if write and conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


TABLES = {
    "projects": "id TEXT PRIMARY KEY, name TEXT, rev INTEGER, seq INTEGER, cursor INTEGER, doc TEXT, selection TEXT",
    "history": "project TEXT, step INTEGER, label TEXT, doc TEXT, PRIMARY KEY(project,step)",
    "events": "project TEXT, rev INTEGER, label TEXT, author TEXT, stamp REAL",
    "changes": "project TEXT, rev INTEGER, step INTEGER, author TEXT, units TEXT",
    "trash": "id TEXT PRIMARY KEY, name TEXT, rev INTEGER, deleted_at REAL, project_json TEXT, history_json TEXT, events_json TEXT, changes_json TEXT",
}


_INITIALIZED_DBS: dict[Path, tuple[int, int]] = {}


def init() -> None:
    db_path = home() / "studio.sqlite3"
    cached_id = _INITIALIZED_DBS.get(db_path)
    if cached_id is not None:
        try:
            st = db_path.stat()
            if (st.st_dev, st.st_ino) == cached_id:
                return
        except OSError:
            _INITIALIZED_DBS.pop(db_path, None)
    # Look first, so that reading never waits for another process to save.
    with database() as db:
        present = {r[0] for r in db.execute("SELECT name FROM sqlite_master")}
        if TABLES.keys() <= present and db.execute("SELECT 1 FROM projects").fetchone():
            st = db_path.stat()
            if len(_INITIALIZED_DBS) >= 64:
                _INITIALIZED_DBS.clear()
            _INITIALIZED_DBS[db_path] = (st.st_dev, st.st_ino)
            return
    with database(True) as db:
        for name, columns in TABLES.items():
            db.execute(f"CREATE TABLE IF NOT EXISTS {name} ({columns})")
        if not db.execute("SELECT 1 FROM projects").fetchone():
            insert(db, "forma", starter())
    st = db_path.stat()
    if len(_INITIALIZED_DBS) >= 64:
        _INITIALIZED_DBS.clear()
    _INITIALIZED_DBS[db_path] = (st.st_dev, st.st_ino)


def insert(db: sqlite3.Connection, pid: str, family: Family) -> str:
    data = family.model_dump_json()
    db.execute(
        "INSERT INTO projects VALUES(?,?,0,0,0,?,'{}')", (pid, family.name, data)
    )
    db.execute(
        "INSERT INTO history VALUES(?,0,'Initial',?)",
        (pid, project_history.pack_doc(data)),
    )
    return pid


def create(name: str, first_char: str = "H", characters: str | None = None) -> str:
    init()
    requested = [
        ch
        for ch in dict.fromkeys(characters or "")
        if ch.isprintable() and not (0xD800 <= ord(ch) <= 0xDFFF)
    ]
    if not requested:
        requested = [first_char]
    used_ids: set[str] = set()
    glyphs: list[Glyph] = []
    for ch in requested:
        gid = readable_glyph_id(ch, used=used_ids)
        used_ids.add(gid)
        is_mark = ud.category(ch) == "Mn"
        glyphs.append(
            Glyph(
                id=gid,
                char=ch,
                name="space" if ch == " " else None,
                advance=0 if is_mark else 600,
                category="mark" if is_mark else "auto",
            )
        )
    family = Family(name=name, glyphs=glyphs)
    with database(True) as db:
        return insert(db, uid(), family)


def duplicate(pid: str, rev: int, name: str) -> dict[str, Any]:
    init()
    with database(True) as db:
        r = row(db, pid, rev)
        family = Family.model_validate_json(r["doc"]).model_copy(update={"name": name})
        family.face_info = family.face_info.model_copy(update={"postscript_name": ""})
        new_id = insert(db, uid(), family)
    return {
        "project_id": new_id,
        "name": family.name,
        "revision": 0,
        "glyph_count": len(family.glyphs),
    }


def projects() -> list[dict[str, Any]]:
    init()
    with database() as db:
        return [
            dict(r)
            for r in db.execute(
                "SELECT id, name, rev AS revision FROM projects ORDER BY rowid"
            )
        ]


def deleted_projects() -> list[dict[str, Any]]:
    init()
    with database() as db:
        return [
            dict(r)
            for r in db.execute(
                "SELECT id, name, rev AS revision, deleted_at FROM trash ORDER BY deleted_at DESC"
            )
        ]


def delete_project(
    pid: str,
    *,
    expected_revision: int | None = None,
    confirm: bool = False,
) -> dict[str, Any]:
    if not confirm:
        raise ValueError(
            "Deleting a project requires confirm=True. Deleted projects move to "
            "recoverable trash and can be restored with manage_project(action='restore')."
        )
    init()
    with database(True) as db:
        record = row(db, pid, expected_revision)
        count = db.execute("SELECT COUNT(*) FROM projects").fetchone()[0]
        if count <= 1:
            raise ValueError(
                "Cannot delete the only remaining project. Create or import another project first."
            )
        project_payload = {
            "id": record["id"],
            "name": record["name"],
            "rev": record["rev"],
            "seq": record["seq"],
            "cursor": record["cursor"],
            "doc": record["doc"],
            "selection": record["selection"],
        }
        history_payload: list[dict[str, Any]] = []
        for hr in db.execute(
            "SELECT step, label, doc FROM history WHERE project=? ORDER BY step",
            (pid,),
        ):
            raw_doc = hr["doc"]
            if isinstance(raw_doc, bytes):
                history_payload.append(
                    {
                        "step": hr["step"],
                        "label": hr["label"],
                        "doc_b64": base64.b64encode(raw_doc).decode("ascii"),
                    }
                )
            else:
                history_payload.append(
                    {"step": hr["step"], "label": hr["label"], "doc": raw_doc}
                )
        events_payload = [
            {
                "rev": er["rev"],
                "label": er["label"],
                "author": er["author"],
                "stamp": er["stamp"],
            }
            for er in db.execute(
                "SELECT rev, label, author, stamp FROM events WHERE project=? ORDER BY rev",
                (pid,),
            )
        ]
        changes_payload = [
            {
                "rev": cr["rev"],
                "step": cr["step"],
                "author": cr["author"],
                "units": cr["units"],
            }
            for cr in db.execute(
                "SELECT rev, step, author, units FROM changes WHERE project=? ORDER BY rev",
                (pid,),
            )
        ]
        now_ts = time.time()
        db.execute(
            "INSERT OR REPLACE INTO trash VALUES(?,?,?,?,?,?,?,?)",
            (
                pid,
                record["name"],
                record["rev"],
                now_ts,
                json.dumps(project_payload),
                json.dumps(history_payload),
                json.dumps(events_payload),
                json.dumps(changes_payload),
            ),
        )
        db.execute("DELETE FROM projects WHERE id=?", (pid,))
        db.execute("DELETE FROM history WHERE project=?", (pid,))
        db.execute("DELETE FROM events WHERE project=?", (pid,))
        db.execute("DELETE FROM changes WHERE project=?", (pid,))
    return {
        "deleted": True,
        "project_id": pid,
        "name": record["name"],
        "revision": record["rev"],
        "recoverable": True,
        "restore_hint": f"manage_project(action='restore', project_id={pid!r})",
    }


def restore_project(pid: str) -> dict[str, Any]:
    init()
    with database(True) as db:
        trashed = db.execute("SELECT * FROM trash WHERE id=?", (pid,)).fetchone()
        if not trashed:
            raise ValueError(
                f"No deleted project {pid!r} in trash. Call manage_project(action='list_deleted')."
            )
        if db.execute("SELECT 1 FROM projects WHERE id=?", (pid,)).fetchone():
            raise ValueError(f"An active project with ID {pid!r} already exists.")
        proj = json.loads(trashed["project_json"])
        history_rows = json.loads(trashed["history_json"])
        events_rows = json.loads(trashed["events_json"])
        changes_rows = json.loads(trashed["changes_json"])
        db.execute(
            "INSERT INTO projects VALUES(?,?,?,?,?,?,?)",
            (
                proj["id"],
                proj["name"],
                proj["rev"],
                proj["seq"],
                proj["cursor"],
                proj["doc"],
                proj["selection"],
            ),
        )
        for hr in history_rows:
            doc_val: str | bytes = (
                base64.b64decode(hr["doc_b64"]) if "doc_b64" in hr else hr["doc"]
            )
            db.execute(
                "INSERT INTO history VALUES(?,?,?,?)",
                (pid, hr["step"], hr["label"], doc_val),
            )
        for er in events_rows:
            db.execute(
                "INSERT INTO events VALUES(?,?,?,?,?)",
                (pid, er["rev"], er["label"], er["author"], er["stamp"]),
            )
        for cr in changes_rows:
            db.execute(
                "INSERT INTO changes VALUES(?,?,?,?,?)",
                (pid, cr["rev"], cr["step"], cr["author"], cr["units"]),
            )
        db.execute("DELETE FROM trash WHERE id=?", (pid,))
        family = Family.model_validate_json(proj["doc"])
    return {
        "restored": True,
        "project_id": pid,
        "name": family.name,
        "revision": proj["rev"],
        "glyph_count": len(family.glyphs),
    }


def row(db: sqlite3.Connection, pid: str, expected: int | None = None) -> sqlite3.Row:
    record = db.execute("SELECT * FROM projects WHERE id=?", (pid,)).fetchone()
    if not record:
        raise ValueError(f"Unknown project {pid}. Call manage_project(action='list').")
    if expected is not None and record["rev"] != expected:
        raise ValueError(_stale(record["rev"], expected))
    return record


def _stale(current: int, expected: int, why: str = "") -> str:
    return (
        f"STALE_REVISION: the project is at revision {current} and you sent "
        f"expected_revision={expected}.{f' {why}.' if why else ''} Nothing was saved. "
        "Call read_font for the parts you are changing, then resend with "
        f"expected_revision={current}."
    )


_DOC_FAMILY_CACHE: dict[str, tuple[str, Family]] = {}
_DOC_FAMILY_LOCK = threading.Lock()
_DOC_FAMILY_CACHE_MAX = 16
# Parsed point trees and pair dictionaries can be many times the size of JSON.
_DOC_CACHE_CHARS = 10_000_000


def _doc_cost(document: str) -> int:
    # Leave room for smaller neighbors even when a single font is oversized.
    return min(len(document), _DOC_CACHE_CHARS * 4 // 5)


def _parse_family(doc_json: str) -> Family:
    cached = _DOC_FAMILY_CACHE.get(doc_json)
    if cached is not None:
        return cached[1]
    fam = Family.model_validate_json(doc_json)
    _cache_family(doc_json, fam)
    return fam


def _cache_family(doc_json: str, fam: Family) -> None:
    with _DOC_FAMILY_LOCK:
        _DOC_FAMILY_CACHE.pop(doc_json, None)
        while _DOC_FAMILY_CACHE and (
            len(_DOC_FAMILY_CACHE) >= _DOC_FAMILY_CACHE_MAX
            or sum(map(_doc_cost, _DOC_FAMILY_CACHE)) + _doc_cost(doc_json)
            > _DOC_CACHE_CHARS
        ):
            _DOC_FAMILY_CACHE.pop(next(iter(_DOC_FAMILY_CACHE)))
        _DOC_FAMILY_CACHE[doc_json] = (doc_json, fam)


@dataclass(frozen=True)
class ProjectDocument:
    id: str
    revision: int
    sequence: int
    data: str
    undo: str | None
    redo: str | None

    @classmethod
    def from_row(cls, db: sqlite3.Connection, record: sqlite3.Row) -> ProjectDocument:
        # SQLite returns a new, potentially multi-megabyte string on every read.
        # Use the same immutable key for the layout, critique and shaping caches.
        data = record["doc"]
        if cached := _DOC_FAMILY_CACHE.get(data):
            data = cached[0]
        undo, redo = project_history.available(db, record)
        return cls(record["id"], record["rev"], record["seq"], data, undo, redo)

    @cached_property
    def family(self) -> Family:
        return _parse_family(self.data)


def read_document(pid: str, expected: int | None = None) -> ProjectDocument:
    init()
    with database() as db:
        return ProjectDocument.from_row(db, row(db, pid, expected))


def project_sequence(pid: str) -> tuple[int, int]:
    """Read only (revision, sequence) without loading the full project JSON."""
    init()
    with database() as db:
        record = db.execute(
            "SELECT rev, seq FROM projects WHERE id=?", (pid,)
        ).fetchone()
    if not record:
        raise ValueError(f"Unknown project {pid}. Call manage_project(action='list').")
    return int(record["rev"]), int(record["seq"])


def revision_timestamp(pid: str, rev: int) -> int | None:
    """Return the saved Unix timestamp for a project revision, or None if unavailable."""
    init()
    with database() as db:
        rec = db.execute(
            "SELECT stamp FROM events WHERE project=? AND rev<=? ORDER BY rev DESC LIMIT 1",
            (pid, rev),
        ).fetchone()
    if rec is None or rec["stamp"] is None:
        return None
    return int(rec["stamp"])


def _retained_revision_map(
    db: sqlite3.Connection, pid: str, record: sqlite3.Row
) -> tuple[dict[int, int], list[dict[str, Any]]]:
    """Return (rev -> history_step map, newest-first metadata list) for retained snapshots."""
    current_rev = int(record["rev"])
    current_cursor = int(record["cursor"])
    history_rows = {
        int(r["step"]): str(r["label"])
        for r in db.execute(
            "SELECT step, label FROM history WHERE project=?", (pid,)
        ).fetchall()
    }
    step_latest: dict[int, tuple[int, str | None]] = {}
    for r in db.execute(
        "SELECT rev, step, author FROM changes WHERE project=? AND step IS NOT NULL ORDER BY rev ASC",
        (pid,),
    ).fetchall():
        st = int(r["step"])
        if st in history_rows:
            step_latest[st] = (int(r["rev"]), r["author"])
    events_by_rev = {
        int(r["rev"]): {
            "label": str(r["label"]),
            "author": r["author"],
            "at": float(r["stamp"]) if r["stamp"] is not None else None,
        }
        for r in db.execute(
            "SELECT rev, label, author, stamp FROM events WHERE project=?", (pid,)
        ).fetchall()
    }

    rev_to_step: dict[int, int] = {}
    entries_by_rev: dict[int, dict[str, Any]] = {}
    if 0 in history_rows:
        rev_to_step[0] = 0
        ev0 = events_by_rev.get(0)
        entries_by_rev[0] = {
            "revision": 0,
            "step": 0,
            "label": ev0["label"] if ev0 else history_rows[0],
            "author": ev0["author"] if ev0 else None,
            "at": ev0["at"] if ev0 else None,
            "current": current_rev == 0,
        }
    for st, (rev, author) in step_latest.items():
        if st == 0 and rev == 0:
            continue
        rev_to_step[rev] = st
        ev = events_by_rev.get(rev)
        entries_by_rev[rev] = {
            "revision": rev,
            "step": st,
            "label": ev["label"] if ev else history_rows[st],
            "author": ev["author"] if ev else author,
            "at": ev["at"] if ev else None,
            "current": rev == current_rev,
        }

    # Current project document is always available, even after undo/redo when changes.step is NULL.
    cur_ev = events_by_rev.get(current_rev)
    entries_by_rev[current_rev] = {
        "revision": current_rev,
        "step": current_cursor,
        "label": (
            cur_ev["label"]
            if cur_ev
            else history_rows.get(
                current_cursor, "Initial" if current_rev == 0 else f"r{current_rev}"
            )
        ),
        "author": cur_ev["author"] if cur_ev else None,
        "at": cur_ev["at"] if cur_ev else None,
        "current": True,
    }
    ordered = sorted(
        entries_by_rev.values(), key=lambda item: int(item["revision"]), reverse=True
    )
    return rev_to_step, ordered


def list_revisions(pid: str, limit: int = 30) -> list[dict[str, Any]]:
    """List retained project revisions available for diffing, newest first."""
    init()
    with database() as db:
        record = row(db, pid)
        _, ordered = _retained_revision_map(db, pid, record)
    return ordered[: max(1, limit)]


def read_revision(pid: str, revision: int) -> ProjectDocument:
    """Read a retained project snapshot by revision number."""
    init()
    with database() as db:
        record = row(db, pid)
        current_rev = int(record["rev"])
        if revision == current_rev:
            return ProjectDocument.from_row(db, record)
        rev_to_step, ordered = _retained_revision_map(db, pid, record)
        step = rev_to_step.get(revision)
        if step is None:
            avail = [int(item["revision"]) for item in ordered[:12]]
            raise ValueError(
                f"Revision {revision} is not retained for project {pid!r} "
                f"(history keeps the last 100 active steps). Available revisions: {avail}."
            )
        hrow = db.execute(
            "SELECT doc FROM history WHERE project=? AND step=?", (pid, step)
        ).fetchone()
        if hrow is None:
            raise ValueError(f"Revision {revision} history snapshot is missing.")
        doc_text = project_history.unpack_doc(hrow["doc"])
    return ProjectDocument(pid, revision, revision, doc_text, None, None)


@dataclass(frozen=True)
class StudioBundle:
    project: ProjectDocument
    projects: list[dict[str, Any]]
    deleted_projects: list[dict[str, Any]]
    activity: list[dict[str, Any]]
    changed_glyphs: set[str] | None
    kerning_changed: bool


def studio_bundle(
    pid: str,
    *,
    since_sequence: int | None = None,
    only_changes: bool = False,
    activity_limit: int = 12,
) -> StudioBundle:
    """Read everything studio_state needs in a single SQLite read connection."""
    init()
    with database() as db:
        project = ProjectDocument.from_row(db, row(db, pid))
        project_rows = [
            dict(r)
            for r in db.execute(
                "SELECT id, name, rev AS revision FROM projects ORDER BY rowid"
            )
        ]
        deleted_rows = [
            dict(r)
            for r in db.execute(
                "SELECT id, name, rev AS revision, deleted_at FROM trash ORDER BY deleted_at DESC"
            )
        ]
        activity_rows = _activity(db, pid, activity_limit)
        partial: set[str] | None = None
        kerning_changed = True
        if only_changes and since_sequence is not None:
            seen = project.revision - (project.sequence - since_sequence)
            newer = changes.since(db, project.id, seen, project.revision)
            if newer is not None and not any("masters" in c.units for c in newer):
                kerning_changed = any(
                    unit.startswith("kerning:")
                    for change in newer
                    for unit in change.units
                )
                partial = {
                    gid for change in newer for gid in changes.glyph_ids(change.units)
                }
    return StudioBundle(
        project=project,
        projects=project_rows,
        deleted_projects=deleted_rows,
        activity=activity_rows,
        changed_glyphs=partial,
        kerning_changed=kerning_changed,
    )


def activity(pid: str, limit: int = 12) -> list[dict[str, Any]]:
    """Recent saves with who made them and which glyphs they touched."""
    with database() as db:
        return _activity(db, pid, limit)


def _activity(db: sqlite3.Connection, pid: str, limit: int) -> list[dict[str, Any]]:
    rows = db.execute(
        """SELECT e.rev, e.label, e.author, e.stamp, c.units FROM events AS e
               LEFT JOIN changes AS c ON c.project=e.project AND c.rev=e.rev
               WHERE e.project=? ORDER BY e.rev DESC LIMIT ?""",
        (pid, limit),
    ).fetchall()
    return [
        {
            "revision": r["rev"],
            "label": r["label"],
            "author": r["author"],
            "at": r["stamp"],
            "glyphs": changes.glyph_ids(json.loads(r["units"] or "[]"))[:64],
        }
        for r in rows
    ]


def _newer(
    db: sqlite3.Connection, record: sqlite3.Row, expected: int
) -> list[changes.Change]:
    """Changes the caller has not seen. Raises when they cannot be accounted for."""
    if expected == record["rev"]:
        return []
    newer = (
        changes.since(db, record["id"], expected, record["rev"])
        if 0 <= expected < record["rev"]
        else None
    )
    if newer is None:
        raise ValueError(_stale(record["rev"], expected))
    return newer


def _commit(
    pid: str,
    expected: int,
    label: str,
    author: str,
    build: Callable[[Family, str], PreparedEdit],
    *,
    dry_run: bool = False,
    mutates_input: bool = True,
) -> tuple[dict[str, Any], PreparedEdit, int | None]:
    """Build an edit without holding the database, then save it in one short step.

    The edit is saved on top of newer revisions only when those changed other
    parts of the family. Anything that overlaps is refused as STALE_REVISION.
    """
    init()
    with database() as db:
        record = row(db, pid)
        newer = _newer(db, record, expected)
    doc_json: str = record["doc"]
    base = _parse_family(doc_json)
    working = Family.model_validate_json(doc_json) if mutates_input else base
    try:
        change = build(working, doc_json)
    except ValueError as exc:
        if not newer:
            raise
        seen = "; ".join(
            f"{c.author} changed {changes.describe(c.units)}" for c in newer[-4:]
        )
        raise ValueError(
            f"{explain(exc)} You sent expected_revision={expected}, and since then "
            f"{seen}. Reread at revision {record['rev']} if you need those parts."
        ) from exc
    units = changes.units_between(base, change.family)
    if reason := changes.clash(units, newer):
        raise ValueError(_stale(record["rev"], expected, reason))
    glyph_ids = changes.glyph_ids(units)
    receipt: dict[str, Any] = {"project_id": pid, "revision": record["rev"]}
    if dry_run or not units:
        return {**receipt, "changed_glyph_ids": glyph_ids}, change, None
    with database(True) as db:
        latest = row(db, pid)
        if latest["rev"] != record["rev"]:
            newer = _newer(db, latest, expected)
            if reason := changes.clash(units, newer):
                raise ValueError(_stale(latest["rev"], expected, reason))
            current = Family.model_validate_json(latest["doc"])
            merged = edits.prepare(changes.merge(current, change.family, units))
            change = replace(change, family=merged.family, _raw=merged._raw)
        appended = project_history.append(db, latest, change, label, author, units)
        undo_steps: int | None = appended.pop("_undo_steps", None)
        receipt |= appended
    _cache_family(change.document, change.family)
    receipt["changed_glyph_ids"] = glyph_ids
    if newer:
        receipt["also_changed_since_you_read"] = [
            {
                "revision": c.revision,
                "author": c.author,
                "what": changes.describe(c.units),
            }
            for c in newer[-12:]
        ]
    return receipt, change, undo_steps


def _reshaped(change: PreparedEdit) -> dict[str, list[dict[str, Any]]]:
    glyphs = {g.id: g for g in change.family.glyphs}
    return {
        gid: [
            {"id": c.id, "role": c.role, "points": len(c.points)}
            for c in glyphs[gid].contours
        ]
        for gid in change.reshaped[:64]
        if gid in glyphs
    }


def _fast_preview_width(
    family: Family, ops: Sequence[Operation | dict[str, Any]]
) -> int | None:
    """Compute exact shaped preview width directly when no GSUB/mark/FEA shaping applies."""
    if (
        family.features_fea.strip()
        or family.ligatures
        or family.proof_features.direction not in ("auto", "ltr")
        or any(
            (op.get("op") if isinstance(op, dict) else op.op)
            in ("set_features", "set_proof_features", "ligature", "set_anchor")
            for op in ops
        )
        or any(
            g.anchors
            or g.category in ("mark", "ligature")
            or (g.name and "." in g.name)
            for g in family.glyphs
        )
    ):
        return None
    by_char = {g.char: g for g in family.glyphs if g.char}
    text = family.preview
    if not text or not text.isascii():
        return None
    glyphs: list[Glyph | None] = [by_char.get(ch) for ch in text]
    if any(g is None for g in glyphs):
        return None
    resolved_glyphs = [g for g in glyphs if g is not None]
    kern_on = family.proof_features.kern
    total = 0
    for i, g in enumerate(resolved_glyphs):
        total += round(g.advance)
        if kern_on and i + 1 < len(resolved_glyphs):
            total += round(
                spacing.effective_pair(family, g.id, resolved_glyphs[i + 1].id)
            )
    return total


def edit(
    pid: str,
    rev: int,
    label: str,
    ops: Sequence[Operation | dict[str, Any]],
    author: str = "Assistant",
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    receipt, change, undo_steps = _commit(
        pid,
        rev,
        label,
        author,
        lambda family, doc_json: edits.apply_batch(family, ops, start_doc=doc_json),
        dry_run=dry_run,
        mutates_input=False,
    )
    if dry_run:
        result: dict[str, Any] = {
            **receipt,
            "dry_run": True,
            "saved": False,
        }
        if contours := _reshaped(change):
            result["contours"] = contours
        if change.notes:
            result["notes"] = change.notes
        if found := structure.check_glyphs(change.family, receipt["changed_glyph_ids"]):
            result["look_again"] = found[:8]
        return result
    saved = bool(receipt["changed_glyph_ids"]) or "action" in receipt
    if not saved:
        return {
            **receipt,
            "saved": False,
            "notes": change.notes or ["The project already looks like this."],
        }
    if undo_steps is None:
        with database() as db:
            undo_steps = db.execute(
                "SELECT COUNT(*) - 1 FROM history WHERE project=?", (pid,)
            ).fetchone()[0]
    fast_w = (
        None
        if get_cached_font_bytes(change.document, "otf") is not None
        else _fast_preview_width(change.family, ops)
    )
    if fast_w is not None:
        width: int | None = fast_w
        error: str | None = None
    else:
        try:
            width = saved_shaping_font_for(change.document, change.family).shape(
                change.family.preview
            )["width"]
            error = None
        except Exception as exc:
            width, error = None, str(exc) or type(exc).__name__
    result = {
        **receipt,
        "saved": True,
        "proof": {"text": change.family.preview, "width": width, "error": error},
        "history": {"undo": label, "undo_steps": undo_steps, "redo": None},
    }
    if contours := _reshaped(change):
        result["contours"] = contours
    if change.notes:
        result["notes"] = change.notes
    if found := structure.check_glyphs(change.family, receipt["changed_glyph_ids"]):
        result["look_again"] = found[:8]
    return result


def commit_prepared_transform(
    pid: str,
    rev: int,
    label: str,
    fn: Callable[[Family, str], tuple[PreparedEdit, dict[str, Any]]],
    author: str = "Assistant",
    *,
    dry_run: bool = False,
    mutates_input: bool = False,
    post: Callable[[PreparedEdit], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    meta: dict[str, Any] = {}

    def build(family: Family, doc_json: str) -> PreparedEdit:
        prepared, details = fn(family, doc_json)
        meta.update(details)
        return prepared

    receipt, change, _ = _commit(
        pid,
        rev,
        label,
        author,
        build,
        dry_run=dry_run,
        mutates_input=mutates_input,
    )
    extra = post(change) if post is not None else {}
    result = {**receipt, "dry_run": dry_run, **meta, **extra}
    if "glyph_count" in meta:
        result["glyph_count"] = len(change.family.glyphs)
    if found := structure.check_glyphs(change.family, receipt["changed_glyph_ids"]):
        result["look_again"] = found[:8]
    return result


def commit_transform(
    pid: str,
    rev: int,
    label: str,
    fn: Callable[[Family], tuple[Family, dict[str, Any]]],
    author: str = "Assistant",
    *,
    dry_run: bool = False,
    post: Callable[[PreparedEdit], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    def prepared_fn(
        family: Family, _doc_json: str
    ) -> tuple[PreparedEdit, dict[str, Any]]:
        after, details = fn(family)
        return edits.prepare(after), details

    return commit_prepared_transform(
        pid,
        rev,
        label,
        prepared_fn,
        author,
        dry_run=dry_run,
        mutates_input=True,
        post=post,
    )


def history(
    pid: str,
    rev: int,
    direction: str,
    author: str = "Assistant",
    *,
    glyph_ids: Sequence[str] = (),
    include_others: bool = False,
) -> dict[str, Any]:
    init()
    if glyph_ids:
        if direction != "undo":
            raise ValueError(
                "glyph_ids works with undo. Undo the same glyphs again to bring the "
                "newer drawing back."
            )
        return _revert(pid, rev, list(dict.fromkeys(glyph_ids)), author, include_others)
    with database(True) as db:
        record = row(db, pid, rev)
        return {
            "project_id": pid,
            **project_history.step(db, record, direction, author, include_others),
        }


def _revert(
    pid: str, rev: int, glyph_ids: list[str], author: str, include_others: bool
) -> dict[str, Any]:
    """Bring back each glyph's previous drawing and leave all other work in place."""
    with database() as db:
        record = row(db, pid)
        owners = {i: changes.glyph_author(db, pid, i) for i in glyph_ids}
        cursor = record["cursor"]
    theirs = [i for i, o in owners.items() if o is not None and o != author]
    if theirs and not include_others:
        raise ValueError(
            f"NOT_YOURS: {', '.join(f'{i} was last changed by {owners[i]}' for i in theirs)}, "
            f"and you are {author}. Nothing was changed. Pass include_others=true only "
            "when the user asked for this."
        )

    def build(family: Family, _doc_json: str) -> PreparedEdit:
        waiting = {i: by_id(family.glyphs, i) for i in glyph_ids}
        with database() as db:
            rows = db.execute(
                "SELECT doc FROM history WHERE project=? AND step<? ORDER BY step DESC",
                (pid, cursor),
            )
            for history_row in rows:
                if not waiting:
                    break
                old = Family.model_validate_json(
                    project_history.unpack_doc(history_row["doc"])
                )
                before = {g.id: g for g in old.glyphs}
                for gid, glyph in list(waiting.items()):
                    if gid in before and before[gid] != glyph:
                        family.glyphs[family.glyphs.index(glyph)] = before[gid]
                        del waiting[gid]
        if waiting:
            raise ValueError(
                f"No earlier drawing is saved for {', '.join(waiting)}. "
                "Use remove_glyph to take out a glyph you added."
            )
        return edits.prepare(family)

    label = f"Revert {', '.join(glyph_ids)}"
    receipt, _, _ = _commit(pid, rev, label[:160], author, build)
    return receipt
