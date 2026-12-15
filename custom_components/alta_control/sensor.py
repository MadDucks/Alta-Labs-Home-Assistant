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

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory, SIGNAL_STRENGTH_DECIBELS_MILLIWATT
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import AltaData
from .const import DOMAIN, normalize_mac
from .entity import (
    AltaEntity,
    client_device_info,
    find_client,
    network_device_info,
    site_device_info,
)

_LOGGER = logging.getLogger(__name__)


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

    # Optional coordinator-aware value_fn (for resolving the parent network
    # device of a client, e.g. "Connected via"). Falls back to value_fn.
    value_fn_coord: Callable[[Any, dict], Any] = None  # type: ignore[assignment]


def _client_connection(client: dict) -> str:
    return "away" if client.get("_disconnected") else "online"


def _client_connection_type(client: dict) -> str | None:
    wired = client.get("wired")
    if wired is True:
        return "wired"
    if wired is False:
        return "wireless"
    return None


def _client_signal(client: dict) -> int | float | None:
    """AP->client signal, dBm, from the ap's stas rows (parsers stores it
    as `_sig`). wired rows carry no radio and no sig, so None — that renders
    state unknown, same handling connection_type gives a missing wired flag.
    acceptable rather than gating availability: an Alta poll that drops the
    field would grey the whole sensor out while the client is still online.
    """
    if client.get("wired") is not False:
        return None
    return client.get("_sig")


