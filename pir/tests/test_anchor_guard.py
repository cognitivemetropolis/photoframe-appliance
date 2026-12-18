"""Regression tests for the caller-clocked ambient anchor guard."""

import pir_monitor


ANCHOR_DT_C = pir_monitor.ANCHOR_DT_C
ANCHOR_QUIET_RAW = pir_monitor.ANCHOR_QUIET_RAW
ANCHOR_QUIET_S = pir_monitor.ANCHOR_QUIET_S
ANCHOR_SETTLE_S = pir_monitor.ANCHOR_SETTLE_S


def make_guard():
    return pir_monitor.AnchorGuard(
        anchor_dt_c=ANCHOR_DT_C,
        quiet_raw=ANCHOR_QUIET_RAW,
        quiet_s=ANCHOR_QUIET_S,
        settle_s=ANCHOR_SETTLE_S,
    )


def test_first_update_only_establishes_reference():
    guard = make_guard()

    assert guard.update(27.4, 0, False, 0) is False
    assert guard.reference_ambient == 27.4
    assert guard.last_anchor_at == 0


def test_activity_active_prevents_reanchoring_despite_temperature_movement():
    guard = make_guard()
    assert guard.update(27.0, 0, False, 0) is False

    assert guard.update(27.4, 0, True, 10) is False
    assert guard.update(27.8, 0, True, 20) is False
    assert guard.reference_ambient == 27.0


def test_activity_must_be_ended_for_full_quiet_period():
    guard = make_guard()
    assert guard.update(27.0, 0, False, 0) is False
    assert guard.update(27.0, 0, True, 10) is False
    assert guard.update(27.0, 0, False, 20) is False

    assert guard.update(
        27.0 + ANCHOR_DT_C, 0, False, 20 + ANCHOR_QUIET_S - 0.1
    ) is False
    assert guard.reference_ambient == 27.0


def test_signal_above_quiet_limit_prevents_reanchoring():
    guard = make_guard()
    assert guard.update(27.0, 0, False, 0) is False

    assert guard.update(
        27.0 + ANCHOR_DT_C,
        -(ANCHOR_QUIET_RAW + 1),
        False,
        ANCHOR_QUIET_S,
    ) is False
    assert guard.reference_ambient == 27.0


def test_reanchors_after_activity_quiet_room_and_temperature_drift():
    guard = make_guard()
    assert guard.update(27.0, 0, False, 0) is False
    assert guard.update(27.0, 0, True, 10) is False
    assert guard.update(27.0, 0, False, 20) is False

    assert guard.update(
        27.0 + ANCHOR_DT_C, 20, False, 20 + ANCHOR_QUIET_S
    ) is True


def test_reanchor_updates_reference_for_subsequent_drift():
    guard = make_guard()
    reference = 26.9
    first_drift = reference + ANCHOR_DT_C
    second_drift = first_drift + ANCHOR_DT_C
    assert guard.update(reference, 0, False, 0) is False

    assert guard.update(first_drift, 0, False, ANCHOR_QUIET_S) is True
    guard.commit(first_drift, ANCHOR_QUIET_S)
    assert guard.reference_ambient == first_drift
    assert guard.update(
        first_drift, 0, False, ANCHOR_QUIET_S + ANCHOR_SETTLE_S
    ) is False
    assert guard.update(
        second_drift, 0, False, ANCHOR_QUIET_S + 2 * ANCHOR_SETTLE_S
    ) is True


def test_previous_anchor_settle_period_blocks_another_reanchor():
    guard = make_guard()
    reference = 26.9
    first_drift = reference + ANCHOR_DT_C
    next_drift = first_drift + ANCHOR_DT_C
    assert guard.update(reference, 0, False, 0) is False
    assert guard.update(first_drift, 0, False, ANCHOR_QUIET_S) is True
    guard.commit(first_drift, ANCHOR_QUIET_S)

    assert guard.update(
        next_drift,
        0,
        False,
        ANCHOR_QUIET_S + ANCHOR_SETTLE_S - 0.1,
    ) is False
    assert guard.update(
        next_drift, 0, False, ANCHOR_QUIET_S + ANCHOR_SETTLE_S
    ) is True


def test_negative_temperature_drift_reanchors_by_magnitude():
    positive = make_guard()
    negative = make_guard()
    assert positive.update(27.0, 0, False, 0) is False
    assert negative.update(27.0, 0, False, 0) is False

    quiet_at = ANCHOR_QUIET_S
    assert positive.update(27.4, 0, False, quiet_at) is True
    assert negative.update(26.6, 0, False, quiet_at) is True


def test_candidate_does_not_advance_anchor_until_reset_is_committed():
    guard = make_guard()
    assert guard.update(27.0, 0, False, 0) is False

    assert guard.update(27.4, 0, False, ANCHOR_QUIET_S) is True
    assert guard.reference_ambient == 27.0
    assert guard.last_anchor_at == 0

    # If the caller's reset failed, the same candidate remains eligible.
    assert guard.update(27.4, 0, False, ANCHOR_QUIET_S + 1) is True
    guard.commit(27.4, ANCHOR_QUIET_S + 1)
    assert guard.reference_ambient == 27.4
    assert guard.last_anchor_at == ANCHOR_QUIET_S + 1


def test_stuck_activity_recovers_after_five_minutes_and_temperature_drift():
    guard = make_guard()
    assert guard.update(27.0, 0, False, 0) is False
    assert guard.update(27.0, 500, True, 10) is False

    recovered_ambient = 27.0 + ANCHOR_DT_C
    assert guard.update(recovered_ambient, 800, True, 10 + 299.9) is False
    assert guard.update(recovered_ambient, 800, True, 310) is True
    guard.commit(recovered_ambient, 310)

    # Permit one recovery reset per continuous activity latch.
    assert guard.update(27.0 + 2 * ANCHOR_DT_C, 900, True, 620) is False


def test_stuck_activity_without_temperature_drift_does_not_recover():
    guard = make_guard()
    assert guard.update(27.0, 0, False, 0) is False
    assert guard.update(27.0, 500, True, 10) is False

    assert guard.update(27.0, 800, True, 10 + 600) is False
