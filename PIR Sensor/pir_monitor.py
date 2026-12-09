#!/usr/bin/env python3
"""Monitor an STHS34PF80 I2C sensor or a GPIO-output PIR on Raspberry Pi."""

from __future__ import annotations

import argparse
import json
import os
import queue
import select
import shlex
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional


@dataclass(frozen=True)
class Event:
    state: str
    source: str
    timestamp: datetime
    pin: Optional[int] = None

    def as_record(self) -> dict[str, str | int]:
        record: dict[str, str | int] = {
            "event": self.state,
            "timestamp": self.timestamp.isoformat(),
        }
        if self.pin is None:
            record["sensor"] = self.source
        else:
            record["pin"] = self.pin
        return record


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def write_event(event: Event, jsonl_path: Optional[Path]) -> None:
    record = event.as_record()
    print(f"{record['timestamp']} {event.source} {event.state}", flush=True)

    if jsonl_path is None:
        return

    jsonl_path.parent.mkdir(parents=True, exist_ok=True)
    with jsonl_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, separators=(",", ":")) + "\n")


class DisplayController:
    def __init__(self, args: argparse.Namespace):
        self.args = args
        self.sleep_deadline: Optional[float] = None
        self.sleep_context: Optional[Event] = None

    def handle_motion(self, event: Event, jsonl_path: Optional[Path]) -> None:
        if self.args.display_control == "none":
            return

        if event.state.endswith("_started"):
            self.sleep_deadline = None
            self.sleep_context = None
            self.wake(event, jsonl_path)
            return

        if self.args.sleep_delay <= 0:
            self.sleep(event, jsonl_path)
        else:
            self.schedule_sleep(event)

    def handle_keyboard_activity(self, event: Event, jsonl_path: Optional[Path]) -> None:
        if self.args.display_control == "none":
            return

        self.sleep_deadline = None
        self.sleep_context = None
        self.wake(event, jsonl_path)
        if self.args.sleep_delay > 0:
            self.schedule_sleep(
                Event("keyboard_idle", event.source, utc_now(), event.pin)
            )

    def schedule_sleep(self, event: Event) -> None:
        self.sleep_deadline = time.monotonic() + self.args.sleep_delay
        self.sleep_context = event
        print(
            f"Display sleep scheduled in {self.args.sleep_delay:.0f}s.",
            flush=True,
        )

    def tick(self, jsonl_path: Optional[Path]) -> None:
        if self.sleep_deadline is None:
            return

        if time.monotonic() < self.sleep_deadline:
            return

        self.sleep_deadline = None
        event = self.sleep_context
        self.sleep_context = None
        if event is not None:
            self.sleep(event, jsonl_path)

    def wake(self, event: Event, jsonl_path: Optional[Path]) -> None:
        self._run("on", event, jsonl_path, "display_wake")

    def sleep(self, event: Event, jsonl_path: Optional[Path]) -> None:
        self._run("off", event, jsonl_path, "display_sleep")

    def _run(
        self,
        action: str,
        context: Event,
        jsonl_path: Optional[Path],
        event_name: str,
    ) -> None:
        command = self._command(action)
        if not command:
            return

        env = None
        if self.args.display_control in ("xset", "xrandr"):
            env = os.environ.copy()
            env["DISPLAY"] = self.args.x_display
            env["XAUTHORITY"] = self.args.xauthority
        elif self.args.display_control == "wlr-randr":
            env = os.environ.copy()
            env["XDG_RUNTIME_DIR"] = self.args.xdg_runtime_dir
            env["WAYLAND_DISPLAY"] = self.args.wayland_display

        try:
            subprocess.run(
                command,
                check=True,
                timeout=self.args.display_timeout,
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
            )
        except FileNotFoundError:
            print(f"Display command not found: {command[0]}", file=sys.stderr)
            return
        except subprocess.CalledProcessError as exc:
            message = exc.stderr.strip() if exc.stderr else str(exc)
            print(f"Display {action} failed: {message}", file=sys.stderr)
            return
        except subprocess.TimeoutExpired:
            print(f"Display {action} timed out.", file=sys.stderr)
            return

        write_event(
            Event(event_name, context.source, utc_now(), context.pin), jsonl_path
        )

    def _command(self, action: str) -> list[str]:
        if self.args.display_control == "vcgencmd":
            return ["vcgencmd", "display_power", "1" if action == "on" else "0"]
        if self.args.display_control == "wlr-randr":
            return [
                "wlr-randr",
                "--output",
                self.args.display_output,
                "--on" if action == "on" else "--off",
            ]
        if self.args.display_control == "xset":
            return ["xset", "dpms", "force", "on" if action == "on" else "off"]
        if self.args.display_control == "xrandr":
            command = ["xrandr", "--output", self.args.display_output]
            if action == "on":
                return command + ["--auto"]
            return command + ["--off"]
        if self.args.display_control == "command":
            raw = (
                self.args.display_on_command
                if action == "on"
                else self.args.display_off_command
            )
            if not raw:
                print(f"Missing --display-{action}-command.", file=sys.stderr)
                return []
            return shlex.split(raw)
        return []


