# Sensor logic — what the STHS34PF80 measures and how it drives the display

This document describes the presence sensing on the photo frame in plain terms: what the
sensor chip reports, what each number means, how those numbers are compared against
thresholds, and how the display turns on and off as a result. It describes behaviour, not
code; the code is `pir/pir_monitor.py` and its tests are in `pir/tests/`.

Numbers marked **measured** were observed on this unit (December 2026) and are recorded so
that a future change can be checked against reality rather than intuition.

---

## 1. What the chip measures

The STHS34PF80 is a thermopile infrared sensor at I²C address `0x5A` on bus 1. It has two
photodiode channels, a thermistor for its own temperature, and two embedded algorithms
(presence and motion) that run inside the chip. It reports six things:

| Quantity | Unit | What it physically is |
|---|---|---|
| **Ambient temperature** | °C | The temperature of the sensor die itself. **It is not room temperature** — the die sits inside the case and follows the room only loosely and slowly. |
| **Object temperature (raw)** | signed 16-bit counts (LSB) | The infrared power arriving through the aperture, expressed as a temperature difference. Warmer object = larger (less negative) number. |
| **Compensated object temperature** | LSB | The same reading with the die's own temperature change subtracted: `raw + sensitivity × (die_temperature − die_temperature_at_last_anchor)`. Designed to give a reading that does not move when the room warms. |
| **Presence value** (`TPRESENCE`) | LSB | The slowly-varying component of the compensated reading, compared against `PRESENCE_THS`. With absolute mode on, **both signs count**, so an approaching body (negative swing) and a retreating one (positive swing) both register. |
| **Motion value** (`TMOTION`) | LSB | The fast-changing component of the same reading, compared against `MOTION_THS`. It responds to movement, not to a still body. |
| **Flags** (`PRES_FLAG`, `MOT_FLAG`) | on/off | The chip's own decisions: it compares the values above with the thresholds and latches a boolean, with 50 LSB of hysteresis. |

Every sensor sample reads the presence value and both activity flags. Ambient temperature,
raw and compensated object values, and the motion value are read for diagnostics or when the
once-a-minute `environment` record is written; they are not all fetched on every normal sample.

### The two embedded algorithms

The chip does the threshold comparison itself; the monitor does not reimplement it.

- **Presence algorithm** — smooths the compensated reading heavily (low-pass, ODR/50) and
  compares it with `PRESENCE_THS`. It is the one that decides "a person is here".
- **Motion algorithm** — smooths much less (ODR/20) and compares with `MOTION_THS`. It is the
  one that notices someone walking in.

Both use 50 LSB of hysteresis, so a signal must fall back by that margin below the trip point
before the flag clears. **This matters:** a signal that drifts far past the threshold (see §6)
does not clear when it merely returns toward it — it has to come back within 50 LSB, or the
chip has to be reset.

Three configuration bits change how they behave:

- `SEL_ABS` — makes the comparison absolute, so both signs of swing trip it. **On** for `high`
  and `maximum`; **off** for `normal`, which responds to positive swings only.
- `COMP_TYPE` — enables the ambient compensation described above. **On.** It defaults to off
  in the chip, and leaving it off was the cause of a fault described in §6.
- Gain (`GAIN` in `CTRL0`) — divides the signal by 8 to avoid saturation and disables the
  embedded algorithms. **Never used on this frame**; "wide mode" is the opposite of sensitive.

---

## 2. What each quantity does to the display

The chain, in order:

```
sensor sample (≈1 Hz, polled every 0.2 s)
        │
        ├─ PRES_FLAG or MOT_FLAG set?  ──yes──►  "activity" → WAKE the panel
        │                                        (deployed mode is `either`)
        │
        └─ no flag set  ──►  no activity
                                  │
                                  └─► when activity has been off for the sleep delay
                                      → SLEEP the panel (DPMS off)
```

