"""Suggests a channel for each radio from the networks its access point hears.

It only suggests; nothing is changed. Each candidate channel is scored by the
networks that would overlap it, weighted by their strength. A network on the
same channel counts for less than one that overlaps partly, because radios on
the same channel take turns.
"""

import datetime
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from core import wifi_channels
from core import wifi_findings

SAME_CHANNEL_WEIGHT = 0.7
UNKNOWN_OWN_WEIGHT = 0.5
STRONG = 0.6
MARGIN = 0.3  # how much better a channel must score to be worth changing
MAX_AGE_DAYS = 7
LOSING_PERCENT = 2
_PLAN_5 = {20: (36, 40, 44, 48, 149, 153, 157, 161, 165),
           40: (36, 44, 149, 157), 80: (36, 149), 160: ()}
_DFS_5 = {20: (52, 56, 60, 64, 100, 104, 108, 112, 116),
          40: (52, 60, 100, 108), 80: (52, 100, 116), 160: (36, 100)}


def strength(neighbor: Dict[str, Any]) -> float:
    """Turns a percent or dBm reading into a number from 0 to 1."""
    if neighbor.get("signal_percent") is not None:
        value = neighbor["signal_percent"] / 100
    else:
        value = (neighbor.get("rssi_dbm", -90) + 90) / 60
    return min(max(value, 0.0), 1.0)


def usable(neighbors: Sequence[Dict[str, Any]], own: Set[str],
           today: datetime.date) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    """Drops your own networks and readings that are too old.

    Returns:
        The networks to score, and the newest date when every reading is too
        old to use.
    """
    cutoff = (today - datetime.timedelta(days=MAX_AGE_DAYS)).isoformat()
    fresh = [n for n in neighbors if (n.get("seen") or cutoff) >= cutoff]
    if neighbors and not fresh:
        return [], max(n["seen"] for n in neighbors)
    return [n for n in fresh if n.get("ssid") not in own], None


def _measured(radio: Dict[str, Any]) -> Tuple[str, str]:
    """Says whether a move is worth it, from what its devices lose.

    Returns:
        `try` when a device is losing data, otherwise `could`, and why.
    """
    checked = [d for d in radio.get("devices") or []
               if d["loss_percent"] is not None]
    if not checked:
        return "could", "its devices cannot be checked"
    losing = sum(d["loss_percent"] >= LOSING_PERCENT for d in checked)
    if not losing:
        return "could", "no device that answers ping is losing data"
    if losing == 1 and len(checked) > 1:
        return "try", (f"1 of {len(checked)} devices is losing data, so the "
                       "cause may be that device")
    return "try", f"{losing} of {len(checked)} devices are losing data"


def _overlaps(band: str, mine: Tuple[int, int],
              other: Tuple[int, int]) -> float:
    kind = wifi_channels.overlap(band, mine, other)
    if not kind:
        return 0.0
    return SAME_CHANNEL_WEIGHT if kind == "co-channel" else 1.0


def _score(radio: Dict[str, Any], option: Tuple[int, int],
           heard: List[Dict[str, Any]],
           others: List[Dict[str, Any]]) -> Tuple[float, str]:
    """Returns the cost of one channel and what is behind it."""
    band, cost, networks, strong = radio["band"], 0.0, 0, 0
    for n in heard:
        width = n.get("width") or 20
        if not _is_on(band, n["channel"]):
            continue
        weight = _overlaps(band, option, (n["channel"], width))
        if weight:
            cost += weight * strength(n)
            networks += 1
            strong += strength(n) >= STRONG
    shared = []
    for other in others:
        weight = _overlaps(band, option, other["planned"])
        if weight:
            heard_at = [strength(n) for n in radio.get("neighbors", [])
                        if wifi_findings.same_device(n.get("bssid"), other)]
            cost += weight * max(heard_at, default=UNKNOWN_OWN_WEIGHT)
            shared.append(other["ap"])
    text = []
    if heard:
        text.append(f"{networks} other network(s) overlap, {strong} strong")
    if shared:
        text.append(f"shares with {', '.join(shared)}")
    return cost, "; ".join(text) or "nothing known overlaps"


def _is_on(band: str, channel: int) -> bool:
    return channel <= 14 if band == "2.4" else channel >= 36


def recommend(aps: List[Dict[str, Any]], own: Set[str], allow_dfs: bool = False,
              today: Optional[datetime.date] = None) -> List[Dict[str, Any]]:
    """Suggests a channel for every 2.4 and 5 GHz radio with a known width.

    Args:
        aps: Access points with `radios`; a radio may carry `neighbors`.
        own: Names of your networks, left out of the neighbor count.
        allow_dfs: Also suggest channels that need radar detection.
        today: Date used to judge how old neighbor readings are.

    Returns:
        `{ap, band, current, suggested, change, level, reason, data, why}`,
        where level is `try`, `could`, `keep` or `unknown`, and change is True
        only for `try` per radio. The
        width is never changed.
    """
    today = today or datetime.date.today()
    radios = [dict(r, ap=ap["name"], ap_mac=ap.get("mac")) for ap in aps
              for r in ap.get("radios", [])
              if r.get("up", True) and r.get("width") and r["band"] != "6"]
    for r in radios:
        r["planned"] = (r["channel"], r["width"])
        r["heard"], r["stale"] = usable(r.get("neighbors", []), own, today)

    result = []
    # Radios that hear the most go first; each later one sees their new channel.
    for r in sorted(radios, key=lambda x: (-len(x["heard"]), x["ap"])):
        others = [o for o in radios
                  if o is not r and o["band"] == r["band"]
                  and o["ap"] != r["ap"]]
        current = (r["channel"], r["width"])
        if not r["heard"]:
            # Nothing is known about its surroundings, so suggest nothing.
            why = (f"its neighbor list is too old (newest {r['stale']})"
                   if r["stale"] else "it has no neighbor list")
            result.append({
                "ap": r["ap"], "band": r["band"],
                "current": f"{r['channel']} @ {r['width']}",
                "suggested": "-", "change": False, "level": "unknown",
                "reason": f"No suggestion: {why}.", "data": why,
                "why": "nothing is known about what it hears"})
            continue
        if r["band"] == "2.4":
            channels = wifi_channels.NON_OVERLAPPING_2G
        else:
            channels = _PLAN_5.get(r["width"], ())
            if allow_dfs:
                channels += _DFS_5.get(r["width"], ())
        scores = {(c, r["width"]): _score(r, (c, r["width"]), r["heard"],
                                          others)
                  for c in (*channels, r["channel"])}
        best = min(scores, key=lambda o: (scores[o][0], o != current))
        if scores[current][0] - scores[best][0] < MARGIN:
            best = current
        r["planned"] = best
        data = f"{len(r['heard'])} other network(s) heard"
        if best != current:
            level, why = _measured(r)
            reason = (f"Channel {best[0]}: {scores[best][1]}. Channel "
                      f"{current[0]} now: {scores[current][1]}. "
                      f"{why[0].upper()}{why[1:]}.")
        else:
            level, why = "keep", "no other channel is clearly better"
            reason = (f"Keep channel {current[0]}: {why} "
                      f"({scores[current][1]}).")
        result.append({
            "ap": r["ap"], "band": r["band"],
            "current": f"{r['channel']} @ {r['width']}",
            "suggested": f"{best[0]} @ {best[1]}", "change": level == "try",
            "level": level, "reason": reason, "data": data,
            "why": why})
    return result
