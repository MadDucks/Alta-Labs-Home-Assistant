"""Binary sensors: is the thing reachable.

Device connectivity is the main one. Kept as a separate platform from
the status sensor because automations want the boolean form.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import AltaData
from .entity import AltaEntity, network_device_info


@dataclass(frozen=True)
class AltaBinaryDescription(BinarySensorEntityDescription):
    key: str
    name: str
    value_fn: Callable[[dict], bool | None] = None  # type: ignore[assignment]


def _is_online(device: dict) -> bool:
    """The device shows up in the state response talking to the cloud."""
    return bool(device.get("mid")) or device.get("status") in ("online", 1, True)


DEVICE_BINARY_SENSORS = [
    AltaBinaryDescription(
        key="connectivity",
        name="Connected",
        value_fn=_is_online,
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
    ),
]


class AltaDeviceBinarySensor(AltaEntity, BinarySensorEntity):
    """Binary sensor on a network device."""

    _attr_has_entity_name = True

    def __init__(self, coordinator, description: AltaBinaryDescription, device: dict) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._device_id = device.get("id")
        self._attr_unique_id = f"{self._device_id}-{description.key}"
        self._attr_device_info = network_device_info(coordinator, device)

    @property
    def device(self) -> dict | None:
        from .entity import find_device

        return find_device(self.coordinator, self._device_id)

    @property
    def is_on(self) -> bool | None:
        device = self.device
        if device is None:
            return None
        return self.entity_description.value_fn(device)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Create binary sensors for every device."""
    data: AltaData = hass.data["alta_control"][entry.entry_id]
    coordinator = data.coordinator

    entities: list[BinarySensorEntity] = []
    for device in coordinator.data.get("devices", []):
        for description in DEVICE_BINARY_SENSORS:
            entities.append(AltaDeviceBinarySensor(coordinator, description, device))

    async_add_entities(entities)
