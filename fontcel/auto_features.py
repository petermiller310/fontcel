"""Automatic OpenType suffix feature generation and contextual alternate shuffler."""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence

from .drawing import resolved
from .model import Family, production_glyph_name

# Standard glyph-name suffixes mapped to OpenType GSUB feature tags.
SUFFIX_TO_FEATURE: dict[str, str] = {
    **{f"ss{i:02d}": f"ss{i:02d}" for i in range(1, 21)},
    "sc": "smcp",
    "smcp": "smcp",
    "c2sc": "c2sc",
    "case": "case",
    "tf": "tnum",
    "tnum": "tnum",
    "pf": "pnum",
    "pnum": "pnum",
    "osf": "onum",
    "onum": "onum",
    "lf": "lnum",
    "lnum": "lnum",
    "numr": "numr",
    "dnom": "dnom",
    "sups": "sups",
    "subs": "subs",
    "sinf": "subs",
    "zero": "zero",
    "salt": "salt",
    "swsh": "swsh",
    "titl": "titl",
}

_ALT_NUM_RE = re.compile(r"^(.+?)\.([A-Za-z]+?)(\d+)$")


def auto_suffix_features(
    names: Mapping[str, str],
    *,
    skip_features: Collection[str] = frozenset(),
) -> str:
    """Generate GSUB features from standard glyph-name suffixes (`.ss01`, `.sc`, `.case`, `.tnum`, etc.) plus `aalt`."""
    all_names = set(names.values())
    if not all_names:
        return ""
    skip = set(skip_features)

    # feature_tag -> list of (base_gname, target_gname)
    single_rules: dict[str, list[tuple[str, str]]] = {}
    salt_alts: dict[str, list[str]] = {}

    for gname in sorted(all_names):
        if "." not in gname or gname.startswith("."):
            continue
        base, suffix = gname.rsplit(".", 1)
        if not base or base not in all_names:
            continue
        tag = SUFFIX_TO_FEATURE.get(suffix)
        if tag is None or tag in skip:
            continue
        if tag == "salt":
            salt_alts.setdefault(base, []).append(gname)
        else:
            single_rules.setdefault(tag, []).append((base, gname))

    # Also gather numbered `.salt1`, `.salt2` under `salt` when not skipped.
    if "salt" not in skip:
        for gname in sorted(all_names):
            m = _ALT_NUM_RE.match(gname)
            if not m or m.group(2) != "salt":
                continue
            base = m.group(1)
            if base in all_names and gname not in salt_alts.get(base, ()):
                salt_alts.setdefault(base, []).append(gname)

    blocks: list[str] = []
    emitted_tags: list[str] = []

    for tag in sorted(single_rules):
        seen_bases: set[str] = set()
        rows: list[str] = []
        for base, target in single_rules[tag]:
            if base in seen_bases:
                continue
            seen_bases.add(base)
            rows.append(f"  sub \\{base} by \\{target};")
        if rows:
            blocks.append(f"feature {tag} {{\n" + "\n".join(rows) + f"\n}} {tag};")
            emitted_tags.append(tag)

    if salt_alts and "salt" not in skip:
        rows = []
        for base, targets in sorted(salt_alts.items()):
            if len(targets) == 1:
                rows.append(f"  sub \\{base} by \\{targets[0]};")
            else:
                alts = " ".join("\\" + t for t in targets)
                rows.append(f"  sub \\{base} from [{alts}];")
        if rows:
            blocks.append("feature salt {\n" + "\n".join(rows) + "\n} salt;")
            emitted_tags.append("salt")

    if emitted_tags and "aalt" not in skip:
        refs = "\n".join(f"  feature {tag};" for tag in emitted_tags)
        blocks.insert(0, f"feature aalt {{\n{refs}\n}} aalt;")

    return ("\n".join(blocks) + "\n") if blocks else ""


