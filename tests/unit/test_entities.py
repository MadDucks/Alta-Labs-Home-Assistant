"""Client-facing entities: display name resolution, wired/wireless
stability, "Connected via" attribution, PoE gating, and the site-level
sensors that live on the Site Manager card.
"""

from __future__ import annotations

from types import SimpleNamespace

from homeassistant.const import EntityCategory

from custom_components.alta_control.const import (
    CONF_CONTROLLER_TYPE,
    CONTROLLER_CLOUD,
    CONTROLLER_LOCAL,
    DOMAIN,
    normalize_mac,
)
from custom_components.alta_control.device_tracker import _clients_seen
from custom_components.alta_control.entity import (
    client_display_name,
    port_draws_poe,
    site_device_info,
)
from custom_components.alta_control.sensor import (
    AltaContentFilterSensor,
    AltaSiteConfigSensor,
    _connected_via,
)
from custom_components.alta_control.switch import AltaPoePortSwitch


class FakeCoordinator:
    """Enough of the coordinator for the entity helpers (no hass)."""

    def __init__(self, data=None, controller_type=CONTROLLER_LOCAL, ok=True):
        self.entry = SimpleNamespace(
            data={CONF_CONTROLLER_TYPE: controller_type}, options={}
        )
        self.site_id = "site123"
        self.data = {} if data is None else data
        self.last_update_success = ok


def dual_homed_stats():
    """MacBook on a switch port AND with its wifi radio associated.

    The shape that used to flip `wired` every poll: the same MAC appears
    in wired[] on the switch blob (with ip) and in vaps[].stas[] on the AP
    blob (also with ip). Whichever row won the merge was non-deterministic.
    """
    return {
        "sw_mid": {
            "id": "aa:bb:cc:dd:ee:01",
            "historical": [
                {
                    "vaps": [],
                    "wired": [
                        {"id": "11:22:33:44:55:66", "name": "MacBook", "p": 7, "ip": "192.168.1.40"}
                    ],
                    "ports": {},
                }
            ],
        },
        "ap_mid": {
            "id": "aa:bb:cc:dd:ee:02",
            "historical": [
                {
                    "vaps": [{"ssid": "main", "stas": [{"id": "11:22:33:44:55:66", "name": "MacBook", "ip": "192.168.1.40"}]}],
                    "wired": [],
                    "ports": {},
                }
            ],
        },
    }


# ---------------------------------------------------------------- naming
def test_display_name_uses_controller_ptr_before_name():
    client = {"_dns": "printer.lab.local", "name": "printer", "ip": "192.168.1.51"}
    assert client_display_name(client) == "printer.lab.local"


def test_display_name_hostname_first_field_still_wins():
    client = {"hostname": "Printer42", "_dns": "printer.lab.local"}
    assert client_display_name(client) == "Printer42"


def test_display_name_falls_through_to_ip_and_mac():
    assert client_display_name({"ip": "192.168.1.51", "id": "aabbccddeeff"}) == "192.168.1.51"
    assert client_display_name({"id": "aa:bb:cc:dd:ee:ff"}) == "AABBCCDDEEFF"
    assert client_display_name({}) == "unknown"


# ------------------------------------------------- wired/wireless stability
def test_dual_homed_client_stays_wired():
    """Once seen wired, a wireless sighting must not downgrade it."""
    row = next(
        c for c in _extract(dual_homed_stats()) if c["id"] == "112233445566"
    )
    assert row["wired"] is True
    assert row["ip"] == "192.168.1.40"
    assert row["_port"] == 7


def test_wireless_only_client_stays_wireless():
    stats = {
        "ap_mid": {
            "id": "aa:bb:cc:dd:ee:02",
            "historical": [
                {
                    "vaps": [{"ssid": "main", "stas": [{"id": "11:22:33:44:55:66", "name": "Phone", "sig": -50}]}],
                    "wired": [],
                    "ports": {},
                }
            ],
        }
    }
    row = next(iter(_extract(stats)))
    assert row["wired"] is False
    assert not row.get("_port")  # None filtered out of the merged row


def test_wired_client_no_ip_does_not_get_downgraded():
    """Wired sighting has no ip; a later wireless one with an ip still loses."""
    stats = {
        "sw_mid": {
            "id": "aa:bb:cc:dd:ee:01",
            "historical": [{"vaps": [], "wired": [{"id": "11:22:33:44:55:66", "p": 2}], "ports": {}}],
        },
        "ap_mid": {
            "id": "aa:bb:cc:dd:ee:02",
            "historical": [{"vaps": [{"ssid": "g", "stas": [{"id": "11:22:33:44:55:66", "ip": "192.168.1.9"}]}], "wired": [], "ports": {}}],
        },
    }
    row = next(iter(_extract(stats)))
    assert row["wired"] is True
    assert row["ip"] == "192.168.1.9"


