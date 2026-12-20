import pytest
from fastapi.testclient import TestClient

from frudge.api import create_app
from frudge.config import Settings
from frudge.store import Store
from frudge.vision import FakeVision


@pytest.fixture
def settings(tmp_path, monkeypatch):
    for var in ("FRUDGE_PROVIDER", "GOOGLE_API_KEY", "GEMINI_API_KEY", "FRUDGE_DATA_DIR"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.chdir(tmp_path)  # so a stray .env is never read
    return Settings(FRUDGE_DATA_DIR=tmp_path / "data")


@pytest.fixture
def store(settings):
    s = Store(settings.db_path)
    yield s
    s.close()


@pytest.fixture
def client(settings, store):
    app = create_app(settings, FakeVision(), store)
    with TestClient(app, base_url="http://127.0.0.1:8000") as c:
        yield c
