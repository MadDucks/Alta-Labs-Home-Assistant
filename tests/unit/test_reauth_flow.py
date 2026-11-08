"""Reauth flow: cheap shape checks over a directly-constructed flow
instance, no heavyweight flow harness.
"""

from __future__ import annotations

from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.alta_control.client import AltaAuthError
from custom_components.alta_control.const import DOMAIN
def test_reauth_schema_shape():
    """Cloud reauth asks only for the password; local also keeps username."""
    from custom_components.alta_control.config_flow import _reauth_schema

    cloud = _reauth_schema({"controller_type": "cloud", "email": "a@b.c"})
    assert {k.schema for k in cloud.schema} == {"password"}

    local = _reauth_schema(
        {"controller_type": "local", "local_base_url": "https://ctl.local", "username": "admin"}
    )
    assert {k.schema for k in local.schema} == {"username", "password"}
    # the saved username pre-fills the field instead of dead-ending the form
    # (voluptuous stores non-callable defaults behind a factory)
    user_marker = next(k for k in local.schema if k.schema == "username")
    assert user_marker.default() == "admin"


class _StubClient:
    def __init__(self, err=None):
        self.logins = 0
        self.closed = False
        self._err = err

    async def async_login(self):
        self.logins += 1
        if self._err is not None:
            raise self._err

    async def async_close(self):
        self.closed = True


def _reauth_flow(hass, entry):
    """Flow instance wired like the reauth source starts it."""
    from homeassistant.config_entries import SOURCE_REAUTH

    from custom_components.alta_control.config_flow import AltaControlConfigFlow

    flow = AltaControlConfigFlow()
    flow.hass = hass
    flow.context = {"entry_id": entry.entry_id, "source": SOURCE_REAUTH}
    return flow


_CLOUD_DATA = {"controller_type": "cloud", "email": "user@example.com", "password": "stale"}


def _make_entry(hass, data, options=None):
    entry = MockConfigEntry(domain=DOMAIN, data=data, options=options or {})
    entry.add_to_hass(hass)
    return entry


async def test_reauth_step_captures_entry_and_shows_form(hass):
    from homeassistant.data_entry_flow import FlowResultType

    entry = _make_entry(
        hass,
        _CLOUD_DATA,
        options={"known_clients": {"AABBCCDDEEFF": {"name": "Old Phone"}}},
    )
    flow = _reauth_flow(hass, entry)

    result = await flow.async_step_reauth(entry.data)

    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert flow._reauth_entry is entry
    assert {k.schema for k in result["data_schema"].schema} == {"password"}
    # HA injects the entry title as the "name" placeholder on reauth forms
    assert result["description_placeholders"]["account"] == "user@example.com"
    assert result["description_placeholders"]["name"] == entry.title


async def test_reauth_aborts_when_entry_is_gone(hass):
    from homeassistant.data_entry_flow import FlowResultType

    flow = _reauth_flow(hass, _make_entry(hass, _CLOUD_DATA))
    flow.context = {"entry_id": "deleted-while-flow-started"}

    result = await flow.async_step_reauth({})

    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "unknown"


async def test_reauth_confirm_success_updates_data_only(hass, monkeypatch):
    from homeassistant.data_entry_flow import FlowResultType

    entry = _make_entry(hass, _CLOUD_DATA, options={"known_clients": {"1": {"n": 2}}})
    flow = _reauth_flow(hass, entry)
    await flow.async_step_reauth(entry.data)

    stub = _StubClient()
    built = {}

    def _build(hass_, **kwargs):
        built.update(kwargs)
        return stub

    monkeypatch.setattr("custom_components.alta_control.client.build_cloud_client", _build)
    reloaded = []

    async def fake_reload(entry_id):
        reloaded.append(entry_id)

    monkeypatch.setattr(hass.config_entries, "async_reload", fake_reload)

    result = await flow.async_step_reauth_confirm({"password": "fresh"})

    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert stub.logins == 1 and stub.closed
    assert built == {"email": "user@example.com", "password": "fresh"}
    # data updated in place; the persisted known_clients options are untouched
    assert entry.options["known_clients"] == {"1": {"n": 2}}
    assert entry.data["password"] == "fresh"
    assert entry.data["email"] == "user@example.com"
    assert reloaded == [entry.entry_id]


async def test_reauth_confirm_invalid_auth_reshows_form(hass, monkeypatch):
    from homeassistant.data_entry_flow import FlowResultType

    entry = _make_entry(hass, _CLOUD_DATA)
    flow = _reauth_flow(hass, entry)
    await flow.async_step_reauth(entry.data)

    stub = _StubClient(err=AltaAuthError("bad password"))
    monkeypatch.setattr(
        "custom_components.alta_control.client.build_cloud_client", lambda hass_, **kwargs: stub
    )
    reloaded = []

    async def fake_reload(entry_id):
        reloaded.append(entry_id)

    monkeypatch.setattr(hass.config_entries, "async_reload", fake_reload)

    result = await flow.async_step_reauth_confirm({"password": "wrong"})

    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {"base": "invalid_auth"}
    # nothing was written, nothing got reloaded
    assert reloaded == [] and stub.closed
    assert entry.data["password"] == "stale"


async def test_reauth_confirm_local_updates_username_and_password(hass, monkeypatch):
    from homeassistant.data_entry_flow import FlowResultType

    local_data = {
        "controller_type": "local",
        "local_base_url": "https://ctl.local",
        "username": "admin",
        "password": "stale",
    }
    entry = _make_entry(hass, local_data)
    flow = _reauth_flow(hass, entry)
    await flow.async_step_reauth(local_data)

    stub = _StubClient()
    built = {}

    def _build(hass_, **kwargs):
        built.update(kwargs)
        return stub

    monkeypatch.setattr("custom_components.alta_control.client.build_local_client", _build)
    reloaded = []

    async def fake_reload(entry_id):
        reloaded.append(entry_id)

    monkeypatch.setattr(hass.config_entries, "async_reload", fake_reload)

    result = await flow.async_step_reauth_confirm({"username": "root", "password": "fresh"})

    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert built == {"base_url": "https://ctl.local", "username": "root", "password": "fresh"}
    assert entry.data["username"] == "root" and entry.data["password"] == "fresh"
