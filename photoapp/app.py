import argparse
import asyncio
import errno
import json
import logging
import math
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, File, Header, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image, ImageOps, UnidentifiedImageError
from starlette.concurrency import run_in_threadpool

app = FastAPI(title="LAN Photo Drop")


@app.middleware("http")
async def _fresh_assets(request, call_next):
    """iOS Safari kept serving the previous CSS/JS after a deploy because these
    responses carried no cache headers at all. Always revalidate the assets and
    never store the page itself."""
    response = await call_next(request)
    path = request.url.path
    if path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache, must-revalidate"
    elif path in ("/", "/index.html"):
        response.headers["Cache-Control"] = "no-store"
    return response

logger = logging.getLogger("photo-drop")

APP_DIR = Path(__file__).resolve().parent
DEFAULT_UPLOAD_DIR = Path.home() / ".cache" / "photo-drop"
DEFAULT_FINAL_DIR = Path.home() / "Pictures"
DEFAULT_HOST = "0.0.0.0"
DEFAULT_PORT = 8080
UPLOAD_ENV_VAR = "PHOTO_DROP_UPLOAD_DIR"
FINAL_ENV_VAR = "PHOTO_FRAME_DIR"
KEEP_ALIVE_ENV_VAR = "PHOTO_DROP_TIMEOUT_KEEP_ALIVE"
DEFAULT_TIMEOUT_KEEP_ALIVE = int(os.environ.get(KEEP_ALIVE_ENV_VAR, "5"))
# Older installs used a separate variable; still honoured, lowest priority.
LEGACY_FINAL_ENV_VARS = ("PHOTO_DROP_FINAL_DIR",)


UPLOAD_DIR: Path = DEFAULT_UPLOAD_DIR  # overridden by main() or _startup() (env var)
FINAL_DIR: Path = DEFAULT_FINAL_DIR
_cli_upload_dir_set: bool = False  # True iff main() applied --upload-dir
_cli_final_dir_set: bool = False
STATIC_DIR = APP_DIR / "static"

MAX_FILES_PER_REQUEST = 20
MAX_TOTAL_BYTES = 500 * 1024 * 1024
COPY_CHUNK_BYTES = 1024 * 1024
HEIF_CONVERT_TIMEOUT_SECONDS = 180
UPLOAD_ID_LEDGER_FILENAME = ".upload-ids.json"
# Upload IDs are generated in the page and held against the File object, so they only
# exist for the lifetime of one browser session: a reload or a fresh selection gets new
# IDs, and re-uploading later is a new intent that should not be deduplicated. This cap
# is therefore an I/O and memory bound, not a functional limit - 200 entries is ten
# full batches. It is deliberately small because the whole ledger is rewritten and
# fsynced on every single-file upload: measured on the frame's card, 5 000 entries cost
# ~150 ms per photo and 20 000 cost ~0.6 s, against ~2.7 s of real image work each.
# Raising it buys nothing and taxes every upload.
MAX_UPLOAD_IDS = 200
_upload_id_locks_guard = threading.Lock()
_upload_id_locks: dict[str, tuple[asyncio.Lock, int]] = {}
_upload_id_ledger_lock = threading.Lock()
_publish_lock = threading.Lock()
MAX_CONVERTED_BYTES = 500 * 1024
MAX_MOSAIC_DIMENSION = 1920
CODE_DIR = Path.home() / ".cache" / "photo-frame"
CODE_FILENAME = "display-code.json"
CODE_TTL_SECONDS = 120
CODE_DISPLAY_SECONDS = 60
CODE_MAX_ATTEMPTS = 5
_active_code: dict = {}
_code_lock = threading.Lock()
POWER_COMMANDS = {
    "shutdown": ["systemctl", "poweroff"],
    "restart": ["systemctl", "reboot"],
}
LAYOUT_FILENAME = ".frame-layout.json"
DISPLAY_FILENAME = ".frame-display.json"
ASSUMED_DISPLAY = (1920, 1080)
LAYOUT_GRID_CHOICES = tuple(
    (rows, cols) for rows in range(1, 5) for cols in range(1, 9)
)
MIN_TILE_SIZE = 40
# Refuse pathological images before Pillow allocates enough memory to destabilize
# a small host. Ordinary 12/24/48 MP phone photos remain accepted.
Image.MAX_IMAGE_PIXELS = 50_000_000

