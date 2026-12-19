"""Write a scratch TTF whose class kerning expands to size² specific pairs."""

from __future__ import annotations

import argparse
from pathlib import Path

from fontcel import font
from fontcel.model import Family, Glyph, KernGroup
from fontcel.sample import starter


def dense_font(size: int) -> bytes:
    if not 26 <= size <= 4096:
        raise ValueError("Choose a size between 26 and 4096.")
    shapes = starter().glyphs
    letters = "HOABCDEFGIJKLMNPQRSTUVWXYZ"
    glyphs = [
        Glyph(id=ch, char=ch, advance=620, contours=shapes[i % 3].contours)
        for i, ch in enumerate(letters)
    ]
    for i in range(size - len(glyphs)):
        glyphs.append(
            Glyph(
                id=f"g{i}",
                char=chr(0x4E00 + i),
                advance=620,
                contours=shapes[i % 3].contours,
            )
        )
    ids = [g.id for g in glyphs]
    family = Family(
        name="Dense",
        glyphs=glyphs,
        kern_groups=[
            KernGroup(name="left", side="left", members=ids),
            KernGroup(name="right", side="right", members=ids),
        ],
        kerning={"@left/@right": -30},
        preview="HOHO",
    )
    return font.font_bytes(family, "ttf", timestamp=1700000000)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("size", type=int)
    parser.add_argument("path", type=Path)
    args = parser.parse_args()
    raw = dense_font(args.size)
    with args.path.open("xb") as output:
        output.write(raw)
