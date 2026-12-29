"""PhotoApp behaviour, exercised through the real HTTP surface."""

import importlib.util
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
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


def upload(client, path, name=None, content_type="image/png", headers=None):
    with open(path, "rb") as handle:
        return client.post(
            "/upload",
            files={"files": (name or path.name, handle, content_type)},
            headers=headers,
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


def test_slow_image_processing_does_not_block_another_upload(
    app_module, tmp_path, monkeypatch
):
    slow_image = make_png(tmp_path / "source-slow.png")
    fast_image = make_png(tmp_path / "source-fast.png")
    processing_started = threading.Event()
    release_processing = threading.Event()

    def slow_optimizer(source, temporary_base, original_name):
        if original_name == "slow.png":
            processing_started.set()
            assert release_processing.wait(timeout=5)
        destination = temporary_base.with_suffix(".processed.png")
        destination.write_bytes(source.read_bytes())
        return destination, ".png"

    monkeypatch.setattr(app_module, "_optimize_image", slow_optimizer)
    monkeypatch.setattr(app_module, "_cli_upload_dir_set", True)
    monkeypatch.setattr(app_module, "_cli_final_dir_set", True)
    with TestClient(app_module.app) as shared_client:
        with ThreadPoolExecutor(max_workers=2) as workers:
            slow_request = workers.submit(
                upload,
                shared_client,
                slow_image,
                "slow.png",
                headers={"X-Upload-Id": "slow-upload"},
            )
            assert processing_started.wait(timeout=2)
            fast_request = workers.submit(
                upload,
                shared_client,
                fast_image,
                "fast.png",
                headers={"X-Upload-Id": "fast-upload"},
            )
            try:
                fast_response = fast_request.result(timeout=2)
            finally:
                release_processing.set()
            slow_response = slow_request.result(timeout=5)

    assert fast_response.status_code == 200
    assert slow_response.status_code == 200


def test_repeated_upload_id_returns_original_saved_entry(
    client, app_module, tmp_path
):
    image = make_png(tmp_path / "retry.png")

    first = upload(client, image, headers={"X-Upload-Id": "same-upload"})
    duplicate = upload(client, image, headers={"X-Upload-Id": "same-upload"})

    assert first.status_code == duplicate.status_code == 200
    assert duplicate.json()["duplicate"] is True
    assert duplicate.json()["saved"] == first.json()["saved"]
    assert len(list(app_module.FINAL_DIR.glob("*.png"))) == 1


def test_concurrent_same_name_publish_keeps_both_files(
    app_module, tmp_path, monkeypatch
):
    sources = [tmp_path / "first-source", tmp_path / "second-source"]
    sources[0].write_bytes(b"first image")
    sources[1].write_bytes(b"second image")
    ready = threading.Barrier(2)
    original_unique_path = app_module._unique_path

    def delayed_unique_path(directory, filename):
        candidate = original_unique_path(directory, filename)
        time.sleep(0.05)
        return candidate

    monkeypatch.setattr(app_module, "_unique_path", delayed_unique_path)

    def publish(source):
        ready.wait(timeout=2)
        return app_module._publish_file(source, "shared.jpg")

    with ThreadPoolExecutor(max_workers=2) as workers:
        published = list(workers.map(publish, sources))

    assert {path.name for path in published} == {"shared.jpg", "shared-1.jpg"}
    assert {path.read_bytes() for path in published} == {
        b"first image",
        b"second image",
    }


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


def test_gallery_skips_entry_that_vanishes_before_stat(
    client, app_module, monkeypatch
):
    make_png(app_module.FINAL_DIR / "vanishes.png")
    make_png(app_module.FINAL_DIR / "remains.png")
    vanished = app_module.FINAL_DIR / "vanishes.png"
    original_stat = Path.stat
    did_vanish = False

    def stat_with_vanish(path, *args, **kwargs):
        nonlocal did_vanish
        if path == vanished and not did_vanish:
            did_vanish = True
            path.unlink()
            raise FileNotFoundError(path)
        return original_stat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", stat_with_vanish)

    response = client.get("/uploads")

    assert response.status_code == 200
    assert [item["filename"] for item in response.json()["uploads"]] == [
        "remains.png"
    ]
    assert did_vanish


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


@pytest.mark.parametrize(
    "layout", ["same", "staging-inside-photos", "photos-inside-staging"]
)
def test_startup_refuses_overlapping_upload_and_photo_dirs(
    app_module, monkeypatch, tmp_path, layout
):
    if layout == "same":
        upload_dir = final_dir = tmp_path / "shared"
    elif layout == "staging-inside-photos":
        final_dir = tmp_path / "photos"
        upload_dir = final_dir / "staging"
    else:
        upload_dir = tmp_path / "staging"
        final_dir = upload_dir / "photos"

    upload_dir.mkdir(parents=True, exist_ok=True)
    final_dir.mkdir(parents=True, exist_ok=True)
    sentinel = upload_dir / "keep.jpg"
    sentinel.write_bytes(b"photo library data")
    monkeypatch.setattr(app_module, "UPLOAD_DIR", upload_dir)
    monkeypatch.setattr(app_module, "FINAL_DIR", final_dir)
    monkeypatch.setattr(app_module, "_cli_upload_dir_set", True)
    monkeypatch.setattr(app_module, "_cli_final_dir_set", True)

    with pytest.raises(RuntimeError, match="overlaps"):
        app_module._startup()

    assert sentinel.read_bytes() == b"photo library data"


def test_timeout_keep_alive_defaults_and_environment_override(monkeypatch):
    monkeypatch.delenv("PHOTO_DROP_TIMEOUT_KEEP_ALIVE", raising=False)
    spec = importlib.util.spec_from_file_location("photoapp_keepalive_default", PHOTOAPP)
    default_module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(default_module)
    assert default_module.DEFAULT_TIMEOUT_KEEP_ALIVE == 5

    monkeypatch.setenv("PHOTO_DROP_TIMEOUT_KEEP_ALIVE", "9")
    spec = importlib.util.spec_from_file_location("photoapp_keepalive_override", PHOTOAPP)
    override_module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(override_module)
    assert override_module.DEFAULT_TIMEOUT_KEEP_ALIVE == 9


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
