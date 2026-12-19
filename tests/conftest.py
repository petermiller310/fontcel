from pathlib import Path

import pytest

from fontcel import store


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("FONTCEL_HOME", str(tmp_path))
    store.init()
    return tmp_path
