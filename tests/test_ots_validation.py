"""Regression tests for real OpenType Sanitizer (ots-sanitize) validation."""

from __future__ import annotations

import os
import subprocess
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from fontTools.ttLib import TTFont
from fontTools.ttLib.tables.DefaultTable import DefaultTable

from fontcel import designspace, opentype, sample, server, store, validate
from fontcel.font import font_bytes
from tests.test_variable_and_interchange import _two_axis_family


def _check_by_id(report: dict[str, Any], check_id: str) -> dict[str, Any]:
    for check in report["checks"]:
        if check["id"] == check_id:
            return check
    raise AssertionError(f"Missing check {check_id!r} in {report['checks']}")


def test_bundled_ots_is_discovered_and_runs_on_static_exports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Even with an empty PATH, Fontcel discovers the bundled opentype-sanitizer binary.
    monkeypatch.delenv("FONTCEL_OTS_SANITIZE", raising=False)
    monkeypatch.setenv("PATH", str(tmp_path))
    ots_bin = opentype.find_ots_sanitize()
    assert ots_bin is not None
    assert Path(ots_bin).is_file()
    assert os.access(ots_bin, os.X_OK)
    assert opentype.available_external_tools()["ots-sanitize"] == ots_bin

    fam = sample.starter()
    for fmt in ("otf", "ttf", "woff", "woff2"):
        raw = font_bytes(fam, fmt)
        rep = validate.validate_bytes(raw, family=fam, run_external=True)
        assert rep["ok"], f"{fmt} failed QA: {rep}"
        ots_check = _check_by_id(rep, "ots_sanitize")
        assert ots_check["status"] == "pass"
        assert rep["external_tools"]["ots-sanitize"]["status"] == "pass"
        assert rep["external_tools"]["ots-sanitize"]["tool"] == ots_bin


def test_real_ots_passes_on_variable_exports() -> None:
    vf_fam = _two_axis_family()
    for label, outline, flavor in (
        ("variable_ttf", "ttf", None),
        ("variable_otf", "cff2", None),
        ("variable_woff2", "ttf", "woff2"),
    ):
        raw = designspace.compile_variable(
            vf_fam, outline_format=outline, web_flavor=flavor
        )
        rep = validate.validate_bytes(raw, family=vf_fam, run_external=False)
        assert rep["ok"], f"{label} failed QA: {rep}"
        ots_check = _check_by_id(rep, "ots_sanitize")
        assert ots_check["status"] == "pass", f"{label}: {ots_check}"


def test_real_ots_rejects_malformed_binary_tables_and_raw_container_corruption() -> (
    None
):
    fam = sample.starter()
    raw_ttf = font_bytes(fam, "ttf")

    # 1) Corrupted legacy `kern` subtable: fontTools loads & re-serializes it lazily,
    #    but real ots-sanitize rejects the malformed binary payload.
    with TTFont(BytesIO(raw_ttf)) as tt:
        bad_kern = DefaultTable("kern")
        bad_kern.data = b"\x00\x00\x00\x01\xff\xff"
        tt["kern"] = bad_kern
        buf = BytesIO()
        tt.save(buf)
        corrupted_kern = buf.getvalue()

    rep_kern = validate.validate_bytes(corrupted_kern, family=fam, run_external=True)
    assert not rep_kern["ok"]
    ots_check = _check_by_id(rep_kern, "ots_sanitize")
    assert ots_check["status"] == "fail"
    assert "kern" in ots_check["message"].lower()
    assert rep_kern["external_tools"]["ots-sanitize"]["status"] == "fail"
    # OTS failure must not be double-counted across checks and external_tools.
    assert rep_kern["summary"]["fail"] == sum(
        1 for c in rep_kern["checks"] if c["status"] == "fail"
    )

    # 2) Corrupted `head.magicNumber` in raw input bytes: fontTools' TTFont.save()
    #    repairs magicNumber when re-serializing, so this proves OTS validates the
    #    exact input container bytes rather than a cleaned copy.
    with TTFont(BytesIO(raw_ttf)) as tt:
        head: Any = tt["head"]
        head.magicNumber = 0xDEADBEEF
        buf = BytesIO()
        tt.save(buf)
        corrupted_magic = buf.getvalue()

    rep_magic = validate.validate_bytes(corrupted_magic, family=fam, run_external=False)
    assert not rep_magic["ok"]
    ots_magic = _check_by_id(rep_magic, "ots_sanitize")
    assert ots_magic["status"] == "fail"
    assert "magicnumber" in ots_magic["message"].lower()


