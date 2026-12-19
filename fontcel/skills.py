"""Serves the bundled skills through the official MCP Skills extension (SEP-2640).

Hosts without the extension can still read the same files as plain resources.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from mcp.server.context import ServerRequestContext
from mcp.server.extension import Extension, MethodBinding, ResourceBinding
from mcp.server.mcpserver.resources import TextResource
from mcp.shared.exceptions import MCPError
from mcp.types import INVALID_PARAMS, PaginatedRequestParams, RequestParams

ROOT = Path(__file__).with_name("skills")
FRESH = {"resultType": "complete", "ttlMs": 300_000, "cacheScope": "public"}


class GetSkillParams(RequestParams):
    uri: str


def frontmatter(text: str) -> dict[str, str]:
    """Read the flat `key: value` header that the bundled skills use."""
    head = text.split("---\n", 2)[1]
    pairs = (line.split(": ", 1) for line in head.splitlines() if line.strip())
    return {key.strip(): value.strip() for key, value in pairs}


def _files(folder: Path) -> list[Path]:
    main = folder / "SKILL.md"
    return [main, *sorted(p for p in folder.rglob("*.md") if p != main)]


def _uri(path: Path) -> str:
    return f"skill://{path.relative_to(ROOT).as_posix()}"


def entries() -> list[dict[str, Any]]:
    found = []
    for folder in sorted(p.parent for p in ROOT.glob("*/SKILL.md")):
        resources = []
        for path in _files(folder):
            data = path.read_text(encoding="utf-8").encode("utf-8")
            digest = f"sha256:{hashlib.sha256(data).hexdigest()}"
            resources.append({"uri": _uri(path), "digest": digest, "size": len(data)})
        main = folder / "SKILL.md"
        found.append(
            {
                "uri": _uri(main),
                "frontmatter": frontmatter(main.read_text(encoding="utf-8")),
                "resources": resources,
            }
        )
    return found


def body(name: str) -> str:
    """The whole skill as one text, for hosts that only offer prompts."""
    parts = [p.read_text(encoding="utf-8") for p in _files(ROOT / name)]
    return "\n\n".join([parts[0].split("---\n", 2)[2].strip(), *parts[1:]])


def page(name: str, topic: str) -> str:
    """One part of a skill, for models whose app does not load skills."""
    if topic == "workflow":
        text = (ROOT / name / "SKILL.md").read_text(encoding="utf-8")
        return text.split("---\n", 2)[2].strip()
    return (ROOT / name / "references" / f"{topic}.md").read_text(encoding="utf-8")


async def _list(
    ctx: ServerRequestContext[Any, Any], params: PaginatedRequestParams
) -> dict[str, Any]:
    return {**FRESH, "skills": entries()}


async def _get(
    ctx: ServerRequestContext[Any, Any], params: GetSkillParams
) -> dict[str, Any]:
    for entry in entries():
        if entry["uri"] == params.uri:
            return {**FRESH, "skill": entry}
    raise MCPError(
        INVALID_PARAMS,
        f"Unknown skill {params.uri!r}. Call skills/list for the available skills.",
    )


class Skills(Extension):
    identifier = "io.modelcontextprotocol/skills"

    def resources(self) -> Sequence[ResourceBinding]:
        return [
            ResourceBinding(
                resource=TextResource(
                    uri=_uri(path),
                    name=path.relative_to(ROOT).as_posix(),
                    mime_type="text/markdown",
                    text=path.read_text(encoding="utf-8"),
                )
            )
            for folder in sorted(p.parent for p in ROOT.glob("*/SKILL.md"))
            for path in _files(folder)
        ]

    def methods(self) -> Sequence[MethodBinding]:
        return [
            MethodBinding("skills/list", PaginatedRequestParams, _list),
            MethodBinding("skills/get", GetSkillParams, _get),
        ]