def _connected_via(coordinator, client: dict) -> str | None:
    """Which network box + port a client connects through.

    Wired clients carry _parent_device_id (the switch/AP mac) and _port.
    Resolves the parent's friendly name from the coordinator device list and
    formats "Name (port N)" for wired, "Name WiFi" for wireless.
    """
    from .entity import find_device

    parent_mac = client.get("_parent_device_id")
    if not parent_mac:
        return None
    parent = find_device(coordinator, parent_mac)
    parent_name = (parent or {}).get("name") or parent_mac
    port = client.get("_port")
    if port is not None:
        return f"{parent_name} (port {port})"
    return f"{parent_name} WiFi"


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
        key="signal_strength",
        name="Signal strength",
        value_fn=_client_signal,
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        entity_category=EntityCategory.DIAGNOSTIC,
        icon="mdi:wifi-strength-2",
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
    AltaClientSensorDescription(
        key="connected_via",
        name="Connected via",
        value_fn_coord=_connected_via,
        icon="mdi:lan-connect",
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
        # unique_id keys the registry forever: normalized lowercase mac so
        # one client can't accumulate parallel entities when its mac arrives
        # spelled differently (REST vs mqtt, case drift across boots).
        # lowercase (not normalize_mac's uppercase) matches the device-side
        # ids REST already provides, which the registry rows key on.
        self._norm_mac = (normalize_mac(mac) or str(mac)).lower()
        self._attr_unique_id = f"{self._norm_mac}-{description.key}"
        self._attr_device_info = client_device_info(coordinator, self._initial_client_data)

    @property
    def client(self) -> dict | None:
        return find_client(self.coordinator, self._mac, fallback=self._initial_client_data)

    @property
    def native_value(self):
        client = self.client
        if client is None:
            return None
        desc = self.entity_description
        if desc.value_fn_coord is not None:
            return desc.value_fn_coord(self.coordinator, client)
        if desc.value_fn is not None:
            return desc.value_fn(client)
        return None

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


class AltaSiteConfigSensor(AltaEntity, SensorEntity):
    """Site-manager aggregate data.

    Reads site-scoped collections from the coordinator payload and renders
    them as a human summary: VLANs available, SSIDs available, connected
    VPN devices, and content-filter state.
    """

    _attr_has_entity_name = True

    # iterate deterministically — a set would make entity creation order
    # vary between installs for the same entries
    CONFIG_KEYS: tuple[str, ...] = ("ssids", "vlans", "vpns")
    _DISPLAY = {
        "vlans": ("Available VLANs", "VLANs", "mdi:set-split"),
        "ssids": ("Available SSIDs", "SSIDs", "mdi:wifi"),
        "vpns": ("Connected VPN Devices", "VPN devices", "mdi:vpn"),
    }

    def __init__(self, coordinator, config_key: str) -> None:
        super().__init__(coordinator)
        self._config_key = config_key
        display, unit, icon = self._DISPLAY[config_key]
        self._attr_unique_id = f"site-{coordinator.site_id}-{config_key}"
        self._attr_name = display
        self._attr_native_unit_of_measurement = None
        self._attr_icon = icon
        # These report on the Site Manager card itself, as diagnostics —
        # without device_info they'd be orphaned entities.
        self._attr_device_info = site_device_info(coordinator)
        self._attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def _source(self):
        """Where we look for the collection: top-level ssids vs site_config."""
        if self._config_key == "ssids":
            return self.coordinator.data.get("ssids", [])
        if self._config_key == "vpns":
            # vpns are derived per-device from /site/state services, not part
            # of the site config blob.
            return self.coordinator.data.get("vpns", [])
        return (self.coordinator.data.get("site_config") or {}).get(self._config_key, [])

    @property
    def native_value(self):
        raw = self._source
        if not isinstance(raw, list):
            raw = []
        return len([i for i in raw if i])

    @property
    def extra_state_attributes(self):
        raw = self._source
        if not isinstance(raw, list):
            return {}
        names = []
        for item in raw:
            if not item:
                continue
            if isinstance(item, dict):
                name = item.get("name") or item.get("ssid") or item.get("id")
                if name:
                    names.append(name)
            else:
                names.append(str(item))
        return {"items": sorted(set(names))}


class AltaContentFilterSensor(AltaEntity, SensorEntity):
    """Site-wide content-filter state. Reads filter_settings."""

    _attr_has_entity_name = True
    _attr_name = "Content Filter"
    _attr_icon = "mdi:shield-search"

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"site-{coordinator.site_id}-content-filter"
        # diagnostic sensor on the Site Manager card.
        self._attr_device_info = site_device_info(coordinator)
        self._attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def native_value(self):
        fd = self.coordinator.data.get("filter_settings") or {}
        domains = str(fd.get("domains", "") or "").strip()
        apps = (fd.get("blockedApps") or {}).get("list") if isinstance(fd.get("blockedApps"), dict) else None
        has_domains = bool(domains)
        has_apps = bool(apps)
        has_wired = bool(fd.get("blockWired", False))
        if not (has_domains or has_apps or has_wired):
            return "Disabled"
        parts = []
        if has_domains:
            parts.append("Domains")
        if has_apps:
            parts.append("Apps")
        if has_wired:
            parts.append("Wired")
        return ", ".join(parts)

    @property
    def extra_state_attributes(self):
        fd = self.coordinator.data.get("filter_settings") or {}
        attrs: dict[str, object] = {"block_wired": bool(fd.get("blockWired", False))}
        domains = str(fd.get("domains", "") or "").strip()
        if domains:
            dl = [d.strip() for d in domains.splitlines() if d.strip()]
            attrs["blocked_domains_count"] = len(dl)
            attrs["blocked_domains"] = dl
        apps = (fd.get("blockedApps") or {}).get("list") if isinstance(fd.get("blockedApps"), dict) else None
        if apps:
            attrs["blocked_apps_count"] = len(apps)
            attrs["blocked_apps"] = apps
        return attrs


async def migrate_site_sensor_unique_ids(hass, entry) -> list[str]:
    """Pre-0.4.11 the site sensors were keyed site-<key> with no site id, so a
    second site could not register them at all (ids are global). Point the
    rows this entry owns at the site-scoped ids; returns the entity ids moved.
    """
    from homeassistant.helpers import entity_registry as er

    data: AltaData = hass.data[DOMAIN][entry.entry_id]
    site_id = data.coordinator.site_id
    registry = er.async_get(hass)

    moved: list[str] = []
    for row in list(registry.entities.values()):
        if row.config_entry_id != entry.entry_id or row.domain != "sensor":
            continue
        old = row.unique_id
        if old == "site-content-filter":
            new = f"site-{site_id}-content-filter"
        elif old.startswith("site-") and old[5:] in ("ssids", "vlans", "vpns"):
            new = f"site-{site_id}-{old[5:]}"
        else:
            continue
        if registry.async_get_entity_id("sensor", DOMAIN, new) is not None:
            continue
        registry.async_update_entity(row.entity_id, new_unique_id=new)
        moved.append(row.entity_id)
    return moved


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Create sensors from the current coordinator snapshot."""
    data: AltaData = hass.data[DOMAIN][entry.entry_id]
    coordinator = data.coordinator

    # rows keyed without the site id would collide for a second site; move
    # them onto the site-scoped ids before the new sensors are added
    await migrate_site_sensor_unique_ids(hass, entry)

    entities: list[SensorEntity] = [AltaSiteClientsSensor(coordinator)]

    # site-manager aggregate data (VLANs, SSIDs, VPNs, content filter)
    entities.append(AltaContentFilterSensor(coordinator))
    for key in AltaSiteConfigSensor.CONFIG_KEYS:
        entities.append(AltaSiteConfigSensor(coordinator, key))

    for device in coordinator.data.get("devices", []):
        for description in DEVICE_SENSORS:
            entities.append(AltaDeviceSensor(coordinator, description, device))

    # clients get a device card each, with a couple of sensors on it.
    # Source: REST poll (primary) ∪ MQTT-known_clients (fallback for
    # clients we've seen but the poll lost track of, e.g. DHCP released).
    seen_norms: set[str] = set()

    from .entity import prune_stale_case_entities
    # unique_id case was unstable historically; drop the orphan rows before
    # setup re-creates canonical ones (one sensor set per client mac).
    prune_stale_case_entities(hass, entry)

    def _client_sensors(client: dict) -> list[SensorEntity]:
        """Descriptions for one client. Signal strength is a radio reading:
        a client that has only ever been seen wired gets no such data
        point at all (a wired row can't measure dBm), while a client seen
        on wifi keeps it whether it is currently wired or wireless."""
        row = client or {}
        wireless_seen = row.get("wired") is False or row.get("_sig") is not None
        descriptions: list[SensorEntity] = []
        for description in CLIENT_SENSORS:
            if description.key == "signal_strength" and not wireless_seen:
                continue
            descriptions.append(description)
        return descriptions

    def _maybe_add(mac: str, client: dict | None = None) -> None:
        nmac = normalize_mac(mac)
        if not nmac or nmac in seen_norms:
            return
        seen_norms.add(nmac)
        for description in _client_sensors(client or {}):
            entities.append(AltaClientSensor(coordinator, description, mac))

    for client in coordinator.data.get("clients", []) or []:
        mac = client.get("id") or client.get("mac")
        if mac:
            _maybe_add(mac, client)
    for mac in (coordinator.data.get("known_clients") or {}).keys():
        _maybe_add(mac)

    async_add_entities(entities)

    # clients can appear mid-session (REST poll or mqtt); mirror the
    # device_tracker listener so new clients get sensors without a restart.
    # the dedupe lives in seen_norms so each listener pass only adds NEW macs.
    def _sync_sensors() -> None:
        batch: list[SensorEntity] = []

        def _client_row(mac: str) -> dict | None:
            nmac = normalize_mac(mac)
            for client in coordinator.data.get("clients", []) or []:
                if normalize_mac(client.get("id") or client.get("mac")) == nmac:
                    return client
            return (coordinator.data.get("known_clients") or {}).get(nmac)

        def _add_if_new(mac: str, client: dict | None = None) -> None:
            nmac = normalize_mac(mac)
            if not nmac or nmac in seen_norms:
                return
            seen_norms.add(nmac)
            row = client or _client_row(mac) or {}
            for description in _client_sensors(row):
                batch.append(AltaClientSensor(coordinator, description, mac))

        for client in coordinator.data.get("clients", []) or []:
            mac = client.get("id") or client.get("mac")
            if mac:
                _add_if_new(mac, client)
        for mac in (coordinator.data.get("known_clients") or {}).keys():
            _add_if_new(mac)
        if batch:
            async_add_entities(batch)

    entry.async_on_unload(coordinator.async_add_listener(_sync_sensors))
