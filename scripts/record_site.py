"""Records the two sessions that the website's demo plays back.

Every save goes through the real engine in a throwaway FONTCEL_HOME, so the
revisions, activity, checks and fonts are what Fontcel returns. The edits are
scripted. No model takes part.

Usage:
    uv run --locked python scripts/record_site.py --home /tmp/fontcel-site
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any

from fontTools.fontBuilder import FontBuilder
from fontTools.pens.qu2cuPen import Qu2CuPen
from fontTools.pens.t2CharStringPen import T2CharStringPen
from fontTools.ttLib import TTFont
from fontTools.varLib.instancer import instantiateVariableFont

from fontcel import server

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "web/site"
LETTERS = OUT / "film/letters.json"
FRANKLIN = ROOT / "web/brand/fonts/LibreFranklin.woff"
CAPS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
LOWER = "abcdefghijklmnopqrstuvwxyz"
FIGURES = "0123456789"
PROOF = "The Quick Brown Fox Jumps Over The Lazy Dog"


def prepare(home: Path) -> Path:
    home = home.expanduser().resolve()
    real = (Path.home() / ".fontcel").resolve()
    if home == real or real in home.parents or home in real.parents:
        raise SystemExit(f"{home} could hold your own projects. Choose another folder.")
    if (home / "studio.sqlite3").exists():
        raise SystemExit(f"{home} already has projects. Choose an empty folder.")
    home.mkdir(parents=True, exist_ok=True)
    os.environ["FONTCEL_HOME"] = str(home)
    return home


def number(value: float | None) -> float | int | None:
    if value is None:
        return None
    rounded = round(value, 1)
    return int(rounded) if rounded == int(rounded) else rounded


def pack(glyph: dict[str, Any]) -> list[Any]:
    """The compact form that web/site/story.ts unpacks."""
    contours = []
    for contour in glyph["contours"]:
        points = []
        for p in contour["points"]:
            row = [number(p["x"]), number(p["y"]), int(bool(p.get("smooth")))]
            into, out = p.get("incoming"), p.get("outgoing")
            if into or out:
                row += [number(v) for v in (into or [None, None])]
                row += [number(v) for v in (out or [None, None])]
            points.append(row)
        contours.append([int(contour["role"] == "counter"), points])
    return [glyph["id"], glyph["char"], number(glyph["advance"]), contours]


class Session:
    """One project, and a note of everything that was saved in it."""

    def __init__(self, server: Any, project: str) -> None:
        self.server = server
        self.project = project
        self.revision = 0
        self.actions: list[dict[str, Any]] = []
        self.saves: list[dict[str, Any]] = []
        self.last: dict[str, Any] = {}
        self.keep()

    def keep(self) -> None:
        state = self.server.studio_state(self.project)
        if state["font_build_error"]:
            raise SystemExit(state["font_build_error"])
        before = {g["id"]: g for g in self.last.get("family", {}).get("glyphs", [])}
        changed = [
            pack(g) for g in state["family"]["glyphs"] if before.get(g["id"]) != g
        ]
        self.last = state
        self.revision = state["revision"]
        self.saves.append(
            {
                "revision": self.revision,
                "changed": changed if before else [],
                "score": state["critique"]["score"],
                "otf": state["font_otf_base64"],
            }
        )

    def save(self, label: str, operations: list[dict[str, Any]]) -> None:
        self.server.store.edit(
            self.project, self.revision, label, operations, "Assistant"
        )
        self.keep()
        latest = self.last["activity"][0]
        self.actions.append(
            {key: latest[key] for key in ("label", "revision", "glyphs")}
        )

    def write(self, name: str, base: list[Any], exported: dict[str, Any]) -> None:
        family = self.last["family"]
        critique = self.last["critique"]
        data = {
            "project": family["name"],
            "units_per_em": family["units_per_em"],
            "vertical": family["vertical"],
            "face_info": {
                key: family["face_info"][key]
                for key in ("style", "weight_class", "version")
            },
            "preview": family["preview"],
            "critique": {
                key: critique[key] for key in ("stem_metrics", "overshoot", "counts")
            },
            "exported": exported,
            "base_glyphs": base,
            "actions": self.actions,
            "saves": self.saves,
        }
        path = OUT / f"{name}.json"
        path.write_text(json.dumps(data, separators=(",", ":"), ensure_ascii=False))
        print(
            f"{path.relative_to(ROOT)}: {len(self.saves)} saves, {path.stat().st_size} bytes"
        )


def export(server: Any, session: Session) -> dict[str, Any]:
    made = server.export_font(session.project, "otf")
    return {
        "filename": Path(made["path"]).name,
        "size": Path(made["path"]).stat().st_size,
    }


def word(server: Any) -> Session:
    """The seven letters of the walking film: first the points, then the handles."""
    letters = json.loads(LETTERS.read_text(encoding="utf-8"))["letters"]
    made = server.manage_project(
        action="create", name="Fontcel Walk", characters="Fontcel"
    )
    ids = made["glyph_ids"]
    s = Session(server, made["project_id"])
    s.server.store.edit(
        s.project,
        s.revision,
        "Set the heights",
        [
            {
                "op": "vertical_metrics",
                "metrics": {
                    "ascender": 800,
                    "cap_height": 730,
                    "x_height": 530,
                    "descender": -200,
                },
            },
            {"op": "specimen", "text": "Fontcel"},
            {
                "op": "set_font_info",
                "info": {"style": "Bold", "weight_class": 700, "version": "1.000"},
            },
        ],
        "Assistant",
    )
    s.saves.clear()
    s.keep()
    base = [pack(g) for g in s.last["family"]["glyphs"]]

    def glyph(char: str, handles: bool) -> dict[str, Any]:
        one = letters[char]
        contours = []
        for index, contour in enumerate(one["contours"]):
            points = []
            for p, (x, y, smooth, ix, iy, ox, oy) in enumerate(contour):
                point: dict[str, Any] = {"id": f"c{index}p{p}", "x": x, "y": y}
                if handles:
                    point["smooth"] = bool(smooth)
                    if ix is not None:
                        point["incoming"] = [ix, iy]
                    if ox is not None:
                        point["outgoing"] = [ox, oy]
                points.append(point)
            contours.append(
                {
                    "id": f"c{index}",
                    "role": "counter" if index else "outline",
                    "points": points,
                }
            )
        return {
            "id": ids[char],
            "char": char,
            "advance": one["advance"],
            "contours": contours,
        }

    for char in "Fontcel":
        curved = any(
            p[3] is not None or p[5] is not None
            for c in letters[char]["contours"]
            for p in c
        )
        if curved:
            s.save(
                f"Place the points of {char}",
                [{"op": "put_glyph", "glyph": glyph(char, False)}],
            )
        s.save(f"Draw {char}", [{"op": "put_glyph", "glyph": glyph(char, True)}])
    s.save(
        "Kern the word",
        [
            {"op": "kern_rule", "left": ids[a], "right": ids[b], "value": value}
            for (a, b), value in (("Fo", -26), ("nt", -10), ("tc", -14), ("ce", -6))
        ],
    )
    s.write("word", base, export(server, s))
    return s


def franklin_file(weight: int, path: Path) -> None:
    """Libre Franklin at one weight, with cubic curves, under a name of its own."""
    font = instantiateVariableFont(TTFont(FRANKLIN), {"wght": weight})
    font.flavor = None
    cmap = {ord(c): font.getBestCmap()[ord(c)] for c in " " + CAPS + LOWER + FIGURES}
    order = [".notdef", *dict.fromkeys(cmap.values())]
    shapes, advances = font.getGlyphSet(), {}
    strings = {}
    for name in order:
        advances[name] = (font["hmtx"][name][0], 0)
        pen = T2CharStringPen(advances[name][0], shapes)
        shapes[name].draw(Qu2CuPen(pen, 1.0, all_cubic=True))
        strings[name] = pen.getCharString()
    fb = FontBuilder(font["head"].unitsPerEm, isTTF=False)
    fb.setupGlyphOrder(order)
    fb.setupCharacterMap(cmap)
    fb.setupCFF("FranklinSans-Regular", {"FullName": "Franklin Sans"}, strings, {})
    fb.setupHorizontalMetrics(advances)
    fb.setupHorizontalHeader(ascent=966, descent=-246)
    fb.setupNameTable({"familyName": "Franklin Sans", "styleName": "Regular"})
    fb.setupOS2(
        sTypoAscender=966, sTypoDescender=-246, sCapHeight=742, sxHeight=530,
        usWinAscent=1000, usWinDescent=300, fsSelection=0b11000000, usWeightClass=weight,
    )  # fmt: skip
    fb.setupPost()
    fb.save(path)


def family(server: Any, home: Path) -> Session:
    """A whole font, from Regular to Black: five letters by hand, then the rest."""
    files = {}
    for weight in (400, 900):
        files[weight] = home / f"FranklinSans-{weight}.otf"
        franklin_file(weight, files[weight])
    regular = server.manage_project(
        action="import", name="Franklin Sans", path=str(files[400])
    )
    black = server.manage_project(
        action="import", name="Franklin Sans Black", path=str(files[900])
    )
    for made in (regular, black):
        state = server.studio_state(made["project_id"])
        drawn = [g["id"] for g in state["family"]["glyphs"] if g["contours"]]
        server.store.edit(
            made["project_id"],
            state["revision"],
            "Add points at extremes",
            [{"op": "clean_outline", "glyph": gid} for gid in drawn],
            "Assistant",
        )
    heavy = {
        g["char"]: g
        for g in server.studio_state(black["project_id"])["family"]["glyphs"]
        if g["char"]
    }
    s = Session(server, regular["project_id"])
    s.server.store.edit(
        s.project,
        s.revision,
        "Set the proof",
        [{"op": "specimen", "text": PROOF}],
        "Assistant",
    )
    s.saves.clear()
    s.keep()
    ids = {g["char"]: g["id"] for g in s.last["family"]["glyphs"] if g["char"]}
    base = [pack(g) for g in s.last["family"]["glyphs"]]

    def redraw(label: str, chars: str, *also: dict[str, Any]) -> None:
        drawn = [
            {"op": "put_glyph", "glyph": {**heavy[c], "id": ids[c]}} for c in chars
        ]
        s.save(label, [*drawn, *also])

    first = "RagS"
    style = {
        "op": "set_font_info",
        "info": {
            **s.last["family"]["face_info"],
            "style": "Black",
            "weight_class": 900,
        },
    }
    for char in first:
        redraw(f"Draw {char} in Black", char)
    redraw("Draw the capitals in Black", "".join(c for c in CAPS if c not in first))
    redraw("Draw the lowercase in Black", "".join(c for c in LOWER if c not in first))
    redraw("Draw the figures in Black", FIGURES, style)
    s.write("family", base, export(server, s))
    return s


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--home", type=Path, required=True)
    home = prepare(parser.parse_args().home)
    word(server)
    family(server, home)


if __name__ == "__main__":
    main()
