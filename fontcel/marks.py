from __future__ import annotations

import re
import unicodedata as ud
from collections.abc import Collection, Sequence
from typing import Any

from .model import Glyph

_LIG_ANCHOR = re.compile(r"^(.+)_([1-9]\d*)$")


def _infer_gdef_class(g: Glyph, ligature_targets: set[str], mark_ids: set[str]) -> str:
    if g.category != "auto":
        return g.category
    if g.id in ligature_targets or any(
        _LIG_ANCHOR.match(a.name) and not a.name.startswith("_") for a in g.anchors
    ):
        return "ligature"
    if g.id in mark_ids or (g.char and ud.category(g.char).startswith("M")):
        return "mark"
    return "base"


def gdef_table_fea(
    glyphs: Sequence[Glyph],
    names: dict[str, str],
    ligature_targets: set[str],
) -> str:
    """Emit explicit OpenType `table GDEF { GlyphClassDef ... }` block."""
    mark_ids = {
        g.id
        for g in glyphs
        if any(a.name.startswith("_") and len(a.name) > 1 for a in g.anchors)
    }
    bases: list[str] = []
    ligs: list[str] = []
    marks: list[str] = []
    comps: list[str] = []
    for g in glyphs:
        if g.id not in names:
            continue
        cls = _infer_gdef_class(g, ligature_targets, mark_ids)
        escaped = "\\" + names[g.id]
        if cls == "ligature":
            ligs.append(escaped)
        elif cls == "mark":
            marks.append(escaped)
        elif cls == "component":
            comps.append(escaped)
        else:
            bases.append(escaped)
    if not (bases or ligs or marks or comps):
        return ""

    def _fmt(items: list[str]) -> str:
        return f"[{' '.join(items)}]" if items else ""

    return (
        "table GDEF {\n"
        f"  GlyphClassDef {_fmt(bases)}, {_fmt(ligs)}, {_fmt(marks)}, {_fmt(comps)};\n"
        "} GDEF;\n"
    )


