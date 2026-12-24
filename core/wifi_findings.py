"""Turns collected Wi-Fi facts into ranked findings and channel suggestions."""

import itertools
from typing import Any, Dict, List, Optional, Set, Tuple

from core import wifi_channels
from core import wifi_client

CRITICAL, WARNING, INFO = "Critical", "Warning", "Info"
ORDER = {CRITICAL: 0, WARNING: 1, INFO: 2}
CCA_WARN, CCA_CRITICAL = 50, 70
PER_WARN, PER_CRITICAL = 10, 25
MIN_PACKETS = 100
LOSING_PERCENT = 2  # wired and 5 GHz devices lose about none
BADLY_LOSING_PERCENT = 10
WEAKER_BY_DB = 8
HOP_WINDOW_S = 3600
RESTART_DEVICES = 3  # this many at once means the radio itself restarted
RECENT_RESTART_S = 86400
STRONG_RSSI = -65
STRONG_NEIGHBOR_PERCENT = 60
COLLAPSED_RX_MBPS, FAST_TX_MBPS = 12, 100


def finding(severity: str, title: str, detail: str,
            action: str = "") -> Dict[str, str]:
    """Builds one finding."""
    return {"severity": severity, "title": title, "detail": detail,
            "action": action}


def level(value: float, warn: float, critical: float) -> Optional[str]:
    """Returns the severity a measurement reaches, or None."""
    if value >= critical:
        return CRITICAL
    return WARNING if value >= warn else None


def measure(before: Dict[str, int], after: Dict[str, int],
            seconds: float) -> Optional[Dict[str, Any]]:
    """Counts failed packets between two counter readings.

    Returns:
        `{sent, failed, seconds, percent}`, where percent is None when too few
        packets were sent to judge; None when the counters are unusable.
    """
    try:
        ok = after["tx_ok"] - before["tx_ok"]
        failed = after["tx_fail"] - before["tx_fail"]
    except KeyError:
        return None
    if ok < 0 or failed < 0:
        return None
    sent = ok + failed
    return {"sent": sent, "failed": failed, "seconds": round(seconds),
            "percent": round(100.0 * failed / sent, 1)
            if sent >= MIN_PACKETS else None}


def average_percent(radio: Dict[str, Any]) -> Optional[float]:
    """Failed share of packets since the access point started."""
    counters = radio.get("counters") or {}
    total = counters.get("tx_ok", 0) + counters.get("tx_fail", 0)
    if not total:
        return None
    return round(100.0 * counters.get("tx_fail", 0) / total, 1)


