"""Client→port attribution stability (the "moving ports" fix).

Every forwarding device's stats see clients that only transit through
it, so the same MAC shows up in several device blobs per poll. These
tests pin which sighting wins, and that the coordinator keeps the last
authoritative attribution when only forwarding views are available.
"""

from __future__ import annotations

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

import custom_components.alta_control.parsers as parsers
from custom_components.alta_control import AltaCoordinator
from custom_components.alta_control.const import CONF_SITE_ID, DOMAIN

ROUTER = "aa:bb:cc:dd:ee:01"  # Route10
SWB = "aa:bb:cc:dd:ee:02"     # S24-POE, NAS on port 5, uplink to router on port 24
AP = "aa:bb:cc:dd:ee:03"

NAS = "11:22:33:44:55:66"
IPHONE = "22:33:44:55:66:77"

N = lambda mid: mid.upper().replace(":", "")  # noqa: E731


def _blob(dev_mac, wired=(), vaps=()):
    return {
        "id": dev_mac,
        "historical": [{"vaps": list(vaps), "wired": list(wired), "ports": {}}],
    }


def _devices():
    return [{"id": ROUTER}, {"id": SWB}, {"id": AP}]


# ------------------------------------------------------------------ parser
def test_access_switch_wins_over_upstream_leak():
    """NAS on swB:5; the router leaks the NAS on its downlink port 1.

    The winner must be the access switch regardless of blob order —
    the old first-sighting rule flipped this every poll.
    """
    router_blob = _blob(ROUTER, wired=[
        {"id": SWB, "p": 1},  # the router's port toward swB (the edge)
        {"id": NAS, "p": 1, "ip": "192.168.1.114"},  # transit leak
    ])
    swb_blob = _blob(SWB, wired=[
        {"id": ROUTER, "p": 24},  # swB's uplink edge
        {"id": NAS, "p": 5, "ip": "192.168.1.114"},  # physical access port
    ])
    stats = {"r_mid": router_blob, "b_mid": swb_blob}
    row = parsers.extract_clients_from_stats(stats, _devices())[0]
    assert row["id"] == N(NAS)
    assert row["_parent_device_id"] == N(SWB)
    assert row["_port"] == 5
    assert row["_via_direct"] is True

    # same answer when the server lists the downstream device first
    stats_rev = {"b_mid": swb_blob, "r_mid": router_blob}
    row = parsers.extract_clients_from_stats(stats_rev, _devices())[0]
    assert row["_parent_device_id"] == N(SWB)
    assert row["_port"] == 5


def test_wireless_beats_leaked_wired_row():
    """iPhone on WiFi: the AP's stas row is the truth, even though the
    switch it hangs off reports a wired row on the AP's port."""
    sw_blob = _blob(SWB, wired=[
        {"id": AP, "p": 3},  # the AP uplink edge
        {"id": IPHONE, "p": 3, "ip": "192.168.1.210"},  # station behind the AP
    ])
    ap_blob = _blob(AP, vaps=[
        {"ssid": "main", "stas": [
            {"id": IPHONE, "name": "Ryley iPhone", "ip": "192.168.1.210", "sig": -55}
        ]},
    ])
    row = parsers.extract_clients_from_stats({"sw": sw_blob, "ap": ap_blob}, _devices())[0]
    assert row["wired"] is False
    assert row["_parent_device_id"] == N(AP)
    assert "_port" not in row  # the leak's port must not survive the WiFi win

    # and when the leak is parsed first (switch before AP in device order
    # is impossible after sorting, so force it with a lower switch mac)
    low_sw = "aa:bb:cc:dd:ee:01"
    sw_blob2 = _blob(low_sw, wired=[
        {"id": AP, "p": 3},
        {"id": IPHONE, "p": 3, "ip": "192.168.1.210"},
    ])
    row = parsers.extract_clients_from_stats({"sw": sw_blob2, "ap": ap_blob}, _devices())[0]
    assert row["wired"] is False
    assert row["_parent_device_id"] == N(AP)


