from __future__ import annotations

import math
import re
import unicodedata as ud
from collections.abc import Mapping

from fontTools import unicodedata as ft_ud

from . import precision
from .drawing import align_components, bounds, map_point, resolved, resolved_drawings
from .geometry_types import Drawing
from .model import AutoSpace, Coord, Family, Glyph, RulerLine, by_id

_RTL_SCRIPTS = {"Arab", "Hebr", "Syrc", "Thaa", "Nkoo", "Adlm", "Mend", "Rohg"}
_METRIC_KEY_RE = re.compile(
    r"^(==|=)(\|)?([A-Za-z0-9_.-]+)?(?:\s*([+-])\s*(\d+(?:\.\d+)?))?$"
)


def _kerning_terms(family: Family) -> dict[tuple[str, str], tuple[str, str]]:
    return {
        (group.side, glyph): (glyph, "@" + group.name)
        for group in family.kern_groups
        for glyph in group.members
    }


def _matching_rules(
    kerning: Mapping[str, Coord],
    terms: dict[tuple[str, str], tuple[str, str]],
    left: str,
    right: str,
) -> dict[str, int | float]:
    rules: dict[str, int | float] = {}
    for left_term in terms.get(("left", left), (left,)):
        for right_term in terms.get(("right", right), (right,)):
            key = f"{left_term}/{right_term}"
            if key in kerning:
                rules[key] = kerning[key]
    return rules


def pair_rules(
    family: Family, left: str, right: str, *, kerning: Mapping[str, Coord] | None = None
) -> dict[str, int | float]:
    return _matching_rules(
        family.kerning if kerning is None else kerning,
        _kerning_terms(family),
        left,
        right,
    )


def effective_pair(
    family: Family, left: str, right: str, *, kerning: Mapping[str, Coord] | None = None
) -> int | float:
    return next(iter(pair_rules(family, left, right, kerning=kerning).values()), 0)


def _is_rtl_glyph(glyph: Glyph | None) -> bool:
    if glyph is None or not glyph.char:
        return False
    return ft_ud.script(glyph.char) in _RTL_SCRIPTS


def _pos_value(val: int | float, rtl: bool) -> str:
    iv = round(val)
    return f"<{iv} 0 {iv} 0>" if rtl else str(iv)


def _flat_pair_rules(
    kerning: Mapping[str, Coord],
    names: dict[str, str],
    rtl_ids: set[str],
    shared_rows: dict[str, str] | None,
) -> dict[bool, list[str]]:
    """Use enum pos for repeated pairs, preserving specific-pair GPOS semantics."""
    rows: dict[tuple[bool, str], dict[int, list[str]]] = {}
    for key, value in kerning.items():
        if value:
            left, right = key.split("/")
            if left in names and right in names:
                rtl = left in rtl_ids or right in rtl_ids
                row = rows.setdefault((rtl, left), {})
                row.setdefault(round(value), []).append(right)

    # feaLib expands enum pos into a Python object per pair. Compile each
    # identical LTR row once, including all exceptions, then restore coverage.
    representatives: dict[tuple[tuple[int, tuple[str, ...]], ...], str] = {}
    blocks: dict[tuple[bool, int, tuple[str, ...]], list[str]] = {}
    for (rtl, left), amounts in sorted(rows.items()):
        signature = tuple((n, tuple(sorted(ids))) for n, ids in sorted(amounts.items()))
        if shared_rows is not None and not rtl_ids:
            original = representatives.setdefault(signature, left)
            if original != left:
                shared_rows[names[left]] = names[original]
                continue
        for amount, rights in signature:
            blocks.setdefault((rtl, amount, rights), []).append(left)

    def term(ids: list[str] | tuple[str, ...]) -> str:
        glyphs = " ".join("\\" + names[g] for g in ids)
        return f"[{glyphs}]" if len(ids) > 1 else glyphs

    rules: dict[bool, list[str]] = {False: [], True: []}
    for (rtl, amount, rights), lefts in blocks.items():
        prefix = "enum pos" if len(lefts) > 1 or len(rights) > 1 else "pos"
        rules[rtl].append(
            f"  {prefix} {term(lefts)} {term(rights)} {_pos_value(amount, rtl)};"
        )
    return rules


