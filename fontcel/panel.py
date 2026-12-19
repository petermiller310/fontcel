"""The side panel where the user watches agents draw.

ChatGPT offers it as a tab beside a thread. Claude opens it beside the chat when
the model calls live_panel. Both read the same page and the same two tools.

A demo for now, so it exists only when FONTCEL_PANEL=1.
"""

from __future__ import annotations

import os
import sqlite3
import time
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any

import anyio.to_thread
from mcp.server.apps import APP_MIME_TYPE, Apps, ResourceCsp
from mcp.server.context import CallNext, HandlerResult, ServerRequestContext
from mcp.server.mcpserver.resources import FunctionResource
from mcp.types import CallToolRequestParams, ToolAnnotations
from pydantic import Field

from . import live, snapshot, store
from .mcp_errors import for_agents
from .model import Id

URI = "ui://fontcel/panel.html"
HTML = Path(__file__).with_name("panel.html")
# Added to the server's instructions, which otherwise point at the editor.
INSTRUCTIONS = (
    " Here, call live_panel once instead of open_editor before you draw, also where "
    "the skill says open_editor. It opens beside the chat and follows your work by "
    "itself. Call open_editor only when the user wants to edit by hand, because it "
    "takes the panel's place."
)
NOT_BUILT = """<!doctype html>
<html lang="en">
<meta charset="utf-8">
<title>Fontcel</title>
<main aria-label="Fontcel live panel">
<p>The live panel is not built yet. Run bun run build, then open it again.</p>
</main>
</html>
"""


def enabled() -> bool:
    return os.environ.get("FONTCEL_PANEL") == "1"


def html() -> str:
    return HTML.read_text(encoding="utf-8") if HTML.exists() else NOT_BUILT


class PanelApps(Apps):
    """MCP Apps that also notes which conversation each tool call belongs to."""

    async def intercept_tool_call(
        self,
        params: CallToolRequestParams,
        ctx: ServerRequestContext[Any, Any],
        call_next: CallNext,
    ) -> HandlerResult:
        session = (ctx.meta or {}).get("openai/session")
        calls: list[str] = []
        token = live.conversation.set(live.fingerprint(session))
        reached = live.reached.set(calls)
        try:
            result = await call_next(ctx)
            if not calls and getattr(result, "is_error", False):
                await anyio.to_thread.run_sync(
                    live.refused, params.name, params.arguments or {}
                )
            return result
        finally:
            live.reached.reset(reached)
            live.conversation.reset(token)


def add_to(
    apps: Apps, studio_state: Callable[..., dict[str, Any]], read: ToolAnnotations
) -> None:
    """Register the panel page and the two tools that feed it."""
    apps.add_resource(
        FunctionResource(
            uri=URI,
            name="Fontcel live",
            description="Live view of the letters agents are drawing.",
            mime_type=APP_MIME_TYPE,
            fn=html,
            meta={
                "ui": {
                    "csp": ResourceCsp(
                        connect_domains=[], resource_domains=[]
                    ).model_dump(by_alias=True, exclude_none=True),
                    "prefersBorder": False,
                    # Claude's own field for opening beside the chat.
                    "preferredDisplayMode": "fullscreen",
                },
                "openai/ui": {
                    "availableDisplayModes": ["fullscreen"],
                    "preferredDisplayMode": "fullscreen",
                },
            },
        )
    )

    @apps.tool(
        resource_uri=URI,
        visibility=["model", "app"],
        title="Fontcel live",
        annotations=read,
        meta={"openai/ui": {"entrypoints": [{"type": "thread"}]}},
    )
    @for_agents
    def live_panel() -> dict[str, Any]:
        """Open the live panel beside the chat, where the user watches letters and activity as you work. Call it once, before drawing. It keeps itself up to date."""
        return {**live.focus(store.projects()), "view": "panel"}

    @apps.tool(resource_uri=URI, visibility=["app"], annotations=read)
    @for_agents
    def panel_state(
        pin: Id | None = None,
        known_project: Id | None = None,
        since_sequence: int | None = None,
        since_action: Annotated[int, Field(ge=0)] = 0,
        transport: Id | None = None,
    ) -> dict[str, Any]:
        """App-private feed for the live panel: the project to show, what agents are doing, and the glyphs that changed."""
        if transport and transport != "gzip":
            return snapshot.continuation(transport)
        projects = store.projects()
        focus = live.focus(projects, pin)
        try:
            actions, last = live.actions(since_action)
        except sqlite3.Error:
            actions, last = [], since_action
        pid = focus["project_id"]
        seen = since_sequence if pid == known_project else None
        result = {
            "focus": focus,
            "projects": projects,
            "actions": actions,
            "last_action": last,
            "now": time.time(),
            "snapshot": studio_state(pid, seen, only_changes=True) if pid else None,
        }
        return snapshot.pack(result) if transport else result
