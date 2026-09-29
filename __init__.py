"""Alta Control: cloud or on-prem managed Alta Labs gear, the HA-native way."""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .client import (
    AltaAuthError,
    AltaConnectionError,
    AltaMQTTClient,
    build_cloud_client,
    build_local_client,
)
from .parsers import extract_clients_from_stats
from .const import (
    CONF_CONTROLLER_TYPE,
    CONF_LOCAL_BASE_URL,
    CONF_SITE_ID,
    CONF_USERNAME,
    CONTROLLER_LOCAL,
    DOMAIN,
    UPDATE_INTERVAL,
    normalize_mac,
)

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
    Platform.SWITCH,
    Platform.SELECT,
    Platform.DEVICE_TRACKER,
    Platform.UPDATE,
]


class AltaData:
    """What platforms get from hass.data[DOMAIN][entry_id]."""

    def __init__(self, coordinator: AltaCoordinator, mqtt: AltaMQTTClient | None) -> None:
        self.coordinator = coordinator
        self.mqtt = mqtt


class AltaCoordinator(DataUpdateCoordinator[dict]):
    """Polls REST on a timer, folds in MQTT presence between polls.

    data is a plain dict shaped like the old coordinator's payload
    (devices, clients, ssids, site_config, ...) so entity code stays
    boring. known clients (mac -> client dict) live in options and
    survive restarts, disconnected ones just flip to away.
    """

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, client) -> None:
        self.entry = entry
        self.client = client
        self.site_id = entry.data[CONF_SITE_ID]
        self._mqtt: AltaMQTTClient | None = None

        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(seconds=UPDATE_INTERVAL),
        )

        # seed known clients from whatever we persisted last time
        self._known_clients: dict[str, dict] = dict(entry.options.get("known_clients", {}))

    # -- mqtt --

    async def async_start_mqtt(self) -> AltaMQTTClient:
        """Start the push connection; presence lands via _on_presence."""
        self._mqtt = await self.client.async_start_mqtt(self.site_id, self._on_mqtt_message)
        return self._mqtt

    async def async_stop_mqtt(self) -> None:
        if self._mqtt is not None:
            await self._mqtt.async_stop()
            self._mqtt = None

    def _on_mqtt_message(self, topic: str, payload: dict | None) -> None:
        """paho thread -> event loop. extract presence, poke the listeners."""
        if not payload or not isinstance(payload, dict):
            return
        added = self._ingest_presence(topic, payload)
        if added:
            # push to listeners without waiting for the next poll
            self.async_update_listeners()

    def _ingest_presence(self, topic: str, payload: dict) -> int:
        """Fold a stats payload into known clients. Returns how many
        clients changed. Shape is whatever the devices actually emit:
        live/wireless keyed by mac, or ports with a mac inside."""
        changed = 0
        now_iso = None  # timestamps come from the poller, not here
        stats_list = payload.get("stats")
        if not isinstance(stats_list, list):
            stats_list = [payload]

        device_id = payload.get("id")
        for entry_stats in stats_list:
            if not isinstance(entry_stats, dict):
                continue
            buckets = []
            for key in ("live", "wireless", "wired"):
                data = entry_stats.get(key)
                if isinstance(data, dict):
                    buckets.append(data)
            ports = entry_stats.get("ports")
            if isinstance(ports, dict):
                # wired clients show up as {port: {mac: ..., ip: ...}}
                for port_num, port_info in ports.items():
                    if isinstance(port_info, dict):
                        mac = port_info.get("mac") or port_info.get("client")
                        if mac:
                            bucket = dict(port_info)
                            bucket["p"] = port_num
                            buckets.append({mac: bucket})
            for bucket in buckets:
                for mac, info in bucket.items():
                    if not isinstance(info, dict):
                        continue
                    mac = mac if len(mac) == 17 or len(mac) == 12 else (info.get("mac") or info.get("id") or mac)
                    known = self._known_clients.get(mac, {})
                    known.update({k: v for k, v in info.items() if v is not None})
                    known.setdefault("id", mac)
                    known["_disconnected"] = False
                    if device_id:
                        known.setdefault("_parent_device_id", device_id)
                    known.pop("_seen_connecting", None)
                    self._known_clients[mac] = known
                    changed += 1
        if changed:
            _LOGGER.debug("mqtt presence: %d clients touched", changed)
        return changed

    # -- persistence --

    async def async_persist_clients(self) -> None:
        """Save known clients to entry options (throttled by callers)."""
        self.hass.config_entries.async_update_entry(
            self.entry,
            options={**self.entry.options, "known_clients": dict(self._known_clients)},
        )

    # -- poll --

    async def _async_update_data(self) -> dict:
        try:
            data = await self.client.async_fetch_site_data(self.site_id)
        except AltaAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except AltaConnectionError as err:
            raise UpdateFailed(str(err)) from err

        # Diagnostic: surface what shape the poll arrived in so we can see
        # whether `devices` (and `clients`) are populated when sensors
        # report `unknown`. Once the integration is stable, drop to DEBUG.
        _LOGGER.warning(
            "alta_control poll: data keys=%s, devices=%d, clients=%d, known=%d",
            sorted(data.keys()) if isinstance(data, dict) else type(data).__name__,
            len(data.get("devices") or []) if isinstance(data, dict) else 0,
            len(data.get("clients") or []) if isinstance(data, dict) else 0,
            len(data.get("known_clients") or {}) if isinstance(data, dict) else 0,
        )

        # mark clients the poll still sees; anything mqtt-only or dropped
        # from the state response goes away
        live_macs = {normalize_mac(c.get("id") or c.get("mac")) for c in data.get("clients", [])}
        live_macs.discard(None)

        now = time.time()
        for mac, known in self._known_clients.items():
            flat = normalize_mac(mac) or mac
            if flat in live_macs:
                known["_disconnected"] = False
            elif not known.get("_disconnected"):
                # first poll that lost them: that's the away moment, stamp
                # last_seen here and only here (same trick as the old repo)
                known["_disconnected"] = True
                known["_last_seen"] = now
            merged = next(
                (c for c in data["clients"] if (normalize_mac(c.get("id") or c.get("mac")) or c.get("id")) == flat),
                None,
            )
            if merged:
                merged.update({k: v for k, v in known.items() if k != "_disconnected"})

        # union: polled clients + known-but-away ones
        clients = list(data.get("clients", []))
        seen = {normalize_mac(c.get("id") or c.get("mac")) for c in clients}
        seen.discard(None)

        # live rows from /sites/stats: carries ip + which device each
        # client hangs off. merge into the config rows; config rows win
        # on policy fields, stats rows win on presence (ip, parent, live).
        stats_clients = extract_clients_from_stats(data.get("stats"), data.get("devices", []))
        data["stats_clients"] = stats_clients
        stats_by_mac = {normalize_mac(c.get("id") or c.get("mac")): c for c in stats_clients}
        for config_row in clients:
            norm = normalize_mac(config_row.get("id") or config_row.get("mac"))
            live = stats_by_mac.get(norm)
            if live:
                config_row["_parent_device_id"] = live.get("_parent_device_id")
                config_row["_live"] = True
                if live.get("ip"):
                    config_row["ip"] = live["ip"]
                if live.get("name") and not config_row.get("name"):
                    config_row["name"] = live["name"]
        # stats-only clients (connected but never configured) are new
        # devices: add them so the device tracker picks them up
        for norm, live in stats_by_mac.items():
            if norm not in seen:
                clients.append(dict(live))
                seen.add(norm)

        for mac, known in self._known_clients.items():
            if (normalize_mac(mac) or mac) not in seen:
                clients.append(dict(known))
        data["clients"] = clients
        data["known_clients"] = dict(self._known_clients)

        # firmware versions come from alta's distribution server, keyed by
        # model number. best effort, an outage here shouldn't fail the poll.
        data["firmware"] = await self._async_fetch_firmware()

        return data

    async def _async_fetch_firmware(self) -> dict[str, str]:
        """Latest firmware per model from dl.alta.inc."""
        import aiohttp

        from .const import FIRMWARE_DISTRIBUTION_URL

        result: dict[str, str] = {}
        try:
            async with asyncio.timeout(15):
                async with aiohttp.ClientSession() as session:
                    resp = await session.get(
                        f"{FIRMWARE_DISTRIBUTION_URL}/public.json",
                        timeout=aiohttp.ClientTimeout(total=10),
                    )
                    if resp.status != 200:
                        return result
                    distributions = (await resp.json(content_type=None)).get("distributions", [])
                    for dist in distributions or ["ap", "switch", "router"]:
                        r = await session.get(
                            f"{FIRMWARE_DISTRIBUTION_URL}/{dist}.json",
                            timeout=aiohttp.ClientTimeout(total=10),
                        )
                        if r.status == 200:
                            models = (await r.json(content_type=None)).get("models", {})
                            result.update(models)
        except Exception as err:  # noqa: BLE001 - missing firmware info is fine
            _LOGGER.debug("firmware lookup failed: %s", err)
        return result


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Alta Control from a config entry."""
    if entry.data.get(CONF_CONTROLLER_TYPE) == CONTROLLER_LOCAL:
        client = build_local_client(
            hass,
            base_url=entry.data[CONF_LOCAL_BASE_URL],
            username=entry.data[CONF_USERNAME],
            password=entry.data[CONF_PASSWORD],
        )
    else:
        client = build_cloud_client(
            hass,
            email=entry.data[CONF_EMAIL],
            password=entry.data[CONF_PASSWORD],
        )

    try:
        await client.async_login()
    except AltaAuthError as err:
        raise ConfigEntryAuthFailed(str(err)) from err
    except AltaConnectionError as err:
        raise ConfigEntryNotReady(str(err)) from err

    coordinator = AltaCoordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()

    # Devices are NOT pre-registered here. Each platform's entity supplies
    # its own DeviceInfo with `via_device=(DOMAIN, parent_mac_or_site_id)`;
    # HA's device_registry resolves those identifier tuples when the entity
    # is first added. Same pattern alta_labs uses (and alta_labs works).

    data = AltaData(coordinator, None)
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = data

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # mqtt after platforms so trackers exist to receive the first pushes.
    # local controllers have no push channel; their start returns None and
    # the coordinator just stays poll-only.
    data.mqtt = await coordinator.async_start_mqtt()

    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        data: AltaData = hass.data[DOMAIN].pop(entry.entry_id)
        await data.coordinator.async_stop_mqtt()
        # leave the known clients behind for next time
        await data.coordinator.async_persist_clients()
    return unload_ok


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Nothing stored outside hass.data, nothing to clean."""
    return None
