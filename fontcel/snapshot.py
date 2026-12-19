"""Opt-in, bounded messages for the studio and panel over HTTP and postMessage."""

from __future__ import annotations

import base64
import gzip
import threading
from typing import Any

from pydantic_core import to_json

from .model import Family, uid

# Stay under 1 MiB even on transports that duplicate text and structured JSON.
_CHUNK = 360 * 1024
_BUDGET = 32 * 1024 * 1024
_pending: dict[str, bytes] = {}
_lock = threading.Lock()


class Packed(dict[str, Any]):
    """The app can consume this directly as structured content."""


def _part(data: bytes, key: str, offset: int) -> Packed:
    end = offset + _CHUNK
    return Packed(
        gzip_base64=base64.b64encode(data[offset:end]).decode("ascii"),
        continuation=f"{key}_{end}" if end < len(data) else None,
    )


def continuation(token: str) -> Packed:
    key, _, position = token.partition("_")
    with _lock:
        data = _pending.get(key)
    if data is None or not position.isdecimal() or int(position) >= len(data):
        raise ValueError("Snapshot expired. Refresh the project.")
    return _part(data, key, int(position))


def pack(result: dict[str, Any]) -> dict[str, Any]:
    raw = to_json(result)
    if len(raw) < 64 * 1024 and not isinstance(result.get("family"), Family):
        return result
    data = gzip.compress(raw, compresslevel=1, mtime=0)
    key = uid()
    if len(data) > _CHUNK:
        # Subsequent reads must see the same bytes even if an edit races the
        # transfer. Evict whole snapshots, never mix revisions. Allow one
        # exceptionally large transfer to exceed the budget on its own.
        with _lock:
            while _pending and sum(map(len, _pending.values())) + len(data) > _BUDGET:
                _pending.pop(next(iter(_pending)))
            _pending[key] = data
    return _part(data, key, 0)
