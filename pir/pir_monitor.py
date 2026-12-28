#!/usr/bin/env python3
"""Monitor an STHS34PF80 I2C sensor or a GPIO-output PIR on Raspberry Pi."""

from __future__ import annotations

import argparse
import enum
import json
import math
import os
import queue
import select
import shlex
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional


SETTINGS_PATH = Path.home() / "Pictures" / ".frame-layout.json"
SENSITIVITY_LEVELS = {
    "off": (None, None, None),
    "normal": (200, 200, False),
    "high": (120, 120, True),
    "maximum": (80, 80, True),
}
SENSITIVITY_ALIASES = {"wide": "high", "wide_high": "maximum"}
SENSITIVITY_CHOICES = tuple(SENSITIVITY_LEVELS) + tuple(SENSITIVITY_ALIASES)

# Measured: a hand at ~3 inches is ~22,000 LSB (steady within ±400); a walking
# person at 10 ft briefly peaks at ~5,400; an empty room is ±30 and a still
# person at 10 ft is ~±50. This keeps the hand comfortable while excluding any
# person in the room (≤5,400 measured) and the latched-body readings in the low
# thousands that caused the false fires.
GESTURE_THRESHOLD = 12000  # LSB on |presence_value|
# The detector only re-arms after the signal falls below this, so a slow decay
# or a latched reading cannot restart the clock immediately.
GESTURE_RELEASE = 600
# A real 35-second hand hold stayed above 2,000 for 24.4 seconds continuously:
# the rise and the decay do not count, so the required hold is longer than this
# number by roughly ten seconds. Tim's instruction is that the gesture is a
# deliberate 30 seconds, so a working hold is about 40 seconds of hand on sensor.
GESTURE_HOLD_S = 30.0
GESTURE_COOLDOWN_S = 60.0
NETWORK_QR_FILENAME = "network-qr.json"
NETWORK_QR_DISPLAY_S = 60.0
# Correlate ambient drift with presence latches; one-minute samples keep a
# week's worth of environment data small.
ENV_LOG_INTERVAL_S = 60.0
ENV_LOG_EVENT = "environment"
# Incident: an external wlopm wake left the panel on with no policy deadline.
DISPLAY_VERIFY_S = 30.0
ANCHOR_DT_C = 0.3  # Measured object drift follows chip temperature; refresh after a 0.3°C shift.
ANCHOR_QUIET_RAW = 200  # Stable empty-room re-anchors measured -34/-20; warm-up ramps reached -500.
ANCHOR_QUIET_S = 60.0  # Let activity end and its signal decay before resetting the algorithm.
ANCHOR_SETTLE_S = 5.0  # Avoid another anchor while the algorithm is settling after reset.
ANCHOR_RECOVERY_LATCH_S = 300.0  # Recover a drift-induced latch after five minutes.

PRESENCE_THS = 0x20
MOTION_THS = 0x22
ALGO_CONFIG = 0x28
SEL_ABS = 0x02
COMP_TYPE = 0x04
# Datasheet: "Enables the embedded linear algorithm for compensating ambient
# temperature variations in the object temperature. Default value: 0 (0:
# disabled; 1: enabled)." Measured raw-object coupling is -2023 LSB/°C, near
# the datasheet's 2000 LSB/°C sensitivity, so this compensation is necessary.

# CTRL0 gain and SENS_DATA are deliberately never written: wide mode reduces
# gain 8x and disables the embedded algorithms, while SENS_DATA holds the
# unit's factory ambient-compensation calibration.


def canonical_sensitivity(level: str) -> str:
    """Resolve the legacy UI names to the current sensitivity level names."""
    return SENSITIVITY_ALIASES.get(level, level)


def _read_embedded_function(sensor: object, address: int, length: int) -> bytes:
    """Read embedded function bytes, using the driver's helper when available."""
    reader = getattr(sensor, "_read_embedded_function", None)
    if callable(reader):
        return bytes(reader(address, length))

    # Current Adafruit releases expose the embedded write helper but not a read
    # helper. Mirror its access sequence through the library's I2CDevice.
    current_odr = sensor._odr
    sensor._safe_set_odr(current_odr, 0)
    sensor._func_cfg_access = True
    try:
        with sensor.i2c_device as i2c:
            page_rw = bytearray(1)
            i2c.write_then_readinto(bytes([0x11]), page_rw)
            page_rw[0] &= ~0x40
            i2c.write(bytes([0x11, page_rw[0]]))
            i2c.write(bytes([0x08, address]))
            result = bytearray(length)
            i2c.write_then_readinto(bytes([0x09]), result)
        return bytes(result)
    finally:
        sensor._func_cfg_access = False
        sensor._safe_set_odr(0, current_odr)


