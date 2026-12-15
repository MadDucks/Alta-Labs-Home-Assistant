"""Marketplace review feedback (2026-12-15): the un-awaited token-store
load wiping other entries, plain-text password fields, and the missing
translations/en.json."""

from __future__ import annotations

import json

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from homeassistant.helpers.selector import TextSelector, TextSelectorType

from custom_components.alta_control.const import DOMAIN


def _dummy_refresh():
    return "eyJrefresh" + "A" * 160


def _stub_client(captured):
    class _C:
        new_refresh_token = "rt-stored-new"
        claims = {"email": "g@example.com"}

        async def async_login(self):
            captured.append("login")
            return None

        async def async_close(self):
            return None

    return _C()


async def test_reauth_paste_keeps_other_entries_tokens(hass, monkeypatch):
    """The .storage token write must UPDATE one key, not replace the map."""
    entry = MockConfigEntry(domain=DOMAIN, data={
        "controller_type": "cloud",
        "email": "g@example.com",
        "password": "",
        "browser_session": True,
    })
    entry.add_to_hass(hass)

    from homeassistant.helpers.storage import Store

    seeded = {entry.entry_id: "old-token", "other-entry-id": "other-token"}
    await Store(hass, 1, DOMAIN).async_save(seeded)

    from custom_components.alta_control import config_flow as cf

    flow = cf.AltaControlConfigFlow()
    flow.hass = hass
    flow.context = {"entry_id": entry.entry_id, "source": "reauth"}
    flow.flow_id = "t"
    await flow.async_step_reauth(entry.data)

    captured = []
    monkeypatch.setattr(
        "custom_components.alta_control.client.build_cloud_client",
        lambda h, **kw: _stub_client(captured),
    )

    async def fake_reload(entry_id):
        return None

    monkeypatch.setattr(hass.config_entries, "async_reload", fake_reload)

    result = await flow.async_step_reauth_confirm({"browser_token": '"' + _dummy_refresh() + '"'})
    assert result["type"] == "abort"
    assert result["reason"] == "reauth_successful"

    saved = await Store(hass, 1, DOMAIN).async_load()
    assert saved[entry.entry_id] == "rt-stored-new"
    assert saved["other-entry-id"] == "other-token"  # survives the write


def test_secret_fields_are_password_masked():
    """Password and session-token fields must render masked."""
    from custom_components.alta_control.config_flow import (
        _cloud_schema,
        _local_schema,
        _reauth_schema,
    )

    def masked(schema, key):
        # new HA puts the selector object on the schema directly; older
        # release lines wrap it as field.selector - handle both shapes
        field = schema.schema.get(key)
        selector = field if isinstance(field, TextSelector) else getattr(field, "selector", None)
        if not isinstance(selector, TextSelector):
            return False
        cfg = getattr(selector, "config", None) or {}
        return cfg.get("type") == TextSelectorType.PASSWORD

    cloud = _cloud_schema()
    assert masked(cloud, "password")
    assert masked(cloud, "browser_token")
    assert not masked(cloud, "email")

    local = _local_schema()
    assert masked(local, "password")

    paste_reauth = _reauth_schema({"browser_session": True, "controller_type": "cloud"})
    assert masked(paste_reauth, "browser_token")

    pw_reauth = _reauth_schema({"controller_type": "cloud"})
    assert masked(pw_reauth, "password")


def test_translations_en_matches_strings():
    """Custom integrations load translations/, so en.json must carry every
    strings.json key (the mfa step, the token labels, the paste hints)."""
    base = "custom_components/alta_control/"
    strings = json.load(open(base + "strings.json"))
    en = json.load(open(base + "translations/en.json"))
    assert en == strings
    flat = json.dumps(en)
    assert "browser_token" in flat
    assert "missing_credentials" in flat
    assert "invalid_session" in flat
    assert "copy" in flat  # the paste instruction sentence