| Signal | Effect on the display | Threshold in effect |
|---|---|---|
| `PRES_FLAG` (presence) | Wakes the panel; keeps it awake while set | `PRESENCE_THS` = **120** counts (level *high*) |
| `MOT_FLAG` (motion) | Wakes the panel; keeps it awake while set | `MOTION_THS` = **120** counts |
| both flags clear | Starts the sleep countdown | delay = **30 s** (page setting) |
| `TPRESENCE` ≥ 12,000 for 30 s | Does not affect sleep — paints the guest WiFi QR for 60 s | `GESTURE_THRESHOLD` = **12,000** |
| ambient temperature | Not a display control; used to decide when the compensation anchor is stale | 0.3 °C of movement |

Deployed detection mode is **`either`**: presence *or* motion wakes the panel. Presence alone
was the original setting and missed people walking past, because a walker's signal can be
mostly motion and can swing negative.

---

## 3. The thresholds, and what they are worth in perception

Sensitivity is a table of two numbers, not a gain setting. The page's dropdown selects a row:

| Level | `PRESENCE_THS` | `MOTION_THS` | `SEL_ABS` | Meaning |
|---|---|---|---|---|
| **off** | — | — | — | Thresholds not written; display control paused |
| **normal** | 200 | 200 | off | Least sensitive; ignores small swings and most thermal drift |
| **high** | 120 | 120 | on | Setting recorded for this frame's December 2026 measurements |
| **maximum** | 80 | 80 | on | Most sensitive; closest to the empty-room noise floor |

`normal` and `high` differ in two ways at once, and that is deliberate: `normal` is also the
level without absolute mode, so it only reacts to one sign of swing.

### Measured signal levels (this unit, this case, this aperture)

| Situation | `TPRESENCE` / `TMOTION` magnitude | Against the 120 trip point |
|---|---|---|
| Empty room, nobody present | ±30 (noise) | 4× below — clean |
| Empty room, in the finished case | median 17, range −22 … +46 | comfortably below |
| **Person standing still, 10 ft away** | **≈50** | **below 120 — not reliably detected** |
| Person walking, 10 ft away | −2,582 … +5,393 | 20–45× above — certain |
| Person walking, 2–3 ft away | several thousand | certain |
| **Hand held ~3 in in front of the sensor** | **≈22,000** (±400 at plateau) | far above; this is the gesture band |
| 20 photo uploads in a row (CPU busy) | median 9, peak 45 | no false triggers |
| Case thermal drift *(fault, §6)* | up to −4,500 | **looks exactly like a walker** |

Two consequences worth stating plainly:

1. **A still person ten feet away is below the threshold by design.** The chip's presence
   channel is a slow integrator; what it reliably catches at distance is movement. Sitting
   motionless in a chair is not what this appliance detects.
2. **Thermal drift and a walking person produce the same magnitude.** That is the entire
   difficulty of this sensor in this enclosure, and the reason §6 exists.

### The gesture band

The QR hand-hold deliberately sits far above every presence band so it cannot be triggered by
someone simply standing at the frame: **12,000 LSB sustained 30 s**, with the counter re-arming
only after the signal falls below **600** and a **60 s** cooldown between fires. A working hold
is about 40 seconds of hand time, because the rise (~1.5 s) and decay (~4 s) do not count
toward the 30.

---

## 4. How the sleep delay governs behaviour

The page setting `sleep_delay_s` (0–3600, default 30) is the only timing knob an owner has. It
is read live every 2 seconds; no restart is needed.

| Setting | Behaviour |
|---|---|
| **0** | Never sleeps. The panel stays on indefinitely once woken. |
| **30** (default) | Sleeps 30 s after the last activity. |
| **300** | Sleeps five minutes after the last activity. |
| **3600** | Sleeps an hour after the last activity. |

Mechanics:

- **Wake is immediate.** In a real walk-in test the panel was on **107 ms** after
  `activity_started`; there is no dwell time before waking.
