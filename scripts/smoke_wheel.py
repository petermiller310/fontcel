"""Run with the wheel environment's python -I from outside the checkout."""

import asyncio
import json
import os
import subprocess
import sysconfig
from importlib.resources import files
from pathlib import Path
from tempfile import TemporaryDirectory

from mcp import StdioServerParameters
from mcp.client.client import Client
from mcp.client.stdio import stdio_client

from fontcel import __version__, panel, sample, semver_version, server, skills
from fontcel.font import font_bytes
from fontcel.validate import validate_bytes

for page in (server.HTML, panel.HTML):
    html = page.read_text(encoding="utf-8")
    assert html.lower().startswith("<!doctype html>"), page
    assert '<script type="module">' in html, page

for name in ("icon.png", "icon.svg", "THIRD_PARTY_NOTICES.txt"):
    assert files("fontcel").joinpath(name).read_bytes(), name

resources = {r["uri"] for entry in skills.entries() for r in entry["resources"]}
assert "skill://design-typeface/SKILL.md" in resources
assert "skill://design-typeface/references/drawing.md" in resources

family = sample.starter()
data = font_bytes(family, "woff2")
assert data.startswith(b"wOF2")
report = validate_bytes(data, family=family, run_external=False)
assert report["ok"], report
assert any(
    check["id"] == "ots_sanitize" and check["status"] == "pass"
    for check in report["checks"]
), report


async def check_host(home: Path) -> None:
    launcher = Path(sysconfig.get_path("scripts")) / (
        "fontcel.exe" if os.name == "nt" else "fontcel"
    )
    version = subprocess.check_output([launcher, "--version"], text=True).strip()
    assert version == f"fontcel {__version__}"
    # Keep setup independent of real host CLIs and user configuration.
    subprocess.run(
        [launcher, "setup", "claude-code"],
        env={**os.environ, "FONTCEL_HOME": str(home), "PATH": str(home)},
        check=True,
    )
    plugin = home / "hosts/fontcel-claude-plugin"
    assert (plugin / "skills/design-typeface/SKILL.md").is_file()
    manifest = json.loads((plugin / ".claude-plugin/plugin.json").read_text())
    assert manifest["version"] == semver_version()
    entry = json.loads((plugin / ".mcp.json").read_text())["mcpServers"]["fontcel"]
    assert entry == {"command": str(launcher), "args": ["stdio"]}
    params = StdioServerParameters(**entry, env={"FONTCEL_HOME": str(home)})
    async with Client(stdio_client(params)) as client:
        assert "apply_edit" in {tool.name for tool in (await client.list_tools()).tools}
        guide = await client.read_resource("skill://design-typeface/SKILL.md")
        assert guide.contents[0].mime_type == "text/markdown"


with TemporaryDirectory(prefix="fontcel smoke ") as folder:
    asyncio.run(check_host(Path(folder)))
