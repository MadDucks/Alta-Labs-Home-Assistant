"""Config flow for Alta Control.

Step 1 asks what you're talking to: the Alta Labs cloud (dashboard
account, Cognito SRP) or an on-prem Alta Control controller (base URL +
the local account created during controller setup). Either way step 2
is a site pick. Both paths validate the login up front.
"""

import logging

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResult
from homeassistant.exceptions import HomeAssistantError

from .client import AltaAuthError, AltaConnectionError
from .const import (
    CONF_CONTROLLER_TYPE,
    CONF_GITEA_TOKEN,
    CONF_GITEA_URL,
    CONF_LOCAL_BASE_URL,
    CONF_SITE_ID,
    CONTROLLER_CLOUD,
    CONTROLLER_LOCAL,
    DEFAULT_GITEA_REPO,
    DEFAULT_GITEA_URL,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)


def _user_schema(defaults: dict | None = None) -> vol.Schema:
    """Schema for the first step."""
    return vol.Schema(
        {
            vol.Required(CONF_CONTROLLER_TYPE, default=CONTROLLER_CLOUD): vol.In(
                {CONTROLLER_CLOUD: "Alta Labs cloud", CONTROLLER_LOCAL: "Local controller"}
            )
        }
    )


def _cloud_schema(defaults: dict | None = None) -> vol.Schema:
    """Schema for the cloud login step."""
    return vol.Schema(
        {
            vol.Required(CONF_EMAIL, default=(defaults or {}).get(CONF_EMAIL)): str,
            vol.Required(CONF_PASSWORD, default=(defaults or {}).get(CONF_PASSWORD)): str,
        }
    )


def _local_schema(defaults: dict | None = None) -> vol.Schema:
    """Schema for the local controller step: where it is + local account."""
    return vol.Schema(
        {
            vol.Required(CONF_LOCAL_BASE_URL, default=(defaults or {}).get(CONF_LOCAL_BASE_URL)): str,
            vol.Required(CONF_USERNAME, default=(defaults or {}).get(CONF_USERNAME)): str,
            vol.Required(CONF_PASSWORD, default=(defaults or {}).get(CONF_PASSWORD)): str,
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
            self._email = user_input[CONF_EMAIL]
            self._password = user_input[CONF_PASSWORD]

            try:
                sites = await self._async_fetch_sites()
            except AltaAuthError:
                errors["base"] = "invalid_auth"
            except AltaConnectionError:
                errors["base"] = "cannot_connect"
            except Exception:  # noqa: BLE001 - flow should never blow up
                _LOGGER.exception("unexpected error during cloud login")
                errors["base"] = "unknown"
            else:
                if not sites:
                    errors["base"] = "no_sites"
                else:
                    self._sites = sites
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
                        CONF_PASSWORD: self._password,
                    }
                )

            return self.async_create_entry(title=f"{site_name}", data=data)

        return self.async_show_form(
            step_id="site",
            data_schema=_site_schema(self._sites),
        )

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
    def async_get_options_flow(config_entry: config_entries.ConfigEntry):
        """No options yet, keep it simple."""
        return AltaControlOptionsFlow(config_entry)


def _gitea_options_schema(defaults: dict | None) -> vol.Schema:
    """Options form for the Gitea self-update integration.

    The token is a Personal Access Token from the user's Gitea account,
    scoped to the alta-control repo (read+write). The integration never
    sends the token to anywhere except the configured Gitea host.
    Leave blank to disable self-update.
    """
    d = defaults or {}
    return vol.Schema(
        {
            vol.Optional(
                CONF_GITEA_URL, default=d.get(CONF_GITEA_URL, DEFAULT_GITEA_URL)
            ): str,
            vol.Optional(
                CONF_GITEA_REPO, default=d.get(CONF_GITEA_REPO, DEFAULT_GITEA_REPO)
            ): str,
            vol.Optional(
                CONF_GITEA_TOKEN, default=d.get(CONF_GITEA_TOKEN, "")
            ): str,
        }
    )


class AltaControlOptionsFlow(config_entries.OptionsFlow):
    """Options flow: Gitea self-update settings."""

    def __init__(self, config_entry: config_entries.ConfigEntry) -> None:
        """Store the entry."""
        self.config_entry = config_entry

    async def async_step_init(self, user_input: dict | None = None) -> FlowResult:
        """Show the Gitea self-update form."""
        if user_input is not None:
            # strip empty token; treat it as "no self-update"
            if not user_input.get(CONF_GITEA_TOKEN):
                user_input.pop(CONF_GITEA_TOKEN, None)
            return self.async_create_entry(title="", data=user_input)
        return self.async_show_form(
            step_id="init",
            data_schema=_gitea_options_schema(dict(self.config_entry.options)),
        )


class LocalControllerNotImplemented(HomeAssistantError):
    """Kept for back-compat; nothing raises it anymore."""