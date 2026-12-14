"""SRP-time MFA challenge must reach the config flow.

Cognito pauses a password login at SOFTWARE_TOKEN_MFA / SMS_MFA; pycognito
raises its challenge exception, _get_token turns that into AltaMFARequired,
and the flow's async_step_cloud only asks for a code when it sees exactly
that type. These tests drive the real client stack (AltaCloudClient ->
_CognitoAuth -> pycognito) with only the network call stubbed, so a
re-wrap anywhere in between shows up as the wrong exception type.
"""

from __future__ import annotations

import pytest
from pycognito.aws_srp import AWSSRP
from pycognito.exceptions import (
    SMSMFAChallengeException,
    SoftwareTokenMFAChallengeException,
)

from custom_components.alta_control.client import (
    AltaAuthError,
    AltaCloudClient,
    AltaConnectionError,
    AltaMFARequired,
)


class _Hass:
    """Just enough hass for the auth layer: run executor jobs inline."""

    async def async_add_executor_job(self, func, *args):
        return func(*args)


def _cognito_answers(monkeypatch, outcome):
    """Make AWSSRP.authenticate_user raise (or return) a scripted outcome."""

    def _authenticate_user(self, *args, **kwargs):
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    monkeypatch.setattr(AWSSRP, "__init__", lambda self, **kw: None)
    monkeypatch.setattr(AWSSRP, "authenticate_user", _authenticate_user)


@pytest.mark.parametrize(
    ("exc_type", "challenge"),
    [
        (SoftwareTokenMFAChallengeException, "SOFTWARE_TOKEN_MFA"),
        (SMSMFAChallengeException, "SMS_MFA"),
    ],
)
async def test_cloud_login_surfaces_mfa_challenge(monkeypatch, exc_type, challenge):
    """No stored refresh token -> SRP -> Cognito asks for a second factor:
    async_login must raise AltaMFARequired carrying the session, not a
    connection error (which the flow shows as 'could not reach')."""
    _cognito_answers(
        monkeypatch,
        exc_type("mfa", {"ChallengeName": challenge, "Session": "sess-1"}),
    )
    client = AltaCloudClient(_Hass(), "mfa@example.com", "pw")

    with pytest.raises(AltaMFARequired) as info:
        await client.async_login()

    assert info.value.challenge_name == challenge
    assert info.value.mfa_tokens == {"Session": "sess-1"}


async def test_cloud_login_missing_id_token_is_auth_error(monkeypatch):
    """A Cognito reply without an id token is a credentials problem, so it
    stays an AltaAuthError instead of turning into a connection error."""
    _cognito_answers(monkeypatch, {"AuthenticationResult": {}})
    client = AltaCloudClient(_Hass(), "user@example.com", "pw")

    with pytest.raises(AltaAuthError) as info:
        await client.async_login()

    assert not isinstance(info.value, AltaConnectionError)
