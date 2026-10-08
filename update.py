"""Update entities: firmware-per-device + integration self-update.

Firmware entity (AltaDeviceUpdate): installed vs available firmware per
device; installs by publishing the upgrade request to MQTT (same
mechanism the web client uses).

Integration self-update entity (AltaIntegrationUpdate): a single entity
that polls a Gitea repo for the latest tagged release and, on user
command, downloads the tarball and atomically swaps the on-disk
integration directory. The user then restarts HA.
"""

from __future__ import annotations

import logging
import time
from datetime import timedelta

from homeassistant.components.update import UpdateDeviceClass, UpdateEntity, UpdateEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import AltaData
from .const import (
    CONF_GITEA_REPO,
    CONF_GITEA_TOKEN,
    CONF_GITEA_URL,
    DEFAULT_GITEA_REPO,
    DEFAULT_GITEA_URL,
    DOMAIN,
    FIRMWARE_DISTRIBUTION_URL,
    firmware_filename,
    model_name,
)
from .entity import AltaEntity, network_device_info
from .self_update import GiteaClient, GiteaError, install_tag

_LOGGER = logging.getLogger(__name__)

# how often the integration-self-update entity checks Gitea for a new tag
SELF_UPDATE_POLL_INTERVAL = timedelta(hours=6)


def _version_tuple(version: str | None):
    """Best effort version ordering. Alta versions look like '2.3n' or
    '3.1.4', neither of which parse as ints. Split into str/int chunks."""
    if not version:
        return None
    import re

    parts = re.split(r"(\d+)", str(version))
    key = []
    for part in parts:
        if part.isdigit():
            key.append((0, int(part), ""))
        else:
            key.append((1, 0, part))
    return tuple(key)


class AltaDeviceUpdate(AltaEntity, UpdateEntity):
    """Firmware update for one device."""

    _attr_has_entity_name = True
    _attr_device_class = UpdateDeviceClass.FIRMWARE
    _attr_supported_features = UpdateEntityFeature.INSTALL
    _attr_title = "Firmware update"

    def __init__(self, coordinator, device: dict, client) -> None:
        super().__init__(coordinator)
        self._device_id = device.get("id")
        self._client = client
        self._attr_unique_id = f"{self._device_id}-firmware-update"
        self._attr_device_info = network_device_info(coordinator, device)

    @property
    def device(self) -> dict | None:
        from .entity import find_device

        return find_device(self.coordinator, self._device_id)

    @property
    def installed_version(self) -> str | None:
        device = self.device or {}
        return device.get("version") or device.get("firmware")

    @property
    def latest_version(self) -> str | None:
        """Available version for this model from the firmware metadata."""
        device = self.device or {}
        model = device.get("model")
        if model is None:
            return self.installed_version
        firmware_map = self.coordinator.data.get("firmware") or {}
        available = firmware_map.get(str(model))
        if available is None and self.installed_version:
            # don't know better, claim current so we don't nag
            return self.installed_version
        return available or self.installed_version

    @property
    def in_progress(self) -> bool:
        device = self.device or {}
        return bool(device.get("updating"))

    async def async_install(self, **kwargs) -> None:
        """Tell the cloud to push firmware now.

        The Alta cloud has no REST endpoint for upgrade-by-device; the
        web client publishes an upgrade message to MQTT:

            topic:   site/<site_id>/<device_id>
            payload: ^ + JSON({ upgrade, now, viewer, version, username, useremail })

        We replicate that exactly. The `^` prefix marks the body as json.
        Topic + payload come from the email Chris got from Alta (Sept 2026).
        """
        device = self.device or {}
        device_id = device.get("id")
        model = device.get("model")
        firmware_map = self.coordinator.data.get("firmware") or {}
        target_version = firmware_map.get(str(model))
        if not (device_id and model and target_version):
            raise HomeAssistantError(
                f"missing upgrade metadata (model={model}, target={target_version})"
            )

        site_id = self.coordinator.site_id
        mqtt = self.coordinator._mqtt  # noqa: SLF001 - update is the only caller
        if mqtt is None or not mqtt.connected:
            raise HomeAssistantError("mqtt not connected; cannot send upgrade")

        url = f"{FIRMWARE_DISTRIBUTION_URL}/{firmware_filename(model, target_version)}"
        # Use the integration's runtime config (entry.data has the
        # login email; entry.options carries the original loginName when
        # available, fall back to email-prefix).
        username = self.coordinator.entry.data.get("username") or self.coordinator.entry.data.get(
            "email", ""
        ).split("@", 1)[0]
        useremail = self.coordinator.entry.data.get("email", "")
        payload = {
            "upgrade": url,
            "now": int(time.time() * 1000),
            "viewer": mqtt.client_id,
            "version": target_version,
            "username": username,
            "useremail": useremail,
        }
        topic = f"site/{site_id}/{device_id}"
        # mqtt.publish is synchronous inside paho's thread context;
        # run it in the executor so we don't block the HA event loop.
        await self.hass.async_add_executor_job(mqtt.publish, topic, payload)
        _LOGGER.info(
            "alta_control: upgrade published for %s -> %s (version %s)",
            device_id, url, target_version,
        )
        await self.coordinator.async_request_refresh()


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """One firmware-update entity per device, plus the integration self-update."""
    data: AltaData = hass.data["alta_control"][entry.entry_id]
    coordinator = data.coordinator
    client = data.coordinator.client

    entities: list[UpdateEntity] = [
        AltaDeviceUpdate(coordinator, device, client)
        for device in coordinator.data.get("devices", [])
        if device.get("id")
    ]
    # integration self-update — only when a token is configured, otherwise
    # the entity still shows up but reports `latest_version=None` and is
    # not actionable. Keeps the UI consistent.
    entities.append(AltaIntegrationUpdate(hass, entry, coordinator))
    async_add_entities(entities)


