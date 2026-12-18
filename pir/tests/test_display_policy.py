"""Display policy: every wake/sleep decision, no hardware, no clock."""

import json
from argparse import Namespace

import pir_monitor
from pir_monitor import (
    DisplayAction,
    DisplayController,
    DisplayPolicy,
    parse_wlr_output,
)


def policy(delay=30.0, enabled=True):
    return DisplayPolicy(sleep_delay=delay, enabled=enabled)


def test_disabled_policy_never_acts():
    p = policy(enabled=False)
    assert p.on_presence(True, now=0.0) is None
    assert p.on_presence(False, now=1.0) is None
    assert p.on_activity(now=2.0) is None
    assert p.tick(now=10_000.0) is None
    assert p.awake is False


def test_first_presence_wakes_once():
    p = policy()
    assert p.on_presence(True, now=100.0) is DisplayAction.WAKE
    assert p.awake is True
    # A person moving continuously must not re-issue the wake command.
    assert p.on_presence(True, now=101.0) is None
    assert p.on_presence(True, now=102.0) is None


def test_sleep_is_scheduled_after_delay():
    p = policy(delay=30.0)
    p.on_presence(True, now=100.0)
    assert p.on_presence(False, now=110.0) is None
    assert p.tick(now=139.9) is None
    assert p.tick(now=140.0) is DisplayAction.SLEEP
    assert p.awake is False
    # Sleep fires exactly once.
    assert p.tick(now=141.0) is None
    assert p.tick(now=10_000.0) is None


def test_presence_while_awake_cancels_pending_sleep():
    p = policy(delay=30.0)
    p.on_presence(True, now=100.0)
    p.on_presence(False, now=110.0)
    assert p.on_presence(True, now=120.0) is None
    assert p.tick(now=400.0) is None
    assert p.awake is True


def test_zero_delay_sleeps_immediately():
    p = policy(delay=0.0)
    assert p.on_presence(True, now=1.0) is DisplayAction.WAKE
    assert p.on_presence(False, now=2.0) is DisplayAction.SLEEP
    assert p.on_presence(False, now=3.0) is None  # already asleep


def test_activity_wakes_and_always_arms_sleep():
    p = policy(delay=15.0)
    assert p.on_activity(now=5.0) is DisplayAction.WAKE
    assert p.on_activity(now=6.0) is None
    assert p.tick(now=20.9) is None
    assert p.tick(now=21.0) is DisplayAction.SLEEP


def test_activity_does_not_arm_when_delay_is_zero():
    p = policy(delay=0.0)
    p.on_activity(now=1.0)
    assert p.tick(now=500.0) is None
    assert p.awake is True


def test_sleep_before_any_wake_is_allowed():
    # Startup with nobody in the room: the policy may report sleep once.
    p = policy(delay=30.0)
    assert p.on_presence(False, now=1.0) is None
    assert p.tick(now=31.0) is DisplayAction.SLEEP


def test_repeated_end_events_do_not_stack_deadlines():
    p = policy(delay=10.0)
    p.on_presence(True, now=0.0)
    p.on_presence(False, now=1.0)
    p.on_presence(False, now=5.0)
    assert p.tick(now=11.0) is None   # deadline was re-armed at 15
    assert p.tick(now=15.0) is DisplayAction.SLEEP


def test_zero_to_positive_delay_arms_sleep_when_awake_and_idle():
    p = policy(delay=0.0)
    p.on_presence(True, now=1.0)
    p.update_sleep_delay(0.0, now=2.0)
    assert p.on_presence(False, now=3.0) is None
    assert p.awake is True

    assert p.update_sleep_delay(15.0, now=10.0) is True
    assert p.tick(now=24.9) is None
    assert p.tick(now=25.0) is DisplayAction.SLEEP


def test_zero_to_positive_delay_does_not_arm_while_activity_is_active():
    p = policy(delay=0.0)
    p.on_presence(True, now=1.0)
    p.update_sleep_delay(0.0, now=2.0)

    assert p.update_sleep_delay(15.0, now=10.0) is False
    assert p.tick(now=100.0) is None
    assert p.on_presence(False, now=101.0) is None
    assert p.tick(now=115.9) is None
    assert p.tick(now=116.0) is DisplayAction.SLEEP


