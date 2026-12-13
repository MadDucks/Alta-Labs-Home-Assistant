"""Browser-session sign-in: paste the dashboard's refreshToken, renew
through the same refresh grant, and never fall into the SRP path."""

from __future__ import annotations

import base64
import json

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.alta_control.client import (
    AltaAuthError,
    parse_pasted_refresh,
)
from custom_components.alta_control.const import (
    CONF_BROWSER_SESSION,
    CONF_BROWSER_TOKEN,
    CONF_MFA_REFRESH_TOKEN,
    DOMAIN,
)

# a plausible (dummy) Cognito refresh token: opaque, 1900+ chars, no dots
_DUMMY_REFRESH = "eyJhbGciOiJSUzI1NiJ9" + "A" * 1980
_JWT = (
    base64.urlsafe_b64encode(b'{"alg":"RS256"}').rstrip(b"=").decode()
    + "."
    + base64.urlsafe_b64encode(
        json.dumps({"email": "g@example.com", "cognito:username": "google-x"}).encode()
    ).rstrip(b"=").decode()
    + ".sig"
)


@pytest.mark.parametrize(
    "pasted",
    [
        '"' + _DUMMY_REFRESH + '"',
        _DUMMY_REFRESH,
        '  "' + _DUMMY_REFRESH + '"  ',
        json.dumps({"refreshToken": _DUMMY_REFRESH}),
    ],
)
def test_parse_accepts_the_refresh_token_shapes(pasted):
    assert parse_pasted_refresh(pasted) == _DUMMY_REFRESH


@pytest.mark.parametrize(
    "bad",
    [
        _JWT,  # an id token pasted by mistake
        json.dumps({"token": _JWT, "payload": {}, "expiration": 1}),  # idToken blob
        json.dumps({"other": 1}),
        "short",
        "",
    ],
)
def test_parse_rejects_wrong_shapes(bad):
    with pytest.raises(ValueError):
        parse_pasted_refresh(bad)


def test_parse_surfaces_json_junk():
    with pytest.raises(ValueError):
        parse_pasted_refresh("{not json")


async def test_renew_on_browser_session_raises_auth_no_srp(hass):
    from custom_components.alta_control.client import _CognitoAuth

    def renew_rejected(self):
        raise RuntimeError("InitiateAuth failed: NotAuthorizedException: invalid")

    auth = _CognitoAuth("g@example.com", "", "rt", browser_session=True)
    with pytest.MonkeyPatch.context() as m:
        m.setattr(_CognitoAuth, "_renew", renew_rejected)
        with pytest.raises(AltaAuthError):
            await auth.async_renew(hass)


async def test_renew_without_browser_flag_still_falls_back_to_srp(hass):
    from custom_components.alta_control.client import _CognitoAuth

    auth = _CognitoAuth("u@e.com", "pw", "rt")
    with pytest.MonkeyPatch.context() as m:
        m.setattr(_CognitoAuth, "_renew", lambda self: (_ for _ in ()).throw(
            RuntimeError("InitiateAuth failed: NotAuthorizedException: invalid")
        ))
        m.setattr(_CognitoAuth, "_get_token", lambda self: "idt")
        assert await auth.async_renew(hass) == "idt"


def _stub_cloud_client(claims, new_token):
    class _Client:
        def __init__(self):
            # the flow reads .claims and .new_refresh_token after the login
            self.closed = False
            self.claims = claims
            self.new_refresh_token = new_token

        async def async_login(self):
            return None

        async def async_list_sites(self):
            return [{"id": "s1", "name": "Home"}]

        async def async_close(self):
            self.closed = True

    return _Client()


