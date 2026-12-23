"""Checks whether the devices on a failing radio are really losing data.

A radio's failed-send count does not say whether anything is lost, so each
device on such a radio is sent about 1,000 full-size pings in ten seconds. A
few small pings do not show loss that appears under load.
"""

import concurrent.futures
from typing import Any, Callable, Dict, List, Optional

from core import wifi_spot

STREAMS, PINGS, GAP, SIZE = 10, 100, 0.1, 1400
Ping = Callable[[str], Dict[str, Any]]


def load_ping(host: str) -> Dict[str, Any]:
    """Sends full-size pings in parallel streams and adds up the results.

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
          reservations: Dict[str, Any], threshold: float,
          ping: Optional[Ping] = None) -> None:
    """Adds `devices` to every radio whose current failure share is high.

    Args:
        aps: Access points with `radios` and `stations`.
        addresses: MAC to IP for devices this computer has seen.
        reservations: MAC to `(ip, name)`.
        threshold: Failed percent that makes a radio worth checking.
        ping: Replaces `load_ping` in tests.
    """
    ping = ping or load_ping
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
        result = ping(device["ip"])
        # A device that never answers may simply ignore ping.
        if result.get("received"):
            device["loss_percent"] = result["loss_percent"]

    # One device at a time, so the test traffic does not compete with itself.
    for device in wanted:
        one(device)
