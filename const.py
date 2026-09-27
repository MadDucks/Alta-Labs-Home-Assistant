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