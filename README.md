# Photo Frame Appliance

A Raspberry Pi turned into a dedicated photo frame: it shows a live mosaic of photos on
an HDMI panel, is **its own wifi network** with a phone upload page, and sleeps the
screen when nobody is in the room and wakes it when someone walks in.

No cloud, no account, no database, no TLS. One Pi, one directory of photos.

```
   phone                     Raspberry Pi 3 A+ (this repo)
   ┌──────────────┐                 ┌───────────────────────────────┐
   │ joins        │  HTTP :80       │ photo-drop    uploads, gallery │
   │ "PhotoFrame" │ ──────────────▶ │ photo-mosaic  draws the grid   │
   │ 192.168.50.1 │   its own AP    │ photo-pir     presence sensor  │
   └──────────────┘                 └───────────────┬───────────────┘
                                                    │ HDMI
                                               ┌────┴─────┐
                                               │ 1920x1080│
                                               └──────────┘
```

## Hardware: a Raspberry Pi 3 A+ specifically

This is built and tested on a **Pi 3 A+**. It is not a generic "any Raspberry Pi"
project, and two of its design decisions come directly from that board:

- **One wifi radio.** The frame cannot be a wifi client and an access point at the same
  time, so it is a **permanent access point** (`PhotoFrame`), not a member of anyone's
  home network. Its address is always `192.168.50.1`.
- **415 MB of RAM.** The uploader's unit is capped with `MemoryHigh=250M` /
  `MemoryMax=400M` because a single large photo through Pillow peaks near 250 MB on this
  board.
- **No RTC, no ethernet.** With no internet, NTP cannot run, so the clock free-runs
  between boots (systemd persists an approximate clock). An optional DS3231 at I2C `0x68`
  would fix that and does not conflict with the sensor at `0x5A`.

**Do not substitute a bigger or faster board.** The enclosure is designed around this
board's shape, and the sensor sits directly above the SoC in a vented case. A Pi 4 or 5
puts several times more heat into that same airspace, which is precisely what the presence
sensor is compensating against — the measured margin (resting `presence_value` 17, peak 45
during twenty uploads, trip point 120) was earned with the A+ and that ventilation, and a
hotter SoC would erode it. A board with two radios would change the networking decision
entirely as well.

Also needed: an HDMI panel (1920x1080 preferred; the mosaic adapts to whatever is there),
the **STHS34PF80** presence sensor on I2C bus 1 at `0x5A` (optional at runtime — without
it the frame still uploads and shows photos, it just never sleeps or wakes), and
**Raspberry Pi OS 64-bit Desktop, Debian 13 (trixie)** with the Wayland `rpd-labwc`
session, running under an account of your choosing.

## Repository layout

```
photoapp/          FastAPI uploader and gallery
  app.py           POST /upload, GET /files/{name}, /api/settings, DELETE /api/photos/{name},
                   /api/code/request, /api/power
  static/          the phone-facing page: no framework, no build step
  tests/           the suite that covers this layer
  requirements.txt
mosaic/            PyQt5 kiosk: paints the grid, the four-digit code, and the guest QR
pir/               STHS34PF80 presence monitor: thresholds, gesture, display sleep/wake
deploy/            the systemd layer — everything here is installed by install.sh
  install.sh       idempotent installer; writes units, polkit rule, logrotate policy,
                   /etc/photo-frame/ap.psk, and installs the vendored qrcode wheel
  photo-*.service  the three units
  photo-frame.default   source of /etc/default/photo-frame
  99-photo-frame.conf   journald retention
  50-photo-frame.rules  polkit: shut down / restart without root
  wheels/          offline Python wheels (qrcode) — the frame has no internet
system/            the OS layer for a fresh card
  provision-os.sh        six stages: packages, groups, SSH, I2C, virtualenv, handover
  setup-access-point.sh  creates the wifi access point; activates it only with --activate
docs/              see the table below
SPEC.md            the contract and the decision log (D1 onward)
conftest.py        shared pytest fixtures
pytest.ini
```

