"""Fontcel local-first typeface studio."""

from __future__ import annotations

import re
from importlib.metadata import PackageNotFoundError, version

try:
    __version__: str = version("fontcel")
except PackageNotFoundError:
    __version__ = "0.1.0b1"


def semver_version(pep440: str = __version__) -> str:
    """Convert a PEP 440 prerelease string (e.g. 0.1.0b1) to SemVer (0.1.0-beta.1)."""
    match = re.fullmatch(r"(\d+\.\d+\.\d+)(a|b|rc)(\d+)", pep440)
    if not match:
        return pep440
    core, kind, num = match.groups()
    tag = {"a": "alpha", "b": "beta", "rc": "rc"}[kind]
    return f"{core}-{tag}.{num}"
