"""Warns when one spot has more of your own transmitters than channels.

A spot is what one access point hears strongly. Your transmitters are your
access points and any hubs you name, such as a camera base station.
"""

import re
from typing import Any, Dict, List, Set

from core import wifi_channels
from core import wifi_findings
from core import wifi_recommend

# Channels that do not overlap: 2.4 GHz at 20 MHz, 5 GHz at 80 MHz.
CAPACITY = {"2.4": 3, "5": 2}
CAPACITY_5_WITH_DFS = 6


def _on(band: str, channel: int) -> bool:
    return channel <= 14 if band == "2.4" else channel >= 36


def _router(neighbor: Dict[str, Any]) -> Any:
    """Groups the several network names one radio broadcasts."""
    if neighbor.get("bssid"):
        return neighbor["bssid"][3:14]
    name = re.sub(r"[-_](IoT|Guest)$", "", neighbor.get("ssid", ""), flags=re.I)
    return neighbor["channel"], name


def _label(neighbor: Dict[str, Any], band: str,
           aps: List[Dict[str, Any]], listener: str) -> str:
    """Names a heard transmitter after your access point, when that is clear."""
    # An access point does not hear itself.
    radios = [r for r in wifi_findings.radios_of(aps) if r["band"] == band
              and r["channel"] == neighbor["channel"] and r["ap"] != listener]
    by_address = [r["ap"] for r in radios
                  if wifi_findings.same_device(neighbor.get("bssid"), r)]
    matches = by_address or [r["ap"] for r in radios]
    if len(matches) == 1:
        return matches[0]
    return neighbor.get("ssid") or neighbor.get("bssid", "unnamed")


def crowding_findings(aps: List[Dict[str, Any]], own: Set[str],
                      hubs: Set[str], allow_dfs: bool = False
                      ) -> List[Dict[str, str]]:
    """Counts your transmitters around each access point, per band.

    Args:
        aps: Access points with `radios`; a radio may carry `neighbors`.
        own: Your network names.
        hubs: Network names of your hubs, which also transmit.
        allow_dfs: Count the 5 GHz channels that need radar detection.

    Returns:
        At most one finding per band, for the most crowded spot.
    """
    found = []
    # A radio already on a radar-checked channel shows they can be used here.
    allow_dfs = allow_dfs or any(
        wifi_channels.is_dfs("5", [r["channel"]])
        for r in wifi_findings.radios_of(aps) if r["band"] == "5")
    for band, capacity in CAPACITY.items():
        if band == "5" and allow_dfs:
            capacity = CAPACITY_5_WITH_DFS
        spots = []
        for ap in aps:
            for radio in ap.get("radios", []):
                if radio["band"] != band or not radio.get("up", True):
                    continue
                mine: Dict[Any, str] = {}
                for n in radio.get("neighbors", []):
                    if (_on(band, n["channel"])
                            and n.get("ssid") in own | hubs
                            and wifi_recommend.strength(n)
                            >= wifi_recommend.STRONG):
                        hub = n["ssid"] in hubs
                        mine[_router(n)] = (f"hub {n['ssid']}" if hub else
                                            _label(n, band, aps, ap["name"]))
                names = sorted(set(mine.values()) - {ap["name"]})
                spots.append((len(names) + 1, ap["name"], names))
        crowded = sorted((s for s in spots if s[0] > capacity), reverse=True)
        if not crowded:
            continue
        count, where, names = crowded[0]
        routers = sum(any(r["band"] == band and r.get("up", True)
                          for r in ap.get("radios", [])) for ap in aps)
        found.append(wifi_findings.finding(
            wifi_findings.WARNING,
            f"Too many {band} GHz transmitters near {where}: {count} of yours, "
            f"{capacity} channels",
            f"{where} and, heard strongly there: {', '.join(names)}. In all, "
            f"{routers} of your access points use {band} GHz"
            + (f", plus {len(hubs)} hub(s)." if hubs and band == "2.4" else "."),
            f"Turn {band} GHz off on {count - capacity} of them, where another "
            "covers the same area."))
    return found