def radios_of(aps: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Flattens the active radios of every access point."""
    return [{**radio, "ap": ap["name"], "ap_mac": ap.get("mac")} for ap in aps
            for radio in ap.get("radios", []) if radio.get("up", True)]


def same_device(bssid: Optional[str], radio: Dict[str, Any]) -> bool:
    """Reports whether a scanned radio address belongs to this access point.

    A router's radio addresses usually differ from its network address only in
    the last part, which is how a router without a readable address is found.
    """
    if not bssid:
        return False
    if radio.get("bssid"):
        return bssid == radio["bssid"]
    mac = radio.get("ap_mac")
    return bool(mac) and bssid[:14] == mac[:14]


def _heard(a: Dict[str, Any], b: Dict[str, Any]) -> Optional[int]:
    """Signal percent at which either radio hears the other, or None."""
    levels = [n["signal_percent"] for x, y in ((a, b), (b, a))
              for n in x.get("neighbors", [])
              if same_device(n.get("bssid"), y)]
    return max(levels) if levels else None


def verdict(a: Dict[str, Any], b: Dict[str, Any],
            plan: List[Dict[str, Any]]) -> Tuple[bool, str]:
    """Says what to do about two overlapping radios, matching the channel plan.

    Returns:
        Whether a change is suggested, and the advice.
    """
    entries = [p for r in (a, b) for p in plan
               if p["ap"] == r["ap"] and p["band"] == r["band"]
               and p["current"] == f"{r['channel']} @ {r['width']}"]
    for p in entries:
        if p["change"]:
            return True, (f"Try {p['ap']} on channel "
                          f"{p['suggested'].split()[0]}; see the Channel plan "
                          "tab.")
    for p in entries:
        if p.get("level") == "could":
            return False, (f"Optional: you could try {p['ap']} on channel "
                           f"{p['suggested'].split()[0]}; {p['why']}.")
    reasons = "; ".join(f"{p['ap']}: {p['why']}" for p in entries)
    return False, f"Leave it as it is. {reasons}." if reasons else (
        "Leave it unless you see problems.")


def channel_findings(aps: List[Dict[str, Any]],
                     plan: Optional[List[Dict[str, Any]]] = None
                     ) -> List[Dict[str, str]]:
    """Checks the channel plan across every access point.

    Args:
        aps: Access points with their radios.
        plan: The channel suggestions. An overlap is a warning only when the
            plan suggests a change; without a plan, proximity alone decides.
    """
    found = []
    radios = radios_of(aps)
    for r in radios:
        label = f"{r['ap']} {r['band']} GHz"
        if r.get("auto"):
            found.append(finding(
                INFO, f"{label}: channel is set to Auto",
                f"Currently channel {r['channel']}; it can move on its own.",
                "Set a fixed channel if you want it to stay put."))
        if r["band"] == "2.4":
            if r["channel"] not in wifi_channels.NON_OVERLAPPING_2G:
                found.append(finding(
                    WARNING, f"{label}: channel {r['channel']}",
                    "Only 1, 6 and 11 avoid overlapping each other.",
                    "Move to 1, 6 or 11."))
            if (r.get("width") or 20) >= 40:
                found.append(finding(
                    WARNING, f"{label}: {r['width']} MHz wide",
                    "A wide 2.4 GHz channel covers most of the band.",
                    "Set the width to 20 MHz."))
    for a, b in itertools.combinations(radios, 2):
        if a["ap"] == b["ap"] or a["band"] != b["band"]:
            continue
        if not a.get("width") or not b.get("width"):
            continue
        kind = wifi_channels.overlap(
            a["band"], (a["channel"], a["width"]), (b["channel"], b["width"]))
        if not kind:
            continue
        heard = _heard(a, b)
        # Without knowing that the radios hear each other, this is only a note.
        severity = (INFO if heard is None else
                    CRITICAL if heard >= STRONG_NEIGHBOR_PERCENT else WARNING)
        proximity = (f"They hear each other at {heard}%." if heard is not None
                     else "How well they hear each other is not known.")
        action = "See the channel suggestions."
        if plan is not None:
            change, action = verdict(a, b, plan)
            # Crowding is a prediction, so it never ranks as Critical.
            severity = WARNING if change else INFO
        found.append(finding(
            severity,
            f"{a['band']} GHz {kind} overlap: {a['ap']} and {b['ap']}",
            f"{a['ap']} ch {a['channel']} @ {a['width']} MHz, {b['ap']} ch "
            f"{b['channel']} @ {b['width']} MHz. {proximity}",
            action))
    return found


def duplicate_findings(aps: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    """Finds extra or unbridged wireless interfaces on each access point."""
    found = []
    for ap in aps:
        interfaces = ap.get("interfaces", [])
        groups: Dict[Any, List[str]] = {}
        for item in interfaces:
            if item.get("up") and item.get("bssid"):
                band = "5" if item["name"].startswith("rai") else "2.4"
                groups.setdefault((item["ssid"], band), []).append(item["name"])
                if not item.get("bridged"):
                    found.append(finding(
                        WARNING, f"{ap['name']}: {item['name']} is not bridged",
                        f"It broadcasts {item['ssid']} but is not in the "
                        "network bridge, so clients on it get no network.",
                        "Turn that interface off or check the operating mode."))
        for (ssid, band), names in groups.items():
            if len(names) > 1:
                found.append(finding(
                    CRITICAL, f"{ap['name']}: duplicate {band} GHz broadcast",
                    f"{', '.join(names)} all broadcast {ssid}.",
                    "Turn off the leftover guest or mesh interface."))
        main = {(i["ssid"], i["name"].startswith("rai")) for i in interfaces
                if i["name"] in ("ra0", "rai0")}
        idle = [i["name"] for i in interfaces
                if i["name"] not in ("ra0", "rai0") and not i.get("up")
                and i.get("bssid")
                and (i["ssid"], i["name"].startswith("rai")) in main]
        if idle:
            found.append(finding(
                INFO, f"{ap['name']}: spare interface named like the main one",
                f"{', '.join(idle)} is configured but switched off."))
    return found


def radio_findings(aps: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    """Checks failed packets and air time on each radio.

    Only a current measurement can raise a warning. A high average with no
    current problem is reported as information.
    """
    found = []
    for r in radios_of(aps):
        label = f"{r['ap']} {r['band']} GHz"
        now, average = r.get("tx_now"), average_percent(r)
        history = ("" if average is None else
                   f" Average since the access point started: {average}%.")
        percent = now["percent"] if now else None
        severity = level(percent or 0, PER_WARN, PER_CRITICAL)
        devices = r.get("devices") or []
        found += losing_findings(label, devices)
        checked = [d for d in devices if d["loss_percent"] is not None]
        if severity and checked:
            if not any(d["loss_percent"] >= LOSING_PERCENT for d in checked):
                found.append(finding(
                    INFO, f"{label}: {percent}% failed sends, but no data lost",
                    f"All {len(checked)} device(s) that answer ping lost under "
                    f"{LOSING_PERCENT}%.{history}",
                    "Nothing to do unless something on this network stalls."))
        elif severity:
            found.append(finding(
                severity, f"{label}: {percent}% of packets failing now",
                f"{now['failed']} of {now['sent']} failed in "
                f"{now['seconds']} seconds.{history}",
                "Look for interference or an overlapping network."))
        elif (average or 0) >= PER_WARN:
            if percent is not None:
                title = f"{label}: fine now ({percent}% failed)"
                detail = f"Measured over {now['seconds']} seconds.{history}"
            else:
                title = f"{label}: not enough traffic to judge now"
                detail = ((f"Only {now['sent']} packets in {now['seconds']} "
                           "seconds." if now else "Not measured.") + history)
            found.append(finding(INFO, title, detail,
                                 "Run a spot test while using this network."))
        cca = r.get("cca_percent")
        severity = level(cca or 0, CCA_WARN, CCA_CRITICAL)
        if severity:
            found.append(finding(severity, f"{label}: channel busy {cca}%",
                                 "Air time is crowded.", "Change channel."))
    return found


def losing_findings(label: str, devices: List[Dict[str, Any]]
                    ) -> List[Dict[str, str]]:
    """One finding per device that loses data, with what is known about it."""
    found = []
    for d in devices:
        loss = d["loss_percent"]
        if loss is None or loss < LOSING_PERCENT:
            continue
        others = sorted(o["signal_dbm"] for o in devices
                        if o is not d and o.get("signal_dbm") is not None)
        facts, weak = [], False
        if d.get("signal_dbm") is not None:
            facts.append(f"signal {d['signal_dbm']} dBm")
            if others:
                middle = others[len(others) // 2]
                weak = d["signal_dbm"] <= middle - WEAKER_BY_DB
                facts.append(f"others here {middle} dBm")
        if d.get("speed_mbps") is not None:
            facts.append(f"last send speed {d['speed_mbps']} Mbps")
        fine = sum(1 for o in devices if o is not d
                   and o["loss_percent"] is not None
                   and o["loss_percent"] < LOSING_PERCENT)
        where = (f" {fine} other device(s) on this radio are fine, which points "
                 "to this device or where it sits." if fine else "")
        action = ("Its signal is weaker than the others: use a network cable or "
                  "a better Wi-Fi adapter, or bring an access point nearer."
                  if weak else
                  "Restart it, and use a network cable if it has a port.")
        found.append(finding(
            CRITICAL if loss >= BADLY_LOSING_PERCENT else WARNING,
            f"{d['name'] or d['mac']} is losing data ({loss}%)",
            f"On {label}; {', '.join(facts)}.{where}", action))
    return found


def _radio_restarts(aps: List[Dict[str, Any]]) -> List[float]:
    """Ages at which several devices joined or left one access point at once."""
    times = []
    for ap in aps:
        events = ap.get("events", [])
        times += [e["age_s"] for e in events if len({
            o["mac"] for o in events if abs(o["age_s"] - e["age_s"]) <= 10
        }) >= RESTART_DEVICES]
    return times


def hop_findings(aps: List[Dict[str, Any]],
                 names: Dict[str, Any]) -> List[Dict[str, str]]:
    """Finds devices that moved back and forth between access points."""
    restarts = _radio_restarts(aps)
    seen: Dict[str, List[Any]] = {}
    for ap in aps:
        for event in ap.get("events", []):
            # A radio restart or channel change pushes every device off.
            if event["age_s"] <= HOP_WINDOW_S and not any(
                    abs(event["age_s"] - at) <= 60 for at in restarts):
                seen.setdefault(event["mac"], []).append(
                    (-event["age_s"], event["joined"], ap["name"]))
    found = []
    for mac, events in sorted(seen.items()):
        events.sort()
        # Where it was: joins, plus a leave that happened before any join.
        places = [p for i, (_, joined, p) in enumerate(events) if joined or not i]
        moves = sum(a != b for a, b in zip(places, places[1:]))
        if moves < 2:
            continue
        name = names.get(mac, (None, mac))[1]
        found.append(finding(
            WARNING, f"{name} keeps switching access points",
            f"It moved {moves} times in the last hour between "
            f"{' and '.join(sorted(set(places)))}. Each move cuts its "
            "connection.",
            "If it stays in one place, block it in one access point's wireless "
            "MAC filter so it stays on the other."))
    return found


def restart_findings(aps: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    """Notes access points that restarted within the last day."""
    return [finding(
        INFO, f"{ap['name']} restarted {ap['uptime_s'] / 3600:.1f} hours ago",
        "Its averages only cover the time since then. If you did not restart "
        "it, check its power.") for ap in aps
            if ap.get("uptime_s") and ap["uptime_s"] < RECENT_RESTART_S]


def client_findings(client: Dict[str, Any], aps: List[Dict[str, Any]],
                    lossy: bool = False,
                    under_load: bool = False) -> List[Dict[str, str]]:
    """Checks this computer's link and IP settings."""
    found = []
    if not client:
        return [finding(INFO, "No Wi-Fi link read on this computer",
                        "Client checks were skipped.")]
    rssi = client.get("rssi_dbm")
    tx, rx = client.get("tx_mbps"), client.get("rx_mbps")
    busy = []
    if (client.get("cca_percent") or 0) >= CCA_WARN:
        busy.append(f"channel busy {client['cca_percent']:.0f}%")
        found.append(finding(
            level(client["cca_percent"], CCA_WARN, CCA_CRITICAL),
            f"Channel busy {client['cca_percent']:.0f}% at this computer",
            "Other transmissions are using the air time.", "Change channel."))
    mine = client.get("ap_radio")
    failing = (mine or {}).get("tx_error_percent") or 0
    devices = (mine or {}).get("devices")
    if devices and not any((d["loss_percent"] or 0) >= LOSING_PERCENT
                           for d in devices):
        failing = 0  # the radio's devices are not losing anything
    if lossy:
        busy.append("packet loss")
    if rssi is not None and rssi >= STRONG_RSSI and busy:
        found.append(finding(
            CRITICAL, "Strong signal, poor link",
            f"Signal is {rssi:.0f} dBm but there is {', '.join(busy)}. The "
            "signal bars do not show this.",
            "Fix channel overlap or interference; moving closer will not help."))
    elif rssi is not None and rssi >= STRONG_RSSI and failing >= PER_WARN:
        found.append(finding(
            WARNING, "Strong signal, but your radio is failing packets",
            f"Signal is {rssi:.0f} dBm. The radio you are on fails {failing}% "
            "of packets, counted across all its devices, not only this "
            "computer.", "Run a spot test to see whether you lose packets."))
    if rx is not None and tx and rx <= COLLAPSED_RX_MBPS and tx >= FAST_TX_MBPS:
        found.append(finding(
            CRITICAL if under_load else WARNING, "Receive rate has collapsed",
            f"Sending at {tx:.0f} Mbps, receiving at {rx:.0f} Mbps."
            + ("" if under_load else " An idle link can look like this; "
               "confirm with a spot test.")))
    method, mac = client.get("config_method"), client.get("mac") or ""
    private = wifi_client.is_private_mac(mac)
    if method == "INFORM":
        found.append(finding(
            CRITICAL if private else WARNING,
            "Fixed IP address with router from DHCP (INFORM)",
            ("This network also uses a private Wi-Fi address, which causes "
             "false IP conflict alerts." if private else
             "The address is set by hand and can collide with a lease."),
            "Set IPv4 to DHCP and reserve the address on the DHCP server."))
    elif private:
        found.append(finding(
            INFO, "Private Wi-Fi address in use",
            "Reservations made for the hardware address will not apply."))
    if client.get("conflict_log"):
        found.append(finding(
            WARNING, "IP conflict logged in the last hour",
            client["conflict_log"][-1][:160]))
    if aps and mac and not client.get("ap_name"):
        found.append(finding(
            INFO, "This computer was not found on any readable access point",
            "Its access point may be one this tool cannot read."))
    return found


def address_findings(reservations: Dict[str, Any], arp: Dict[str, str],
                     client: Dict[str, Any], important: Set[str] = frozenset(),
                     source: str = "the reservations file"
                     ) -> List[Dict[str, str]]:
    """Compares live addresses with the DHCP reservations.

    Args:
        reservations: MAC to `(ip, name)`.
        arp: IP to MAC as this computer sees it.
        client: This computer's link facts.
        important: Access point addresses; a mismatch there is a warning.
        source: Where the reservations came from, shown to the reader.
    """
    found, others = [], []
    owners: Dict[str, List[str]] = {}
    for mac, (ip, _) in reservations.items():
        owners.setdefault(ip, []).append(mac)
    live = dict(arp)
    if client.get("ip") and client.get("mac"):
        live[client["ip"]] = client["mac"]
    for ip, mac in sorted(live.items()):
        if ip not in owners or mac in owners[ip]:
            continue
        names = ", ".join(reservations[m][1] for m in owners[ip])
        if ip == client.get("ip") or ip in important:
            found.append(finding(
                WARNING, f"{ip} is used by a device it is not reserved for",
                f"Reserved for {names} in {source}, in use by {mac}.",
                "Fix the reservation or the device's address."))
        else:
            others.append(f"{ip} ({names})")
    if others:
        found.append(finding(
            INFO, f"{len(others)} other addresses differ from the reservations",
            f"Compared with {source}: {', '.join(others)}.",
            "Update the file if it is out of date."))
    return found