def test_wireless_only_claim_survives_later_leak():
    """Wireless claim first, then a different upstream device's leak arrives
    in the same response — the AP attribution must stand."""
    ap_blob = _blob(AP, vaps=[
        {"ssid": "main", "stas": [{"id": IPHONE, "ip": "192.168.1.210", "sig": -55}]}
    ])
    router_leak = _blob(ROUTER, wired=[
        {"id": AP, "p": 1},  # router's transit edge toward the AP's switch
        {"id": IPHONE, "p": 1, "ip": "192.168.1.210"},
    ])
    sw_edged = _blob(SWB, wired=[{"id": ROUTER, "p": 24}, {"id": IPHONE, "p": 24}])
    row = parsers.extract_clients_from_stats(
        {"r": router_leak, "b": sw_edged, "a": ap_blob}, _devices())[0]
    assert row["wired"] is False
    assert row["_parent_device_id"] == N(AP)


def test_forwarding_only_sighting_is_marked_indirect():
    """A client seen ONLY through upstream devices still gets tracked, but
    tagged _via_direct=False so the coordinator won't trust the guess."""
    router_leak = _blob(ROUTER, wired=[
        {"id": SWB, "p": 1},
        {"id": NAS, "p": 1, "ip": "192.168.1.114"},
    ])
    row = parsers.extract_clients_from_stats({"r": router_leak}, _devices())[0]
    assert row["_via_direct"] is False
    assert row["wired"] is True


def test_port_move_inside_window_prefers_freshest_ts():
    """One switch, entries before and after a desk move: the newer entry
    wins no matter which order the window lists them."""
    rows_before = [
        {"id": NAS, "p": 3, "ip": "192.168.1.114", "timestamp": 1100},
        {"id": NAS, "p": 5, "ip": "192.168.1.114", "timestamp": 1200},
    ]
    stats = {"b": _blob(SWB, wired=rows_before)}
    row = parsers.extract_clients_from_stats(stats, _devices())[0]
    assert row["_port"] == 5

    stats = {"b": _blob(SWB, wired=list(reversed(rows_before)))}
    row = parsers.extract_clients_from_stats(stats, _devices())[0]
    assert row["_port"] == 5


def test_uplink_tagged_row_is_never_the_access_port():
    stats = {
        "sw": _blob(SWB, wired=[
            {"id": NAS, "p": 9, "ip": "192.168.1.114", "uplink": True},
        ]),
        "ap": _blob(AP, vaps=[
            {"ssid": "main", "stas": [{"id": NAS, "ip": "192.168.1.114"}]}
        ]),
    }
    row = parsers.extract_clients_from_stats(stats, _devices())[0]
    assert row["wired"] is False
    assert row["_parent_device_id"] == N(AP)


# -------------------------------------------------------------- coordinator
class FakeClient:
    """Client stub for sequential polls: pops one payload per fetch and
    hands its stats to async_fetch_site_stats (the polls are split)."""

    def __init__(self, payloads):
        self.payloads = payloads
        self.current: dict = {}

    async def async_fetch_site_data(self, site_id):
        assert site_id == "site123"
        self.current = self.payloads.pop(0)
        return {k: v for k, v in self.current.items() if k != "stats"}

    async def async_fetch_site_stats(self, site_id):
        return self.current.get("stats", {})


@pytest.fixture
def make_co(hass):
    holder = {}

    def _make(client):
        entry = MockConfigEntry(domain=DOMAIN, data={CONF_SITE_ID: "site123"}, options={})
        co = AltaCoordinator(hass, entry, client)

        async def _no_firmware() -> dict:
            return {}

        co._async_fetch_firmware = _no_firmware
        holder["co"] = co
        return co

    yield _make
    co = holder.get("co")
    if co is not None and co._persist_timer is not None:
        co._persist_timer.cancel()
        co._persist_timer = None


