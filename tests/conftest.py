from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    """Keep every test away from the real credentials/library."""
    monkeypatch.setenv("MUSICBRIDGE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("MUSICBRIDGE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("MUSICBRIDGE_DB", str(tmp_path / "data" / "library.db"))
    monkeypatch.delenv("MUSICBRIDGE_DEMO", raising=False)
    monkeypatch.delenv("LASTFM_API_KEY", raising=False)
    yield tmp_path


@pytest.fixture
def fixtures() -> Path:
    return FIXTURES


@pytest.fixture
def demo_env(monkeypatch):
    monkeypatch.setenv("MUSICBRIDGE_DEMO", "1")
    yield
