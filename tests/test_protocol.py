"""Both protocol eras, and the official Skills extension."""

from __future__ import annotations

import hashlib
import importlib.metadata
import json
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest
from mcp import StdioServerParameters
from mcp.client.client import Client
from mcp.client.stdio import stdio_client
from mcp.shared.exceptions import MCPError
from mcp.types.version import LATEST_MODERN_VERSION

import fontcel
from fontcel import server, setup_host, skills


@pytest.mark.anyio
@pytest.mark.parametrize("mode", ["legacy", "auto"])
async def test_tools_and_error_text_over_stdio(mode: str, tmp_path: Path) -> None:
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "fontcel.server", "stdio"],
        env={**os.environ, "FONTCEL_HOME": str(tmp_path / "stdio")},
    )
    async with Client(stdio_client(params), mode=mode) as client:
        if mode == "auto":
            assert client.protocol_version == LATEST_MODERN_VERSION
            assert set(client.server_capabilities.extensions or {}) == {
                "io.modelcontextprotocol/ui",
                "io.modelcontextprotocol/skills",
            }
        else:
            # The older handshake has no extensions field, so the guide is a tool too.
            assert client.protocol_version == "2025-11-25"
        guide = await client.call_tool("read_guide", {"topic": "several-agents"})
        assert "STALE_REVISION" in str(guide.content)
        names = [t.name for t in (await client.list_tools()).tools]
        assert "apply_edit" in names
        bad = await client.call_tool(
            "history_step",
            {"project_id": "forma", "expected_revision": 7, "direction": "undo"},
        )
        assert bad.is_error
        assert "STALE_REVISION" in str(bad.content)
        page = await client.read_resource("skill://design-typeface/SKILL.md")
        assert page.contents[0].mime_type == "text/markdown"


def test_skill_entries_match_the_files_served() -> None:
    (entry,) = skills.entries()
    assert entry["uri"].split("/")[-2] == entry["frontmatter"]["name"]
    assert set(entry["frontmatter"]) == {"name", "description"}
    assert entry["resources"][0]["uri"] == entry["uri"]
    served: dict[str, Any] = {
        b.resource.uri: b.resource for b in skills.Skills().resources()
    }
    assert {r["uri"] for r in entry["resources"]} == set(served)
    for resource in entry["resources"]:
        data = served[resource["uri"]].text.encode("utf-8")
        assert resource["size"] == len(data)
        assert resource["digest"] == f"sha256:{hashlib.sha256(data).hexdigest()}"


@pytest.mark.anyio
async def test_skill_methods_return_what_the_extension_requires() -> None:
    ctx: Any = None
    listed = await skills._list(ctx, skills.PaginatedRequestParams())
    uri = listed["skills"][0]["uri"]
    got = await skills._get(ctx, skills.GetSkillParams(uri=uri))
    assert got["skill"] == listed["skills"][0]
    for reply in (listed, got):
        assert reply["resultType"] == "complete"
        assert {"ttlMs", "cacheScope"} <= reply.keys()
    with pytest.raises(MCPError) as caught:
        await skills._get(ctx, skills.GetSkillParams(uri="skill://nope/SKILL.md"))
    assert caught.value.error.code == -32602


def test_the_prompt_carries_the_whole_skill() -> None:
    text = server.design_typeface("a condensed sans")
    for part in ("a condensed sans", "Review loop", "Combining contours", "BUSY"):
        assert part in text