def _poll_payload(sw_offline: bool):
    stats = {}
    if not sw_offline:
        stats["b_mid"] = _blob(
            SWB,
            wired=[{"id": ROUTER, "p": 24}, {"id": NAS, "p": 5, "ip": "192.168.1.114"}],
        )
    stats["r_mid"] = _blob(
        ROUTER,
        wired=[
            {"id": SWB, "p": 1, **({} if not sw_offline else {})},
            {"id": NAS, "p": 1, "ip": "192.168.1.114"},
        ],
    )
    return {
        "site_id": "site123",
        "devices": _devices(),
        "clients": [{"id": NAS, "name": "arcade_nas"}],
        "ssids": [],
        "stats": stats,
        "state": {},
    }


async def test_poll_keeps_last_attribution_when_stats_are_forwarding_only(make_co):
    """Access switch briefly missing from the response: the client's last
    real port must not flap to the router's transit port."""
    co = make_co(FakeClient([_poll_payload(sw_offline=False), _poll_payload(sw_offline=True)]))
    # the coordinator fetches only the cadence that is due; a second
    # fresh poll needs the injected clock to move a whole interval
    co._test_clock = {"now": 0.0}
    co._clock = lambda: co._test_clock["now"]

    data = await co._async_update_data()
    row = next(c for c in data["clients"] if N(c["id"]) == N(NAS))
    assert row["_parent_device_id"] == N(SWB)
    assert row["_port"] == 5

    co._test_clock["now"] = co._poll_interval
    data = await co._async_update_data()
    row = next(c for c in data["clients"] if N(c["id"]) == N(NAS))
    assert row["_parent_device_id"] == N(SWB)  # not the router
    assert row["_port"] == 5  # not the router's transit port 1


async def test_stats_only_forwarding_client_tracks_without_attribution(make_co):
    """A brand-new client seen only via upstream devices is tracked, but
    shows no parent/port until a direct sighting exists."""
    client = FakeClient([_poll_payload(sw_offline=True)])
    client.payloads[0]["clients"] = []
    co = make_co(client)

    data = await co._async_update_data()
    row = next(c for c in data["clients"] if c["id"] == N(NAS))
    assert "_parent_device_id" not in row
    assert "_port" not in row
    assert row["ip"] == "192.168.1.114"  # presence came through


# ------------------------------------------------------------------- mqtt
def _edge_setup(co):
    co._stats_edge_ports = {N(ROUTER): {1}, N(SWB): {24}}
    co._device_mac_ids = {N(ROUTER), N(SWB), N(AP)}


async def test_mqtt_uplink_port_records_presence_only(make_co):
    co = make_co(FakeClient([]))
    _edge_setup(co)
    co._ingest_presence("t", {
        "id": SWB,
        "ports": {"24": {"mac": NAS, "ip": "192.168.1.114"}},
    })
    known = co._known_clients[N(NAS)]
    assert known["_disconnected"] is False
    assert "_port" not in known
    assert "_parent_device_id" not in known


async def test_mqtt_access_port_updates_attribution_every_sighting(make_co):
    """A client moved to another port follows it — the old first-sighting
    freeze kept the original port forever."""
    co = make_co(FakeClient([]))
    _edge_setup(co)
    co._ingest_presence("t", {"id": SWB, "ports": {"5": {"mac": NAS, "ip": "192.168.1.114"}}})
    assert co._known_clients[N(NAS)]["_port"] == 5
    assert co._known_clients[N(NAS)]["_parent_device_id"] == N(SWB)
    co._ingest_presence("t", {"id": SWB, "ports": {"9": {"mac": NAS, "ip": "192.168.1.114"}}})
    assert co._known_clients[N(NAS)]["_port"] == 9


async def test_mqtt_uplink_neighbor_mac_never_becomes_a_client(make_co):
    """The mac on an uplink row is the downstream switch itself — it must
    not grow a device tracker in known_clients."""
    co = make_co(FakeClient([]))
    co._device_mac_ids = {N(SWB)}
    co._ingest_presence("t", {"id": ROUTER, "ports": {"1": {"mac": SWB, "ip": "192.168.1.1"}}})
    assert co._known_clients == {}