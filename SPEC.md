# Photo Frame — Integration Spec

Three independent programs that share one directory and one screen. This
document is the contract between them. Code may change; these decisions may not
change silently.

## 1. The system

A Raspberry Pi 3 A+ (512 MB RAM, one HDMI output) driving a monitor on a wall.
It behaves like a digital photo frame:

- **photoapp** — phones on the LAN upload photos at `http://<pi>:8080`.
- **mosaic** — a full-screen PyQt5 kiosk shows a grid of photos that slowly
  rotates a few tiles at a time.
- **pir** — an STHS34PF80 IR presence sensor (or a GPIO PIR) wakes the display
  when someone is near and blanks it after a delay when they leave.

The three processes never call each other. They are joined only by a directory
and by the display.

```
   phone ──HTTP 8080──► photoapp ──publishes──►  PHOTO_FRAME_DIR
                                                      │
                                                      │ recursive scan, 5 s
                                                      ▼
                                                   mosaic ──draws──► HDMI
                                                                       ▲
   person ──IR──► pir ──────────display power on/off───────────────────┘
```

## 2. Decisions

**D1 — One photo directory.** `PHOTO_FRAME_DIR` is the single source of truth.
Both the upload service and the mosaic read it. It is set once in
`/etc/default/photo-frame`; both systemd units inherit it. No program may
hardcode `~/Pictures` when the variable is available.

**D2 — photoapp owns writes, nobody else does.** Editing, deleting, or
renaming files in the photo directory from another component is out of scope
until a management feature is specified. The mosaic treats the directory as
read-only.

**D3 — The mosaic never exits on an empty or unreadable directory.** It shows
a "waiting for photos" panel and keeps scanning. First boot before any upload
must look like a working frame, not a crash. (The original called
`sys.exit(1)`; systemd would have restart-looped it.)

**D4 — pir owns display power and nothing else.** It does not know about
photos, playlists, or the mosaic process. It does not restart or signal the
mosaic.

**D5 — Display control is verified, not assumed.** Turning a wlroots output
off and on again can leave it enabled with no mode. On wake the driver
re-applies the mode it captured at startup and logs a warning if the output
does not come back matching. `pir_monitor.py --display-probe` must print the
detected session type, the exact commands it will run, and the current output
state, so this can be diagnosed on the Pi without reading source.

**D6 — Decode at display size.** The mosaic asks `QImageReader` for a scaled
image rather than decoding full-resolution photos and shrinking them. On a
1.4 GHz A53 this is the difference between a smooth refresh and visible stalls.

**D7 — The display policy is a pure function of time and presence.** All
wake/sleep decisions live in `DisplayPolicy`, which never runs a command and
never reads the clock itself — callers pass `now`. This is what makes it
testable without hardware.

**D8 — Nothing requires a database, a build step, or internet access.** The
mosaic is PyQt5, not a browser. The uploader is Python + vanilla JS.

## 3. Interfaces

### 3.1 `PHOTO_FRAME_DIR`

| Property | Value |
|---|---|
| Default | `/home/<desktop-user>/Pictures` |
| Set in | `/etc/default/photo-frame`, sourced by all units |
| Written by | photoapp (atomically, then `os.replace`) |
| Read by | photoapp (gallery listing), mosaic (recursive scan) |
| Content | flat, no dated subfolders; images ≤ 1920 px, ≤ 500 KiB |

### 3.2 `pir/pir_monitor.py`

```python
class DisplayAction(enum.Enum):
    WAKE = "wake"
    SLEEP = "sleep"

class DisplayPolicy:
    def __init__(self, sleep_delay: float, enabled: bool = True) -> None: ...
    @property
    def awake(self) -> bool: ...

    def on_presence(self, detected: bool, now: float) -> DisplayAction | None: ...
    def on_activity(self, now: float) -> DisplayAction | None: ...   # keyboard
    def tick(self, now: float) -> DisplayAction | None: ...
```

Required behaviour:

