"""Config flow for Alta Control.

Step 1 asks what you're talking to: the Alta Labs cloud (dashboard
account, Cognito SRP) or an on-prem Alta Control controller (base URL +
the local account created during controller setup). Either way step 2
is a site pick. Both paths validate the login up front.
"""

import logging
from collections.abc import Mapping
from typing import Any

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD, CONF_USERNAME
from homeassistant.helpers.selector import TextSelector, TextSelectorType
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers.storage import Store

from .client import AltaAuthError, AltaConnectionError, AltaMFARequired
from .const import (
    CONF_BROWSER_SESSION,
    CONF_BROWSER_TOKEN,
    CONF_CLIENT_RETENTION_DAYS,
    CONF_CONTROLLER_TYPE,
    CONF_LED_SELECTS,
    CONF_LOCAL_BASE_URL,
    CONF_MFA_CODE,
    CONF_MFA_REFRESH_TOKEN,
    CONF_POLL_INTERVAL,
    CONF_SITE_ID,
    CONF_STATS_INTERVAL,
    CONTROLLER_CLOUD,
    CONTROLLER_LOCAL,
    DEFAULT_CLIENT_RETENTION_DAYS,
    DEFAULT_LED_SELECTS,
    DEFAULT_POLL_INTERVAL,
    DEFAULT_STATS_INTERVAL,
    DOMAIN,
    POLL_INTERVAL_MAX,
    POLL_INTERVAL_MIN,
    STATS_INTERVAL_MIN,
)

_LOGGER = logging.getLogger(__name__)


def _user_schema() -> vol.Schema:
    """Schema for the first step."""
    return vol.Schema(
        {
            vol.Required(CONF_CONTROLLER_TYPE, default=CONTROLLER_CLOUD): vol.In(
                {CONTROLLER_CLOUD: "Alta Labs cloud", CONTROLLER_LOCAL: "Local controller"}
            )
        }
    )


def _cloud_schema(defaults: dict | None = None) -> vol.Schema:
    """Schema for the cloud login step: email+password, or paste a
    session token out of the dashboard (Google/Apple-only accounts).

    Exactly one of the two is required; the step validates by hand."""
    d = defaults or {}
    return vol.Schema(
        {
            vol.Optional(CONF_EMAIL, default=d.get(CONF_EMAIL, "")): str,
            vol.Optional(CONF_PASSWORD, default=d.get(CONF_PASSWORD, "")): TextSelector({"type": TextSelectorType.PASSWORD}),
            vol.Optional(CONF_BROWSER_TOKEN, default=""): TextSelector({"type": TextSelectorType.PASSWORD}),
        }
    )


def _local_schema(defaults: dict | None = None) -> vol.Schema:
    """Schema for the local controller step: where it is + local account."""
    return vol.Schema(
        {
            vol.Required(CONF_LOCAL_BASE_URL, default=(defaults or {}).get(CONF_LOCAL_BASE_URL)): str,
            vol.Required(CONF_USERNAME, default=(defaults or {}).get(CONF_USERNAME)): str,
            vol.Required(CONF_PASSWORD, default=(defaults or {}).get(CONF_PASSWORD)): TextSelector({"type": TextSelectorType.PASSWORD}),
        }
    )


def _site_schema(sites: list[dict]) -> vol.Schema:
    """Schema for the site pick step."""
    return vol.Schema(
        {
            vol.Required(CONF_SITE_ID): vol.In(
                {site["id"]: site["name"] for site in sites}
            )
        }
    )


def _reauth_schema(entry_data: Mapping[str, Any]) -> vol.Schema:
    """Schema for the reauth step: the matching login step minus the
    controller pick. base_url (local) and email (cloud) stay fixed in
    entry.data, only what the account may have changed is asked."""
    if entry_data.get(CONF_CONTROLLER_TYPE) == CONTROLLER_LOCAL:
        return vol.Schema(
            {
                vol.Required(CONF_USERNAME, default=entry_data.get(CONF_USERNAME) or ""): str,
                vol.Required(CONF_PASSWORD): TextSelector({"type": TextSelectorType.PASSWORD}),
            }
        )
    if entry_data.get(CONF_BROWSER_SESSION):
        # Google/Apple-only account: instead of a password, paste a fresh
        # session token from the dashboard (same clipboard move as setup)
        return vol.Schema({vol.Required(CONF_BROWSER_TOKEN): TextSelector({"type": TextSelectorType.PASSWORD})})
    return vol.Schema({vol.Required(CONF_PASSWORD): TextSelector({"type": TextSelectorType.PASSWORD})})


class AltaControlConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle the Alta Control config flow."""

    VERSION = 1

    def __init__(self) -> None:
        """Keep the picks between steps."""
        self._controller_type: str = CONTROLLER_CLOUD
        self._email: str | None = None
        self._password: str | None = None
        self._local_base_url: str | None = None
        self._local_username: str | None = None
        self._local_password: str | None = None
        self._sites: list[dict] = []
        self._reauth_entry: config_entries.ConfigEntry | None = None
        # MFA state: the challenge Cognito handed back on the paused login,
        # and (after completion) the fresh refresh token minted for it.
        self._mfa_session: dict | None = None
        self._mfa_challenge_name: str | None = None
        self._mfa_refresh_token: str | None = None
        # reauth MFA: the (validated-by-form) credentials waiting on the code
        self._mfa_reauth: tuple[dict[str, Any], bool] | None = None
        # browser-session sign-in (Google/Apple-only accounts): the pasted
        # session token replaces the password entirely for this entry
        self._browser_session: bool = False
        self._browser_rotates: bool = False

    async def async_step_user(self, user_input: dict | None = None) -> FlowResult:
        """Step 1: cloud or local."""
        if user_input is not None:
            self._controller_type = user_input[CONF_CONTROLLER_TYPE]
            if self._controller_type == CONTROLLER_LOCAL:
                return await self.async_step_local()
            return await self.async_step_cloud()

        return self.async_show_form(step_id="user", data_schema=_user_schema())

    async def async_step_cloud(self, user_input: dict | None = None) -> FlowResult:
        """Cloud path: dashboard account, Cognito SRP behind the seam."""
        errors: dict[str, str] = {}

        if user_input is not None:
            self._email = (user_input.get(CONF_EMAIL) or "").strip()
            self._password = user_input.get(CONF_PASSWORD) or ""
            paste_raw = (user_input.get(CONF_BROWSER_TOKEN) or "").strip()

            sites = None
            try:
                if paste_raw:
                    sites = await self._async_fetch_sites_paste(paste_raw)
                elif self._email and self._password:
                    sites = await self._async_fetch_sites()
                else:
                    errors["base"] = "missing_credentials"
            except AltaMFARequired as err:
                # second factor on the account: keep the challenge session
                # and ask for the code; the login finishes in async_step_mfa
                self._mfa_session = err.mfa_tokens
                self._mfa_challenge_name = err.challenge_name
                return await self.async_step_mfa()
            except ValueError as err:
                # pasted token wasn't the refreshToken value
                _LOGGER.debug("browser session paste rejected: %s", err)
                errors["base"] = "invalid_session"
            except AltaAuthError:
                errors["base"] = "invalid_auth"
            except AltaConnectionError:
                errors["base"] = "cannot_connect"
            except Exception:  # noqa: BLE001 - flow should never blow up
                _LOGGER.exception("unexpected error during cloud login")
                errors["base"] = "unknown"
            else:
                if sites is None:
                    pass
                elif not sites:
                    errors["base"] = "no_sites"
                else:
                    self._sites = sites
                    self._browser_session = bool(paste_raw)
                    return await self.async_step_site()

        return self.async_show_form(
            step_id="cloud",
            data_schema=_cloud_schema(),
            errors=errors,
        )

    async def async_step_local(self, user_input: dict | None = None) -> FlowResult:
        """Local path: controller base URL + the local controller account."""
        errors: dict[str, str] = {}

        if user_input is not None:
            self._local_base_url = user_input[CONF_LOCAL_BASE_URL]
            self._local_username = user_input[CONF_USERNAME]
            self._local_password = user_input[CONF_PASSWORD]

            try:
                sites = await self._async_fetch_sites()
            except AltaAuthError:
                errors["base"] = "invalid_auth"
            except AltaConnectionError:
                errors["base"] = "cannot_connect"
            except Exception:  # noqa: BLE001 - flow should never blow up
                _LOGGER.exception("unexpected error during local controller login")
                errors["base"] = "unknown"
            else:
                if not sites:
                    errors["base"] = "no_sites"
                else:
                    self._sites = sites
                    return await self.async_step_site()

        return self.async_show_form(
            step_id="local",
            data_schema=_local_schema(),
            errors=errors,
        )

    async def async_step_site(self, user_input: dict | None = None) -> FlowResult:
        """Final step: pick which site to control."""
        if user_input is not None:
            site_id = user_input[CONF_SITE_ID]
            site_name = next(
                (s["name"] for s in self._sites if s["id"] == site_id), site_id
            )
            # one config entry per site
            await self.async_set_unique_id(f"{DOMAIN}-{site_id}")
            self._abort_if_unique_id_configured()

            data = {CONF_CONTROLLER_TYPE: self._controller_type, CONF_SITE_ID: site_id}
            if self._controller_type == CONTROLLER_LOCAL:
                data.update(
                    {
                        CONF_LOCAL_BASE_URL: self._local_base_url,
                        CONF_USERNAME: self._local_username,
                        CONF_PASSWORD: self._local_password,
                    }
                )
            else:
                data.update(
                    {
                        CONF_EMAIL: self._email,
                        CONF_PASSWORD: self._password or "",
                    }
                )
                if self._mfa_refresh_token:
                    # an MFA login or a pasted browser session minted this:
                    # setup seeds it into .storage so renewals never ask
                    # for a second factor (or a fresh paste)
                    data[CONF_MFA_REFRESH_TOKEN] = self._mfa_refresh_token
                if self._browser_session:
                    # no password behind this entry: renewals that fail are
                    # auth errors (reauth shows the paste prompt again)
                    data[CONF_BROWSER_SESSION] = True

            return self.async_create_entry(title=f"{site_name}", data=data)

        return self.async_show_form(
            step_id="site",
            data_schema=_site_schema(self._sites),
        )

    async def async_step_mfa(self, user_input: dict | None = None) -> FlowResult:
        """Second factor: finish a login Cognito paused for a code."""
        errors: dict[str, str] = {}

        if user_input is not None:
            client = None
            try:
                client = await self._async_mfa_login(user_input[CONF_MFA_CODE])
            except AltaMFARequired as err:
                # expired session re-armed to a fresh challenge inside the
                # answer path; show it and let the user try again
                self._mfa_session = err.mfa_tokens
                self._mfa_challenge_name = err.challenge_name
                errors["base"] = "invalid_auth"
            except AltaAuthError as err:
                if isinstance(err, AltaMFARequired):
                    self._mfa_session = err.mfa_tokens
                    self._mfa_challenge_name = err.challenge_name
                errors["base"] = "invalid_auth"
            except AltaConnectionError:
                errors["base"] = "cannot_connect"
            except Exception:  # noqa: BLE001 - flow should never blow up
                _LOGGER.exception("unexpected error during mfa verification")
                errors["base"] = "unknown"
            else:
                if self._mfa_reauth is not None:
                    return await self._async_finish_reauth_mfa()
                self._mfa_session = None
                self._mfa_challenge_name = None
                if not self._sites:
                    errors["base"] = "no_sites"
                else:
                    return await self.async_step_site()
            finally:
                closable = getattr(client, "async_close", None)
                if closable is not None:
                    await closable()

        return self.async_show_form(
            step_id="mfa",
            data_schema=vol.Schema({vol.Required(CONF_MFA_CODE): str}),
            errors=errors,
            description_placeholders={
                "mfa_hint": (
                    "authenticator app"
                    if (self._mfa_challenge_name or "SOFTWARE_TOKEN_MFA") == "SOFTWARE_TOKEN_MFA"
                    else "text message"
                )
            },
        )

    async def _async_mfa_login(self, code: str) -> Any:
        """Finish the MFA login (and fetch sites in the setup flow); return
        the throwaway client so the caller closes it."""
        from .client import build_cloud_client

        email = self._email
        password = self._password
        if self._mfa_reauth is not None:
            # reauth skips the cloud step that sets self._email: the account
            # comes from the entry being re-authenticated
            user_input, _ = self._mfa_reauth
            password = user_input[CONF_PASSWORD]
            email = self._reauth_entry.data[CONF_EMAIL]
        client = build_cloud_client(self.hass, email=email, password=password)
        await client.async_login_with_mfa(
            code, self._mfa_session or {}, self._mfa_challenge_name or "SOFTWARE_TOKEN_MFA"
        )
        self._mfa_refresh_token = client.new_refresh_token or None
        if self._mfa_reauth is None:
            self._sites = await client.async_list_sites()
        return client

    async def _async_finish_reauth_mfa(self) -> FlowResult:
        """MFA finished during reauth: persist the fresh refresh token for
        this entry right into .storage, update the password, reload."""
        entry = self._reauth_entry
        user_input, is_local = self._mfa_reauth or ({}, False)
        updates: dict[str, Any] = {CONF_PASSWORD: user_input[CONF_PASSWORD]}
        if is_local and user_input.get(CONF_USERNAME):
            updates[CONF_USERNAME] = user_input[CONF_USERNAME]
        self.hass.config_entries.async_update_entry(entry, data={**entry.data, **updates})

        if self._mfa_refresh_token:
            store = Store(self.hass, 1, DOMAIN)
            saved = await store.async_load()
            if not isinstance(saved, dict):
                saved = {}
            saved[entry.entry_id] = self._mfa_refresh_token
            await store.async_save(saved)

        self._mfa_reauth = None
        self._mfa_session = None
        self._mfa_challenge_name = None
        await self.hass.config_entries.async_reload(entry.entry_id)
        return self.async_abort(reason="reauth_successful")

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> FlowResult:
        """Re-prove the credentials after an auth failure post-setup
        (the coordinator raised ConfigEntryAuthFailed on a poll).

        This flow only rewrites entry.data; entry.options (known_clients
        and everything the trackers persist) are never touched — updating
        the entry in place instead of delete + re-add is the whole point.
        """
        entry = self.hass.config_entries.async_get_entry(self.context["entry_id"])
        if entry is None:
            # the entry vanished while the flow was being started
            return self.async_abort(reason="unknown")
        self._reauth_entry = entry
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict | None = None) -> FlowResult:
        """Password (+ local username) prompt, error-backed like the setup steps."""
        entry = self._reauth_entry
        if entry is None:
            # confirm should only be reachable through async_step_reauth
            return self.async_abort(reason="unknown")

        errors: dict[str, str] = {}
        is_local = entry.data.get(CONF_CONTROLLER_TYPE) == CONTROLLER_LOCAL
        is_paste = not is_local and bool(entry.data.get(CONF_BROWSER_SESSION))

        if user_input is not None:
            if is_paste:
                try:
                    updates = await self._async_reauth_paste_refresh(user_input)
                except ValueError:
                    errors["base"] = "invalid_session"
                except AltaAuthError:
                    errors["base"] = "invalid_session"
                except AltaConnectionError:
                    errors["base"] = "cannot_connect"
                except Exception:  # noqa: BLE001 - flow should never blow up
                    _LOGGER.exception("unexpected error during reauth paste")
                    errors["base"] = "unknown"
                else:
                    self.hass.config_entries.async_update_entry(
                        entry, data={**entry.data, **updates}
                    )
                    await self.hass.config_entries.async_reload(entry.entry_id)
                    return self.async_abort(reason="reauth_successful")
                return self.async_show_form(
                    step_id="reauth_confirm",
                    data_schema=_reauth_schema(entry.data),
                    errors=errors,
                    description_placeholders={
                        "account": self._reauth_account(entry, is_local)
                    },
                )
            try:
                await self._async_reauth_login(is_local, user_input)
            except AltaAuthError as err:
                if isinstance(err, AltaMFARequired):
                    # a password with a second factor: hand the challenge
                    # to the shared mfa step; the answer persists the new
                    # refresh token straight into .storage (entry id known)
                    self._mfa_session = err.mfa_tokens
                    self._mfa_challenge_name = err.challenge_name
                    self._mfa_reauth = (user_input, is_local)
                    return await self.async_step_mfa()
                errors["base"] = "invalid_auth"
            except AltaConnectionError:
                errors["base"] = "cannot_connect"
            except Exception:  # noqa: BLE001 - flow should never blow up
                _LOGGER.exception("unexpected error during reauth")
                errors["base"] = "unknown"
            else:
                updates: dict[str, Any] = {CONF_PASSWORD: user_input[CONF_PASSWORD]}
                if is_local and user_input.get(CONF_USERNAME):
                    updates[CONF_USERNAME] = user_input[CONF_USERNAME]
                # CONF_EMAIL and the local base_url are shown in the
                # description but never collected here; they stay as-is
                self.hass.config_entries.async_update_entry(
                    entry, data={**entry.data, **updates}
                )
                await self.hass.config_entries.async_reload(entry.entry_id)
                return self.async_abort(reason="reauth_successful")

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=_reauth_schema(entry.data),
            errors=errors,
            description_placeholders={"account": self._reauth_account(entry, is_local)},
        )

    @staticmethod
    def _reauth_account(entry, is_local: bool) -> str:
        """Who is signing in again, for the form's description."""
        if is_local:
            return (
                f"{entry.data.get(CONF_USERNAME) or 'the local account'}"
                f" on {entry.data.get(CONF_LOCAL_BASE_URL) or 'the controller'}"
            )
        return entry.data.get(CONF_EMAIL) or "your Alta Labs account"

    async def _async_reauth_paste_refresh(self, user_input: dict) -> dict[str, Any]:
        """Validate a freshly pasted session token during reauth; returns
        the entry.data updates (new refresh token + claims email)."""
        from .client import build_cloud_client, parse_pasted_refresh

        entry = self._reauth_entry
        email = entry.data.get(CONF_EMAIL) or ""
        refresh = parse_pasted_refresh((user_input.get(CONF_BROWSER_TOKEN) or ""))
        client = build_cloud_client(
            self.hass,
            email=email,
            password="",
            refresh_token=refresh,
            browser_session=True,
        )
        try:
            await client.async_login()
            new_token = getattr(client, "new_refresh_token", None) or refresh
            claims = client.claims or {}
            email = claims.get("email") or email
        finally:
            close = getattr(client, "async_close", None)
            if close is not None:
                await close()
        # the .storage copy keyed by entry id (what renew seeds from) plus
        # the in-entry copy, so a fresh install of this entry keeps working.
        # The load MUST be awaited: un-awaited it is a coroutine, never a
        # dict, and the save below would erase every other entry's token.
        store = Store(self.hass, 1, DOMAIN)
        saved = await store.async_load()
        saved = saved if isinstance(saved, dict) else {}
        saved[entry.entry_id] = new_token
        await store.async_save(saved)
        updates: dict[str, Any] = {CONF_MFA_REFRESH_TOKEN: new_token}
        if email and email != entry.data.get(CONF_EMAIL):
            updates[CONF_EMAIL] = email
        return updates

    async def _async_reauth_login(self, is_local: bool, user_input: dict) -> None:
        """Prove the credentials with a throwaway client (same pattern
        _async_fetch_sites uses), closed when we're done with it."""
        from .client import build_cloud_client, build_local_client

        entry = self._reauth_entry
        password = user_input[CONF_PASSWORD]
        if is_local:
            client = build_local_client(
                self.hass,
                base_url=entry.data[CONF_LOCAL_BASE_URL],
                username=user_input.get(CONF_USERNAME, entry.data.get(CONF_USERNAME)),
                password=password,
            )
        else:
            client = build_cloud_client(
                self.hass,
                email=entry.data[CONF_EMAIL],
                password=password,
            )

        try:
            await client.async_login()
        finally:
            close = getattr(client, "async_close", None)
            if close is not None:
                await close()

    async def _async_fetch_sites_paste(self, paste_raw: str) -> list[dict]:
        """Validate a pasted browser session and pull the site list.

        The token is redeemed through the same refresh grant the renewal
        path already uses, so the email comes off the id token's claims -
        never re-asked from the user."""
        from .client import build_cloud_client, parse_pasted_refresh

        refresh = parse_pasted_refresh(paste_raw)
        client = build_cloud_client(
            self.hass,
            email=self._email or "",
            password="",
            refresh_token=refresh,
            browser_session=True,
        )
        try:
            await client.async_login()
            claims = client.claims or {}
            if claims.get("email"):
                self._email = claims["email"]
            self._password = None
            # Cognito rotates this client's refresh tokens on every grant:
            # keep the newest one so setup seeds it for renewals. The
            # dashboard's own copy of the old token dies with our first
            # renewal - the form copy warns the user it may re-auth.
            self._mfa_refresh_token = getattr(
                client, "new_refresh_token", None
            ) or refresh
            return await client.async_list_sites()
        finally:
            close = getattr(client, "async_close", None)
            if close is not None:
                await close()

    async def _async_fetch_sites(self) -> list[dict]:
        """Log in and pull the site list via whichever client the seam
        gives us. Local import keeps the client seam obvious."""
        from .client import build_cloud_client, build_local_client

        if self._controller_type == CONTROLLER_LOCAL:
            client = build_local_client(
                self.hass,
                base_url=self._local_base_url,
                username=self._local_username,
                password=self._local_password,
            )
        else:
            client = build_cloud_client(self.hass, email=self._email, password=self._password)

        try:
            await client.async_login()
            return await client.async_list_sites()
        finally:
            close = getattr(client, "async_close", None)
            if close is not None:
                await close()

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> "AltaControlOptionsFlowHandler":
        """Get the options flow for this handler."""
        return AltaControlOptionsFlowHandler(config_entry)