def mark_features(
    glyphs: Sequence[Glyph],
    names: dict[str, str],
    *,
    skip_features: Collection[str] = frozenset(),
) -> str:
    """Generate `ccmp` (dotlessi/dotlessj), `mark` (base & ligature), and `mkmk` FEA."""
    if {"ccmp", "mark", "mkmk", "curs"} <= set(skip_features):
        return ""
    targets: dict[str, list[tuple[Glyph, Any]]] = {}
    lig_targets: dict[str, dict[str, dict[int, tuple[int | float, int | float]]]] = {}
    marks: dict[str, list[tuple[Glyph, Any]]] = {}
    cursive: dict[str, dict[str, tuple[int | float, int | float]]] = {}

    for g in glyphs:
        if g.id not in names:
            continue
        for a in g.anchors:
            if a.name in ("entry", "exit"):
                cursive.setdefault(g.id, {})[a.name] = (a.x, a.y)
            elif a.name.startswith("_") and len(a.name) > 1:
                marks.setdefault(a.name[1:], []).append((g, a))
            elif not a.name.startswith("_"):
                if m := _LIG_ANCHOR.match(a.name):
                    base_anchor_name, comp_idx = m.group(1), int(m.group(2))
                    lig_targets.setdefault(base_anchor_name, {}).setdefault(g.id, {})[
                        comp_idx
                    ] = (a.x, a.y)
                else:
                    targets.setdefault(a.name, []).append((g, a))

    definitions: list[str] = []
    lookups: dict[str, list[str]] = {"ccmp": [], "curs": [], "mark": [], "mkmk": []}
    mark_ids = {g.id for rows in marks.values() for g, _ in rows}

    # Automatic `curs` (GPOS Type 3 Cursive Attachment) from `entry` / `exit` anchors
    if cursive and "curs" not in skip_features:
        curs_rows: list[str] = ["  lookupflag RightToLeft IgnoreMarks;"]
        for g in glyphs:
            if g.id not in cursive:
                continue
            pts = cursive[g.id]
            entry = (
                f"<anchor {round(pts['entry'][0])} {round(pts['entry'][1])}>"
                if "entry" in pts
                else "<anchor NULL>"
            )
            exit_a = (
                f"<anchor {round(pts['exit'][0])} {round(pts['exit'][1])}>"
                if "exit" in pts
                else "<anchor NULL>"
            )
            curs_rows.append(f"  pos cursive \\{names[g.id]} {entry} {exit_a};")
        if len(curs_rows) > 1:
            lookups["curs"].append(
                "lookup FCcurs {\n" + "\n".join(curs_rows) + "\n} FCcurs;"
            )

    # Automatic `ccmp` soft-dotted i/j -> dotlessi/dotlessj before top combining marks
    if "ccmp" not in skip_features:
        by_char = {g.char: g for g in glyphs if g.char and g.id in names}
        by_name = {names[g.id]: g for g in glyphs if g.id in names}
        top_marks = [names[g.id] for g, _ in marks.get("top", [])]
        if top_marks:
            ccmp_rules: list[str] = []
            for dotted_ch, dotless_ch, dotless_name in (
                ("i", "\u0131", "dotlessi"),
                ("j", "\u0237", "dotlessj"),
            ):
                src_g = by_char.get(dotted_ch)
                dst_g = by_char.get(dotless_ch) or by_name.get(dotless_name)
                if src_g is not None and dst_g is not None:
                    ccmp_rules.append(
                        f"  sub \\{names[src_g.id]}' @FC_top_marks by \\{names[dst_g.id]};"
                    )
            if ccmp_rules:
                definitions.append(
                    "@FC_top_marks = [" + " ".join("\\" + n for n in top_marks) + "];"
                )
                lookups["ccmp"].append(
                    "lookup FCccmp_dotless {\n"
                    + "\n".join(ccmp_rules)
                    + "\n} FCccmp_dotless;"
                )

    all_anchor_names = sorted(marks.keys() & (targets.keys() | lig_targets.keys()))
    for i, name in enumerate(all_anchor_names):
        cls = f"@FCmark{i}"
        emitted_for_anchor = False
        if name in targets:
            for feature, keyword in [("mark", "base"), ("mkmk", "mark")]:
                if feature in skip_features:
                    continue
                rules = [
                    f"  pos {keyword} \\{names[g.id]} <anchor {round(a.x)} {round(a.y)}> mark {cls};"
                    for g, a in targets[name]
                    if (g.id in mark_ids) == (feature == "mkmk")
                ]
                if rules:
                    emitted_for_anchor = True
                    tag = f"FC{feature}{i}"
                    lookups[feature].append(
                        f"lookup {tag} {{\n" + "\n".join(rules) + f"\n}} {tag};"
                    )
        if name in lig_targets and "mark" not in skip_features:
            lig_rules: list[str] = []
            for gid, comp_map in lig_targets[name].items():
                max_idx = max(comp_map)
                comp_parts = [
                    (
                        f"<anchor {round(comp_map[idx][0])} {round(comp_map[idx][1])}> mark {cls}"
                        if idx in comp_map
                        else "<anchor NULL>"
                    )
                    for idx in range(1, max_idx + 1)
                ]
                lig_rules.append(
                    f"  pos ligature \\{names[gid]} "
                    + " ligComponent ".join(comp_parts)
                    + ";"
                )
            if lig_rules:
                emitted_for_anchor = True
                tag = f"FCmarklig{i}"
                lookups["mark"].append(
                    f"lookup {tag} {{\n" + "\n".join(lig_rules) + f"\n}} {tag};"
                )
        if emitted_for_anchor:
            for g, a in marks[name]:
                definitions.append(
                    f"markClass \\{names[g.id]} <anchor {round(a.x)} {round(a.y)}> {cls};"
                )

    blocks = [
        f"feature {tag} {{\n" + "\n".join(rows) + f"\n}} {tag};"
        for tag, rows in lookups.items()
        if rows
    ]
    return "\n".join(definitions + blocks) + ("\n" if definitions or blocks else "")
