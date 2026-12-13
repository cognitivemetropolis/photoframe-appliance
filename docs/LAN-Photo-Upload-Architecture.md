# LAN Photo Upload App — Architecture Document

**Superseded in part (2026-12-13):** the appliance now serves its own wifi access point (`PhotoFrame`, 192.168.50.1) instead of joining a LAN, and the uploader listens on port 80. Everything here about the upload flow, the directory hand-off and the three-process split still holds; the port and network assumptions do not.

**Author:** CogtropolisBot  
**Date:** 2026-08-01  
**Status:** Design Phase

---

## 1. Overview

A lightweight, mobile-first web application for uploading photos from iPhone or Android devices over the local network. No internet access required — operates entirely within the LAN. No authentication, no TLS, no database. Designed for simplicity and zero-config operation.

---

## 2. Problem Statement

**Need:** Users on mobile phones (iOS/Android) need to upload photos to a central device on the same local network.

**Constraints:**
- LAN-only — no external DNS, routing, or security concerns
- Mobile-first — must work well on small screens with touch input
- Lightweight — minimal dependencies, simple to set up and tear down
- No persistent storage beyond the filesystem (no database)
- No user management or authentication
- Single-device deployment (Raspberry Pi 5 in the current environment)

---

## 3. Architecture

### 3.1 Deployment Diagram

```
┌─────────────────────────────────────────────────────────┐
│                        LAN                              │
│                                                         │
│  ┌──────────────┐         ┌──────────────────────────┐  │
│  │ iPhone       │         │ RPi 5                    │  │
│  │ Safari       │  HTTP   │ ┌──────────────────────┐ │  │
│  │              │ ──────→ │ │ FastAPI (uvicorn)    │ │  │
│  │  or          │         │ │ Port 8080             │ │  │
│  │              │ ←────── │ │                       │ │  │
│  │ Android      │  HTML   │ │ ┌──────────────────┐  │ │  │
│  │ Chrome       │  + JS   │ │ │ uploads/         │  │ │  │
│  └──────────────┘         │ │ │ └── YYYY-MM-DD/  │  │ │  │
│                           │ │ │     ├── photo.jpg │  │ │  │
│                           │ │ │     └── photo2.jpg│  │ │  │
│                           │ │ └──────────────────┘  │ │  │
│                           │ └──────────────────────┘  │  │
│                           └──────────────────────────┘  │
└─────────────────────────────────────────────────────────┘
```

### 3.2 Component Architecture

| Layer | Technology | Purpose |
|---|---|---|
| **Frontend** | HTML5 + CSS + Vanilla JS | Mobile-optimized single-page app served by the backend |
| **Backend** | Python FastAPI | HTTP server, file upload handling |
| **ASGI Server** | Uvicorn | Production-grade Python ASGI server (single process) |
| **Storage** | Local filesystem | Dated subdirectories under `./uploads/` |

### 3.3 Data Flow

```
User opens http://<pi-ip>:8080 on phone
    │
    ▼
FastAPI serves HTML page (GET /)
    │
    ▼
User taps file input → Phone camera opens
    │
    ▼
User snaps photo(s) → Preview displayed
    │
    ▼
User taps Upload button
    │
    ▼
POST /upload with multipart/form-data
    │
    ▼
FastAPI receives files → Saves to uploads/<date>/
    │
    ▼
Success response → UI shows "✅ Done!"
```

---

## 4. Technology Decision Matrix

### 4.1 Backend Framework

| Option | Lines of Code | Dependencies | Python Version | Notes |
|---|---|---|---|---|
| **FastAPI** ✅ | ~50 | `fastapi`, `uvicorn`, `python-multipart` | 3.8+ | Async, clean file handling, auto-docs. Best fit. |
| Flask | ~60 | `flask` | 3.8+ | Sync-only, more boilerplate for file uploads |
| Node/Express | ~60 | `express`, `multer` | N/A | Works well but adds Node dependency |
| Go | ~80 | None (stdlib) | N/A | Single binary, but more verbose |
| PHP | ~30 | Apache/nginx | N/A | Requires full web server setup — overkill |
| Python http.server | ~40 | stdlib | 3.x | No multipart form parsing built-in — need workarounds |

**Decision:** FastAPI. Python is already installed, async I/O handles concurrent uploads well, and `UploadFile` gives clean streaming file handling.

### 4.2 Mobile Camera Access

The standard browser API for camera access is used — no native app required:

```html
<input type="file" accept="image/*" capture="environment" multiple>
```

- `accept="image/*"` — restricts picker to images
- `capture="environment"` — on mobile, opens the rear camera directly
- `multiple` — allows batch upload

### 4.3 Existing Solutions Considered

| Solution | Verdict | Reason |
|---|---|---|
| **linx-server** | Overkill | Needs config, binary download, CLI setup |
| **filebrowser** | Overkill | Full file manager, auth, DB |
| **picsur** | Overkill | Docker, database, user system |
| **Nextcloud** | Massive overkill | Full cloud platform |
| **Immich** | Massive overkill | Full photo management suite |

**Verdict:** None of the existing solutions justify their complexity for a simple LAN photo drop. Custom FastAPI is genuinely simpler.

---

## 5. API Surface

| Method | Path | Request | Response | Notes |
|---|---|---|---|---|
| GET | `/` | — | HTML page | Serves the mobile web app |
| POST | `/upload` | `multipart/form-data` with field `files` | `{"ok": true, "count": N}` | Accepts one or more files |
| GET | `/uploads/{date}/{filename}` | — | Image bytes | Serves uploaded images for thumbnail display (optional, nice-to-have) |

---

## 6. Storage Layout

