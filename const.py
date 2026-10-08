"""Constants for the Alta Control integration."""

DOMAIN = "alta_control"

MANUFACTURER = "Alta Labs"

# cloud controller (manage.alta.inc) or on-prem Alta Control controller
CONTROLLER_CLOUD = "cloud"
CONTROLLER_LOCAL = "local"

CONF_SITE_ID = "site_id"
CONF_CONTROLLER_TYPE = "controller_type"
CONF_LOCAL_BASE_URL = "local_base_url"
CONF_USERNAME = "username"  # same key name homeassistant.const uses

# polling interval for the REST side. presence moves via mqtt push,
# this is just for the slower stuff (firmware, ssids, device list)
UPDATE_INTERVAL = 60

USER_POOL_ID = "us-east-1_4QbA7N3Uy"
CLIENT_ID = "24bk8l088t5bf31nuceoqb503q"

BASE_API_URL = "https://manage.alta.inc/api/"
MQTT_BROKER = "manage.alta.inc"
MQTT_PORT = 443

# where alta publishes firmware metadata per device class
FIRMWARE_DISTRIBUTION_URL = "https://dl.alta.inc/do-not-distribute/fw"

# Gitea: the integration is self-managed via the Gitea repo. The token
# is a per-user PAT scoped to Robot_Devil/alta-control with read+write
# (write only for the auto-update path, never for the polling path).
# Keep defaults in code; users can change the host for forks.
CONF_GITEA_URL = "gitea_url"
CONF_GITEA_TOKEN = "gitea_token"
CONF_GITEA_REPO = "gitea_repo"
DEFAULT_GITEA_URL = "http://192.168.1.35:3000"
DEFAULT_GITEA_REPO = "Robot_Devil/alta-control"

DEVICE_TYPE_AP = "ap"
DEVICE_TYPE_SWITCH = "sw"
DEVICE_TYPE_ROUTER = "router"

# model number -> what kind of box it is. kept from the old integration,
# the API only gives a numeric model on devices.
DEVICE_MODEL_TYPES = {
    1: DEVICE_TYPE_AP,
    2: DEVICE_TYPE_AP,
    3: DEVICE_TYPE_SWITCH,
    4: DEVICE_TYPE_SWITCH,
    5: DEVICE_TYPE_SWITCH,
    6: DEVICE_TYPE_AP,
    7: DEVICE_TYPE_AP,
    8: "controller",
    9: "controller",
    10: DEVICE_TYPE_ROUTER,
    11: DEVICE_TYPE_AP,
    12: DEVICE_TYPE_SWITCH,
    13: DEVICE_TYPE_SWITCH,
    14: DEVICE_TYPE_AP,
}

# Friendly model names per Alta's device table. Used to render the
# device platform name and the firmware upgrade publish URL. Source:
# the email from the Alta team (Sept 2026) and the same map that the
# alta.com web client renders. Model 14 was added in a later FW rev
# so it doesn't have a public name yet — fall back to "Model {n}".
DEVICE_MODEL_NAMES: dict[int, str] = {
    1: "AP6-Pro",
    2: "AP6",
    3: "S8-POE",
    4: "S16-POE",
    5: "S24-POE",
    6: "AP6-Pro-Outdoor",
    7: "Summit A6",
    10: "Route10",
    11: "AP6W",
    12: "S12",
    13: "S48-APOE",
}


def model_name(model) -> str | None:
    """Human-readable model name. Returns None for unknown / controller ids."""
    if model is None:
        return None
    try:
        n = int(model)
    except (ValueError, TypeError):
        return None
    if n in (8, 9):
        return None  # controllers, not network devices
    return DEVICE_MODEL_NAMES.get(n) or f"Model {n}"


def firmware_filename(model, version: str) -> str:
    """Build the FW filename Alta's CDN serves. The CDN exposes one
    binary per (model, version) tuple, named `{model}-{version}.bin`.
    `model` is the integer Alta reports; `version` is the value from
    ap.json/sw.json/router.json (`firmwares[device.model]`)."""
    return f"{int(model)}-{version}.bin"

SWITCH_MODEL_PORT_COUNTS = {
    3: 8,   # S8-POE
    4: 16,  # S16-POE
    5: 24,  # S24-POE
    12: 12, # S12 (no poe)
    13: 48, # S48-POE
}

POE_CAPABLE_MODELS = {3, 4, 5, 13}


def device_type(model) -> str | None:
    """Map a numeric device model to a type string."""
    if model is None:
        return None
    try:
        return DEVICE_MODEL_TYPES.get(int(model))
    except (ValueError, TypeError):
        return None


def normalize_mac(mac: str | None) -> str | None:
    """Normalize a MAC to 12 uppercase hex chars, or None if it isn't one."""
    if not mac:
        return None
    clean = str(mac).replace(":", "").replace("-", "").replace(".", "").upper()
    if len(clean) == 12 and all(c in "0123456789ABCDEF" for c in clean):
        return clean
    return None