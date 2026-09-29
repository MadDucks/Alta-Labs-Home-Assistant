"""Smoke test: the alta_control package imports and core helpers behave.

Verifies the test harness can load the flat DSH package exactly as HA mounts
it (as `alta_control` under custom_components/).
"""

import pytest

import alta_control.const as const
import alta_control.entity as entity
import alta_control.parsers as parsers


def test_normalize_mac_variants():
    assert const.normalize_mac("AA:BB:CC:DD:EE:FF") == "AABBCCDDEEFF"
    assert const.normalize_mac("aa-bb-cc-dd-ee-ff") == "AABBCCDDEEFF"
    assert const.normalize_mac("aabb.ccdd.eeff") == "AABBCCDDEEFF"
    assert const.normalize_mac("not-a-mac") is None
    assert const.normalize_mac(None) is None


def test_device_type_mapping():
    assert const.device_type(3) == "sw"
    assert const.device_type(12) == "sw"
    assert const.device_type(1) == "ap"
    assert const.device_type(10) == "router"
    assert const.device_type("nope") is None


def test_is_switch_and_poe_capable():
    assert entity.is_switch({"model": 3}) is True
    assert entity.is_switch({"model": 1}) is False
    # S12 (12) is a switch but NOT poe-capable
    assert entity.is_switch({"model": 12}) is True
    assert entity.is_poe_capable({"model": 12}) is False
    assert entity.is_poe_capable({"model": 13}) is True  # S48-POE


def test_get_port():
    device = {"portsCfg": {"ports": {"7": {"poe": "on"}}}}
    assert entity.get_port(device, 7) == {"poe": "on"}
    assert entity.get_port(device, 3) == {}


def test_extract_clients_wired_and_wireless():
    stats = {
        "mid1": {
            "id": "aa:bb:cc:dd:ee:01",
            "historical": [
                {
                    "vaps": [{"ssid": "main", "stas": [{"id": "11:22:33:44:55:66", "name": "Phone", "sig": -55}]}],
                    "wired": [{"id": "77:88:99:aa:bb:cc", "p": 5, "ip": "192.168.1.50"}],
                    "ports": {},
                }
            ],
        }
    }
    clients = parsers.extract_clients_from_stats(stats)
    c = {x["id"]: x for x in clients}
    assert phys_wireless(c, "112233445566") is True
    assert c["112233445566"]["_parent_device_id"] == "AABBCCDDEE01"
    assert c["778899AABBCC"]["wired"] is True
    assert c["778899AABBCC"]["_port"] == 5


def phys_wireless(c, key):
    return c[key].get("wired") is False
