"""Runs one glyph script in its own process. Reads a job on stdin, replies on stdout."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fontcel.errors import explain
from fontcel.model import schema_fingerprint
from fontcel.script_engine import interpret_to_json

_WORKER_FP = schema_fingerprint()

try:
    import resource
except ImportError:  # Windows has no resource limits.
    resource = None


def limit(seconds: float) -> None:
    if resource is None:
        return
    for name, value in (
        ("RLIMIT_CPU", int(seconds) + 5),
        ("RLIMIT_FSIZE", 0),
        ("RLIMIT_CORE", 0),
    ):
        try:
            kind = getattr(resource, name)
            _, hard = resource.getrlimit(kind)
            resource.setrlimit(kind, (value, hard))
        except (AttributeError, OSError, ValueError):
            continue


def main() -> None:
    raw = sys.stdin.buffer.read()
    head, sep, body = raw.partition(b"\n")
    job = json.loads(head)
    family_in = body.decode("utf-8") if sep else job["family"]
    sys.setrecursionlimit(8000)
    limit(job["seconds"])
    expected_fp = job.get("schema_fingerprint")
    if expected_fp is not None and expected_fp != _WORKER_FP:
        reply: dict[str, object] = {
            "error": (
                "SCHEMA_MISMATCH: The running Fontcel MCP server process is running a "
                f"different build ({expected_fp}) than the Fontcel files on disk ({_WORKER_FP}). "
                "Restart or reconnect the Fontcel MCP server so it loads the latest build."
            )
        }
        sys.stdout.buffer.write(
            json.dumps(reply, separators=(",", ":")).encode("utf-8")
        )
        sys.stdout.buffer.flush()
        return
    try:
        family_json, touched, printed = interpret_to_json(
            family_in, job["script"], job["seconds"]
        )
        reply = {
            "touched": touched,
            "printed": printed,
            "schema_fingerprint": _WORKER_FP,
        }
        sys.stdout.buffer.write(
            json.dumps(reply, separators=(",", ":")).encode("utf-8")
            + b"\n"
            + family_json.encode("utf-8")
        )
        sys.stdout.buffer.flush()
        return
    except ValueError as exc:
        reply = {"error": explain(exc) or "The script failed."}
    sys.stdout.buffer.write(json.dumps(reply, separators=(",", ":")).encode("utf-8"))
    sys.stdout.buffer.flush()


if __name__ == "__main__":
    main()
    os._exit(0)