def test_export_font_runs_ots_and_blocks_rejected_binaries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store.init()
    exported = server.export_font("forma", format="woff2")
    assert exported["validation"]["ok"] is True
    assert Path(exported["path"]).is_file()

    # Variable project via store.insert also passes real OTS on export_font.
    vf_fam = _two_axis_family()
    with store.database(True) as db:
        vf_pid = store.insert(db, store.uid(), vf_fam)
    exported_vf = server.export_font(vf_pid, format="variable_ttf")
    assert exported_vf["validation"]["ok"] is True
    assert Path(exported_vf["path"]).is_file()

    # If OTS rejects an exported binary, export_font must refuse to ship it
    # and clean up any written artifact.
    monkeypatch.setattr(
        validate,
        "_run_external_ots",
        lambda *_args, **_kwargs: {
            "status": "fail",
            "tool": "fake-ots",
            "message": "ots-sanitize rejected the binary: ERROR: synthetic failure",
        },
    )
    with pytest.raises(ValueError, match="ots_sanitize: ots-sanitize rejected"):
        server.export_font("forma", format="ttf")
    with pytest.raises(ValueError, match="ots_sanitize: ots-sanitize rejected"):
        server.export_font(vf_pid, format="variable_woff2")
    # Rejected variable_woff2 file should not be left behind in exports.
    export_dir = Path(exported_vf["path"]).parent
    assert not list(export_dir.glob("*.woff2"))


def test_ots_unavailable_warning_and_error_fallbacks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fam = sample.starter()
    raw = font_bytes(fam, "otf")

    # 1) Unavailable binary degrades honestly to warn + external unavailable.
    monkeypatch.setattr(validate, "find_ots_sanitize", lambda: None)
    monkeypatch.setattr(opentype, "find_ots_sanitize", lambda: None)
    rep_missing = validate.validate_bytes(raw, family=fam, run_external=True)
    assert rep_missing["ok"] is True
    ots_missing = _check_by_id(rep_missing, "ots_sanitize")
    assert ots_missing["status"] == "warn"
    assert "opentype-sanitizer" in ots_missing["message"]
    assert rep_missing["external_tools"]["ots-sanitize"]["status"] == "unavailable"

    # 2) OTS emitting WARNING lines with exit 0 surfaces as warn (not silent pass).
    warn_bin = tmp_path / "ots-warn"
    warn_bin.write_text(
        "#!/bin/sh\necho 'WARNING: OS/2: bad weight class' >&2\necho 'File sanitized successfully!'\nexit 0\n",
        encoding="utf-8",
    )
    os.chmod(warn_bin, 0o755)
    monkeypatch.setattr(validate, "find_ots_sanitize", lambda: str(warn_bin))
    rep_warn = validate.validate_bytes(raw, family=fam, run_external=False)
    assert rep_warn["ok"] is True
    ots_warn = _check_by_id(rep_warn, "ots_sanitize")
    assert ots_warn["status"] == "warn"
    assert "bad weight class" in ots_warn["message"]

    # 3) Subprocess timeout is caught cleanly and fails QA with a clear message.
    def _raise_timeout(*_args: Any, **_kwargs: Any) -> Any:
        raise subprocess.TimeoutExpired(cmd=["ots-sanitize"], timeout=30)

    monkeypatch.setattr(validate.subprocess, "run", _raise_timeout)
    rep_timeout = validate.validate_bytes(raw, family=fam, run_external=False)
    assert rep_timeout["ok"] is False
    ots_timeout = _check_by_id(rep_timeout, "ots_sanitize")
    assert ots_timeout["status"] == "fail"
    assert "execution failed" in ots_timeout["message"]
