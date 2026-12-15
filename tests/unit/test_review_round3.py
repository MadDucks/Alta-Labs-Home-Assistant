"""Marketplace review round three (2026-12-15): site-scoped unique ids and
the poll phase offset."""

from __future__ import annotations

from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.alta_control import AltaCoordinator
from custom_components.alta_control.const import CONF_SITE_ID, DOMAIN


class FakeClient:
    def __init__(self):
        self.calls = 0
        self.stats_calls = 0

    async def async_fetch_site_data(self, site_id):
        self.calls += 1
        return {}

    async def async_fetch_site_stats(self, site_id):
        self.stats_calls += 1
        return {}


def _stub_data():
    return type("StubData", (), {})()


def test_site_sensors_scope_unique_ids_by_site():
    """site-<key> ids collide across entries; each floor owns its ids."""
    from custom_components.alta_control.sensor import (
        AltaContentFilterSensor,
        AltaSiteConfigSensor,
    )

    class _Coord:
        site_id = "siteabc123"
        data = {}

    coord = _Coord()
    for key in ("ssids", "vlans", "vpns"):
        assert AltaSiteConfigSensor(coord, key).unique_id == f"site-siteabc123-{key}"
    assert AltaContentFilterSensor(coord).unique_id == "site-siteabc123-content-filter"


async def test_old_site_sensor_ids_migrate_to_the_site_scoped_form(hass):
    """Existing users keep their entities: the registry update runs at
    migration time, so the id changes value but not identity."""
    from homeassistant.helpers import entity_registry as er

    from custom_components.alta_control import sensor as sensor_mod

    entry = MockConfigEntry(domain=DOMAIN, data={CONF_SITE_ID: "siteabc123"})
    entry.add_to_hass(hass)
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = _stub_data()
    hass.data[DOMAIN][entry.entry_id].coordinator = type("C", (), {"site_id": "siteabc123"})()

    registry = er.async_get(hass)
    old = registry.async_get_or_create(
        "sensor", DOMAIN, "site-vlans", config_entry=entry, original_name="Available VLANs"
    )

    migrated = await sensor_mod.migrate_site_sensor_unique_ids(hass, entry)
    assert old.entity_id in migrated

    row = registry.async_get(old.entity_id)
    assert row.unique_id == "site-siteabc123-vlans"
    # the old id is gone: a second entry with its own site can register fresh
    assert registry.async_get_entity_id("sensor", DOMAIN, "site-vlans") is None


async def test_migration_is_a_noop_after_it_ran(hass):
    from homeassistant.helpers import entity_registry as er

    from custom_components.alta_control import sensor as sensor_mod

    entry = MockConfigEntry(domain=DOMAIN, data={CONF_SITE_ID: "siteabc123"})
    entry.add_to_hass(hass)
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = _stub_data()
    hass.data[DOMAIN][entry.entry_id].coordinator = type("C", (), {"site_id": "siteabc123"})()

    registry = er.async_get(hass)
    registry.async_get_or_create(
        "sensor", DOMAIN, "site-vlans", config_entry=entry, original_name="Available VLANs"
    )
    await sensor_mod.migrate_site_sensor_unique_ids(hass, entry)
    again = await sensor_mod.migrate_site_sensor_unique_ids(hass, entry)
    assert again == []


async def test_migration_leaves_device_rows_alone(hass):
    """Device and client rows use their own id shapes; the migration must
    not touch them or any other entry's rows."""
    from homeassistant.helpers import entity_registry as er

    from custom_components.alta_control import sensor as sensor_mod

    entry = MockConfigEntry(domain=DOMAIN, data={CONF_SITE_ID: "siteabc123"})
    entry.add_to_hass(hass)
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = _stub_data()
    hass.data[DOMAIN][entry.entry_id].coordinator = type("C", (), {"site_id": "siteabc123"})()

    registry = er.async_get(hass)
    keep = registry.async_get_or_create("sensor", DOMAIN, "devid-power", config_entry=entry)
    await sensor_mod.migrate_site_sensor_unique_ids(hass, entry)
    assert registry.async_get(keep.entity_id).unique_id == "devid-power"


async def test_phase_offset_applies_until_the_first_refresh_runs(hass):
    """Every scheduling before the first refresh keeps the shift; the moment
    a refresh runs, follow-up cycles use Home Assistant's own jitter."""
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_SITE_ID: "site123"}, options={})
    entry.add_to_hass(hass)

    coordinator = AltaCoordinator(hass, entry, FakeClient())

    offset = coordinator._phase_offset
    base = coordinator._base_microsecond
    assert offset is not None
    # this HA line schedules nothing in the ctor; the jitter is untouched
    assert coordinator._microsecond == base

    # the first scheduling carries the phase: ride it for the first fire
    coordinator._schedule_refresh()
    assert coordinator._microsecond == base + offset

    # a re-schedule of that not-yet-fired first train keeps the phase
    coordinator._schedule_refresh()
    assert coordinator._microsecond == base + offset

    # once a refresh runs, every follow-up cycle is a plain interval
    await coordinator._async_refresh()
    assert coordinator._phase_applied is True

    coordinator._schedule_refresh()
    assert coordinator._microsecond == base

    timer = coordinator._persist_timer
    if timer is not None:
        timer.cancel()
