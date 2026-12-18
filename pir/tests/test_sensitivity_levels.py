"""Sensitivity levels configure embedded thresholds without changing sensor gain."""

import inspect
import re

import pir_monitor


def test_sensitivity_levels_have_documented_values():
    assert pir_monitor.SENSITIVITY_LEVELS == {
        "normal": (200, 200, False),
        "high": (120, 120, True),
        "maximum": (80, 80, True),
        "off": (None, None, None),
    }


def test_legacy_aliases_resolve_to_existing_levels():
    assert pir_monitor.SENSITIVITY_ALIASES == {
        "wide": "high",
        "wide_high": "maximum",
    }
    for alias, target in pir_monitor.SENSITIVITY_ALIASES.items():
        assert pir_monitor.canonical_sensitivity(alias) == target
        assert target in pir_monitor.SENSITIVITY_LEVELS


def test_sensitivity_choices_include_levels_and_legacy_names():
    assert set(pir_monitor.SENSITIVITY_CHOICES) == {
        "off",
        "normal",
        "high",
        "maximum",
        "wide",
        "wide_high",
    }


def test_thresholds_decrease_as_sensitivity_increases():
    levels = pir_monitor.SENSITIVITY_LEVELS
    assert levels["normal"][0] > levels["high"][0] > levels["maximum"][0]
    assert levels["normal"][1] > levels["high"][1] > levels["maximum"][1]


def test_applying_sensitivity_does_not_write_gain_or_calibration():
    """Source guard: sensitivity changes must not touch CTRL0 or SENS_DATA."""
    function_source = inspect.getsource(pir_monitor.apply_sensitivity)
    module_source = inspect.getsource(pir_monitor)

    assert pir_monitor.PRESENCE_THS == 0x20
    assert pir_monitor.MOTION_THS == 0x22
    assert pir_monitor.ALGO_CONFIG == 0x28
    assert pir_monitor.SEL_ABS == 0x02
    assert re.search(r"\bgain_mode\s*=", function_source) is None
    assert re.search(r"\bsensor\.sensitivity\s*=", function_source) is None
    assert "CTRL0 gain and SENS_DATA are deliberately never written" in module_source


def test_applying_sensitivity_honors_absolute_mode_and_keeps_compensation(monkeypatch):
    class FakeSensor:
        def __init__(self, config):
            self.config = config
            self.writes = []
            self.reset_count = 0

        def _write_embedded_function(self, register, value):
            self.writes.append((register, value))
            if register == pir_monitor.ALGO_CONFIG:
                self.config = value[0]

        def _algorithm_reset(self):
            self.reset_count += 1

    monkeypatch.setattr(
        pir_monitor,
        "_read_embedded_function",
        lambda sensor, register, length: bytes([sensor.config]),
    )
    monkeypatch.setattr(
        pir_monitor, "_read_sensitivity_registers", lambda sensor: {}
    )

    # Begin with SEL_ABS already set, as happens when switching from high to normal.
    sensor = FakeSensor(0xA0 | pir_monitor.SEL_ABS | pir_monitor.COMP_TYPE)
    pir_monitor.apply_sensitivity(sensor, "normal")

    assert sensor.config == 0xA0 | pir_monitor.COMP_TYPE
    assert sensor.reset_count == 1

    for level in ("high", "maximum"):
        sensor = FakeSensor(0xA0 | pir_monitor.COMP_TYPE)
        pir_monitor.apply_sensitivity(sensor, level)

        assert sensor.config == 0xA0 | pir_monitor.SEL_ABS | pir_monitor.COMP_TYPE
        assert sensor.reset_count == 1
