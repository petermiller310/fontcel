import json
import os
import shutil
import subprocess
import sys
import sysconfig
import tempfile
from pathlib import Path
from typing import Any

from . import semver_version

PACKAGE = Path(__file__).parent
SKILLS = PACKAGE / "skills"
HOSTS = ("claude", "chatgpt", "claude-code")


def write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as out:
        json.dump(data, out, indent=2)
        out.write("\n")
    os.replace(out.name, path)


def _copy_skills(dest: Path) -> None:
    # Refresh bundled files without deleting unrelated files in the plugin.
    shutil.copytree(SKILLS, dest, dirs_exist_ok=True)


def setup_claude(server: dict[str, Any]) -> None:
    if sys.platform == "darwin":
        path = (
            Path.home()
            / "Library/Application Support/Claude/claude_desktop_config.json"
        )
    elif os.name == "nt":
        path = Path(os.environ["APPDATA"]) / "Claude/claude_desktop_config.json"
    else:
        raise SystemExit("Claude Desktop setup supports macOS and Windows.")
    data = json.loads(path.read_text()) if path.exists() else {}
    servers = data.setdefault("mcpServers", {})
    if "fontcel" in servers and servers["fontcel"] != server:
        raise SystemExit(
            f"An existing fontcel connection points elsewhere. Review {path}."
        )
    servers["fontcel"] = server
    write_json(path, data)
    print("Fontcel configured. Fully quit and reopen Claude Desktop.")


def build_chatgpt_marketplace(catalog: Path, server: dict[str, Any]) -> Path:
    """Write a local Codex/ChatGPT plugin marketplace with bundled MCP server and skills."""
    plugin = catalog / "plugins/fontcel"
    write_json(
        plugin / ".codex-plugin/plugin.json",
        {
            "name": "fontcel",
            "version": semver_version(),
            "description": "Draw and refine typefaces on a shared local canvas.",
            "skills": "./skills/",
            "mcpServers": "./.mcp.json",
            "requires_local_executor": True,
            "interface": {
                "displayName": "Fontcel",
                "shortDescription": "Local typeface editor",
                "category": "Design",
                "composerIcon": "./assets/icon.svg",
                "logo": "./assets/icon.png",
                "brandColor": "#000000",
            },
        },
    )
    (plugin / "assets").mkdir(parents=True, exist_ok=True)
    for icon in ("icon.svg", "icon.png"):
        shutil.copyfile(PACKAGE / icon, plugin / "assets" / icon)
    _copy_skills(plugin / "skills")
    write_json(plugin / ".mcp.json", {"mcpServers": {"fontcel": server}})
    write_json(
        catalog / ".agents/plugins/marketplace.json",
        {
            "name": "fontcel-local",
            "interface": {"displayName": "Fontcel Local"},
            "plugins": [
                {
                    "name": "fontcel",
                    "source": {"source": "local", "path": "./plugins/fontcel"},
                    "policy": {
                        "installation": "AVAILABLE",
                        "authentication": "ON_INSTALL",
                    },
                    "category": "Design",
                }
            ],
        },
    )
    return plugin


def setup_chatgpt(server: dict[str, Any], hosts: Path) -> None:
    if not shutil.which("codex"):
        raise SystemExit("Install the Codex CLI, then run this command again.")
    catalog = hosts / "fontcel-local"
    build_chatgpt_marketplace(catalog, server)
    subprocess.run(["codex", "plugin", "marketplace", "add", str(catalog)], check=True)
    subprocess.run(["codex", "plugin", "add", "fontcel@fontcel-local"], check=True)
    print("Fontcel installed. Open a new local Work or Codex chat and select Fontcel.")


def build_claude_plugin(plugin_dir: Path, server: dict[str, Any]) -> Path:
    """Write a local Claude Code plugin directory bundling Fontcel's MCP server and skills."""
    write_json(
        plugin_dir / ".claude-plugin/plugin.json",
        {
            "name": "fontcel",
            "version": semver_version(),
            "description": "Draw and refine typefaces on a shared local canvas.",
            "author": {"name": "Fontcel"},
        },
    )
    _copy_skills(plugin_dir / "skills")
    write_json(plugin_dir / ".mcp.json", {"mcpServers": {"fontcel": server}})
    return plugin_dir


def setup_claude_code(server: dict[str, Any], hosts: Path) -> None:
    plugin_dir = hosts / "fontcel-claude-plugin"
    build_claude_plugin(plugin_dir, server)
    if shutil.which("claude"):
        subprocess.run(["claude", "plugin", "validate", str(plugin_dir)], check=True)
    print(
        f"Claude Code plugin built at {plugin_dir}. "
        f'Load it with: claude --plugin-dir "{plugin_dir}"'
    )


def setup(host: str, hosts: Path, executable: Path | None = None) -> None:
    # The environment's launcher stays usable even when the GUI has a different PATH.
    if executable is None:
        executable = Path(sysconfig.get_path("scripts")) / (
            "fontcel.exe" if os.name == "nt" else "fontcel"
        )
    if not executable.is_file():
        raise SystemExit(
            f"Fontcel launcher missing at {executable}. Check your installation."
        )
    server = {"command": str(executable), "args": ["stdio"]}
    if host == "claude":
        setup_claude(server)
    elif host == "chatgpt":
        setup_chatgpt(server, hosts)
    elif host == "claude-code":
        setup_claude_code(server, hosts)
    else:
        raise ValueError(f"Unknown host: {host}")