Everything the appliance needs is in this directory. Nothing is installed under `/opt`;
the units run this tree with its own `.venv`, so an imaged card holds one copy of the code
and no duplicate to drift.

## Which document to read

| Document | Use it for |
|---|---|
| `docs/BUILD-A-FRAME.md` | **building a frame from scratch**, start to finish, in the safe order |
| `docs/DEPLOY.md` | operating this frame: network, units, settings, logs, recovery |
| `docs/LESSONS.md` | why things are the way they are — the failures and the rules they produced |
| `SPEC.md` | the contract: decisions, interfaces, what was deliberately left out |
| `docs/LAN-Photo-Upload-Architecture.md` | the original design, superseded in part (network and port) |
| `docs/datasheets/` | the sensor references the presence work is based on |
| `docs/legacy/` | the pre-appliance install script, kept for history only |

## Building a frame

The order matters, because activating the access point destroys the network connection
you are working over. Full detail and the traps in `docs/BUILD-A-FRAME.md`; the shape
is:

```bash
# 1. image the card (Raspberry Pi OS Desktop 64-bit trixie, your own account, SSH on)
# 2. put this repository at ~/PhotoFrame  (needs internet for apt/pip)
cd ~/PhotoFrame
sudo PHOTO_TIMEZONE=America/Denver ./system/provision-os.sh   # OS + venv + units
sudo ./system/setup-access-point.sh                           # configure the AP only
sudo ./system/setup-access-point.sh --activate                # ← your connection drops
# 3. rejoin "PhotoFrame", then:
sudo ./deploy/install.sh                                      # writes ap.psk for the QR
```

`provision-os.sh` ends with a verification block: the three units, port 80, the access
point, the sensor, and two checks that catch the faults which would otherwise show up as a
silently restart-looping service — `Qt Wayland plugin: found.` and `sensor stack: imports ok`.
Nothing should need installing by hand. Both scripts are idempotent, and re-running them is the
normal way to deliver new code — the units are stopped, files replaced with `.bak` copies kept,
and the services started again on the code now on disk.

Each unit generates its own wifi password unless `PHOTO_AP_PSK` is passed to
`setup-access-point.sh`. That password is what the on-screen QR code carries.

## Data on the frame

| Path | Contents |
|---|---|
| `~/Pictures` | the photo library; written by the uploader, drawn by the mosaic |
| `~/Pictures/.frame-layout.json` | grid, gap, background and the behaviour settings (sleep delay, tile timing, sensitivity) — written only by the uploader |
| `~/Pictures/.frame-display.json` | screen geometry, published by the mosaic (only process that can see the display) |
| `~/.cache/photo-drop` | staging for uploads in flight; swept at startup |
| `~/.cache/photo-frame/` | `display-code.json` (four-digit code) and `network-qr.json` (guest QR request). No HTTP route serves this directory |
| `/etc/default/photo-frame` | paths and port shared by all three units |
| `/etc/photo-frame/ap.psk` | the access-point password, `root:<your-user>` 0640, so the kiosk can build the QR |
| `~/PhotoFrame/logs/pir-events.jsonl` | presence and gesture history, rotated weekly |

## Using it

### Getting a guest onto the frame

The frame is its own wifi network, so a visitor needs the password before the page.
**Hold a hand about 3 inches in front of the sensor for roughly 40 seconds** and the screen
shows **two QR codes in order**: the left one joins `PhotoFrame`, the right one opens
`http://photoframe.lan` in the phone's browser. Scan left to right. The 30-second timer only
counts time above the detection threshold, and the rise and decay do not count, which is why
the hand has to stay a little longer than the number suggests. There is no internet on that
network and the screen says so, because that is normal and not a fault. If a code cannot be
scanned, `192.168.50.1` still works as a fallback address.

**Why the page address is a QR code and not just text:** browsers default to HTTPS, and this
frame has no TLS, so anything typed by hand risks an `https://` attempt and an error. A
scanned URL code opens exactly `http://photoframe.lan`, scheme included. The name resolves
because the access point answers every DNS query with itself; `.lan` is not a public TLD, so
it can never collide with a real site (unlike a `.com`, where a cached HSTS entry could force
HTTPS and break the page).

