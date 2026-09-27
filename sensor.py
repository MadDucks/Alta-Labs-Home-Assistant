"""Sensors: device health (online, uptime, firmware, client counts).

One EntityDescription per thing worth knowing, evaluated against the
coordinator data. No api_parameter towers.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable

_LOGGER = logging.getLogger(__name__)

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import AltaData
from .const import normalize_mac
from .entity import (
    AltaEntity,
    client_device_info,
    find_client,
    network_device_info,
    site_device_info,
)


@dataclass(frozen=True)
class AltaSensorDescription(SensorEntityDescription):
    """What to call and how to read the value out of a device/client dict.

    Subclasses the official SensorEntityDescription so every field HA's
    entity platform pokes (enabled/visible defaults, etc.) exists; we only
    add value_fn on top.
    """

    value_fn: Callable[[dict], Any] = None  # type: ignore[assignment]


def _status(device: dict) -> str:
    return "online" if device.get("status") in ("online", 1, True) or device.get("mid") else "offline"


def _uptime_str(device: dict) -> str | None:
    """Best-effort device uptime in "Xd Yh Zm" form.

    The Alta cloud API for manage.alta.inc does not include a literal
    `uptime` field on /site/state devices. The closest fields are
    `connectedTime` and `lastConnectedTime`, but their semantics are
    inconsistent across Alta API releases: on the cloud manage API they
    are unix epoch **milliseconds**, while on older or local controllers
    they can be seconds-since-boot or epoch seconds. We try several
    interpretations and pick the one that gives a plausible uptime
    (< 10 years).

    Uptime is rounded to the nearest 10 minutes before formatting. That
    keeps the per-poll state change rate sane: with a 60s coordinator
    poll, an unrounded uptime ("8h 53m" → "8h 54m") would change every
    cycle and flood the recorder with state_changed events. A 10-minute
    bucket means a state change only every ~10 cycles.
    """
    seconds = _pick_uptime_seconds(device)
    if seconds is None:
        return None
    try:
        seconds = int(seconds)
    except (TypeError, ValueError):
        return None
    if seconds < 0:
        seconds = 0
    # Round to nearest 10 minutes for state stability. Don't round days
    # (rarely changes anyway) — only the displayed minutes.
    seconds = (seconds // 600) * 600
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    mins = rest // 60
    if days:
        return f"{days}d {hours}h {mins}m"
    if hours:
        return f"{hours}h {mins}m"
    return f"{mins}m"


def _pick_uptime_seconds(device: dict) -> int | float | None:
    """Return the most-plausible uptime in seconds for this device dict.

    Tries (in order):
    1. literal `uptime` (seconds)
    2. `connectedTime` interpreted as epoch ms (> 1e12) or as seconds
    3. `lastConnectedTime` interpreted similarly
    Any value that would imply > 10 years of uptime is rejected.
    """
    TEN_YEARS = 10 * 365 * 86400

    def _plausible(n: float) -> bool:
        return 0 <= n <= TEN_YEARS

    up = device.get("uptime")
    if isinstance(up, (int, float)) and _plausible(up):
        return up
    if isinstance(up, str):
        try:
            n = float(up)
            if _plausible(n):
                return n
        except (TypeError, ValueError):
            pass

    for key in ("connectedTime", "lastConnectedTime"):
        raw = device.get(key)
        if raw is None:
            continue
        try:
            n = float(raw)
        except (TypeError, ValueError):
            continue
        # Big number: epoch ms. Convert to "seconds since now".
        if n > 1e12:
            n = time.time() - (n / 1000.0)
        elif n > 1e9:
            # Looks like epoch seconds — interpret as "seconds since now".
            n = time.time() - n
        # else: assume it's already a duration in seconds.
        if _plausible(n):
            return n
    return None


def _fw_version(device: dict) -> str | None:
    return device.get("version") or device.get("firmware")


DEVICE_SENSORS = [
    AltaSensorDescription(
        key="status",
        name="Status",
        value_fn=_status,
        icon="mdi:server-network",
    ),
    AltaSensorDescription(
        key="uptime",
        name="Uptime",
        value_fn=_uptime_str,
        icon="mdi:clock-outline",
    ),
    AltaSensorDescription(
        key="firmware",
        name="Firmware",
        value_fn=_fw_version,
        entity_category=EntityCategory.DIAGNOSTIC,
        icon="mdi:memory",
    ),
]

# no per-device client count: the state payload doesn't say which clients
# hang off which device reliably enough to count. the site-level Clients
# sensor (and the tracker cards) cover it.


@dataclass(frozen=True)
class AltaClientSensorDescription(AltaSensorDescription):
    """Sensor on a known-client device."""


def _client_connection(client: dict) -> str:
    return "away" if client.get("_disconnected") else "online"


def _client_connection_type(client: dict) -> str | None:
    wired = client.get("wired")
    if wired is True:
        return "wired"
    if wired is False:
        return "wireless"
    return None


def _last_seen(client: dict) -> datetime | None:
    """When the client went away last. Only moves on the online->away
    edge, the coordinator stamps it there."""
    ts = client.get("_last_seen")
    if ts is None:
        return None
    try:
        return datetime.fromtimestamp(float(ts), tz=timezone.utc)
    except (TypeError, ValueError):
        return None


CLIENT_SENSORS = [
    AltaClientSensorDescription(
        key="connection",
        name="Connection",
        value_fn=_client_connection,
        icon="mdi:lan-connect",
    ),
    AltaClientSensorDescription(
        key="connection_type",
        name="Connection type",
        value_fn=_client_connection_type,
        icon="mdi:ethernet",
    ),
    AltaClientSensorDescription(
        key="last_seen",
        name="Last seen",
        value_fn=_last_seen,
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    AltaClientSensorDescription(
        key="ip",
        name="IP address",
        value_fn=lambda client: client.get("ip"),
        icon="mdi:ip-network",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
]


class AltaDeviceSensor(AltaEntity, SensorEntity):
    """One sensor on one network device."""

    _attr_has_entity_name = True

    def __init__(self, coordinator, description: AltaSensorDescription, device: dict) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._device_id = device.get("id")
        # Snapshot the device dict at setup time. If the live coordinator
        # data loses this device (offline gear, transient REST hiccup),
        # find_device returns this instead of None so native_value keeps
        # producing a real state instead of going `unknown`.
        self._initial_device_data: dict = dict(device)
        self._attr_unique_id = f"{self._device_id}-{description.key}"
        self._attr_device_info = network_device_info(coordinator, device)

    @property
    def device(self) -> dict | None:
        """Fresh device dict for this poll, snapshot as fallback."""
        from .entity import find_device

        return find_device(self.coordinator, self._device_id, fallback=self._initial_device_data)

    @property
    def native_value(self):
        device = self.device
        if device is None:
            return None
        return self.entity_description.value_fn(device)


class AltaClientSensor(AltaEntity, SensorEntity):
    """One sensor on one known client."""

    _attr_has_entity_name = True

    def __init__(self, coordinator, description: AltaClientSensorDescription, mac: str) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._mac = mac
        # Snapshot whatever we know about this client at setup. If the
        # coordinator loses it later (DHCP release, polled away), the
        # snapshot still produces a real value instead of `unknown`.
        self._initial_client_data: dict = dict(find_client(coordinator, mac) or {"id": mac})
        self._attr_unique_id = f"{mac}-{description.key}"
        self._attr_device_info = client_device_info(coordinator, self._initial_client_data)

    @property
    def client(self) -> dict | None:
        return find_client(self.coordinator, self._mac, fallback=self._initial_client_data)

    @property
    def native_value(self):
        client = self.client
        if client is None:
            return None
        return self.entity_description.value_fn(client)

    @property
    def available(self) -> bool:
        # a known client that went away still reports "away", don't grey out
        return self.coordinator.last_update_success


class AltaSiteClientsSensor(AltaEntity, SensorEntity):
    """Total clients on the site, lives on the site device."""

    _attr_has_entity_name = True
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_icon = "mdi:account-multiple"

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.site_id}-clients"
        self._attr_device_info = site_device_info(coordinator)
        self._attr_name = "Clients"

    @property
    def native_value(self) -> int:
        clients = self.coordinator.data.get("clients", [])
        return sum(1 for c in clients if not c.get("_disconnected"))


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Create sensors from the current coordinator snapshot."""
    data: AltaData = hass.data["alta_control"][entry.entry_id]
    coordinator = data.coordinator

    entities: list[SensorEntity] = [AltaSiteClientsSensor(coordinator)]

    for device in coordinator.data.get("devices", []):
        for description in DEVICE_SENSORS:
            entities.append(AltaDeviceSensor(coordinator, description, device))

    # clients get a device card each, with a couple of sensors on it.
    # Source: REST poll (primary) ∪ MQTT-known_clients (fallback for
    # clients we've seen but the poll lost track of, e.g. DHCP released).
    seen_norms: set[str] = set()

    def _maybe_add(mac: str) -> None:
        nmac = normalize_mac(mac)
        if not nmac or nmac in seen_norms:
            return
        seen_norms.add(nmac)
        for description in CLIENT_SENSORS:
            entities.append(AltaClientSensor(coordinator, description, mac))

    for client in coordinator.data.get("clients", []) or []:
        mac = client.get("id") or client.get("mac")
        if mac:
            _maybe_add(mac)
    for mac in (coordinator.data.get("known_clients") or {}).keys():
        _maybe_add(mac)

    async_add_entities(entities)

    # clients can appear mid-session (REST poll or mqtt); mirror the
    # device_tracker listener so new clients get sensors without a restart.
    # the dedupe lives in seen_norms so each listener pass only adds NEW macs.
    def _sync_sensors() -> None:
        batch: list[SensorEntity] = []

        def _add_if_new(mac: str) -> None:
            nmac = normalize_mac(mac)
            if not nmac or nmac in seen_norms:
                return
            seen_norms.add(nmac)
            for description in CLIENT_SENSORS:
                batch.append(AltaClientSensor(coordinator, description, mac))

        for client in coordinator.data.get("clients", []) or []:
            mac = client.get("id") or client.get("mac")
            if mac:
                _add_if_new(mac)
        for mac in (coordinator.data.get("known_clients") or {}).keys():
            _add_if_new(mac)
        if batch:
            async_add_entities(batch)

    entry.async_on_unload(coordinator.async_add_listener(_sync_sensors))
