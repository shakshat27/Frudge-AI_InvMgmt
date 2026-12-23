import os

import httpx
import pytest
from fastapi.testclient import TestClient

from frudge.api import create_app
from frudge.config import Settings
from frudge.store import Store
from frudge.vision import FakeVision


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """No settings from the machine, no .env, and no real HTTP: never a live Ollama."""
    for var in list(os.environ):
        if var.startswith(("FRUDGE_", "OLLAMA_")):
            monkeypatch.delenv(var)
    monkeypatch.chdir(tmp_path)

    def no_network(*_a, **_k):
        raise AssertionError("a test tried to use the network")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", no_network)


@pytest.fixture
def settings(tmp_path):
    return Settings(FRUDGE_DATA_DIR=tmp_path / "data", FRUDGE_PROVIDER="fake")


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
