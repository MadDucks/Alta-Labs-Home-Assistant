"""Parse /sites/stats into a live client list with parent links and IPs.

The stats payload is per-device (keyed by an opaque mid, but each blob
carries its own device id) and holds a 60s historical window per device:

    {"<mid>": {"id": "<device mac>", "historical": [{
        "ts": ...,
        "vaps": [{"ssid": ..., "stas": [{"id": <mac>, "name": ..., "ip": ...}]}],
        "wired": [{"id": <mac>, "p": <port>, "ip": ..., "uplink": true?}],
        "ports": {"0": {"tx": ..., "rx": ...}},
    }]}}

Wireless clients live in vaps[].stas[], their parent is the AP that owns
the blob. Wired clients live in wired[], their parent is the switch.
`uplink` entries are the inter-device backbone links — their MAC belongs
to another Alta box, so they're not clients.
"""

from __future__ import annotations

from .const import normalize_mac


def extract_clients_from_stats(
    stats: dict | None,
    devices: list[dict] | None = None,
) -> list[dict]:
    """Live clients from the /sites/stats response.

    Returns a list of client dicts keyed like the /site/state config rows:
    id = mac (flat, lowercase), plus name/ip/wired and _parent_device_id
    (the mac of the ap/switch the client hangs off).
    """
    if not isinstance(stats, dict):
        return []

    # device ids (normalized) so we can skip uplinks/lldp neighbors that
    # are really alta boxes, not clients
    device_ids: set[str] = set()
    for device in devices or []:
        norm = normalize_mac(device.get("id"))
        if norm:
            device_ids.add(norm)

    clients: dict[str, dict] = {}

    def _note(mid_mac: str, blob_id: str, entry: dict, wireless: bool) -> None:
        mac = normalize_mac(entry.get("id") or entry.get("mac"))
        if not mac:
            return
        # alta boxes show up in wired[] (uplinks) and lldp neighs; not clients
        if mac in device_ids:
            return
        parent = normalize_mac(blob_id) or blob_id
        current = clients.get(mac)
        is_wired = not wireless
        # The physical link is the authoritative signal, not IP presence:
        # a dual-homed client (e.g. MacBookPro with wifi up under a
        # hard-wired NIC) appears in BOTH wired[] and vaps[].stas[].
        # Once seen wired, keep wired — a wired sighting always upgrades,
        # a wireless sighting never downgrades.
        should_note = current is None or (
            is_wired and not current.get("wired")
        ) or (
            not is_wired
            and not current.get("wired")
            and bool(entry.get("ip"))
            and not current.get("ip")
        )
        if should_note:
            prev = current or {}
            merged = dict(prev)
            merged.update(
                {
                    "id": mac,
                    "name": entry.get("name") or prev.get("name"),
                    "ip": entry.get("ip") or prev.get("ip"),
                    "wired": not wireless,
                    "_parent_device_id": parent,
                    "_port": entry.get("p") if not wireless else prev.get("_port"),
                    "_sig": entry.get("sig") if wireless else prev.get("_sig"),
                    "_disconnected": False,
                }
            )
            # a losing row that still carries an ip (e.g. the wifi side of a
            # dual-homed box) fills the gap for the winning wired one
            for k in ("ip", "sig"):
                v = entry.get(k)
                if v and not merged.get(k):
                    merged[k] = v
            merged = {k: v for k, v in merged.items() if v is not None}
            clients[mac] = merged
        elif current is not None and entry.get("ip") and not current.get("ip"):
            # wired status already locked in; just borrow the ip
            current["ip"] = entry["ip"]

    for mid, blob in stats.items():
        if not isinstance(blob, dict):
            continue
        blob_id = blob.get("id")
        if not blob_id:
            continue
        for hist in blob.get("historical") or []:
            if not isinstance(hist, dict):
                continue
            for vap in hist.get("vaps") or []:
                for sta in vap.get("stas") or []:
                    if isinstance(sta, dict):
                        _note(mid, blob_id, sta, wireless=True)
            for w in hist.get("wired") or []:
                if isinstance(w, dict):
                    _note(mid, blob_id, w, wireless=False)

    return list(clients.values())