"""Client signal strength sensor: the parser's `_sig` field surfaced.

parsers.py already copies the ap stas `sig` value onto wireless client
dicts as `_sig`, but nothing exposed it. The sensor is wireless-only:
wired clients render state unknown (same handling connection_type gives
missing data) rather than being gated unavailable.
"""

from __future__ import annotations

from types import SimpleNamespace

from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.const import EntityCategory, SIGNAL_STRENGTH_DECIBELS_MILLIWATT

from custom_components.alta_control.sensor import (
    CLIENT_SENSORS,
    AltaClientSensor,
    AltaClientSensorDescription,
)


def _signal_desc() -> AltaClientSensorDescription:
    """The real CLIENT_SENSORS entry, so the wired wiring is what's tested."""
    matches = [d for d in CLIENT_SENSORS if d.key == "signal_strength"]
    assert matches, "signal_strength entry missing from CLIENT_SENSORS"
    return matches[0]


def test_signal_strength_wireless_client():
    desc = _signal_desc()
    assert desc.value_fn({"id": "aabbcc112233", "wired": False, "_sig": -58}) == -58


def test_signal_strength_wired_client_is_none():
    """Wired rows carry no radio; a stale _sig must not leak into them."""
    desc = _signal_desc()
    assert desc.value_fn({"id": "aabbcc445566", "wired": True}) is None
    assert desc.value_fn({"id": "aabbcc445566", "wired": True, "_sig": -58}) is None


def test_signal_strength_missing_sig_is_none():
    """Wireless but the ap gave no sig: unknown, not a fabricated value."""
    desc = _signal_desc()
    assert desc.value_fn({"id": "aabbcc778899", "wired": False}) is None
    assert desc.value_fn({}) is None


def test_signal_strength_known_client_rendered():
    """native_value picks the entry up through the usual client lookup."""

    class FakeCoordinator:
        def __init__(self, data):
            self.entry = SimpleNamespace(data={}, options={})
            self.site_id = "testsite"
            self.data = data

    desc = _signal_desc()
    co = FakeCoordinator({
        "clients": [{"id": "aabbcc112233", "wired": False, "_sig": -58}],
    })
    assert AltaClientSensor(co, desc, "aabbcc112233").native_value == -58


def test_signal_strength_entry_metadata():
    desc = _signal_desc()
    assert desc.name == "Signal strength"
    assert desc.device_class is SensorDeviceClass.SIGNAL_STRENGTH
    assert desc.native_unit_of_measurement == SIGNAL_STRENGTH_DECIBELS_MILLIWATT
    assert desc.entity_category is EntityCategory.DIAGNOSTIC
    assert desc.icon == "mdi:wifi-strength-2"