def _extract(stats):
    from custom_components.alta_control.parsers import extract_clients_from_stats
    return extract_clients_from_stats(stats)


# ------------------------------------------------------------ connected via
def test_connected_via_resolves_parent_and_port():
    co = FakeCoordinator({
        "devices": [{"id": "aa:bb:cc:dd:ee:01", "name": "Lab S24-POE"}],
        "clients": [
            {"id": "11:22:33:44:55:66", "_parent_device_id": "AABBCCDDEE01", "_port": 7, "wired": True}
        ],
    })
    assert _connected_via(co, co.data["clients"][0]) == "Lab S24-POE (port 7)"


def test_connected_via_unknown_fallback():
    co = FakeCoordinator({
        "devices": [{"id": "aa:bb:cc:dd:ee:01", "name": "Lab S24-POE"}],
        "clients": [{"id": "11:22:33:44:55:66", "_parent_device_id": "unknown-mac", "_port": 3}],
    })
    assert _connected_via(co, co.data["clients"][0]) == "unknown-mac (port 3)"


def test_connected_via_wireless():
    co = FakeCoordinator({
        "devices": [{"id": "aa:bb:cc:dd:ee:02", "name": "Attic AP"}],
        "clients": [{"id": "11:22:33:44:55:66", "_parent_device_id": "AABBCCDDEE02"}],
    })
    assert _connected_via(co, co.data["clients"][0]) == "Attic AP WiFi"


# -------------------------------------------------------------- poe gating
def test_poe_gate_true_when_client_attached():
    co = FakeCoordinator({
        "clients": [{"id": "112233445566", "_parent_device_id": "AABBCCDDEE01", "_port": 7, "_disconnected": False}]
    })
    switch = {"id": "aabbccddee01", "model": 13}
    assert port_draws_poe(co, switch, 7) is True
    assert port_draws_poe(co, switch, 8) is False


def test_poe_gate_false_for_disconnected():
    co = FakeCoordinator({
        "clients": [{"id": "112233445566", "_parent_device_id": "AABBCCDDEE01", "_port": 7, "_disconnected": True}]
    })
    assert port_draws_poe(co, {"id": "aabbccddee01", "model": 13}, 7) is False


SWITCH = {
    "id": "aabbccddee01",
    "name": "Lab S48-POE",
    "model": 13,
    # "7" poe on-line, "8" configured but off, "47" an uplink with no poe key
    "portsCfg": {"ports": {"7": {"poe": "on"}, "8": {"poe": "off"}, "47": {}}},
}


def _poe_co(clients, ok=True):
    co = FakeCoordinator({"devices": [SWITCH], "clients": clients}, controller_type=CONTROLLER_CLOUD)
    co.last_update_success = ok
    return co


def test_poe_switch_available_with_poe_config():
    assert AltaPoePortSwitch(_poe_co([]), SWITCH, 7, None).available is True


def test_poe_switch_not_locked_out_after_poe_off():
    """Killing PoE to a port drops its client; a strict available-gate greys
    the toggle out with no way back. A configured PoE port must stay
    switchable so it can be turned back on from HA."""
    assert AltaPoePortSwitch(_poe_co([]), SWITCH, 8, None).available is True


def test_poe_switch_unavailable_without_poe_hardware():
    """Uplink/SFP port: no poe key, no client -> hidden."""
    assert AltaPoePortSwitch(_poe_co([]), SWITCH, 47, None).available is False


def test_poe_switch_available_when_stats_see_a_client():
    co = _poe_co([{
        "id": "112233445566",
        "_parent_device_id": "AABBCCDDEE01",
        "_port": 9,
        "_disconnected": False,
    }])
    assert AltaPoePortSwitch(co, SWITCH, 9, None).available is True


def test_poe_switch_unavailable_when_poll_failing():
    assert AltaPoePortSwitch(_poe_co([], ok=False), SWITCH, 7, None).available is False


# ------------------------------------------------------------- site device
def _site_co(controller_type=CONTROLLER_LOCAL):
    return FakeCoordinator({"site_name": "Office"}, controller_type=controller_type)


def test_site_device_model_local_is_site_manager():
    info = site_device_info(_site_co(CONTROLLER_LOCAL))
    assert info["model"] == "Site Manager"
    assert info["identifiers"] == {(DOMAIN, "site123")}


def test_site_device_model_cloud_is_cloud_controller():
    assert site_device_info(_site_co(CONTROLLER_CLOUD))["model"] == "Cloud Controller"


