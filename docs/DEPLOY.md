# Photo frame appliance — how the frame runs

The frame is a dedicated appliance. Three systemd units run the software, all as
the `timpatrick` account, all logging to journald. Nothing is installed under
`/opt`; the units run the code in `/home/timpatrick/PhotoFrame` with the
virtualenv in that same directory, so an imaged SD card has one copy and no stale
duplicate. See SPEC D13 for why it is built this way.

## Network: the frame is its own access point

The frame does **not** join a home network. It broadcasts its own SSID and serves
everyone from there, because that is the only way an anonymous guest can reach it
without joining someone else's wifi, and because this board has a single radio — it
cannot be both a client and an access point at once.

| | |
|---|---|
| SSID | `PhotoFrame`, WPA2, 2.4 GHz (`band bg`) |
| Frame address | `192.168.50.1` (NetworkManager profile `photoframe-ap`, IPv4 `shared`) |
| Guests | DHCP from the frame, `192.168.50.x` |
| DNS | catch-all — any name resolves to `192.168.50.1` (`/etc/NetworkManager/dnsmasq-shared.d/10-photoframe-catchall.conf`) |
| Admin | join the AP, then SSH to `192.168.50.1` — the frame is not reachable from the home LAN at all |

The AP password lives in the NetworkManager profile on the frame and is (in a later
step) shown on the frame as a QR code after a deliberate hand-hold on the sensor. It
is deliberately not in this repository.

Consequences to state plainly: no internet and no NTP on the frame, so the clock free
runs between boots (systemd keeps an approximate clock; this board has no RTC). A
DS3231 at I2C `0x68` would fix that and does not conflict with the sensor at `0x5A`.
The uploader listens on **80** so guests only ever type `http://192.168.50.1`; the
unit grants `CAP_NET_BIND_SERVICE` because the service runs unprivileged.

### Showing the QR code

A guest gets the password from the frame itself: hold a hand ~3 inches from the sensor
for about 40 seconds and the kiosk paints a QR code for 60 seconds.

- The monitor fires when **`|presence_value| ≥ 12000` for 30 s**. Measured basis: a hand at
  3 inches reads ~22,000 LSB, steady within ±400; an empty room reads ±30, a person at 10 ft
  ~50, and a walker only spikes (~5,400) without sustaining. The first release of this
  feature used 2000 and fired six times with an empty room — see the latch note below.
- **Re-arm only below `GESTURE_RELEASE` (600).** The detector will not start a new clock
  until the signal has fallen below 600, so a slow decay — or a latched reading — cannot
  restart it immediately.
- **Ambient compensation is enabled at every level** (`ALGO_CONFIG` `COMP_TYPE`, bit 2, on
  top of `SEL_ABS`). The datasheet defaults it **off**, and while it was off the raw object
  reading tracked chip temperature at −2023 LSB/°C — 3.4 °C of die movement became ~6900 LSB
  against a 120 LSB threshold, which latched presence for hours (3 h, 8 h 22 m, 2 h 41 m,
  10 h 54 m, 4 h 04 m over three days). Confirm it is on by checking `SEL_ABS=on COMP_TYPE=on
  readback=[algo_config=0x06,…]` at service start; `object` and `compensated` reading
  identically means compensation is off.
- The rise (~1.5 s) and decay (~4 s) do not count toward the 30 s, so a real hold is
  ~40 seconds. A measured 35-second hold accumulated only 24.4 s above the threshold.
- The QR is a `WIFI:T:WPA;S:PhotoFrame;P:…;;` URI built by the kiosk from
  `/etc/photo-frame/ap.psk` (root:timpatrick, 0640), which `deploy/install.sh` writes
  from the NetworkManager profile. If that file is missing the kiosk shows the text
  and the address only — it never shows a code it cannot honour.
- **Two codes are shown, in order:** left joins the wifi, right opens
  `http://photoframe.lan`. The second one exists because browsers default to HTTPS and the
  frame has no TLS; a scanned URL carries the scheme, so no guest ever hits an `https://`
  error. The name resolves via the catch-all. `.lan` was chosen over a `.com` because a real
  domain can be in a visitor's HSTS cache, which would force HTTPS and break the page.
  `PHOTO_AP_HOSTNAME` (default `photoframe.lan`) is applied by `system/setup-access-point.sh`.
- Under the codes: "no internet on this network is normal", then `or 192.168.50.1` as a
  fallback.
- `qrcode` is vendored as a wheel in `deploy/wheels/` and installed offline by
  `deploy/install.sh`, because the frame has no internet and cannot fetch packages.

The gesture is independent of the sensitivity level and of display control: it works
with `sensitivity` set to `off`, and it never sleeps or wakes the panel itself.

### Switching modes, and the safety net

The switch was done by hand once, with a rollback armed first:

```bash
# on the frame, before switching
sudo systemd-run --on-active=900 --unit=photo-net-rollback /usr/local/sbin/photo-net-rollback.sh
sudo nmcli con up photoframe-ap
```