class TerminalKeyboard:
    """Read key presses from an interactive terminal without echoing them."""

    def __init__(self, enabled: bool):
        self.fd: Optional[int] = None
        self._termios = None
        self._saved_settings = None
        if not enabled:
            return
        if not sys.stdin.isatty():
            print(
                "Keyboard wake is unavailable because stdin is not an "
                "interactive terminal.",
                file=sys.stderr,
                flush=True,
            )
            return

        import termios
        import tty

        self._termios = termios
        self.fd = sys.stdin.fileno()
        self._saved_settings = termios.tcgetattr(self.fd)
        tty.setcbreak(self.fd)
        current_settings = termios.tcgetattr(self.fd)
        current_settings[3] &= ~termios.ECHO
        termios.tcsetattr(self.fd, termios.TCSANOW, current_settings)

    def poll(self) -> bool:
        if self.fd is None:
            return False
        readable, _, _ = select.select([self.fd], [], [], 0)
        if not readable:
            return False
        return bool(os.read(self.fd, 1024))

    def close(self) -> None:
        if self.fd is not None and self._saved_settings is not None:
            self._termios.tcsetattr(
                self.fd, self._termios.TCSADRAIN, self._saved_settings
            )
            self.fd = None


def run_mock(args: argparse.Namespace) -> int:
    print("Running in mock mode. Press Ctrl+C to stop.", flush=True)
    display = DisplayController(args)
    detected = False
    pin = args.pin if args.sensor == "gpio" else None
    source = f"GPIO{pin}" if pin is not None else "STHS34PF80"
    event_kind = (
        "motion"
        if args.sensor == "gpio"
        else "activity" if args.detection == "either" else args.detection
    )
    try:
        while True:
            detected = not detected
            event = Event(
                state=f"{event_kind}_{'started' if detected else 'ended'}",
                source=source,
                timestamp=utc_now(),
                pin=pin,
            )
            write_event(event, args.log_jsonl)
            display.handle_motion(event, args.log_jsonl)
            time.sleep(args.mock_interval)
            display.tick(args.log_jsonl)
    except KeyboardInterrupt:
        return 0


def run_gpio(args: argparse.Namespace) -> int:
    try:
        import RPi.GPIO as GPIO
    except ImportError:
        print(
            "RPi.GPIO is not installed. Run this on a Raspberry Pi or use --mock "
            "for local testing.",
            file=sys.stderr,
        )
        return 2

    event_queue: queue.Queue[Event] = queue.Queue()
    display = DisplayController(args)
    stopped = False
    last_state: Optional[bool] = None
    last_emit = 0.0
    source = f"GPIO{args.pin}"

    def request_stop(_signum: int, _frame: object) -> None:
        nonlocal stopped
        stopped = True

    def read_motion() -> bool:
        raw = GPIO.input(args.pin)
        return raw == GPIO.HIGH if args.active_high else raw == GPIO.LOW

    def publish_if_changed() -> None:
        nonlocal last_state, last_emit
        now = time.monotonic()
        state = read_motion()

        if last_state is None:
            last_state = state
            return

        if state == last_state or now - last_emit < args.debounce:
            return

        last_state = state
        last_emit = now
        event_queue.put(
            Event(
                state="motion_started" if state else "motion_ended",
                source=source,
                timestamp=utc_now(),
                pin=args.pin,
            )
        )

    def edge_callback(_channel: int) -> None:
        publish_if_changed()

    pull_map = {
        "down": GPIO.PUD_DOWN,
        "up": GPIO.PUD_UP,
        "off": GPIO.PUD_OFF,
    }

    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)

    GPIO.setmode(GPIO.BCM)
    GPIO.setup(args.pin, GPIO.IN, pull_up_down=pull_map[args.pull])

    keyboard = TerminalKeyboard(args.keyboard_wake)
    try:
        warmup = args.warmup if args.warmup is not None else 60.0
        print(
            f"Monitoring PIR on BCM GPIO{args.pin}. "
            f"Waiting {warmup:.0f}s for sensor stabilization...",
            flush=True,
        )
        time.sleep(warmup)
        last_state = read_motion()
        if last_state:
            initial_event = Event("motion_started", source, utc_now(), args.pin)
            write_event(initial_event, args.log_jsonl)
            display.handle_motion(initial_event, args.log_jsonl)
        elif display.args.display_control != "none":
            display.schedule_sleep(Event("motion_idle", source, utc_now(), args.pin))

        using_edge_detection = False
        if args.gpio_mode in ("auto", "edge"):
            try:
                GPIO.add_event_detect(
                    args.pin,
                    GPIO.BOTH,
                    callback=edge_callback,
                    bouncetime=max(1, int(args.debounce * 1000)),
                )
                using_edge_detection = True
            except RuntimeError as exc:
                if args.gpio_mode == "edge":
                    raise
                print(
                    f"GPIO edge detection unavailable ({exc}); "
                    f"falling back to polling every {args.poll_interval:.2f}s.",
                    file=sys.stderr,
                    flush=True,
                )

        while not stopped:
            if keyboard.poll():
                display.handle_keyboard_activity(
                    Event("keyboard_activity_started", "Keyboard", utc_now()),
                    args.log_jsonl,
                )
            try:
                timeout = 0.5 if using_edge_detection else args.poll_interval
                event = event_queue.get(timeout=timeout)
            except queue.Empty:
                if not using_edge_detection:
                    publish_if_changed()
                display.tick(args.log_jsonl)
                continue
            write_event(event, args.log_jsonl)
            display.handle_motion(event, args.log_jsonl)
            display.tick(args.log_jsonl)
    finally:
        keyboard.close()
        GPIO.cleanup(args.pin)

    return 0


