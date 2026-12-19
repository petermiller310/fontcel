"""Compatibility entry point for hosts configured from a checkout."""

import argparse
import os
import sys
from pathlib import Path

# Direct execution places scripts/ on sys.path, not its parent.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fontcel.setup_host import HOSTS, setup, write_json as write_json

ROOT = Path(__file__).resolve().parents[1]
VENV = ROOT / ".venv" / ("Scripts/fontcel.exe" if os.name == "nt" else "bin/fontcel")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("host", choices=HOSTS)
    args = parser.parse_args()
    if not VENV.is_file():
        raise SystemExit("First run uv sync --locked.")
    setup(args.host, ROOT / ".hosts", VENV)