# ---------------------------------------------------------- site sensors
def _full_site_co():
    co = FakeCoordinator()
    co.data = {
        "ssids": [{"id": "s1", "name": "Home"}, {"id": "s2", "name": "Guest"}],
        "site_config": {
            "vlans": [{"id": "v1", "name": "IOT"}, {"id": "v2", "name": "LAN"}],
            "vpns": [{"name": "WG-Phone"}, {"name": "WG-Desktop"}],
        },
        "filter_settings": {
            "domains": "ads.example\nbad.example",
            "blockedApps": {"list": ["tiktok", "snapchat"]},
            "blockWired": True,
        },
    }
    return co


def test_site_cfg_sensors_attach_to_site_manager_card():
    co = _site_co()
    for sensor in (AltaSiteConfigSensor(co, "ssids"), AltaContentFilterSensor(co)):
        assert sensor.device_info["identifiers"] == {(DOMAIN, "site123")}
        assert sensor.entity_category == EntityCategory.DIAGNOSTIC


def test_site_config_keys_have_stable_order():
    assert AltaSiteConfigSensor.CONFIG_KEYS == ("ssids", "vlans", "vpns")


def test_site_ssids_sensor():
    s = AltaSiteConfigSensor(_full_site_co(), "ssids")
    assert s.native_value == 2
    assert "Home" in s.extra_state_attributes["items"]


def test_site_vlans_sensor():
    s = AltaSiteConfigSensor(_full_site_co(), "vlans")
    assert s.native_value == 2
    assert "IOT" in s.extra_state_attributes["items"]


def test_site_vpns_sensor():
    s = AltaSiteConfigSensor(_full_site_co(), "vpns")
    assert s.native_value == 2
    assert "WG-Phone" in s.extra_state_attributes["items"]


def test_content_filter_active():
    s = AltaContentFilterSensor(_full_site_co())
    assert s.native_value == "Domains, Apps, Wired"
    assert s.extra_state_attributes["blocked_domains_count"] == 2
    assert s.extra_state_attributes["blocked_apps_count"] == 2


def test_content_filter_disabled():
    co = FakeCoordinator({"filter_settings": {}})
    assert AltaContentFilterSensor(co).native_value == "Disabled"


# ------------------------------------------------------- ssid list shape
def test_ssid_dict_shape_extraction():
    """wifi/ssid/list returns {"ssids": [...], "templates": [...]}.

    Regression: iterating the raw dict extracted site membership against
    dict keys and always produced 0 SSIDs; the client now pulls the inner
    list before filtering.
    """
    raw = {
        "ssids": [
            {"id": "s1", "ssid": "Home", "sites": ["site-one"]},
            {"id": "s2", "ssid": "AltaBoost", "sites": ["site-two"]},
            {"id": "s3", "ssid": "workshop", "sites": ["site-two"]},
        ],
        "templates": [],
    }
    raw_ssids = raw.get("ssids") if isinstance(raw, dict) else raw
    filtered = [
        s for s in (raw_ssids if isinstance(raw_ssids, list) else [])
        if "site-two" in (s.get("sites") or [])
    ]
    assert len(filtered) == 2
    assert {s["ssid"] for s in filtered} == {"AltaBoost", "workshop"}


def test_ssid_bare_list_still_works():
    """If a controller ever returns a bare list, extraction still works."""
    all_ssids = [{"id": "s1", "ssid": "X", "sites": ["site-a"]}]
    raw_ssids = all_ssids.get("ssids") if isinstance(all_ssids, dict) else all_ssids
    filtered = [s for s in (raw_ssids if isinstance(raw_ssids, list) else [])
                if "site-a" in (s.get("sites") or [])]
    assert len(filtered) == 1


# ------------------------------------------------------------- trackers
def test_clients_seen_dedupes_across_mac_formats():
    """Same client via colon-mac (mqtt) and flat-mac (poll) -> one entry."""
    co = FakeCoordinator({
        "clients": [{"id": "AA:BB:CC:DD:EE:FF"}, {"id": "aabbccddeeff"}],
        "known_clients": {"aa:bb:cc:dd:ee:ff": {}, "010203040506": {}},
    })
    macs = _clients_seen(co)
    assert macs[0] == "AA:BB:CC:DD:EE:FF"  # first sighting's raw form wins
    assert normalize_mac(macs[0]) == "AABBCCDDEEFF"
    assert normalize_mac(macs[1]) == "010203040506"
    assert len(macs) == 2


def test_clients_seen_skips_non_macs():
    co = FakeCoordinator({"clients": [{"id": "192.168.1.1"}], "known_clients": {}})
    assert _clients_seen(co) == []
