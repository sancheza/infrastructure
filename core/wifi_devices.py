"""Checks whether each device on the ASUS radios is losing data.

A radio's failed-send count does not say whether anything is lost, so every
device is pinged directly. The load is light (about 0.2 Mbps for 15 seconds):
a heavy load overruns slow devices and shows loss that normal use does not.
"""

import concurrent.futures
from typing import Any, Callable, Dict, List, Optional

from core import wifi_spot

STREAMS, PINGS, GAP, SIZE = 2, 150, 0.1, 1400
AT_ONCE = 4
Ping = Callable[[str], Dict[str, Any]]


def load_ping(host: str) -> Dict[str, Any]:
    """Sends about 300 full-size pings and adds up the results.

    Returns:
        `{received, loss_percent}`; received is 0 for a host that ignores ping.
    """
    if not wifi_spot.ping(host, 3, 0.2).get("received"):
        return {"received": 0, "loss_percent": None}
    with concurrent.futures.ThreadPoolExecutor(STREAMS) as pool:
        results = list(pool.map(
            lambda _: wifi_spot.ping(host, PINGS, GAP, size=SIZE),
            range(STREAMS)))
    sent = sum(r["sent"] for r in results)
    received = sum(r["received"] for r in results)
    return {"received": received,
            "loss_percent": round(100.0 * (sent - received) / sent, 1)
            if sent else None}


def check(aps: List[Dict[str, Any]], addresses: Dict[str, str],
          reservations: Dict[str, Any], skip: str = "",
          ping: Optional[Ping] = None) -> None:
    """Adds `devices` to every radio that has a list of connected stations.

    Args:
        aps: Access points with `radios` and `stations`.
        addresses: MAC to IP for devices this computer has seen.
        reservations: MAC to `(ip, name)`.
        skip: This computer's own MAC.
        ping: Replaces `load_ping` in tests.
    """
    ping = ping or load_ping
    wanted = []
    for ap in aps:
        for radio in ap.get("radios", []):
            stations = [s for s in ap.get("stations", [])
                        if s.get("band") == radio["band"] and s["mac"] != skip]
            if not stations:
                continue
            radio["devices"] = []
            for station in stations:
                reserved = reservations.get(station["mac"], (None, None))
                device = {
                    "mac": station["mac"], "name": reserved[1],
                    "ip": addresses.get(station["mac"]) or reserved[0],
                    "signal_dbm": station.get("rssi_dbm"),
                    "speed_mbps": station.get("ap_tx_mbps"),
                    "loss_percent": None,
                }
                radio["devices"].append(device)
                if device["ip"]:
                    wanted.append(device)

    def one(device: Dict[str, Any]) -> None:
        result = ping(device["ip"])
        # A device that never answers may simply ignore ping.
        if result.get("received"):
            device["loss_percent"] = result["loss_percent"]

    with concurrent.futures.ThreadPoolExecutor(AT_ONCE) as pool:
        list(pool.map(one, wanted))
