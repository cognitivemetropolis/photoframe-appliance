"""Mosaic logic that must work without a display, a directory, or photos."""

import os
import random
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PIL import Image

pytest.importorskip("PyQt5.QtWidgets")

from PyQt5.QtCore import QSize
from PyQt5.QtWidgets import QApplication

from mosaic import best_grid, find_images, grid_for, parse_grid, plan_rescan
import mosaic


_APP = None


def make_auto_frame(image_dir, num_images=100):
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
        forced_grid=None,
    )


def make_images(image_dir, count):
    for index in range(count):
        Image.new("RGB", (40, 30), (10, 20, 30)).save(
            image_dir / f"photo-{index}.png"
        )


# --- find_images -----------------------------------------------------------


def test_find_images_recursive_and_sorted(tmp_path):
    (tmp_path / "b.jpg").write_bytes(b"x")
    (tmp_path / "a.png").write_bytes(b"x")
    nested = tmp_path / "trip"
    nested.mkdir()
    (nested / "c.JPG").write_bytes(b"x")
    assert [p.name for p in find_images(tmp_path)] == ["a.png", "b.jpg", "c.JPG"]


def test_find_images_skips_hidden_and_appledouble(tmp_path):
    (tmp_path / "keep.jpg").write_bytes(b"x")
    (tmp_path / "._keep.jpg").write_bytes(b"x")
    (tmp_path / ".hidden.jpg").write_bytes(b"x")
    (tmp_path / "notes.txt").write_text("x")
    hidden_dir = tmp_path / ".git"
    hidden_dir.mkdir()
    (hidden_dir / "inside.jpg").write_bytes(b"x")
    assert [p.name for p in find_images(tmp_path)] == ["keep.jpg"]


def test_find_images_empty_dir_returns_empty_list(tmp_path):
    assert find_images(tmp_path) == []


# --- best_grid -------------------------------------------------------------


def test_best_grid_covers_all_images():
    for n in (1, 2, 5, 17, 100, 137):
        rows, cols, cells, tw, th = best_grid(n, 1920, 1080, gap=8, min_tile_size=40)
        assert cols >= 1 and rows >= 1
        assert cells >= n
        assert cells == rows * cols
        assert tw > 0 and th > 0


def test_best_grid_fits_within_display():
    width, height, gap = 1920, 1080, 10
    rows, cols, cells, tw, th = best_grid(64, width, height, gap, min_tile_size=20)
    assert cols * tw + gap * (cols - 1) <= width
    assert rows * th + gap * (rows - 1) <= height


def test_best_grid_prefers_square_tiles():
    for n in (9, 36, 100):
        _, _, _, tw, th = best_grid(n, 1920, 1080, gap=0, min_tile_size=10)
        assert abs(tw - th) / max(tw, th) < 0.35


def test_auto_grid_uses_the_number_of_images_on_disk(tmp_path):
    make_images(tmp_path, 12)

    frame = make_auto_frame(tmp_path)

    assert frame.auto_sizing_image_count() == 12
    assert frame.total_cells < 100


def test_auto_grid_rescan_refits_and_resizes_slots(tmp_path):
    make_images(tmp_path, 12)
    frame = make_auto_frame(tmp_path)
    for image_path in list(tmp_path.glob("photo-*.png"))[1:]:
        image_path.unlink()

    frame.rescan_images()

    expected_cells = best_grid(1, 640, 480, gap=8, min_tile_size=20)[2]
    assert frame.total_cells == expected_cells
    assert len(frame.slots) == frame.total_cells
    assert len(frame.slot_paths) == frame.total_cells
    assert frame.auto_sizing_image_count() == 1


# --- plan_rescan -----------------------------------------------------------


def paths(*names):
    return [Path(n) for n in names]


def test_plan_rescan_no_change_is_empty():
    old = paths("a.jpg", "b.jpg")
    assert plan_rescan(old, old, old, total_cells=4, rng=random.Random(1)) == []


def test_plan_rescan_shows_new_images_immediately():
    old = paths("a.jpg", "b.jpg")
    new = old + paths("c.jpg")
    plan = plan_rescan(old, new, old, total_cells=2, rng=random.Random(1))
    assert [p for _, p in plan] == [Path("c.jpg")]


def test_plan_rescan_replaces_removed_slots_first():
    old = paths("a.jpg", "b.jpg", "c.jpg")
    new = paths("a.jpg", "c.jpg")
    plan = plan_rescan(old, new, old, total_cells=3, rng=random.Random(1))
    slots = {slot for slot, _ in plan}
    assert slots == {1}
    assert all(p != Path("b.jpg") for _, p in plan)


def test_plan_rescan_never_assigns_a_removed_path():
    old = paths("a.jpg", "b.jpg", "c.jpg")
    new = paths("a.jpg")
    plan = plan_rescan(old, new, old, total_cells=3, rng=random.Random(2))
    assert len({slot for slot, _ in plan}) == len(plan)
    assert all(p in new for _, p in plan)


def test_plan_rescan_fills_stale_slots_when_nothing_was_added():
    old = paths("a.jpg", "b.jpg")
    new = paths("a.jpg")
    plan = plan_rescan(old, new, old, total_cells=2, rng=random.Random(3))
    assert len(plan) == 1
    slot, path = plan[0]
    assert slot == 1
    assert path == Path("a.jpg")


def test_plan_rescan_handles_empty_slots():
    old = paths("a.jpg")
    new = old + paths("b.jpg")
    slot_paths = [Path("a.jpg"), None]
    plan = plan_rescan(old, new, slot_paths, total_cells=2, rng=random.Random(4))
    assert plan == [(1, Path("b.jpg"))]


def test_plan_rescan_caps_assignments_at_total_cells():
    old = []
    new = paths(*[f"{i}.jpg" for i in range(50)])
    plan = plan_rescan(old, new, [None] * 4, total_cells=4, rng=random.Random(5))
    assert len(plan) == 4
    assert len({slot for slot, _ in plan}) == len(plan)


# --- fixed grid ------------------------------------------------------------


def test_grid_for_uses_the_requested_shape():
    for rows, cols in ((2, 6), (2, 8), (3, 4)):
        got_rows, got_cols, cells, tw, th = grid_for(rows, cols, 1920, 1080, 8)
        assert (got_rows, got_cols, cells) == (rows, cols, rows * cols)
        assert cols * tw + 8 * (cols - 1) <= 1920
        assert rows * th + 8 * (rows - 1) <= 1080


def test_parse_grid_accepts_a_shape():
    assert parse_grid("2x6") == (2, 6)
    assert parse_grid("2X8") == (2, 8)


def test_parse_grid_auto_defers_to_the_fitting_grid():
    assert parse_grid("auto") is None
    assert parse_grid(None) is None


def test_parse_grid_rejects_nonsense():
    for bad in ("2x0", "0x6", "twelve", "2x6x1"):
        with pytest.raises(Exception):
            parse_grid(bad)
