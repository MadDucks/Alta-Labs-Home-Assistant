"""AltaLocalClient: the stale-token 401 path.

The controller answers 401 to an once-valid session token; _api drops the
token, re-logs in, and retries exactly once. 400/403 and the login request
itself never retry — the wire-layer test pins that classification.
"""

from __future__ import annotations

import pytest
from custom_components.alta_control.client import (
    AltaAuthError,
    AltaLocalClient,
    AltaTokenRejected,
)

class _RawStub:
    """Scripted _raw_api replacement with call/token bookkeeping."""

    def __init__(self, outcomes):
        self._outcomes = list(outcomes)
        self.calls: list[tuple[str, str, str | None]] = []

    async def __call__(self, method, path, **kwargs):
        headers = kwargs.get("headers") or {}
        self.calls.append((method, path, headers.get("Token")))
        if self._outcomes:
            outcome = self._outcomes.pop(0)
        else:
            outcome = {"ok": True}
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def _tracked_local_client(token, raw, logins):
    """AltaLocalClient with stubbed _raw_api/async_login, no network."""
    client = AltaLocalClient(None, "https://ctl.local", "admin", "pw")

    async def _login():
        logins["n"] += 1
        client._token = f"token-{logins['n']}"

    client._token = token
    client._raw_api = raw
    client.async_login = _login
    return client


async def test_local_api_retries_once_on_rejected_token():
    """401 mid-run -> drop the token, re-login, retry; call succeeds."""
    logins = {"n": 0}
    raw = _RawStub([AltaTokenRejected("401 while token was valid"), {"ok": True}])
    client = _tracked_local_client("tok-old", raw, logins)

    body = await client._api("GET", "site/state?id=s1")

    assert body == {"ok": True}
    assert logins["n"] == 1  # exactly one re-login
    assert [t for _, _, t in raw.calls] == ["tok-old", "token-1"]


async def test_local_api_propagates_after_one_retry():
    logins = {"n": 0}
    raw = _RawStub([AltaTokenRejected("401"), AltaTokenRejected("401 again")])
    client = _tracked_local_client("tok-old", raw, logins)

    with pytest.raises(AltaTokenRejected):
        await client._api("GET", "site/state?id=s1")

    assert logins["n"] == 1
    assert len(raw.calls) == 2  # retried exactly once, no loop


async def test_local_api_never_retries_403_permissions():
    logins = {"n": 0}
    raw = _RawStub([AltaAuthError("local controller refused site/state (403)")])
    client = _tracked_local_client("tok-old", raw, logins)

    with pytest.raises(AltaAuthError):
        await client._api("GET", "site/state?id=s1")

    assert logins["n"] == 0  # re-login never attempted
    assert len(raw.calls) == 1


async def test_local_api_never_retries_before_token_login():
    """The _ensure_token login is not retried: a 401 right after a fresh
    login means the credentials themselves are bad."""
    logins = {"n": 0}
    raw = _RawStub([AltaTokenRejected("401 on first authed call")])
    client = _tracked_local_client(None, raw, logins)
    # first _ensure_token login succeeds, then the authed call 401s
    client._token = None

    with pytest.raises(AltaTokenRejected):
        await client._api("GET", "site/state?id=s1")

    assert logins["n"] == 1  # only the _ensure_token login
    assert len(raw.calls) == 1


def test_token_rejected_is_part_of_auth_error_family():
    assert issubclass(AltaTokenRejected, AltaAuthError)


class _FakeResp:
    def __init__(self, status):
        self.status = status


class _FakeSession:
    """Session whose request() replies with scripted status codes."""

    def __init__(self, statuses):
        self._statuses = list(statuses)

    async def request(self, method, url, **kwargs):
        status = self._statuses.pop(0) if len(self._statuses) > 1 else self._statuses[0]
        return _FakeResp(status)


async def test_raw_api_maps_401_to_token_rejected_not_plain_auth():
    """The split happens at the wire layer: 401 -> AltaTokenRejected,
    400/403 -> plain AltaAuthError."""
    session = _FakeSession([401])

    class _StubbedClient(AltaLocalClient):
        def _session_or_new(self):
            return session

    stubbed = _StubbedClient(None, "https://ctl.local", "admin", "pw")

    with pytest.raises(AltaTokenRejected):
        await stubbed._raw_api("GET", "site/state")

    session._statuses = [403]
    with pytest.raises(AltaAuthError) as err_info:
        await stubbed._raw_api("GET", "site/state")
    assert not isinstance(err_info.value, AltaTokenRejected)  # type: ignore[union-attr]

    session._statuses = [204]
    body = await stubbed._raw_api("GET", "site/state")
    assert body == {}
