"""Checks whether the devices on a failing radio are really losing data.

A radio's failed-send count does not say whether anything is lost, so each
device on such a radio is pinged.
"""

import concurrent.futures
from typing import Any, Callable, Dict, List, Optional

from core import wifi_spot

PINGS, GAP = 50, 0.2
Ping = Callable[[str, int, float], Dict[str, Any]]


def check(aps: List[Dict[str, Any]], addresses: Dict[str, str],
          reservations: Dict[str, Any], threshold: float,
          ping: Optional[Ping] = None) -> None:
    """Adds `devices` to every radio whose current failure share is high.

    Args:
        aps: Access points with `radios` and `stations`.
        addresses: MAC to IP for devices this computer has seen.
        reservations: MAC to `(ip, name)`.
        threshold: Failed percent that makes a radio worth checking.
        ping: Replaces `wifi_spot.ping` in tests.
    """
    ping = ping or wifi_spot.ping
    wanted = []
    for ap in aps:
        for radio in ap.get("radios", []):
            if (radio.get("tx_error_percent") or 0) < threshold:
                continue
            radio["devices"] = []
            for station in ap.get("stations", []):
                if station.get("band") != radio["band"]:
                    continue
                reserved = reservations.get(station["mac"], (None, None))
                device = {
                    "mac": station["mac"], "name": reserved[1],
                    "ip": addresses.get(station["mac"]) or reserved[0],
                    "loss_percent": None,
                }
                radio["devices"].append(device)
                if device["ip"]:
                    wanted.append(device)

    def one(device: Dict[str, Any]) -> None:
        result = ping(device["ip"], PINGS, GAP)
        # A device that never answers may simply ignore ping.
        if result.get("received"):
            device["loss_percent"] = result["loss_percent"]

    with concurrent.futures.ThreadPoolExecutor(16) as pool:
        list(pool.map(one, wanted))
