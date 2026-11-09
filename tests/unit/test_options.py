"""Tests for the per-entry options plumbing.

Kept to schema + pure helpers, instantiated directly, so no flow
harness is needed: the options form's schema, the options readers the
coordinator re-validates with, and the LED-select toggle helper.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
import voluptuous as vol
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

import custom_components.alta_control as alta_control
from custom_components.alta_control.config_flow import _options_schema, AltaControlOptionsFlowHandler
from custom_components.alta_control.const import (
    CONF_CLIENT_RETENTION_DAYS,
    CONF_LED_SELECTS,
    CONF_POLL_INTERVAL,
    CONF_SITE_ID,
    CONF_STATS_INTERVAL,
    DEFAULT_CLIENT_RETENTION_DAYS,
    DEFAULT_LED_SELECTS,
    DEFAULT_POLL_INTERVAL,
    DEFAULT_STATS_INTERVAL,
    DOMAIN,
    POLL_INTERVAL_MAX,
    POLL_INTERVAL_MIN,
    STATS_INTERVAL_MIN,
    UPDATE_INTERVAL,
    client_retention_from_options,
    led_selects_enabled,
    poll_interval_from_options,
    stats_interval_from_options,
)

DEFAULTS = {
    CONF_POLL_INTERVAL: UPDATE_INTERVAL,
    CONF_STATS_INTERVAL: DEFAULT_STATS_INTERVAL,
    CONF_CLIENT_RETENTION_DAYS: DEFAULT_CLIENT_RETENTION_DAYS,
    CONF_LED_SELECTS: DEFAULT_LED_SELECTS,
}


# ------------------------------------------------------------------ defaults
def test_poll_defaults_are_five_minutes():
    """The brief: the default poll interval is 300s, and the stats poll
    defaults to the same but can go down to 60."""
    assert UPDATE_INTERVAL == 300
    assert DEFAULT_POLL_INTERVAL == UPDATE_INTERVAL
    assert DEFAULT_STATS_INTERVAL == UPDATE_INTERVAL
    assert STATS_INTERVAL_MIN == 60


# ------------------------------------------------------------------ schema
def test_options_defaults_prefilled():
    """An empty options blob prefills the form with the defaults."""
    assert DEFAULT_POLL_INTERVAL == UPDATE_INTERVAL
    filled = _options_schema()({})
    assert filled == DEFAULTS


def test_options_prefill_from_previous_options():
    stored = {
        CONF_CLIENT_RETENTION_DAYS: 30,
        CONF_LED_SELECTS: False,
        CONF_POLL_INTERVAL: 120,
        CONF_STATS_INTERVAL: 90,
    }
    filled = _options_schema()(dict(stored))
    assert filled == stored


def test_options_poll_interval_in_range_and_coerced():
    schema = _options_schema()
    assert schema({CONF_POLL_INTERVAL: "45"})[CONF_POLL_INTERVAL] == 45
    assert schema({CONF_POLL_INTERVAL: POLL_INTERVAL_MIN})[CONF_POLL_INTERVAL] == POLL_INTERVAL_MIN
    assert schema({CONF_POLL_INTERVAL: POLL_INTERVAL_MAX})[CONF_POLL_INTERVAL] == POLL_INTERVAL_MAX


def test_options_poll_interval_out_of_range_or_junk_rejected():
    schema = _options_schema()
    for bad in (POLL_INTERVAL_MIN - 1, POLL_INTERVAL_MAX + 1, 0, "junk"):
        with pytest.raises(vol.Invalid):
            schema({CONF_POLL_INTERVAL: bad})


def test_options_retention_requires_non_negative():
    schema = _options_schema()
    assert schema({CONF_CLIENT_RETENTION_DAYS: 14})[CONF_CLIENT_RETENTION_DAYS] == 14
    assert schema({CONF_CLIENT_RETENTION_DAYS: 0})[CONF_CLIENT_RETENTION_DAYS] == 0
    with pytest.raises(vol.Invalid):
        schema({CONF_CLIENT_RETENTION_DAYS: -1})


# ------------------------------------------------- options reader helpers
def test_poll_interval_reader_falls_back_on_junk_or_out_of_range():
    assert poll_interval_from_options(None) == UPDATE_INTERVAL
    assert poll_interval_from_options({}) == UPDATE_INTERVAL
    assert poll_interval_from_options({CONF_POLL_INTERVAL: 120}) == 120
    assert poll_interval_from_options({CONF_POLL_INTERVAL: "junk"}) == UPDATE_INTERVAL
    assert poll_interval_from_options({CONF_POLL_INTERVAL: 5}) == UPDATE_INTERVAL
    assert poll_interval_from_options({CONF_POLL_INTERVAL: 601}) == UPDATE_INTERVAL


def test_stats_interval_reader_falls_back_on_junk_or_out_of_range():
    """Same shape as the poll reader, with the 60s floor."""
    assert stats_interval_from_options(None) == UPDATE_INTERVAL
    assert stats_interval_from_options({}) == UPDATE_INTERVAL
    assert stats_interval_from_options({CONF_STATS_INTERVAL: 90}) == 90
    assert stats_interval_from_options({CONF_STATS_INTERVAL: "90"}) == 90
    assert stats_interval_from_options({CONF_STATS_INTERVAL: 60}) == 60
    assert stats_interval_from_options({CONF_STATS_INTERVAL: 59}) == UPDATE_INTERVAL  # below the floor
    assert stats_interval_from_options({CONF_STATS_INTERVAL: 601}) == UPDATE_INTERVAL
    assert stats_interval_from_options({CONF_STATS_INTERVAL: "junk"}) == UPDATE_INTERVAL


def test_options_schema_bounds_the_stats_interval():
    """The form admits the stats poll down to 60s but no lower."""
    schema = _options_schema()
    filled = schema({CONF_POLL_INTERVAL: 300, CONF_STATS_INTERVAL: 120})
    assert filled[CONF_STATS_INTERVAL] == 120
    assert schema({CONF_STATS_INTERVAL: STATS_INTERVAL_MIN})[CONF_STATS_INTERVAL] == STATS_INTERVAL_MIN
    for bad in (STATS_INTERVAL_MIN - 1, POLL_INTERVAL_MAX + 1, 0, "junk"):
        with pytest.raises(vol.Invalid):
            schema({CONF_STATS_INTERVAL: bad})


def test_retention_reader_falls_back_on_junk_or_negative():
    assert client_retention_from_options(None) == 0
    assert client_retention_from_options({}) == 0
    assert client_retention_from_options({CONF_CLIENT_RETENTION_DAYS: 14}) == 14
    assert client_retention_from_options({CONF_CLIENT_RETENTION_DAYS: "3"}) == 3
    assert client_retention_from_options({CONF_CLIENT_RETENTION_DAYS: -5}) == 0
    assert client_retention_from_options({CONF_CLIENT_RETENTION_DAYS: "junk"}) == 0


# ------------------------------------------------------------ led toggles
def test_led_selects_enabled_defaults_on():
    assert led_selects_enabled(SimpleNamespace(options={})) is True


def test_led_selects_enabled_follows_option():
    assert led_selects_enabled(SimpleNamespace(options={CONF_LED_SELECTS: False})) is False
    assert led_selects_enabled(SimpleNamespace(options={CONF_LED_SELECTS: True})) is True
    # a None options blob (shouldn't happen) still reads as the default
    assert led_selects_enabled(SimpleNamespace(options=None)) is True


# ---------------------------------------------------------------- handler
async def test_options_handler_prefills_and_merges():
    """The init step: the shown form prefills from stored options, and a
    save merges over them so keys the form doesn't own (known_clients)
    survive the flow manager's wholesale options replace."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={"site_id": "site123"},
        options={
            "known_clients": {"aabbccddeeff01": {"name": "keep me"}},
            CONF_CLIENT_RETENTION_DAYS: 3,
        },
    )
    flow = AltaControlOptionsFlowHandler(entry)

    shown = await flow.async_step_init()
    assert shown["type"] == FlowResultType.FORM
    assert shown["step_id"] == "init"
    prefilled = shown["data_schema"]({})
    assert prefilled[CONF_POLL_INTERVAL] == UPDATE_INTERVAL
    assert prefilled[CONF_STATS_INTERVAL] == UPDATE_INTERVAL
    assert prefilled[CONF_CLIENT_RETENTION_DAYS] == 3
    assert prefilled[CONF_LED_SELECTS] is True

    saved = await flow.async_step_init(
        {CONF_POLL_INTERVAL: 120, CONF_CLIENT_RETENTION_DAYS: 30, CONF_LED_SELECTS: False}
    )
    assert saved["type"] == FlowResultType.CREATE_ENTRY
    assert saved["data"][CONF_POLL_INTERVAL] == 120
    assert saved["data"][CONF_POLL_INTERVAL] != UPDATE_INTERVAL
    # untouched option keys ride along on the save
    assert saved["data"]["known_clients"] == {"aabbccddeeff01": {"name": "keep me"}}


