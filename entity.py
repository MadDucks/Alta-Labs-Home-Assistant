"""Shared bits for entity platforms: device info grouping + lookup helpers.

Pattern lifted from alta_labs (which works): use `via_device` (tuple form)
not `via_device_id`. HA's DeviceInfo resolver converts the identifier tuple
into the registered device's via-link automatically — no eager validation,
no pre-registration needed.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, MANUFACTURER, device_type, model_name, normalize_mac

if TYPE_CHECKING:
    # only for type hints, the real class lives in __init__ which imports us
    from . import AltaCoordinator


def site_device_info(coordinator: "AltaCoordinator") -> DeviceInfo:
    """The site-level 'Site Manager' controller device.

    Identifier uses the site id so it can be looked up as a via_device.
    Every network device (AP/switch/router) parents to this device, and it
    carries the site-scope diagnostic sensors (content filter, SSIDs,
    VLANs, VPN clients — Ticket 7).
    """
    from .const import CONF_CONTROLLER_TYPE, CONTROLLER_LOCAL

    ctype = (coordinator.entry.data or {}).get(CONF_CONTROLLER_TYPE) if coordinator.entry else None
    model = "Site Manager" if ctype == CONTROLLER_LOCAL else "Cloud Controller"
    return DeviceInfo(
        identifiers={(DOMAIN, coordinator.site_id)},
        name=coordinator.data.get("site_name", "Alta"),
        manufacturer=MANUFACTURER,
        model=model,
        configuration_url=f"https://manage.alta.inc/site/{coordinator.site_id}",
    )


def network_device_info(coordinator: "AltaCoordinator", device: dict) -> DeviceInfo:
    """Device info for an ap/switch/router, nested under the site.

    Uses `via_device=(DOMAIN, site_id)` so HA links the card to the site.
    Identifier is the normalized MAC so parent lookups in client_device_info
    can match it.
    """
    dev_id = normalize_mac(device.get("id")) or device.get("id")
    info = DeviceInfo(
        identifiers={(DOMAIN, dev_id)},
        connections={("mac", dev_id)},
        name=device.get("name") or dev_id,
        manufacturer=MANUFACTURER,
        via_device=(DOMAIN, coordinator.site_id),
        configuration_url=f"https://manage.alta.inc/site/{coordinator.site_id}",
    )
    model = device.get("model")
    if model is not None:
        # "AP6-Pro", "S24-POE", etc. when the integer is in the table,
        # otherwise the legacy "Model N" form.
        info["model"] = model_name(model) or f"Model {model}"
    sw_version = device.get("version") or device.get("firmware")
    if sw_version:
        info["sw_version"] = str(sw_version)
    return info


def client_display_name(client: dict) -> str:
    """Client name, best available, never a bare MAC while an IP exists.

    Resolution order (Ticket 2): hostname (DNS name) first, then friendly
    name, then IPv4/IP address, and only as a last resort the MAC.
    """
    for key in ("hostname", "name"):
        val = client.get(key)
        if val:
            return str(val)
    for key in ("ip", "ip_address", "ipv4"):
        val = client.get(key)
        if val:
            return str(val)
    mac = normalize_mac(client.get("id") or client.get("mac")) or client.get("id") or "unknown"
    return mac


def client_device_info(coordinator: "AltaCoordinator", client: dict) -> DeviceInfo:
    """A known client gets its own device card, nested under its parent
    ap/switch if known, else the site.
    """
    mac = normalize_mac(client.get("id")) or client.get("id")
    via = client.get("_parent_device_id")
    info = DeviceInfo(
        identifiers={(DOMAIN, mac)},
        connections={("mac", mac)},
        name=client_display_name(client),
        manufacturer=None,
    )
    if via:
        via_mac = normalize_mac(via) or via
        info["via_device"] = (DOMAIN, via_mac)
    else:
        info["via_device"] = (DOMAIN, coordinator.site_id)
    return info


def find_device(
    coordinator: "AltaCoordinator",
    device_id,
    fallback: dict | None = None,
) -> dict | None:
    """Look up a device dict by id (mac, any case/separators).

    Returns `fallback` (a snapshot captured at setup time) if the live
    coordinator data does not contain this device. This prevents sensor
    states going `unknown` after the first refresh when the REST poll
    loses a device (offline APs sometimes drop out of /api/site/state).
    Same pattern alta_labs uses for _initial_device_data.
    """
    want = normalize_mac(device_id) or device_id
    if coordinator.data is not None:
        for device in coordinator.data.get("devices", []) or []:
            if (normalize_mac(device.get("id")) or device.get("id")) == want:
                return device
    return fallback


def is_switch(device: dict) -> bool:
    """Is this box a switch?"""
    return device_type(device.get("model")) == "sw"


def is_poe_capable(device: dict) -> bool:
    """Can this model do PoE at all? S12 (model 12) can't, the rest can."""
    from .const import POE_CAPABLE_MODELS

    try:
        return int(device.get("model")) in POE_CAPABLE_MODELS
    except (TypeError, ValueError):
        return False


def get_port(device: dict, port_index: int) -> dict:
    """Port config blob for a switch port (0-based index -> portsCfg)."""
    ports = (device.get("portsCfg") or {}).get("ports") or {}
    return ports.get(str(port_index)) or {}


def port_draws_poe(coordinator: "AltaCoordinator", device: dict, port_index: int) -> bool:
    """Is any live client attached to this switch port right now?

    A port only consumes PoE energy when a powered device hangs off it, so
    clients attached here (port_ + parent=this switch) are the signal.
    Used to gate PoE control availability (Ticket 4): no client on the port
    today => no energy being drawn => don't offer a meaningless toggle.
    """
    device_mac = normalize_mac(device.get("id")) or device.get("id")
    for client in coordinator.data.get("clients", []) or []:
        if client.get("_port") != port_index:
            continue
        parent = normalize_mac(client.get("_parent_device_id")) or client.get("_parent_device_id")
        if parent == device_mac and not client.get("_disconnected"):
            return True
    return False


def find_client(
    coordinator: "AltaCoordinator",
    mac: str,
    fallback: dict | None = None,
) -> dict | None:
    """Client dict by mac, from the merged poll+mqtt view. Falls back to
    the known map since away clients only live there. Keys in known_clients
    can be colon or flat format, so compare normalized.

    `fallback` is a snapshot captured at setup time, returned when neither
    the live `clients` list nor the `known_clients` map has the mac.
    Keeps the entity from emitting `unknown` when the mac is dropped
    from both sources between polls.
    """
    want = normalize_mac(mac) or mac
    if coordinator.data is not None:
        for client in coordinator.data.get("clients", []) or []:
            if (normalize_mac(client.get("id") or client.get("mac")) or client.get("id")) == want:
                return client
        known = coordinator.data.get("known_clients") or {}
        client = known.get(want)
        if client is None:
            # key format mismatch (colon vs flat): scan normalized
            for key, value in known.items():
                if normalize_mac(key) == want:
                    client = value
                    break
        if client is not None:
            return dict(client)
    return fallback


def ssid_list(coordinator: "AltaCoordinator") -> list[dict]:
    """SSIDs for this site, already filtered by the coordinator."""
    return coordinator.data.get("ssids", [])


class AltaEntity(CoordinatorEntity["AltaCoordinator"]):
    """Base entity: knows the coordinator, that's it. Naming comes from
    has_entity_name + entity_description, not string soup.
    """

    _attr_has_entity_name = True

    def __init__(self, coordinator: "AltaCoordinator") -> None:
        super().__init__(coordinator)
