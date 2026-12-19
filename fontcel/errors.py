from __future__ import annotations

import sqlite3

from pydantic import ValidationError


class NothingToDo(ValueError):
    """The edit is valid, and the drawing already meets it."""


def explain(exc: Exception) -> str | None:
    """Say what went wrong and what to do next, or None for a real crash."""
    if isinstance(exc, ValidationError):
        rows = []
        for item in exc.errors(include_url=False, include_input=False)[:4]:
            where = ".".join(str(part) for part in item["loc"])
            text = item["msg"].removeprefix("Value error, ")
            rows.append(f"{where}: {text}" if where else text)
        extra = exc.error_count() - len(rows)
        return "; ".join(rows) + (f"; and {extra} more" if extra > 0 else "")
    if isinstance(exc, ValueError):
        return str(exc)
    if isinstance(exc, sqlite3.OperationalError) and (
        "locked" in str(exc) or "busy" in str(exc)
    ):
        return (
            "BUSY: another Fontcel process is saving. Nothing was changed. "
            "Send the same call again."
        )
    if isinstance(exc, FileNotFoundError):
        return f"No file at {exc.filename}. Use an absolute path on this computer."
    if isinstance(exc, (IsADirectoryError, NotADirectoryError, PermissionError)):
        return f"Could not open {exc.filename}: {exc.strerror}."
    return None
