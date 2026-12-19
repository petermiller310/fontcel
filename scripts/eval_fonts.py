"""Headless Bitter-Lesson font evaluation & blind A/B specimen comparison CLI.

Usage:
    uv run python scripts/eval_fonts.py score <font.ttf|db:project_id> [--out dir]
    uv run python scripts/eval_fonts.py compare <target_a> <target_b> --out <dir>
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sqlite3
import tempfile
from io import BytesIO
from pathlib import Path
from typing import Any

from fontTools.ttLib import TTFont
from PIL import Image, ImageDraw, ImageFilter

from fontcel import compiled, critique, proofing, store
from fontcel.font import ShapingFont, font_bytes, raster_font
from fontcel.model import Family

ASCII_CORE = (
    "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    "abcdefghijklmnopqrstuvwxyz"
    "0123456789"
    "!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~ "
)
CONFUSABLES = [
    ("0", "O"),
    ("1", "I"),
    ("1", "l"),
    ("I", "l"),
    ("c", "e"),
    ("a", "o"),
    ("5", "S"),
    ("8", "B"),
    ("rn", "m"),
]
JUDGE_PROMPT = (
    "Blind A/B type critique (Candidate A left, Candidate B right). "
    "Grade 1-10 on curve craft, contrast/overshoot, spacing & 14-28px light/dark color, "
    "and confusables (0/O, 1/I/l, rn/m, c/e). Return JSON with winner, scores, worst_glyphs_A/B, rationale."
)


def load_target(spec: str) -> Family:
    if spec.startswith("db:"):
        db = store.home() / "studio.sqlite3"
        conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        row = conn.execute(
            "SELECT doc FROM projects WHERE id=?", (spec[3:],)
        ).fetchone()
        conn.close()
        if not row:
            raise ValueError(f"Project {spec[3:]!r} not found.")
        return Family.model_validate_json(row[0])
    with tempfile.TemporaryDirectory(prefix="fontcel-eval-") as tmp:
        prev = os.environ.get("FONTCEL_HOME")
        os.environ["FONTCEL_HOME"] = tmp
        try:
            store.init()
            info = compiled.load(spec, inspect=True)
            wanted = ASCII_CORE if info["glyph_count"] > 512 else None
            if wanted is not None:
                with TTFont(Path(spec).expanduser(), lazy=True) as tt:
                    cmap = {chr(n) for n in (tt.getBestCmap() or {})}
                wanted = "".join(c for c in ASCII_CORE if c in cmap) or None
            pid = compiled.load(spec, characters=wanted)["project_id"]
            return store.read_document(pid).family
        finally:
            if prev is None:
                os.environ.pop("FONTCEL_HOME", None)
            else:
                os.environ["FONTCEL_HOME"] = prev


def confusables_check(family: Family, size: int = 16) -> dict[str, Any]:
    avail = {g.char for g in family.glyphs if g.char}
    data = font_bytes(family)
    shaper, font = ShapingFont(family, data), raster_font(data, size)
    bw, bh = max(24, size * 2), max(24, round(size * 1.6))

    def norm(txt: str) -> bytes:
        img = Image.new("L", (bw, bh), 0)
        d = ImageDraw.Draw(img)
        for item in shaper.shape(txt)["items"]:
            d.text(
                (
                    4 + item["x"] * size / 1000,
                    round(size * 1.15) - item["y"] * size / 1000,
                ),
                chr(0xF0000 + item["index"]),
                font=font,
                fill=255,
                anchor="ls",
            )
        if not (bb := img.getbbox()):
            return bytes(bw * bh)
        crop = img.crop(bb)
        out = Image.new("L", (bw, bh), 0)
        out.paste(crop, ((bw - crop.width) // 2, (bh - crop.height) // 2))
        return out.tobytes()

    rows: list[dict[str, Any]] = []
    for a, b in CONFUSABLES:
        if all(c in avail for c in a + b):
            ba, bb = norm(a), norm(b)
            union = sum(x > 20 or y > 20 for x, y in zip(ba, bb, strict=True))
            if union:
                dist = round(
                    sum(abs(x - y) / 255 for x, y in zip(ba, bb, strict=True)) / union,
                    3,
                )
                rows.append(
                    {"pair": f"{a}/{b}", "distance": dist, "distinct": dist >= 0.12}
                )
    return {
        "checked": len(rows),
        "warnings": [r for r in rows if not r["distinct"]],
        "min_distance": min((r["distance"] for r in rows), default=None),
    }


def word_gray_cv(family: Family) -> float | None:
    avail = {g.char for g in family.glyphs if g.char}
    words = [
        w
        for w in ("minimum", "Hamburgefontsiv", "handgloves", "nnono")
        if all(c in avail for c in w)
    ][:3]
    if not words:
        return None
    data = font_bytes(family)
    shaper, size = ShapingFont(family, data), 48
    font = raster_font(data, size)
    cvs: list[float] = []
    for word in words:
        run = shaper.shape(word)
        w, h = max(32, math.ceil(run["width"] * size / 1000) + 32), round(size * 1.6)
        img = Image.new("L", (w, h), 0)
        d = ImageDraw.Draw(img)
        for item in run["items"]:
            d.text(
                (
                    16 + item["x"] * size / 1000,
                    round(size * 1.15) - item["y"] * size / 1000,
                ),
                chr(0xF0000 + item["index"]),
                font=font,
                fill=255,
                anchor="ls",
            )
        bb = img.getbbox()
        if not bb or bb[2] - bb[0] < 20:
            continue
        raw = img.filter(ImageFilter.GaussianBlur(radius=6.0)).tobytes()
        x0, x1 = (
            bb[0] + round((bb[2] - bb[0]) * 0.12),
            bb[2] - round((bb[2] - bb[0]) * 0.12),
        )
        cols = [
            sum(raw[y * w + x] for y in range(bb[1], bb[3]))
            / max(1, bb[3] - bb[1])
            / 255
            for x in range(x0, x1)
        ]
        mean_v = sum(cols) / max(1, len(cols))
        if mean_v >= 1e-4:
            cvs.append(
                math.sqrt(sum((v - mean_v) ** 2 for v in cols) / len(cols)) / mean_v
            )
    return round(sum(cvs) / len(cvs), 3) if cvs else None


def score_family(family: Family) -> dict[str, Any]:
    crit = critique.critique(family, max_issues=15)
    gray_cv = word_gray_cv(family)
    conf = confusables_check(family, size=16)
    kern = critique.analyze_kerning(family)
    comp = float(crit["score"])
    if gray_cv is not None:
        comp -= min(12.0, max(0.0, (gray_cv - 0.28) * 40.0))
    if conf["checked"] > 0:
        comp -= min(15.0, len(conf["warnings"]) * 4.0)
    if not crit["is_monospace_detected"] and kern["checked_pairs"] > 0:
        comp -= min(12.0, (kern["needing_adjustment"] / kern["checked_pairs"]) * 15.0)
    return {
        "name": family.name,
        "composite_score": round(max(0.0, min(100.0, comp)), 1),
        "critique_score": crit["score"],
        "counts": crit["counts"],
        "stem_metrics": crit["stem_metrics"],
        "overshoot": crit["overshoot"],
        "word_gray_cv": gray_cv,
        "confusables_16px": conf,
        "kerning_needing_adjustment": kern["needing_adjustment"],
        "top_issues": crit["top_issues"][:8],
    }


def compare_specimens(fa: Family, fb: Family, label_a: str, label_b: str) -> bytes:
    ia = Image.open(BytesIO(proofing.specimen_sheet(fa, mode="full")[0]))
    ib = Image.open(BytesIO(proofing.specimen_sheet(fb, mode="full")[0]))
    for im, lbl in ((ia, label_a), (ib, label_b)):
        d = ImageDraw.Draw(im)
        d.rectangle((0, 0, im.width, 78), fill="#20262c")
        d.text((24, 28), lbl, fill="#f8fafc")
    canvas = Image.new(
        "RGB", (ia.width + ib.width + 24, max(ia.height, ib.height)), "#cbd5e1"
    )
    canvas.paste(ia, (0, 0))
    canvas.paste(ib, (ia.width + 24, 0))
    out = BytesIO()
    canvas.save(out, format="PNG")
    return out.getvalue()


def main() -> None:
    parser = argparse.ArgumentParser(description="Fontcel eval & blind A/B comparator")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_s = sub.add_parser("score")
    p_s.add_argument("target")
    p_s.add_argument("--out", default=None)
    p_c = sub.add_parser("compare")
    p_c.add_argument("target_a")
    p_c.add_argument("target_b")
    p_c.add_argument("--out", required=True)
    p_c.add_argument("--label-a", default="Candidate A")
    p_c.add_argument("--label-b", default="Candidate B")
    args = parser.parse_args()
    if args.cmd == "score":
        fam = load_target(args.target)
        print(json.dumps(score_family(fam), indent=2, ensure_ascii=False))
        if args.out:
            dest = Path(args.out)
            dest.mkdir(parents=True, exist_ok=True)
            (dest / "specimen.png").write_bytes(
                proofing.specimen_sheet(fam, mode="full")[0]
            )
            (dest / "critique.png").write_bytes(proofing.critique_sheet(fam)[0])
    else:
        fa, fb = load_target(args.target_a), load_target(args.target_b)
        dest = Path(args.out)
        dest.mkdir(parents=True, exist_ok=True)
        (dest / "ab-comparison.png").write_bytes(
            compare_specimens(fa, fb, args.label_a, args.label_b)
        )
        sa, sb = score_family(fa), score_family(fb)
        rep = {
            "judge_prompt": JUDGE_PROMPT,
            "A": sa,
            "B": sb,
            "delta": round(sb["composite_score"] - sa["composite_score"], 1),
        }
        (dest / "ab-report.json").write_text(
            json.dumps(rep, indent=2), encoding="utf-8"
        )
        print(
            json.dumps(
                {
                    "A": sa["composite_score"],
                    "B": sb["composite_score"],
                    "delta": rep["delta"],
                }
            )
        )


if __name__ == "__main__":
    main()
