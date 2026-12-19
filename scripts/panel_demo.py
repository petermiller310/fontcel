"""Draws a small font live, so that a person can watch the Fontcel panel.

The two agents are scripted. No model takes part.

Usage:
    uv run --locked python scripts/panel_demo.py --home /tmp/fontcel-demo
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from mcp.client.client import Client

ROOT = Path(__file__).resolve().parents[1]
FONTCEL = ROOT / ".venv" / ("Scripts/fontcel.exe" if os.name == "nt" else "bin/fontcel")
MASTERS = ROOT / "web/brand/masters.json"
MARKER = ".fontcel-panel-demo"
DATABASE = "studio.sqlite3"
SESSION = "fontcel-panel-demo"
HEIGHT = 0.7
REGULAR = 0.5
# The brand's l is much wider when it is heavy.
LIGHTER = {"l": 0.28}

# Blocks as x, y, width and height, with the final width of the letter as W.
ROUGH = {
    "F": "0, 0, 70, 700; 0, 630, W, 70; 0, 320, W - 120, 70",
    "o": "0, 0, 70, 700; W - 70, 0, 70, 700; 0, 630, W, 70; 0, 0, W, 70",
    "n": "0, 0, 70, 700; W - 70, 0, 70, 700; 0, 630, W, 70",
    "a": "0, 0, 70, 400; W - 70, 0, 70, 700; 0, 630, W, 70; 0, 330, W, 70; 0, 0, W, 70",
}


def prepare_home(folder: Path) -> Path:
    """Accept a folder only when nothing but this demo has used it."""
    home = folder.expanduser().resolve()
    real = (Path.home() / ".fontcel").resolve()
    # Compare files too, because ~/.Fontcel is the same folder on a Mac.
    if any(
        part == real or (part.exists() and real.exists() and part.samefile(real))
        for part in (home, *home.parents)
    ):
        raise SystemExit(f"{home} holds your own projects. Choose another folder.")
    marker = home / MARKER
    if (home / DATABASE).exists() and not marker.exists():
        raise SystemExit(
            f"{home} already has Fontcel projects that this demo did not make. "
            "Choose another folder."
        )
    home.mkdir(parents=True, exist_ok=True)
    marker.write_text("Made by scripts/panel_demo.py. Safe to delete.\n")
    return home


def start_server(home: Path, port: int) -> subprocess.Popen[bytes]:
    with socket.socket() as probe:
        if probe.connect_ex(("127.0.0.1", port)) == 0:
            raise SystemExit(f"Port {port} is in use. Choose another with --port.")
    return subprocess.Popen(
        [str(FONTCEL), "browser", "--port", str(port)],
        env={**os.environ, "FONTCEL_HOME": str(home), "FONTCEL_PANEL": "1"},
        stdout=subprocess.DEVNULL,
    )


def wait_for(server: subprocess.Popen[bytes], address: str) -> None:
    for _ in range(200):
        if server.poll() is not None:
            raise SystemExit("Fontcel stopped while it was starting.")
        try:
            with urllib.request.urlopen(address, timeout=2):
                return
        except urllib.error.HTTPError as error:
            raise SystemExit(f"{address} answered {error.code}.") from None
        except OSError:
            time.sleep(0.05)
    raise SystemExit("Fontcel did not start in time.")


def stop(server: subprocess.Popen[bytes]) -> None:
    server.terminate()
    try:
        server.wait(timeout=5)
    except subprocess.TimeoutExpired:
        server.kill()
        server.wait()


def mix(light: float, heavy: float, weight: float) -> float:
    return light + (heavy - light) * weight


def letter(masters: dict[str, Any], char: str, weight: float) -> dict[str, Any]:
    """The brand letter between its two medium masters, as a Fontcel glyph."""
    light = masters[char]["masters"]["MediumHairline"]
    heavy = masters[char]["masters"]["MediumBlack"]
    side = round(mix(light["lsb"], heavy["lsb"], weight))
    contours = []
    for index, (thin, thick) in enumerate(
        zip(light["contours"], heavy["contours"], strict=True)
    ):
        points: list[dict[str, Any]] = []
        handles: list[tuple[int, int]] = []
        for (x0, y0, kind), (x1, y1, _) in zip(thin, thick, strict=True):
            x = round(mix(x0, x1, weight)) + side
            y = round(mix(y0, y1, weight) * HEIGHT)
            if kind == "off":
                handles.append((x, y))
                continue
            point: dict[str, Any] = {"id": f"c{index}p{len(points)}", "x": x, "y": y}
            if kind == "curve":
                points[-1]["outgoing"], point["incoming"] = handles
                handles = []
            points.append(point)
        role = "counter" if index else "outline"
        contours.append({"id": f"c{index}", "role": role, "points": points})
    width = round(mix(light["width"], heavy["width"], weight))
    return {"char": char, "advance": width + 2 * side, "contours": contours}


class Agent:
    """One scripted author with its own connection to the MCP endpoint."""

    def __init__(
        self, client: Client, author: str, project: str, masters: dict[str, Any]
    ) -> None:
        self.client = client
        self.author = author
        self.project = project
        self.masters = masters
        self.revision = 0
        self.ids: dict[str, str] = {}

    async def call(
        self, tool: str, label: str | None = None, fails: bool = False, **arguments: Any
    ) -> dict[str, Any]:
        print(f"  {self.author}: {label or tool.replace('_', ' ')}", flush=True)
        arguments["project_id"] = self.project
        if label:
            arguments |= {
                "label": label,
                "author": self.author,
                "expected_revision": self.revision,
            }
        reply = await self.client.call_tool(
            tool, arguments, meta={"openai/session": SESSION}
        )
        if reply.is_error != fails:
            raise SystemExit(f"{tool} gave an unexpected answer: {reply.content}")
        result = reply.structured_content or {}
        self.revision = result.get("revision", self.revision)
        return result

    async def block_in(self, char: str) -> None:
        width = letter(self.masters, char, REGULAR)["advance"]
        blocks = ROUGH[char].replace("W", str(width - 60)).split("; ")
        script = [f'g = font.glyph("{char}", advance={width}, clear=True)']
        for block in blocks:
            x, rest = block.split(", ", 1)
            script.append(f"g.rect(30 + {x}, {rest})")
        script.append('g.boolean("remove_overlap")')
        done = await self.call(
            "run_glyph_script", f"Block in {char}", script="\n".join(script)
        )
        self.ids[char] = done["changed_glyph_ids"][0]

    async def draw(self, char: str, label: str, weight: float = REGULAR) -> None:
        gid = self.ids.setdefault(char, char)
        glyph = {"id": gid, **letter(self.masters, char, weight)}
        operations = [{"op": "put_glyph", "glyph": glyph}]
        await self.call("apply_edit", label, operations=operations)


async def capitals(agent: Agent, pace: float) -> None:
    """Draws F, then looks, measures, tries something, and gets one edit refused."""
    await agent.block_in("F")
    await asyncio.sleep(pace)
    await agent.draw("F", "Draw F")
    await asyncio.sleep(pace)
    await agent.call("render_specimen", mode="review")
    await asyncio.sleep(pace)
    heavier = 'font.glyph("F").rect(40, 0, 150, 700)'
    await agent.call(
        "run_glyph_script", "Try a heavier F", script=heavier, dry_run=True
    )
    await asyncio.sleep(pace)
    # There is no E in this font, so Fontcel refuses this one.
    missing = 'font.glyph("F").copy_from("E")'
    await agent.call("run_glyph_script", "Start F from E", script=missing, fails=True)
    await asyncio.sleep(pace)
    await agent.draw("F", "Make F a little heavier", 0.62)
    await asyncio.sleep(pace)
    await agent.call("critique_family")
    await asyncio.sleep(pace)
    await agent.draw("F", "Match F to the other letters")


async def lowercase(agent: Agent, pace: float) -> None:
    """Draws o n t c e l a r m, with o, n and a as blocks first."""
    await asyncio.sleep(pace / 2)
    for char in "ontcelarm":
        if char in ROUGH:
            await agent.block_in(char)
            await asyncio.sleep(pace)
        await agent.draw(char, f"Draw {char}", LIGHTER.get(char, REGULAR))
        await asyncio.sleep(pace)


async def perform(address: str, pace: float) -> None:
    masters = json.loads(MASTERS.read_text(encoding="utf-8"))["glyphs"]
    async with Client(address) as first, Client(address) as second:
        made = await first.call_tool(
            "manage_project",
            {"action": "create", "name": "Demo Sans", "first_character": "F"},
            meta={"openai/session": SESSION},
        )
        project = (made.structured_content or {})["project_id"]
        one = Agent(first, "Caps agent", project, masters)
        two = Agent(second, "Lowercase agent", project, masters)
        await asyncio.gather(capitals(one, pace), lowercase(two, pace))
        one.revision = max(one.revision, two.revision)
        text = [{"op": "specimen", "text": "Fontcel normal moment"}]
        await one.call("apply_edit", "Set the proof", operations=text)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Draw a small font live, so that you can watch the Fontcel panel. "
        "The two agents are scripted. No model takes part."
    )
    parser.add_argument(
        "--home",
        type=Path,
        required=True,
        help="folder for the demo's own projects. ~/.fontcel is refused",
    )
    parser.add_argument("--port", type=int, default=9189)
    parser.add_argument("--pace", type=float, default=2.5, help="seconds between steps")
    parser.add_argument(
        "--keep-serving",
        action="store_true",
        help="leave the panel open after the last step, until Ctrl-C",
    )
    args = parser.parse_args()
    if not FONTCEL.is_file():
        raise SystemExit("First run uv sync --locked.")
    home = prepare_home(args.home)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    base = f"http://127.0.0.1:{args.port}"
    server = start_server(home, args.port)
    try:
        wait_for(server, f"{base}/panel")
        print(f"Open {base}/panel", flush=True)
        print(
            "Two scripted agents start in 6 seconds. No model takes part.", flush=True
        )
        time.sleep(6)
        asyncio.run(perform(f"{base}/mcp", args.pace))
        if args.keep_serving:
            print(f"Done. {base}/panel stays open until Ctrl-C.", flush=True)
            server.wait()
        else:
            print("Done. The panel closes in 10 seconds.", flush=True)
            time.sleep(10)
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        stop(server)


if __name__ == "__main__":
    main()
