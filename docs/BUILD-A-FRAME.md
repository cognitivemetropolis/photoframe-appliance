# Building a frame from scratch

The exact sequence to turn a blank card into a working photo frame, in the order that does not
cut your own connection. Everything is in this repository; the only things you supply are the
card, the sensor and the panel.

Nothing here is specific to the account or machine the reference unit was built on: the
installer takes the account from `SUDO_USER` (or `PHOTO_FRAME_USER`), reads its home from the
password database, and locates the repository from the script's own path. Clone it wherever
you like, under whatever user you created.

## What you need

- **Raspberry Pi 3 A+.** Use this board, not a bigger one: the case is shaped for it, the
  sensor sits above the SoC, and the measured detection margin assumes the A+'s heat output in
  that case's ventilation. 415 MB of RAM is enough — this build runs in that.
- STHS34PF80 on I2C bus 1 at `0x5A`. Optional at runtime: without it the frame still uploads
  and shows photos, it just never sleeps the panel.
- HDMI panel; keyboard for the first boot, or SSH if the image enables it.
- Internet **during provisioning only**. The finished frame has none.

## 1. Image

Raspberry Pi OS Lite, Debian 13 (trixie), 64-bit if the board allows it. During imaging set
the hostname (the reference unit is `PhotoFrame`) and create the account you want to run the
frame as — one account is enough. Enable SSH in the imager, or attach a keyboard once.

`system/provision-os.sh` does not create users or change the hostname; it uses the account you
invoke it as, so name it however you like.

## 2. Put the repository on the card

The frame's copy is a deployed tree, not a working checkout — but a clone is the easiest way
to get one there:

```bash
git clone https://github.com/cognitivemetropolis/photoframe-appliance.git ~/PhotoFrame
```

`~/PhotoFrame/box_login.txt` is gitignored and is not needed on the frame itself.

## 3. Provision the OS (needs internet)

```bash
cd ~/PhotoFrame
sudo PHOTO_TIMEZONE=America/Denver ./system/provision-os.sh
```

Six stages: packages, groups, SSH, I2C, virtualenv, systemd handover. Safe to re-run, and it
ends with a verification block reporting the three units, port 80, the access point and the
sensor.

If you are not running as the frame's own account, say who the frame belongs to:

```bash
sudo PHOTO_FRAME_USER=alice ./deploy/install.sh
```

At this point the frame is still an ordinary wifi client. Nothing is broken if you stop here.

## 4. Make it an access point (this is the step that drops your connection)

```bash
sudo ./system/setup-access-point.sh                      # configure only, no disruption
sudo ./system/setup-access-point.sh --activate           # last: brings the AP up
```

The first run creates or updates the `photoframe-ap` profile (SSID `PhotoFrame`,
`192.168.50.1/24`, DHCP + catch-all DNS, WPA2/WPA-PSK), writes the DNS catch-all, and turns
autoconnect **off** for every other wifi profile so the frame never tries to join someone's
network. The second run brings it up and **the network you are working over disappears** —
that is expected.

Pass the password explicitly if you want the same one on every unit, otherwise each unit
generates its own:

```bash
sudo PHOTO_AP_PSK='the-password' ./system/setup-access-point.sh --activate
```

The script prints the password at the end. Write it down before activating, or read it
afterwards from the profile.

## 5. Join the access point and finish

Join `PhotoFrame` from a phone or laptop, then on the frame:

```bash
cd ~/PhotoFrame
sudo ./deploy/install.sh
```

This second install run matters: it writes `/etc/photo-frame/ap.psk` from the profile so the
**QR code on the screen contains the right password**. Without it the kiosk shows the
instructions and the address but no code.

## 6. Verify

`provision-os.sh` ends with a verification block. On a known-good build it reads:

```
  photo-drop.service: enabled=enabled active=active
  photo-mosaic.service: enabled=enabled active=active
  photo-pir.service: enabled=enabled active=active
  Listening socket on 80: LISTEN 0 2048 0.0.0.0:80 ...
  Wayland socket /run/user/1000/wayland-0: exists
  Qt Wayland plugin: found.
  sensor stack: imports ok
```

