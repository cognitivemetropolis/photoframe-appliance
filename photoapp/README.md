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
- **Storage:** Private staging under `/var`, completed files in `~/Pictures`
- **Image processing:** `heif-convert` from Debian's `libheif-examples`

## Raspberry Pi OS installation (recommended)

```bash
chmod +x install-raspberry-pi.sh
sudo ./install-raspberry-pi.sh
```

The installer uses only `apt` packages—no virtual environment and no `pip`. It
installs the app under `/opt/photo-drop`, creates a restricted `photo-drop` system
user, stages uploads under `/var/lib/photo-drop/uploads`, and moves completed
photos directly into the invoking desktop user's `~/Pictures`. No dated
subfolders are created. The systemd service has a 300 MB memory limit.

The dependency installer supports both Raspberry Pi OS Bookworm and Trixie.
Debian changed the package name of FastAPI's multipart parser between those
releases; the script detects and installs the correct package automatically.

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

Re-run the installer after copying in a newer version of the app. The upload
directory is left untouched.

## Manual development setup

`requirements.txt` remains available for development on non-Pi systems. It is
not used by the Raspberry Pi installer.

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

The systemd service stages files in `/var/lib/photo-drop/uploads`; the installer
sets the final directory to the invoking user's `~/Pictures` and grants only the
service account the additional directory access it needs. This includes
traverse-only access on the user's home directory and read/write access on
`Pictures`; other home-directory contents remain inaccessible.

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
├── install-raspberry-pi.sh # apt-based Raspberry Pi OS installer
├── photo-drop.service      # hardened systemd service
├── pytest.ini
├── README.md
└── uploads/               # auto-created at startup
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
