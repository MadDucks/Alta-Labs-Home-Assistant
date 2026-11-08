"""Select: LED color per switch port.

Alta maps each switch port to a color; the color's shared definition
(vlan, firewall, QoS, speed) lives site-wide, and assigning the color to
a port restyles that port's LEDs so you can spot it across the rack.
The color field on a port is the port's LED color.
"""

from __future__ import annotations

import logging

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import AltaData
from .const import DOMAIN, SWITCH_MODEL_PORT_COUNTS, led_selects_enabled
from .entity import (
    AltaEntity,
    find_device,
    get_port,
    is_poe_capable,
    is_switch,
    network_device_info,
)

_LOGGER = logging.getLogger(__name__)

# "default" clears the port back to the switch's default LED color.
LED_COLOR_OPTIONS: list[str] = ["default", "blue", "white", "green", "purple", "off"]


class AltaPortLEDSelect(AltaEntity, SelectEntity):
    """Pick the LED color of one switch port."""

    _attr_has_entity_name = True
    _attr_icon = "mdi:led-outline"

    def __init__(self, coordinator, device: dict, port_index: int, client) -> None:
        super().__init__(coordinator)
        self._device_id = device.get("id")
        self._port_index = port_index
        self._client = client
        self._attr_unique_id = f"{self._device_id}-port-led-{port_index + 1}"
        self._attr_device_info = network_device_info(coordinator, device)
        self._attr_options = LED_COLOR_OPTIONS

    @property
    def device(self) -> dict | None:
        return find_device(self.coordinator, self._device_id)

    @property
    def name(self) -> str:
        return f"LED port {self._port_index + 1}"

    @property
    def current_option(self) -> str | None:
        device = self.device
        if device is None:
            return None
        color = get_port(device, self._port_index).get("color")
        if not color:
            return "default"
        return str(color).lower() if str(color).lower() in self._attr_options else "default"

    async def async_select_option(self, option: str) -> None:
        color = None if option == "default" else option
        await self._client.async_set_port_led_color(self._device_id, self._port_index, color)
        await self.coordinator.async_request_refresh()


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """One LED-color select per switch port on PoE-capable switches."""
    data: AltaData = hass.data[DOMAIN][entry.entry_id]
    coordinator = data.coordinator
    client = coordinator.client

    # options toggle (default on): per-port LED color selects are a
    # niche control and cost one entity per port (48 on an S48-POE,
    # on top of its 48 PoE toggles). An options save reloads the
    # entry, which drops the selects created when it was on.
    if not led_selects_enabled(entry):
        return

    entities: list[AltaPortLEDSelect] = []
    for device in coordinator.data.get("devices", []):
        if not is_switch(device) or not is_poe_capable(device):
            continue
        port_count = SWITCH_MODEL_PORT_COUNTS.get(int(device.get("model")), 0)
        for port_index in range(port_count):
            entities.append(AltaPortLEDSelect(coordinator, device, port_index, client))

    async_add_entities(entities)