def test_reconcile_manual_wake_arms_idle_sleep():
    p = policy(delay=30.0)
    assert p.reconcile(display_on=True, now=10.0) is None
    assert p.awake is True
    assert p.tick(now=39.9) is None
    assert p.tick(now=40.0) is DisplayAction.SLEEP


def test_reconcile_external_sleep_clears_pending_deadline():
    p = policy(delay=30.0)
    p.on_presence(True, now=0.0)
    p.on_presence(False, now=1.0)
    assert p.reconcile(display_on=False, now=2.0) is None
    assert p.awake is False
    assert p.tick(now=100.0) is None


def test_reenable_display_control_applies_current_activity_state():
    args = Namespace(sleep_delay=30.0, display_control="wlopm")
    controller = DisplayController(args, enabled=False)
    controller.policy.set_enabled(True)
    actions = []
    controller._apply = lambda action, event, path: actions.append(
        (action, event.state)
    )

    controller.handle_current_state(True, "activity", "sensor", None)

    assert actions == [(DisplayAction.WAKE, "activity_started")]
    assert controller.policy.awake is True
    assert controller.policy.tick(100.0) is None


def test_controller_periodically_reconciles_external_display_wake(monkeypatch):
    args = Namespace(
        sleep_delay=30.0,
        display_control="wlopm",
        display_output="HDMI-A-1",
        display_timeout=1.0,
    )
    controller = DisplayController(args)
    controller.query_display_on = lambda: True
    events = []
    monkeypatch.setattr(
        pir_monitor, "write_event", lambda event, path: events.append(event)
    )
    monkeypatch.setattr(pir_monitor.time, "monotonic", lambda: 10.0)

    controller.tick(None)

    assert controller.policy.awake is True
    assert controller.policy.tick(39.9) is None
    assert len(events) == 1
    assert events[0].state == "display_reconciled"


WL = [
    {
        "name": "HDMI-A-1",
        "enabled": True,
        "current_mode": {"width": 1920, "height": 1080, "refresh": 60000},
    }
]


def test_parse_wlr_output_enabled():
    assert parse_wlr_output(json.dumps(WL), "HDMI-A-1") == (True, "1920x1080")


def test_parse_wlr_output_disabled():
    doc = [{"name": "HDMI-A-1", "enabled": False, "current_mode": None}]
    assert parse_wlr_output(json.dumps(doc), "HDMI-A-1") == (False, None)


def test_parse_wlr_output_missing_output():
    assert parse_wlr_output(json.dumps(WL), "HDMI-A-2") == (False, None)


def test_parse_wlr_output_ignores_other_outputs():
    doc = WL + [
        {
            "name": "HDMI-A-2",
            "enabled": True,
            "current_mode": {"width": 1280, "height": 720, "refresh": 60000},
        }
    ]
    assert parse_wlr_output(json.dumps(doc), "HDMI-A-2") == (True, "1280x720")


def test_parse_wlr_output_reads_active_entry_from_modes():
    # wlr-randr 0.4 on Debian 13 reports the active mode only as modes[].current.
    doc = [
        {
            "name": "HDMI-A-1",
            "enabled": True,
            "modes": [
                {"width": 1920, "height": 1080, "refresh": 60.0, "current": False},
                {"width": 1280, "height": 720, "refresh": 60.0, "current": True},
            ],
        }
    ]
    assert parse_wlr_output(json.dumps(doc), "HDMI-A-1") == (True, "1280x720")


def test_parse_wlr_output_enabled_without_a_mode():
    doc = [{"name": "HDMI-A-1", "enabled": True, "modes": []}]
    assert parse_wlr_output(json.dumps(doc), "HDMI-A-1") == (True, None)


def test_parse_wlr_output_tolerates_garbage():
    assert parse_wlr_output("not json", "HDMI-A-1") == (False, None)
    assert parse_wlr_output("{}", "HDMI-A-1") == (False, None)
