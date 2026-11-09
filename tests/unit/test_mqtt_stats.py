"""Tests for the mqtt stats feed.

While the broker is connected the devices push their client tables over
mqtt and the coordinator folds them into the same payload the
sites/stats poll returns, so the REST stats call stops. The moment the
feed cannot deliver (drop, refused connection, no mqtt at all) the REST
cadence picks the stats back up. Presence keeps flowing exactly as it
did before.

The tests drive the coordinator only through entry points that exist
today (_on_mqtt_message, _async_update_data and the client call
counters), so a reverted source fails them on behavior, not because a
new symbol went missing.
"""

from __future__ import annotations

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.alta_control import AltaCoordinator
from custom_components.alta_control.const import CONF_SITE_ID, DOMAIN

SWITCH_ID = "aa:bb:cc:dd:ee:01"
AP_ID = "aa:bb:cc:dd:ee:02"
CLIENT_MAC = "11:22:33:44:55:66"
WIRE_MAC = "22:33:44:55:66:77"
NORM_SWITCH = "AABBCCDDEE01"
NORM_AP = "AABBCCDDEE02"
NORM_CLIENT = "112233445566"
NORM_WIRE = "223344556677"


class FakeClient:
    """Counts slow polls and sites/stats POSTs separately."""

    def __init__(self, stats_payload=None):
        self.poll_calls = 0
        self.stats_calls = 0
        self.token = "tok"
        self.stats_payload = stats_payload if stats_payload is not None else {}

    async def async_fetch_site_data(self, site_id):
        self.poll_calls += 1
        return {
            "site_id": site_id,
            "site_name": "Arcade",
            "devices": [
                {"id": SWITCH_ID, "name": "Lab S24-POE", "model": 5},
                {"id": AP_ID, "name": "AP6", "model": 2},
            ],
            "clients": [],
            "state": {},
            "ssids": [],
            "site_config": {},
            "filter_settings": {},
        }

    async def async_fetch_site_stats(self, site_id):
        self.stats_calls += 1
        return self.stats_payload


class FakeMqtt:
    """Just the connected flag the REST skip reads."""

    def __init__(self, connected=True):
        self._connected = connected

    @property
    def connected(self):
        return self._connected

    def set(self, connected: bool) -> None:
        self._connected = connected

    async def async_update_token(self, token: str) -> None:
        return None


@pytest.fixture
async def make_co(hass):
    """Coordinator factory with a controllable clock, torn down cleanly.

    A stats push schedules a debounced refresh (that is the feature), so
    the teardown drains pending tasks and shuts the coordinator down -
    that cancels the debouncer's cooldown timer and the persist timer,
    which the harness otherwise reports as lingering.
    """
    holder = {}

    def _make(stats_payload=None):
        entry = MockConfigEntry(domain=DOMAIN, data={CONF_SITE_ID: "site123"})
        co = AltaCoordinator(hass, entry, FakeClient(stats_payload))
        co._test_clock = {"now": 1000.0}
        co._clock = lambda: co._test_clock["now"]

        async def _no_firmware() -> dict:
            return {}

        co._async_fetch_firmware = _no_firmware
        holder["co"] = co
        return co

    yield _make
    co = holder.get("co")
    if co is not None:
        await hass.async_block_till_done()
        await co.async_shutdown()


def _stats_rows(co):
    """The live client rows the coordinator merged, keyed by mac."""
    data = co.data or {}
    return {c["id"]: c for c in data.get("stats_clients") or []}


# ------------------------------------------------------- rest skip / fallback
async def test_mqtt_connected_skips_rest_stats(make_co):
    """Broker up: the tick polls the slow four and skips sites/stats."""
    co = make_co()
    co._mqtt = FakeMqtt(True)
    await co._async_update_data()
    assert co.client.poll_calls == 1
    assert co.client.stats_calls == 0


async def test_mqtt_down_keeps_rest_polling(make_co):
    """Broker dropped: the first due tick fetches sites/stats again."""
    co = make_co()
    mqtt = FakeMqtt(True)
    co._mqtt = mqtt
    await co._async_update_data()
    assert co.client.stats_calls == 0
    mqtt.set(False)
    co._test_clock["now"] += co._stats_interval
    await co._async_update_data()
    assert co.client.stats_calls == 1


