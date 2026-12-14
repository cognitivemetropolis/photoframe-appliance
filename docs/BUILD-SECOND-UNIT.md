# Building a second unit

The exact sequence to turn a blank card into a working frame, in the order that does
not cut your own connection. Everything here is in this repository; the only things you
supply are the card, the sensor and the panel.

## What you need

- Raspberry Pi 3 A+. **Use this board, not a bigger one**: the case is shaped for it, the
  sensor sits above the SoC, and the measured detection margin assumes the A+'s heat output
  with that case's ventilation. 415 MB RAM is enough — this build runs in that.
- STHS34PF80 on I2C bus 1 at `0x5A` (optional at runtime: without it the frame still
  uploads photos and shows them, it just never sleeps the panel).
- HDMI panel, keyboard for the first boot or SSH if the image has it enabled.
- Internet **during provisioning only**. The finished frame has none.

## 1. Image

Raspberry Pi OS Lite, Debian 13 (trixie), 64-bit if the board allows it. During imaging
set the hostname (this unit is `PhotoFrame`) and the account `timpatrick`; do not create
a second user. Enable SSH in the imager, or attach a keyboard once.

`system/provision-os.sh` deliberately does not create users or change the hostname — it
refuses to run without `timpatrick`.

## 2. Put the repository on the card

The frame's copy is **not** a git checkout; it is a deployed tree. Either clone and then
treat it as a working copy, or copy the tree:

```bash
git clone github-photoframe:cognitivemetropolis/photoframe-appliance.git ~/PhotoFrame
```

`~/PhotoFrame/box_login.txt` is gitignored and is not needed on the frame itself — it is
the admin password file used from the Hermes Pi.

## 3. Provision the OS (needs internet)

```bash
cd ~/PhotoFrame
sudo PHOTO_TIMEZONE=America/Denver ./system/provision-os.sh
```

Six stages: packages, groups, SSH, I2C, virtualenv, systemd handover. It is safe to
re-run, and it ends with a verification block reporting the three units, port 80, the
access point and the sensor.

At this point the frame is still an ordinary wifi client. Nothing is broken if you stop
here.

## 4. Make it an access point (this is the step that drops your connection)

```bash
sudo ./system/setup-access-point.sh                      # configure only, no disruption
sudo ./system/setup-access-point.sh --activate            # last: brings the AP up
```

The first run creates or updates the `photoframe-ap` profile (SSID `PhotoFrame`,
`192.168.50.1/24`, DHCP + catch-all DNS, WPA2/WPA-PSK), writes the DNS catch-all, and
turns autoconnect **off** for every other wifi profile so the frame never tries to join
someone's network. The second run brings it up and **the network you are working over
disappears** — that is expected.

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

This second install run matters: it writes `/etc/photo-frame/ap.psk` from the profile so
the **QR code on the screen contains the right password**. Without it the kiosk shows the
instructions and the address but no code.

## 6. Verify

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

## Things that differ between units, by design

- **Wifi password**: generated per unit unless `PHOTO_AP_PSK` is supplied.
- **Guest hostname**: `photoframe.lan` unless `PHOTO_AP_HOSTNAME` is supplied. The access point
  answers every DNS query with itself, so the name only has to be one that cannot exist
  publicly; `.lan` is not a delegated TLD.
- **Time zone**: `PHOTO_TIMEZONE`, default `America/Denver`.
- **Hostname**: whatever the image was given; nothing on the appliance depends on it.
- **Photo library**: comes up empty. The mosaic handles an empty directory.
- **No RTC and no internet**: the clock free-runs between boots. Time is approximately
  right because systemd persists a clock file; it drifts. A DS3231 on I2C `0x68` would
  fix it and does not conflict with the sensor at `0x5A`.

## Traps, learned the hard way

- **`nmcli device wifi connect` fails with "No network with SSID found"** even when the
  AP is plainly visible; it reads a cached scan. Create the profile by name, then
  `nmcli con up`.
- **SSH to a new address hangs on the host-key prompt** when using an askpass helper: the
  helper answers the password, not that question. Use `-o StrictHostKeyChecking=accept-new`.
- **A non-interactive SSH session cannot change wifi on the admin host**; polkit wants an
  active session. That command needs a real terminal.
- **`grim` blocks forever when the panel is DPMS-off.** It looks like a dead session.
  Wake the output first, or use `timeout 10 grim …`.
- **`/tmp` is cleared on boot**, so a probe script left there is gone after a reboot. Keep
  diagnostics in the home directory.
