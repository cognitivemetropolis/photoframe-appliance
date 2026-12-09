import argparse
import json
import math
import os
import random
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from PyQt5.QtCore import Qt, QTimer, QSize
from PyQt5.QtGui import QColor, QCursor, QImage, QImageReader, QPainter, QPixmap
from PyQt5.QtWidgets import QApplication, QLabel, QVBoxLayout, QWidget


IMAGE_EXTENSIONS = {
    ".jpg",
    ".jpeg",
    ".png",
    ".bmp",
    ".gif",
    ".tif",
    ".tiff",
    ".webp",
}


BACKGROUND_COLORS = {
    "black": Qt.black,
    "white": Qt.white,
}
BACKGROUND_NAMES = set(BACKGROUND_COLORS)

LAYOUT_FILENAME = ".frame-layout.json"
DISPLAY_FILENAME = ".frame-display.json"


def parse_grid_string(value):
    if value is None:
        return None
    value = str(value).strip()
    if value.lower() in ("", "auto"):
        return None

    parts = value.lower().split("x")
    if len(parts) != 2 or any(
        not part or not part.isascii() or not part.isdigit() for part in parts
    ):
        raise ValueError(
            f"invalid grid {value!r}; use ROWSxCOLS such as 2x6, or 'auto'"
        )

    rows, cols = (int(part) for part in parts)
    if rows < 1 or cols < 1:
        raise ValueError("grid dimensions must be positive")
    return rows, cols


def read_layout(image_dir):
    try:
        layout_path = Path(image_dir) / LAYOUT_FILENAME
        with layout_path.open(encoding="utf-8") as layout_file:
            data = json.load(layout_file)
    except FileNotFoundError:
        return {}
    except Exception as error:
        print(f"WARNING: Could not read layout file in {image_dir}: {error}")
        return {}

    if not isinstance(data, dict):
        print(f"WARNING: Ignoring invalid layout file {layout_path}.")
        return {}

    layout = {}
    if "grid" in data:
        try:
            layout["grid"] = parse_grid_string(data["grid"])
        except (TypeError, ValueError):
            pass
    gap = data.get("gap")
    if isinstance(gap, int) and not isinstance(gap, bool) and gap >= 0:
        layout["gap"] = gap
    background = data.get("background")
    if isinstance(background, str) and background in BACKGROUND_NAMES:
        layout["background"] = background
    return layout


def write_display_info(image_dir, width, height):
    display_path = Path(image_dir) / DISPLAY_FILENAME
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=image_dir,
            prefix=DISPLAY_FILENAME + ".",
            suffix=".tmp",
            delete=False,
        ) as display_file:
            temporary_path = display_file.name
            json.dump(
                {
                    "width": int(width),
                    "height": int(height),
                    "updated": datetime.now(timezone.utc).isoformat(),
                },
                display_file,
            )
        os.replace(temporary_path, display_path)
    except OSError as error:
        if temporary_path is not None:
            try:
                os.unlink(temporary_path)
            except OSError:
                pass
        print(f"Could not write display info {display_path}: {error}")


def find_images(image_dir):
    """Find image files recursively, ignoring hidden metadata files."""
    root = Path(image_dir).expanduser()
    image_files = []

    for current_root, dir_names, file_names in os.walk(root):
        dir_names[:] = [name for name in dir_names if not name.startswith(".")]
        for file_name in file_names:
            if file_name.startswith(".") or file_name.startswith("._"):
                continue

            path = Path(current_root) / file_name
            if path.suffix.lower() in IMAGE_EXTENSIONS:
                image_files.append(path)

    return sorted(image_files)


