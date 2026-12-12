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
DEFAULT_LAYOUT = {
    "grid": "2x6",
    "gap": 8,
    "background": "black",
    "sleep_delay_s": 30,
    "change_interval_s": 20,
    "change_count": 3,
    "sensitivity": "normal",
}
LAYOUT_KEYS = {"grid", "gap", "background"}
BEHAVIOUR_KEYS = {
    "sleep_delay_s",
    "change_interval_s",
    "change_count",
    "sensitivity",
}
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
    module.CODE_DIR = tmp_path / "codes"
    module.UPLOAD_DIR.mkdir()
    module.FINAL_DIR.mkdir()
    return module


@pytest.fixture
def client(app_module):
    return TestClient(app_module.app)


def _request_delete_code(client, app_module):
    response = client.post("/api/code/request", json={"action": "delete"})

    assert response.status_code == 200
    code_path = app_module.CODE_DIR / app_module.CODE_FILENAME
    return json.loads(code_path.read_text(encoding="utf-8"))["code"]


def test_read_layout_settings_defaults_when_file_is_absent(app_module):
    assert app_module.read_layout_settings() == DEFAULT_LAYOUT


def test_layout_settings_round_trip(app_module):
    settings = {
        "grid": "3x4",
        "gap": 12,
        "background": "white",
        "sleep_delay_s": 0,
        "change_interval_s": 600,
        "change_count": 64,
        "sensitivity": "wide_high",
    }

    app_module.write_layout_settings(settings)

    assert app_module.read_layout_settings() == settings


def test_read_legacy_layout_settings_fills_behaviour_defaults(app_module):
    legacy = {"grid": "3x4", "gap": 12, "background": "white"}
    (app_module.FINAL_DIR / LAYOUT_FILENAME).write_text(
        json.dumps(legacy), encoding="utf-8"
    )

    assert app_module.read_layout_settings() == {
        **legacy,
        "sleep_delay_s": 30,
        "change_interval_s": 20,
        "change_count": 3,
        "sensitivity": "normal",
    }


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


def test_write_layout_settings_is_atomic_and_writes_all_seven_keys(
    app_module, monkeypatch
):
    replacements = []
    replace = app_module.os.replace

    def record_replace(source, destination):
        assert Path(source).is_file()
        replacements.append((Path(source), Path(destination)))
        replace(source, destination)

    monkeypatch.setattr(app_module.os, "replace", record_replace)
    app_module.write_layout_settings({**DEFAULT_LAYOUT, "ignored": "value"})

    settings_path = app_module.FINAL_DIR / LAYOUT_FILENAME
    assert settings_path.is_file()
    assert set(json.loads(settings_path.read_text(encoding="utf-8"))) == {
        "grid",
        "gap",
        "background",
        "sleep_delay_s",
        "change_interval_s",
        "change_count",
        "sensitivity",
    }
    assert len(replacements) == 1
    temporary_path, replaced_path = replacements[0]
    assert temporary_path.parent == app_module.FINAL_DIR
    assert temporary_path.name.startswith(".frame-layout-")
    assert replaced_path == settings_path
    assert not temporary_path.exists()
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
        "sleep_delay_s": 30,
        "change_interval_s": 20,
        "change_count": 3,
        "sensitivity": "normal",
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
    assert assumed_body["layout"] == {
        key: DEFAULT_LAYOUT[key] for key in LAYOUT_KEYS
    }
    assert assumed_body["behaviour"] == {
        key: DEFAULT_LAYOUT[key] for key in BEHAVIOUR_KEYS
    }
    assert assumed_body["display"] == ASSUMED_DISPLAY
    assert assumed_body["options"]

    (app_module.FINAL_DIR / DISPLAY_FILENAME).write_text(
        '{"width":1280,"height":720}', encoding="utf-8"
    )
    mosaic_display = client.get("/api/settings").json()["display"]
    assert mosaic_display == {"width": 1280, "height": 720, "source": "mosaic"}


def test_settings_response_splits_layout_and_behaviour_keys(client):
    body = client.get("/api/settings").json()

    assert set(body["layout"]) == LAYOUT_KEYS
    assert set(body["behaviour"]) == BEHAVIOUR_KEYS


def test_put_settings_updates_layout_returned_by_get(client):
    response = client.put("/api/settings", json={"grid": "3x4"})

    assert response.status_code == 200
    assert response.json()["layout"]["grid"] == "3x4"
    assert client.get("/api/settings").json()["layout"]["grid"] == "3x4"


