"""Measure a disposable stdio authoring session with two batches and six exports."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def run(checkout: Path, compact: bool) -> None:
    with tempfile.TemporaryDirectory(prefix="fontcel-agent-") as home:
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "fontcel.server", "stdio"],
            cwd=checkout,
            env={"FONTCEL_HOME": home},
        )
        async with stdio_client(params) as streams, ClientSession(*streams) as client:
            await client.initialize()

            async def call(tool: str, **args: Any) -> dict[str, Any]:
                start = time.perf_counter()
                result = await client.call_tool(tool, args)
                ms = (time.perf_counter() - start) * 1000
                text = "".join(b.text for b in result.content if b.type == "text")
                if result.is_error:
                    raise RuntimeError(f"{tool} failed. {text}")
                label = (
                    args["format"] if tool == "export_font" else args.get("mode", tool)
                )
                print(
                    json.dumps(
                        {
                            "label": label,
                            "ms": round(ms, 2),
                            "text_bytes": len(text.encode()),
                        }
                    )
                )
                return result.structured_content or {}

            project = await call(
                "manage_project",
                action="create",
                name="AgentBench",
                first_character="H",
            )
            pid = project["project_id"]
            await call("open_editor", project_id=pid)
            chars = "HOno" + "".join(chr(0x4E00 + i) for i in range(200))
            for rev in range(2):
                script = f"""for ch in {chars!r}:
    g = font.glyph(ch, advance={600 + rev * 5}, clear=True)
    g.ring(40, 0, 520, 700, stem_x=60, stem_y=60)
font.set_preview('HOno')"""
                receipt = await call(
                    "run_glyph_script",
                    project_id=pid,
                    expected_revision=rev,
                    label="Draw",
                    script=script,
                    include_critique=False,
                    **({"compact": True} if compact else {}),
                )
                assert receipt["revision"] == rev + 1
                assert receipt["touched_glyph_count"] == len(chars)
                if compact:
                    assert receipt["changed_glyph_count"] == len(chars)
                await call("render_specimen", project_id=pid, mode="review")
                await call("render_specimen", project_id=pid, mode="text", text="HOno")
                for fmt in ("otf", "ttf", "woff2"):
                    exported = await call("export_font", project_id=pid, format=fmt)
                    assert exported["validation"]["ok"]
            await call(
                "history_step", project_id=pid, expected_revision=2, direction="undo"
            )
            report = await call(
                "validate_font", project_id=pid, format="otf", run_external=False
            )
            assert report["ok"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--checkout", type=Path, default=Path(__file__).resolve().parents[1]
    )
    parser.add_argument("--compact", action="store_true")
    options = parser.parse_args()
    asyncio.run(run(options.checkout.resolve(), options.compact))