1. `enabled=False` returns `None` from every method, always.
2. First `on_presence(True, now)` returns `WAKE`; subsequent calls while awake
   return `None` (no duplicate commands).
3. `on_presence(True, ...)` while awake cancels any pending sleep deadline.
4. `on_presence(False, now)` with `sleep_delay > 0` schedules sleep at
   `now + sleep_delay` and returns `None`.
5. `tick(now)` returns `SLEEP` exactly once, when `now >= deadline`; later
   ticks return `None` until the next wake.
6. `on_presence(False, now)` with `sleep_delay <= 0` returns `SLEEP` immediately
   if awake, else `None`.
7. `on_activity(now)` returns `WAKE` if asleep, otherwise `None`, and always
   arms a `now + sleep_delay` deadline when `sleep_delay > 0`.
8. A `SLEEP` before any `WAKE` (e.g. startup with nobody present) is allowed
   and idempotent — the driver may skip the command if the display is already
   known off.

```python
def parse_wlr_output(text: str, output_name: str) -> tuple[bool, str | None]:
    """Return (enabled, mode) for one output from `wlr-randr --json`."""
```
Parses the JSON document, tolerates a missing output by returning
`(False, None)`, and returns the mode as `"WxH"` (e.g. `"1280x720"`) or `None`
when the output is disabled or reports no mode. The active mode is read from
`current_mode` when present, otherwise from the `modes` entry flagged
`current: true`, because the wlr-randr shipped on Debian 13 only provides the
latter.


### 3.3 `mosaic/mosaic.py`

```python
def find_images(image_dir: Path) -> list[Path]        # recursive, sorted, skips dotfiles
def best_grid(n, width, height, gap, min_tile_size) -> tuple[rows, cols, cells, tw, th]
def plan_rescan(old_files, new_files, slot_paths, total_cells, rng) -> list[tuple[int, Path]]
    """Slot assignments to apply after a directory rescan."""
```

`plan_rescan` rules:

1. Slots currently holding a removed file are reassigned first.
2. Newly added files are shown immediately, one per reassigned slot.
3. If more slots need filling than there are new files, fill them with random
   picks from `new_files` — never from removed paths.
4. If nothing changed, return an empty list (caller does not redraw).

### 3.4 `photoapp/app.py`

- `POST /upload` rejects any filename starting with `.` (this includes macOS
  `._` AppleDouble files) with HTTP 400, before writing anything to disk.
- `GET /uploads` lists only files whose suffix is a supported image type, and
  never lists hidden files as a stale artifact of the old behaviour.
- `GET /files/{name}` still rejects any path that escapes the photo directory.

### 3.5 systemd units (in `deploy/`)

| Unit | User | Start | Notes |
|---|---|---|---|
| `photo-drop.service` | `photo-drop` | network-online | port 8080, `MemoryHigh=250M`/`MemoryMax=400M` |
| `photo-frame-mosaic.service` | desktop user | graphical.target | `Restart=always`, 10 s backoff |
| `pir-monitor.service` | desktop user | graphical.target | needs the compositor's Wayland socket |

The mosaic and pir services run as the *desktop user*, because they need that
session's `WAYLAND_DISPLAY`/`XDG_RUNTIME_DIR`. Running them as `photo-drop` or
as a system user cannot reach the compositor.

## 4. Resource budget (Pi 3 A+, 512 MB)

| Component | Idle | Peak |
|---|---|---|
| photoapp | ~60 MB | ~250 MB during one 48 MP HEIC convert |
| mosaic (100 tiles, 160×90 each) | ~70 MB | ~120 MB during a rescan |
| pir | ~25 MB | ~25 MB |

`MemoryMax=600M` on the old photo-drop unit could never be reached — the kernel
OOM killer fires first on a 512 MB board. Limits must sit below the physical
total or they are decoration.

## 5. Out of scope until separately specified

- Photo management (delete, rotate, cull, albums, ordering).
- Any web UI for the frame itself.
- Original-file retention (uploads keep only the optimized derivative).
- Multi-display, audio, or motion-triggered video.
