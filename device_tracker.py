"""Device trackers for known clients.

The entry's known-clients list is the source of truth: every client the
site has ever seen gets a tracker, and mqtt presence flips it home/away.
Known clients persist in entry options so trackers survive restarts.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from homeassistant.components.device_tracker import SourceType
from homeassistant.components.device_tracker.config_entry import ScannerEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import AltaData
from .entity import find_client, normalize_mac

_LOGGER = logging.getLogger(__name__)


class AltaClientTracker(CoordinatorEntity, ScannerEntity):
    """Tracker for one known client. Away, not gone: a client that drops
    off the network keeps its entity and shows as away.

    Provides its own device_info with via_device so each tracker is its
    own device card, nested under the ap/switch it connected through.
    """

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, coordinator, mac: str) -> None:
        super().__init__(coordinator)
        self._mac = mac
        self._attr_unique_id = f"{mac}-tracker"
        # set device_info so the entity gets a device card; mirrors the
        # pattern in alta_labs.device_tracker (which works).
        from .entity import client_device_info
        client = find_client(coordinator, mac) or {"id": mac}
        self._attr_device_info = client_device_info(coordinator, client)

    @property
    def unique_id(self) -> str | None:
        # ScannerEntity forces unique_id = mac_address; we want our own
        # stable id so the entity survives mac formatting differences
        return self._attr_unique_id

    @property
    def client(self) -> dict | None:
        return find_client(self.coordinator, self._mac)

    @property
    def ip_address(self) -> str | None:
        client = self.client
        return (client or {}).get("ip")

    @property
    def mac_address(self) -> str | None:
        # registry connection format is colon-separated
        mac = normalize_mac(self._mac)
        if not mac:
            return None
        return ":".join(mac[i : i + 2] for i in range(0, 12, 2))

    @property
    def hostname(self) -> str | None:
        client = self.client or {}
        return client.get("hostname") or client.get("name")

    @property
    def source_type(self) -> SourceType:
        return SourceType.ROUTER

    @property
    def is_connected(self) -> bool:
        client = self.client
        if client is None:
            return False
        return not client.get("_disconnected", False)

    @property
    def available(self) -> bool:
        # keep reporting home/away across poll hiccups, the state is the data
        return self.coordinator.last_update_success


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """One tracker per known client, then keep the set in sync with mqtt.

    New macs that show up mid-session get entities too, via the listener.
    """
    data: AltaData = hass.data["alta_control"][entry.entry_id]
    coordinator = data.coordinator
    tracked: dict[str, AltaClientTracker] = {}

    def _sync_trackers() -> None:
        """Add trackers for every client the poll sees, plus macs MQTT
        introduced between polls. REST is the primary source — MQTT only
        refines presence for clients the REST state already knows about."""
        seen_norms: set[str] = set()
        new: list[AltaClientTracker] = []

        def _maybe_add(mac: str) -> None:
            nmac = normalize_mac(mac)
            if not nmac or nmac in seen_norms:
                return
            seen_norms.add(nmac)
            if mac not in tracked:
                tracked[mac] = AltaClientTracker(coordinator, mac)
                new.append(tracked[mac])

        for client in coordinator.data.get("clients", []) or []:
            mac = client.get("id") or client.get("mac")
            if mac:
                _maybe_add(mac)
        for mac in (coordinator.data.get("known_clients") or {}).keys():
            _maybe_add(mac)
        if new:
            async_add_entities(new)

    _sync_trackers()

    # presence can arrive over mqtt between polls; catch brand new clients
    entry.async_on_unload(coordinator.async_add_listener(_sync_trackers))


def _valid_mac(mac: str) -> bool:
    """Only real macs become trackers."""
    return bool(normalize_mac(mac))