- **Sleep is deferred.** When activity ends, a deadline is set to `now + sleep_delay`. Any new
  activity cancels it and re-arms on the next end.
- **The panel state is verified every 30 s** against the actual output, and adopted if it
  disagrees with what the monitor last commanded. A panel lit by anything else (a manual
  `wlopm --on`, a wall switch, an HDMI re-plug) is noticed, logged as `display_reconciled`, and
  given an idle deadline — it is not left lit indefinitely.
- **Raising the delay from 0 re-arms sleep** if the panel is awake with activity off; if
  activity is present it waits for the activity to end.
- **Changing the delay mid-countdown rebases the deadline** from the moment of the change; it
  does not restart from the last activity. Changing from zero to a positive delay while the
  panel is awake and idle starts a new countdown immediately; while activity is active, sleep
  remains unarmed until activity ends.
- **Debounce is 0.2 s**, so a single flickering sample does not produce a burst of events.
- **Display commands are two-step on this panel:** re-enable the output (`wlr-randr --on`), then
  DPMS on (`wlopm --on`). Sleeping is single-step (`wlopm --off`); bare `wlr-randr --off` breaks
  the kiosk.

### State diagram

```
                 flag appears                    deadline expires
   ┌─────────┐  ─────────────►  ┌──────────┐  ───────────────────►  ┌────────┐
   │  ASLEEP │                  │  AWAKE   │                        │ ASLEEP │
   └─────────┘  ◄─────────────  └──────────┘  ◄───────────────────  └────────┘
        ▲         (no path)          │ flag disappears                deadline
        │                            └──► arm timer (sleep_delay_s)     armed
        └── algorithm reset (anchor re-anchor) clears a stuck flag
```

---

## 5. The compensation anchor

The compensated reading is relative to the die temperature **at the moment the algorithm was
last initialised** (`TAMBIENTZERO`). As the die moves away from that temperature the
compensation term grows, and its residual lands in the presence value:

- anchored at a stable temperature: **`presence_value` −34 / −20** — flat, flags clear
- anchored during a fast warm-up: **≈ −500** — above the 120 threshold, flags set

During ordinary operation, the anchor is refreshed by an algorithm reset when these conditions
hold. The guard only records the new anchor after the reset succeeds:

| Condition | Value | Why |
|---|---|---|
| die temperature moved since the anchor | ≥ **0.3 °C** | below that the residual is under the threshold |
| activity has been off | ≥ **60 s** | a reset clears presence unconditionally |
| `|presence_value|` | ≤ **200** | something is producing signal; do not wipe it |
| since the previous reset | ≥ **5 s** | let the algorithm settle |

### Recovery from a sustained latch

If activity remains latched for **5 minutes** and ambient temperature has shifted by at least
**0.3 °C** since the last successful anchor, the monitor attempts a recovery reset even if the
presence value is high or a person may still be present. It attempts this only once during that
continuous activity episode. A failed reset does not advance the anchor, so the monitor retries
on later samples and records `reanchored` only after success.

This deliberately accepts a risk: a reset can clear detection of a real, still subject. If the
subject does not trigger the sensor again, the display may sleep. A still subject may be missed
at any distance; this is an accepted tradeoff for recovering from a thermal-drift latch.

Each re-anchor is written to the journal as `reanchored dt=… ambient=… pv=…`, which makes the
thermal history of the appliance visible.

---

## 6. Failure modes seen on this unit