def build_calt_shuffler(
    family: Family,
    *,
    suffixes: Sequence[str] | None = None,
    window: int = 2,
    feature_tag: str = "calt",
) -> str:
    """Build compact cyclic OpenType `calt` FEA for multi-alternate (handwriting/Playpen-style) glyphs."""
    if not re.fullmatch(r"[A-Za-z0-9]{4}", feature_tag):
        raise ValueError(f"Feature tag must be 4 ASCII chars, got {feature_tag!r}.")
    window = max(1, min(4, int(window)))

    flat = resolved(family)
    exported = [
        g
        for g in family.glyphs
        if g.export
        and (
            flat[g.id].contours
            or g.components
            or g.color_layers
            or production_glyph_name(g) in ("space", "nbspace")
        )
    ]
    prod_names = [production_glyph_name(g) for g in exported]
    name_set = set(prod_names)

    # Determine alternate suffixes (e.g. [".alt1", ".alt2"]).
    chosen_suffixes: list[str]
    if suffixes:
        chosen_suffixes = [
            s if s.startswith(".") else f".{s}" for s in dict.fromkeys(suffixes)
        ]
    else:
        prefix_counts: dict[str, set[str]] = {}
        for gname in prod_names:
            m = _ALT_NUM_RE.match(gname)
            if not m:
                continue
            base, pref, num = m.group(1), m.group(2), m.group(3)
            if base in name_set and pref in ("alt", "calt", "var"):
                prefix_counts.setdefault(pref, set()).add(f".{pref}{num}")
        if not prefix_counts:
            raise ValueError(
                "No numbered alternates found (expected glyph names like 'a.alt1', 'a.alt2'). "
                "Pass suffixes=['.alt1', '.alt2'] explicitly or add alternate glyphs first."
            )
        best_pref = max(prefix_counts, key=lambda p: len(prefix_counts[p]))

        def _num_key(s: str) -> int:
            m_num = re.search(r"\d+$", s)
            return int(m_num.group(0)) if m_num else 0

        chosen_suffixes = sorted(prefix_counts[best_pref], key=_num_key)

    # Collect bases that have every requested alternate suffix.
    bases = sorted(
        base
        for base in name_set
        if "." not in base
        and all(f"{base}{suf}" in name_set for suf in chosen_suffixes)
    )
    if not bases:
        raise ValueError(
            f"No base glyphs have all alternate suffixes {chosen_suffixes!r}."
        )

    variants: list[list[str]] = [
        bases,
        *[[f"{base}{suf}" for base in bases] for suf in chosen_suffixes],
    ]
    k = len(variants)
    participating = {g for group in variants for g in group}
    other_glyphs = sorted(
        gname for gname in name_set if gname != ".notdef" and gname not in participating
    )

    lines: list[str] = []
    for idx, group in enumerate(variants):
        members = " ".join("\\" + g for g in group)
        lines.append(f"@FC_shuf_v{idx} = [{members}];")
    if other_glyphs:
        others = " ".join("\\" + g for g in other_glyphs)
        lines.append(f"@FC_shuf_other = [{others}];")

    # Single-substitution helper lookups: v0 -> v1, v0 -> v2, ..., v0 -> v{k-1}
    for idx in range(1, k):
        lines.append(
            f"lookup FC_shuf_to_{idx} {{\n"
            f"  sub @FC_shuf_v0 by @FC_shuf_v{idx};\n"
            f"}} FC_shuf_to_{idx};"
        )

    # Contextual cycling rules: rotate phase across adjacent cycling glyphs and across up to
    # `window - 1` intervening non-cycling glyphs (spaces, punctuation, non-alternating letters).
    rules: list[str] = []
    for prev_idx in range(k - 1):
        next_idx = prev_idx + 1
        rules.append(
            f"  sub @FC_shuf_v{prev_idx} @FC_shuf_v0' lookup FC_shuf_to_{next_idx};"
        )
        if other_glyphs:
            for gap in range(1, window):
                spacer = " ".join(["@FC_shuf_other"] * gap)
                rules.append(
                    f"  sub @FC_shuf_v{prev_idx} {spacer} @FC_shuf_v0' lookup FC_shuf_to_{next_idx};"
                )

    lines.append(
        f"feature {feature_tag} {{\n" + "\n".join(rules) + f"\n}} {feature_tag};"
    )
    return "\n".join(lines) + "\n"


def apply_calt_shuffler(
    family: Family,
    *,
    suffixes: Sequence[str] | None = None,
    window: int = 2,
    feature_tag: str = "calt",
) -> str:
    """Generate and splice a cyclic `calt` shuffler block into `family.features_fea`."""
    block = build_calt_shuffler(
        family, suffixes=suffixes, window=window, feature_tag=feature_tag
    )
    splice_features(family, f"shuffler:{feature_tag}", block)
    return block


def splice_features(family: Family, label: str, block: str) -> None:
    """Add a labelled block to `features_fea`, or replace the one with that label."""
    existing = family.features_fea.strip()
    marker_start = f"# fontcel:{label}:start"
    marker_end = f"# fontcel:{label}:end"
    wrapped = f"{marker_start}\n{block.strip()}\n{marker_end}"
    if marker_start in existing and marker_end in existing:
        before = existing[: existing.index(marker_start)].rstrip()
        after = existing[existing.index(marker_end) + len(marker_end) :].lstrip()
        combined = "\n\n".join(p for p in (before, wrapped, after) if p)
    elif existing:
        combined = f"{existing}\n\n{wrapped}"
    else:
        combined = wrapped
    family.features_fea = combined + "\n"
