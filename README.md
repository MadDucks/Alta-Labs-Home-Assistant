# Alta Labs for Home Assistant

<p align="center">
  <img src="assets/brands/icon.png" width="180" alt="Alta Control">
</p>

[![ko-fi](https://ko-fi.com/img/githubbutton_sm.svg)](https://ko-fi.com/E4L72ADLEP)

A Home Assistant integration for **Alta Labs** network gear — access points,
switches and routers, plus every client connected through them. It polls the
Alta cloud (or an on-prem Alta Control controller) and folds in the realtime
presence feed, so devices and clients behave the way Home Assistant users
expect: entity per sensor, device cards, client trackers that go *away*
instead of disappearing.

Unofficial, not affiliated with, sponsored by, or endorsed by Alta Labs /
Alta Networks. The banner above is Alta Labs branding, shown solely to
identify what this integration connects to; it is provided by and for the
community and does not imply partnership. All integration code here is the
work of this project's contributors. It talks to the same controller the web
dashboard does; when the API moves, this needs updating like anything else
that leans on a vendor's interfaces.

## Features

- **Cloud or on-prem.** Sign in with your dashboard account against
  `manage.alta.inc`, or point the integration at an on-prem Alta Control
  controller (base URL + its local account). Both support reauth.
- **Site-aware.** The device hierarchy mirrors the controller: site →
  network devices → clients, all linked with `via_device`.
- **Presence that survives restarts.** Known clients persist across
  reloads; a client that drops off the network goes `Away` and keeps its
  device card. Optional retention window forgets clients unseen for N
  days (off by default).
- **Controls that make sense.** Per-port PoE switches only exist on
  ports that can carry power, per-port LED color selects (optional), and
  WiFi SSID on/off switches.
- **Firmware updates.** Every device gets an update entity with the
  available version from Alta's firmware server; install pushes the same
  message the dashboard's update button does.

### Entities

| Platform | What you get |
|----------|--------------|
| `sensor` | Status, uptime, firmware per device; connection, IP, signal strength, last seen, "connected via" per client; site totals (clients, SSIDs, VLANs, VPN devices, content filter) |
| `binary_sensor` | Connectivity per device |
| `device_tracker` | One tracker per known client, home/away |
| `switch` | WiFi SSIDs on/off; PoE per switch port |
| `select` | LED color per switch port (optional, on by default) |
| `update` | Firmware per device |

## Installation

### HACS

[![hacs-badge](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://github.com/hacs/integration)

1. Make sure [HACS](https://hacs.xyz) is installed.
2. Or one click — the button opens Home Assistant with the repository
   pre-filled:

   [![Open your Home Assistant instance and add this repository to your
   HACS.](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=MadDucks&repository=https%3A%2F%2Fgithub.com%2FMadDucks%2FAlta-Labs-Home-Assistant&category=Integration)

   (HACS → Integrations → ⋮ → Custom repositories)

   > **If the button doesn't work for you right now** (some users are hitting
   > a broken marketplace redirect), fall back to the manual path in step 3.
3. Repository: `https://github.com/MadDucks/Alta-Labs-Home-Assistant`, Category:
   `Integration`
4. Install **Alta Control** and restart Home Assistant when prompted.

### Manual

Copy `custom_components/alta_control/` from this repository into your
config's `custom_components/` directory and restart Home Assistant.

## Configuration

### Create a dashboard account for Home Assistant

Before pairing the integration, go to <https://manage.alta.inc> (or your
controller's web dashboard) and create a **dedicated Home Assistant user**
in your site — **Users → Add User** — with its own password. Don't reuse
your main account, and **you cannot sign in with Google at this time**:
the integration logs in with a Cognito username + password, so the account
needs a real password set. Scoping the integration to its own user also
means you can revoke just that user later without touching your dashboard
login.

1. **Settings → Devices & Services → Add Integration → Alta Control**
2. Choose **Alta Labs cloud** or **Local controller**:
   - *Cloud*: the dedicated dashboard user's email + password (and not
     Google login — that path isn't supported). The Cognito login is the
     same one `manage.alta.inc` uses.
   - *Local*: the controller's address (e.g. `https://192.168.1.1` — the
     self-signed certificate is accepted automatically) and the local
     account you created during controller setup.
3. Pick the site.

The refresh token dance handles Alta's Cognito rotation: when the token
comes back rejected, the integration re-runs the full login instead of
asking you to re-auth every time.

### Options

Settings → *Alta Control* → Configure:

| Option | Default | What it does |
|--------|---------|--------------|
| Poll interval | 300 s | REST poll cadence (10–600 s): site state, site list, SSIDs, filters. |
| Sites stats interval | 300 s | `sites/stats` poll cadence, floor 60 s — the one REST call that carries live client rows. While the cloud MQTT feed is connected the devices push these rows themselves and the REST call is skipped; the cadence only governs the fallback (broker down, or an on-prem controller which has no push feed). |
| Forget clients unseen for N days | 0 (never) | Drops away-clients whose last-seen is older than the window. |
| Per-port LED color selects | on | Turn it off to skip the one-select-per-port flood on big switches. |

## Troubleshooting

- **Diagnostics** (per-entry, heavily redacted: macs, IPs, names,
  credentials scrubbed).
- Client trackers need the **MQTT push** feed for realtime presence;
  without it, presence follows the REST poll (still correct, choppier).
  The push connection needs `paho-mqtt`, which ships with the
  integration. LZ4-compressed stats frames only parse if `lz4` is
  installed in the container; without it those frames are skipped
  quietly and presence falls back to the REST poll.
- Set your HA logger to `debug` for `custom_components.alta_control` to
  see poll and token detail (`configuration.yaml`):

```yaml
logger:
  default: warning
  logs:
    custom_components.alta_control: debug
```

## Developing

```bash
python -m venv .venv
. .venv/bin/activate
pip install homeassistant pytest-homeassistant-custom-component
python -m pytest
```

The unit suite (98 tests) runs on plain coordinator fakes — no live
controller needed. `docs/MQTT.md` documents the broker wire protocol and
the reconnect rules for anyone extending the push side.

## Trademarks

Alta Labs and the Alta mark are trademarks of Alta Networks. This project
uses the logo to identify the hardware it integrates with; that use is
neither sanctioned nor endorsed by Alta Networks. If you represent Alta
Networks and want the branding changed, open an issue.

## License

[MIT](LICENSE)
