"""Settings and layout behaviour for PhotoApp."""

import importlib.util
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

PHOTOAPP = Path(__file__).resolve().parents[1] / "app.py"
MOSAIC = Path(__file__).resolve().parents[2] / "mosaic" / "mosaic.py"
LAYOUT_FILENAME = ".frame-layout.json"
DISPLAY_FILENAME = ".frame-display.json"
DEFAULT_LAYOUT = {"grid": "2x6", "gap": 8, "background": "black"}
ASSUMED_DISPLAY = {"width": 1920, "height": 1080, "source": "assumed"}


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# Loaded by path: the suite also imports mosaic/mosaic.py as top-level "mosaic",
# so "import mosaic.mosaic" only works when this file runs alone.
mosaic = _load("mosaic_parity", MOSAIC)


@pytest.fixture
def app_module(tmp_path):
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


def test_read_layout_settings_defaults_when_file_is_absent(app_module):
    assert app_module.read_layout_settings() == DEFAULT_LAYOUT


def test_layout_settings_round_trip(app_module):
    settings = {"grid": "3x4", "gap": 12, "background": "white"}

    app_module.write_layout_settings(settings)

    assert app_module.read_layout_settings() == settings


@pytest.mark.parametrize(
    "contents",
    [
        pytest.param("{broken json", id="corrupt-json"),
        pytest.param("[]", id="json-list"),
        pytest.param('{"grid":"99x1"}', id="invalid-grid"),
        pytest.param('{"gap":-1}', id="negative-gap"),
        pytest.param('{"gap":true}', id="boolean-gap"),
        pytest.param('{"background":"pink"}', id="invalid-background"),
        pytest.param('{"unknown":"value"}', id="unknown-key"),
    ],
)
def test_invalid_layout_settings_fall_back_to_defaults(app_module, contents):
    (app_module.FINAL_DIR / LAYOUT_FILENAME).write_text(contents, encoding="utf-8")

    assert app_module.read_layout_settings() == DEFAULT_LAYOUT


def test_write_layout_settings_is_atomic_and_writes_only_three_keys(app_module):
    app_module.write_layout_settings(
        {"grid": "3x4", "gap": 10, "background": "white", "ignored": "value"}
    )

    settings_path = app_module.FINAL_DIR / LAYOUT_FILENAME
    assert settings_path.is_file()
    assert set(json.loads(settings_path.read_text(encoding="utf-8"))) == {
        "grid",
        "gap",
        "background",
    }
    assert list(app_module.FINAL_DIR.iterdir()) == [settings_path]


def test_read_display_info_defaults_when_file_is_absent(app_module):
    assert app_module.read_display_info() == ASSUMED_DISPLAY


def test_read_display_info_returns_valid_mosaic_size(app_module):
    (app_module.FINAL_DIR / DISPLAY_FILENAME).write_text(
        json.dumps({"width": 2560, "height": 1440, "updated": "ignored"}),
        encoding="utf-8",
    )

    assert app_module.read_display_info() == {
        "width": 2560,
        "height": 1440,
        "source": "mosaic",
    }


@pytest.mark.parametrize(
    "contents",
    [
        pytest.param('{"width":0,"height":1080}', id="zero-width"),
        pytest.param('{"width":-1,"height":1080}', id="negative-width"),
        pytest.param('{"width":1920,"height":-1}', id="negative-height"),
        pytest.param('{"width":"1920","height":1080}', id="string-width"),
        pytest.param("[]", id="json-list"),
    ],
)
def test_invalid_display_info_uses_assumed_dimensions(app_module, contents):
    (app_module.FINAL_DIR / DISPLAY_FILENAME).write_text(contents, encoding="utf-8")

    assert app_module.read_display_info() == ASSUMED_DISPLAY


@pytest.mark.parametrize("rows,cols", [(2, 6), (3, 4), (4, 3), (1, 1)])
def test_tile_size_matches_mosaic_grid_for(rows, cols, app_module):
    expected_grid = mosaic.grid_for(rows, cols, 1920, 1080, 8)

    assert app_module.tile_size(1920, 1080, rows, cols, 8) == expected_grid[-2:]


def test_layout_options_meet_minimum_and_choose_one_best_fit(app_module):
    options = app_module.layout_options(1920, 1080, 8)

    assert options
    assert all(
        option["tile"]["width"] >= 40 and option["tile"]["height"] >= 40
        for option in options
    )
    best_fit = [option for option in options if option["best_fit"]]
    assert len(best_fit) == 1
    assert best_fit[0]["grid"] == "3x4"
    assert options == sorted(options, key=lambda option: (option["cells"], option["cols"]))