@pytest.mark.parametrize(
    "field,value",
    [
        pytest.param("sleep_delay_s", -1, id="sleep-delay-below-minimum"),
        pytest.param("sleep_delay_s", 3601, id="sleep-delay-above-maximum"),
        pytest.param("change_interval_s", 4, id="change-interval-below-minimum"),
        pytest.param("change_interval_s", 601, id="change-interval-above-maximum"),
        pytest.param("change_count", 0, id="change-count-below-minimum"),
        pytest.param("change_count", 65, id="change-count-above-maximum"),
        pytest.param("sensitivity", "turbo", id="invalid-sensitivity"),
    ],
)
def test_put_settings_rejects_invalid_behaviour_values(client, field, value):
    response = client.put("/api/settings", json={field: value})

    assert response.status_code == 400
    assert field in response.json()["detail"]


@pytest.mark.parametrize(
    "field,value",
    [
        pytest.param("sleep_delay_s", 0, id="sleep-delay-minimum"),
        pytest.param("sleep_delay_s", 3600, id="sleep-delay-maximum"),
        pytest.param("change_interval_s", 5, id="change-interval-minimum"),
        pytest.param("change_interval_s", 600, id="change-interval-maximum"),
        pytest.param("change_count", 1, id="change-count-minimum"),
        pytest.param("change_count", 64, id="change-count-maximum"),
        pytest.param("sensitivity", "off", id="sensitivity-off"),
        pytest.param("sensitivity", "normal", id="sensitivity-normal"),
        pytest.param("sensitivity", "wide", id="sensitivity-wide"),
        pytest.param("sensitivity", "wide_high", id="sensitivity-wide-high"),
    ],
)
def test_put_settings_accepts_behaviour_boundaries(client, field, value):
    response = client.put("/api/settings", json={field: value})

    assert response.status_code == 200
    assert response.json()["behaviour"][field] == value


def test_put_behaviour_settings_preserves_saved_layout(client, app_module):
    saved_layout = {"grid": "4x3", "gap": 12, "background": "white"}
    app_module.write_layout_settings(saved_layout)

    response = client.put(
        "/api/settings",
        json={
            "sleep_delay_s": 0,
            "change_interval_s": 600,
            "change_count": 64,
            "sensitivity": "wide_high",
        },
    )

    assert response.status_code == 200
    assert response.json()["layout"] == saved_layout
    saved = app_module.read_layout_settings()
    assert {key: saved[key] for key in LAYOUT_KEYS} == saved_layout


def test_invalid_put_settings_returns_400_without_changing_file(client, app_module):
    app_module.write_layout_settings(DEFAULT_LAYOUT)
    settings_path = app_module.FINAL_DIR / LAYOUT_FILENAME
    original_contents = settings_path.read_bytes()

    response = client.put("/api/settings", json={"grid": "99x1"})

    assert response.status_code == 400
    assert settings_path.read_bytes() == original_contents


def test_delete_missing_photo_returns_404(client, app_module):
    response = client.delete("/api/photos/missing.jpg")

    assert response.status_code == 404
    assert list(app_module.FINAL_DIR.iterdir()) == []
    assert not (app_module.CODE_DIR / app_module.CODE_FILENAME).exists()


def test_delete_layout_settings_dotfile_is_rejected(client, app_module):
    (app_module.FINAL_DIR / LAYOUT_FILENAME).write_text("{}", encoding="utf-8")
    photo_path = app_module.FINAL_DIR / "photo.jpg"
    photo_path.write_bytes(b"photo")
    code = _request_delete_code(client, app_module)

    response = client.delete(
        f"/api/photos/{LAYOUT_FILENAME}", headers={"X-Frame-Code": code}
    )

    assert response.status_code == 400
    assert (app_module.FINAL_DIR / LAYOUT_FILENAME).is_file()
    success = client.delete(
        "/api/photos/photo.jpg", headers={"X-Frame-Code": code}
    )
    assert success.status_code == 200
    assert not photo_path.exists()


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
    code = _request_delete_code(client, app_module)

    response = client.delete(
        "/api/photos/photo.jpg", headers={"X-Frame-Code": code}
    )

    assert response.status_code == 200
    assert response.json() == {"ok": True, "deleted": "photo.jpg"}
    assert not photo_path.exists()
    assert layout_path.is_file()
    assert display_path.is_file()


def test_delete_missing_photo_does_not_consume_code(client, app_module):
    photo_b_path = app_module.FINAL_DIR / "photo-b.jpg"
    photo_b_path.write_bytes(b"photo b")
    code = _request_delete_code(client, app_module)
    headers = {"X-Frame-Code": code}

    missing = client.delete("/api/photos/photo-a.jpg", headers=headers)
    success = client.delete("/api/photos/photo-b.jpg", headers=headers)

    # A missing photo returns 404 before checking the code, so this request
    # does not consume it.
    assert missing.status_code == 404
    assert success.status_code == 200
    assert not photo_b_path.exists()
