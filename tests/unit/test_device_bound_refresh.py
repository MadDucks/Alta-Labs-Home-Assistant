"""Device-bound refresh tokens.

Alta's user pool tracks devices: an MFA login answers with
NewDeviceMetadata, and the refresh token it mints is only honoured once that
device is confirmed (ConfirmDevice) and its key rides along as DEVICE_KEY on
every refresh. Without both, Cognito answers "Invalid Refresh Token" and an
MFA account falls back to SRP, which stops at the code prompt again.
"""

from __future__ import annotations

from custom_components.alta_control import client as client_mod
from custom_components.alta_control.client import _CognitoAuth

_DEVICE = {"DeviceKey": "us-east-1_dev-123", "DeviceGroupKey": "-grp456"}


class _Idp:
    """Scripted cognito-idp: records each call, answers by target."""

    def __init__(self, answers):
        self.answers = answers
        self.calls: list[tuple[str, dict]] = []

    def __call__(self, target, body):
        self.calls.append((target, body))
        answer = self.answers[target]
        if isinstance(answer, BaseException):
            raise answer
        return answer

    def bodies(self, target):
        return [b for t, b in self.calls if t == target]


def _mfa_answer(device=_DEVICE):
    result = {"IdToken": "id.a.b", "AccessToken": "acc-1", "RefreshToken": "rt-1"}
    if device:
        result["NewDeviceMetadata"] = device
    return {"AuthenticationResult": result}


def _armed_auth():
    auth = _CognitoAuth("mfa@example.com", "pw")
    auth.arm_mfa({"Session": "sess-1"}, "SOFTWARE_TOKEN_MFA")
    auth.mfa_code = "123456"
    return auth


def test_mfa_login_confirms_the_new_device(monkeypatch):
    idp = _Idp({"RespondToAuthChallenge": _mfa_answer(), "ConfirmDevice": {"UserConfirmationNecessary": False}})
    monkeypatch.setattr(client_mod, "_cognito_idp_call", idp)

    _armed_auth()._complete_mfa()

    (confirm,) = idp.bodies("ConfirmDevice")
    assert confirm["AccessToken"] == "acc-1"
    assert confirm["DeviceKey"] == "us-east-1_dev-123"
    assert set(confirm["DeviceSecretVerifierConfig"]) == {"PasswordVerifier", "Salt"}


def test_persisted_token_carries_the_device_key_into_refresh(monkeypatch):
    """What setup reloads from storage must refresh with the device key."""
    idp = _Idp({
        "RespondToAuthChallenge": _mfa_answer(),
        "ConfirmDevice": {"UserConfirmationNecessary": False},
        "InitiateAuth": {"AuthenticationResult": {"IdToken": "id.c.d", "AccessToken": "acc-2"}},
    })
    monkeypatch.setattr(client_mod, "_cognito_idp_call", idp)
    first = _armed_auth()
    first._complete_mfa()

    later = _CognitoAuth("mfa@example.com", "pw")
    later.set_refresh_token(first.new_refresh_token)
    later._renew()

    (refresh,) = idp.bodies("InitiateAuth")
    assert refresh["AuthParameters"] == {"REFRESH_TOKEN": "rt-1", "DEVICE_KEY": "us-east-1_dev-123"}


def test_device_key_survives_a_rotated_refresh_token(monkeypatch):
    idp = _Idp({"InitiateAuth": {"AuthenticationResult": {"IdToken": "id.e.f", "RefreshToken": "rt-2"}}})
    monkeypatch.setattr(client_mod, "_cognito_idp_call", idp)
    auth = _CognitoAuth("mfa@example.com", "pw")
    seeded = _CognitoAuth("x", "y")
    seeded._refresh_token, seeded.device_key = "rt-1", "us-east-1_dev-123"
    auth.set_refresh_token(seeded._persistable_refresh_token())

    auth._renew()
    auth._renew()

    second = idp.bodies("InitiateAuth")[1]
    assert second["AuthParameters"] == {"REFRESH_TOKEN": "rt-2", "DEVICE_KEY": "us-east-1_dev-123"}


def test_no_device_metadata_keeps_the_plain_token(monkeypatch):
    """Pools or logins without device tracking: nothing changes - the stored
    value is the bare refresh token and refresh sends no DEVICE_KEY."""
    idp = _Idp({
        "RespondToAuthChallenge": _mfa_answer(device=None),
        "InitiateAuth": {"AuthenticationResult": {"IdToken": "id.c.d"}},
    })
    monkeypatch.setattr(client_mod, "_cognito_idp_call", idp)
    auth = _armed_auth()
    auth._complete_mfa()

    assert auth.new_refresh_token == "rt-1"
    assert idp.bodies("ConfirmDevice") == []
    auth._renew()
    assert idp.bodies("InitiateAuth")[0]["AuthParameters"] == {"REFRESH_TOKEN": "rt-1"}


def test_pasted_browser_token_is_used_as_is(monkeypatch):
    idp = _Idp({"InitiateAuth": {"AuthenticationResult": {"IdToken": "id.c.d"}}})
    monkeypatch.setattr(client_mod, "_cognito_idp_call", idp)
    auth = _CognitoAuth("", "", browser_session=True)
    auth.set_refresh_token("eyJjdHkiOiJKV1QiLCJlbmMiOiJBMjU2R0NNIn0.abc.def")

    auth._renew()

    assert idp.bodies("InitiateAuth")[0]["AuthParameters"] == {
        "REFRESH_TOKEN": "eyJjdHkiOiJKV1QiLCJlbmMiOiJBMjU2R0NNIn0.abc.def"
    }


def test_confirm_device_failure_does_not_fail_the_login(monkeypatch):
    """A refused ConfirmDevice costs the refresh path, not the login."""
    idp = _Idp({
        "RespondToAuthChallenge": _mfa_answer(),
        "ConfirmDevice": RuntimeError("ConfirmDevice failed: {}"),
    })
    monkeypatch.setattr(client_mod, "_cognito_idp_call", idp)
    auth = _armed_auth()

    assert auth._complete_mfa() == "id.a.b"
    assert auth.new_refresh_token == "rt-1"
