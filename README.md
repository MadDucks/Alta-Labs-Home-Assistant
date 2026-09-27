# alta_control

Home Assistant custom integration: switches (WiFi SSIDs, PoE per-port),
sensors, device trackers, and binary sensors for **Alta Labs** network
infrastructure (access points, switches, routers).

This is the **DSH build** — the production fork running on Chris's HA
container at `192.168.1.142` (Home-Assistant-Container).

## Status

| Item | Value |
|------|-------|
| Domain | `alta_control` |
| Deploy path | `/config/custom-components/alta_control/` on the HA container |
| Repo | `Robot_Devil/alta-control` on the house Gitea (192.168.1.35:3000) |
| Maintainer | dsh (original); Robot Devil (current dev / PRs) |
| HA version | tested with 2026.x |

## Platforms

- `binary_sensor.py` — link/connection states
- `device_tracker.py` — wired and wireless clients; persistent `known_clients` survive restarts
- `sensor.py` — site/device/client metrics
- `switch.py` — WiFi SSIDs + per-port PoE on/off
- `diagnostics.py` — diagnostics dump for support
- `update.py` — firmware update entity
- `parsers.py` — shared parsing helpers
- `entity.py` — base entities + `is_switch()` / `is_poe_capable()` / `get_port()`

## Deploy

```bash
# from the house Gitea
git clone http://192.168.1.35:3000/Robot_Devil/alta-control.git
# copy/clone into HA's custom_components dir
cp -r alta-control /config/custom-components/alta_control
# reload HA
docker restart Home-Assistant-Container
```

## Source-repo provenance

The deployed `alta_control` predates this repo. Code in here is a snapshot
of what runs on the HA container (file dates Sep 13–25, 2026, with
Robot Devil's Sep 27 PoE-fallback fix on top). The original DSH build
was assembled outside version control; this repo is now the source of
truth.

Related repos:

- `Robot_Devil/AltaLabs` — full-featured fork with Audit Trail, RADIUS, IPS, VPN; uses `AltaLabsPortPOESelect` (different entity model).
- `dsh/AltaLabs` — dsh's original.
- `Madducks/AltaLabs` — Madducks's active fork.

## License

TBD.
