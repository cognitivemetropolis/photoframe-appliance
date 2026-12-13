# Photo Frame Appliance

A Raspberry Pi driven photo frame that runs as a dedicated appliance: it shows a
live mosaic of photos on an HDMI panel, accepts uploads from a phone over the LAN,
and sleeps the screen when nobody is in the room.

No cloud, no account, no database, no TLS. One Pi, one directory of photos, a web
page on the local network.

```
   iPhone / Android                    Raspberry Pi (this repo)
   ┌──────────────┐   HTTP :80     ┌───────────────────────────────┐
   │ Safari       │ ─────────────▶ │ photo-drop    uploads, gallery │
   │ upload page  │                │ photo-mosaic  draws the grid   │
   └──────────────┘                │ photo-pir     presence sensor  │
                                   └───────────────┬───────────────┘
                                                   │ HDMI
                                              ┌────┴─────┐
                                              │ 1920x1080│
                                              └──────────┘
```

## What runs

Three systemd units, all as the appliance user (`timpatrick`), all logging to
journald. See `docs/DEPLOY.md` for the full operational view and SPEC D13 for why
it is built this way.

| Unit | Role | Starts at |
|---|---|---|
| `photo-drop.service` | uploader and gallery, HTTP on `0.0.0.0:80` | multi-user |
| `photo-mosaic.service` | draws the photo grid on the HDMI output | graphical |
| `photo-pir.service` | presence sensor: sleeps and wakes the display | graphical |

## Repository layout

```
photoapp/      FastAPI uploader: POST /upload, /files, /api/settings, DELETE /api/photos
  static/      the phone-facing page (no framework, no build step)
mosaic/        PyQt5 kiosk that paints the grid and publishes the screen geometry
pir/           STHS34PF80 presence monitor that drives the HDMI output
deploy/        systemd units, /etc/default defaults, journald and logrotate policy,
               install.sh  <- the systemd layer, idempotent
system/        provision-os.sh  <- the OS layer for a fresh Raspberry Pi OS card
docs/          DEPLOY.md (operations), LESSONS.md (what went wrong and why),
               LAN-Photo-Upload-Architecture.md (original design), datasheets
SPEC.md        the contract: decisions D1..D13 and the interfaces
```

Everything the appliance needs is here. Nothing is installed under `/opt`; the
units run this directory with its own `.venv`, so an imaged card has one copy of
the code and no duplicate to drift.

## Data on the frame

| Path | Contents |
|---|---|
| `~/Pictures` | the photo library; written by the uploader, drawn by the mosaic |
| `~/Pictures/.frame-layout.json` | grid, gap and background, written by the uploader when you change layout |
| `~/Pictures/.frame-display.json` | screen size, published by the mosaic (the only process that can see the display) |
| `~/.cache/photo-drop` | staging for uploads in flight |
| `~/PhotoFrame/logs/pir-events.jsonl` | presence history, rotated weekly |

## Provisioning a new card

Target: Raspberry Pi OS 64-bit **Desktop**, Debian 13 (trixie), the Wayland
`rpd-labwc` session, user `timpatrick`, plus an STHS34PF80 presence sensor on I2C
bus 1 at address 0x5A.

1. Image the card, boot it, and put this repository at `/home/timpatrick/PhotoFrame`.
2. Provision the OS layer, then the systemd layer (the second is called by the first):

```bash
cd ~/PhotoFrame
sudo ./system/provision-os.sh
```

`provision-os.sh` installs the packages, adds `timpatrick` to the `i2c`/`gpio`/
`video`/`render` groups, enables I2C, probes for the sensor, creates the virtualenv
with `--system-site-packages` (so the apt PyQt5 is visible), installs both
requirements files, and hands over to `deploy/install.sh`.

Both scripts are idempotent. Re-running them on a provisioned frame is the normal
way to pick up new code: the units are stopped, the files replaced with `.bak`
copies kept, and the services started again on the code that is now on disk.

## Using it

**Building another one?** `docs/BUILD-SECOND-UNIT.md` is the ordered procedure — image,
provision, access point, install, verify — including the step that necessarily drops your
own network connection. Read it before starting, not after.

### Getting a guest onto the frame

The frame is its own wifi network, so a visitor needs the password before the page.
**Hold a hand about 3 inches in front of the sensor for roughly 40 seconds** and the
screen shows a QR code for 60 seconds: scanning it joins `PhotoFrame`, and then any
web address they type lands on the uploader. The 30-second timer only counts time above
the detection threshold, and the rise and decay do not count, which is why the hand has
to stay a little longer than the number suggests. There is no internet on that network
and the screen says so, because that is normal and not a fault. If the QR cannot be
scanned, the address `192.168.50.1` is printed underneath it.

Open `http://192.168.50.1` on a phone joined to the `PhotoFrame` network. Three sections:
**Upload** (multi-select, one request per photo, real progress), **Photos**
(newest first, delete with confirmation), **Layout** (grid presets with the tile
size each would produce, a custom `ROWSxCOLS` field, gap and background). Saving a
layout updates the frame within one five-second scan — no restart.

Below the layout fields, **Motion and display** sets the sleep delay (0 = never
sleep), how many tiles change at each interval, the interval between changes, and
the presence sensor's **sensitivity** — `off`, `normal`, `high` or `maximum`. These
set the sensor's detection thresholds and whether both directions of movement count;
`high` is the everyday setting and `maximum` trades false wakes for range. All four
are written to the same settings file and picked up live by the kiosk and the
presence monitor; nothing needs a restart.

At the bottom, **Power** offers *Shut down* and *Restart*. Both — and photo
deletion — require a **four-digit code shown on the frame**: the page asks for it,
a "Show code on the frame" button makes the kiosk display it for 60 seconds, and
the code is valid for two minutes, once. The code proves someone is standing in
front of the frame, which is the point: these actions cannot be done remotely, and
a stray tap cannot wipe a photo.


## Operating it

```bash
systemctl status photo-drop photo-mosaic photo-pir
journalctl -u photo-mosaic -f
journalctl --list-boots
sudo systemctl restart photo-drop
```

Configuration is one file, `/etc/default/photo-frame`, sourced by all three units.
Nothing survives a reboot only if these units are disabled — they are enabled, so
an unattended reboot brings the whole appliance back, which is tested by actually
rebooting rather than assumed.

## Tests

```bash
.venv/bin/python -m pytest        # 110 tests: layout maths, settings API, uploads,
                                 # cache headers, display policy
```

The tests exercise the real HTTP surface through FastAPI's TestClient and the
mosaic's layout model directly; they do not need a display or the sensor.

## Known gaps

- Delete, shutdown and restart need the on-frame code, so they cannot be done
  remotely. That is deliberate: the code proves presence at the frame. Tidy-up from
  a desk would need a separate trusted mode that does not exist yet.
- No watchdog on the compositor itself: if labwc dies, the kiosk restarts but
  nothing restarts the session.
- The labwc panel, cursor and screen blanking are still stock desktop defaults.
- No retention policy — nothing trims `~/Pictures`.
- No automatic power-off when the room is empty: a Pi cannot be woken remotely, so
  the frame would stay off until someone reached the switch.
- Single-frame, single-user design: no auth, no HTTPS, LAN only. That is the
  point, not an oversight.

## Licence

Private project, no licence granted.
