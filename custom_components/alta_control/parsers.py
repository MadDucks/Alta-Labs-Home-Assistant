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
the blob — that's the physical radio link, always authoritative.

Wired clients live in wired[]... but every *forwarding* device reports
what its port tables learned, not just what physically hangs off it: a
wired client behind a downstream switch ALSO shows up in the upstream
switch's wired[] on the port toward that switch (an iPhone on an AP shows
up on the AP's switch port with a wired row; a NAS behind a daisy-chained
switch shows up in the router's wired[] too — on real sites the same
client is claimed by many devices). The server's blob order varies per
poll, so attributing "first sighting wins" made the same client flip
between its access port and every upstream device's downlink port,
poll after poll — "Connected via" looked like the client was moving.

So wired sightings are tiered against the site's own topology, which the
same payload lets us build (a wired row whose mac IS another known device
marks that port as an inter-device link):

- direct: the row's port is NOT one this device uses to reach another
  Alta device, and the row isn't flagged `uplink` — the physical access
  port. Authoritative.
- indirect: everything else — a forwarding view from an upper device.
  Never authoritative: it only claims a client nothing direct has seen,
  and comes tagged `_via_direct: False` so the coordinator keeps the client's
  last-known attribution instead of flapping.

Tier order: direct wired > wireless > indirect wired. A direct row
upgrades wireless (a genuine dual-homed client really is plugged in);
wireless beats an indirect row (the phone's leaked wired sighting must
not steal it from the AP). Equal tiers keep the earlier sighting, except
two direct rows on the same parent where the fresher ts wins (a port move
inside the 60s window).

Blobs are iterated in device-mac order so responses whose device order
differs converge on the same winner.
"""

from __future__ import annotations

from .const import normalize_mac


def _device_ids(devices) -> set[str]:
    """Normalized macs of the site's Alta devices."""
    device_ids: set[str] = set()
    for device in devices or []:
        norm = normalize_mac(device.get("id"))
        if norm:
            device_ids.add(norm)
    return device_ids


def _blobs_in_device_order(stats) -> list:
    """(id, blob) pairs sorted by the blob's device mac, so equal-tier
    sightings pick the same winner no matter how the server ordered the
    response."""
    blobs = [
        (blob.get("id"), blob)
        for blob in stats.values() if isinstance(blob, dict) and blob.get("id")
    ]
    return sorted(blobs, key=lambda pair: normalize_mac(pair[0]) or str(pair[0]))


def edge_ports_from_stats(
    stats: dict | None,
    devices: list[dict] | None = None,
) -> dict[str, set[int]]:
    """Port numbers per device that connect it to another known Alta device.

    From the same per-device blobs: a wired[] row whose mac is another
    device in `devices` marks that port as an inter-device link (uplink or
    downlink, LAG members get their own entries). Wired client rows on
    such ports are forwarding views into other devices — the access device
    is somewhere downstream — so they can't be the physical access port.

    Returns {normalized_device_mac: set(ports)}.
    """
    device_ids = _device_ids(devices)
    edges: dict[str, set[int]] = {}
    for blob_id, blob in _blobs_in_device_order(stats if isinstance(stats, dict) else {}):
        dev = normalize_mac(blob_id)
        if not dev:
            continue
        for hist in blob.get("historical") or []:
            if not isinstance(hist, dict):
                continue
            for w in hist.get("wired") or []:
                if not isinstance(w, dict):
                    continue
                peer = normalize_mac(w.get("id") or w.get("mac"))
                if peer not in device_ids:
                    continue
                try:
                    port = int(w.get("p"))
                except (TypeError, ValueError):
                    continue
                edges.setdefault(dev, set()).add(port)
    return edges


