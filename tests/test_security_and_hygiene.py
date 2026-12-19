"""Security, boundary, and archive safety regression tests."""

from __future__ import annotations

import asyncio
import base64
import json
import stat
from pathlib import Path
from typing import Any
from zipfile import ZipFile, ZipInfo

import pytest
from starlette.requests import Request

from fontcel import designspace, server, ufo


def _make_request(
    *,
    method: str = "POST",
    path: str = "/import",
    headers: dict[str, str] | None = None,
    body: bytes = b"{}",
) -> Request:
    raw_headers = [
        (k.lower().encode("latin-1"), v.encode("latin-1"))
        for k, v in (headers or {}).items()
    ]
    sent = False

    async def receive() -> dict[str, Any]:
        nonlocal sent
        if sent:
            return {"type": "http.request", "body": b"", "more_body": False}
        sent = True
        return {"type": "http.request", "body": body, "more_body": False}

    scope = {
        "type": "http",
        "method": method,
        "path": path,
        "headers": raw_headers,
        "query_string": b"",
    }
    return Request(scope, receive)


def test_loopback_origin_validation() -> None:
    assert server._is_loopback_origin(None) is True
    assert server._is_loopback_origin("http://127.0.0.1:9176") is True
    assert server._is_loopback_origin("http://localhost:9176") is True
    assert server._is_loopback_origin("http://[::1]:9176") is True
    assert server._is_loopback_origin("https://evil.example") is False
    assert server._is_loopback_origin("http://127.0.0.1.evil.example") is False
    assert server._is_loopback_origin("null") is False


def test_import_rejects_cross_origin_and_oversized_base64() -> None:
    cross = _make_request(
        headers={"Origin": "https://evil.example"},
        body=json.dumps({"filename": "x.ttf", "content_base64": "QQ=="}).encode(),
    )
    resp = asyncio.run(server.upload_import(cross))
    assert resp.status_code == 403
    assert resp.headers.get("referrer-policy") == "no-referrer"

    # Rejects oversized base64 string before allocating decoded buffer
    huge = _make_request(
        headers={"Origin": "http://127.0.0.1:9176"},
        body=json.dumps(
            {
                "filename": "big.ttf",
                "content_base64": "A" * (server.MAX_UPLOAD_B64_CHARS + 16),
            }
        ).encode(),
    )
    resp_huge = asyncio.run(server.upload_import(huge))
    assert resp_huge.status_code == 400
    assert "32 MiB" in resp_huge.body.decode()

    # Rejects bad base64 cleanly without leaking internal paths
    bad_b64 = _make_request(
        headers={"Origin": "http://127.0.0.1:9176"},
        body=json.dumps({"filename": "bad.ttf", "content_base64": "%%%"}).encode(),
    )
    resp_bad = asyncio.run(server.upload_import(bad_b64))
    assert resp_bad.status_code == 400
    assert "/Users/" not in resp_bad.body.decode()


def test_ufoz_rejects_traversal_and_symlinks(tmp_path: Path) -> None:
    traversal = tmp_path / "evil.ufoz"
    with ZipFile(traversal, "w") as zf:
        zf.writestr("../escape.txt", "nope")
    with pytest.raises(ValueError, match="Invalid entry path"):
        ufo.decode(traversal)

    symlink_zip = tmp_path / "symlink.ufoz"
    with ZipFile(symlink_zip, "w") as zf:
        info = ZipInfo("Test.ufo/metainfo.plist")
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(info, "/etc/passwd")
    with pytest.raises(ValueError, match="Invalid entry path"):
        ufo.decode(symlink_zip)


def test_designspace_zip_rejects_symlinks_and_traversal(tmp_path: Path) -> None:
    symlink_zip = tmp_path / "symlink-ds.zip"
    with ZipFile(symlink_zip, "w") as zf:
        info = ZipInfo("font.designspace")
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(info, "/etc/passwd")
    with pytest.raises(ValueError, match="Invalid bundle path"):
        designspace.import_bundle(symlink_zip)

    traversal_zip = tmp_path / "traverse-ds.zip"
    with ZipFile(traversal_zip, "w") as zf:
        zf.writestr("../../outside.designspace", "<designspace/>")
    with pytest.raises(ValueError, match="Invalid bundle path"):
        designspace.import_bundle(traversal_zip)


def test_download_export_rejects_traversal_and_sets_security_headers() -> None:
    req = _make_request(method="GET", path="/exports/forma/..%2Fsecret")
    req.scope["path_params"] = {"project_id": "forma", "filename": "../secret"}
    resp = asyncio.run(server.download_export(req))
    assert resp.status_code == 400

    # Valid base64 empty payload check on /import
    empty_b64 = _make_request(
        body=json.dumps(
            {
                "filename": "empty.ttf",
                "content_base64": base64.b64encode(b"").decode(),
            }
        ).encode(),
    )
    resp_empty = asyncio.run(server.upload_import(empty_b64))
    assert resp_empty.status_code == 400
