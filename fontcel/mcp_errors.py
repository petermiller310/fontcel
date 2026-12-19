from __future__ import annotations

import functools
from collections.abc import Callable
from typing import Any

from mcp.server.mcpserver.exceptions import ToolError

from .errors import explain


def for_agents[CallableT: Callable[..., Any]](fn: CallableT) -> CallableT:
    """Report expected failures as tool errors the model can read and act on.

    MCP SDK 2 replaces the text of every other exception with a generic line, so
    an unexpected crash still keeps its details on the server.
    """

    @functools.wraps(fn)
    def wrapped(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except Exception as exc:
            if (text := explain(exc)) is None:
                raise
            raise ToolError(text) from exc

    return wrapped  # ty: ignore[invalid-explicit-return]