If `Qt Wayland plugin` is missing, the kiosk will start and die immediately with
"Could not find the Qt platform plugin wayland" and restart forever; if the sensor stack fails
to import, `photo-pir` restarts forever and the frame never sleeps. Both are install-time
faults, not hardware — install `qtwayland5` or run
`.venv/bin/python -m pip install "gpiod>=2.2.2,<3"` and re-run the script.

```bash
systemctl is-active photo-drop photo-mosaic photo-pir     # three times "active"
ss -ltn | grep ':80 '                                     # uploader on port 80
nmcli -t -f NAME,DEVICE,STATE connection show --active    # photoframe-ap on wlan0
sudo timedatectl show -p Timezone --value                 # the site's zone
curl -s -o /dev/null -w '%{http_code}\n' http://192.168.50.1/
```

Then the acceptance test that actually matters, in order:

1. Walk into the room from ~10 ft: the panel wakes within a fraction of a second.
2. Leave: it sleeps after the configured delay.
3. Hold a hand ~3 inches from the sensor for ~40 s: the QR appears for 60 s.
4. Scan it with a phone: it joins, and any URL opened lands on the uploader.
5. Upload a photo: it appears in the mosaic within a few seconds.
6. Open the Photos tab: 40 photos per page, each with a Delete button.

## Checking a rendered install without touching the system

`deploy/install.sh --render-only DIR` writes every managed unit, default file and udev rule
into `DIR` and exits, changing nothing. It is the safe way to check what a host would get:

```bash
sudo PHOTO_FRAME_USER=alice ./deploy/install.sh --render-only /tmp/rendered
grep -r "alice" /tmp/rendered
```

Rendering on the reference unit reproduces its installed files byte-for-byte, which is how
this generalisation is tested.

## Things that differ between units, by design

- **Account and home**: whatever you created; nothing assumes a particular name.
- **Wifi password**: generated per unit unless `PHOTO_AP_PSK` is supplied.
- **Guest hostname**: `photoframe.lan` unless `PHOTO_AP_HOSTNAME` is supplied. The access
  point answers every DNS query with itself, so the name only has to be one that cannot exist
  publicly; `.lan` is not a delegated TLD.
- **Time zone**: `PHOTO_TIMEZONE`, default `America/Denver`.
- **Hostname**: whatever the image was given; nothing on the appliance depends on it.
- **Photo library**: comes up empty. The mosaic handles an empty directory.
- **No RTC and no internet**: the clock free-runs between boots. Time is approximately right
  because systemd persists a clock file; it drifts. A DS3231 on I2C `0x68` would fix it and
  does not conflict with the sensor at `0x5A`.

## Traps, learned the hard way

- **The kiosk crash-loops with "Could not find the Qt platform plugin wayland".** The Qt5
  platforms directory has no `libqwayland*.so` because `qtwayland5` is missing. `apt install
  qtwayland5`, then restart `photo-mosaic`. `provision-os.sh` installs it and its verification
  block checks for it.
- **`photo-pir` crash-loops with "Blinka found installed platform dependencies with unsupported
  versions".** A refreshed `adafruit-blinka` refuses the venv's `gpiod`. Run
  `.venv/bin/python -m pip install "gpiod>=2.2.2,<3"`; `pir/requirements.txt` pins that range so
  a fresh venv gets a compatible pair.
- **The frame has no internet once it is an access point.** Anything needing PyPI must be done
  while it is still a wifi client, or by copying wheels over: fetch them on another machine
  with `pip download "<pkg>" -d wheels`, then `pip install --no-index --find-links wheels <pkg>`.
- **`nmcli device wifi connect` fails with "No network with SSID found"** even when the AP is
  plainly visible; it reads a cached scan. Create the profile by name, then `nmcli con up`.
- **SSH to a new address hangs on the host-key prompt** when using an askpass helper: the
  helper answers the password, not that question. Use `-o StrictHostKeyChecking=accept-new`.
- **A non-interactive SSH session cannot change wifi on an admin host**; polkit wants an
  active session. That command needs a real terminal.
- **`grim` blocks forever when the panel is DPMS-off.** It looks like a dead session. Wake
  the output first, or use `timeout 10 grim …`.
- **`/tmp` is cleared on boot**, so a probe script left there is gone after a reboot. Keep
  diagnostics in the home directory.
