# Photo Frame — Integration Spec

Three independent programs that share one directory and one screen. This
document is the contract between them. Code may change; these decisions may not
change silently.

## 1. The system

A Raspberry Pi 3 A+ (512 MB RAM, one HDMI output) driving a monitor on a wall.
It behaves like a digital photo frame:

- **photoapp** — phones on the frame's own wifi upload photos at `http://192.168.50.1`.
- **mosaic** — a full-screen PyQt5 kiosk shows a grid of photos that slowly
  rotates a few tiles at a time.
- **pir** — an STHS34PF80 IR presence sensor (or a GPIO PIR) wakes the display
  when someone is near and blanks it after a delay when they leave.

The three processes never call each other. They are joined only by a directory
and by the display.

```
   phone ──HTTP 80──► photoapp ──publishes──►  PHOTO_FRAME_DIR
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

**D2 — photoapp owns writes, nobody else does.** Uploading, deleting, and
renaming files in the photo directory is owned by photoapp, exposed through its
HTTP surface. No other component writes or removes photos; the mosaic treats the
directory as read-only.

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

**D9 — Layout is shared state in the photo directory, not a command-line flag.**
The chosen layout lives in `$PHOTO_FRAME_DIR/.frame-layout.json`, written only by
photoapp and read by the mosaic on every directory scan:

```json
{"grid": "2x6", "gap": 8, "background": "black"}
```

`grid` is `"auto"` (fit the number of photos), or an explicit `"ROWSxCOLS"` such
as `"3x4"`. The mosaic applies a change within one scan interval, without a
restart. The command-line `--grid` remains the value used when the file does not
exist yet. Writes are atomic (`os.replace`), because a half-written file must not
be readable; a malformed file is ignored with a warning and the previous
behaviour stands.

**D10 — The mosaic publishes the display geometry; photoapp consumes it.**
photoapp cannot open the compositor session, so it cannot ask the display
anything. The mosaic writes `$PHOTO_FRAME_DIR/.frame-display.json` on start and
whenever the output changes:

```json
{"width": 1920, "height": 1080, "updated": "2026-12-09T05:00:00+00:00"}
```

photoapp uses it to propose layouts whose tiles match the real screen. If the
file is missing (mosaic has never run, or the frame is off), the API falls back
to `1920x1080` and says so, rather than inventing a resolution silently.

Two files rather than one: each is written by exactly one process, so no lock is
needed and neither can clobber the other's keys. Both are dotfiles, so
`find_images` already skips them and they never appear as photos.

**D11 — The page and its assets are never cached by the browser.**
iOS Safari kept serving the previous `app.js`/`style.css` after a deploy, so a
new menu with working links looked dead: the HTML was new, the script executing
it was days old. photoapp therefore sends `Cache-Control: no-store` for `/` and
`/index.html`, and `no-cache, must-revalidate` for everything under `/static/`.
The asset URLs also carry a `?v=N` query string, bumped when the files change, so
a phone that cached an old page at least requests a new path. Two mechanisms
because either one alone can be defeated by Safari's aggressive reuse.

**D12 — Uploads are sent one photo per request, and progress is reported per
photo.** iOS Safari fires few or no `upload.progress` events for a single large
multipart body, so with all photos in one request the bar sat still and then
jumped. photoapp's page now posts each photo separately and counts completed
photos plus the bytes of the one in flight, so the percentage is real on every
browser. The cost is one image conversion per request on the Pi, which is the
same total work, and a partial batch still leaves the photos already saved on
disk. The bar holds at 99% while the server converts the image; that is server
time, not transfer.

**D13 — The frame is a dedicated appliance: three systemd units, one account,
journald.** `photo-drop` (uploader), `photo-mosaic` (kiosk) and `photo-pir`
(presence) are all system units running as `timpatrick`, the account lightdm
autologins for the Wayland session. Reasons:

- One account everywhere. The mosaic and the presence monitor can only reach the
  compositor through that user's `/run/user/1000/wayland-0`, so a separate
  `photo-drop` service account would create two owners of one directory tree and a
  permission split with no security gain on a trusted LAN.
- System units, not user units, even for the two that need the desktop session.
  A user unit would need lingering enabled and would sit in a separate manager;
  as system units all three appear under `systemctl status` and land in the same
  journal with a `SyslogIdentifier` apiece. The mosaic waits for the Wayland
  socket instead of assuming it exists, which is what a user unit would otherwise
  buy us.
- Nothing is installed under `/opt` and nothing is copied: the units run the code
  in `/home/timpatrick/PhotoFrame` with `/home/timpatrick/PhotoFrame/.venv`. The
  SD card is imaged, so there is one source of truth and no stale copy to diverge.
- Logging is journald, persistent and capped at 128 MB. The presence monitor also
  keeps a JSONL event stream, because presence history is data to reason about
  later, not diagnostics to read once. The drop-in is `99-photo-frame.conf`, not
  `photo-frame.conf`: Raspberry Pi OS ships
  `/usr/lib/systemd/journald.conf.d/40-rpi-volatile-storage.conf` which sets
  `Storage=volatile`, and drop-ins apply in filename order, so the numeric prefix
  is what makes persistence win instead of relying on letters.
- Unit name, `SyslogIdentifier` and the `journalctl -u` argument are one word for
  each service — `photo-drop`, `photo-mosaic`, `photo-pir`. Naming them apart
  means `journalctl -u photo-mosaic` prints nothing while the logs exist under
  another name, which is a good way to conclude wrongly that a service is silent.
- Configuration lives in `/etc/default/photo-frame`, which every unit sources.
  `User=` cannot be a variable there — systemd does not expand it — so the account
  is written into the units and changing it means editing all three.

**D14 — Behaviour settings live in the same file as the layout, and every process
reads it.** `~/Pictures/.frame-layout.json` gains `sleep_delay_s`,
`change_interval_s`, `change_count` and `sensitivity`. The uploader remains the only
writer (SPEC D9); the mosaic and the presence monitor read the file and apply
changes live without a restart. Command-line flags stay as the defaults used when a
key is absent, so an older settings file keeps working. The filename is kept even
though it now holds more than layout: one file, one writer, no migration.
Ranges are enforced by the uploader: `sleep_delay_s` 0–3600 (0 = never sleep),
`change_interval_s` 5–600, `change_count` 1–64 (clamped to the live tile count by
the mosaic), `sensitivity` one of `off`, `normal`, `wide`, `wide_high`.

**D15 — Destructive actions require a four-digit code shown on the frame.**
Delete, shut down and restart each ask for a 4-digit code. The uploader generates
it, writes it to `~/.cache/photo-frame/display-code.json` (a directory no HTTP
route serves, so the code never travels to the browser), and the mosaic paints it
full screen for 60 seconds. The code is valid 120 seconds, single use, invalidated
by a newer request, and void after five wrong attempts. The proof is physical
presence at the frame, not identity — that is deliberate: it stops an accidental
tap and a passing guest, and it means these actions cannot be done remotely.

**D16 — Power actions go through logind, authorised by one polkit rule.**
`POST /api/power` with `{"action": "shutdown"|"restart"}` validates the code, then
calls `systemctl poweroff`/`reboot` as the unprivileged service user. The privilege
is a polkit rule granting `timpatrick` exactly
`org.freedesktop.login1.power-off` and `org.freedesktop.login1.reboot`, installed by
`deploy/install.sh`. No sudoers entry: that would hand the web process the ability
to manage any unit as root. There is no idle auto-power-off, because a Pi cannot be
woken remotely — only a physical switch brings it back.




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
5. Every scan also re-reads `.frame-layout.json` (D9). A changed grid, gap, or
   background reconfigures the grid and refills the slots; an unreadable or
   malformed file is ignored with a warning and the current layout stands.
6. The mosaic writes `.frame-display.json` (D10) on start and whenever the
   display geometry changes; it does not rewrite it on every scan.

### 3.4 `photoapp/app.py`

- `POST /upload` rejects any filename starting with `.` (this includes macOS
  `._` AppleDouble files) with HTTP 400, before writing anything to disk.
- `GET /uploads` lists only files whose suffix is a supported image type, and
  never lists hidden files as a stale artifact of the old behaviour.
- `GET /files/{name}` still rejects any path that escapes the photo directory.

### 3.5 systemd units (in `deploy/`)

| Unit | User | Start | Notes |
|---|---|---|---|
| `photo-drop.service` | `photo-drop` | network-online | port 80 (CAP_NET_BIND_SERVICE), `MemoryHigh=250M`/`MemoryMax=400M` |
| `photo-frame-mosaic.service` | desktop user | graphical.target | `Restart=always`, 10 s backoff |
| `pir-monitor.service` | desktop user | graphical.target | needs the compositor's Wayland socket |

The mosaic and pir services run as the *desktop user*, because they need that
session's `WAYLAND_DISPLAY`/`XDG_RUNTIME_DIR`. Running them as `photo-drop` or
as a system user cannot reach the compositor.

### 3.6 `photoapp` HTTP surface

`POST /upload`, `GET /uploads` and `GET /files/{name}` keep their current
contract. Three endpoints are new:

| Method | Path | Contract |
|---|---|---|
| `DELETE` | `/api/photos/{name}` | Removes one photo. The name passes the same checks as `/files/{name}`: no dotfiles, no separators, no traversal outside the photo directory. A name that fails the check is `400`; a separator never reaches the route and the router answers `404`; a missing file is `404`. Success → `{"ok": true, "deleted": "<name>"}`. |
| `GET` | `/api/settings` | `{"layout": {"grid", "gap", "background"}, "display": {"width", "height", "source"}, "options": [...]}`. `display.source` is `"mosaic"` when read from `.frame-display.json`, `"assumed"` when not. |
| `PUT` | `/api/settings` | Body `{"grid", "gap", "background"}`. Validates each field, writes `.frame-layout.json` atomically, returns the same shape as `GET`. Invalid input → `400` with a message naming the field. |

`options` is computed from the display geometry and lists candidate layouts:

```json
{"grid": "3x4", "rows": 3, "cols": 4, "cells": 12,
 "tile": {"width": 464, "height": 345}, "aspect": [4, 3], "best_fit": true}
```

Best fit means the tile aspect closest to 4:3 (what the camera produces), among
layouts whose tiles are at least `--min-tile-size` on both sides. `grid: "auto"`
is always offered as one candidate, flagged `best_fit` only when it wins.

Deletion is deliberately photoapp's job (D2): the mosaic only notices the file
disappeared on its next scan, and `plan_rescan` already reassigns the slot.

### 3.7 Web UI

One page, no framework, no build step. A top menu switches three sections:
**Upload**, **Photos**, **Layout**. The active section is in the URL hash so a
reload lands back on it.

- **Photos** — library newest-first, one delete control per photo behind a
  confirmation step. On success the row goes away; on failure the error is
  shown and the row stays.
- **Layout** — shows the detected screen size and whether it came from the
  mosaic or is assumed, lists the candidate layouts with their tile pixels,
  marks the best fit, and offers a custom `ROWSxCOLS` field plus gap and
  background. Saving `PUT`s the settings; the frame changes within one scan
  interval (5 s) without a restart.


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

- Rotating, culling, albums, and ordering photos (deletion is in scope, §3.6).
- Any web UI for the frame itself.
- Original-file retention (uploads keep only the optimized derivative).
- Multi-display, audio, or motion-triggered video.