class AltaIntegrationUpdate(UpdateEntity):
    """Self-update: a single update entity for the integration itself.

    Polls the configured Gitea repo for the latest release tag on the
    device's update interval. When the user clicks Install, downloads
    the tarball into a temp dir, atomically swaps the on-disk
    integration directory, and asks HA to reload. We do not restart
    the HA container — that has to be done by the user.
    """

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_device_class = UpdateDeviceClass.FIRMWARE
    _attr_title = "Alta Control integration"

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, coordinator) -> None:
        self.hass = hass
        self._entry = entry
        self._coordinator = coordinator
        self._attr_unique_id = f"{DOMAIN}-integration-update"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"{entry.entry_id}-integration")},
            name="Alta Control integration",
            manufacturer="Robot Devil",
            model="Custom integration",
        )
        self._latest_tag: str | None = None
        self._installed_version: str | None = None
        self._release_url: str | None = None
        self._last_check_error: str | None = None
        self._installing: bool = False
        # read manifest.json from the on-disk integration dir
        self._installed_version = self._read_manifest_version()
        # run first check shortly after HA loads
        self._next_check = time.monotonic() + 30

    @staticmethod
    def _read_manifest_version() -> str | None:
        """Read version from the integration's manifest.json next to __init__."""
        import json as _json
        from pathlib import Path

        # `__file__` works because HA loads the integration as a package
        manifest = Path(__file__).resolve().parent / "manifest.json"
        try:
            return _json.loads(manifest.read_text()).get("version")
        except (OSError, ValueError):
            return None

    def _get_gitea(self) -> GiteaClient | None:
        opts = self._entry.options
        token = opts.get(CONF_GITEA_TOKEN)
        if not token:
            return None
        return GiteaClient(
            base_url=opts.get(CONF_GITEA_URL, DEFAULT_GITEA_URL),
            repo=opts.get(CONF_GITEA_REPO, DEFAULT_GITEA_REPO),
            token=token,
        )

    async def async_update(self) -> None:
        """Called by HA on its entity update interval. Polls Gitea for the
        latest release tag; rate-limited so we don't hammer the API."""
        if time.monotonic() < self._next_check:
            return
        gitea = self._get_gitea()
        if gitea is None:
            self._last_check_error = "no Gitea token configured"
            self._latest_tag = None
            self.async_write_ha_state()
            return
        try:
            tag = await self.hass.async_add_executor_job(gitea.latest_tag)
            self._latest_tag = tag
            self._release_url = (
                f"{gitea.base_url}/{gitea.repo}/releases/tag/{tag}"
            )
            self._last_check_error = None
        except GiteaError as err:
            self._last_check_error = str(err)
            _LOGGER.debug("self-update gitea check failed: %s", err)
        finally:
            # re-check in SELF_UPDATE_POLL_INTERVAL
            self._next_check = time.monotonic() + SELF_UPDATE_POLL_INTERVAL.total_seconds()
        self.async_write_ha_state()

    @property
    def installed_version(self) -> str | None:
        return self._installed_version

    @property
    def latest_version(self) -> str | None:
        return self._latest_tag

    @property
    def release_url(self) -> str | None:
        return self._release_url

    @property
    def in_progress(self) -> bool:
        return self._installing

    @property
    def supported_features(self) -> UpdateEntityFeature:
        return UpdateEntityFeature.INSTALL if self._get_gitea() else UpdateEntityFeature(0)

    @property
    def extra_state_attributes(self) -> dict | None:
        if not self._last_check_error:
            return None
        return {"last_check_error": self._last_check_error}

    async def async_install(self, **kwargs) -> None:
        """Download the latest release tarball and atomically swap the
        on-disk integration directory, then ask HA to reload the entry."""
        gitea = self._get_gitea()
        if gitea is None:
            raise HomeAssistantError("no Gitea token configured; set it in the integration options")
        if not self._latest_tag:
            raise HomeAssistantError("no release known yet; check the integration logs")
        self._installing = True
        self.async_write_ha_state()
        try:
            tag = self._latest_tag
            opts = self._entry.options
            base_url = opts.get(CONF_GITEA_URL, DEFAULT_GITEA_URL)
            repo = opts.get(CONF_GITEA_REPO, DEFAULT_GITEA_REPO)
            integration_dir = self._integration_dir()
            await self.hass.async_add_executor_job(
                install_tag, base_url, repo, tag, integration_dir, gitea.token
            )
            _LOGGER.info("alta_control self-update installed %s", tag)
            self._installed_version = tag
            # ask HA to reload the config entry so the new code takes effect
            self.hass.async_create_task(
                self.hass.config_entries.async_reload(self._entry.entry_id)
            )
        except Exception as err:  # noqa: BLE001 - surface to UI
            _LOGGER.error("self-update install failed: %s", err, exc_info=True)
            raise HomeAssistantError(f"self-update failed: {err}") from err
        finally:
            self._installing = False
            self.async_write_ha_state()

    @staticmethod
    def _integration_dir() -> str:
        """The on-disk directory of this integration (where manifest.json lives)."""
        from pathlib import Path

        return str(Path(__file__).resolve().parent)