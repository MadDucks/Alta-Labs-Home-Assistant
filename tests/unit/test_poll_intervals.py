"""Tests for the split poll cadences.

The slow REST poll (site state, site list, ssids, filters) and
sites/stats run on independent intervals: both default to 5 minutes,
and the stats cadence can be shortened to 60s for the live client rows.
The coordinator ticks at whichever interval is faster and each pass
fetches only the cadence that is due, merging fresh stats rows into the
carried payload.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.alta_control import AltaCoordinator
from custom_components.alta_control.client import AltaClient, AltaCloudClient, AltaLocalClient
from custom_components.alta_control.const import (
    CONF_POLL_INTERVAL,
    CONF_SITE_ID,
    DOMAIN,
    UPDATE_INTERVAL,
)

DEVICE_ID = "aabbccddee01"
CLIENT_MAC = "11:22:33:44:55:66"


def _stats_const():
    """Post-change-only const symbols, imported lazily so the file still
    loads (and the behavior tests still RUN) against the pre-change
    source - a reverted source must fail these tests on behavior, not on
    collection."""
    from custom_components.alta_control.const import CONF_STATS_INTERVAL

    return CONF_STATS_INTERVAL


class FakeClient:
    """Counts the slow poll and the sites/stats POST separately."""

    def __init__(self) -> None:
        self.poll_calls = 0
        self.stats_calls = 0
        self.stats_payload: dict = {
            "mid": {
                "id": DEVICE_ID,
                "historical": [{
                    "vaps": [{"ssid": "main", "stas": [{"id": CLIENT_MAC, "ip": "192.168.1.40"}]}],
                    "wired": [],
                    "ports": {},
                }],
            }
        }

    async def async_fetch_site_data(self, site_id):
        self.poll_calls += 1
        return {
            "site_id": site_id,
            "site_name": "Arcade",
            "devices": [{"id": DEVICE_ID, "name": "Lab S24-POE", "model": 5}],
            "clients": [{"id": CLIENT_MAC, "name": "config-row"}],
            "state": {},
            "ssids": [],
            "site_config": {},
            "filter_settings": {},
        }

    async def async_fetch_site_stats(self, site_id):
        self.stats_calls += 1
        return self.stats_payload


@pytest.fixture
def make_co(hass):
    """Coordinator factory with a controllable clock.

    The due checks read the injected `co._clock` handle, so a direct
    _async_update_data() call only refetches when the clock has moved far
    enough; tests push `co._test_clock["now"]` forward to emulate
    scheduler ticks.
    """
    holder = {}

    def _make(options=None):
        entry = MockConfigEntry(
            domain=DOMAIN,
            data={CONF_SITE_ID: "site123"},
            options=options or {},
        )
        co = AltaCoordinator(hass, entry, FakeClient())
        co._test_clock = {"now": 1000.0}
        co._clock = lambda: co._test_clock["now"]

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


# ----------------------------------------------------------------- defaults
def test_default_schedule_is_five_minutes_for_both(make_co):
    """Installs that never touch the option land on 5 min / 5 min."""
    co = make_co()
    assert co._poll_interval == UPDATE_INTERVAL == 300
    assert co._stats_interval == 300
    assert co.update_interval == timedelta(seconds=300)


def test_stats_interval_shortens_the_tick(make_co):
    """poll 300 / stats 60: the schedule ticks at 60s, the slow poll keeps
    its own 300s cadence on top of it."""
    stats_key = _stats_const()
    co = make_co(options={CONF_POLL_INTERVAL: 300, stats_key: 60})
    assert co.update_interval == timedelta(seconds=60)
    assert co._schedule_interval == 60


# -------------------------------------------------------------------- ticks
async def test_first_pass_fetches_poll_and_stats(make_co):
    co = make_co(options={_stats_const(): 60})
    data = await co._async_update_data()
    assert co.client.poll_calls == 1
    assert co.client.stats_calls == 1
    assert data["site_name"] == "Arcade"
    assert data["stats"] == co.client.stats_payload


async def test_between_polls_only_stats_fetch(make_co):
    """The brief: the slow four only fire on the 5 minute poll; the ticks
    in between refresh the live stats rows onto the carried payload."""
    co = make_co(options={CONF_POLL_INTERVAL: 300, _stats_const(): 60})
    clock = co._test_clock
    first = await co._async_update_data()  # t=1000: full pass
    stats_between = first["stats"]

    fresh = {
        "mid": {
            "id": DEVICE_ID,
            "historical": [{
                "vaps": [{"ssid": "guest", "stas": [{"id": "99:88:77:66:55:44", "ip": "192.168.1.9"}]}],
                "wired": [],
                "ports": {},
            }],
        }
    }

    # t=1030: nothing is due, the carried payload is untouched
    clock["now"] += 30
    data = await co._async_update_data()
    assert co.client.stats_calls == 1
    assert co.client.poll_calls == 1
    assert data["stats"] == stats_between

    co.client.stats_payload = fresh

    # t=1060: stats due (60s since the last one), the slow poll is not
    clock["now"] += 30
    data = await co._async_update_data()
    assert co.client.stats_calls == 2
    assert co.client.poll_calls == 1  # the four slow calls stayed put
    assert data["stats"] == fresh

    # and the fresh stats rows merged into the carried payload
    row = co._known_clients.get("998877665544")
    assert row is not None and row["ip"] == "192.168.1.9"

    # t=1300: 300s since the first slow poll - it fires again
    clock["now"] += 240
    data = await co._async_update_data()
    assert co.client.poll_calls == 2
    assert co.client.stats_calls == 3
    assert data["site_name"] == "Arcade"  # a fresh full payload


async def test_poll_runs_without_stats_until_stats_due(make_co):
    """Reverse corner (poll 60, stats 300): the slow poll keeps its own
    cadence and the stats rows survive untouched until their window is
    over - anything reading stats keeps working."""
    co = make_co(options={CONF_POLL_INTERVAL: 60, _stats_const(): 300})
    clock = co._test_clock
    first = await co._async_update_data()  # t=1000: full pass
    stats_between = first["stats"]

    clock["now"] += 60  # t=1060: slow poll due, stats not
    data = await co._async_update_data()
    assert co.client.poll_calls == 2
    assert co.client.stats_calls == 1
    assert data["stats"] == stats_between  # carried, still readable


async def test_carried_payload_keeps_devices_for_parsers(make_co):
    """A stats-only tick must still know the device list: the parsers need
    it for attribution ('Connected via' and friends)."""
    co = make_co(options={CONF_POLL_INTERVAL: 300, _stats_const(): 60})
    clock = co._test_clock
    await co._async_update_data()
    clock["now"] += 60
    data = await co._async_update_data()
    assert co.client.poll_calls == 1
    assert [d["id"] for d in data["devices"]] == [DEVICE_ID]
    stats_row = next(
        c for c in data["stats_clients"] if c["id"] == CLIENT_MAC.replace(":", "")
    )
    assert stats_row["_parent_device_id"] == DEVICE_ID.upper().replace(":", "")


async def test_firmware_rides_the_poll_not_the_stats_cadence(make_co):
    """The firmware lookup is slow-stuff CDN traffic: on a stats-only tick
    the last lookup is reused, not re-read."""
    co = make_co(options={CONF_POLL_INTERVAL: 300, _stats_const(): 60})
    clock = co._test_clock
    await co._async_update_data()  # t=1000: full pass

    calls = []

    async def _firmware() -> dict:
        calls.append("fw")
        return {"13": "1.2.3"}

    co._async_fetch_firmware = _firmware
    clock["now"] += 60  # stats-only tick
    data = await co._async_update_data()
    assert calls == []  # carried, not re-fetched
    assert data["firmware"] == {}
    clock["now"] += 240  # slow poll due
    data = await co._async_update_data()
    assert calls == ["fw"]
    assert data["firmware"] == {"13": "1.2.3"}


# ------------------------------------------------------------------- client
class _ApiRecorder:
    """Stands in for the client's _api: records every (method, path)."""

    def __init__(self):
        self.calls: list[tuple[str, str]] = []

    async def __call__(self, method, path, **kwargs):
        self.calls.append((method, path))
        return {}


