"""PhotoApp behaviour, exercised through the real HTTP surface."""

import importlib.util
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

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


def make_png(path, size=(64, 48), color=(30, 120, 200)):
    Image.new("RGB", size, color).save(path, "PNG")
    return path


def upload(client, path, name=None, content_type="image/png"):
    with open(path, "rb") as handle:
        return client.post(
            "/upload",
            files={"files": (name or path.name, handle, content_type)},
        )


def test_upload_stores_image_and_lists_it(client, app_module, tmp_path):
    image = make_png(tmp_path / "beach.png")
    response = upload(client, image)
    assert response.status_code == 200
    body = response.json()
    assert body["count"] == 1
    stored = app_module.FINAL_DIR / body["saved"][0]["saved_as"]
    assert stored.is_file()

    listing = client.get("/uploads").json()["uploads"]
    assert [item["filename"] for item in listing] == [stored.name]
    assert listing[0]["url"] == f"/files/{stored.name}"

    served = client.get(listing[0]["url"])
    assert served.status_code == 200


def test_upload_rejects_appledouble_names(client, app_module, tmp_path):
    image = make_png(tmp_path / "photo.png")
    response = upload(client, image, name="._photo.png")
    assert response.status_code == 400
    assert list(app_module.FINAL_DIR.iterdir()) == []


def test_upload_rejects_dotfiles(client, app_module, tmp_path):
    image = make_png(tmp_path / "photo.png")
    assert upload(client, image, name=".hidden.png").status_code == 400
    assert list(app_module.FINAL_DIR.iterdir()) == []


def test_upload_rejects_non_image(client, app_module, tmp_path):
    junk = tmp_path / "notes.png"
    junk.write_text("this is not an image")
    assert upload(client, junk).status_code == 400
    assert list(app_module.FINAL_DIR.iterdir()) == []


def test_gallery_ignores_non_image_files(client, app_module):
    (app_module.FINAL_DIR / "README.txt").write_text("not a photo")
    (app_module.FINAL_DIR / "._stray.jpg").write_bytes(b"junk")
    image = make_png(app_module.FINAL_DIR / "kept.png")
    assert image.is_file()
    listing = client.get("/uploads").json()["uploads"]
    assert [item["filename"] for item in listing] == ["kept.png"]


def _make_gallery_photos(directory, count):
    for index in range(count):
        photo = directory / f"photo-{index:03}.jpg"
        photo.write_bytes(b"photo")
        photo_stat_time = index + 1
        os.utime(photo, (photo_stat_time, photo_stat_time))


def test_gallery_first_page_has_40_items_and_full_total(client, app_module):
    _make_gallery_photos(app_module.FINAL_DIR, 85)

    response = client.get("/uploads?limit=40&offset=0")

    assert response.status_code == 200
    body = response.json()
    assert len(body["uploads"]) == 40
    assert body["total"] == 85
    assert body["offset"] == 0
    assert body["limit"] == 40


def test_gallery_second_page_has_distinct_items(client, app_module):
    _make_gallery_photos(app_module.FINAL_DIR, 85)

    first_page = client.get("/uploads?limit=40&offset=0").json()
    second_page = client.get("/uploads?limit=40&offset=40").json()
    first_names = {item["filename"] for item in first_page["uploads"]}
    second_names = {item["filename"] for item in second_page["uploads"]}

    assert len(second_page["uploads"]) == 40
    assert first_names.isdisjoint(second_names)
    assert len(first_names) + len(second_names) == 80
    assert first_page["total"] == second_page["total"] == 85
    assert second_page["offset"] == 40
    assert second_page["limit"] == 40


def test_gallery_offset_past_end_returns_empty_page(client, app_module):
    _make_gallery_photos(app_module.FINAL_DIR, 5)

    response = client.get("/uploads?limit=40&offset=40")

    assert response.status_code == 200
    assert response.json() == {
        "uploads": [],
        "total": 5,
        "offset": 40,
        "limit": 40,
    }


def test_file_route_blocks_path_traversal(client, app_module):
    (app_module.FINAL_DIR.parent / "secret.txt").write_text("secret")
    for attack in ("..%2Fsecret.txt", "%2e%2e%2Fsecret.txt", "..%5Csecret.txt"):
        response = client.get(f"/files/{attack}")
        assert response.status_code in (400, 404), attack


def test_file_route_missing_file_is_404(client):
    assert client.get("/files/nope.jpg").status_code == 404


def test_file_route_rejects_dotfiles(client, app_module):
    settings = app_module.FINAL_DIR / ".frame-layout.json"
    settings.write_text("{}", encoding="utf-8")

    response = client.get("/files/.frame-layout.json")

    assert response.status_code == 400


def test_file_route_serves_dotted_photo_names(client, app_module):
    photo = app_module.FINAL_DIR / "IMG_0001.JPG"
    photo.write_bytes(b"photo")

    response = client.get("/files/IMG_0001.JPG")

    assert response.status_code == 200
    assert response.content == b"photo"


def test_final_dir_reads_photo_frame_dir(app_module, monkeypatch, tmp_path):
    target = tmp_path / "frame"
    monkeypatch.setenv("PHOTO_FRAME_DIR", str(target))
    assert app_module._resolve_final_dir(None) == target.resolve()


def test_final_dir_accepts_legacy_variable(app_module, monkeypatch, tmp_path):
    target = tmp_path / "legacy"
    monkeypatch.delenv("PHOTO_FRAME_DIR", raising=False)
    monkeypatch.setenv("PHOTO_DROP_FINAL_DIR", str(target))
    assert app_module._resolve_final_dir(None) == target.resolve()


def test_final_dir_prefers_photo_frame_dir(app_module, monkeypatch, tmp_path):
    primary = tmp_path / "primary"
    legacy = tmp_path / "legacy"
    monkeypatch.setenv("PHOTO_FRAME_DIR", str(primary))
    monkeypatch.setenv("PHOTO_DROP_FINAL_DIR", str(legacy))
    assert app_module._resolve_final_dir(None) == primary.resolve()


def _fake_converter(path, body):
    path.write_text("#!/bin/sh\nshift 2\n" + body)
    path.chmod(0o755)
    return path


def test_heic_conversion_takes_first_output_when_suffixed(app_module, tmp_path, monkeypatch):
    converter = _fake_converter(tmp_path / "heif-convert", 'cp "$1" "$2-1.jpg"\n')
    monkeypatch.setattr(app_module.shutil, "which", lambda name: str(converter))
    source = tmp_path / "burst.heic"
    source.write_bytes(b"fake heic")
    target_dir = tmp_path / "staging"
    target_dir.mkdir(exist_ok=True)
    destination = target_dir / "burst.jpg"

    app_module._convert_heif(source, destination, "burst.heic")

    assert destination.is_file()
    assert destination.read_bytes() == b"fake heic"
    assert list(target_dir.iterdir()) == [destination]


def test_heic_conversion_without_output_is_a_400(app_module, tmp_path, monkeypatch):
    converter = _fake_converter(tmp_path / "heif-convert", "exit 0\n")
    monkeypatch.setattr(app_module.shutil, "which", lambda name: str(converter))
    source = tmp_path / "broken.heic"
    source.write_bytes(b"x")
    target_dir = tmp_path / "staging"
    target_dir.mkdir(exist_ok=True)

    with pytest.raises(app_module.HTTPException) as excinfo:
        app_module._convert_heif(source, target_dir / "broken.jpg", "broken.heic")

    assert excinfo.value.status_code == 400
    assert list(target_dir.iterdir()) == []
