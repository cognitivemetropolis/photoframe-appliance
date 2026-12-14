"""Regression tests for the caller-clocked gesture hold detector."""

import pir_monitor


THRESHOLD = pir_monitor.GESTURE_THRESHOLD
RELEASE = pir_monitor.GESTURE_RELEASE


def make_detector(hold_s=3, cooldown_s=2, release=RELEASE):
    return pir_monitor.GestureHold(
        threshold=THRESHOLD,
        hold_s=hold_s,
        cooldown_s=cooldown_s,
        release=release,
    )


def test_sustained_signal_fires_once_at_hold_duration():
    below_hold = make_detector()
    assert below_hold.update(15000, 0) is False
    assert below_hold.update(15000, 2) is False

    detector = make_detector()
    assert [detector.update(15000, now) for now in range(4)] == [
        False,
        False,
        False,
        True,
    ]
    assert [detector.update(15000, now) for now in range(4, 10)] == [
        False,
        False,
        False,
        False,
        False,
        False,
    ]


def test_below_threshold_never_fires():
    detector = make_detector()
    assert all(
        detector.update(THRESHOLD - 1, now) is False
        for now in range(0, 1001)
    )


def test_between_threshold_and_release_resets_partial_hold():
    detector = make_detector(
        hold_s=pir_monitor.GESTURE_HOLD_S,
        cooldown_s=pir_monitor.GESTURE_COOLDOWN_S,
    )

    for now in range(21):
        assert detector.update(8000, now) is False
    for now in range(21, 37):
        assert detector.update(15000, now) is False

    # Only the 15000 readings count: fire at 30 seconds from their first sample.
    assert [detector.update(15000, now) for now in range(37, 52)] == [
        False,
        False,
        False,
        False,
        False,
        False,
        False,
        False,
        False,
        False,
        False,
        False,
        False,
        False,
        True,
    ]


def test_fired_gesture_requires_release_before_rearming():
    detector = make_detector()
    assert [detector.update(15000, now) for now in range(4)] == [
        False,
        False,
        False,
        True,
    ]

    # A latched high reading must not repeatedly fire, even over many minutes.
    assert all(
        detector.update(15000, now) is False
        for now in range(4, 605)
    )

    assert detector.update(200, 605) is False
    assert [detector.update(15000, now) for now in range(606, 610)] == [
        False,
        False,
        False,
        True,
    ]


def test_cooldown_blocks_second_hold_until_it_expires():
    detector = make_detector(cooldown_s=5)
    assert [detector.update(15000, now) for now in range(4)] == [
        False,
        False,
        False,
        True,
    ]

    assert detector.update(200, 4) is False
    assert [detector.update(15000, now) for now in range(4, 8)] == [
        False,
        False,
        False,
        False,
    ]
    assert detector.update(15000, 8) is True


def test_peak_and_samples_describe_hold_and_reset_with_it():
    detector = make_detector()
    assert [
        detector.update(value, now)
        for now, value in enumerate((13000, 17000, 14000, 16000))
    ] == [False, False, False, True]
    assert detector.peak == 17000
    assert detector.samples == 4

    # Release re-arms the detector and clears the completed hold's statistics.
    assert detector.update(200, 4) is False
    assert detector.peak == 0
    assert detector.samples == 0

    assert detector.update(15000, 5) is False
    assert detector.peak == 15000
    assert detector.samples == 1
    assert detector.update(8000, 6) is False
    assert detector.peak == 0
    assert detector.samples == 0


def test_negative_values_are_measured_by_magnitude():
    positive = make_detector()
    negative = make_detector()
    positive_results = [positive.update(15000, now) for now in range(4)]
    negative_results = [negative.update(-15000, now) for now in range(4)]

    assert negative_results == positive_results == [False, False, False, True]
    assert negative.peak == positive.peak == 15000
    assert negative.samples == positive.samples == 4


def test_release_at_or_above_threshold_is_clamped():
    for configured_release in (THRESHOLD, THRESHOLD + 5000):
        detector = make_detector(release=configured_release)
        assert detector.release == THRESHOLD
        assert all(
            detector.update(THRESHOLD - 1, now) is False
            for now in range(4)
        )
        assert [detector.update(THRESHOLD, now) for now in range(4, 8)] == [
            False,
            False,
            False,
            True,
        ]