# -- options flow --------------------------------------------------------
# one init step: poll cadence, stale-client retention, LED selects.
# registered on AltaControlConfigFlow via async_get_options_flow above.


def _options_schema(defaults: dict | None = None) -> vol.Schema:
    """Schema for the options step; defaults prefilled from entry.options."""
    d = defaults or {}
    return vol.Schema(
        {
            vol.Required(
                CONF_POLL_INTERVAL,
                default=d.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL),
            ): vol.All(
                vol.Coerce(int),
                vol.Range(min=POLL_INTERVAL_MIN, max=POLL_INTERVAL_MAX),
            ),
            # the sites/stats poll rides its own cadence: the one
            # time-sensitive REST call, so it can go below the main
            # interval but never below 60s (the POST returns a row per
            # device for the trailing 60s)
            vol.Required(
                CONF_STATS_INTERVAL,
                default=d.get(CONF_STATS_INTERVAL, DEFAULT_STATS_INTERVAL),
            ): vol.All(
                vol.Coerce(int),
                vol.Range(min=STATS_INTERVAL_MIN, max=POLL_INTERVAL_MAX),
            ),
            # 0 = never forget (the default, today's behavior); any
            # negative is rejected by the form and clamped back to the
            # default by the coordinator-side checker
            vol.Required(
                CONF_CLIENT_RETENTION_DAYS,
                default=d.get(CONF_CLIENT_RETENTION_DAYS, DEFAULT_CLIENT_RETENTION_DAYS),
            ): vol.All(vol.Coerce(int), vol.Range(min=0)),
            vol.Required(
                CONF_LED_SELECTS,
                default=d.get(CONF_LED_SELECTS, DEFAULT_LED_SELECTS),
            ): bool,
        }
    )