async def test_cloud_poll_does_not_bundle_sites_stats():
    """The slow poll must not ask for sites/stats (cloud client)."""
    client = AltaCloudClient(None, "user@example.com", "pw")
    recorder = _ApiRecorder()
    client._api = recorder

    data = await client.async_fetch_site_data("site123")

    paths = [path for _, path in recorder.calls]
    assert paths == ["site/state?id=site123", "sites/list", "wifi/ssid/list", "filter"]
    assert "stats" not in data  # the poll payload carries no stats key


async def test_local_poll_does_not_bundle_sites_stats():
    """Same for the on-prem controller: stats is a separate request."""
    client = AltaLocalClient(None, "https://ctl.local", "admin", "pw")
    recorder = _ApiRecorder()
    client._api = recorder

    data = await client.async_fetch_site_data("site123")

    paths = [path for _, path in recorder.calls]
    assert paths == ["site/state?id=site123", "sites/list", "wifi/ssid/list", "filter"]
    assert "stats" not in data


# ---------------------------------------------------------------- rest
def test_stats_interval_reader_defaults_and_bounds():
    """Junk or out-of-range option values fall back to the default."""
    from custom_components.alta_control.const import (
        CONF_STATS_INTERVAL,
        DEFAULT_STATS_INTERVAL,
        STATS_INTERVAL_MIN,
        stats_interval_from_options,
    )

    assert stats_interval_from_options(None) == 300
    assert stats_interval_from_options({CONF_STATS_INTERVAL: 90}) == 90
    assert stats_interval_from_options({CONF_STATS_INTERVAL: STATS_INTERVAL_MIN}) == 60
    assert stats_interval_from_options({CONF_STATS_INTERVAL: 59}) == DEFAULT_STATS_INTERVAL
    assert stats_interval_from_options({CONF_STATS_INTERVAL: "nope"}) == DEFAULT_STATS_INTERVAL


def test_protocol_declares_the_stats_fetch():
    """The seam: both controller kinds surface async_fetch_site_stats."""
    assert hasattr(AltaClient, "async_fetch_site_data")
    assert hasattr(AltaClient, "async_fetch_site_stats")