```
./uploads/
├── 2026-08-01/
│   ├── IMG_1234.jpg
│   └── IMG_1235.jpg
├── 2026-08-02/
│   └── IMG_1240.jpg
└── ...
```

Each day's uploads go in a dated folder. No cleanup logic needed for POC — files persist until manually archived.

---

## 7. Implementation (Reference)

### 7.1 Dependencies

```bash
pip install fastapi uvicorn python-multipart
```

### 7.2 Core Application

```python
from fastapi import FastAPI, UploadFile
from fastapi.responses import HTMLResponse
from datetime import date
from pathlib import Path

app = FastAPI()
UPLOAD_DIR = Path("uploads")
UPLOAD_DIR.mkdir(exist_ok=True)

MOBILE_HTML = """<!DOCTYPE html>
<html>
<head>
<meta name="viewport" content="width=device-width,initial-scale=1.0">
<title>Photo Drop</title>
<style>
*{box-sizing:border-box;margin:0;padding:0;font-family:system-ui}
body{padding:16px;max-width:600px;margin:0 auto}
h1{font-size:1.5em;margin-bottom:16px}
input[type=file]{display:block;width:100%;padding:12px;margin-bottom:8px;
  border:2px dashed #ccc;border-radius:8px}
button{width:100%;padding:14px;background:#007aff;color:white;border:none;
  border-radius:8px;font-size:1.1em;cursor:pointer}
button:disabled{opacity:.5;cursor:default}
#preview{display:grid;grid-template-columns:repeat(3,1fr);gap:8px;margin-top:16px}
#preview img{width:100%;border-radius:4px;aspect-ratio:1;object-fit:cover}
</style>
</head>
<body>
<h1>Photo Drop</h1>
<input type="file" id="picker" accept="image/*" capture="environment" multiple>
<button id="btn" onclick="upload()" disabled>Upload</button>
<div id="preview"></div>
<script>
const picker=document.getElementById('picker');
const btn=document.getElementById('btn');
const prev=document.getElementById('preview');
picker.onchange=()=>{
  btn.disabled=!picker.files.length;
  prev.innerHTML='';
  for(const f of picker.files){
    const img=document.createElement('img');
    img.src=URL.createObjectURL(f);
    prev.appendChild(img);
  }
};
async function upload(){
  btn.disabled=true;btn.textContent='Uploading...';
  const fd=new FormData();
  for(const f of picker.files)fd.append('files',f);
  const r=await fetch('/upload',{method:'POST',body:fd});
  if(r.ok){
    btn.textContent='Done!';
    picker.value='';prev.innerHTML='';
    setTimeout(()=>{btn.textContent='Upload';btn.disabled=false},2000);
  }
}
</script>
</body>
</html>"""

@app.get("/")
async def root():
    return HTMLResponse(MOBILE_HTML)

@app.post("/upload")
async def upload(files: list[UploadFile]):
    today = UPLOAD_DIR / str(date.today())
    today.mkdir(exist_ok=True)
    for f in files:
        content = await f.read()
        (today / f.filename).write_bytes(content)
    return {"ok": True, "count": len(files)}
```

### 7.3 Launch

```bash
# Development / POC
python app.py

# Or directly with uvicorn (recommended for production-like testing)
uvicorn app:app --host 0.0.0.0 --port 8080
```

### 7.4 Access

On any phone or laptop on the LAN:
```
http://192.168.1.XXX:8080
```

Find the Pi's IP with:
```bash
hostname -I | awk '{print $1}'
```

---

## 8. Deployment Notes

### 8.1 Auto-Start (Systemd)

For persistent operation, create a systemd service:

```ini
[Unit]
Description=Photo Upload App
After=network.target

[Service]
Type=simple
User=timpatrick
WorkingDirectory=/home/timpatrick/photo-upload
ExecStart=/usr/bin/python3 -m uvicorn app:app --host 0.0.0.0 --port 8080
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

### 8.2 Resource Usage (Estimated)

| Resource | Estimate |
|---|---|
| RAM | ~50-100 MB idle, ~150 MB under load |
| CPU | Negligible at rest, brief spikes during upload |
| Disk | Variable (depends on photo volume) |
| Port | 8080 (TCP) |

---

## 9. Future Enhancements (If Needed)

| Feature | Complexity | When to Add |
|---|---|---|
| Thumbnail gallery serving (`GET /uploads`) | Low | After POC, if users want to browse |
| Auto-cleanup old uploads (cron job, N-day TTL) | Low | If disk space is a concern |
| Simple PIN/password gate | Low | If LAN isolation isn't enough |
| Auto-start on boot (systemd) | Low | When moving to permanent deployment |
| Progress bar during upload | Medium | If large batches are common |
| HEIC → JPEG conversion on server | Medium | If iPhone HEIC files are problematic |
| Resize/compress on server | Medium | If storage is constrained |
| WebSocket live gallery (new uploads appear in real-time) | Medium | For event/party photo collection use case |

---

## 10. Decision Log

| Date | Decision | Rationale |
|---|---|---|
| 2026-08-01 | Python FastAPI over Node/Go/PHP | Python already installed, simplest code, async I/O |
| 2026-08-01 | Vanilla HTML+JS frontend (no framework) | Single page, minimal dependencies, no build step |
| 2026-08-01 | Filesystem storage (no database) | Zero infrastructure, one less thing to manage |
| 2026-08-01 | Dated subdirectories | Simple organization, natural time-based browsing |
| 2026-08-01 | Port 8080 (no reverse proxy) | No need for nginx/Caddy for a single-device LAN app |

---

*Architected by CogtropolisBot for Tim Patrick. 2026-08-01.*