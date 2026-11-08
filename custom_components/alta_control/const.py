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

# per-entry options (options flow): rest poll cadence, how long to keep
# known clients that drop off the network, and whether per-port LED
# color selects get created at all
CONF_POLL_INTERVAL = "poll_interval"
CONF_CLIENT_RETENTION_DAYS = "client_retention_days"
CONF_LED_SELECTS = "led_selects"

DEFAULT_POLL_INTERVAL = UPDATE_INTERVAL
DEFAULT_CLIENT_RETENTION_DAYS = 0  # 0 = never forget (today's behavior)
DEFAULT_LED_SELECTS = True

# bounds for CONF_POLL_INTERVAL, enforced by the options flow schema;
# the coordinator re-validates so a hand-edited options blob can't
# wedge the timer
POLL_INTERVAL_MIN = 10
POLL_INTERVAL_MAX = 600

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

# model number -> what kind of box it is. the API only gives a numeric
# model on devices.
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

# Friendly model names per Alta's device table, as the alta.com web
# client renders them. Used for device cards and the firmware upgrade
# publish URL. Model 14 was added in a later FW rev and has no public
# name yet, so it falls back to "Model {n}".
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


def poll_interval_from_options(options: dict | None) -> int:
    """Validated poll interval (seconds) from entry options.

    The options flow's schema enforces POLL_INTERVAL_MIN..MAX already;
    this re-validates so junk (a hand-edited options blob) or an
    out-of-range value falls back to the default instead of wedging the
    coordinator timer.
    """
    try:
        val = int((options or {}).get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL))
    except (TypeError, ValueError):
        return DEFAULT_POLL_INTERVAL
    if POLL_INTERVAL_MIN <= val <= POLL_INTERVAL_MAX:
        return val
    return DEFAULT_POLL_INTERVAL


def client_retention_from_options(options: dict | None) -> int:
    """Known-client retention window (days) from entry options.

    0 (the default) = never forget, which preserves today's behavior;
    a positive value opts into dropping known clients unseen longer
    than the window. Negative or junk falls back to the default.
    """
    try:
        val = int(
            (options or {}).get(CONF_CLIENT_RETENTION_DAYS, DEFAULT_CLIENT_RETENTION_DAYS)
        )
    except (TypeError, ValueError):
        return DEFAULT_CLIENT_RETENTION_DAYS
    if val >= 0:
        return val
    return DEFAULT_CLIENT_RETENTION_DAYS


def led_selects_enabled(entry) -> bool:
    """Per-port LED color selects on for this entry? Options toggle.

    Off spares a big PoE switch the 1-select-per-port entity flood
    (48 on an S48-POE, alongside its 48 PoE toggles); the options
    save's reload drops previously-created select entities.
    """
    return bool(
        (getattr(entry, "options", None) or {}).get(CONF_LED_SELECTS, DEFAULT_LED_SELECTS)
    )
