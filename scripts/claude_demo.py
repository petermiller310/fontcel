"""Point Claude Desktop's Fontcel connector at a throwaway studio, and back again."""

import argparse
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

from setup_host import VENV, write_json

CONFIG = (
    Path.home() / "Library/Application Support/Claude/claude_desktop_config.json"
    if sys.platform == "darwin"
    else Path(os.environ.get("APPDATA", "")) / "Claude/claude_desktop_config.json"
)
NAME = "fontcel"
SAVED = "claude-connector-before.json"
COPY = "claude-config-before.json"


def read(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def demo_entry(studio: Path) -> dict[str, Any]:
    return {
        "command": str(VENV),
        "args": ["stdio"],
        "env": {"FONTCEL_HOME": str(studio), "FONTCEL_PANEL": "1"},
    }


def demo_studio(entry: dict[str, Any] | None) -> Path | None:
    """The studio of a connector that this script made, or None for any other."""
    folder = ((entry or {}).get("env") or {}).get("FONTCEL_HOME")
    return Path(folder) if folder and entry == demo_entry(Path(folder)) else None


def save(config: Path, data: dict[str, Any]) -> None:
    """Replace the file in one step and keep who may read it."""
    target = config.resolve()
    mode = target.stat().st_mode & 0o777 if target.exists() else 0o600
    write_json(target, data)
    target.chmod(mode)


def switch_on(config: Path, home: Path, studio: Path) -> None:
    real = (Path.home() / ".fontcel").resolve()
    if studio == real or real in studio.parents or studio in real.parents:
        raise SystemExit(f"{studio} could hold real projects. Choose another folder.")
    data = read(config)
    servers = data.setdefault("mcpServers", {})
    current = servers.get(NAME)
    kept = (home / SAVED).exists()
    if kept != bool(demo_studio(current)):
        raise SystemExit(
            f"{home / SAVED} does not match the connector in {config}. Review both."
        )
    home.mkdir(parents=True, exist_ok=True)
    studio.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not kept:
        if config.exists():
            shutil.copy2(config, home / COPY)
        write_json(home / SAVED, {"connector": current})
    servers[NAME] = demo_entry(studio)
    save(config, data)
    print(f"The {NAME} connector now opens the demo studio in {studio}.")
    print("Quit Claude with Cmd-Q and open it again.")


def switch_off(config: Path, home: Path) -> None:
    if not (home / SAVED).exists():
        raise SystemExit(f"No saved connector in {home}. Nothing was changed.")
    before = read(home / SAVED)["connector"]
    data = read(config)
    servers = data.setdefault("mcpServers", {})
    current = servers.get(NAME)
    if current != before and not demo_studio(current):
        raise SystemExit(
            f"The {NAME} connector was changed by something else. Review {config}."
        )
    if before is None:
        servers.pop(NAME, None)
    else:
        servers[NAME] = before
    save(config, data)
    (home / SAVED).unlink()
    print(f"The {NAME} connector is back as it was.")
    print("Quit Claude with Cmd-Q and open it again.")


def show(config: Path) -> None:
    entry = read(config).get("mcpServers", {}).get(NAME)
    if studio := demo_studio(entry):
        print(f"On: Claude opens the demo studio in {studio}.")
    elif entry is None:
        print(f"Off: Claude has no {NAME} connector.")
    else:
        folder = (entry.get("env") or {}).get("FONTCEL_HOME", "~/.fontcel")
        print(f"Off: Claude opens the studio in {folder}.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description=f"{__doc__} Only the {NAME} entry is changed."
    )
    parser.add_argument("action", choices=["on", "off", "status"])
    parser.add_argument(
        "--home", type=Path, required=True, help="where the original connector is kept"
    )
    parser.add_argument(
        "--studio",
        type=Path,
        help="the throwaway studio, outside Documents, Desktop and Downloads, "
        "which macOS keeps from Claude (default: HOME/studio)",
    )
    parser.add_argument(
        "--config", type=Path, default=CONFIG, help="another file, for testing"
    )
    args = parser.parse_args()
    if not VENV.is_file():
        raise SystemExit("First run uv sync --locked.")
    config = args.config.expanduser()
    home = args.home.expanduser().resolve()
    if args.action == "on":
        studio = (args.studio or home / "studio").expanduser().resolve()
        switch_on(config, home, studio)
    elif args.action == "off":
        switch_off(config, home)
    else:
        show(config)