Open `http://photoframe.lan` (or `http://192.168.50.1`) on a phone joined to the
`PhotoFrame` network. Three sections:
**Upload** (multi-select, one request per photo, real progress), **Photos** (newest first,
delete with confirmation), **Layout** (grid presets with the tile size each would produce,
a custom `ROWSxCOLS` field, gap and background). Saving a layout updates the frame within
one five-second scan — no restart.

Below the layout fields, **Motion and display** sets the sleep delay (0 = never sleep), how
many tiles change at each interval, the interval between changes, and the presence sensor's
**sensitivity** — `off`, `normal`, `high` or `maximum`. These set the sensor's detection
thresholds and whether both directions of movement count; `high` is the everyday setting
and `maximum` trades false wakes for range. All four are written to the same settings file
and picked up live by the kiosk and the presence monitor; nothing needs a restart.

At the bottom, **Power** offers *Shut down* and *Restart*. Both require a **four-digit code
shown on the frame**: the page asks for it, a "Show code on the frame" button makes the kiosk
display it for 60 seconds, and the code is valid for two minutes, once. The code proves
someone is standing in front of the frame, which is the point: these actions cannot be done
remotely.

**Deleting a photo no longer needs a code.** The gallery asks a plain "Delete this photo?
This cannot be undone." confirmation — Delete or Cancel — and then removes the file. Deletion
is already bounded by the frame's own access point (there is no internet-side route to the
page), so the code was doing little beyond adding taps; the confirmation is the safety catch
against a stray tap. The trade is explicit: anyone connected to the PhotoFrame WiFi can now
delete photos without visiting the frame.

## Operating it

```bash
systemctl status photo-drop photo-mosaic photo-pir
journalctl -u photo-mosaic -f
journalctl --list-boots
sudo systemctl restart photo-drop
```

The frame is reachable only by joining its access point, then `ssh <your-user>@192.168.50.1`.
Configuration is one file, `/etc/default/photo-frame`, sourced by all three units. The units
are enabled, so an unattended reboot brings the whole appliance back — tested by actually
rebooting rather than assumed.

## Tests

```bash
.venv/bin/python -m pytest        # 147 tests: layout maths, settings API, uploads,
                                 # cache headers, code guard, display policy,
                                 # sensitivity levels, gesture state machine
```

The tests exercise the real HTTP surface through FastAPI's `TestClient` and the mosaic's
layout model directly; they need no display and no sensor.

## Known gaps

- No internet and no NTP on the frame, so the clock drifts between boots. An RTC would fix
  it; the case would need room for it.
- Shutdown and restart need the on-frame code, so they cannot be done remotely; the code
  proves presence at the frame. Photo deletion only asks for a Delete/Cancel confirmation on
  the page.
- No watchdog on the compositor itself: if labwc dies, the kiosk restarts but nothing
  restarts the session.
- The labwc panel, cursor and screen blanking are still stock desktop defaults.
- No retention policy — nothing trims `~/Pictures`.
- No automatic power-off when the room is empty: a Pi cannot be woken remotely, so the
  frame would stay off until someone reached the switch.
- A person sitting perfectly still at 10 ft is not detectable by this sensor; walking is.
- **Presence used to latch for hours; the cause was compensation switched off.** The
  embedded algorithm freezes its presence filter while `PRES_FLAG` is set, so ambient drift
  accumulates — and `ALGO_CONFIG` `COMP_TYPE` (bit 2) defaults to disabled, so nothing was
  cancelling it. The raw reading tracked chip temperature at −2023 LSB/°C; 3–4 °C of die
  movement against a 120 LSB threshold latched presence for up to 10 h 54 m. Fixed by
  enabling `COMP_TYPE` alongside `SEL_ABS` (`algo_config=0x06`). Check with
  `SEL_ABS=on COMP_TYPE=on` at service start, and note that `object` and `compensated`
  reading identical means compensation is off.
- No auth, no HTTPS, one household, one access point. That is the point, not an oversight.

## License

Private project, no license granted.