def _read_embedded_register(sensor: object, address: int) -> Optional[int]:
    """Read one embedded function register with the AN5867 read sequence."""
    previous_data_rate = None
    have_previous_data_rate = False
    failed = False
    result = None

    try:
        previous_data_rate = sensor.data_rate
        have_previous_data_rate = True
        sensor.data_rate = 0

        with sensor.i2c_device as i2c:
            try:
                ctrl2 = bytearray(1)
                i2c.write_then_readinto(bytes([0x21]), ctrl2)
                i2c.write(bytes([0x21, ctrl2[0] | 0x10]))

                page_rw = bytearray(1)
                i2c.write_then_readinto(bytes([0x11]), page_rw)
                i2c.write(bytes([0x11, page_rw[0] | 0x20]))

                i2c.write(bytes([0x08, address]))
                data = bytearray(1)
                i2c.write_then_readinto(bytes([0x09]), data)
                result = data[0]
            except Exception:
                failed = True
            finally:
                for register, bit in ((0x11, 0x20), (0x21, 0x10)):
                    try:
                        value = bytearray(1)
                        i2c.write_then_readinto(bytes([register]), value)
                        i2c.write(bytes([register, value[0] & ~bit]))
                    except Exception:
                        failed = True
    except Exception:
        failed = True
    finally:
        if have_previous_data_rate:
            try:
                sensor.data_rate = previous_data_rate
            except Exception:
                failed = True

    return None if failed else result


def _read_sensitivity_registers(sensor: object) -> dict[str, Optional[int]]:
    """Read the thresholds and algorithm configuration for sensitivity logs."""
    presence_low = _read_embedded_register(sensor, PRESENCE_THS)
    presence_high = _read_embedded_register(sensor, PRESENCE_THS + 1)
    motion_low = _read_embedded_register(sensor, MOTION_THS)
    motion_high = _read_embedded_register(sensor, MOTION_THS + 1)
    algo_config = _read_embedded_register(sensor, ALGO_CONFIG)

    return {
        "algo_config": algo_config,
        "presence_ths": (
            presence_low | (presence_high << 8)
            if presence_low is not None and presence_high is not None
            else None
        ),
        "motion_ths": (
            motion_low | (motion_high << 8)
            if motion_low is not None and motion_high is not None
            else None
        ),
    }


def apply_sensitivity(sensor: object, level: str) -> dict[str, object]:
    """Apply one sensitivity level and return embedded-register readbacks."""
    presence_threshold, motion_threshold, absolute_mode = SENSITIVITY_LEVELS[level]

    if level != "off":
        sensor._write_embedded_function(
            PRESENCE_THS, int(presence_threshold).to_bytes(2, "little")
        )
        sensor._write_embedded_function(
            MOTION_THS, int(motion_threshold).to_bytes(2, "little")
        )

    # Preserve unrelated ALGO_CONFIG bits while applying the level's direction
    # handling and keeping ambient compensation enabled.
    config_before = _read_embedded_function(sensor, ALGO_CONFIG, 1)[0]
    if level != "off":
        config_after = config_before & ~SEL_ABS
        if absolute_mode:
            config_after |= SEL_ABS
        config_after |= COMP_TYPE
        sensor._write_embedded_function(ALGO_CONFIG, bytes([config_after]))
    else:
        config_after = config_before

    if level != "off":
        readbacks = _read_sensitivity_registers(sensor)
        # Keep this last: AN5867's algorithm reinitialization follows the writes.
        sensor._algorithm_reset()
    else:
        readbacks = _read_sensitivity_registers(sensor)

    return readbacks


def sensitivity_log_line(
    prefix: str, level: str, readbacks: dict[str, object]
) -> str:
    """Format the startup/live sensitivity status as a single log line."""
    presence_threshold, motion_threshold, _ = SENSITIVITY_LEVELS[level]
    if level == "off":
        presence_text = motion_text = "unchanged"
        algo_config = readbacks.get("algo_config")
        if algo_config is None:
            abs_text = "unknown"
            comp_text = "unknown"
        else:
            abs_text = "on" if algo_config & SEL_ABS else "off"
            comp_text = "on" if algo_config & COMP_TYPE else "off"
    else:
        presence_text = str(presence_threshold)
        motion_text = str(motion_threshold)
        algo_config = readbacks.get("algo_config")
        if algo_config is None:
            abs_text = "unknown"
            comp_text = "unknown"
        else:
            abs_text = "on" if algo_config & SEL_ABS else "off"
            comp_text = "on" if algo_config & COMP_TYPE else "off"

    if any(value is None for value in readbacks.values()):
        register_text = " readback=unavailable"
    else:
        values = ",".join(
            f"{name}=0x{value:04X}"
            if name.endswith("_ths")
            else f"{name}=0x{value:02X}"
            for name, value in readbacks.items()
        )
        register_text = f" readback=[{values}]"
    return (
        f"{prefix}: level={level} presence_ths={presence_text} "
        f"motion_ths={motion_text} SEL_ABS={abs_text} "
        f"COMP_TYPE={comp_text}{register_text}"
    )