async def test_reconnect_stops_rest_again(make_co):
    """Broker back: REST stops on the next tick without another call."""
    co = make_co()
    mqtt = FakeMqtt(False)
    co._mqtt = mqtt
    co._test_clock["now"] += co._stats_interval
    await co._async_update_data()
    assert co.client.stats_calls == 1
    mqtt.set(True)
    co._test_clock["now"] += co._stats_interval
    await co._async_update_data()
    assert co.client.stats_calls == 1  # still one, the REST call


async def test_no_mqtt_at_all_polls_rest_stats(make_co):
    """Local controller (async_start_mqtt returns None): plain REST."""
    co = make_co()  # _mqtt stays None
    await co._async_update_data()
    assert co.client.stats_calls == 1


# ------------------------------------------------------------- mqtt fold
async def test_stats_message_folds_without_rest(make_co, hass):
    """A push lands in the payload and shows up in the merged rows -
    with the broker connected, sites/stats is never called."""
    co = make_co()
    co._mqtt = FakeMqtt(True)
    await co._async_update_data()
    assert co.client.stats_calls == 0

    co._on_mqtt_message("site/site123/viewer", {
        "id": AP_ID,
        "wireless": {CLIENT_MAC: {"ip": "10.0.0.5", "name": "phone", "sig": -55}},
    })
    await hass.async_block_till_done()  # drain the debounced refresh

    assert co.client.stats_calls == 0  # still never called
    blob = co._last_stats_payload[NORM_AP]
    assert blob["id"] == NORM_AP
    (sta,) = blob["historical"][0]["vaps"][0]["stas"]
    assert sta == {"id": CLIENT_MAC, "ip": "10.0.0.5", "name": "phone", "sig": -55}

    rows = _stats_rows(co)
    assert rows[NORM_CLIENT]["ip"] == "10.0.0.5"
    assert rows[NORM_CLIENT]["_parent_device_id"] == NORM_AP
    assert rows[NORM_CLIENT]["_sig"] == -55
    assert rows[NORM_CLIENT]["wired"] is False
    # the merged client list picked the stats-only client up too
    merged = {c["id"]: c for c in co.data["clients"]}
    assert merged[NORM_CLIENT]["ip"] == "10.0.0.5"


async def test_push_replaces_only_that_devices_blob(make_co, hass):
    """A push rewrites the pushing device's table; the other device's
    rows survive it."""
    co = make_co()
    co._mqtt = FakeMqtt(True)
    await co._async_update_data()
    co._on_mqtt_message("t", {
        "id": SWITCH_ID,
        "ports": {"5": {"mac": CLIENT_MAC, "ip": "10.0.0.9"}},
    })
    await hass.async_block_till_done()
    co._on_mqtt_message("t", {
        "id": AP_ID,
        "wireless": {WIRE_MAC: {"ip": "10.0.0.8", "name": "laptop"}},
    })
    # the debouncer defers this refresh (the previous push still holds
    # the cooldown), so run the merge the way the next tick would
    await co.async_refresh()

    rows = _stats_rows(co)
    assert rows[NORM_CLIENT]["_parent_device_id"] == NORM_SWITCH
    assert rows[NORM_WIRE]["_parent_device_id"] == NORM_AP


async def test_fresh_push_drops_gone_client(make_co, hass):
    """A device's newest push replaces its stale rows wholesale: a
    client that left does not linger on its old table."""
    co = make_co()
    co._mqtt = FakeMqtt(True)
    await co._async_update_data()
    co._on_mqtt_message("t", {
        "id": AP_ID,
        "wireless": {CLIENT_MAC: {"ip": "10.0.0.5", "name": "phone"}},
    })
    await hass.async_block_till_done()
    assert NORM_CLIENT in _stats_rows(co)

    co._on_mqtt_message("t", {
        "id": AP_ID,
        "wireless": {WIRE_MAC: {"ip": "10.0.0.8", "name": "laptop"}},
    })
    # debouncer cooldown defers the refresh; merge the way a tick would
    await co.async_refresh()
    rows = _stats_rows(co)
    assert NORM_CLIENT not in rows
    assert NORM_WIRE in rows


async def test_ports_push_becomes_a_wired_row(make_co, hass):
    """ports buckets (port -> mac inside) map to wired rows with an int
    port, exactly like the REST rows do."""
    co = make_co()
    co._mqtt = FakeMqtt(True)
    await co._async_update_data()
    co._on_mqtt_message("t", {
        "id": SWITCH_ID,
        "ports": {"7": {"mac": CLIENT_MAC, "ip": "10.0.0.9"}},
    })
    await hass.async_block_till_done()

    row = _stats_rows(co)[NORM_CLIENT]
    assert row["wired"] is True
    assert row["_port"] == 7
    assert row["_via_direct"] is True
    assert row["_parent_device_id"] == NORM_SWITCH