def best_grid(target_images, width, height, gap, min_tile_size):
    """Choose a grid that favors square-ish cropped tiles and few empty slots."""
    best_score = float("inf")
    best_arrangement = None
    screen_ratio = width / height

    for cols in range(1, target_images + 1):
        rows = math.ceil(target_images / cols)
        tile_width = (width - gap * (cols - 1)) // cols
        tile_height = (height - gap * (rows - 1)) // rows

        if tile_width < min_tile_size or tile_height < min_tile_size:
            continue

        grid_ratio = cols / rows
        empty_slots = rows * cols - target_images
        shape_score = abs(math.log(grid_ratio / screen_ratio))
        tile_score = abs(tile_width - tile_height) / max(tile_width, tile_height)
        score = shape_score + tile_score + empty_slots * 0.08

        if score < best_score:
            best_score = score
            best_arrangement = (rows, cols, rows * cols, tile_width, tile_height)

    if best_arrangement:
        return best_arrangement

    cols = max(1, math.ceil(math.sqrt(target_images)))
    rows = max(1, math.ceil(target_images / cols))
    tile_width = max(1, (width - gap * (cols - 1)) // cols)
    tile_height = max(1, (height - gap * (rows - 1)) // rows)
    return rows, cols, rows * cols, tile_width, tile_height


def plan_rescan(old_files, new_files, slot_paths, total_cells, rng):
    """Slot assignments to apply after a directory rescan.

    Removed images lose their slot first, empty slots are filled next, and any
    file that appeared since the last scan is shown immediately. Random
    replacement picks only ever come from the current directory listing, never
    from a path that has been deleted.
    """
    old_set = set(old_files)
    new_set = set(new_files)
    if old_set == new_set:
        return []

    pool = list(dict.fromkeys(new_files))
    if not pool:
        return []

    pending = [path for path in pool if path not in old_set]
    removed = old_set - new_set

    stale = [
        index
        for index, path in enumerate(slot_paths[:total_cells])
        if path is not None and path in removed
    ]
    empty = [
        index
        for index in range(total_cells)
        if index >= len(slot_paths) or slot_paths[index] is None
    ]
    slots = stale + empty

    if len(pending) > len(slots):
        reserved = set(slots)
        remaining = [index for index in range(total_cells) if index not in reserved]
        rng.shuffle(remaining)
        slots.extend(remaining[: len(pending) - len(slots)])

    plan = []
    for slot_index in slots:
        if pending:
            path = pending.pop(0)
        else:
            path = rng.choice(pool)
        plan.append((slot_index, path))
    return plan


def grid_for(rows, cols, width, height, gap):
    """Fixed rows x cols layout, sized to the display."""
    cols = max(1, cols)
    rows = max(1, rows)
    tile_width = max(1, (width - gap * (cols - 1)) // cols)
    tile_height = max(1, (height - gap * (rows - 1)) // rows)
    return rows, cols, rows * cols, tile_width, tile_height


def load_cropped_pixmap(path, target_size):
    """Load an image, crop-fill it to the target tile size, and return a pixmap."""
    reader = QImageReader(str(path))
    reader.setAutoTransform(True)
    image = reader.read()

    if image.isNull():
        return QPixmap()

    scaled = image.scaled(
        target_size,
        Qt.KeepAspectRatioByExpanding,
        Qt.SmoothTransformation,
    )
    x = max(0, (scaled.width() - target_size.width()) // 2)
    y = max(0, (scaled.height() - target_size.height()) // 2)
    cropped = scaled.copy(x, y, target_size.width(), target_size.height())
    return QPixmap.fromImage(cropped)


class MosaicApp(QWidget):
    def __init__(
        self,
        image_dir,
        num_images,
        display_size,
        interval,
        scan_interval,
        changes_per_tick,
        background,
        gap,
        min_tile_size,
        kiosk,
        forced_grid=None,
    ):
        super().__init__()
        self.image_dir = image_dir
        self.num_images = max(1, num_images)
        self.display_size = display_size
        self.refresh_interval = max(1, int(interval * 1000))
        self.scan_interval = max(1, int(scan_interval * 1000))
        self.changes_per_tick = max(1, changes_per_tick)
        self.background = BACKGROUND_COLORS[background]
        self.gap = max(0, gap)
        self.min_tile_size = max(1, min_tile_size)
        self.kiosk = kiosk
        self.forced_grid = forced_grid
        self.layout_state = read_layout(self.image_dir)
        self.apply_layout(self.layout_state)

        self.all_image_files = []
        self.slots = []
        self.slot_paths = []

        self.rows = 1
        self.cols = 1
        self.total_cells = 1
        self.tile_width = 1
        self.tile_height = 1

        self.init_ui()
        self.load_images()
        self.configure_grid()
        self.fill_initial_slots()
        if self.all_image_files:
            self.draw_mosaic()
        else:
            self.show_waiting()

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh_some_tiles)
        self.timer.start(self.refresh_interval)

        self.scan_timer = QTimer(self)
        self.scan_timer.timeout.connect(self.rescan_images)
        self.scan_timer.start(self.scan_interval)
        write_display_info(
            self.image_dir,
            self.display_size.width(),
            self.display_size.height(),
        )

    def init_ui(self):
        self.setWindowTitle("Photo Mosaic Kiosk")
        self.setStyleSheet("background-color: black;")

        self.label = QLabel()
        self.label.setAlignment(Qt.AlignCenter)
        self.label.setFixedSize(self.display_size.width(), self.display_size.height())

        layout = QVBoxLayout()
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.label)
        self.setLayout(layout)

        if self.kiosk:
            self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
            QApplication.setOverrideCursor(QCursor(Qt.BlankCursor))

    def load_images(self):
        self.all_image_files = find_images(self.image_dir)
        if not self.all_image_files:
            print("No image files found yet; waiting for uploads.")
            return

        print(f"Found {len(self.all_image_files)} images in directory tree.")

    def rescan_images(self):
        """Update the live image pool when files are added or removed."""
        scanned_files = find_images(self.image_dir)
        files_changed = scanned_files != self.all_image_files
        if files_changed:
            plan = plan_rescan(
                self.all_image_files,
                scanned_files,
                self.slot_paths,
                self.total_cells,
                random,
            )
            print(f"Rescan: {len(scanned_files)} image(s) on disk.")
            self.all_image_files = scanned_files

            if not self.all_image_files:
                print("No images currently available; waiting for new files.")
                self.slots = []
                self.slot_paths = []
                self.show_waiting()
            else:
                # A frame that started before the first upload has no slot lists yet.
                if len(self.slots) < self.total_cells:
                    missing = self.total_cells - len(self.slots)
                    self.slots.extend([QPixmap()] * missing)
                    self.slot_paths.extend([None] * missing)

                for slot_index, path in plan:
                    pixmap = load_cropped_pixmap(
                        path, QSize(self.tile_width, self.tile_height)
                    )
                    if pixmap.isNull():
                        path, pixmap = self.random_tile()
                    self.slot_paths[slot_index] = path
                    self.slots[slot_index] = pixmap

                if plan:
                    self.draw_mosaic()

        if self.apply_layout(read_layout(self.image_dir)):
            self.configure_grid()
            self.fill_initial_slots()
            if self.all_image_files:
                self.draw_mosaic()
            else:
                self.show_waiting()
            print(
                f"Layout changed: {self.cols} columns x {self.rows} rows."
            )
        elif not files_changed:
            return

    def apply_layout(self, layout):
        changed = False
        self.layout_state = dict(layout)

        if "grid" in layout and self.forced_grid != layout["grid"]:
            self.forced_grid = layout["grid"]
            changed = True
        if "gap" in layout and self.gap != layout["gap"]:
            self.gap = layout["gap"]
            changed = True
        if "background" in layout:
            background = BACKGROUND_COLORS[layout["background"]]
            if self.background != background:
                self.background = background
                changed = True

        return changed

    def show_waiting(self):
        """Draw the empty-state panel; an empty directory is not a crash."""
        canvas = QImage(
            self.display_size.width(),
            self.display_size.height(),
            QImage.Format_RGB32,
        )
        canvas.fill(self.background)
        painter = QPainter(canvas)
        text_color = (
            "black"
            if self.background == BACKGROUND_COLORS["white"]
            else "white"
        )
        painter.setPen(QColor(text_color))
        font = painter.font()
        font.setPointSize(max(12, self.display_size.height() // 36))
        painter.setFont(font)
        painter.drawText(canvas.rect(), Qt.AlignCenter, "Waiting for photos")
        painter.end()
        self.label.setPixmap(QPixmap.fromImage(canvas))

    def configure_grid(self):
        if self.forced_grid:
            rows, cols = self.forced_grid
            (
                self.rows,
                self.cols,
                self.total_cells,
                self.tile_width,
                self.tile_height,
            ) = grid_for(
                rows,
                cols,
                self.display_size.width(),
                self.display_size.height(),
                self.gap,
            )
        else:
            (
                self.rows,
                self.cols,
                self.total_cells,
                self.tile_width,
                self.tile_height,
            ) = best_grid(
                self.num_images,
                self.display_size.width(),
                self.display_size.height(),
                self.gap,
                self.min_tile_size,
            )

        print(
            "Mosaic grid: "
            f"{self.cols} columns x {self.rows} rows, "
            f"{self.total_cells} cells, "
            f"{self.tile_width}x{self.tile_height} tiles."
        )

    def fill_initial_slots(self):
        self.slots = []
        self.slot_paths = []
        if not self.all_image_files:
            return
        for _ in range(self.total_cells):
            path, pixmap = self.random_tile()
            self.slot_paths.append(path)
            self.slots.append(pixmap)

    def random_tile(self):
        for _ in range(20):
            path = random.choice(self.all_image_files)
            pixmap = load_cropped_pixmap(
                path,
                QSize(self.tile_width, self.tile_height),
            )
            if not pixmap.isNull():
                return path, pixmap
            print(f"WARNING: Could not load image: {path}")

        placeholder = QPixmap(self.tile_width, self.tile_height)
        placeholder.fill(QColor("dimgray"))
        return None, placeholder

    def refresh_some_tiles(self):
        if not self.all_image_files:
            return
        change_count = min(self.changes_per_tick, self.total_cells)
        for slot_index in random.sample(range(self.total_cells), change_count):
            path, pixmap = self.random_tile()
            self.slot_paths[slot_index] = path
            self.slots[slot_index] = pixmap
        self.draw_mosaic()

    def draw_mosaic(self):
        mosaic_image = QImage(
            self.display_size.width(),
            self.display_size.height(),
            QImage.Format_RGB32,
        )
        mosaic_image.fill(self.background)

        painter = QPainter(mosaic_image)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)

        for idx, pixmap in enumerate(self.slots):
            row = idx // self.cols
            col = idx % self.cols
            x = col * (self.tile_width + self.gap)
            y = row * (self.tile_height + self.gap)
            painter.drawPixmap(x, y, pixmap)

        painter.end()
        self.label.setPixmap(QPixmap.fromImage(mosaic_image))

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Escape, Qt.Key_Q):
            QApplication.restoreOverrideCursor()
            QApplication.quit()
        else:
            super().keyPressEvent(event)


def parse_size(value, app):
    if value.lower() == "screen":
        geometry = app.primaryScreen().geometry()
        return QSize(geometry.width(), geometry.height())

    try:
        width, height = map(int, value.split(","))
    except ValueError:
        print("Invalid size format. Using primary screen size.")
        geometry = app.primaryScreen().geometry()
        return QSize(geometry.width(), geometry.height())

    return QSize(width, height)


def parse_grid(value):
    """Turn '2x6' into a (rows, cols) tuple; 'auto' means choose for me."""
    if value is None or str(value).strip().lower() in ("", "auto"):
        return None
    try:
        rows, cols = (int(part) for part in str(value).lower().split("x"))
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError(
            f"invalid grid {value!r}; use ROWSxCOLS such as 2x6, or 'auto'"
        )
    if rows < 1 or cols < 1:
        raise argparse.ArgumentTypeError("grid dimensions must be positive")
    return rows, cols


def main():
    parser = argparse.ArgumentParser(
        description="Full-screen Raspberry Pi photo mosaic kiosk"
    )
    parser.add_argument("image_dir", help="Directory containing image files")
    parser.add_argument(
        "-n",
        "--num_images",
        type=int,
        default=100,
        help="Approximate number of images in the mosaic grid",
    )
    parser.add_argument(
        "-s",
        "--size",
        default="screen",
        help="Display area size like '1920,1080', or 'screen' for primary screen",
    )
    parser.add_argument(
        "-i",
        "--interval",
        type=float,
        default=20.0,
        help="Seconds between gradual tile refreshes",
    )
    parser.add_argument(
        "-c",
        "--changes-per-tick",
        type=int,
        default=3,
        help="Number of tiles to replace on each refresh",
    )
    parser.add_argument(
        "--scan-interval",
        type=float,
        default=5.0,
        help="Seconds between directory scans for added or removed images",
    )
    parser.add_argument(
        "-b",
        "--background",
        choices=sorted(BACKGROUND_COLORS),
        default="black",
        help="Background color visible between tiles",
    )
    parser.add_argument(
        "-g",
        "--gap",
        type=int,
        default=12,
        help="Pixels between tiles",
    )
    parser.add_argument(
        "--min-tile-size",
        type=int,
        default=40,
        help="Smallest allowed tile dimension when choosing a grid",
    )
    parser.add_argument(
        "--grid",
        type=parse_grid,
        default=(2, 6),
        help=(
            "Fixed ROWSxCOLS tile layout such as 2x6, or 'auto' to let the "
            "grid fit the number of photos. Default: 2x6."
        ),
    )
    parser.add_argument(
        "--windowed",
        action="store_true",
        help="Run as a normal window instead of a full-screen kiosk",
    )

    args = parser.parse_args()
    app = QApplication(sys.argv)
    display_size = parse_size(args.size, app)

    mosaic_app = MosaicApp(
        args.image_dir,
        args.num_images,
        display_size,
        args.interval,
        args.scan_interval,
        args.changes_per_tick,
        args.background,
        args.gap,
        args.min_tile_size,
        kiosk=not args.windowed,
        forced_grid=args.grid,
    )

    def attach_to_screen(*_unused):
        """Re-show and rebuild when the output appears or changes size.

        A kiosk that starts while the PIR has the monitor powered off gets a
        synthetic screen from Qt and never maps a window. When the output
        comes back, this puts the frame on it without a restart.
        """
        screen = app.primaryScreen()
        if screen is None:
            return
        size = screen.geometry().size()
        if size.width() <= 0 or size.height() <= 0:
            return
        write_display_info(mosaic_app.image_dir, size.width(), size.height())
        if size != mosaic_app.display_size:
            print(
                f"Display is now {size.width()}x{size.height()}; rebuilding the grid."
            )
            mosaic_app.display_size = size
            mosaic_app.label.setFixedSize(size)
            mosaic_app.configure_grid()
            mosaic_app.fill_initial_slots()
            mosaic_app.draw_mosaic()
        if args.windowed:
            mosaic_app.show()
            mosaic_app.raise_()
        else:
            mosaic_app.showFullScreen()

    app.screenAdded.connect(attach_to_screen)
    app.screenRemoved.connect(attach_to_screen)

    if args.windowed:
        mosaic_app.show()
    else:
        mosaic_app.showFullScreen()

    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
