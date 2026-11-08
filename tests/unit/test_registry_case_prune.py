"""Registry hygiene: client macs arrive in mixed case across sources.

unique_id used to freeze the first spelling seen, so the registry grew
parallel uppercase-mac rows whose lowercase twin owned the live state.
Fix: canonicalize client unique_ids to the normalized lowercase mac and
prune stale-cased rows once per entry setup.
"""

from types import SimpleNamespace

import custom_components.alta_control.entity as entity
from custom_components.alta_control.device_tracker import AltaClientTracker
from custom_components.alta_control.sensor import AltaClientSensor, AltaClientSensorDescription


# ---------------------------------------------------------------- helpers
class FakeCoordinator:
    def __init__(self):
        self.entry = SimpleNamespace(data={}, options={})
        self.site_id = "testsite"
        self.data = {}


class FakeRegistry:
    """Stand-in for entity_registry.async_get(hass): records removes."""

    def __init__(self, entities: list[SimpleNamespace]):
        self.entities = {e.entity_id: e for e in entities}
        self.removed: list[str] = []

    def async_remove(self, entity_id: str) -> None:
        self.removed.append(entity_id)
        self.entities.pop(entity_id, None)


def reg_row(entity_id, unique_id, platform="alta_control", config_entry_id="entry1"):
    return SimpleNamespace(
        entity_id=entity_id,
        unique_id=unique_id,
        platform=platform,
        config_entry_id=config_entry_id,
    )


def fake_hass():
    return SimpleNamespace()


# ------------------------------------------------------------------ prune
def test_prune_removes_uppercase_mac_rows():
    rows = [
        reg_row("device_tracker.alta_control_AABBCC112233_tracker", "AABBCC112233-tracker"),
        reg_row("sensor.alta_control_AABBCC112233_connection", "AABBCC112233-connection"),
        # lowercase mac row must survive
        reg_row("device_tracker.alta_control_aabbcc112234_tracker", "aabbcc112234-tracker"),
        # SSID-id rows and site keys are not macs — must survive
        reg_row("switch.ssid_altaboost", "ssid-fake-ssid-id-enabled"),
        reg_row("sensor.site_clients", "testsite-clients"),
    ]
    reg = FakeRegistry(rows)
    removed = entity.prune_stale_case_entities(fake_hass(), SimpleNamespace(entry_id="entry1"), reg)
    assert removed == 2
    assert set(reg.removed) == {
        "device_tracker.alta_control_AABBCC112233_tracker",
        "sensor.alta_control_AABBCC112233_connection",
    }
    # survivors stay
    assert len(reg.entities) == 3


def test_prune_only_touches_this_entry_platform():
    rows = [
        reg_row("device_tracker.alta_control_AABBCC112233_tracker", "AABBCC112233-tracker"),
        # another integration's row, uppercased mac — untouched
        reg_row(
            "device_tracker.34e1d18087e3",
            "siteid_client_34E1D18087E3",
            platform="other_integration",
        ),
        # our entry but a different entry_id — untouched
        reg_row("sensor.other_AABBCC112235_ip", "AABBCC112235-ip", config_entry_id="entry2"),
    ]
    reg = FakeRegistry(rows)
    removed = entity.prune_stale_case_entities(fake_hass(), SimpleNamespace(entry_id="entry1"), reg)
    assert removed == 1
    assert reg.removed == ["device_tracker.alta_control_AABBCC112233_tracker"]


def test_prune_colon_uppercase_format_also_matched():
    # legacy colon spelling with upper-case hex
    rows = [reg_row("device_tracker.alta_control_AA_BB_CC_11_22_33", "AA:BB:CC:11:22:33-tracker")]
    reg = FakeRegistry(rows)
    removed = entity.prune_stale_case_entities(fake_hass(), SimpleNamespace(entry_id="entry1"), reg)
    assert removed == 1


def test_prune_noop_registry_untouched():
    rows = [reg_row("device_tracker.aabbcc112233_tracker", "aabbcc112233-tracker")]
    reg = FakeRegistry(rows)
    assert entity.prune_stale_case_entities(fake_hass(), SimpleNamespace(entry_id="entry1"), reg) == 0
    assert reg.removed == []


# ------------------------------------------------------- normalized id
def test_client_sensor_unique_id_normalized():
    coord = FakeCoordinator()
    desc = AltaClientSensorDescription(key="connection")
    ent = AltaClientSensor(coord, desc, "AABBCC112233")
    assert ent._attr_unique_id == "aabbcc112233-connection"
    # raw mac is kept for live lookups, device card keys off the snapshot
    assert ent._mac == "AABBCC112233"


def test_client_sensor_unique_id_colon_case_normalized():
    coord = FakeCoordinator()
    desc = AltaClientSensorDescription(key="connection")
    ent = AltaClientSensor(coord, desc, "AA:BB:CC:11:22:33")
    assert ent._attr_unique_id == "aabbcc112233-connection"


def test_client_tracker_unique_id_normalized():
    coord = FakeCoordinator()
    ent = AltaClientTracker(coord, "AABBCC112233")
    assert ent._attr_unique_id == "aabbcc112233-tracker"