def read_behavior_settings() -> dict[str, object]:
    """Read optional live behavior settings; missing or invalid files are ignored."""
    try:
        with SETTINGS_PATH.open(encoding="utf-8") as handle:
            settings = json.load(handle)
    except (OSError, UnicodeError, ValueError):
        return {}
    return settings if isinstance(settings, dict) else {}


def valid_sleep_delay(value: object) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    delay = float(value)
    if not math.isfinite(delay) or not 0 <= delay <= 3600:
        return None
    return delay


class GestureHold:
    """Detect one continuous above-threshold hold using caller-supplied time."""

    def __init__(
        self,
        threshold: float,
        hold_s: float,
        cooldown_s: float,
        release: Optional[float] = None,
    ) -> None:
        self.threshold = abs(float(threshold))
        self.release = (
            self.threshold
            if release is None
            else min(self.threshold, max(0.0, float(release)))
        )
        self.hold_s = max(0.0, float(hold_s))
        self.cooldown_s = max(0.0, float(cooldown_s))
        self._above_since: Optional[float] = None
        self._armed = True
        self._cooldown_until = float("-inf")
        self.peak: int | float = 0
        self.samples = 0

    def update(self, value: float, now: float) -> bool:
        """Return True once per held gesture; ``now`` is monotonic test time."""
        magnitude = abs(value)
        if magnitude < self.release:
            self._above_since = None
            self._armed = True
            self.peak = 0
            self.samples = 0
            return False

        if not self._armed:
            return False
        if magnitude < self.threshold:
            self._above_since = None
            self.peak = 0
            self.samples = 0
            return False
        if self._above_since is None:
            self._above_since = now
        self.peak = max(self.peak, magnitude)
        self.samples += 1
        if now < self._cooldown_until:
            return False
        if now - self._above_since < self.hold_s:
            return False

        self._armed = False
        self._cooldown_until = now + self.cooldown_s
        return True


class AnchorGuard:
    """Decide when to refresh the ambient anchor using caller-supplied time."""

    def __init__(
        self,
        anchor_dt_c: float,
        quiet_raw: float,
        quiet_s: float,
        settle_s: float,
        recovery_latch_s: float = ANCHOR_RECOVERY_LATCH_S,
    ) -> None:
        self.anchor_dt_c = abs(float(anchor_dt_c))
        self.quiet_raw = abs(float(quiet_raw))
        self.quiet_s = max(0.0, float(quiet_s))
        self.settle_s = max(0.0, float(settle_s))
        self.recovery_latch_s = max(0.0, float(recovery_latch_s))
        self.reference_ambient: Optional[float] = None
        self.last_anchor_at: Optional[float] = None
        self.activity_ended_at: Optional[float] = None
        self.activity_started_at: Optional[float] = None
        self._activity_active: Optional[bool] = None
        self._recovery_done_for_activity = False

    def update(
        self,
        ambient: float,
        presence_value: float,
        activity_active: bool,
        now: float,
    ) -> bool:
        """Return whether an anchor reset is due; call commit after it succeeds."""
        ambient = float(ambient)
        if self.reference_ambient is None:
            self.reference_ambient = ambient
            self.last_anchor_at = now

        if activity_active:
            if self._activity_active is not True:
                self.activity_started_at = now
            self._activity_active = True
            self.activity_ended_at = None
        else:
            if self._activity_active is True or self.activity_ended_at is None:
                self.activity_ended_at = now
            self._activity_active = False
            self.activity_started_at = None
            self._recovery_done_for_activity = False

        if self.last_anchor_at is None or now - self.last_anchor_at < self.settle_s:
            return False
        if abs(ambient - self.reference_ambient) < self.anchor_dt_c:
            return False

        if activity_active:
            return (
                not self._recovery_done_for_activity
                and self.activity_started_at is not None
                and now - self.activity_started_at >= self.recovery_latch_s
            )

        if self.activity_ended_at is None:
            return False
        if now - self.activity_ended_at < self.quiet_s:
            return False
        if abs(presence_value) > self.quiet_raw:
            return False
        return True

    def commit(self, ambient: float, now: float) -> None:
        """Record a new anchor after the caller successfully resets the chip."""
        self.reference_ambient = ambient
        self.last_anchor_at = now
        if self._activity_active:
            self._recovery_done_for_activity = True


def write_network_qr_request() -> None:
    """Atomically publish a short-lived request for the network QR display."""
    directory = Path.home() / ".cache" / "photo-frame"
    directory.mkdir(parents=True, exist_ok=True)
    requested_at = utc_now()
    record = {
        "requested_at": requested_at.isoformat(),
        "expires_at": (
            requested_at + timedelta(seconds=NETWORK_QR_DISPLAY_S)
        ).isoformat(),
    }
    fd, temporary_name = tempfile.mkstemp(prefix=".network-qr-", dir=directory)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(record, handle, ensure_ascii=False)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, directory / NETWORK_QR_FILENAME)
    finally:
        temporary.unlink(missing_ok=True)


