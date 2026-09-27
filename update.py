"""Update entities: one per network device, unifi-style.

Reports installed vs available firmware and installs through the same
device/update endpoint the dashboard's button uses. Installed version
comes from the poll, available version from alta's firmware metadata.
"""

from __future__ import annotations

import logging

from homeassistant.components.update import UpdateDeviceClass, UpdateEntity, UpdateEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import AltaData
from .entity import AltaEntity, network_device_info

_LOGGER = logging.getLogger(__name__)


def _version_tuple(version: str | None):
    """Best effort version ordering. Alta versions look like '2.3n' or
    '3.1.4', neither of which parse as ints. Split into str/int chunks."""
    if not version:
        return None
    import re

    parts = re.split(r"(\d+)", str(version))
    key = []
    for part in parts:
        if part.isdigit():
            key.append((0, int(part), ""))
        else:
            key.append((1, 0, part))
    return tuple(key)


class AltaDeviceUpdate(AltaEntity, UpdateEntity):
    """Firmware update for one device."""

    _attr_has_entity_name = True
    _attr_device_class = UpdateDeviceClass.FIRMWARE
    _attr_supported_features = UpdateEntityFeature.INSTALL
    _attr_title = "Firmware update"

    def __init__(self, coordinator, device: dict, client) -> None:
        super().__init__(coordinator)
        self._device_id = device.get("id")
        self._client = client
        self._attr_unique_id = f"{self._device_id}-firmware-update"
        self._attr_device_info = network_device_info(coordinator, device)

    @property
    def device(self) -> dict | None:
        from .entity import find_device

        return find_device(self.coordinator, self._device_id)

    @property
    def installed_version(self) -> str | None:
        device = self.device or {}
        return device.get("version") or device.get("firmware")

    @property
    def latest_version(self) -> str | None:
        """Available version for this model from the firmware metadata."""
        device = self.device or {}
        model = device.get("model")
        if model is None:
            return self.installed_version
        firmware_map = self.coordinator.data.get("firmware") or {}
        available = firmware_map.get(str(model))
        if available is None and self.installed_version:
            # don't know better, claim current so we don't nag
            return self.installed_version
        return available or self.installed_version

    @property
    def in_progress(self) -> bool:
        device = self.device or {}
        return bool(device.get("updating"))

    async def async_install(self, **kwargs) -> None:
        """Tell the cloud to push firmware now."""
        await self._client.async_install_firmware(self._device_id)
        # the install takes a while, let the poll pick up the new version
        await self.coordinator.async_request_refresh()


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """One update entity per device."""
    data: AltaData = hass.data["alta_control"][entry.entry_id]
    coordinator = data.coordinator
    client = data.coordinator.client

    entities = [
        AltaDeviceUpdate(coordinator, device, client)
        for device in coordinator.data.get("devices", [])
        if device.get("id")
    ]
    async_add_entities(entities)