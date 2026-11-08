"""Device trackers for known clients.

The entry's known-clients list is the source of truth: every client the
site has ever seen gets a tracker, and mqtt presence flips it home/away.
Known clients persist in entry options so trackers survive restarts.
"""

from __future__ import annotations

import logging

from homeassistant.components.device_tracker import ScannerEntity, SourceType
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import AltaData
from .const import DOMAIN
from .entity import client_device_info, find_client, normalize_mac

_LOGGER = logging.getLogger(__name__)


def _clients_seen(coordinator) -> list[str]:
    """Unique client macs from the merged view, in a stable order.

    The poll writes ids one way and MQTT may key the same client another
    (colon vs flat). Normalize before deduping so one client can't grow
    two trackers (two unique_ids, two device cards) just because two
    sightings used different formats. First sighting wins, so the raw
    mac a tracker was built with stays stable once created.
    """
    seen: set[str] = set()
    out: list[str] = []
    for client in (coordinator.data or {}).get("clients", []) or []:
        mac = client.get("id") or client.get("mac")
        nmac = normalize_mac(mac)
        if not nmac or nmac in seen:
            continue
        seen.add(nmac)
        out.append(mac)
    for mac in (coordinator.data or {}).get("known_clients", {}) or {}:
        nmac = normalize_mac(mac)
        if not nmac or nmac in seen:
            continue
        seen.add(nmac)
        out.append(mac)
    return out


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
        # unique_id keys the registry forever: keep it on the normalized
        # lowercase mac so a client that reaches us spelled differently
        # across sources/boots (REST vs mqtt, case drift) maps onto ONE
        # entity instead of growing parallel uppercase duplicates.
        # lowercase (not normalize_mac's uppercase) matches the device-side
        # ids REST already provides, which the registry rows key on.
        self._norm_mac = (normalize_mac(mac) or str(mac)).lower()
        self._attr_unique_id = f"{self._norm_mac}-tracker"
        # set device_info so the entity gets a device card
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
    data: AltaData = hass.data[DOMAIN][entry.entry_id]
    coordinator = data.coordinator
    tracked: dict[str, AltaClientTracker] = {}

    from .entity import prune_stale_case_entities
    # unique_id case was unstable historically; drop the orphan rows before
    # setup re-creates canonical ones (one entity per client per mac).
    prune_stale_case_entities(hass, entry)

    def _sync_trackers() -> None:
        """Add trackers for every client the poll sees, plus macs MQTT
        introduced between polls. REST is the primary source — MQTT only
        refines presence for clients the REST state already knows about."""
        new: list[AltaClientTracker] = []
        for mac in _clients_seen(coordinator):
            nmac = normalize_mac(mac)
            if nmac in tracked:
                continue
            tracked[nmac] = AltaClientTracker(coordinator, mac)
            new.append(tracked[nmac])
        if new:
            async_add_entities(new)

    _sync_trackers()

    # presence can arrive over mqtt between polls; catch brand new clients
    entry.async_on_unload(coordinator.async_add_listener(_sync_trackers))