def kern_features(
    family: Family,
    names: dict[str, str],
    *,
    kerning: Mapping[str, Coord] | None = None,
    shared_rows: dict[str, str] | None = None,
) -> str:
    """Compile LTR and RTL kerning with explicit pair precedence.

    Only the binary builder passes shared_rows. It restores the omitted
    identical rows after feature compilation. Text exports need every rule.
    """
    kern_map = family.kerning if kerning is None else kerning
    if not kern_map:
        return ""
    rtl_ids = {g.id for g in family.glyphs if _is_rtl_glyph(g)}
    groups: dict[tuple[str, str], list[str]] = {
        (g.side, "@" + g.name): g.members for g in family.kern_groups
    }
    if groups:
        declarations, rules = _group_pair_rules(kern_map, names, rtl_ids, groups)
    else:
        declarations, rules = (
            [],
            _flat_pair_rules(kern_map, names, rtl_ids, shared_rows),
        )
    lookups: list[str] = []
    lookup_refs: list[str] = []
    for rtl, lines in rules.items():
        if not lines:
            continue
        if rtl:
            lines.insert(0, "  lookupflag RightToLeft IgnoreMarks;")
        label = "FC_kern_rtl" if rtl else "FC_kern_ltr"
        lookups.append(f"lookup {label} {{\n" + "\n".join(lines) + f"\n}} {label};")
        lookup_refs.append(f"  lookup {label};")
    if not lookup_refs:
        return ""
    return (
        "\n".join(declarations)
        + ("\n" if declarations else "")
        + "\n".join(lookups)
        + "\nfeature kern {\n"
        + "\n".join(lookup_refs)
        + "\n} kern;\n"
    )


def _group_pair_rules(
    kern_map: Mapping[str, Coord],
    names: dict[str, str],
    rtl_ids: set[str],
    groups: Mapping[tuple[str, str], list[str]],
) -> tuple[list[str], dict[bool, list[str]]]:
    labels = {key: "@fc_k" + str(i) for i, key in enumerate(groups)}
    declarations: list[str] = []
    for key, members in groups.items():
        exported = [m for m in members if m in names]
        if exported:
            glyph_names = " ".join("\\" + names[g] for g in exported)
            declarations.append(f"{labels[key]} = [{glyph_names}];")

    ltr_specific: dict[tuple[str, str], int | float] = {}
    rtl_specific: dict[tuple[str, str], int | float] = {}
    ltr_classes: list[str] = []
    rtl_classes: list[str] = []
    # Family validation allows one class per glyph per side. Keep coverage
    # by class, not a Cartesian product of potentially thousands of glyphs.
    membership = {
        (side, gid): label
        for (side, label), members in groups.items()
        for gid in members
    }
    coverage: set[tuple[str, str, bool]] = set()

    # First pass: collect non-zero class-to-class rules (Format 2) and covered pairs.
    for key, value in kern_map.items():
        if not value:
            continue
        left, right = key.split("/")
        if ("left", left) not in groups or ("right", right) not in groups:
            continue
        l_members = [m for m in groups["left", left] if m in names]
        r_members = [m for m in groups["right", right] if m in names]
        if not l_members or not r_members:
            continue
        is_rtl = not rtl_ids.isdisjoint(l_members) or not rtl_ids.isdisjoint(r_members)
        rule = (
            f"pos {labels['left', left]} {labels['right', right]} "
            f"{_pos_value(value, is_rtl)};"
        )
        (rtl_classes if is_rtl else ltr_classes).append(rule)
        coverage.add((left, right, is_rtl))

    # Second pass: mixed group/glyph and glyph/glyph rules in increasing specificity.
    # Preserve 0-value exceptions whenever a broader class or mixed rule covers the pair.
    for priority in (1, 2, 3):
        for key, value in kern_map.items():
            left, right = key.split("/")
            lgroup = ("left", left) in groups
            rgroup = ("right", right) in groups
            if lgroup and rgroup:
                continue
            rank = 1 if lgroup else 2 if rgroup else 3
            if rank != priority:
                continue
            left_list = [m for m in groups.get(("left", left), [left]) if m in names]
            right_list = [
                m for m in groups.get(("right", right), [right]) if m in names
            ]
            for a in left_list:
                for b in right_list:
                    is_rtl = a in rtl_ids or b in rtl_ids
                    target = rtl_specific if is_rtl else ltr_specific
                    # A zero cancels a mixed rule. Emit it only when the
                    # class lookup would otherwise kern this pair.
                    if not value:
                        group_pair = (
                            membership.get(("left", a), ""),
                            membership.get(("right", b), ""),
                            is_rtl,
                        )
                        if group_pair not in coverage:
                            target.pop((a, b), None)
                            continue
                    target[a, b] = value

    rules: dict[bool, list[str]] = {False: [], True: []}
    for rtl, specific, classes in (
        (False, ltr_specific, ltr_classes),
        (True, rtl_specific, rtl_classes),
    ):
        lines = rules[rtl]
        prefix = "enum pos" if classes else "pos"
        lines.extend(
            f"  {prefix} \\{names[a]} \\{names[b]} {_pos_value(v, rtl)};"
            for (a, b), v in sorted(specific.items())
        )
        lines.extend(f"  {rule}" for rule in classes)
    return declarations, rules