HEIC_SUFFIXES = {".heic", ".heif"}
SUPPORTED_IMAGE_SUFFIXES = {
    ".jpg",
    ".jpeg",
    ".png",
    ".bmp",
    ".gif",
    ".tif",
    ".tiff",
    ".webp",
}


FILENAME_RE = re.compile(r"^[\w\-.\s]+$", re.UNICODE)
LAYOUT_GRID_RE = re.compile(r"^([0-9]+)x([0-9]+)$")

app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


def _resolve_upload_dir(cli_value: Optional[str]) -> Path:
    raw = cli_value or os.environ.get(UPLOAD_ENV_VAR) or str(DEFAULT_UPLOAD_DIR)
    return Path(raw).expanduser().resolve()


def _resolve_final_dir(cli_value: Optional[str]) -> Path:
    raw = cli_value or os.environ.get(FINAL_ENV_VAR)
    if not raw:
        for legacy in LEGACY_FINAL_ENV_VARS:
            raw = os.environ.get(legacy)
            if raw:
                break
    raw = raw or str(DEFAULT_FINAL_DIR)
    return Path(raw).expanduser().resolve()


def _valid_layout_grid(grid: object) -> bool:
    if grid == "auto":
        return True
    if not isinstance(grid, str):
        return False
    match = LAYOUT_GRID_RE.fullmatch(grid)
    if match is None:
        return False
    rows, cols = (int(value) for value in match.groups())
    return 1 <= rows <= 12 and 1 <= cols <= 24


def read_layout_settings() -> dict:
    defaults = {
        "grid": "2x6",
        "gap": 8,
        "background": "black",
        "sleep_delay_s": 30,
        "change_interval_s": 20,
        "change_count": 3,
        "sensitivity": "normal",
    }
    try:
        with (FINAL_DIR / LAYOUT_FILENAME).open("r", encoding="utf-8") as handle:
            settings = json.load(handle)
        if not isinstance(settings, dict):
            return defaults
        merged = {**defaults, **settings}
        if (
            any(key not in defaults for key in settings)
            or not _valid_layout_grid(merged["grid"])
            or type(merged["gap"]) is not int
            or not 0 <= merged["gap"] <= 64
            or merged["background"] not in {"black", "white"}
            or type(merged["sleep_delay_s"]) is not int
            or not 0 <= merged["sleep_delay_s"] <= 3600
            or type(merged["change_interval_s"]) is not int
            or not 5 <= merged["change_interval_s"] <= 600
            or type(merged["change_count"]) is not int
            or not 1 <= merged["change_count"] <= 64
            or not isinstance(merged["sensitivity"], str)
            or merged["sensitivity"] not in {
                "off",
                "normal",
                "high",
                "maximum",
                "wide",
                "wide_high",
            }
        ):
            return defaults
        return {key: merged[key] for key in defaults}
    except Exception:
        return defaults


def write_layout_settings(settings: dict) -> None:
    FINAL_DIR.mkdir(parents=True, exist_ok=True)
    defaults = {
        "grid": "2x6",
        "gap": 8,
        "background": "black",
        "sleep_delay_s": 30,
        "change_interval_s": 20,
        "change_count": 3,
        "sensitivity": "normal",
    }
    data = {key: settings.get(key, value) for key, value in defaults.items()}
    fd, temporary_name = tempfile.mkstemp(prefix=".frame-layout-", dir=FINAL_DIR)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, FINAL_DIR / LAYOUT_FILENAME)
    finally:
        temporary.unlink(missing_ok=True)


def _write_display_code(data: dict) -> None:
    CODE_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary_name = tempfile.mkstemp(prefix=".display-code-", dir=CODE_DIR)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, CODE_DIR / CODE_FILENAME)
    finally:
        temporary.unlink(missing_ok=True)


def _consume_code(action: str, code: object) -> None:
    with _code_lock:
        if (
            not _active_code
            or time.time() >= _active_code["expires_at"]
            or _active_code["action"] != action
        ):
            if _active_code and time.time() >= _active_code["expires_at"]:
                _active_code.clear()
            raise HTTPException(403, "code: not requested or expired")

        matches = (
            isinstance(code, str)
            and code.isascii()
            and secrets.compare_digest(_active_code["code"], code)
        )
        if not matches:
            _active_code["attempts"] += 1
            if _active_code["attempts"] >= CODE_MAX_ATTEMPTS:
                _active_code.clear()
                raise HTTPException(403, "code: too many attempts, request a new one")
            raise HTTPException(403, "code: incorrect")

        _active_code.clear()