`/usr/local/sbin/photo-net-rollback.sh` brings the AP down, reconnects the old LAN
profile and restarts the three units. Disarm a successful switch with
`sudo systemctl stop photo-net-rollback.timer`. The old profile
`netplan-wlan0-TP-Link_FC24_5G` is kept on the frame with autoconnect off, so a
revert is one `nmcli con up` away if it is ever needed.

Three things that cost time during the first switch:

- **`nmcli device wifi connect` fails with "No network with SSID found"** even when the
  network is right there — it depends on a cached scan. Create the profile by name and
  bring it up: `nmcli con add type wifi con-name <n> ssid PhotoFrame`, then `nmcli con up <n>`.
- **SSH to the new address hangs on the host-key prompt** if `StrictHostKeyChecking` is
  not `accept-new`, because the askpass helper answers the password prompt, not that one.
- **Non-interactive SSH cannot change wifi on the admin host** (polkit wants an active
  session); that step needs a real terminal on that machine.


| Unit | What it does | Starts at | Restart |
|---|---|---|---|
| `photo-drop.service` | uploader on `0.0.0.0:80` | multi-user | always, 5 s |
| `photo-mosaic.service` | draws the photo grid on the HDMI output | graphical | always, 10 s |
| `photo-pir.service` | presence sensor: sleeps and wakes the display | graphical | always, 5 s |

## Configuration

One file, `/etc/default/photo-frame`, sourced by all three units:

| Variable | Value | Meaning |
|---|---|---|
| `PHOTO_FRAME_DIR` | `/home/timpatrick/Pictures` | the photo library; uploader writes it, mosaic draws it |
| `PHOTO_DROP_UPLOAD_DIR` | `/home/timpatrick/.cache/photo-drop` | staging for uploads in flight |
| `PHOTO_DROP_HOST` | `0.0.0.0` | listen on all interfaces |
| `PHOTO_DROP_PORT` | `80` | port the phone connects to |
| `PHOTO_DISPLAY_OUTPUT` | `HDMI-A-1` | output the presence monitor switches off and on |

The account is not a variable: systemd does not expand `EnvironmentFile` values
in `User=`. Changing the account means editing all three unit files.

The time zone is not in that file either — it belongs to the OS and is set by
`system/provision-os.sh` from `PHOTO_TIMEZONE`, defaulting to `America/Denver`. A
freshly imaged card otherwise comes up in whatever zone the base image used (this one
arrived as `America/New_York`), which puts the journal two hours out of step with the
owner's clock and makes correlating a wake with a real event impossible. Set it once
per site: `sudo PHOTO_TIMEZONE=America/Chicago ./system/provision-os.sh`.

Sources live in `deploy/` and are installed by `deploy/install.sh`:

| Source | Installed as |
|---|---|
| `deploy/photo-frame.default` | `/etc/default/photo-frame` |
| `deploy/99-photo-frame.conf` | `/etc/systemd/journald.conf.d/99-photo-frame.conf` |
| `deploy/photo-drop.service` | `/etc/systemd/system/photo-drop.service` |
| `deploy/photo-mosaic.service` | `/etc/systemd/system/photo-mosaic.service` |
| `deploy/photo-pir.service` | `/etc/systemd/system/photo-pir.service` |
| `deploy/50-photo-frame.rules` | `/etc/polkit-1/rules.d/50-photo-frame.rules` |
| `deploy/photo-pir.logrotate` | `/etc/logrotate.d/photo-pir` |

## Behaviour settings (not in `/etc`)

Layout and behaviour live in `~/Pictures/.frame-layout.json`, written only by the
uploader (it owns the file, SPEC D9/D14). Every process reads it; nothing restarts.

| Key | Range | Meaning |
|---|---|---|
| `grid` | `auto` or `ROWSxCOLS` | tile grid |
| `gap` | 0–64 | pixels between tiles |
| `background` | `black`/`white` | letterbox colour |
| `sleep_delay_s` | 0–3600 | seconds without presence before the screen sleeps; 0 never sleeps |
| `change_interval_s` | 5–600 | seconds between tile changes |
| `change_count` | 1–64 | tiles changed at each interval (clamped to the live tile count) |
| `sensitivity` | off / normal / high / maximum | presence sensor thresholds and direction handling |

Change them from the phone page, not by editing the file: the uploader validates
ranges and writes atomically. The levels set the sensor's **thresholds**, not its
gain — measured on this part: an empty room sits at ±30 LSB, a still person at 10 ft
peaks around 50, and a walking person at 10 ft peaks over 5000 with swings either
side of zero:

| Level | `PRESENCE_THS` / `MOTION_THS` | `SEL_ABS` | Effect |
|---|---|---|---|
| `normal` | 200 (hardware default) | off | only large positive swings wake it |
| `high` | 120 | on | both directions count; wakes on a walker at distance |
| `maximum` | 80 | on | most sensitive; nearer the noise floor, more false wakes |
| `off` | — | — | no display control at all |