class AltaControlOptionsFlowHandler(config_entries.OptionsFlow):
    """Per-entry options: poll cadence, client retention, LED selects."""

    def __init__(self, config_entry: config_entries.ConfigEntry) -> None:
        """Keep the entry around for defaults + saving."""
        self._config_entry = config_entry

    async def async_step_init(self, user_input: dict | None = None) -> FlowResult:
        """The only step: the three options."""
        if user_input is not None:
            # merge over the stored options so keys this form doesn't
            # touch (known_clients above all) survive the save — the
            # flow manager replaces options wholesale otherwise
            return self.async_create_entry(
                title="",
                data={**self._config_entry.options, **user_input},
            )

        opts = self._config_entry.options
        return self.async_show_form(
            step_id="init",
            data_schema=_options_schema(
                {
                    CONF_POLL_INTERVAL: opts.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL),
                    CONF_STATS_INTERVAL: opts.get(
                        CONF_STATS_INTERVAL, DEFAULT_STATS_INTERVAL
                    ),
                    CONF_CLIENT_RETENTION_DAYS: opts.get(
                        CONF_CLIENT_RETENTION_DAYS, DEFAULT_CLIENT_RETENTION_DAYS
                    ),
                    CONF_LED_SELECTS: opts.get(CONF_LED_SELECTS, DEFAULT_LED_SELECTS),
                }
            ),
        )