def test_host_plugins_bundle_skills_and_mcp_server(tmp_path: Path) -> None:
    mcp_entry = {"command": "/fake/fontcel", "args": ["stdio"]}

    codex_plugin = setup_host.build_chatgpt_marketplace(tmp_path / "codex", mcp_entry)
    codex_manifest = json.loads(
        (codex_plugin / ".codex-plugin/plugin.json").read_text()
    )
    assert codex_manifest["version"] == fontcel.semver_version()
    assert codex_manifest["skills"] == "./skills/"
    assert codex_manifest["mcpServers"] == "./.mcp.json"
    assert (codex_plugin / "skills/design-typeface/SKILL.md").is_file()
    assert (
        codex_plugin / "skills/design-typeface/references/several-agents.md"
    ).is_file()
    assert json.loads((codex_plugin / ".mcp.json").read_text()) == {
        "mcpServers": {"fontcel": mcp_entry}
    }

    claude_plugin = setup_host.build_claude_plugin(tmp_path / "claude", mcp_entry)
    claude_manifest = json.loads(
        (claude_plugin / ".claude-plugin/plugin.json").read_text()
    )
    assert claude_manifest["name"] == "fontcel"
    assert claude_manifest["version"] == fontcel.semver_version()
    assert (claude_plugin / "skills/design-typeface/SKILL.md").is_file()
    assert (claude_plugin / "skills/design-typeface/references/drawing.md").is_file()
    assert json.loads((claude_plugin / ".mcp.json").read_text()) == {
        "mcpServers": {"fontcel": mcp_entry}
    }


def test_ecosystem_versions_are_consistent() -> None:
    root = Path(__file__).resolve().parents[1]
    py_ver = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))[
        "project"
    ]["version"]
    pkg = json.loads((root / "package.json").read_text(encoding="utf-8"))
    pkg_ver = pkg["version"]
    bun_lock_raw = (root / "bun.lock").read_text(encoding="utf-8")
    # bun.lock is JSONC with trailing commas
    bun_lock = json.loads(re.sub(r",(\s*[}\]])", r"\1", bun_lock_raw))
    assert re.fullmatch(r"\d+\.\d+\.\d+(?:(?:a|b|rc)\d+)?", py_ver)
    assert fontcel.__version__ == py_ver
    assert importlib.metadata.version("fontcel") == py_ver
    assert pkg_ver == fontcel.semver_version(py_ver)
    release = f"v{py_ver}"
    url = (
        f"https://github.com/petermiller310/fontcel/releases/download/{release}/"
        f"fontcel-{py_ver}-py3-none-any.whl"
    )
    for page in (root / "README.md", root / f"docs/releases/{release}.md"):
        assert url in page.read_text(encoding="utf-8")
    assert bun_lock["workspaces"][""]["name"] == pkg["name"]
    assert not (root / "package-lock.json").exists()
    cli = subprocess.check_output(
        [sys.executable, "-m", "fontcel.server", "--version"], text=True
    ).strip()
    assert cli == f"fontcel {py_ver}"


def test_desktop_setup_preserves_other_servers_and_refuses_conflicts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    config = tmp_path / "Library/Application Support/Claude/claude_desktop_config.json"
    config.parent.mkdir(parents=True)
    other = {"command": "other"}
    config.write_text(json.dumps({"mcpServers": {"other": other}, "theme": "dark"}))
    entry = {"command": "/example/fontcel", "args": ["stdio"]}
    setup_host.setup_claude(entry)
    setup_host.setup_claude(entry)
    updated = config.read_bytes()
    assert json.loads(updated) == {
        "mcpServers": {"other": other, "fontcel": entry},
        "theme": "dark",
    }
    with pytest.raises(SystemExit, match="points elsewhere"):
        setup_host.setup_claude({"command": "/different/fontcel"})
    assert config.read_bytes() == updated


def test_installed_chatgpt_setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commands: list[list[str]] = []

    def capture(command: list[str], *, check: bool) -> None:
        assert check
        commands.append(command)

    monkeypatch.setattr(setup_host.shutil, "which", lambda _: "codex")
    monkeypatch.setattr(subprocess, "run", capture)
    launcher = Path(sys.executable)
    setup_host.setup("chatgpt", tmp_path, launcher)
    catalog = tmp_path / "fontcel-local"
    assert commands == [
        ["codex", "plugin", "marketplace", "add", str(catalog)],
        ["codex", "plugin", "add", "fontcel@fontcel-local"],
    ]
    plugin = catalog / "plugins/fontcel"
    assert json.loads((plugin / ".mcp.json").read_text())["mcpServers"]["fontcel"] == {
        "command": str(launcher),
        "args": ["stdio"],
    }
    keep = plugin / "skills/custom.md"
    keep.write_text("local changes")
    setup_host.setup("chatgpt", tmp_path, launcher)
    assert keep.read_text() == "local changes"
