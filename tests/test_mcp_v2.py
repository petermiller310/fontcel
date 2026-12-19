from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client
from mcp.types import TextResourceContents

from fontcel import semver_version

EXPECTED_TOOLS = {
    "open_editor",
    "studio_state",
    "manage_project",
    "read_font",
    "read_guide",
    "run_glyph_script",
    "apply_edit",
    "history_step",
    "import_specimen_sheet",
    "critique_family",
    "render_critique",
    "render_specimen",
    "validate_font",
    "compare_revisions",
    "export_font",
}


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.mark.anyio
async def test_mcp_v2_stdio_surface_and_tools(tmp_path: Path) -> None:
    env = {**os.environ, "FONTCEL_HOME": str(tmp_path)}
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "fontcel.server", "stdio"],
        env=env,
    )
    async with (
        stdio_client(params) as (read, write),
        ClientSession(read, write) as session,
    ):
        init = await session.initialize()
        assert init.server_info.name == "Fontcel"
        assert init.server_info.version == semver_version() == "0.1.0-beta.1"
        icons = init.server_info.icons or []
        assert [icon.mime_type for icon in icons] == ["image/png", "image/svg+xml"]

        tools_res = await session.list_tools()
        by_name = {t.name: t for t in tools_res.tools}
        assert set(by_name) == EXPECTED_TOOLS
        assert by_name["open_editor"].meta == {
            "ui": {
                "resourceUri": "ui://fontcel/studio.html",
                "visibility": ["model", "app"],
            }
        }
        assert by_name["studio_state"].meta == {
            "ui": {
                "resourceUri": "ui://fontcel/studio.html",
                "visibility": ["app"],
            }
        }
        export_ann = by_name["export_font"].annotations
        assert export_ann is not None
        assert export_ann.read_only_hint is False
        assert export_ann.destructive_hint is False
        assert export_ann.idempotent_hint is True
        assert export_ann.open_world_hint is False
        assert export_ann.model_dump(by_alias=True)["destructiveHint"] is False

        prompts_res = await session.list_prompts()
        assert [p.name for p in prompts_res.prompts] == ["design_typeface"]
        prompt = await session.get_prompt(
            "design_typeface", {"brief": "editorial grotesque"}
        )
        assert "editorial grotesque" in str(prompt.messages[0].content)

        resources_res = await session.list_resources()
        kinds = {str(r.uri): r.mime_type for r in resources_res.resources}
        assert kinds.pop("ui://fontcel/studio.html") == "text/html;profile=mcp-app"
        assert "skill://design-typeface/SKILL.md" in kinds
        assert set(kinds.values()) == {"text/markdown"}
        html = await session.read_resource("ui://fontcel/studio.html")
        first_content = html.contents[0]
        assert isinstance(first_content, TextResourceContents)
        assert "<!doctype html>" in first_content.text.lower()

        opened = await session.call_tool("open_editor", {"project_id": "forma"})
        assert not opened.is_error
        assert opened.structured_content is not None
        assert opened.structured_content["project_id"] == "forma"

        crit = await session.call_tool(
            "render_critique", {"project_id": "forma", "glyph_ids": ["a", "o"]}
        )
        assert not crit.is_error
        assert any(item.type == "image" for item in crit.content)


@pytest.mark.anyio
async def test_mcp_v2_streamable_http_and_browser_route(tmp_path: Path) -> None:
    port = _free_port()
    env = {**os.environ, "FONTCEL_HOME": str(tmp_path)}
    proc = subprocess.Popen(
        [sys.executable, "-m", "fontcel.server", "browser", "--port", str(port)],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(base, timeout=0.5) as resp:
                    assert resp.status == 200
                    assert "<!doctype html>" in resp.read().decode("utf-8").lower()
                    break
            except (urllib.error.URLError, OSError):
                time.sleep(0.05)
        else:
            raise AssertionError("Fontcel HTTP server did not start in time.")

        async with (
            streamable_http_client(f"{base}/mcp") as (read, write),
            ClientSession(read, write) as session,
        ):
            await session.initialize()
            tools_res = await session.list_tools()
            assert {t.name for t in tools_res.tools} == EXPECTED_TOOLS
            state = await session.call_tool("studio_state", {"project_id": "forma"})
            assert not state.is_error
            assert state.structured_content is not None
            assert state.structured_content["project_id"] == "forma"
    finally:
        proc.terminate()
        proc.wait(timeout=5)
