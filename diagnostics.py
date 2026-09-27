"""Diagnostics download, redacted.

Same idea as the old integration: hand over enough state to debug a
problem without handing over your network's guest list. Known macs,
ips and tokens get scrubbed.
"""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from homeassistant.const import CONF_EMAIL, CONF_PASSWORD

from . import AltaData
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

# keys that never belong in a diagnostics dump
TO_REDACT = {
    "id",
    "mac",
    "ip",
    "hostname",
    "name",
    "token",
    "Token",
    "refresh_token",
    "email",
    "password",
    "ssid",  # ssid name, not the config block
    "serial",
    "sn",
    "owner",
    "admin",
    "username",
    "contact",
}


def _redact_device(device: dict) -> dict:
    """Keep the useful bits of a device, drop identity."""
    return {
        "model": device.get("model"),
        "status": device.get("status"),
        "version": device.get("version"),
        "uptime": device.get("uptime"),
        "has_mid": bool(device.get("mid")),
        "port_count": len((device.get("portsCfg") or {}).get("ports") or {}),
    }


def _redact_client(client: dict) -> dict:
    """Keep presence-relevant bits, scrub identity."""
    return {
        "wired": client.get("wired"),
        "disconnected": client.get("_disconnected"),
        "has_ip": bool(client.get("ip")),
        "last_seen": client.get("_last_seen"),
    }


def _redact_ssid(ssid: dict) -> dict:
    return {
        "id": str(ssid.get("id"))[:4] + "..." if ssid.get("id") else None,
        "enabled": (ssid.get("config") or {}).get("enabled", ssid.get("enabled")),
        "hidden": (ssid.get("config") or {}).get("hidden"),
    }


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Diagnostics for one config entry. Credentials never make it in."""
    data: AltaData = hass.data[DOMAIN][entry.entry_id]
    coordinator = data.coordinator
    poll = coordinator.data

    return {
        "entry": {
            "title": entry.title,
            "site_id": str(entry.data.get("site_id"))[:6] + "...",
            "controller": entry.data.get("controller_type"),
            "email": async_redact_data({"email": entry.data.get(CONF_EMAIL)}, {"email"}).get("email"),
            # belt and suspenders: never include the password, even hashed
            "password_set": bool(entry.data.get(CONF_PASSWORD)),
        },
        "mqtt_connected": bool(data.mqtt and data.mqtt._connected),
        "coordinator_last_refresh": coordinator.last_update_success,
        "known_client_count": len(coordinator.data.get("known_clients") or {}),
        "devices": [_redact_device(d) for d in poll.get("devices", [])],
        "clients": [_redact_client(c) for c in poll.get("clients", [])],
        "ssids": [_redact_ssid(s) for s in poll.get("ssids", [])],
        "firmware_models_known": sorted((poll.get("firmware") or {}).keys()),
    }