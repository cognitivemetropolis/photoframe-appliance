"""Widget-level behaviour: an empty directory must not be fatal (SPEC D3)."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PIL import Image

pytest.importorskip("PyQt5.QtWidgets")

from PyQt5.QtCore import QSize
from PyQt5.QtWidgets import QApplication

import mosaic


_APP = None


def make_frame(image_dir, num_images=4):
    global _APP
    if QApplication.instance() is None:
        _APP = QApplication([])
    return mosaic.MosaicApp(
        str(image_dir),
        num_images,
        QSize(640, 480),
        20.0,
        5.0,
        3,
        "black",
        8,
        20,
        False,
    )


def test_empty_directory_shows_waiting_panel(tmp_path):
    frame = make_frame(tmp_path)
    assert frame.all_image_files == []
    assert frame.slots == []
    assert not frame.label.pixmap().isNull()


def test_first_upload_fills_the_grid(tmp_path):
    frame = make_frame(tmp_path)
    Image.new("RGB", (80, 60), (10, 20, 30)).save(tmp_path / "a.png")

    frame.rescan_images()

    assert frame.all_image_files
    assert len(frame.slots) == frame.total_cells
    assert all(not slot.isNull() for slot in frame.slots)


def test_deleting_every_photo_restores_waiting_panel(tmp_path):
    photo = tmp_path / "a.png"
    Image.new("RGB", (80, 60), (10, 20, 30)).save(photo)
    frame = make_frame(tmp_path)
    assert frame.slots

    photo.unlink()
    frame.rescan_images()

    assert frame.all_image_files == []
    assert frame.slots == []
    assert not frame.label.pixmap().isNull()
