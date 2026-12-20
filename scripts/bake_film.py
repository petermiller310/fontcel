"""Bakes "Fontcel walks in" for the website, from the film's own source.

The film is a separate Rive project. This reads its geometry (letters.py, rig.py,
story.py, march.py), writes nothing there, and stores every point and handle of
every letter, so the page can draw the film without a Rive runtime.

Usage:
    python3 -B scripts/bake_film.py path/to/the/film
"""

from __future__ import annotations

import base64
import json
import sys
from importlib import import_module
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "web/site/film"
FPS = 60
#: A font unit is at most 0.6 px in the film, so half a unit is out of sight.
STEP = 0.5


def varints(values: list[int]) -> bytes:
    """Zigzag varints. A letter at rest is a run of zeros, stored as 0 and its length."""
    out = bytearray()

    def put(n: int) -> None:
        while n > 127:
            out.append(n & 127 | 128)
            n >>= 7
        out.append(n)

    i = 0
    while i < len(values):
        if values[i] == 0:
            j = i
            while j < len(values) and values[j] == 0:
                j += 1
            put(0)
            put(j - i)
            i = j
        else:
            put(values[i] * 2 if values[i] > 0 else -values[i] * 2 - 1)
            i += 1
    return bytes(out)


def track(states: list[dict[str, Any]], names: list[str]) -> str:
    """One letter: six numbers per point, as the change of the change per frame."""
    packed: list[int] = []
    for name in names:
        for key in ("p", "in", "out"):
            for axis in (0, 1):
                own = [round(s[name][key][axis] / STEP) for s in states]
                if key != "p":
                    own = [
                        v - round(s[name]["p"][axis] / STEP)
                        for v, s in zip(own, states, strict=True)
                    ]
                a = b = 0
                for value in own:
                    packed.append(value - 2 * a + b)
                    a, b = value, a
    return base64.b64encode(varints(packed)).decode("ascii")


def main(film: Path) -> None:
    sys.path.insert(0, str(film.resolve() / "source"))
    letters_, march_, rig, story = map(
        import_module, ("letters", "march", "rig", "story")
    )

    slots, width = letters_.slots()
    letters = {}
    for char in letters_.WORD:
        nodes, contours = letters_.rest(char)
        corners = letters_.corners(char)
        rows = []
        for contour in contours:
            rows.append(
                [
                    [
                        *flip(nodes[n]["p"]),
                        int(n not in corners),
                        *handle(nodes[n], "in"),
                        *handle(nodes[n], "out"),
                    ]
                    for n in contour
                ]
            )
        letters[char] = {
            "advance": letters_.LETTERS[char]["adv"],
            "contours": rows,
        }
    (OUT / "letters.json").write_text(
        json.dumps({"letters": letters}, separators=(",", ":"))
    )

    film_ = story.Film()
    count = round(story.D * FPS) + 1
    times = [i / FPS for i in range(count)]
    cast = {}
    for char in letters_.WORD:
        names = [n for c in film_.w[char].cont for n in c]
        states, grown = [], []
        for t in times:
            own, dx = film_.clock(char, t)
            state = film_.w[char].state(max(own, story.SEE[char]))
            states.append(
                {
                    n: {k: (q[0] + dx, q[1]) for k, q in v.items()}
                    for n, v in state.items()
                }
            )
        for name in names:
            # When this point's handles are out: [from, until, is it a leg].
            legs = [q[0] for q in film_._legs(char)]
            grown.append(
                [
                    [round(a, 3), round(b, 3), int(name in legs)]
                    for a, b in film_.span(char, name)
                ]
            )
        cast[char] = {
            "contours": [len(c) for c in film_.w[char].cont],
            "corners": [int(n in letters_.corners(char)) for n in names],
            "handles": grown,
            "see": story.SEE[char],
            "ink": story.INK[char],
            "track": track(states, names),
        }
    camera = [[round(v, 4) for v in story.cam(t)] for t in times]

    walk = march_.March()
    steps = round(march_.D * FPS)
    marching = {}
    for char in letters_.WORD:
        names = [n for c in walk.w[char].cont for n in c]
        states = [walk.state(char, i / FPS) for i in range(steps)]
        # Back to font units, so both films share one scale and one set of marks.
        states = [
            {
                n: {
                    k: (
                        (q[0] - 960) / march_.SCALE,
                        (q[1] - march_.BASE) / march_.SCALE,
                    )
                    for k, q in v.items()
                }
                for n, v in s.items()
            }
            for s in states
        ]
        legs = [v[0] for v in rig.SIDES[char].values()] + (
            [rig.SEESAW[char]] if char in rig.SEESAW else []
        )
        marching[char] = {
            "contours": [len(c) for c in walk.w[char].cont],
            "corners": [int(n in letters_.corners(char)) for n in names],
            "legs": [int(n in legs) for n in names],
            "track": track(states, names),
        }
    data = {
        "fps": FPS,
        "step": STEP,
        "film": {
            "seconds": story.D,
            "period": story.P,
            "next": story.NEXT,
            "seam": story.SEAM,
            "inkUp": story.INK_UP,
            "slots": [*slots, width],
            "camera": [[row[k] for row in camera] for k in range(3)],
            "cast": cast,
        },
        "march": {
            "seconds": march_.D,
            "speed": march_.V,
            "tick": march_.TICK,
            "scale": march_.SCALE,
            "cast": marching,
        },
    }
    path = OUT / "film.json"
    path.write_text(json.dumps(data, separators=(",", ":")))
    print(path.relative_to(ROOT), path.stat().st_size)


def flip(p: tuple[float, float]) -> list[int]:
    """Fontcel's y points up."""
    return [round(p[0]), round(-p[1])]


def handle(node: dict[str, Any], key: str) -> list[int | None]:
    return [None, None] if node[key] == node["p"] else [*flip(node[key])]


if __name__ == "__main__":
    main(Path(sys.argv[1]))
