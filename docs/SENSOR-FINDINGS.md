# Sensor logic findings

Static comparison of `docs/SENSOR-LOGIC.md` with the sensor monitor. Findings 1–5 have been addressed locally. The frame's persisted sensitivity and deployment status still require verification on the device.

## Functional findings

### 1. Resolved locally: anchor guard recovers an already-latched activity flag

**Locations:** `AnchorGuard.update()` and the anchor-reset block in `run_sths34pf80()`; `docs/SENSOR-LOGIC.md` §§5–6

After five minutes of continuous activity, a ≥0.3 °C ambient shift permits one recovery reset even if activity remains active or the presence value exceeds 200. The accepted risk is documented: a real still subject may not retrigger after reset and the display may sleep.

### 2. Resolved: `normal` sensitivity now disables absolute mode

**Locations:** `SENSITIVITY_LEVELS`, `apply_sensitivity()`; `docs/SENSOR-LOGIC.md` §§1, 3

`apply_sensitivity()` honors the table's third value: normal clears `SEL_ABS`, while high and maximum set it. Ambient compensation remains enabled at every active level, and unrelated `ALGO_CONFIG` bits are preserved. The conflicting statement in §1 of the sensor logic document now matches §3. A regression test covers switching from an absolute-mode level to normal.

### 3. Resolved locally: changing sleep delay from zero re-arms idle sleep

**Locations:** `DisplayPolicy.update_sleep_delay()` and the live settings poll in `run_sths34pf80()`; `docs/SENSOR-LOGIC.md` §4

Changing the delay to a positive value now arms a deadline immediately if the panel is awake and idle. If activity is still present, it waits for activity to end before arming. Tests cover both transitions.

### 4. Resolved locally: failed anchor resets do not advance the guard

**Locations:** `AnchorGuard.update()` / `AnchorGuard.commit()` and the anchor-reset block in `run_sths34pf80()`

The guard now proposes an anchor without advancing its reference. The caller commits the new reference and emits `reanchored` only after `_algorithm_reset()` succeeds; failures remain eligible for retry.

### 5. Resolved locally: re-enabling display control applies current sensor state

**Locations:** `DisplayController.handle_current_state()` and the sensitivity transition in `run_sths34pf80()`

When sensitivity changes from `off` to an active level, the controller now applies the latest known sensor state immediately. If activity is present, it wakes the display without waiting for another edge.

## Local display reconciliation and deployment status

Periodic display-state verification and reconciliation are present locally: `DISPLAY_VERIFY_S` is 30 seconds, and `DisplayController.tick()` queries the panel and calls `reconcile()`. Tests cover an external wake and idle sleep deadline. Deployment status still needs verification on the frame.

## Configuration/documentation discrepancies

- **Persisted sensitivity:** The app fallback is `normal` (`photoapp/app.py:133–142`); the document's December 2026 measurement snapshot records `high`. Verify the frame's saved setting before describing it as current.
- **Sampling description — resolved:** `docs/SENSOR-LOGIC.md` now says presence values and flags are read each sample; ambient, object, compensated-object, and motion values are fetched for diagnostics or the once-a-minute environment record.
