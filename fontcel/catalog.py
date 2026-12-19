from __future__ import annotations

import unicodedata as ud
from typing import Any

from .model import Component, Family, Glyph, glyph_name, readable_glyph_id

# Soft-dotted bases swap to dotless variants when taking an above/top combining mark.
DOTLESS_BASE = {
    "i": ("\u0131", "dotlessi"),
    "j": ("\u0237", "dotlessj"),
}

TOP_MARKS = {
    "\u0300",
    "\u0301",
    "\u0302",
    "\u0303",
    "\u0304",
    "\u0306",
    "\u0307",
    "\u0308",
    "\u030a",
    "\u030b",
    "\u030c",
    "\u030f",
    "\u0311",
    "\u0312",
}

REPERTOIRE_PRESETS: dict[str, str] = {
    "ascii": (
        " !\"#$%&'()*+,-./0123456789:;<=>?@"
        "ABCDEFGHIJKLMNOPQRSTUVWXYZ[\\]^_`"
        "abcdefghijklmnopqrstuvwxyz{|}~"
    ),
    "ascii-math": (
        " !\"#$%&'()*+,-./0123456789:;<=>?@"
        "ABCDEFGHIJKLMNOPQRSTUVWXYZ[\\]^_`"
        "abcdefghijklmnopqrstuvwxyz{|}~"
        "−×÷±≤≥≠°·½¼¾²³–—‘’“”…"
    ),
    "latin-1": (
        " !\"#$%&'()*+,-./0123456789:;<=>?@"
        "ABCDEFGHIJKLMNOPQRSTUVWXYZ[\\]^_`"
        "abcdefghijklmnopqrstuvwxyz{|}~"
        "\u00a0\u00a1\u00a2\u00a3\u00a4\u00a5\u00a6\u00a7\u00a8\u00a9\u00aa\u00ab\u00ac\u00ae\u00af"
        "\u00b0\u00b1\u00b2\u00b3\u00b4\u00b5\u00b6\u00b7\u00b8\u00b9\u00ba\u00bb\u00bc\u00bd\u00be\u00bf"
        "ÀÁÂÃÄÅÆÇÈÉÊËÌÍÎÏÐÑÒÓÔÕÖ×ØÙÚÛÜÝÞß"
        "àáâãäåæçèéêëìíîïðñòóôõö÷øùúûüýþÿ"
    ),
    "latin-core": (
        " !\"#$%&'()*+,-./0123456789:;<=>?@"
        "ABCDEFGHIJKLMNOPQRSTUVWXYZ[\\]^_`"
        "abcdefghijklmnopqrstuvwxyz{|}~"
        "ÀÁÂÃÄÅÆÇÈÉÊËÌÍÎÏÐÑÒÓÔÕÖØÙÚÛÜÝÞß"
        "àáâãäåæçèéêëìíîïðñòóôõöøùúûüýþÿ"
        "ıȷŁłŒœŠšŸŽž€–—‘’‚“”„•…‹›™"
        "\u0300\u0301\u0302\u0303\u0304\u0306\u0307\u0308\u030a\u030b\u030c\u0327"
    ),
    "latin-extended": (
        " !\"#$%&'()*+,-./0123456789:;<=>?@"
        "ABCDEFGHIJKLMNOPQRSTUVWXYZ[\\]^_`"
        "abcdefghijklmnopqrstuvwxyz{|}~"
        "ÀÁÂÃÄÅÆÇÈÉÊËÌÍÎÏÐÑÒÓÔÕÖØÙÚÛÜÝÞß"
        "àáâãäåæçèéêëìíîïðñòóôõöøùúûüýþÿ"
        "ĀāĂăĄąĆćČčĎďĐđĒēĘęĚěĞğĢģĪīİıȷĶķĹĺĻļĽľŁłŃńŅņŇňŌōŐőŒœŔŕŘřŚśŞşŠšȘșŤťŢţȚțŪūŮůŰűŲųŸŹźŻżŽž"
        "€£¥¢§©®™°±×÷−–—‘’‚“”„«»‹›•…¡¿"
        "\u0300\u0301\u0302\u0303\u0304\u0306\u0307\u0308\u030a\u030b\u030c\u0327\u0328"
    ),
    "greek": ("ΑΒΓΔΕΖΗΘΙΚΛΜΝΞΟΠΡΣΤΥΦΧΨΩαβγδεζηθικλμνξοπρςστυφχψωΆΈΉΊΌΎΏάέήίόύώΐΰϊϋ"),
    "cyrillic": (
        "АБВГДЕЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯЁЄІЇЎабвгдежзийклмнопрстуфхцчшщъыьэюяёєіїў"
    ),
    "arabic": (
        "ءآأؤإئابةتثجحخدذرزسشصضطظعغفقكلمنهوىي"
        "\u064b\u064c\u064d\u064e\u064f\u0650\u0651\u0652"
        "٠١٢٣٤٥٦٧٨٩،؛؟"
    ),
    "hebrew": ("אבגדהוזחטיךכלםמןנסעףפץצקרשת\u05b0\u05b4\u05b7\u05b8\u05bc\u05c1\u05c2"),
    "devanagari": (
        "अआइईउऊऋएऐओऔकखगघङचछजझञटठडढणतथदधनपफबभमयरलवशषसह"
        "\u093e\u093f\u0940\u0941\u0942\u0947\u0948\u094b\u094c\u094d\u0902\u0903"
        "०१२३४५६७८९।॥"
    ),
    "cjk-punct": "、。〈〉《》「」『』【】〔〕！？（）ー・々〇一二三四五六七八九十",
}