| Symptom | Cause | Status |
|---|---|---|
| Presence latched for **hours** (3 h, 8 h 22 m, 2 h 41 m, 10 h 54 m, 4 h 04 m measured) | Ambient compensation was **off** (`COMP_TYPE` defaults to 0 and the code wrote `ALGO_CONFIG = 0x02`, the absolute-mode bit alone). The raw reading then tracks die temperature at **−2,023 counts/°C**, so a normal 2–3 °C room swing is ~6,000 counts against a 120 threshold — 57× over. The tell is that `object` and `compensated` read **identically**. | Fixed: `COMP_TYPE` is now on (`algo_config=0x06`). Twenty consecutive hours have since run inside ±60. |
| Drift still accumulating during a warm-up | The anchor was captured mid-ramp; the residual (-300 … -400 counts/°C) crosses the threshold after ~0.3 °C | Largely fixed by the anchor guard |
| **Latch that the anchor guard cannot clear** | Thermal drift can set activity and keep both the quiet-period and `|pv| ≤ 200` gates closed. | **Recovery implemented locally:** after a 5-minute continuous latch and ≥0.3 °C ambient shift, reset is attempted even if activity is present. This may miss a still subject; that risk is accepted. |
| Panel stays lit with no presence | Sleep is edge-triggered: a manual wake or external panel change can leave the policy unaware of the real state. | **Reconciliation implemented locally:** panel state is checked every 30 s and an externally-awake idle panel gets a sleep deadline. Deployment status must be verified on the frame. |
| False gesture fires in a latched room | While a flag is stuck, the raw value stays elevated, so the detector saw one endless hold and re-fired every 60 s cooldown | Fixed by raising the gesture threshold to 12,000 and re-arming only below 600 |

Two theories that were tested and are **wrong**, recorded so they are not revived:

- *"The display or its backlight heats the case."* Forcing the panel off and on for minutes with
  the services untouched left the SoC flat (39.7–41.3 °C lit vs 40.2–40.8 °C dark), and across
  42 wakes the die temperature changed +0.04 °C in the wake minute. The panel is a consequence
  of a latch, never a cause.
- *"The room is colder at night, so it latches at night."* The die settles into two levels
  ~2 °C apart (25.5–26 °C and 27.5–28.5 °C) — the house heating cycling — and latches occurred
  at 15:17, 17:43, 23:05 and overnight alike.

---

## 7. What to look for in the journal

| Line | Meaning |
|---|---|
| `Sensitivity applied: level=… SEL_ABS=… COMP_TYPE=… readback=[algo_config=0x06,…]` | Startup registers. `0x06` is correct; `0x02` means compensation is **off**. |
| `activity_started` / `activity_ended` | The display decision input. A start followed by an end **hours** later is a latch. |
| `display_wake` / `display_sleep` | The actual commands issued, with the delay between them visible. |
| `reanchored dt=… ambient=… pv=…` | A successful anchor reset. Ordinary re-anchors require `|pv|` ≤200; latch-recovery resets may record a larger value. |
| `gesture_hold` | The QR request fired; detail carries `peak` and `samples`. Wrong values mean someone stood too close or the threshold is wrong. |
| `environment` (JSONL, 1/min) | `ambient`, `object`, `compensated`, `presence_value`, `motion_value`, both flags. The primary diagnostic: `object` and `compensated` **identical** = compensation off. |

The reproductions of these logs are in `logs/pir-events.jsonl` (rotated weekly, 8 kept) and
journald (persistent, 1 month).

---

## 8. Summary of the documented configuration snapshot

| Item | Value |
|---|---|
| Detection mode | `either` (presence **or** motion) |
| Sensitivity | `high` recorded for the measurement snapshot — thresholds 120, `SEL_ABS` on, `COMP_TYPE` on; verify the frame's persisted setting |
| Hysteresis | chip defaults (50 LSB) |
| Sleep delay | 30 s, live-adjustable 0–3600 (0 = never) |
| Debounce | 0.2 s |
| Display backend | `wlopm` on output `HDMI-A-1`, two-step wake |
| Anchor guard | Normal: 0.3 °C / 60 s quiet / `|pv|` ≤ 200 / 5 s settle; recovery: 5-minute latch plus 0.3 °C drift |
| Gesture | 12,000 for 30 s, re-arm below 600, cooldown 60 s, QR shown 60 s |
| Environment logging | one record per minute |
