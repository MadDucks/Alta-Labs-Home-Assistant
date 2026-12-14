"""Tests for the three findings from the outside bug report (2026-12-14):
the event-loop-blocking paho calls, the swallowed MFA challenge, and the
reauth MFA login that had no email."""

from __future__ import annotations

import threading
from unittest.mock import MagicMock

import pytest

from custom_components.alta_control.client import (
    AltaConnectionError,
    AltaMFARequired,
    AltaCloudClient,
)
from homeassistant.const import CONF_EMAIL
from custom_components.alta_control.const import (
    CONF_MFA_REFRESH_TOKEN,
    DOMAIN,
)


def _rt():
    return "rt" + "A" * 40


async def test_srp_step_lets_the_mfa_challenge_fly(hass):
    """AltaMFARequired raised inside the SRP step must not be wrapped into a
    connection error - the config flow's code prompt depends on it."""
    client = AltaCloudClient(hass, "u@example.com", "pw")
    with pytest.MonkeyPatch.context() as m:
        def raise_mfa():
            raise AltaMFARequired("mfa required", "SOFTWARE_TOKEN_MFA", {"Session": "s"})
        m.setattr(client.auth, "_get_token", raise_mfa)
        with pytest.raises(AltaMFARequired):
            await client.auth.async_get_token(hass)


async def test_stop_and_renew_run_paho_blocking_calls_off_the_loop(hass):
    """loop_stop/disconnect/reconnect must run on the executor thread."""
    from custom_components.alta_control.client import AltaMQTTClient

    mqtt = AltaMQTTClient("site", "tok", lambda *_: None, host="127.0.0.1", port=1)
    mqtt._hass = hass  # as if async_start had run: the executor path is the one on duty
    fake = MagicMock()
    threads = []

    def record(key, fn=None):
        def inner(*a, **kw):
            threads.append((key, threading.current_thread() is threading.main_thread()))
            return fn(*a, **kw) if fn else None
        return inner

    fake.loop_stop = record("loop_stop", fake.loop_stop)
    fake.disconnect = record("disconnect", fake.disconnect)
    fake.reconnect = record("reconnect", fake.reconnect)

    with pytest.MonkeyPatch.context() as m:
        m.setattr(mqtt, "_client", fake, raising=False)
        await mqtt.async_stop()
        assert any(k == "loop_stop" for k, _ in threads)
        assert any(k == "disconnect" for k, _ in threads)

    renewer = AltaMQTTClient("site", "tok", lambda *_: None, host="127.0.0.1", port=1)
    renewer._hass = hass
    renewer._client = fake
    await renewer.async_update_token("new-token")
    assert any(k == "reconnect" for k, _ in threads)

    keys = {k for k, _ in threads}
    assert {"loop_stop", "disconnect", "reconnect"} <= keys
    # none of the paho calls touched the event loop's own thread
    assert all(not on_loop for _k, on_loop in threads), threads


async def test_reauth_mfa_login_borrows_the_entry_email(hass, monkeypatch):
    """The reauth flow never assigns self._email; the MFA answer must take
    the account from the entry instead of None."""
    from pytest_homeassistant_custom_component.common import MockConfigEntry
    from homeassistant.data_entry_flow import FlowResultType

    entry = MockConfigEntry(domain=DOMAIN, data={
        "controller_type": "cloud",
        "email": "chris@example.com",
        "password": "old-pw",
        CONF_MFA_REFRESH_TOKEN: _rt(),
    })
    entry.add_to_hass(hass)

    from custom_components.alta_control.config_flow import AltaMFARequired
    import custom_components.alta_control.config_flow as cf
    from custom_components.alta_control.client import AltaMFARequired as _AE

    flow = cf.AltaControlConfigFlow()
    flow.hass = hass
    flow.context = {"entry_id": entry.entry_id, "source": "reauth"}
    flow.flow_id = "t"
    await flow.async_step_reauth(entry.data)

    async def fake_reauth_login(is_local, user_input):
        raise _AE("mfa required", "SOFTWARE_TOKEN_MFA", {"Session": "s"})
    monkeypatch.setattr(flow, "_async_reauth_login", fake_reauth_login)

    result = await flow.async_step_reauth_confirm({"password": "old-pw"})
    assert result["type"] == FlowResultType.FORM
    assert result["step_id"] == "mfa"

    seen = {}
    def fake_build(h_, **kw):
        seen.update(kw)

        class _C:
            new_refresh_token = "rt2"
            claims = {}
            async def async_login_with_mfa(self, *a, **k):
                return None
            async def async_close(self):
                pass
        return _C()
    monkeypatch.setattr("custom_components.alta_control.client.build_cloud_client", fake_build)

    result = await flow.async_step_mfa({"mfa_code": "123456"})
    assert seen.get("email") == "chris@example.com", seen
