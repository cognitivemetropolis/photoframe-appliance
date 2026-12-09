"""PhotoApp behaviour, exercised through the real HTTP surface."""

import importlib.util
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

PHOTOAPP = Path(__file__).resolve().parents[1] / "app.py"


@pytest.fixture
def app_module(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("photoapp_app", PHOTOAPP)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.UPLOAD_DIR = tmp_path / "staging"
    module.FINAL_DIR = tmp_path / "photos"
    module.UPLOAD_DIR.mkdir()
    module.FINAL_DIR.mkdir()
    return module


@pytest.fixture
def client(app_module):
    return TestClient(app_module.app)


def test_root_page_uses_no_store_cache_control(client):
    response = client.get("/")
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"


def test_index_html_uses_no_store_cache_control(client):
    response = client.get("/index.html")
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"


@pytest.mark.parametrize("path", ["/static/app.js", "/static/style.css"])
def test_static_assets_require_cache_revalidation(client, path):
    response = client.get(path)
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-cache, must-revalidate"