**Which to choose:** `high` is the everyday setting and the one to use unless you have a
reason not to — it catches a walker at ten feet in about a tenth of a second. `normal` is
one-sided (only positive swings), so a person approaching is largely invisible to it; it is
quieter but noticeably deafer. `maximum` will wake on distant movement and on more thermal
noise, so expect more false wakes.

**Expect the occasional five-minute wake with nobody there.** The sensor's presence flag is
latched by the chip, and the die temperature moving with the house heating can hold it over the
trip point. The monitor notices and re-anchors the compensation after five minutes, which
clears it, so the panel lights briefly and then sleeps. That is the recovery working, not a
fault; it was previously hours-long or permanent.

Two registers are deliberately never written. `GAIN` in `CTRL0` is left at default:
"wide mode" is a gain **reduction by 8** for this part, and the embedded presence and
motion algorithms are unavailable in that mode, so enabling it silences detection.
`SENS_DATA` holds the factory ambient-compensation calibration (measured −3 on this
unit) and writing it breaks that calibration. Both were written by an earlier version
of this code and both made detection worse.

The presence monitor runs with `--detection either`, so a walking person is caught by
whichever flag responds first — motion in practice, presence for someone sitting
still. `presence` alone was previously selected in the unit, which is why motion was
read and ignored.

### Inside the enclosure

The sensor sits directly above the SoC in a vented case behind a small aperture, and
that was measured rather than assumed (one thermopile, and its own heating moves the
baseline it compensates against):

| Situation | `presence_value` | Triggers |
|---|---|---|
| Empty room, cased, resting | median 17, range −22…46 | none |
| During 20 consecutive uploads | median 9, peak 45 | none |
| Walking person, 10 ft | up to 5393 | wake in 107 ms, panel asleep 92 s |

So the 120 threshold keeps a wide margin in the finished build. Ventilation is what
buys that: hot air has to escape sideways rather than collect under the sensor. A
sealed case, or one where the sensor is pressed against a lid heated from below, will
raise the resting value and produce wakes with nobody there. If that ever appears,
re-run the empty-room sample before changing any threshold.

The panel is slept with `wlopm` (DPMS) and woken in two steps: `wlr-randr --on` to
restore an output the compositor disabled when the monitor dropped its link, then
`wlopm --on`. Do not use bare `wlr-randr --off` for sleep — it removes the output
rather than blanking it, and the kiosk ends up drawing into a headless `NOOP`
output while the screen stays dark.

**There is no internet on the frame once it is an access point**, so anything that needs PyPI
has to happen while it is still a wifi client — or by copying wheels across: `pip download
"<package>" -d wheels` on a machine with internet, copy that directory over, then
`.venv/bin/python -m pip install --no-index --find-links wheels "<package>"`. `install.sh`
itself needs no network.

## Display, TVs, and CEC

The frame blanks the panel with DPMS (`wlopm --off`) and wakes it with a two-step
`wlr-randr --on` followed by `wlopm --on`. It never sends HDMI-CEC commands, so whether a
display comes back is decided by the display:

- **Computer monitors** wake on the returning signal. This is the tested case.
- **Most televisions** also wake when the signal returns, but some stay in standby until they
  are switched on with their own remote or their CEC setting ("BRAVIA Sync", "Anynet+",
  "Simplink") is enabled in the TV's menu.
- A television that switched *itself* off — its own no-activity or no-signal timer — is not
  something the frame can prevent or undo.

If the picture does not return when someone walks in, but the journal shows `display_wake`,
the frame did its part and the display is the thing to look at.

## Protected actions and the on-frame code

**Shut down and restart** require a four-digit code that only appears on the frame's screen.
**Deleting a photo does not** — the gallery asks a plain Delete/Cancel confirmation instead.

- The uploader generates the power code and writes `~/.cache/photo-frame/display-code.json`.
  No HTTP route serves that directory, so the code never reaches the browser.
- The mosaic polls it once a second and shows the digits full screen for 60 seconds.
- Valid for 120 seconds, single use, voided by a newer request, dead after five
  wrong attempts.
- `DELETE /api/photos/{name}` takes no code. It still validates the filename first, so an
  invalid, hidden or escaping name returns 400 and a missing file 404, and nothing is
  removed. The safety catch is the confirmation in the page, not a code.

The trade is deliberate: **power actions cannot be performed remotely**, while photo
deletion only has to be confirmed by whoever is on the frame's own access point.

## Power

`Shut down` and `Restart` call `systemctl poweroff` / `reboot` as the unprivileged
service user. The privilege is a polkit rule, not sudo:

| File | Grants |
|---|---|
| `/etc/polkit-1/rules.d/50-photo-frame.rules` | `org.freedesktop.login1.power-off`, `power-off-multiple-sessions`, `reboot`, `reboot-multiple-sessions` to `timpatrick` only |

Installed by `deploy/install.sh`, which also restarts polkit. A sudoers entry was
rejected on purpose: it would let the web process manage any unit as root.

There is **no automatic power-off**. A Pi cannot be woken remotely, so an idle
auto-off would leave the frame dark until someone reached the switch.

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

It installs the seven files above, keeping a `.bak` of any file it changes,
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