@dataclass(frozen=True)
class Event:
    state: str
    source: str
    timestamp: datetime
    pin: Optional[int] = None
    detail: Optional[dict[str, str | int]] = None

    def as_record(self) -> dict[str, str | int]:
        record: dict[str, str | int] = {
            "event": self.state,
            "timestamp": self.timestamp.isoformat(),
        }
        if self.pin is None:
            record["sensor"] = self.source
        else:
            record["pin"] = self.pin
        if self.detail is not None:
            record.update(self.detail)
        return record


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def write_event(event: Event, jsonl_path: Optional[Path]) -> None:
    record = event.as_record()
    line = f"{record['timestamp']} {event.source} {event.state}"
    if event.detail:
        line += " " + " ".join(
            f"{key}={value}" for key, value in event.detail.items()
        )
    print(line, flush=True)

    if jsonl_path is None:
        return

    jsonl_path.parent.mkdir(parents=True, exist_ok=True)
    with jsonl_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, separators=(",", ":")) + "\n")


def write_jsonl_record(record: dict[str, object], jsonl_path: Optional[Path]) -> None:
    if jsonl_path is None:
        return

    jsonl_path.parent.mkdir(parents=True, exist_ok=True)
    with jsonl_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, separators=(",", ":")) + "\n")
        handle.flush()


class DisplayAction(enum.Enum):
    """A display command the policy has decided on."""

    WAKE = "wake"
    SLEEP = "sleep"


class DisplayPolicy:
    """Decide wake and sleep transitions from presence events and time alone.

    The policy never runs a command and never reads the clock: callers pass
    ``now``, which is what makes the whole state machine testable without
    hardware.
    """

    def __init__(self, sleep_delay: float, enabled: bool = True) -> None:
        self.sleep_delay = max(0.0, float(sleep_delay))
        self.enabled = enabled
        self._awake = False
        self._deadline: Optional[float] = None
        self._zero_means_never = False
        self._activity_active = False

    def update_sleep_delay(self, sleep_delay: float, now: float) -> bool:
        """Apply a live setting and schedule sleep if the panel is awake and idle."""
        self.sleep_delay = max(0.0, float(sleep_delay))
        self._zero_means_never = self.sleep_delay == 0
        if self.sleep_delay <= 0:
            self._deadline = None
        elif self._awake and not self._activity_active:
            self._deadline = now + self.sleep_delay
        else:
            self._deadline = None
        return self._deadline is not None

    def set_enabled(self, enabled: bool) -> None:
        """Enable or pause display control without issuing a display command."""
        if self.enabled == enabled:
            return
        self.enabled = enabled
        self._deadline = None
        if enabled:
            # The display may have changed while control was paused. Treat its
            # state as unknown so the next presence/activity can wake it.
            self._awake = False
        else:
            self._activity_active = False

    def _get_awake(self) -> bool:
        return self._awake

    awake = property(_get_awake)

    def on_presence(
        self, detected: bool, now: float
    ) -> Optional[DisplayAction]:
        if not self.enabled:
            return None
        self._activity_active = detected
        if detected:
            self._deadline = None
            if self._awake:
                return None
            self._awake = True
            return DisplayAction.WAKE
        if self.sleep_delay <= 0:
            if self._zero_means_never:
                self._deadline = None
                return None
            if not self._awake:
                return None
            self._awake = False
            self._deadline = None
            return DisplayAction.SLEEP
        self._deadline = now + self.sleep_delay
        return None

    def on_activity(self, now: float) -> Optional[DisplayAction]:
        if not self.enabled:
            return None
        action = None
        if not self._awake:
            self._awake = True
            action = DisplayAction.WAKE
        if self.sleep_delay > 0 and not self._activity_active:
            self._deadline = now + self.sleep_delay
        return action

    def reconcile(self, display_on: bool, now: float) -> Optional[DisplayAction]:
        """Adopt the observed panel state and re-arm idle sleep when it is on."""
        if not self.enabled:
            return None
        if display_on and not self._awake:
            self._awake = True
            self._deadline = (
                now + self.sleep_delay
                if self.sleep_delay > 0 and not self._activity_active
                else None
            )
        elif not display_on and self._awake:
            self._awake = False
            self._deadline = None
        return None

    def tick(self, now: float) -> Optional[DisplayAction]:
        if not self.enabled or self._deadline is None:
            return None
        if now < self._deadline:
            return None
        self._deadline = None
        self._awake = False
        return DisplayAction.SLEEP