async def test_live_rows_on_a_switch_are_wired(make_co, hass):
    """A port box's live table is its wired client list - the rows must
    not read as WiFi clients."""
    co = make_co()
    co._mqtt = FakeMqtt(True)
    await co._async_update_data()
    co._on_mqtt_message("t", {
        "id": SWITCH_ID,
        "live": {CLIENT_MAC: {"ip": "10.0.0.9", "name": "nas"}},
    })
    await hass.async_block_till_done()

    row = _stats_rows(co)[NORM_CLIENT]
    assert row["wired"] is True
    assert row["_parent_device_id"] == NORM_SWITCH


async def test_live_rows_on_an_ap_are_wireless(make_co, hass):
    """An ap's live table is its wireless associations."""
    co = make_co()
    co._mqtt = FakeMqtt(True)
    await co._async_update_data()
    co._on_mqtt_message("t", {
        "id": AP_ID,
        "live": {CLIENT_MAC: {"ip": "10.0.0.5", "sig": -61}},
    })
    await hass.async_block_till_done()

    row = _stats_rows(co)[NORM_CLIENT]
    assert row["wired"] is False
    assert row["_sig"] == -61


async def test_wired_bucket_becomes_rows_with_ports(make_co, hass):
    """wired buckets (mac -> info with a port) map to wired rows."""
    co = make_co()
    co._mqtt = FakeMqtt(True)
    await co._async_update_data()
    co._on_mqtt_message("t", {
        "id": SWITCH_ID,
        "wired": {CLIENT_MAC: {"p": "12", "ip": "10.0.0.9"}},
    })
    await hass.async_block_till_done()

    row = _stats_rows(co)[NORM_CLIENT]
    assert row["_port"] == 12
    assert row["_via_direct"] is True


async def test_empty_bucket_clears_the_devices_rows(make_co, hass):
    """An explicitly empty table is a client table - the empty one."""
    co = make_co()
    co._mqtt = FakeMqtt(True)
    await co._async_update_data()
    co._on_mqtt_message("t", {
        "id": AP_ID,
        "wireless": {CLIENT_MAC: {"ip": "10.0.0.5"}},
    })
    await hass.async_block_till_done()
    assert NORM_CLIENT in _stats_rows(co)

    co._on_mqtt_message("t", {"id": AP_ID, "wireless": {}})
    # debouncer cooldown defers the refresh; merge the way a tick would
    await co.async_refresh()
    assert NORM_CLIENT not in _stats_rows(co)


async def test_junk_push_clears_nothing(make_co, hass):
    """A push whose only rows fail to parse (traffic tables, macless
    placeholders) must not wipe the device's previous rows."""
    co = make_co()
    co._mqtt = FakeMqtt(True)
    await co._async_update_data()
    co._on_mqtt_message("t", {
        "id": AP_ID,
        "wireless": {CLIENT_MAC: {"ip": "10.0.0.5"}},
    })
    await hass.async_block_till_done()
    assert NORM_CLIENT in _stats_rows(co)

    co._on_mqtt_message("t", {
        "id": AP_ID,
        "live": {"not-a-mac": {"ip": "1.2.3.4"}},
        "ports": {"0": {"tx": 1234, "rx": 5678}},
    })
    await hass.async_block_till_done()
    assert NORM_CLIENT in _stats_rows(co)


async def test_presence_still_flows_with_stats_pushes(make_co):
    """The push that feeds stats also feeds presence, unchanged: the
    same message lands in known_clients with its fields and stays
    connected. These asserts hold before and after the stats feature -
    they guard the existing path."""
    co = make_co()
    co._mqtt = FakeMqtt(True)
    await co._async_update_data()
    co._on_mqtt_message("t", {
        "id": AP_ID,
        "wireless": {CLIENT_MAC: {"ip": "10.0.0.5", "name": "phone", "sig": -55}},
    })
    known = co._known_clients[NORM_CLIENT]
    assert known["ip"] == "10.0.0.5"
    assert known["name"] == "phone"
    assert known["_disconnected"] is False