# ---------------------------------------------------------- update listener
class _CoHolder:
    """Enough of a coordinator for the update listener's comparison."""

    def __init__(self, poll=UPDATE_INTERVAL, stats=UPDATE_INTERVAL, retention=0, led=True):
        self._poll_interval = poll
        self._stats_interval = stats
        self._retention_days = retention
        self._applied_options = {
            CONF_POLL_INTERVAL: poll,
            CONF_STATS_INTERVAL: stats,
            CONF_CLIENT_RETENTION_DAYS: retention,
            CONF_LED_SELECTS: led,
        }


async def test_update_listener_ignores_known_clients_only_saves(hass, monkeypatch):
    """The debounced known_clients persist rides the same async_update_entry
    path as a real options save; only the latter may reload the entry."""
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_SITE_ID: "site123"}, options={})
    entry.add_to_hass(hass)
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = alta_control.AltaData(_CoHolder(), None)

    reloaded = []

    async def _record(_entry_id):
        reloaded.append(_entry_id)

    monkeypatch.setattr(hass.config_entries, "async_reload", _record)

    # a known_clients-only save (what the debounced persist does): no reload
    hass.config_entries.async_update_entry(
        entry, options={"known_clients": {"aabbccddeeff01": {"name": "x"}}}
    )
    await alta_control._update_listener(hass, entry)
    assert reloaded == []

    # a tuned option moved: reload
    hass.config_entries.async_update_entry(
        entry, options={CONF_POLL_INTERVAL: 120, "known_clients": {"aabbccddeeff01": {"name": "x"}}}
    )
    await alta_control._update_listener(hass, entry)
    await hass.async_block_till_done()
    assert reloaded == [entry.entry_id]


async def test_update_listener_reloads_on_stats_interval_change(hass, monkeypatch):
    """The stats cadence is a tuned option of its own: shortening it alone
    reloads the entry (poll interval untouched)."""
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_SITE_ID: "site123"}, options={})
    entry.add_to_hass(hass)
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = alta_control.AltaData(_CoHolder(), None)

    reloaded = []

    async def _record(_entry_id):
        reloaded.append(_entry_id)

    monkeypatch.setattr(hass.config_entries, "async_reload", _record)

    hass.config_entries.async_update_entry(
        entry, options={CONF_STATS_INTERVAL: 60, "known_clients": {"aabbccddeeff01": {"name": "x"}}}
    )
    await alta_control._update_listener(hass, entry)
    await hass.async_block_till_done()
    assert reloaded == [entry.entry_id]