def parse_wlr_output(text: str, output_name: str) -> tuple[bool, Optional[str]]:
    """Return (enabled, mode) for one output from ``wlr-randr --json``."""
    try:
        document = json.loads(text)
    except (TypeError, ValueError):
        return False, None
    if not isinstance(document, list):
        return False, None
    for output in document:
        if not isinstance(output, dict) or output.get("name") != output_name:
            continue
        if not output.get("enabled"):
            return False, None
        mode = output.get("current_mode")
        if isinstance(mode, dict):
            try:
                return True, f"{int(mode['width'])}x{int(mode['height'])}"
            except (KeyError, TypeError, ValueError):
                return True, None
        # Some wlr-randr builds report the active mode only inside "modes".
        modes = output.get("modes")
        if isinstance(modes, list):
            for candidate in modes:
                if not isinstance(candidate, dict) or not candidate.get("current"):
                    continue
                try:
                    return True, f"{int(candidate['width'])}x{int(candidate['height'])}"
                except (KeyError, TypeError, ValueError):
                    return True, None
        return True, None
    return False, None


class DisplayController:
    def __init__(self, args: argparse.Namespace, enabled: bool = True):
        self.args = args
        self.policy = DisplayPolicy(
            sleep_delay=args.sleep_delay,
            enabled=args.display_control != "none" and enabled,
        )
        self.sleep_context: Optional[Event] = None
        self._last_display_verify: Optional[float] = None

    def handle_motion(self, event: Event, jsonl_path: Optional[Path]) -> None:
        if not self.policy.enabled:
            return
        detected = event.state.endswith("_started")
        action = self.policy.on_presence(detected, time.monotonic())
        if action is not None:
            self._apply(action, event, jsonl_path)
            return
        if detected:
            return
        self.sleep_context = event
        if self.args.sleep_delay > 0:
            print(
                f"Display sleep scheduled in {self.args.sleep_delay:.0f}s.",
                flush=True,
            )

    def handle_idle(self, event: Event, jsonl_path: Optional[Path]) -> None:
        """Nobody has been seen yet (startup); arm the sleep deadline."""
        self.handle_motion(event, jsonl_path)

    def handle_current_state(
        self,
        detected: Optional[bool],
        event_kind: str,
        source: str,
        jsonl_path: Optional[Path],
    ) -> None:
        """Apply the latest known sensor state after display control resumes."""
        if detected is None or not self.policy.enabled:
            return
        state = "started" if detected else "idle"
        self.handle_motion(
            Event(f"{event_kind}_{state}", source, utc_now()), jsonl_path
        )

    def handle_keyboard_activity(
        self, event: Event, jsonl_path: Optional[Path]
    ) -> None:
        if not self.policy.enabled:
            return
        action = self.policy.on_activity(time.monotonic())
        if action is not None:
            self._apply(action, event, jsonl_path)
        if self.args.sleep_delay > 0:
            self.sleep_context = Event(
                "keyboard_idle", event.source, utc_now(), event.pin
            )
            print(
                f"Display sleep scheduled in {self.args.sleep_delay:.0f}s.",
                flush=True,
            )

    def tick(self, jsonl_path: Optional[Path]) -> None:
        action = self.policy.tick(time.monotonic())
        if action is DisplayAction.SLEEP:
            event = self.sleep_context or Event("display_idle", "display", utc_now())
            self.sleep_context = None
            self._apply(action, event, jsonl_path)

        now = time.monotonic()
        if (
            self._last_display_verify is None
            or now - self._last_display_verify >= DISPLAY_VERIFY_S
        ):
            self._last_display_verify = now
            display_on = self.query_display_on()
            if display_on is not None:
                was_awake = self.policy.awake
                self.policy.reconcile(display_on, time.monotonic())
                if display_on and not was_awake and self.policy.awake:
                    write_event(
                        Event(
                            "display_reconciled",
                            "DisplayControl",
                            utc_now(),
                            detail={"panel": "on"},
                        ),
                        jsonl_path,
                    )

    def query_display_on(self) -> Optional[bool]:
        """Query the configured output when the selected backend supports it."""
        try:
            if self.args.display_control == "wlopm":
                completed = subprocess.run(
                    ["wlopm"],
                    check=True,
                    timeout=self.args.display_timeout,
                    env=self.environment(),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                for line in (completed.stdout or "").splitlines():
                    fields = line.split()
                    if (
                        len(fields) >= 2
                        and fields[0] == self.args.display_output
                        and fields[1] in ("on", "off")
                    ):
                        return fields[1] == "on"
                return None
            if self.args.display_control == "wlr-randr":
                completed = subprocess.run(
                    ["wlr-randr", "--json"],
                    check=True,
                    timeout=self.args.display_timeout,
                    env=self.environment(),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                output = completed.stdout or ""
                try:
                    document = json.loads(output)
                except (TypeError, ValueError):
                    return None
                if not isinstance(document, list):
                    return None
                enabled, _ = parse_wlr_output(output, self.args.display_output)
                return enabled
            return None
        except Exception:
            return None

    def _apply(
        self,
        action: DisplayAction,
        context: Event,
        jsonl_path: Optional[Path],
    ) -> None:
        if action is DisplayAction.WAKE:
            self.wake(context, jsonl_path)
        else:
            self.sleep(context, jsonl_path)

    def wake(self, event: Event, jsonl_path: Optional[Path]) -> None:
        self._run("on", event, jsonl_path, "display_wake")

    def sleep(self, event: Event, jsonl_path: Optional[Path]) -> None:
        self._run("off", event, jsonl_path, "display_sleep")

    def environment(self) -> Optional[dict[str, str]]:
        if self.args.display_control in ("xset", "xrandr"):
            env = os.environ.copy()
            env["DISPLAY"] = self.args.x_display
            env["XAUTHORITY"] = self.args.xauthority
            return env
        if self.args.display_control in ("wlr-randr", "wlopm"):
            env = os.environ.copy()
            env["XDG_RUNTIME_DIR"] = self.args.xdg_runtime_dir
            env["WAYLAND_DISPLAY"] = self.args.wayland_display
            return env
        return None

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

        env = self.environment()

        if action == "on" and self.args.display_control == "wlopm":
            # DPMS off can drop the HDMI link; labwc then substitutes a headless
            # output, so the panel comes back only when the real output is re-enabled.
            try:
                subprocess.run(
                    ["wlr-randr", "--output", self.args.display_output, "--on"],
                    check=True,
                    timeout=self.args.display_timeout,
                    env=env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    text=True,
                )
            except FileNotFoundError:
                print(
                    "WARNING: Display re-enable command not found: wlr-randr",
                    file=sys.stderr,
                    flush=True,
                )
            except subprocess.CalledProcessError as exc:
                message = exc.stderr.strip() if exc.stderr else str(exc)
                print(
                    f"WARNING: Display re-enable failed: {message}",
                    file=sys.stderr,
                    flush=True,
                )
            except subprocess.TimeoutExpired:
                print(
                    "WARNING: Display re-enable timed out.",
                    file=sys.stderr,
                    flush=True,
                )
            except OSError as exc:
                print(
                    f"WARNING: Display re-enable failed: {exc}",
                    file=sys.stderr,
                    flush=True,
                )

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
        if self.args.display_control == "wlopm":
            return [
                "wlopm",
                "--on" if action == "on" else "--off",
                self.args.display_output,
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
            display.handle_idle(
                Event("motion_idle", source, utc_now(), args.pin), args.log_jsonl
            )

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

    settings = read_behavior_settings()
    configured_sensitivity = settings.get("sensitivity")
    sensitivity = (
        canonical_sensitivity(configured_sensitivity)
        if isinstance(configured_sensitivity, str)
        and configured_sensitivity in SENSITIVITY_CHOICES
        else canonical_sensitivity(args.sensitivity)
    )
    initial_delay = valid_sleep_delay(settings.get("sleep_delay_s"))
    if initial_delay is not None:
        args.sleep_delay = initial_delay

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

    sensitivity_readbacks = apply_sensitivity(sensor, sensitivity)
    print(
        sensitivity_log_line("Sensitivity applied", sensitivity, sensitivity_readbacks),
        flush=True,
    )

    stopped = False
    last_state: Optional[bool] = None
    last_emit = 0.0
    last_env_log = time.monotonic()
    gesture_hold = GestureHold(
        GESTURE_THRESHOLD,
        GESTURE_HOLD_S,
        GESTURE_COOLDOWN_S,
        release=GESTURE_RELEASE,
    )
    anchor_guard = AnchorGuard(
        ANCHOR_DT_C,
        ANCHOR_QUIET_RAW,
        ANCHOR_QUIET_S,
        ANCHOR_SETTLE_S,
    )
    source = "STHS34PF80"
    event_kind = "activity" if args.detection == "either" else args.detection
    display = DisplayController(args, enabled=sensitivity != "off")
    # In the live settings contract, zero disables sleep. Preserve the policy's
    # existing CLI behavior for other sensor paths.
    display.policy.update_sleep_delay(args.sleep_delay, time.monotonic())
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
    next_settings_poll = time.monotonic() + 2.0
    sensitivity_write_warning_logged = False
    anchor_read_warning_logged = False
    anchor_reset_warning_logged = False
    try:
        while not stopped:
            now = time.monotonic()
            if now >= next_settings_poll:
                next_settings_poll = now + 2.0
                live_settings = read_behavior_settings()
                configured_sensitivity = live_settings.get("sensitivity")
                if (
                    isinstance(configured_sensitivity, str)
                    and configured_sensitivity in SENSITIVITY_CHOICES
                    and canonical_sensitivity(configured_sensitivity)
                    != sensitivity
                ):
                    old_sensitivity = sensitivity
                    new_sensitivity = canonical_sensitivity(configured_sensitivity)
                    try:
                        sensitivity_readbacks = apply_sensitivity(
                            sensor, new_sensitivity
                        )
                    except Exception as exc:
                        if not sensitivity_write_warning_logged:
                            print(
                                f"WARNING: Could not apply sensitivity level "
                                f"{new_sensitivity}; keeping "
                                f"{old_sensitivity} in use: {exc}",
                                file=sys.stderr,
                                flush=True,
                            )
                            sensitivity_write_warning_logged = True
                    else:
                        sensitivity = new_sensitivity
                        was_enabled = display.policy.enabled
                        display.policy.set_enabled(
                            args.display_control != "none" and sensitivity != "off"
                        )
                        if not was_enabled and display.policy.enabled:
                            display.handle_current_state(
                                last_state,
                                event_kind,
                                source,
                                args.log_jsonl,
                            )
                        print(
                            sensitivity_log_line(
                                "Sensitivity changed",
                                sensitivity,
                                sensitivity_readbacks,
                            ),
                            flush=True,
                        )
                updated_delay = valid_sleep_delay(
                    live_settings.get("sleep_delay_s")
                )
                if updated_delay is not None and updated_delay != args.sleep_delay:
                    old_delay = args.sleep_delay
                    moved = display.policy.update_sleep_delay(updated_delay, now)
                    args.sleep_delay = updated_delay
                    print(
                        f"Sleep delay updated: old={old_delay:g}s "
                        f"new={updated_delay:g}s "
                        f"pending_sleep_moved={'yes' if moved else 'no'}",
                        flush=True,
                    )

            if display.policy.enabled and keyboard.poll():
                display.handle_keyboard_activity(
                    Event("keyboard_activity_started", "Keyboard", utc_now()),
                    args.log_jsonl,
                )

            if sensor.data_ready:
                presence_value = sensor.presence_value
                if args.diagnostics:
                    ambient = sensor.ambient_temperature
                    object_value = sensor.object_temperature
                    compensated_value = sensor.compensated_object_temperature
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
                if (
                    args.log_jsonl is not None
                    and now - last_env_log >= ENV_LOG_INTERVAL_S
                ):
                    last_env_log = now
                    try:
                        if args.diagnostics:
                            env_ambient = ambient
                            env_object_value = object_value
                            env_compensated_value = compensated_value
                            env_motion_value = motion_value
                        else:
                            env_ambient = sensor.ambient_temperature
                            env_object_value = sensor.object_temperature
                            env_compensated_value = (
                                sensor.compensated_object_temperature
                            )
                            env_motion_value = sensor.motion_value

                        write_jsonl_record(
                            {
                                "event": ENV_LOG_EVENT,
                                "timestamp": utc_now().isoformat(),
                                "ambient": round(float(env_ambient), 2),
                                "object": int(env_object_value),
                                "compensated": int(env_compensated_value),
                                "presence_value": int(presence_value),
                                "motion_value": int(env_motion_value),
                                "presence": int(presence),
                                "motion": int(motion),
                            },
                            args.log_jsonl,
                        )
                    except Exception as exc:
                        print(
                            f"WARNING: Could not write environment sample: {exc}",
                            file=sys.stderr,
                            flush=True,
                        )

                if gesture_hold.update(presence_value, now):
                    try:
                        write_network_qr_request()
                    except OSError as exc:
                        print(
                            f"Could not write network QR request: {exc}",
                            file=sys.stderr,
                            flush=True,
                        )
                    write_event(
                        Event(
                            "gesture_hold",
                            source,
                            utc_now(),
                            detail={
                                "peak": gesture_hold.peak,
                                "samples": gesture_hold.samples,
                            },
                        ),
                        args.log_jsonl,
                    )

                if last_state is None:
                    last_state = detected
                    if detected:
                        event = Event(f"{event_kind}_started", source, utc_now())
                        write_event(event, args.log_jsonl)
                        display.handle_motion(event, args.log_jsonl)
                    elif display.args.display_control != "none":
                        display.handle_idle(
                            Event(f"{event_kind}_idle", source, utc_now()),
                            args.log_jsonl,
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

                try:
                    anchor_ambient = float(sensor.ambient_temperature)
                except Exception as exc:
                    if not anchor_read_warning_logged:
                        print(
                            f"WARNING: Could not read ambient temperature for "
                            f"anchor decision: {exc}",
                            file=sys.stderr,
                            flush=True,
                        )
                        anchor_read_warning_logged = True
                else:
                    previous_anchor = anchor_guard.reference_ambient
                    if anchor_guard.update(
                        anchor_ambient,
                        presence_value,
                        presence or motion,
                        now,
                    ):
                        assert previous_anchor is not None
                        dt = abs(anchor_ambient - previous_anchor)
                        try:
                            sensor._algorithm_reset()
                        except Exception as exc:
                            if not anchor_reset_warning_logged:
                                print(
                                    f"WARNING: Could not reset STHS34PF80 algorithm "
                                    f"for ambient re-anchor: {exc}",
                                    file=sys.stderr,
                                    flush=True,
                                )
                                anchor_reset_warning_logged = True
                        else:
                            anchor_guard.commit(anchor_ambient, now)
                            anchor_reset_warning_logged = False
                            write_event(
                                Event(
                                    "reanchored",
                                    source,
                                    utc_now(),
                                    detail={
                                        "dt": round(dt, 2),
                                        "ambient": round(anchor_ambient, 2),
                                        "pv": int(presence_value),
                                    },
                                ),
                                args.log_jsonl,
                            )

            display.tick(args.log_jsonl)
            time.sleep(
                min(
                    args.poll_interval,
                    max(0.0, next_settings_poll - time.monotonic()),
                )
            )
    except OSError as exc:
        print(f"I2C read failed: {exc}", file=sys.stderr)
        return 2
    finally:
        keyboard.close()

    return 0


def detect_session_type() -> str:
    """Best-effort answer to 'which display server am I talking to?'."""
    explicit = os.environ.get("XDG_SESSION_TYPE", "").strip().lower()
    if explicit in ("wayland", "x11"):
        return explicit
    if os.environ.get("WAYLAND_DISPLAY"):
        return "wayland"
    if os.environ.get("DISPLAY"):
        return "x11"
    return "unknown"


def run_display_probe(args: argparse.Namespace) -> int:
    """Print what the monitor would run and what the output currently is."""
    controller = DisplayController(args)
    print(f"Session type: {detect_session_type()}")
    print(f"Display control backend: {args.display_control}")
    print(f"Output name: {args.display_output}")

    for action in ("on", "off"):
        command = controller._command(action)
        rendered = " ".join(shlex.quote(part) for part in command) or "(none)"
        print(f"Command for {action}: {rendered}")

    if args.display_control == "wlr-randr":
        try:
            completed = subprocess.run(
                ["wlr-randr", "--json"],
                check=False,
                timeout=args.display_timeout,
                env=controller.environment(),
                capture_output=True,
                text=True,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            print(f"Current output state: could not query wlr-randr ({exc})")
            return 1
        enabled, mode = parse_wlr_output(completed.stdout or "", args.display_output)
        print(f"Current output state: enabled={enabled} mode={mode}")
        if completed.returncode != 0:
            print(f"wlr-randr exited {completed.returncode}: {completed.stderr.strip()}")
            return 1
        return 0

    if args.display_control == "wlopm":
        try:
            completed = subprocess.run(
                ["wlopm"],
                check=False,
                timeout=args.display_timeout,
                env=controller.environment(),
                capture_output=True,
                text=True,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            print(f"Current output state: could not query wlopm ({exc})")
            return 1
        for line in (completed.stdout or "").splitlines():
            fields = line.split()
            if fields and fields[0] == args.display_output:
                state = fields[1] if len(fields) > 1 else "unknown"
                print(f"Current output state: {state}")
                break
        else:
            print(f"Current output state: {args.display_output} not found")
        if completed.returncode != 0:
            print(f"wlopm exited {completed.returncode}: {completed.stderr.strip()}")
            return 1
        return 0

    if args.display_control == "xrandr":
        try:
            completed = subprocess.run(
                ["xrandr", "--query"],
                check=False,
                timeout=args.display_timeout,
                env=controller.environment(),
                capture_output=True,
                text=True,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            print(f"Current output state: could not query xrandr ({exc})")
            return 1
        for line in (completed.stdout or "").splitlines():
            if line.split(maxsplit=1)[0:1] == [args.display_output]:
                print(f"Current output state: {line.strip()}")
                break
        else:
            print(f"Current output state: {args.display_output} not found")
        return 0 if completed.returncode == 0 else 1

    print("Current output state: not queryable for this backend")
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
        "--sensitivity",
        choices=SENSITIVITY_CHOICES,
        default="normal",
        help="STHS34PF80 sensitivity level. Default: normal.",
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
        choices=(
            "none",
            "vcgencmd",
            "wlr-randr",
            "wlopm",
            "xset",
            "xrandr",
            "command",
        ),
        default="none",
        help=(
            "How to control the attached monitor. wlopm uses DPMS power management "
            "and keeps the output alive, unlike wlr-randr --off, which removes it "
            "and breaks Qt kiosks. Default: none."
        ),
    )
    parser.add_argument(
        "--display-output",
        default="HDMI-A-1",
        help="Display output name for wlr-randr/wlopm/xrandr. Default: HDMI-A-1.",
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
        "--display-probe",
        action="store_true",
        help=(
            "Print the detected session type, the exact display commands, and "
            "the current output state, then exit."
        ),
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
    if args.display_probe:
        return run_display_probe(args)
    if args.mock:
        return run_mock(args)
    if args.sensor == "gpio":
        return run_gpio(args)
    return run_sths34pf80(args)


if __name__ == "__main__":
    raise SystemExit(main())
