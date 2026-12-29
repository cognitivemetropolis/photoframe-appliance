# LAN Photo Drop

Mobile-first web app for uploading photos from iPhone / Android phones to a Raspberry Pi on the local network. No internet, no auth, no database.

## Features

- Gallery picker — select up to **20 photos** per batch from your phone's photo library
- Live upload progress bar
- Automatic HEIC conversion and mosaic-oriented JPEG/PNG optimization
- Thumbnail gallery of recent uploads, auto-refreshing every 5s
- Server caps: 20 files per request, 500 MB total, streamed in 1 MB chunks
- LAN-only, zero auth

## Stack

- **Backend:** FastAPI + uvicorn
- **Frontend:** Vanilla HTML + CSS + JS (no build step)
- **Storage:** Private staging in `~/.cache/photo-drop`, completed files in `~/Pictures`
- **Image processing:** `heif-convert` from Debian's `libheif-examples`

## Raspberry Pi appliance setup

The appliance runs as the ordinary login account that provisioned it (default
`timpatrick`), from a clone of this repository, with a virtualenv in `.venv/` at
the repository root. For a fresh Raspberry Pi 3 A+ on Debian 13, provision the OS
from the repository root:

```bash
sudo ./system/provision-os.sh
```

This idempotent provisioning step installs the apt packages, creates the virtualenv,
installs `photoapp/requirements.txt` and `pir/requirements.txt` into it, and enables
I2C. Then render and install the managed files and enable the three systemd units:
`photo-drop` (this web app), `photo-mosaic` (the kiosk), and `photo-pir` (the
presence sensor):

```bash
sudo ./deploy/install.sh
```

The app is started by systemd. Memory limits are set in the unit files under
`deploy/`. See [`docs/BUILD-A-FRAME.md`](../docs/BUILD-A-FRAME.md) for the
end-to-end build guide and [`docs/DEPLOY.md`](../docs/DEPLOY.md) for day-to-day
operation.

On any phone or laptop on the same network, open:

```
http://<pi-ip>
```

Find the Pi's IP with `hostname -I | awk '{print $1}'`.

Useful service commands:

```bash
systemctl status photo-drop
journalctl -u photo-drop -f
sudo systemctl restart photo-drop
```

## Manual development setup

`requirements.txt` is used by appliance provisioning and is also available for
development on non-Pi systems.

```bash
python -m pip install -r requirements.txt
python app.py
```

## Configuration

The staging and completed-photo directories are independently configurable.
The staging-directory precedence is:

1. **CLI flag:** `--upload-dir PATH`
2. **Environment variable:** `PHOTO_DROP_UPLOAD_DIR`
3. **Default:** `~/.cache/photo-drop`

The completed-photo directory uses `--final-dir`, then
`PHOTO_DROP_FINAL_DIR`, then `~/Pictures`.

### Examples

```bash
# Custom staging and destination directories
python app.py --upload-dir /var/tmp/photo-drop --final-dir ~/Pictures

# Custom directory via env var (works with `uvicorn app:app` too)
PHOTO_DROP_UPLOAD_DIR=/mnt/photos uvicorn app:app --host 0.0.0.0 --port 8080  # local development; appliance uses port 80 with CAP_NET_BIND_SERVICE

# All CLI flags
python app.py --upload-dir /srv/photo-staging --final-dir ~/Pictures --host 0.0.0.0 --port 9090
```

### CLI reference

| Flag | Default | Purpose |
|---|---|---|
| `--upload-dir` | `~/.cache/photo-drop` (or `$PHOTO_DROP_UPLOAD_DIR`) | Private staging and conversion directory |
| `--final-dir` | `~/Pictures` (or `$PHOTO_DROP_FINAL_DIR`) | Destination for completed photos |
| `--host` | `0.0.0.0` | Bind host |
| `--port` | `80` | Bind port |

The systemd service stages files in `~/.cache/photo-drop` by default and publishes
completed photos to `~/Pictures`. The staging directory can be changed with
`--upload-dir` or `PHOTO_DROP_UPLOAD_DIR`.

## Run as a production-like server

```bash
uvicorn app:app --host 0.0.0.0 --port 80
```

You can still set the upload directory via env var:

```bash
PHOTO_DROP_UPLOAD_DIR=/srv/photos uvicorn app:app --host 0.0.0.0 --port 80
```

## Tests

```bash
pytest
```

Tests use a temporary uploads directory and do not write to your photo library.

## Project layout

```
.
├── app.py                 # FastAPI backend
├── static/                # Mobile frontend
│   ├── index.html
│   ├── style.css
│   └── app.js
├── tests/
│   └── test_app.py
├── requirements.txt
├── pytest.ini
└── README.md
```

## API

| Method | Path | Purpose |
|---|---|---|
| GET | `/` | Mobile web app |
| POST | `/upload` | multipart `files=...`, max 20 files, max 500 MB total. Images are resized to at most 1920 px and optimized as JPEG/PNG to at most 500 KiB each. |
| GET | `/uploads` | JSON list of recent uploads (newest first) |
| GET | `/files/{filename}` | Serve a completed image |

## Notes / deviations from the original design doc

- The original spec used `capture="environment"` on the file input, which forces the phone to open the camera directly. This app uses a **gallery picker** instead — users choose from existing photos. The camera is still available inside the OS photo picker if they want it.
- The original spec listed `GET /uploads/{date}/{filename}` as the image-serving endpoint. Completed files are now flat in `~/Pictures`, so image serving is at `GET /files/{filename}`.

## Memory behavior

The server never loads a complete upload batch into Python memory. Each file is
copied into private staging in 1 MB chunks, and one file is completed before the
next begins. Images are decoded and optimized one at a time; oversized or
pathological pixel dimensions are rejected. HEIC decoding runs in the separate
`heif-convert` process. Only
after upload or conversion succeeds is the result atomically published into
`~/Pictures`; temporary inputs and outputs are removed after success or failure.
