"""Verify frontend character-coverage repertoire presets stay synced with backend catalog."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

from fontcel import catalog

ROOT = Path(__file__).resolve().parents[1]


def _find_bun() -> str:
    if found := shutil.which("bun"):
        return found
    candidate = Path.home() / ".bun" / "bin" / "bun"
    if candidate.is_file() and os.access(candidate, os.X_OK):
        return str(candidate)
    raise AssertionError("Bun executable not found on PATH or in ~/.bun/bin/bun")


def test_web_repertoire_presets_match_python_catalog() -> None:
    script = """
import { CATALOG_PRESET_IDS, REPERTOIRE_PRESETS } from "./web/repertoire.ts";
const out = {};
for (const id of CATALOG_PRESET_IDS) {
  out[id] = REPERTOIRE_PRESETS[id].chars;
}
process.stdout.write(JSON.stringify(out));
"""
    raw = subprocess.check_output(
        [_find_bun(), "-e", script],
        cwd=ROOT,
        text=True,
    )
    web_presets: dict[str, str] = json.loads(raw)
    assert set(web_presets) == set(catalog.REPERTOIRE_PRESETS)
    for key, expected in catalog.REPERTOIRE_PRESETS.items():
        assert web_presets[key] == expected, f"Preset mismatch for {key!r}"