def flat_kern_pairs(
    family: Family,
    names: dict[str, str],
    *,
    kerning: Mapping[str, Coord] | None = None,
) -> dict[tuple[str, str], int]:
    """Expand kerning rules into concrete glyph-name pairs (for legacy `kern` table)."""
    kern_map = family.kerning if kerning is None else kerning
    if not kern_map:
        return {}
    terms = _kerning_terms(family)
    out: dict[tuple[str, str], int] = {}
    exported = [g for g in family.glyphs if g.id in names]
    for left in exported:
        for right in exported:
            rules = _matching_rules(kern_map, terms, left.id, right.id)
            if rules:
                val = round(next(iter(rules.values())))
                if val:
                    out[names[left.id], names[right.id]] = val
    return out


def _shift_drawing_x(drawing: Drawing, dx: int | float) -> None:
    if not dx:
        return
    for contour in drawing.contours:
        for point in contour.points:
            map_point(point, lambda x, y, delta=dx: (x + delta, y))
    for anchor in drawing.anchors:
        anchor.x = round(anchor.x + dx) if isinstance(dx, int) else anchor.x + dx
    for comp in drawing.components:
        comp.x = round(comp.x + dx) if isinstance(dx, int) else comp.x + dx


def _edge_insets(
    ink: Drawing, box: tuple[float, float, float, float]
) -> tuple[float, float]:
    left, bottom, right, top = box
    height = top - bottom
    if height <= 1.0:
        return 0.0, 0.0
    left_insets: list[float] = []
    right_insets: list[float] = []
    x0, x1 = math.floor(left) - 2, math.ceil(right) + 2
    lines = [
        RulerLine.model_construct(
            start=(x0, round(bottom + height * (0.04 + 0.92 * k / 8.0))),
            end=(x1, round(bottom + height * (0.04 + 0.92 * k / 8.0))),
        )
        for k in range(9)
    ]
    total = x1 - x0
    for measured in precision.measure_lines(ink, lines):
        ink_spans = [s for s in measured["spans"] if s["kind"] == "ink"]
        if not ink_spans:
            left_insets.append((right - left) * 0.5)
            right_insets.append((right - left) * 0.5)
            continue
        first_x = x0 + ink_spans[0]["from"] * total
        last_x = x0 + ink_spans[-1]["to"] * total
        left_insets.append(max(0.0, first_x - left))
        right_insets.append(max(0.0, right - last_x))
    return (
        sum(left_insets) / len(left_insets) / height,
        sum(right_insets) / len(right_insets) / height,
    )


def _bearing_for_inset(
    inset_ratio: float, straight: float, round_sb: float, open_sb: float
) -> int:
    if inset_ratio <= 0.012:
        return round(straight)
    if inset_ratio <= 0.11:
        t = (inset_ratio - 0.012) / 0.098
        return round(straight + (round_sb - straight) * t)
    if inset_ratio <= 0.28:
        t = (inset_ratio - 0.11) / 0.17
        return round(round_sb + (open_sb - round_sb) * t)
    return round(open_sb)


