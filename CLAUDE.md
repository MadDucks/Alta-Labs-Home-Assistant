# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working
on the alta_control Home Assistant custom integration.

## Overview

`alta_control` is a custom HA integration for Alta Labs network
infrastructure — switches, APs, routers, and the clients connected to
them. It is the **DSH build** maintained by Robot Devil.

Production deploy lives on the HA container at
`192.168.1.142` (`Home-Assistant-Container`), path
`/config/custom-components/alta_control/`.

## Architecture

```
ConfigFlow → AltaData → AltaCoordinator (poll every 60s)
                       → Platforms (sensor, device_tracker, switch,
                                    binary_sensor, update, diagnostics)
```

- `__init__.py` — entry setup, coordinator creation
- `client.py` — Alta Cloud API client (REST + MQTT)
- `entity.py` — base classes + capability gates
  - `is_switch(device)` — model-level: device is a switch?
  - `is_poe_capable(device)` — model-level: does the SWITCH support PoE?
    Returns True for S8-POE/S16-POE/S24-POE/S48-POE
    (models 3/4/5/13). False for S12 (model 12).
    **Important**: this is per-switch, not per-port. Real S48-POE has
    non-PoE uplink ports.
  - `get_port(device, idx)` — extract portsCfg.ports[idx] from device
- `const.py` — model → port-count mapping, capability sets
- `parsers.py` — JSON-shaped helpers (redact clients, summarize device)
- `switch.py` — `AltaSSIDSwitch`, `AltaPoePortSwitch`
- `sensor.py` — site/device/client metric entities
- `device_tracker.py` — client presence (poll + MQTT)
- `binary_sensor.py` — link/connection states
- `diagnostics.py` — diagnostics dump
- `update.py` — firmware update entity

## Per-port vs per-device gates

`is_poe_capable` is the model-level gate used to **create** PoE switch
entities. It returns True for switches whose MODEL supports PoE — but
individual ports on that switch may still be non-PoE (uplink, SFP).
The PoE entity's `is_on` therefore falls back to **None** (unknown)
when Alta's API doesn't return a `poe` key for that port, rather than
fabricating `True`. See `switch.py::AltaPoePortSwitch.is_on`.

## Code conventions

- All async, no blocking I/O. `await self.client.async_*` for API.
- Coordinator updates entities via `coordinator.async_set_updated_data`
  after each poll; entities read `self.device` / `self.coordinator.data`.
- Entity IDs use `_attr_has_entity_name = True` so the device name
  prefixes the entity name (e.g. "S48-POE Port 1 PoE").
- Switches under `EntityCategory.CONFIG` for port config; sensors
  default to no category (status info).
- `_redact_*` helpers strip PII from any payload that may end up in
  diagnostics or logs.

## Common pitfalls

- **Don't re-add `__pycache__`** — already in `.gitignore`.
- **Don't add `.env` or `secrets.yaml`** — credentials stay local.
- **The `manifest.json` `version` field** must match what HA Core
  records; bumping requires notifying the user.
- **`known_clients`** lives in `entry.options["known_clients"]`. Wiping
  it on entry reload drops all client trackers; persist it.

## Testing locally

There's no unit-test framework checked in. Smoke test:

```bash
# SSH to Unraid host
ssh root@192.168.1.142
# tar the deployed dir
docker exec Home-Assistant-Container \
  tar -czf /tmp/alta_control.tgz -C /config/custom_components alta_control
docker cp Home-Assistant-Container:/tmp/alta_control.tgz /tmp/
# pull back
scp root@192.168.1.142:/tmp/alta_control.tgz .
tar -xzf alta_control.tgz
```

After changes, reload HA via "Developer Tools → YAML → Reload" or:

```bash
docker restart Home-Assistant-Container
```

## Related repos

- `Robot_Devil/AltaLabs` — superset fork with full feature set
- `dsh/AltaLabs` — dsh's original
- `Madducks/AltaLabs` — Madducks's active fork

## Deployment / redeploy

```bash
# from this repo's working dir
rsync -av --delete \
  --exclude='__pycache__' --exclude='*.pyc' --exclude='*.bak' \
  ./ root@192.168.1.142:/tmp/alta_control_new/
# then on the host:
ssh root@192.168.1.142
docker cp /tmp/alta_control_new/. Home-Assistant-Container:/config/custom_components/alta_control/
docker restart Home-Assistant-Container
```
