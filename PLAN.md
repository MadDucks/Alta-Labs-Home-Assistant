# alta_control — 7-ticket implementation plan

Repo: `Robot_Devil/alta-control` (DHS flat build). Reference for feature APIs: superset
fork `alta_labs` (Madducks chain), which already implements LED colors, content filter,
VPN/VLAN site config, and per-port edit against the same Alta cloud API.

Provenance: tickets #1-#7 opened on Robot_Devil/alta-control Gitea 2026-09-29.
Testing: `tests/unit` pytest harness, driven by the house `altalabs-ha` venv
(pytest-homeassistant-custom-component). Flat DSH package imported as `alta_control.*`
via `tests/unit/conftest.py`.

---

## Ticket 1 (BUG) — "Connection type" toggles wireless↔wired on a client

**Root cause.** `parsers.extract_clients_from_stats` merges by "prefer the row carrying
an IP" (`parsers.py:56-73`). A dual-homed client like a MacBookPro appears in BOTH the
wired list (router/switch row, often has ip) AND the AP vaps.stas list (also can carry
ip). Across the 60s window the winning row flips, so `client["wired"]` (and thus the
`connection_type` sensor, `sensor.py:180-186`) toggles between `wired`/`wireless`.

**Fix (deterministic, wired-wins precedence).** In `_note`, connection is authoritative,
not IP-presence: if a client is ever seen as wired it stays wired (physical link is
the signal; wifi radio staying up under a hard-wired NIC is expected). Rules:
1. Track presence separately from merge preference.
2. A wired sighting always wins over a wireless sighting for the same mac.
3. IP/name still prefer the row that has an ip, but never at the cost of flipping
   wired → wireless.

`_parent_device_id`/`_port` are also captured from the reference (AP for wireless, switch
for wired), so no extra plumbing is needed.

**Tests.** client seen in `vaps[].stas[]` and `wired[]` same window → `wired=True`,
parent = switch, `_port` = switch port.

## Ticket 2 (BUG) — device identification: DNS name → IP → MAC last resort

**Root cause.** Identity fallback is `name or hostname or mac`
(`entity.client_device_info:70`, `device_tracker.hostname:72-74`). A client with no
friendly name and no hostname renders as a bare MAC, even when it has an IP.

**Fix.** New `entity.client_display_name(client)` used everywhere a client is named:
1. hostname (DNS name) first
2. resolved PTR from `_hostname`/`_dns` if the client carries one
3. client `name`
4. IP address
5. MAC as last resort.
Wire it into `client_device_info`, `device_tracker.hostname`, client sensor names.
Keep `name` authoritative when present; the goal is never a raw MAC while an IP exists.

**Tests.** client with ip, no hostname/name → shows ip; with hostname → hostname.

## Ticket 3 (FEATURE) — show which network device + port a client is plugged into

**Data already present.** `parsers` sets `_parent_device_id` (the AP/switch mac) and
`_port` (switch port, wired only). Not exposed.

**Fix.** When the parent resolves to a real network device, add a diagnostic sensor on
the client card "Connected via" → `"<parent name> (port N)"` (wired) or
`"<AP name> WiFi"` (wireless). Implement as a `CLIENT_SENSORS` entry whose `value_fn`
looks up the parent name from the coordinator device list. No new API.

**Tests.** wired client with parent+port → "S48-POE (port 7)".

## Ticket 4 (BUG) — PoE controls only on ports that draw energy

**Root cause.** `switch.async_setup_entry` creates `AltaPoePortSwitch` for EVERY port of
every PoE-capable model (`switch.py:140-148`), regardless of whether the port has a PoE
device. Uplinks/SFP and empty ports show a toggle that does nothing.

**Fix.** `AltaPoePortSwitch.available` (and a per-port energy gate) only when the port is
drawing power. Source of truth: `/sites/stats` port blobs carry `tx/rx` and PoE power;
expose as `book` → no. In `_is_poe_active(device, port_index, coordinator)`: use
stats port data (power draw present) when available; otherwise `_parent` client list has a
wired client on this port. Only create/activating toggles on such ports.
Implement the gate: entity creation + `available=False` for idle ports.

**Tests.** port with a client/energy → PoE toggle usable; empty port → not created / unavailable.

## Ticket 5 (FEATURE) — change LED color per individual port

**Reference.** `alta_labs` has `LED_COLOR_OPTIONS=[null,blue,white,off]` and per-port
config via `edit_switch_port` (`colors`/`led`), plus `AltaLabsPortLEDSelect`-style entity
on switch ports.

**Fix.** Add a `select` platform whose port-LED selects write port color via
`client.async_set_port_led(device_id, port_index, color)`; read current from
`portsCfg.ports[port].colors` (or `led`). Align option labels with the reference fork.

**Tests.** port select reflects current color; turn writes expected API argument.

## Ticket 6 (FEATURE) — Site Manager device, network devices as children

**Mostly exists.** `site_device_info` creates the site/controller device
(`entity.py:23-33`) and network devices use `via_device=(DOMAIN, site_id)`
(`entity.py:49`). 
**Fix/align.** Name it "Site Manager" (matches Alta's term), ensure the site device carries
controller_type + diagnostics, and confirm every network device parents to it (already
true via via_device). Add the site as a via parent for switch/AP (already true).

**Tests.** network_device_info resolves via_device → site id.

## Ticket 7 (FEATURE) — site manager page data: content-filter state, controller type,
available SSIDs, VLANs, connected VPN devices

**Data.** SSIDs already in coordinator. Content filter, controller type, VLANs, VPN
devices need fetching + site-level sensors.

**Fix.**
1. `client.py`: add `async_fetch_content_filter(site_id)` (config endpoint) and reuse
   `site_config` (VLANs) + `vpn-groups`. 
2. `AltaSiteClientsSensor` → generalize `AltaSiteSensor` reading: Content Filter state,
   Controller Type (from `CONF_CONTROLLER_TYPE`/site config), SSID list (count),
   VLANs (count/list), Connected VPN devices (list).
3. Render as diagnostic sensors on the site card.

**Tests.** site sensor value_fn over a fake coordinator dict.

---

## Delivery
- Branch per concern, commit early/often, push to `Robot_Devil/alta-control`.
- `tests/unit` green; pyflakes clean on every touched file.
- Executive summary at end with exact changes + status per ticket.
