"""Switches: wifi SSIDs on/off, PoE per switch port.

Both are thin writes over the client protocol. PoE switches only get
created on ports of PoE-capable switch models, so you don't get 12 dead
toggles on an S12.
"""

from __future__ import annotations

import logging

from homeassistant.components.switch import SwitchEntity, SwitchDeviceClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import AltaData
from .const import DOMAIN, SWITCH_MODEL_PORT_COUNTS
from .entity import (
    AltaEntity,
    find_device,
    get_port,
    is_poe_capable,
    is_switch,
    network_device_info,
    port_draws_poe,
    site_device_info,
)

_LOGGER = logging.getLogger(__name__)


class AltaSSIDSwitch(AltaEntity, SwitchEntity):
    """Enable/disable one wifi SSID."""

    _attr_has_entity_name = True
    _attr_icon = "mdi:wifi"
    _attr_device_class = SwitchDeviceClass.SWITCH

    def __init__(self, coordinator, ssid: dict, client) -> None:
        super().__init__(coordinator)
        self._ssid_id = ssid.get("id")
        self._client = client
        self._attr_unique_id = f"ssid-{self._ssid_id}-enabled"
        self._attr_device_info = site_device_info(coordinator)

    @property
    def ssid(self) -> dict | None:
        """Fresh ssid dict for this poll."""
        for ssid in self.coordinator.data.get("ssids", []):
            if ssid.get("id") == self._ssid_id:
                return ssid
        return None

    @property
    def name(self) -> str | None:
        ssid = self.ssid or {}
        return f"{ssid.get('ssid') or ssid.get('name') or self._ssid_id} WiFi"

    @property
    def is_on(self) -> bool | None:
        ssid = self.ssid
        if ssid is None:
            return None
        config = ssid.get("config") or {}
        return bool(config.get("enabled", ssid.get("enabled", True)))

    async def async_turn_on(self, **kwargs) -> None:
        await self._client.async_set_ssid_enabled(self._ssid_id, True)
        await self.coordinator.async_request_refresh()

    async def async_turn_off(self, **kwargs) -> None:
        await self._client.async_set_ssid_enabled(self._ssid_id, False)
        await self.coordinator.async_request_refresh()


class AltaPoePortSwitch(AltaEntity, SwitchEntity):
    """PoE power for one switch port."""

    _attr_has_entity_name = True
    _attr_icon = "mdi:ethernet"
    _attr_device_class = SwitchDeviceClass.SWITCH

    def __init__(self, coordinator, device: dict, port_index: int, client) -> None:
        super().__init__(coordinator)
        self._device_id = device.get("id")
        self._port_index = port_index
        self._client = client
        self._attr_unique_id = f"{self._device_id}-poe-port-{port_index + 1}"
        self._attr_device_info = network_device_info(coordinator, device)

    @property
    def device(self) -> dict | None:
        return find_device(self.coordinator, self._device_id)

    @property
    def name(self) -> str | None:
        return f"PoE port {self._port_index + 1}"

    @property
    def is_on(self) -> bool | None:
        device = self.device
        if device is None:
            return None
        port = get_port(device, self._port_index)
        poe = port.get("poe")
        if poe is None:
            # port doesn't expose poe — likely a non-poe uplink on a
            # poe-capable switch. report unknown instead of fabricating on.
            return None
        return str(poe).lower() == "on"

    @property
    def available(self) -> bool:
        """No dead toggles on ports that can't carry power at all.

        A port whose portsCfg blob has no `poe` key can't accept PoE
        (uplink/SFP on the real S48-POE) — hiding it is the point. But a
        port that SHOWS a poe key stays switchable even with
        nothing plugged in: gate availability purely on "a live client is
        drawing power" and killing PoE to a port drops its only client,
        which would grey the toggle out and make it impossible to re-enable
        from HA. The stats-driven client check still covers ports whose
        poe state hasn't synced into portsCfg yet.
        """
        if not self.coordinator.last_update_success:
            return False
        device = self.device
        if device is None:
            return False
        if get_port(device, self._port_index).get("poe") is not None:
            return True
        return port_draws_poe(self.coordinator, device, self._port_index)

    async def async_turn_on(self, **kwargs) -> None:
        await self._client.async_set_port_poe(self._device_id, self._port_index, True)
        await self.coordinator.async_request_refresh()

    async def async_turn_off(self, **kwargs) -> None:
        await self._client.async_set_port_poe(self._device_id, self._port_index, False)
        await self.coordinator.async_request_refresh()


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Create ssid switches and (only where they make sense) poe switches."""
    data: AltaData = hass.data[DOMAIN][entry.entry_id]
    coordinator = data.coordinator
    client = data.coordinator.client

    entities: list[SwitchEntity] = []

    for ssid in coordinator.data.get("ssids", []):
        entities.append(AltaSSIDSwitch(coordinator, ssid, client))

    for device in coordinator.data.get("devices", []):
        if not is_switch(device):
            continue
        if not is_poe_capable(device):
            # s12 and friends: ports exist, poe doesn't. skip silently.
            continue
        port_count = SWITCH_MODEL_PORT_COUNTS.get(int(device.get("model")), 0)
        for port_index in range(port_count):
            entities.append(AltaPoePortSwitch(coordinator, device, port_index, client))

    async_add_entities(entities)