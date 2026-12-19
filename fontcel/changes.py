"""What an edit touched, so edits to different glyphs can be saved side by side."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass

from .model import Family

# Glyphs are drawn against these, so a change here makes any open drawing stale.
WIDE = {"vertical", "masters", "units_per_em", "axes"}
FIELDS = (
    "schema_version",
    "name",
    "units_per_em",
    "face_info",
    "vertical",
    "axes",
    "instances",
    "variation_rules",
    "kern_groups",
    "ligatures",
    "features_fea",
    "languagesystems",
    "guidelines",
    "groups",
    "color_palettes",
    "repertoire",
    "proof_features",
    "preview",
    "lib",
)


@dataclass(frozen=True)
class Change:
    revision: int
    author: str
    units: frozenset[str]


def units_between(before: Family, after: Family) -> set[str]:
    """Name every independent part that differs, such as `glyph:K` or `vertical`."""
    units = {f for f in FIELDS if getattr(before, f) != getattr(after, f)}
    old, new = {g.id: g for g in before.glyphs}, {g.id: g for g in after.glyphs}
    units |= {f"glyph:{i}" for i in old.keys() | new.keys() if old.get(i) != new.get(i)}
    if before.kerning != after.kerning:
        units.update(
            f"kerning:{k}"
            for k, v in before.kerning.items()
            if after.kerning.get(k) != v
        )
        units.update(f"kerning:{k}" for k in after.kerning if k not in before.kerning)
    if [
        (
            m.id,
            m.name,
            m.weight,
            m.location,
            m.sparse,
            m.vertical,
            m.kerning,
            m.italic_angle,
            m.layer_name,
        )
        for m in before.masters
    ] != [
        (
            m.id,
            m.name,
            m.weight,
            m.location,
            m.sparse,
            m.vertical,
            m.kerning,
            m.italic_angle,
            m.layer_name,
        )
        for m in after.masters
    ]:
        units.add("masters")
    for was, now in zip(before.masters, after.masters, strict=False):
        units |= {
            f"glyph:{i}"
            for i in was.drawings.keys() | now.drawings.keys()
            if was.drawings.get(i) != now.drawings.get(i)
        }
    return units


def merge(current: Family, edited: Family, units: Iterable[str]) -> Family:
    """Copy the edited parts onto the current family and leave the rest alone."""
    glyphs = {g.id: g for g in edited.glyphs}
    for unit in sorted(units):
        kind, _, key = unit.partition(":")
        if kind == "glyph":
            at = next((i for i, g in enumerate(current.glyphs) if g.id == key), None)
            if key not in glyphs:
                if at is not None:
                    del current.glyphs[at]
            elif at is None:
                current.glyphs.append(glyphs[key])
            else:
                current.glyphs[at] = glyphs[key]
            sources = {m.id: m.drawings for m in edited.masters}
            for master in current.masters:
                if (drawing := sources.get(master.id, {}).get(key)) is not None:
                    master.drawings[key] = drawing
                elif key not in glyphs:
                    master.drawings.pop(key, None)
        elif kind == "kerning":
            if key in edited.kerning:
                current.kerning[key] = edited.kerning[key]
            else:
                current.kerning.pop(key, None)
        else:
            setattr(current, kind, getattr(edited, kind))
    return current


def record(
    db: sqlite3.Connection,
    pid: str,
    revision: int,
    step: int | None,
    author: str,
    units: Iterable[str],
) -> None:
    db.execute(
        "INSERT INTO changes(project, rev, step, author, units) VALUES(?,?,?,?,?)",
        (pid, revision, step, author, json.dumps(sorted(units))),
    )
    db.execute("DELETE FROM changes WHERE project=? AND rev<=?", (pid, revision - 200))


def since(
    db: sqlite3.Connection, pid: str, seen: int, current: int
) -> list[Change] | None:
    """Every change after `seen`, or None when the record has a gap."""
    rows = [
        Change(r["rev"], r["author"], frozenset(json.loads(r["units"])))
        for r in db.execute(
            "SELECT rev, author, units FROM changes "
            "WHERE project=? AND rev>? AND rev<=? ORDER BY rev",
            (pid, seen, current),
        )
    ]
    return (
        rows
        if [r.revision for r in rows] == list(range(seen + 1, current + 1))
        else None
    )


def step_author(db: sqlite3.Connection, pid: str, step: int) -> str | None:
    found = db.execute(
        "SELECT author FROM changes WHERE project=? AND step=? ORDER BY rev DESC",
        (pid, step),
    ).fetchone()
    return found["author"] if found else None


def glyph_author(db: sqlite3.Connection, pid: str, glyph: str) -> str | None:
    for row in db.execute(
        "SELECT author, units FROM changes WHERE project=? ORDER BY rev DESC", (pid,)
    ):
        if f"glyph:{glyph}" in json.loads(row["units"]):
            return str(row["author"])
    return None


def glyph_ids(units: Iterable[str]) -> list[str]:
    return sorted(u.partition(":")[2] for u in units if u.startswith("glyph:"))


def describe(units: Iterable[str]) -> str:
    units = list(units)
    parts = glyph_ids(units)
    shown = ", ".join(parts[:12]) + ("…" if len(parts) > 12 else "")
    other = sorted({u.partition(":")[0] for u in units} - {"glyph"})
    return " and ".join(
        p for p in (f"glyphs {shown}" if parts else "", ", ".join(other)) if p
    )


def clash(mine: Iterable[str], others: Iterable[Change]) -> str | None:
    """Explain why an edit cannot be added on top of newer changes."""
    mine = set(mine)
    drew = any(u.startswith("glyph:") for u in mine)
    for change in others:
        hit = mine & change.units
        if not hit and drew:
            hit = WIDE & change.units
        if not hit and mine & WIDE:
            hit = {u for u in change.units if u.startswith("glyph:")}
        if hit:
            return (
                f"{change.author} changed {describe(hit)} in revision {change.revision}"
            )
    return None