def _run_power_command(action: str) -> None:
    command = POWER_COMMANDS[action]
    try:
        result = subprocess.run(command, check=False, timeout=30)
    except Exception as exc:
        logger.warning("Power command %s failed: %s", action, exc)
        return
    if result.returncode != 0:
        logger.warning(
            "Power command %s exited with status %s", action, result.returncode
        )


def read_display_info() -> dict:
    assumed_width, assumed_height = ASSUMED_DISPLAY
    try:
        with (FINAL_DIR / DISPLAY_FILENAME).open("r", encoding="utf-8") as handle:
            display = json.load(handle)
        if not isinstance(display, dict):
            raise ValueError("display data must be an object")
        width, height = display.get("width"), display.get("height")
        if type(width) is not int or type(height) is not int or width <= 0 or height <= 0:
            raise ValueError("display dimensions must be positive integers")
        return {"width": width, "height": height, "source": "mosaic"}
    except Exception:
        return {
            "width": assumed_width,
            "height": assumed_height,
            "source": "assumed",
        }


def tile_size(width: int, height: int, rows: int, cols: int, gap: int) -> tuple[int, int]:
    return (
        max(1, (width - gap * (cols - 1)) // cols),
        max(1, (height - gap * (rows - 1)) // rows),
    )


def layout_options(width: int, height: int, gap: int) -> list[dict]:
    options = []
    for rows, cols in LAYOUT_GRID_CHOICES:
        tile_width, tile_height = tile_size(width, height, rows, cols, gap)
        if tile_width < MIN_TILE_SIZE or tile_height < MIN_TILE_SIZE:
            continue
        divisor = math.gcd(tile_width, tile_height)
        fit_error = round(abs(math.log((tile_width / tile_height) / (4 / 3))), 4)
        options.append({
            "grid": f"{rows}x{cols}",
            "rows": rows,
            "cols": cols,
            "cells": rows * cols,
            "tile": {"width": tile_width, "height": tile_height},
            "aspect": [tile_width // divisor, tile_height // divisor],
            "fit_error": fit_error,
            "best_fit": False,
        })
    if options:
        best = min(
            range(len(options)),
            key=lambda index: (
                options[index]["fit_error"],
                options[index]["cells"],
                options[index]["cols"],
            ),
        )
        options[best]["best_fit"] = True
    return sorted(options, key=lambda option: (option["cells"], option["cols"]))


def validate_layout_payload(payload: dict) -> dict:
    if not isinstance(payload, dict):
        raise HTTPException(400, "payload: must be an object")
    merged = read_layout_settings()
    allowed = {
        "grid",
        "gap",
        "background",
        "sleep_delay_s",
        "change_interval_s",
        "change_count",
        "sensitivity",
    }
    for key in payload:
        if key not in allowed:
            raise HTTPException(400, f"{key}: unknown field")
    merged.update(payload)
    if not _valid_layout_grid(merged["grid"]):
        raise HTTPException(400, "grid: must be 'auto' or ROWSxCOLS within bounds")
    if type(merged["gap"]) is not int or not 0 <= merged["gap"] <= 64:
        raise HTTPException(400, "gap: must be an integer from 0 to 64")
    if not isinstance(merged["background"], str) or merged["background"] not in {
        "black",
        "white",
    }:
        raise HTTPException(400, "background: must be 'black' or 'white'")
    if (
        type(merged["sleep_delay_s"]) is not int
        or not 0 <= merged["sleep_delay_s"] <= 3600
    ):
        raise HTTPException(400, "sleep_delay_s: must be an integer from 0 to 3600")
    if (
        type(merged["change_interval_s"]) is not int
        or not 5 <= merged["change_interval_s"] <= 600
    ):
        raise HTTPException(400, "change_interval_s: must be an integer from 5 to 600")
    if (
        type(merged["change_count"]) is not int
        or not 1 <= merged["change_count"] <= 64
    ):
        raise HTTPException(400, "change_count: must be an integer from 1 to 64")
    if not isinstance(merged["sensitivity"], str) or merged["sensitivity"] not in {
        "off",
        "normal",
        "high",
        "maximum",
        "wide",
        "wide_high",
    }:
        raise HTTPException(
            400,
            "sensitivity: must be 'off', 'normal', 'high', 'maximum' (or the legacy 'wide', 'wide_high')",
        )
    return merged


def _unique_path(directory: Path, filename: str) -> Path:
    candidate = directory / filename
    if not candidate.exists():
        return candidate
    stem = Path(filename).stem
    suffix = Path(filename).suffix
    n = 1
    while True:
        candidate = directory / f"{stem}-{n}{suffix}"
        if not candidate.exists():
            return candidate
        n += 1


def _sanitize_filename(name: str) -> str:
    name = Path(name).name.strip()
    if not name:
        return "upload"
    if not FILENAME_RE.match(name):
        name = re.sub(r"[^\w\-.\s]", "_", name, flags=re.UNICODE)
    return name[:200] or "upload"


async def _stream_upload(upload: UploadFile, destination: Path, remaining: int) -> int:
    """Copy an upload without retaining the photo in the Python process."""
    written = 0
    output = None
    try:
        output = await run_in_threadpool(destination.open, "xb")
        while chunk := await upload.read(COPY_CHUNK_BYTES):
            written += len(chunk)
            if written > remaining:
                raise HTTPException(
                    413,
                    f"Total upload exceeds {MAX_TOTAL_BYTES // (1024 * 1024)} MB",
                )
            await run_in_threadpool(output.write, chunk)
    except BaseException:
        await run_in_threadpool(destination.unlink, missing_ok=True)
        raise
    finally:
        try:
            if output is not None:
                await run_in_threadpool(output.close)
        finally:
            await upload.close()
    return written


def _convert_heif(source: Path, destination: Path, original_name: str) -> None:
    converter = shutil.which("heif-convert")
    if converter is None:
        raise HTTPException(
            503,
            "HEIC conversion is unavailable; install the libheif-examples package",
        )
    # heif-convert appends -1, -2, ... when a file holds several images (bursts
    # and HDR gain maps), so ask for a private directory and take the first.
    workdir = Path(tempfile.mkdtemp(prefix="heif-", dir=destination.parent))
    try:
        try:
            result = subprocess.run(
                [converter, "-q", "90", str(source), str(workdir / "image.jpg")],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                timeout=HEIF_CONVERT_TIMEOUT_SECONDS,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise HTTPException(400, f"Timed out converting {original_name}") from exc
        produced = sorted(workdir.glob("image*.jpg"))
        if result.returncode != 0 or not produced:
            detail = (result.stderr or "conversion failed").strip().splitlines()[-1]
            raise HTTPException(400, f"Failed to convert {original_name}: {detail}")
        os.replace(produced[0], destination)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def _resize(image: Image.Image, scale: float) -> Image.Image:
    size = tuple(max(1, round(dimension * scale)) for dimension in image.size)
    return image.resize(size, Image.Resampling.LANCZOS)


def _save_jpeg_with_limit(image: Image.Image, destination: Path) -> None:
    # Avoid copying an already-RGB image. On a small host, one unnecessary copy
    # of a full-resolution phone photo can be hundreds of megabytes.
    working = image if image.mode == "RGB" else image.convert("RGB")
    while True:
        for quality in (88, 82, 76, 70, 64, 58, 50, 42, 35):
            working.save(
                destination,
                "JPEG",
                quality=quality,
                optimize=True,
                progressive=True,
            )
            if destination.stat().st_size <= MAX_CONVERTED_BYTES:
                return
        if max(working.size) <= 320:
            return
        working = _resize(working, 0.82)


def _save_png_with_limit(image: Image.Image, destination: Path) -> None:
    working = image
    while True:
        working.save(destination, "PNG", optimize=True, compress_level=9)
        if destination.stat().st_size <= MAX_CONVERTED_BYTES:
            return
        if max(working.size) <= 320:
            # A palette is the final fallback for unusually noisy transparent PNGs.
            working.convert("RGBA").quantize(
                colors=128, method=Image.Quantize.FASTOCTREE
            ).save(
                destination, "PNG", optimize=True, compress_level=9
            )
            return
        working = _resize(working, 0.82)


def _optimize_image(source: Path, temporary_base: Path, original_name: str) -> tuple[Path, str]:
    """Create a mosaic-sized JPEG or PNG no larger than 500 KiB."""
    try:
        with Image.open(source) as opened:
            source_format = opened.format
            # JPEG draft decoding avoids materializing all source pixels when the
            # decoder supports downsampling during load.
            if opened.format == "JPEG":
                opened.draft("RGB", (MAX_MOSAIC_DIMENSION, MAX_MOSAIC_DIMENSION))
            # Resize before applying EXIF orientation. exif_transpose() may make
            # a full pixel copy, which previously allowed one large image to hit
            # the systemd memory limit and SIGKILL the entire server. A square
            # bounding box makes resize-then-rotate equivalent for our output.
            opened.thumbnail(
                (MAX_MOSAIC_DIMENSION, MAX_MOSAIC_DIMENSION),
                Image.Resampling.LANCZOS,
            )
            image = ImageOps.exif_transpose(opened)
            image.load()

            has_alpha = image.mode in {"RGBA", "LA"} and image.getchannel("A").getextrema()[0] < 255
            # Flat artwork usually compresses better and more cleanly as PNG;
            # photographs get much better resolution per byte from JPEG.
            sample = image.convert("RGB")
            sample.thumbnail((128, 128))
            is_flat_art = (
                source_format == "PNG" and sample.getcolors(maxcolors=65) is not None
            )

            if has_alpha or is_flat_art:
                destination = temporary_base.with_suffix(".optimized.png")
                _save_png_with_limit(image, destination)
                suffix = ".png"
            else:
                destination = temporary_base.with_suffix(".optimized.jpg")
                _save_jpeg_with_limit(image, destination)
                suffix = ".jpg"
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise HTTPException(400, f"Could not process {original_name}: {exc}") from exc

    if destination.stat().st_size > MAX_CONVERTED_BYTES:
        destination.unlink(missing_ok=True)
        raise HTTPException(400, f"Could not reduce {original_name} below 500 KB")
    return destination, suffix


def _publish_file(source: Path, filename: str) -> Path:
    """Atomically expose a completed file in the desktop Pictures directory."""
    # Conversion runs concurrently in worker threads, but this service has one
    # process. Holding the lock across name selection and replace prevents two
    # in-process publishers from claiming the same destination.
    with _publish_lock:
        destination = _unique_path(FINAL_DIR, filename)
        os.chmod(source, 0o644)
        try:
            os.replace(source, destination)
        except OSError as exc:
            if exc.errno != errno.EXDEV:
                raise
            fd, temporary_name = tempfile.mkstemp(prefix=".photo-drop-", dir=FINAL_DIR)
            temporary = Path(temporary_name)
            try:
                with os.fdopen(fd, "wb") as output, source.open("rb") as input_file:
                    shutil.copyfileobj(input_file, output, COPY_CHUNK_BYTES)
                    output.flush()
                    os.fsync(output.fileno())
                os.chmod(temporary, 0o644)
                os.replace(temporary, destination)
                source.unlink()
            finally:
                temporary.unlink(missing_ok=True)
        return destination


def _directories_overlap(first: Path, second: Path) -> bool:
    return (
        first == second
        or first.is_relative_to(second)
        or second.is_relative_to(first)
    )


@app.on_event("startup")
def _startup() -> None:
    global UPLOAD_DIR, FINAL_DIR
    if not _cli_upload_dir_set:
        # CLI wasn't used (e.g., `uvicorn app:app` invocation); honor env var.
        UPLOAD_DIR = _resolve_upload_dir(None)
    if not _cli_final_dir_set:
        FINAL_DIR = _resolve_final_dir(None)
    UPLOAD_DIR = UPLOAD_DIR.expanduser().resolve()
    FINAL_DIR = FINAL_DIR.expanduser().resolve()
    if _directories_overlap(UPLOAD_DIR, FINAL_DIR):
        message = (
            f"Refusing startup: upload staging directory {UPLOAD_DIR} overlaps "
            f"photo directory {FINAL_DIR}"
        )
        logger.error(message)
        raise RuntimeError(message)

    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    # Leftovers are fragments from a power cut or a shutdown mid-upload; without
    # this sweep they would sit on the card forever.
    removed = 0
    for staged_file in UPLOAD_DIR.iterdir():
        if staged_file.is_file() and not staged_file.is_symlink():
            staged_file.unlink()
            removed += 1
    logger.info("Removed %d stale upload staging files", removed)
    FINAL_DIR.mkdir(parents=True, exist_ok=True)
    logger.warning(
        "Photo Drop paths: staging=%s completed=%s", UPLOAD_DIR, FINAL_DIR
    )


@app.get("/", response_class=HTMLResponse)
@app.get("/index.html", response_class=HTMLResponse)
def root() -> HTMLResponse:
    return HTMLResponse((STATIC_DIR / "index.html").read_text(encoding="utf-8"))


@app.get("/uploads")
def list_uploads(limit: int = 40, offset: int = 0) -> JSONResponse:
    if limit < 1:
        limit = 1
    if limit > 500:
        limit = 500
    offset = max(0, offset)

    items: list[dict] = []
    total = 0
    if FINAL_DIR.exists():
        displayable: list[tuple[Path, os.stat_result]] = []
        for path in FINAL_DIR.iterdir():
            if (
                path.name.startswith(".")
                or path.suffix.lower() not in SUPPORTED_IMAGE_SUFFIXES
            ):
                continue
            try:
                st = path.stat()
            except FileNotFoundError:
                continue
            if stat.S_ISREG(st.st_mode):
                displayable.append((path, st))
        displayable.sort(key=lambda entry: entry[1].st_mtime, reverse=True)
        total = len(displayable)
        for f, st in displayable[offset : offset + limit]:
            items.append({
                "filename": f.name,
                "url": f"/files/{f.name}",
                "size": st.st_size,
                "modified": int(st.st_mtime),
            })
    return JSONResponse({
        "uploads": items,
        "total": total,
        "offset": offset,
        "limit": limit,
    })


@app.get("/files/{filename}")
def serve_uploaded(filename: str):
    if filename.startswith("."):
        raise HTTPException(400, "Invalid path")
    if not FILENAME_RE.match(filename):
        raise HTTPException(400, "Invalid path")
    path = (FINAL_DIR / filename).resolve()
    base = FINAL_DIR.resolve()
    if not path.is_relative_to(base):
        raise HTTPException(400, "Invalid path")
    if not path.is_file():
        raise HTTPException(404, "Not found")
    return FileResponse(path)


def _settings_response() -> dict:
    layout = read_layout_settings()
    display = read_display_info()
    return {
        "layout": {key: layout[key] for key in ("grid", "gap", "background")},
        "behaviour": {
            key: layout[key]
            for key in (
                "sleep_delay_s",
                "change_interval_s",
                "change_count",
                "sensitivity",
            )
        },
        "display": display,
        "options": layout_options(display["width"], display["height"], layout["gap"]),
    }


@app.get("/api/settings")
def get_settings() -> dict:
    return _settings_response()


@app.put("/api/settings")
def put_settings(payload: dict) -> dict:
    settings = validate_layout_payload(payload)
    write_layout_settings(settings)
    return _settings_response()


@app.post("/api/code/request")
def request_code(payload: dict) -> dict:
    action = payload.get("action")
    if not isinstance(action, str) or action not in ("shutdown", "restart"):
        raise HTTPException(400, "Invalid action")

    issued_at = time.time()
    code = f"{secrets.randbelow(10000):04d}"
    display_data = {
        "code": code,
        "action": action,
        "issued_at": issued_at,
        "display_until": issued_at + CODE_DISPLAY_SECONDS,
        "expires_at": issued_at + CODE_TTL_SECONDS,
    }
    with _code_lock:
        _write_display_code(display_data)
        _active_code.clear()
        _active_code.update(
            {
                "code": code,
                "action": action,
                "expires_at": display_data["expires_at"],
                "attempts": 0,
            }
        )
    # The code proves presence at the frame, so it may only travel to the display.
    return {
        "requested": True,
        "display_seconds": CODE_DISPLAY_SECONDS,
        "ttl_seconds": CODE_TTL_SECONDS,
    }


@app.post("/api/power")
def power(payload: dict) -> dict:
    action = payload.get("action")
    if not isinstance(action, str) or action not in ("shutdown", "restart"):
        raise HTTPException(400, "Invalid action")
    _consume_code(action, payload.get("code"))

    # Privilege comes from the polkit rule installed by deploy/install.sh (SPEC D16),
    # not from sudo.
    timer = threading.Timer(1.5, _run_power_command, args=(action,))
    timer.start()
    return {"action": action, "scheduled": True}


@app.delete("/api/photos/{name}")
def delete_photo(name: str) -> dict:
    # Validate first so a mistyped name never costs the user a trip to the frame.
    if name.startswith(".") or not FILENAME_RE.match(name):
        raise HTTPException(400, "Invalid path")
    candidate = FINAL_DIR / name
    path = candidate.resolve()
    base = FINAL_DIR.resolve()
    if not path.is_relative_to(base):
        raise HTTPException(400, "Invalid path")
    if not path.is_file():
        raise HTTPException(404, "Not found")
    candidate.unlink()
    return {"ok": True, "deleted": name}


def _read_upload_id_ledger() -> dict[str, dict[str, str]]:
    ledger_path = FINAL_DIR / UPLOAD_ID_LEDGER_FILENAME
    try:
        raw = json.loads(ledger_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("Could not read upload ID ledger %s: %s", ledger_path, exc)
        return {}

    if not isinstance(raw, dict):
        logger.warning("Ignoring invalid upload ID ledger %s", ledger_path)
        return {}
    return {
        upload_id: entry
        for upload_id, entry in raw.items()
        if isinstance(upload_id, str)
        and isinstance(entry, dict)
        and isinstance(entry.get("original"), str)
        and isinstance(entry.get("saved_as"), str)
    }


def _retain_upload_id_lock(upload_id: str) -> asyncio.Lock:
    with _upload_id_locks_guard:
        entry = _upload_id_locks.get(upload_id)
        if entry is None:
            lock = asyncio.Lock()
            references = 0
        else:
            lock, references = entry
        _upload_id_locks[upload_id] = (lock, references + 1)
        return lock


def _release_upload_id_lock(upload_id: str, lock: asyncio.Lock) -> None:
    with _upload_id_locks_guard:
        entry = _upload_id_locks.get(upload_id)
        if entry is None or entry[0] is not lock:
            return
        if entry[1] == 1:
            del _upload_id_locks[upload_id]
        else:
            _upload_id_locks[upload_id] = (lock, entry[1] - 1)


def _write_upload_id_ledger(ledger: dict[str, dict[str, str]]) -> None:
    FINAL_DIR.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(
        prefix=".upload-ids-", suffix=".tmp", dir=FINAL_DIR
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            json.dump(ledger, output, ensure_ascii=False, separators=(",", ":"))
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, FINAL_DIR / UPLOAD_ID_LEDGER_FILENAME)
    finally:
        temporary.unlink(missing_ok=True)


def _remember_upload_id(upload_id: str, saved_entry: dict[str, str]) -> None:
    with _upload_id_ledger_lock:
        ledger = _read_upload_id_ledger()
        ledger.pop(upload_id, None)
        ledger[upload_id] = saved_entry
        while len(ledger) > MAX_UPLOAD_IDS:
            del ledger[next(iter(ledger))]
        _write_upload_id_ledger(ledger)


def _create_upload_temporary(directory: Path) -> Path:
    fd, temporary_name = tempfile.mkstemp(prefix=".upload-", dir=directory)
    os.close(fd)
    temporary = Path(temporary_name)
    temporary.unlink()
    return temporary


async def _save_uploads(files: list[UploadFile]) -> dict:
    # Reject hidden and AppleDouble names before anything reaches the disk.
    for upload_file in files:
        candidate = _sanitize_filename(upload_file.filename or "upload")
        if candidate.startswith("."):
            raise HTTPException(400, "Hidden file names are not accepted")

    await run_in_threadpool(UPLOAD_DIR.mkdir, parents=True, exist_ok=True)
    saved: list[dict] = []
    total = 0
    for upload_file in files:
        orig_name = upload_file.filename or "upload"
        clean_name = _sanitize_filename(orig_name)
        suffix = Path(clean_name).suffix.lower()
        temporary = await run_in_threadpool(_create_upload_temporary, UPLOAD_DIR)
        converted_temporary: Optional[Path] = None
        optimized_temporary: Optional[Path] = None
        try:
            total += await _stream_upload(
                upload_file, temporary, MAX_TOTAL_BYTES - total
            )
            if suffix in HEIC_SUFFIXES:
                converted_temporary = temporary.with_suffix(".jpg")
                await run_in_threadpool(
                    _convert_heif, temporary, converted_temporary, orig_name
                )
                image_source = converted_temporary
            else:
                image_source = temporary
            optimized_temporary, output_suffix = await run_in_threadpool(
                _optimize_image, image_source, temporary, orig_name
            )
            out_path = await run_in_threadpool(
                _publish_file,
                optimized_temporary,
                f"{Path(clean_name).stem}{output_suffix}",
            )
            saved.append({"original": orig_name, "saved_as": out_path.name})
        finally:
            await run_in_threadpool(temporary.unlink, missing_ok=True)
            if converted_temporary is not None:
                await run_in_threadpool(converted_temporary.unlink, missing_ok=True)
            if optimized_temporary is not None:
                await run_in_threadpool(optimized_temporary.unlink, missing_ok=True)

    return {"ok": True, "count": len(saved), "saved": saved}


@app.post("/upload")
async def upload(
    files: list[UploadFile] = File(...),
    x_upload_id: Optional[str] = Header(default=None, alias="X-Upload-Id"),
):
    if not files:
        raise HTTPException(400, "No files provided")
    if len(files) > MAX_FILES_PER_REQUEST:
        raise HTTPException(413, f"Too many files (max {MAX_FILES_PER_REQUEST})")

    if x_upload_id is None:
        return await _save_uploads(files)

    upload_id = x_upload_id.strip()
    if not upload_id or len(upload_id) > 200:
        raise HTTPException(400, "Invalid X-Upload-Id")
    if len(files) != 1:
        raise HTTPException(400, "X-Upload-Id requires exactly one file per request")

    # The browser sends one photo per request. Serialize id-bearing requests so
    # simultaneous retries cannot both publish before either writes the ledger.
    lock = _retain_upload_id_lock(upload_id)
    try:
        async with lock:
            existing = (await run_in_threadpool(_read_upload_id_ledger)).get(upload_id)
            if existing is not None:
                await files[0].close()
                return {
                    "ok": True,
                    "count": 1,
                    "saved": [existing],
                    "duplicate": True,
                }

            result = await _save_uploads(files)
            try:
                await run_in_threadpool(
                    _remember_upload_id, upload_id, result["saved"][0]
                )
            except OSError:
                # Do not leave an untracked published file that a retry could duplicate.
                saved_path = FINAL_DIR / result["saved"][0]["saved_as"]
                await run_in_threadpool(saved_path.unlink, missing_ok=True)
                raise
            return result
    finally:
        _release_upload_id_lock(upload_id, lock)


def main(argv: Optional[list[str]] = None) -> None:
    parser = argparse.ArgumentParser(
        prog="photo-drop",
        description="LAN Photo Drop — mobile-first photo upload server.",
    )
    parser.add_argument(
        "--final-dir",
        default=None,
        help=(
            f"Directory for completed photos. "
            f"Default: {DEFAULT_FINAL_DIR}, or ${FINAL_ENV_VAR} if set."
        ),
    )
    parser.add_argument(
        "--upload-dir",
        default=None,
        help=(
            f"Directory to save uploaded photos. "
            f"Default: {DEFAULT_UPLOAD_DIR}, or ${UPLOAD_ENV_VAR} if set."
        ),
    )
    parser.add_argument(
        "--host",
        default=DEFAULT_HOST,
        help=f"Bind host (default: {DEFAULT_HOST}).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PORT,
        help=f"Bind port (default: {DEFAULT_PORT}).",
    )
    args = parser.parse_args(argv)

    global UPLOAD_DIR, FINAL_DIR, _cli_upload_dir_set, _cli_final_dir_set
    if args.upload_dir is not None:
        UPLOAD_DIR = _resolve_upload_dir(args.upload_dir)
        _cli_upload_dir_set = True
    if args.final_dir is not None:
        FINAL_DIR = _resolve_final_dir(args.final_dir)
        _cli_final_dir_set = True

    import uvicorn
    # Keep pooled sockets alive long enough to avoid resets between sequential photo
    # uploads, while keeping idle connections short-lived on the access point.
    uvicorn.run(
        app,
        host=args.host,
        port=args.port,
        timeout_keep_alive=DEFAULT_TIMEOUT_KEEP_ALIVE,
    )


if __name__ == "__main__":
    main(sys.argv[1:])