def extract_clients_from_stats(
    stats: dict | None,
    devices: list[dict] | None = None,
) -> list[dict]:
    """Live clients from the /sites/stats response.

    Returns a list of client dicts keyed like the /site/state config rows:
    id = mac (flat, lowercase), plus name/ip/wired and _parent_device_id
    (the mac of the ap/switch the client hangs off), `_port` for wired
    rows, and `_via_direct` (False only for forwarding-only sightings —
    the coordinator uses it to keep the last real attribution instead of
    flapping).
    """
    if not isinstance(stats, dict):
        return []

    device_ids = _device_ids(devices)
    edges = edge_ports_from_stats(stats, devices)

    clients: dict[str, dict] = {}
    # per-mac bookkeeping that never leaks into the returned rows
    meta: dict[str, dict] = {}  # mac -> {"tier": int, "ts": raw}

    def _tier(wireless: bool, direct: bool) -> int:
        if wireless:
            return 2
        return 3 if direct else 1

    def _note(blob_id: str, entry: dict, wireless: bool, ts) -> None:
        mac = normalize_mac(entry.get("id") or entry.get("mac"))
        if not mac or mac in device_ids:
            return
        blob_dev = normalize_mac(blob_id) or blob_id
        is_wired = not wireless
        if is_wired:
            try:
                port = int(entry.get("p"))
            except (TypeError, ValueError):
                port = None
            # a wired row on a port that reaches another known device is a
            # forwarding view; rows flagged uplink are the same story
            direct = (port is None or port not in edges.get(blob_dev, set())) and not entry.get("uplink")
        else:
            port = None  # stas rows carry no port
            direct = True
        tier = _tier(wireless, direct)

        current = clients.get(mac)
        current_meta = meta.get(mac)

        if current is not None and current_meta is not None and tier < current_meta["tier"]:
            # a weaker sighting never downgrades a stronger one; it can
            # still fill holes for the winner's display
            if entry.get("ip") and not current.get("ip"):
                current["ip"] = entry["ip"]
            if wireless and entry.get("sig") and not current.get("_sig"):
                current["_sig"] = entry["sig"]
            return

        if current is not None and current_meta is not None and tier == current_meta["tier"]:
            if wireless:
                # keep the earlier wireless sighting unless it lacked an ip
                # and the new one has one (a losing row fills the gap)
                if current.get("ip") or not entry.get("ip"):
                    return
            else:
                parent = current.get("_parent_device_id")
                cur_ts = current_meta.get("ts")
                if parent == blob_dev:
                    # same parent, the port may have moved inside the window:
                    # keep whichever sighting is fresher (ties keep first)
                    if _ts_sort(ts) <= _ts_sort(cur_ts):
                        return
                else:
                    # equal-tier wired rows on different devices = a
                    # dual-homed client; keep the earlier claim, deterministic
                    # thanks to the device-ordered blob walk
                    return

        prev = current or {}
        merged = dict(prev)
        merged.update(
            {
                "id": mac,
                "name": entry.get("name") or prev.get("name"),
                "ip": entry.get("ip") or prev.get("ip"),
                "wired": not wireless,
                "_parent_device_id": blob_dev,
                # a wireless sighting retires any port a leaked wired row
                # had set — stas rows carry no port
                "_port": port if not wireless else None,
                # signal is a radio reading: a wired sighting retires the
                # stale one a former-wireless row kept, so a port-hung
                # client stops advertising a signal strength it no longer
                # measures
                "_sig": entry.get("sig") if wireless else None,
                "_disconnected": False,
                "_via_direct": direct or wireless,
            }
        )
        # a losing row that still carries an ip (e.g. the wifi side of a
        # dual-homed box) fills the gap for the winning wired one.
        # note: the canonical key is `_sig`, not `sig` (see merged above).
        for k, dst in (("ip", "ip"), ("sig", "_sig")):
            v = entry.get(k)
            if v and not merged.get(dst):
                merged[dst] = v
        merged = {k: v for k, v in merged.items() if v is not None}
        clients[mac] = merged
        meta[mac] = {"tier": tier, "ts": ts}

    for blob_id, blob in _blobs_in_device_order(stats):
        for hist in blob.get("historical") or []:
            if not isinstance(hist, dict):
                continue
            hist_ts = hist.get("ts")
            for vap in hist.get("vaps") or []:
                for sta in vap.get("stas") or []:
                    if isinstance(sta, dict):
                        _note(blob_id, sta, wireless=True, ts=sta.get("timestamp") or hist_ts)
            for w in hist.get("wired") or []:
                if isinstance(w, dict):
                    _note(blob_id, w, wireless=False, ts=w.get("timestamp") or hist_ts)

    return list(clients.values())


def _ts_sort(ts) -> float:
    """Total-order sort key for raw ts values: numeric if possible,
    anything else after every number (missing ts keeps its first row)."""
    if isinstance(ts, (int, float)):
        return float(ts)
    if isinstance(ts, str):
        try:
            return float(ts)
        except ValueError:
            pass
    return float("inf")