def auto_space(family: Family, op: AutoSpace) -> None:
    if op.source is not None:
        master = by_id(family.masters, op.source)
        drawings: dict[str, Drawing] = {
            g.id: master.drawings.get(g.id, g) for g in family.glyphs
        }
        flat = resolved_drawings(drawings)
    else:
        drawings = {g.id: g for g in family.glyphs}
        flat = dict(resolved(family))
    by_gid = {g.id: g for g in family.glyphs}
    target_ids = (
        list(dict.fromkeys(op.glyphs)) if op.glyphs else [g.id for g in family.glyphs]
    )
    composites: list[str] = []
    for gid in target_ids:
        glyph_meta = by_id(family.glyphs, gid)
        drawing = drawings[gid]
        if glyph_meta.char and ud.category(glyph_meta.char) == "Mn":
            continue
        if not drawing.contours and drawing.components:
            composites.append(gid)
            continue
        ink = flat[gid]
        if not ink.contours:
            if op.mode == "monospace" and glyph_meta.char == " ":
                drawing.advance = op.advance
            continue
        box = bounds(ink)
        left, _, right, _ = box
        ink_width = right - left
        if op.mode == "monospace":
            target_left = round((op.advance - ink_width) / 2.0)
            dx = target_left - round(left)
            _shift_drawing_x(drawing, dx)
            drawing.advance = op.advance
        else:
            l_ratio, r_ratio = _edge_insets(ink, box)
            lsb = _bearing_for_inset(
                l_ratio, op.straight_bearing, op.round_bearing, op.open_bearing
            )
            rsb = _bearing_for_inset(
                r_ratio, op.straight_bearing, op.round_bearing, op.open_bearing
            )
            dx = lsb - math.floor(left)
            _shift_drawing_x(drawing, dx)
            drawing.advance = max(1, round(ink_width + lsb + rsb))
    if composites:
        for gid in composites:
            drawing = drawings[gid]
            base = drawings.get(drawing.components[0].source)
            if base is not None and drawing.components[0].source in by_gid:
                drawing.components[0].x = 0
                drawing.components[0].y = 0
                drawing.advance = op.advance if op.mode == "monospace" else base.advance
        align_components(family)


def parse_metric_key(
    key: str,
    side: str,
    family: Family,
    flat: Mapping[str, Glyph],
) -> int:
    """Evaluate a sidebearing/width key like '=H', '=|O', '=n+10', '==o', '=600'."""
    text = key.strip()
    if text.startswith("=") and re.fullmatch(r"=[+-]?\d+(?:\.\d+)?", text):
        return round(float(text[1:]))
    match = _METRIC_KEY_RE.fullmatch(text)
    if not match:
        raise ValueError(
            f"Invalid metric key {key!r}. Use '=H', '=|O', '=n+10', or '=600'."
        )
    prefix, mirror, ref_name, sign, offset_s = match.groups()
    offset = float(offset_s) * (-1.0 if sign == "-" else 1.0) if offset_s else 0.0
    if not ref_name:
        raise ValueError(f"Metric key {key!r} is missing a reference glyph.")
    ref = next(
        (
            g
            for g in family.glyphs
            if g.id == ref_name or g.name == ref_name or g.char == ref_name
        ),
        None,
    )
    if ref is None:
        raise ValueError(f"Metric key {key!r} refers to unknown glyph {ref_name!r}.")
    if side == "width":
        return max(0, round(ref.advance + offset))
    ref_ink = flat[ref.id]
    l_sb, r_sb = (
        (
            math.floor(bounds(ref_ink)[0]),
            round(ref.advance) - math.ceil(bounds(ref_ink)[2]),
        )
        if ref_ink.contours
        else (0, 0)
    )
    if prefix == "==" or mirror:
        val = r_sb if side == "left" else l_sb
    else:
        val = l_sb if side == "left" else r_sb
    return round(val + offset)


def recalculate_metrics(
    family: Family, glyph_ids: list[str] | None = None
) -> list[str]:
    """Propagate linked sidebearing and width metric keys across target glyphs."""
    targets = (
        [by_id(family.glyphs, gid) for gid in dict.fromkeys(glyph_ids)]
        if glyph_ids
        else list(family.glyphs)
    )
    changed: list[str] = []
    # Two passes resolve chained keys (e.g. C -> O -> o).
    for _ in range(2):
        flat = resolved(family)
        for g in targets:
            if not (g.left_metric_key or g.right_metric_key or g.width_metric_key):
                continue
            ink = flat[g.id]
            updated = False
            if g.width_metric_key:
                new_adv = parse_metric_key(g.width_metric_key, "width", family, flat)
                if new_adv != g.advance:
                    g.advance = new_adv
                    updated = True
            if ink.contours:
                box = bounds(ink)
                cur_lsb = math.floor(box[0])
                cur_rsb = round(g.advance) - math.ceil(box[2])
                if g.left_metric_key:
                    target_lsb = parse_metric_key(
                        g.left_metric_key, "left", family, flat
                    )
                    dx = target_lsb - cur_lsb
                    if dx:
                        _shift_drawing_x(g, dx)
                        g.advance = max(0, round(g.advance + dx))
                        updated = True
                if g.right_metric_key and not g.width_metric_key:
                    target_rsb = parse_metric_key(
                        g.right_metric_key, "right", family, flat
                    )
                    delta = target_rsb - cur_rsb
                    if delta:
                        g.advance = max(0, round(g.advance + delta))
                        updated = True
            if updated and g.id not in changed:
                changed.append(g.id)
    if changed:
        align_components(family)
    return changed