def _find_glyph_by_ref(f: Family, ref: str) -> Glyph | None:
    for g in f.glyphs:
        if g.id == ref or g.name == ref or (len(ref) == 1 and g.char == ref):
            return g
    return None


def _resolve_base_and_marks(f: Family, parts: list[str]) -> list[Glyph]:
    lookup = {g.char: g for g in f.glyphs if g.char}
    by_name = {glyph_name(g): g for g in f.glyphs}
    base_char = parts[0]
    marks = parts[1:]
    base_glyph: Glyph | None = None
    if base_char in DOTLESS_BASE and any(m in TOP_MARKS for m in marks):
        dotless_char, dotless_name = DOTLESS_BASE[base_char]
        base_glyph = lookup.get(dotless_char) or by_name.get(dotless_name)
    if base_glyph is None:
        base_glyph = lookup.get(base_char)
    if base_glyph is None:
        raise ValueError(f"Missing source U+{ord(base_char):04X}")
    is_upper = base_char.isupper()
    resolved_marks: list[Glyph] = []
    for m in marks:
        mg = lookup.get(m)
        if mg is None:
            raise ValueError(f"Missing source U+{ord(m):04X}")
        if is_upper:
            case_alt = by_name.get(f"{glyph_name(mg)}.case") or by_name.get(
                f"{mg.id}.case"
            )
            if case_alt is not None and (case_alt.contours or case_alt.components):
                mg = case_alt
        resolved_marks.append(mg)
    return [base_glyph, *resolved_marks]


def _compose_steps(glyphs: list[Glyph]) -> list[dict[str, Any]]:
    for g in glyphs:
        if not g.contours and not g.components:
            raise ValueError(f"Source {glyph_name(g)} has no drawing.")
    steps: list[dict[str, Any]] = [{"source": glyphs[0].id, "x": 0, "y": 0}]
    for index, mark in enumerate(glyphs[1:], 1):
        incoming = {a.name[1:]: a for a in mark.anchors if a.name.startswith("_")}
        for parent in reversed(range(index)):
            matches = [a for a in glyphs[parent].anchors if a.name in incoming]
            if len(matches) > 1:
                raise ValueError(f"Ambiguous attachment anchors on {glyph_name(mark)}.")
            if matches:
                a = matches[0]
                if any(
                    s.get("parent") == parent and s.get("anchor") == a.name
                    for s in steps
                ):
                    raise ValueError(f"Missing stacking anchor for {glyph_name(mark)}.")
                b = incoming[a.name]
                steps.append(
                    {
                        "source": mark.id,
                        "parent": parent,
                        "anchor": a.name,
                        "x": steps[parent]["x"] + a.x - b.x,
                        "y": steps[parent]["y"] + a.y - b.y,
                    }
                )
                break
        else:
            raise ValueError(f"No matching attachment anchor for {glyph_name(mark)}.")
    return steps


def recipe(f: Family, char: str) -> dict[str, Any]:
    lookup = {g.char: g for g in f.glyphs if g.char}
    dest = lookup.get(char)
    if dest and dest.contours:
        raise ValueError("Target already has a drawing.")
    parts = list(ud.normalize("NFD", char))
    if len(parts) < 2 or not all(ud.category(c).startswith("M") for c in parts[1:]):
        raise ValueError("No canonical base and combining-mark recipe.")
    glyphs = _resolve_base_and_marks(f, parts)
    steps = _compose_steps(glyphs)
    return {
        "char": char,
        "name": None,
        "target": dest.id if dest else None,
        "advance": glyphs[0].advance,
        "steps": steps,
    }


