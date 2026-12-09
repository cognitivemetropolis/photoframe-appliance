"""Layout and display settings, including live widget updates."""

import json
import os
from datetime import datetime

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PIL import Image

pytest.importorskip("PyQt5.QtWidgets")

from PyQt5.QtCore import QSize
from PyQt5.QtWidgets import QApplication

import mosaic


_APP = None


def make_frame(image_dir, forced_grid=None, display_size=None):
    global _APP
    if QApplication.instance() is None:
        _APP = QApplication([])
    return mosaic.MosaicApp(
        str(image_dir),
        4,
        display_size or QSize(640, 480),
        20.0,
        5.0,
        3,
        "black",
        8,
        20,
        False,
        forced_grid=forced_grid,
    )


def write_layout(image_dir, data):
    (image_dir / mosaic.LAYOUT_FILENAME).write_text(
        json.dumps(data), encoding="utf-8"
    )


def make_image(image_dir):
    Image.new("RGB", (40, 30), (10, 20, 30)).save(image_dir / "photo.png")


@pytest.mark.parametrize(
    ("value", "expected"),
    [("2x6", (2, 6)), (" 2X8 ", (2, 8)), ("auto", None), ("", None), (None, None)],
)
def test_parse_grid_string_accepts_grid_and_auto_values(value, expected):
    assert mosaic.parse_grid_string(value) == expected


@pytest.mark.parametrize("value", ["0x6", "2x0", "twelve", "2x6x1", "-1x4"])
def test_parse_grid_string_rejects_invalid_values(value):
    with pytest.raises(ValueError):
        mosaic.parse_grid_string(value)


def test_read_layout_without_file_returns_empty_dict(tmp_path):
    assert mosaic.read_layout(tmp_path) == {}


def test_read_layout_parses_valid_values(tmp_path):
    write_layout(tmp_path, {"grid": "3x4", "gap": 12, "background": "white"})
    assert mosaic.read_layout(tmp_path) == {
        "grid": (3, 4),
        "gap": 12,
        "background": "white",
    }


def test_read_layout_drops_only_invalid_keys(tmp_path):
    write_layout(tmp_path, {"grid": "nope", "gap": 4})
    assert mosaic.read_layout(tmp_path) == {"gap": 4}


def test_read_layout_ignores_broken_json_non_object_and_negative_gap(tmp_path):
    layout_path = tmp_path / mosaic.LAYOUT_FILENAME

    layout_path.write_text("{broken", encoding="utf-8")
    assert mosaic.read_layout(tmp_path) == {}

    layout_path.write_text('["not", "an", "object"]', encoding="utf-8")
    assert mosaic.read_layout(tmp_path) == {}

    # A negative gap is discarded; as the only key, it leaves an empty layout.
    write_layout(tmp_path, {"gap": -1})
    assert mosaic.read_layout(tmp_path) == {}


def test_write_display_info_atomically_overwrites_metadata(tmp_path):
    display_path = tmp_path / mosaic.DISPLAY_FILENAME

    mosaic.write_display_info(tmp_path, 640.9, 480.2)
    first = json.loads(display_path.read_text(encoding="utf-8"))
    assert first["width"] == 640 and isinstance(first["width"], int)
    assert first["height"] == 480 and isinstance(first["height"], int)
    parsed_updated = datetime.fromisoformat(first["updated"])
    assert parsed_updated.tzinfo is not None
    assert sorted(path.name for path in tmp_path.iterdir()) == [mosaic.DISPLAY_FILENAME]

    mosaic.write_display_info(tmp_path, 800, 600)
    second = json.loads(display_path.read_text(encoding="utf-8"))
    assert (second["width"], second["height"]) == (800, 600)
    assert sorted(path.name for path in tmp_path.iterdir()) == [mosaic.DISPLAY_FILENAME]


def test_write_display_info_on_missing_directory_does_not_raise(tmp_path):
    missing_dir = tmp_path / "removed"
    mosaic.write_display_info(missing_dir, 640, 480)


def test_layout_file_overrides_cli_forced_grid(tmp_path):
    make_image(tmp_path)
    write_layout(tmp_path, {"grid": "2x3"})

    frame = make_frame(tmp_path, forced_grid=(4, 4))

    assert (frame.rows, frame.cols, frame.total_cells) == (2, 3, 6)


def test_cli_forced_grid_is_used_without_layout_file(tmp_path):
    make_image(tmp_path)

    frame = make_frame(tmp_path, forced_grid=(2, 4))

    assert (frame.rows, frame.cols) == (2, 4)


def test_rescan_applies_changed_layout_and_refills_every_slot(tmp_path):
    make_image(tmp_path)
    write_layout(tmp_path, {"grid": "2x3"})
    frame = make_frame(tmp_path)

    write_layout(tmp_path, {"grid": "3x2"})
    frame.rescan_images()

    assert (frame.rows, frame.cols, frame.total_cells) == (3, 2, 6)
    assert len(frame.slots) == 6
    assert all(not pixmap.isNull() for pixmap in frame.slots)
    assert all(path is not None for path in frame.slot_paths)


def test_rescan_with_unchanged_layout_preserves_grid_and_slots(tmp_path):
    make_image(tmp_path)
    write_layout(tmp_path, {"grid": "2x3"})
    frame = make_frame(tmp_path)
    before = (frame.rows, frame.cols, frame.total_cells, list(frame.slot_paths))

    write_layout(tmp_path, {"grid": "2x3"})
    frame.rescan_images()
    after = (frame.rows, frame.cols, frame.total_cells, list(frame.slot_paths))

    assert after == before


def test_corrupt_layout_after_valid_layout_keeps_current_grid(tmp_path):
    make_image(tmp_path)
    write_layout(tmp_path, {"grid": "2x3"})
    frame = make_frame(tmp_path)
    before = (frame.rows, frame.cols, frame.total_cells)

    (tmp_path / mosaic.LAYOUT_FILENAME).write_text("{broken", encoding="utf-8")
    frame.rescan_images()

    assert (frame.rows, frame.cols, frame.total_cells) == before


def test_construction_writes_given_display_size(tmp_path):
    display_size = QSize(800, 450)

    make_frame(tmp_path, display_size=display_size)

    info = json.loads((tmp_path / mosaic.DISPLAY_FILENAME).read_text(encoding="utf-8"))
    assert (info["width"], info["height"]) == (800, 450)
