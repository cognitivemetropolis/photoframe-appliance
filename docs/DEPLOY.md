# Photo frame appliance — how the frame runs

The frame is a dedicated appliance. Three systemd units run the software, all as
the `timpatrick` account, all logging to journald. Nothing is installed under
`/opt`; the units run the code in `/home/timpatrick/PhotoFrame` with the
virtualenv in that same directory, so an imaged SD card has one copy and no stale
duplicate. See SPEC D13 for why it is built this way.

| Unit | What it does | Starts at | Restart |
|---|---|---|---|
| `photo-drop.service` | uploader on `0.0.0.0:8080` | multi-user | always, 5 s |
| `photo-mosaic.service` | draws the photo grid on the HDMI output | graphical | always, 10 s |
| `photo-pir.service` | presence sensor: sleeps and wakes the display | graphical | always, 5 s |

## Configuration

One file, `/etc/default/photo-frame`, sourced by all three units:

| Variable | Value | Meaning |
|---|---|---|
| `PHOTO_FRAME_DIR` | `/home/timpatrick/Pictures` | the photo library; uploader writes it, mosaic draws it |
| `PHOTO_DROP_UPLOAD_DIR` | `/home/timpatrick/.cache/photo-drop` | staging for uploads in flight |
| `PHOTO_DROP_HOST` | `0.0.0.0` | listen on all interfaces |
| `PHOTO_DROP_PORT` | `8080` | port the phone connects to |
| `PHOTO_DISPLAY_OUTPUT` | `HDMI-A-1` | output the presence monitor switches off and on |

The account is not a variable: systemd does not expand `EnvironmentFile` values
in `User=`. Changing the account means editing all three unit files.

Sources live in `deploy/` and are installed by `deploy/install.sh`:

| Source | Installed as |
|---|---|
| `deploy/photo-frame.default` | `/etc/default/photo-frame` |
| `deploy/99-photo-frame.conf` | `/etc/systemd/journald.conf.d/99-photo-frame.conf` |
| `deploy/photo-drop.service` | `/etc/systemd/system/photo-drop.service` |
| `deploy/photo-mosaic.service` | `/etc/systemd/system/photo-mosaic.service` |
| `deploy/photo-pir.service` | `/etc/systemd/system/photo-pir.service` |

## Logs

Everything goes to journald, which persists on disk at `/var/log/journal`,
capped at 128 MB, one month of retention.

```bash
journalctl -u photo-drop   -f     # uploader: one line per HTTP request
journalctl -u photo-mosaic -f     # layout changes, rescans, image warnings
journalctl -u photo-pir    -f     # presence transitions and display sleep/wake
journalctl -b -u photo-drop -u photo-mosaic -u photo-pir   # this boot only
journalctl --disk-usage
```

The presence monitor also appends `~/PhotoFrame/logs/pir-events.jsonl`
(`{"event": ..., "timestamp": ..., "sensor": ...}`) and logrotate keeps eight
weeks of it. Journald is for diagnosis; the JSONL is history you can plot.

## Everyday actions

```bash
systemctl status photo-drop photo-mosaic photo-pir
sudo systemctl restart photo-drop          # after editing photoapp code
sudo systemctl restart photo-mosaic        # after editing mosaic code
sudo systemctl restart photo-pir
```

Photo layout, gap and background are chosen from the web page (`Layout` tab) and
saved to `~/Pictures/.frame-layout.json`; the mosaic notices the change within a
five-second scan and needs no restart. The display geometry is published to
`~/Pictures/.frame-display.json` by the mosaic, which is the only process that can
see the screen.

## Reinstalling or updating the code

`deploy/install.sh` is idempotent. Copy the repository to the frame (excluding
`.venv` and `.git`), then:

```bash
cd ~/PhotoFrame && sudo ./deploy/install.sh
```

It installs the five files above, keeping a `.bak` of any file it changes,
restarts journald to pick up the new limits, removes the old
`photo-frame-mosaic`/`pir-monitor` unit names if an older image carries them,
stops any hand-started copies of the programs, then enables and starts the three
units and prints their state, the listening socket and whether the Wayland socket
exists. It exits non-zero if any unit failed to become active.

## After a reboot

Nothing needs starting by hand. Boot order is: lightdm autologins `timpatrick` →
labwc creates `/run/user/1000/wayland-0` → `graphical.target` pulls in the mosaic
and the presence monitor, and the mosaic waits up to 60 seconds for that socket
**and** for `wlr-randr` to report an enabled output before it starts, because a
socket without a configured output made Qt fall back to a fake screen. The
uploader starts at `multi-user.target` and does not depend on the desktop.

If the mosaic is not on screen after a reboot, the first thing to read is
`journalctl -b -u photo-mosaic`; a failed `ExecStartPre` means either the Wayland
socket or an enabled output never appeared, which points at the desktop session or
the monitor cable rather than the mosaic.

## Not done yet

- No systemd watchdog and no automatic restart of the desktop session itself if
  labwc dies; the mosaic's `Restart=always` covers the kiosk, not the compositor.
- Screen blanking, cursor hiding and the labwc panel are still the stock desktop
  defaults; the appliance does not yet strip them.
- Nothing trims `~/Pictures` — there is no retention policy for uploaded photos.
