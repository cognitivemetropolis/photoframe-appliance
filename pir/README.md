# IR Presence Monitor for Raspberry Pi

This project monitors an Adafruit STHS34PF80 IR presence/motion sensor and can
wake or sleep an attached display. The STHS34PF80 communicates over I2C; it does
not provide the simple digital OUT signal used by a traditional PIR module. The
older GPIO PIR interface remains available with `--sensor gpio`.

## Wire the STHS34PF80

Connect the Adafruit breakout to the Raspberry Pi's I2C pins:

| Sensor breakout | Raspberry Pi 3 A+ | Physical pin |
| --- | --- | --- |
| VIN | 3.3 V | 1 |
| GND | GND | 6 |
| SDA | GPIO 2 / SDA | 3 |
| SCL | GPIO 3 / SCL | 5 |

The Adafruit guide recommends powering it from the Pi's 3.3 V pin and connecting
the matching SDA, SCL, and ground pins. The default I2C address is `0x5A`.
Enable I2C in `sudo raspi-config` under **Interface Options > I2C**. You can
check that the sensor is visible with `sudo i2cdetect -y 1`; the table should
include `5a`.

## Install on Raspberry Pi OS

```bash
sudo apt update
sudo apt install -y python3-venv python3-pip i2c-tools
python3 -m venv --system-site-packages .venv
.venv/bin/python -m pip install -r requirements.txt
chmod +x pir_monitor.py
```

The virtual environment can see Raspberry Pi OS system packages, which lets
the same project environment use GPIO support if you later switch to a
traditional PIR module.

## Run

By default, the monitor connects to an STHS34PF80 at I2C address `0x5A` and
uses its presence flag. The commands below select the project virtual
environment explicitly, so you do not need to activate it first:

```bash
.venv/bin/python pir_monitor.py
```

Choose which STHS34PF80 signal controls the monitor:

```bash
.venv/bin/python pir_monitor.py --detection presence
.venv/bin/python pir_monitor.py --detection motion
.venv/bin/python pir_monitor.py --detection either
```

`presence` is useful for display control because it also detects stationary
objects. Use `motion` when only movement should count, or `either` to wake on
either signal. The sensor driver initializes at a 2 Hz data rate. Its I2C
address can be changed with `--i2c-address`, for example `--i2c-address 0x5A`.

Log events as JSON Lines:

```bash
.venv/bin/python pir_monitor.py --log-jsonl logs/pir-events.jsonl
```

The STHS34PF80 backend labels these events `presence_started`/
`presence_ended`, `motion_started`/`motion_ended`, or
`activity_started`/`activity_ended` according to `--detection`. The GPIO
backend keeps the original motion event names and `pin` field in JSONL logs.

Wake the HDMI monitor when presence is detected, then sleep it 30 seconds after
presence ends on Raspberry Pi OS Desktop with Wayland. For an interactive test,
`--keyboard-wake` also wakes the display when you press a key in the same
terminal, and `--diagnostics` prints the sensor's readings and flags:

```bash
.venv/bin/python pir_monitor.py --display-control wlr-randr --display-output HDMI-A-1 --sleep-delay 30 --detection either --keyboard-wake --diagnostics
```

Keyboard wake reads the monitor process's terminal input, so it works when the
program is running in a foreground terminal. A systemd service has no interactive
terminal; it needs a separate Linux input-device listener for physical keyboard
wake.

On older/non-desktop setups, the firmware command may still work:

```bash
.venv/bin/python pir_monitor.py --display-control vcgencmd --sleep-delay 30
```

If you have the original digital-output PIR module instead, connect its signal
to BCM GPIO 17 and select the legacy GPIO backend:

```bash
sudo apt install -y python3-rpi.gpio
.venv/bin/python pir_monitor.py --sensor gpio --pin 17
```

Most PIR modules need 30-60 seconds to stabilize. The GPIO backend waits 60
seconds by default; the STHS34PF80 backend waits 5 seconds. Override either
with `--warmup`.

If your Pi reports `Failed to add edge detection`, the default GPIO `auto` mode
falls back to polling. You can force polling directly:

```bash
.venv/bin/python pir_monitor.py --sensor gpio --pin 17 --gpio-mode poll
```

Local test without connecting to hardware:

```bash
.venv/bin/python pir_monitor.py --mock --mock-interval 2
```

Example output:

```text
2026-05-24T18:22:10.123456+00:00 STHS34PF80 presence_started
2026-05-24T18:22:17.456789+00:00 STHS34PF80 presence_ended
```

## Run at Boot with systemd

The included service runs the STHS34PF80 backend and uses `wlr-randr` to wake
the attached HDMI monitor on presence, then sleep it after 30 seconds without
presence. Copy this folder to the Pi, for example `/home/pi/pir-sensor`, then
install the service template:

```bash
sudo cp pir-monitor.service /etc/systemd/system/pir-monitor.service
sudo systemctl daemon-reload
sudo systemctl enable --now pir-monitor.service
```

View logs:

```bash
journalctl -u pir-monitor.service -f
```

## Useful Options

```bash
.venv/bin/python pir_monitor.py --help
```

- `--sensor`: select `sths34pf80` (default) or legacy `gpio`.
- `--i2c-address`: STHS34PF80 I2C address, default `0x5A`.
- `--detection`: monitor `presence`, `motion`, or `either` on the STHS34PF80.
- `--pin`: BCM GPIO pin for the legacy GPIO PIR; default 17.
- `--warmup`: startup wait; defaults to 5 seconds for I2C and 60 seconds for GPIO.
- `--pull`: GPIO input pull resistor, one of `down`, `up`, or `off`.
- `--active-low`: treat GPIO low as motion; default is active-high.
- `--debounce`: minimum time between accepted state changes.
- `--gpio-mode`: GPIO watch mode, `auto`, `edge`, or `poll`.
- `--poll-interval`: sensor polling interval in seconds.
- `--keyboard-wake`: wake the display on a key press in the foreground terminal.
- `--diagnostics`: print ambient/object temperatures, raw presence/motion values,
  and detection flags for each new STHS34PF80 sample.
- `--log-jsonl`: append events to a structured log file.
- `--display-control vcgencmd`: Raspberry Pi firmware display power control.
- `--display-control wlr-randr`: Wayland display control.
- `--display-control xset`: X11 DPMS control.
- `--display-control xrandr`: X11 output on/off control.
- `--display-control command`: custom `--display-on-command` and `--display-off-command`.
- `--display-output`: output name for `wlr-randr` or `xrandr`.
- `--sleep-delay`: seconds after presence/motion ends before the monitor sleeps.

If `wlr-randr` is not installed:

```bash
sudo apt install -y wlr-randr
```

To discover the active Wayland output name:

```bash
XDG_RUNTIME_DIR=/run/user/1000 WAYLAND_DISPLAY=wayland-0 wlr-randr
```

If the command cannot connect to Wayland, try `--wayland-display wayland-1`.

If you are running an X11 desktop instead, try X11 DPMS:

```bash
.venv/bin/python pir_monitor.py --display-control xset --x-display :0 --xauthority /home/pi/.Xauthority
```
