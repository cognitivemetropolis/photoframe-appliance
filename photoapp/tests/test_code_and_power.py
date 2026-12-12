"""Code-protected delete and power endpoint behaviour."""

import importlib.util
import json
import re
import stat
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

PHOTOAPP = Path(__file__).resolve().parents[1] / "app.py"


@pytest.fixture
def app_module(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("photoapp_app", PHOTOAPP)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "UPLOAD_DIR", tmp_path / "staging")
    monkeypatch.setattr(module, "FINAL_DIR", tmp_path / "photos")
    monkeypatch.setattr(module, "CODE_DIR", tmp_path / "codes")
    module.UPLOAD_DIR.mkdir()
    module.FINAL_DIR.mkdir()
    return module


@pytest.fixture
def client(app_module):
    return TestClient(app_module.app)


@pytest.fixture
def safe_power_commands(app_module, monkeypatch):
    monkeypatch.setattr(
        app_module,
        "POWER_COMMANDS",
        {"shutdown": ["/bin/true"], "restart": ["/bin/true"]},
    )

    class ImmediateTimer:
        def __init__(self, interval, function, args=(), kwargs=None):
            self.function = function
            self.args = args
            self.kwargs = kwargs or {}

        def start(self):
            self.function(*self.args, **self.kwargs)

    monkeypatch.setattr(app_module.threading, "Timer", ImmediateTimer)


def request_code(client, app_module, action="delete"):
    response = client.post("/api/code/request", json={"action": action})
    assert response.status_code == 200
    code_path = app_module.CODE_DIR / app_module.CODE_FILENAME
    return json.loads(code_path.read_text(encoding="utf-8"))["code"]


def test_code_request_returns_shape_and_writes_display_file(client, app_module):
    response = client.post("/api/code/request", json={"action": "delete"})

    assert response.status_code == 200
    assert response.json() == {
        "requested": True,
        "display_seconds": app_module.CODE_DISPLAY_SECONDS,
        "ttl_seconds": app_module.CODE_TTL_SECONDS,
    }
    assert "code" not in response.json()

    code_path = app_module.CODE_DIR / app_module.CODE_FILENAME
    assert code_path.is_file()
    display = json.loads(code_path.read_text(encoding="utf-8"))
    assert set(display) == {"code", "action", "issued_at", "display_until", "expires_at"}
    assert re.fullmatch(r"[0-9]{4}", display["code"])
    assert display["action"] == "delete"
    assert isinstance(display["issued_at"], (int, float))
    assert display["display_until"] == display["issued_at"] + app_module.CODE_DISPLAY_SECONDS
    assert display["expires_at"] == display["issued_at"] + app_module.CODE_TTL_SECONDS


def test_code_directory_is_created_with_private_mode(client, app_module):
    client.post("/api/code/request", json={"action": "delete"})

    assert stat.S_IMODE(app_module.CODE_DIR.stat().st_mode) == 0o700


def test_generated_codes_are_four_digits_with_leading_zero(client, app_module, monkeypatch):
    values = iter((7, 42, 9001, 0, 123))
    monkeypatch.setattr(app_module.secrets, "randbelow", lambda upper: next(values))

    codes = [request_code(client, app_module) for _ in range(5)]

    assert all(re.fullmatch(r"[0-9]{4}", code) for code in codes)
    assert any(code.startswith("0") for code in codes)


def test_delete_requires_frame_code_header(client, app_module):
    photo = app_module.FINAL_DIR / "photo.jpg"
    photo.write_bytes(b"photo")
    request_code(client, app_module)

    response = client.delete("/api/photos/photo.jpg")

    assert response.status_code == 403
    assert photo.is_file()


def test_delete_rejects_wrong_code_without_removing_file(client, app_module):
    photo = app_module.FINAL_DIR / "photo.jpg"
    photo.write_bytes(b"photo")
    request_code(client, app_module)

    response = client.delete(
        "/api/photos/photo.jpg", headers={"X-Frame-Code": "wrong"}
    )

    assert response.status_code == 403
    assert photo.is_file()


def test_delete_with_right_code_succeeds_and_removes_file(client, app_module):
    photo = app_module.FINAL_DIR / "photo.jpg"
    photo.write_bytes(b"photo")
    code = request_code(client, app_module)

    response = client.delete(
        "/api/photos/photo.jpg", headers={"X-Frame-Code": code}
    )

    assert response.status_code == 200
    assert response.json() == {"ok": True, "deleted": "photo.jpg"}
    assert not photo.exists()


def test_code_cannot_be_used_twice(client, app_module):
    first_photo = app_module.FINAL_DIR / "first.jpg"
    second_photo = app_module.FINAL_DIR / "second.jpg"
    first_photo.write_bytes(b"first")
    second_photo.write_bytes(b"second")
    code = request_code(client, app_module)
    headers = {"X-Frame-Code": code}

    first = client.delete("/api/photos/first.jpg", headers=headers)
    second = client.delete("/api/photos/second.jpg", headers=headers)

    assert first.status_code == 200
    assert second.status_code == 403
    assert second_photo.is_file()


def test_five_wrong_attempts_discard_code(client, app_module):
    photo = app_module.FINAL_DIR / "photo.jpg"
    photo.write_bytes(b"photo")
    code = request_code(client, app_module)

    for _ in range(app_module.CODE_MAX_ATTEMPTS):
        response = client.delete(
            "/api/photos/photo.jpg", headers={"X-Frame-Code": "wrong"}
        )
        assert response.status_code == 403

    correct_attempt = client.delete(
        "/api/photos/photo.jpg", headers={"X-Frame-Code": code}
    )

    assert correct_attempt.status_code == 403
    assert photo.is_file()


def test_delete_code_is_refused_for_restart(client, app_module, safe_power_commands):
    code = request_code(client, app_module, action="delete")

    response = client.post("/api/power", json={"action": "restart", "code": code})

    assert response.status_code == 403


def test_power_endpoint_validates_and_schedules_action(
    client, app_module, safe_power_commands
):
    invalid = client.post("/api/power", json={"action": "hibernate", "code": "0000"})
    assert invalid.status_code == 400

    request_code(client, app_module, action="shutdown")
    wrong = client.post("/api/power", json={"action": "shutdown", "code": "wrong"})
    assert wrong.status_code == 403

    code = request_code(client, app_module, action="restart")
    correct = client.post("/api/power", json={"action": "restart", "code": code})

    assert correct.status_code == 200
    assert correct.json() == {"action": "restart", "scheduled": True}


def test_delete_still_rejects_dotfiles_and_traversal_with_valid_code(client, app_module):
    dotfile = app_module.FINAL_DIR / ".hidden.jpg"
    dotfile.write_bytes(b"hidden")
    code = request_code(client, app_module)
    headers = {"X-Frame-Code": code}

    dotfile_response = client.delete("/api/photos/.hidden.jpg", headers=headers)
    traversal_response = client.delete(
        "/api/photos/..%2Fescape.jpg", headers=headers
    )

    assert dotfile_response.status_code == 400
    assert traversal_response.status_code in (400, 404)
    assert dotfile.is_file()