async def test_cloud_paste_reaches_site_with_email_from_claims(hass, monkeypatch):
    from homeassistant.data_entry_flow import FlowResultType

    from custom_components.alta_control.config_flow import AltaControlConfigFlow

    flow = AltaControlConfigFlow()
    flow.hass = hass
    flow.context = {"source": "user"}
    flow.flow_id = "t"
    stub = _stub_cloud_client({"email": "g@example.com"}, "rt-new")
    monkeypatch.setattr(
        "custom_components.alta_control.client.build_cloud_client",
        lambda h_, **kw: stub,
    )

    await flow.async_step_user({"controller_type": "cloud"})
    result = await flow.async_step_cloud({"browser_token": '"' + _DUMMY_REFRESH + '"'})

    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "site"
    assert flow._email == "g@example.com"
    assert flow._mfa_refresh_token == "rt-new"
    assert flow._browser_session is True


async def test_cloud_paste_entry_data_marks_browser_session(hass, monkeypatch):
    from homeassistant.data_entry_flow import FlowResultType

    from custom_components.alta_control.config_flow import AltaControlConfigFlow

    flow = AltaControlConfigFlow()
    flow.hass = hass
    flow.context = {"source": "user"}
    flow.flow_id = "t"
    stub = _stub_cloud_client({"email": "g@example.com"}, "rt-2")
    monkeypatch.setattr(
        "custom_components.alta_control.client.build_cloud_client",
        lambda h_, **kw: stub,
    )
    await flow.async_step_user({"controller_type": "cloud"})
    await flow.async_step_cloud({"browser_token": _DUMMY_REFRESH})
    result = await flow.async_step_site({"site_id": "s1"})

    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert result["data"]["browser_session"] is True
    assert result["data"]["mfa_refresh_token"] == "rt-2"
    assert result["data"]["email"] == "g@example.com"
    assert result["data"]["password"] == ""


async def test_cloud_missing_both_paths_errors(hass):
    from custom_components.alta_control.config_flow import AltaControlConfigFlow

    flow = AltaControlConfigFlow()
    flow.hass = hass
    flow.context = {"source": "user"}
    flow.flow_id = "t"
    result = await flow.async_step_cloud({"email": "", "password": "", "browser_token": ""})
    assert result["errors"] == {"base": "missing_credentials"}


async def test_cloud_bad_paste_shows_invalid_session(hass):
    from custom_components.alta_control.config_flow import AltaControlConfigFlow

    flow = AltaControlConfigFlow()
    flow.hass = hass
    flow.context = {"source": "user"}
    flow.flow_id = "t"
    result = await flow.async_step_cloud({"browser_token": _JWT})
    assert result["errors"] == {"base": "invalid_session"}


async def test_reauth_for_browser_entries_asks_for_a_paste(hass, monkeypatch):
    from homeassistant.data_entry_flow import FlowResultType
    from homeassistant.helpers.storage import Store

    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            "controller_type": "cloud",
            "email": "g@example.com",
            "password": "",
            "browser_session": True,
        },
    )
    entry.add_to_hass(hass)

    from custom_components.alta_control.config_flow import AltaControlConfigFlow

    flow = AltaControlConfigFlow()
    flow.hass = hass
    flow.context = {"entry_id": entry.entry_id, "source": "reauth"}
    flow.flow_id = "t"
    await flow.async_step_reauth(entry.data)
    result = await flow.async_step_reauth_confirm(None)
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert {k.schema for k in result["data_schema"].schema} == {"browser_token"}

    stub = _stub_cloud_client({"email": "g@example.com"}, "rt-3")
    monkeypatch.setattr(
        "custom_components.alta_control.client.build_cloud_client",
        lambda h_, **kw: stub,
    )
    reloaded: list = []

    async def fake_reload(entry_id):
        reloaded.append(entry_id)

    monkeypatch.setattr(hass.config_entries, "async_reload", fake_reload)

    result = await flow.async_step_reauth_confirm({"browser_token": '"' + _DUMMY_REFRESH + '"'})
    assert result["type"] == FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"

    saved = await Store(hass, 1, DOMAIN).async_load()
    assert saved[entry.entry_id] == "rt-3"
    assert reloaded == [entry.entry_id]