def test_layout_options_for_tiny_display_have_positive_tile_sizes(app_module):
    # This display still has candidates above the implementation's 40 px minimum.
    options = app_module.layout_options(200, 120, 8)

    assert options
    assert all(
        option["tile"]["width"] >= 1 and option["tile"]["height"] >= 1
        for option in options
    )


def test_validate_layout_payload_merges_partial_payload_with_saved_settings(app_module):
    saved = {"grid": "4x3", "gap": 12, "background": "white"}
    app_module.write_layout_settings(saved)

    assert app_module.validate_layout_payload({"grid": "3x4"}) == {
        "grid": "3x4",
        "gap": 12,
        "background": "white",
    }


@pytest.mark.parametrize(
    "payload,field",
    [
        pytest.param({"grid": "99x1"}, "grid", id="invalid-grid"),
        pytest.param({"gap": -1}, "gap", id="negative-gap"),
        pytest.param({"gap": "8"}, "gap", id="string-gap"),
        pytest.param({"background": "pink"}, "background", id="invalid-background"),
        pytest.param({"unknown": "value"}, "unknown", id="unknown-field"),
    ],
)
def test_validate_layout_payload_rejects_invalid_fields(app_module, payload, field):
    with pytest.raises(app_module.HTTPException) as excinfo:
        app_module.validate_layout_payload(payload)

    assert excinfo.value.status_code == 400
    assert field in excinfo.value.detail


def test_get_settings_returns_layout_display_and_options(client, app_module):
    assumed = client.get("/api/settings")
    assert assumed.status_code == 200
    assumed_body = assumed.json()
    assert assumed_body["layout"] == DEFAULT_LAYOUT
    assert assumed_body["display"] == ASSUMED_DISPLAY
    assert assumed_body["options"]

    (app_module.FINAL_DIR / DISPLAY_FILENAME).write_text(
        '{"width":1280,"height":720}', encoding="utf-8"
    )
    mosaic_display = client.get("/api/settings").json()["display"]
    assert mosaic_display == {"width": 1280, "height": 720, "source": "mosaic"}


def test_put_settings_updates_layout_returned_by_get(client):
    response = client.put("/api/settings", json={"grid": "3x4"})

    assert response.status_code == 200
    assert response.json()["layout"]["grid"] == "3x4"
    assert client.get("/api/settings").json()["layout"]["grid"] == "3x4"


def test_invalid_put_settings_returns_400_without_changing_file(client, app_module):
    app_module.write_layout_settings(DEFAULT_LAYOUT)
    settings_path = app_module.FINAL_DIR / LAYOUT_FILENAME
    original_contents = settings_path.read_bytes()

    response = client.put("/api/settings", json={"grid": "99x1"})

    assert response.status_code == 400
    assert settings_path.read_bytes() == original_contents


def test_delete_missing_photo_returns_404(client):
    assert client.delete("/api/photos/missing.jpg").status_code == 404


def test_delete_layout_settings_dotfile_is_rejected(client, app_module):
    (app_module.FINAL_DIR / LAYOUT_FILENAME).write_text("{}", encoding="utf-8")

    response = client.delete(f"/api/photos/{LAYOUT_FILENAME}")

    assert response.status_code == 400
    assert (app_module.FINAL_DIR / LAYOUT_FILENAME).is_file()


def test_delete_encoded_path_traversal_is_rejected(client):
    # A slash never reaches the path parameter, so the router answers 404 before
    # our own check runs. Either status is a rejection; what matters is no file
    # outside the directory is touched.
    assert client.delete("/api/photos/..%2Fescape.jpg").status_code in (400, 404)


def test_delete_real_photo_removes_only_photo_and_preserves_settings(client, app_module):
    layout_path = app_module.FINAL_DIR / LAYOUT_FILENAME
    display_path = app_module.FINAL_DIR / DISPLAY_FILENAME
    layout_path.write_text(json.dumps(DEFAULT_LAYOUT), encoding="utf-8")
    display_path.write_text('{"width":1920,"height":1080}', encoding="utf-8")
    photo_path = app_module.FINAL_DIR / "photo.jpg"
    photo_path.write_bytes(b"photo")

    response = client.delete("/api/photos/photo.jpg")

    assert response.status_code == 200
    assert response.json() == {"ok": True, "deleted": "photo.jpg"}
    assert not photo_path.exists()
    assert layout_path.is_file()
    assert display_path.is_file()