def custom_recipe(f: Family, spec: str) -> dict[str, Any]:
    """Parse explicit recipe syntax: `target=base+part1+part2` or `target=base+mark@anchor`."""
    if "=" not in spec:
        raise ValueError(
            f"Invalid recipe {spec!r}. Use 'target=base+mark' (e.g. 'Lslash=L+slashshortcomb')."
        )
    target_ref, body = (part.strip() for part in spec.split("=", 1))
    part_refs = [p.strip() for p in body.split("+") if p.strip()]
    if not target_ref or len(part_refs) < 2:
        raise ValueError(f"Recipe {spec!r} needs a target and at least two parts.")
    dest = _find_glyph_by_ref(f, target_ref)
    if dest and dest.contours:
        raise ValueError(f"Target {target_ref!r} already has a drawing.")
    parts_glyphs: list[Glyph] = []
    explicit_anchors: list[str | None] = [None]
    for idx, ref in enumerate(part_refs):
        anchor_hint: str | None = None
        if "@" in ref and idx > 0:
            ref, anchor_hint = (x.strip() for x in ref.split("@", 1))
        g = _find_glyph_by_ref(f, ref)
        if g is None:
            raise ValueError(f"Missing recipe source {ref!r} in {spec!r}.")
        parts_glyphs.append(g)
        if idx > 0:
            explicit_anchors.append(anchor_hint)
    # Try anchor attachment first; fall back to origin overlay (e.g. L + slashshortcomb)
    steps: list[dict[str, Any]] = [{"source": parts_glyphs[0].id, "x": 0, "y": 0}]
    for idx, part_g in enumerate(parts_glyphs[1:], 1):
        hint = explicit_anchors[idx]
        incoming = {a.name[1:]: a for a in part_g.anchors if a.name.startswith("_")}
        attached = False
        for parent in reversed(range(idx)):
            base_anchors = [
                a
                for a in parts_glyphs[parent].anchors
                if a.name in incoming and (hint is None or a.name == hint)
            ]
            if len(base_anchors) == 1:
                a = base_anchors[0]
                b = incoming[a.name]
                steps.append(
                    {
                        "source": part_g.id,
                        "parent": parent,
                        "anchor": a.name,
                        "x": steps[parent]["x"] + a.x - b.x,
                        "y": steps[parent]["y"] + a.y - b.y,
                    }
                )
                attached = True
                break
        if not attached:
            steps.append({"source": part_g.id, "x": 0, "y": 0})
    char = target_ref if len(target_ref) == 1 else ""
    name = None if len(target_ref) == 1 else target_ref
    return {
        "char": char,
        "name": name,
        "target": dest.id if dest else None,
        "advance": parts_glyphs[0].advance,
        "steps": steps,
    }


def _apply_recipe_row(f: Family, glyphs: dict[str, Glyph], row: dict[str, Any]) -> None:
    g = glyphs.get(row["target"]) if row["target"] else None
    if g is None:
        gid = readable_glyph_id(row["char"], row["name"], used=glyphs)
        g = Glyph(id=gid, char=row["char"], name=row["name"])
        f.glyphs.append(g)
        glyphs[g.id] = g
    else:
        g.components = []
    g.advance = row["advance"]
    for step in row["steps"]:
        parent = step.get("parent")
        g.components.append(
            Component(
                source=step["source"],
                x=step["x"],
                y=step["y"],
                attach_to=g.components[parent].id if parent is not None else None,
                anchor=step.get("anchor"),
            )
        )


def build_accents(
    f: Family, characters: str = "", recipes: list[str] | None = None
) -> None:
    rows = [recipe(f, ch) for ch in dict.fromkeys(characters)]
    for spec in recipes or ():
        rows.append(custom_recipe(f, spec))
    glyphs = {g.id: g for g in f.glyphs}
    for row in rows:
        _apply_recipe_row(f, glyphs, row)


def generate_repertoire(
    f: Family, *, preset: str | None = None, characters: str | None = None
) -> list[str]:
    """Add empty placeholder glyphs for any missing characters in a preset or string."""
    wanted = ""
    if preset:
        key = preset.lower().strip()
        if key not in REPERTOIRE_PRESETS:
            raise ValueError(
                f"Unknown repertoire preset {preset!r}. "
                f"Available: {', '.join(sorted(REPERTOIRE_PRESETS))}."
            )
        wanted += REPERTOIRE_PRESETS[key]
    if characters:
        wanted += characters
    if not wanted:
        raise ValueError("Specify a repertoire preset or characters string.")
    existing_chars = {g.char for g in f.glyphs if g.char}
    used_ids = {g.id for g in f.glyphs}
    added: list[str] = []
    for ch in dict.fromkeys(wanted):
        if ch in existing_chars or not ch.isprintable():
            continue
        gid = readable_glyph_id(ch, used=used_ids)
        used_ids.add(gid)
        existing_chars.add(ch)
        is_mark = ud.category(ch) == "Mn"
        g = Glyph(
            id=gid,
            char=ch,
            name="space" if ch == " " else None,
            advance=0 if is_mark else 600,
            category="mark" if is_mark else "auto",
        )
        f.glyphs.append(g)
        added.append(gid)
    # Record repertoire target on family
    for ch in dict.fromkeys(wanted):
        if ch not in f.repertoire:
            f.repertoire.append(ch)
    return added