def run_sths34pf80(args: argparse.Namespace) -> int:
    try:
        import board
        import adafruit_sths34pf80
    except ImportError as exc:
        requirements = Path(__file__).resolve().with_name("requirements.txt")
        install_command = (
            f"{shlex.quote(sys.executable)} -m pip install -r "
            f"{shlex.quote(str(requirements))}"
        )
        print(
            f"STHS34PF80 Python support is unavailable to {sys.executable} "
            f"(missing {exc.name}). Install the project requirements in this "
            f"Python environment with:\n  {install_command}",
            file=sys.stderr,
        )
        return 2

    try:
        sensor = adafruit_sths34pf80.STHS34PF80(
            board.I2C(), address=args.i2c_address
        )
    except (OSError, RuntimeError, ValueError) as exc:
        print(
            f"Could not initialize the STHS34PF80 at I2C address "
            f"0x{args.i2c_address:02X}: {exc}",
            file=sys.stderr,
        )
        return 2

    stopped = False
    last_state: Optional[bool] = None
    last_emit = 0.0
    source = "STHS34PF80"
    event_kind = "activity" if args.detection == "either" else args.detection
    display = DisplayController(args)
    if args.diagnostics:
        print(
            "Sensor configuration readback: "
            f"data_rate={sensor.data_rate} (4 means 2 Hz), "
            f"object_averaging={sensor.object_averaging} (2 means 32 samples), "
            f"motion_lpf={sensor.motion_lpf} (1 means ODR/20), "
            f"presence_lpf={sensor.presence_lpf} (2 means ODR/50)",
            flush=True,
        )

    def request_stop(_signum: int, _frame: object) -> None:
        nonlocal stopped
        stopped = True

    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)

    warmup = args.warmup if args.warmup is not None else 5.0
    print(
        f"Monitoring Adafruit STHS34PF80 over I2C at 0x{args.i2c_address:02X}. "
        f"Waiting {warmup:.0f}s for sensor stabilization...",
        flush=True,
    )
    time.sleep(warmup)

    keyboard = TerminalKeyboard(args.keyboard_wake)
    try:
        while not stopped:
            if keyboard.poll():
                display.handle_keyboard_activity(
                    Event("keyboard_activity_started", "Keyboard", utc_now()),
                    args.log_jsonl,
                )

            if sensor.data_ready:
                if args.diagnostics:
                    ambient = sensor.ambient_temperature
                    object_value = sensor.object_temperature
                    compensated_value = sensor.compensated_object_temperature
                    presence_value = sensor.presence_value
                    motion_value = sensor.motion_value
                presence = bool(sensor.presence)
                motion = bool(sensor.motion)
                if args.diagnostics:
                    print(
                        "Sensor sample: "
                        f"ambient={ambient:.2f}C "
                        f"object_raw={object_value} "
                        f"compensated_raw={compensated_value} "
                        f"presence_value={presence_value} "
                        f"motion_value={motion_value} "
                        f"presence={presence} motion={motion}",
                        flush=True,
                    )

                if args.detection == "presence":
                    detected = presence
                elif args.detection == "motion":
                    detected = motion
                else:
                    detected = presence or motion

                now = time.monotonic()
                if last_state is None:
                    last_state = detected
                    if detected:
                        event = Event(f"{event_kind}_started", source, utc_now())
                        write_event(event, args.log_jsonl)
                        display.handle_motion(event, args.log_jsonl)
                    elif display.args.display_control != "none":
                        display.schedule_sleep(
                            Event(f"{event_kind}_idle", source, utc_now())
                        )
                elif detected != last_state and now - last_emit >= args.debounce:
                    last_state = detected
                    last_emit = now
                    event = Event(
                        f"{event_kind}_{'started' if detected else 'ended'}",
                        source,
                        utc_now(),
                    )
                    write_event(event, args.log_jsonl)
                    display.handle_motion(event, args.log_jsonl)

            display.tick(args.log_jsonl)
            time.sleep(args.poll_interval)
    except OSError as exc:
        print(f"I2C read failed: {exc}", file=sys.stderr)
        return 2
    finally:
        keyboard.close()

    return 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Monitor an Adafruit STHS34PF80 sensor or a GPIO PIR sensor."
    )
    parser.add_argument(
        "--sensor",
        choices=("sths34pf80", "gpio"),
        default="sths34pf80",
        help="Sensor interface to use. Default: sths34pf80.",
    )
    parser.add_argument(
        "--pin",
        type=int,
        default=17,
        help="BCM GPIO pin for --sensor gpio. Default: 17.",
    )
    parser.add_argument(
        "--i2c-address",
        type=lambda value: int(value, 0),
        default=0x5A,
        help="I2C address for --sensor sths34pf80. Default: 0x5A.",
    )
    parser.add_argument(
        "--detection",
        choices=("presence", "motion", "either"),
        default="presence",
        help="STHS34PF80 flag to monitor. Default: presence.",
    )
    parser.add_argument(
        "--warmup",
        type=float,
        default=None,
        help="Seconds to wait after startup (defaults to 5 for I2C, 60 for GPIO).",
    )
    parser.add_argument(
        "--debounce",
        type=float,
        default=0.2,
        help="Minimum seconds between accepted state changes. Default: 0.2.",
    )
    parser.add_argument(
        "--gpio-mode",
        choices=("auto", "edge", "poll"),
        default="auto",
        help="GPIO watch mode. Default: auto.",
    )
    parser.add_argument(
        "--poll-interval",
        type=float,
        default=0.2,
        help="Polling interval in seconds when not using edge detection. Default: 0.2.",
    )
    parser.add_argument(
        "--keyboard-wake",
        action="store_true",
        help="Wake the display when a key is pressed in the interactive terminal.",
    )
    parser.add_argument(
        "--diagnostics",
        action="store_true",
        help="Print raw STHS34PF80 temperatures, detection values, and flags.",
    )
    parser.add_argument(
        "--pull",
        choices=("down", "up", "off"),
        default="down",
        help="Internal Pi pull resistor for the input pin. Default: down.",
    )
    parser.add_argument(
        "--active-low",
        dest="active_high",
        action="store_false",
        help="Treat GPIO low as motion. Default is active-high.",
    )
    parser.set_defaults(active_high=True)
    parser.add_argument(
        "--log-jsonl",
        type=Path,
        help="Optional JSON Lines event log path.",
    )
    parser.add_argument(
        "--display-control",
        choices=("none", "vcgencmd", "wlr-randr", "xset", "xrandr", "command"),
        default="none",
        help="How to control the attached monitor. Default: none.",
    )
    parser.add_argument(
        "--display-output",
        default="HDMI-A-1",
        help="Display output name for wlr-randr/xrandr. Default: HDMI-A-1.",
    )
    parser.add_argument(
        "--sleep-delay",
        type=float,
        default=30.0,
        help="Seconds after motion ends before sleeping the monitor. Default: 30.",
    )
    parser.add_argument(
        "--display-timeout",
        type=float,
        default=5.0,
        help="Seconds to wait for display control commands. Default: 5.",
    )
    parser.add_argument(
        "--x-display",
        default=":0",
        help="DISPLAY value when using --display-control xset. Default: :0.",
    )
    parser.add_argument(
        "--xauthority",
        default="/home/pi/.Xauthority",
        help="XAUTHORITY path when using --display-control xset.",
    )
    parser.add_argument(
        "--wayland-display",
        default="wayland-0",
        help="WAYLAND_DISPLAY value when using --display-control wlr-randr.",
    )
    parser.add_argument(
        "--xdg-runtime-dir",
        default="/run/user/1000",
        help="XDG_RUNTIME_DIR value when using --display-control wlr-randr.",
    )
    parser.add_argument(
        "--display-on-command",
        help="Custom wake command when using --display-control command.",
    )
    parser.add_argument(
        "--display-off-command",
        help="Custom sleep command when using --display-control command.",
    )
    parser.add_argument(
        "--mock",
        action="store_true",
        help="Generate fake events without accessing GPIO hardware.",
    )
    parser.add_argument(
        "--mock-interval",
        type=float,
        default=5.0,
        help="Seconds between fake events in --mock mode. Default: 5.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.mock:
        return run_mock(args)
    if args.sensor == "gpio":
        return run_gpio(args)
    return run_sths34pf80(args)


if __name__ == "__main__":
    raise SystemExit(main())
