"""Reads this computer's own Wi-Fi link, IP settings and conflict log."""

import json
import platform
import re
import subprocess
from typing import Any, Dict, List, Optional


def run(argv: List[str], timeout: float = 30) -> str:
    """Runs a local command and returns its output, or "" when it fails."""
    try:
        result = subprocess.run(argv, capture_output=True, text=True,
                                errors="replace", timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return result.stdout


def _number(value: str) -> Optional[float]:
    match = re.search(r"-?\d+(\.\d+)?", value or "")
    return float(match.group()) if match else None


def is_private_mac(mac: str) -> bool:
    """Reports whether a MAC address is locally administered (randomized)."""
    try:
        return bool(int(mac.split(":")[0], 16) & 2)
    except ValueError:
        return False


def normalize_mac(mac: str) -> str:
    """Uppercases a MAC address and pads each octet to two digits."""
    return ":".join(part.zfill(2) for part in mac.upper().split(":"))


def parse_airport(text: str) -> Dict[str, Any]:
    """Reads the current link from `system_profiler -json SPAirPortDataType`."""
    try:
        interfaces = json.loads(text)["SPAirPortDataType"][0][
            "spairport_airport_interfaces"]
    except (ValueError, KeyError, IndexError):
        return {}
    for item in interfaces:
        current = item.get("spairport_current_network_information", {})
        channel = re.match(r"(\d+) \(([\d.]+)GHz, (\d+)MHz\)",
                           current.get("spairport_network_channel", ""))
        if not channel:
            continue
        signal = current.get("spairport_signal_noise", "").split("/")
        band = {"2": "2.4"}.get(channel.group(2), channel.group(2))
        return {
            "interface": item.get("_name"),
            "channel": int(channel.group(1)), "band": band,
            "width": int(channel.group(3)),
            "rssi_dbm": _number(signal[0]),
            "noise_dbm": _number(signal[-1]) if len(signal) > 1 else None,
            "tx_mbps": _number(str(current.get("spairport_network_rate", ""))),
            "nearby": [
                n.get("spairport_network_channel", "") for n in
                item.get("spairport_airport_other_local_wireless_networks", [])
            ],
        }
    return {}


def parse_wdutil(text: str) -> Dict[str, Any]:
    """Reads the `Key : value` lines of `wdutil info` (needs administrator)."""
    values = {}
    for line in text.splitlines():
        key, found, value = line.partition(":")
        if found:
            values.setdefault(key.strip(), value.strip())
    result = {}
    for key, name in (("RSSI", "rssi_dbm"), ("Noise", "noise_dbm"),
                      ("Tx Rate", "tx_mbps"), ("CCA", "cca_percent")):
        number = _number(values.get(key, ""))
        if number is not None:
            result[name] = number
    bssid = values.get("BSSID", "")
    if re.fullmatch(r"([0-9a-fA-F]{1,2}:){5}[0-9a-fA-F]{1,2}", bssid):
        result["bssid"] = normalize_mac(bssid)
    return result


def parse_iw_link(text: str) -> Dict[str, Any]:
    """Reads the current link from Linux `iw dev <name> link`."""
    address = re.search(r"Connected to ([0-9a-f:]{17})", text)
    if not address:
        return {}
    result: Dict[str, Any] = {"bssid": address.group(1).upper()}
    for pattern, name in ((r"signal:\s*(-?\d+)", "rssi_dbm"),
                          (r"tx bitrate:\s*([\d.]+)", "tx_mbps"),
                          (r"rx bitrate:\s*([\d.]+)", "rx_mbps"),
                          (r"freq:\s*(\d+)", "freq_mhz")):
        match = re.search(pattern, text)
        if match:
            result[name] = float(match.group(1))
    freq = result.pop("freq_mhz", None)
    if freq:
        band = "2.4" if freq < 3000 else "6" if freq >= 5950 else "5"
        base = {"2.4": 2407, "5": 5000, "6": 5950}[band]
        result.update(band=band, channel=int((freq - base) // 5))
    width = re.search(r"(\d+)MHz", text)
    result["width"] = int(width.group(1)) if width else 20
    return result


def parse_ipconfig(text: str) -> Dict[str, Any]:
    """Reads the IPv4 settings from macOS `ipconfig getsummary <name>`."""
    ipv4 = text.split("IPv6 : <array>")[0]
    methods = re.findall(r"ConfigMethod : (\S+)", ipv4)
    primary = next((m for m in methods if m != "LinkLocal"), None)
    address = re.search(r"Addresses : <array> \{\s*0 : ([\d.]+)", ipv4)
    router = re.search(r"\bRouter : ([\d.]+)", ipv4)
    server = re.search(r"server_identifier \(ip\): ([\d.]+)", ipv4)
    dns = re.search(r"domain_name_server \(ip_mult\): \{([\d.]+)", ipv4)
    return {
        "config_method": primary,
        "ip": address.group(1) if address else None,
        "router": router.group(1) if router else None,
        "dhcp_server": server.group(1) if server else None,
        "dns": dns.group(1) if dns else None,
    }


def parse_arp(text: str) -> Dict[str, str]:
    """Maps IP address to MAC address from `arp -an`."""
    return {ip: normalize_mac(mac) for ip, mac in re.findall(
        r"\(([\d.]+)\) at ((?:[0-9a-fA-F]{1,2}:){5}[0-9a-fA-F]{1,2})", text)}


def _mac_snapshot(details: bool) -> Dict[str, Any]:
    link = parse_airport(
        run(["system_profiler", "-json", "SPAirPortDataType"], 60))
    name = link.get("interface") or "en0"
    address = re.search(r"ether (\S+)", run(["ifconfig", name]))
    link["interface"] = name
    link["mac"] = normalize_mac(address.group(1)) if address else None
    wdutil = run(["sudo", "-n", "wdutil", "info"])
    link.update(parse_wdutil(wdutil))
    link["wdutil"] = bool(wdutil)
    if details:
        link.update(parse_ipconfig(run(["ipconfig", "getsummary", name])))
        log = run(["/usr/bin/log", "show", "--last", "1h", "--style", "compact",
                   "--predicate", 'process == "configd" AND '
                   'eventMessage CONTAINS[c] "conflict"'], 60)
        link["conflict_log"] = [
            line for line in log.splitlines()
            if "conflict" in line.lower() and line[:2] == "20"][-5:]
    return link


def _linux_snapshot(details: bool) -> Dict[str, Any]:
    names = re.findall(r"Interface (\S+)", run(["iw", "dev"]))
    if not names:
        return {}
    name = names[0]
    link = parse_iw_link(run(["iw", "dev", name, "link"]))
    link["interface"] = name
    address = re.search(r"link/ether (\S+)", run(["ip", "link", "show", name]))
    link["mac"] = normalize_mac(address.group(1)) if address else None
    if details:
        route = run(["ip", "route", "show", "default"])
        router = re.search(r"default via ([\d.]+)", route)
        link["router"] = router.group(1) if router else None
        own = re.search(r"inet ([\d.]+)",
                        run(["ip", "-4", "addr", "show", name]))
        link["ip"] = own.group(1) if own else None
        log = run(["journalctl", "-k", "--since", "-1h", "--no-pager"])
        link["conflict_log"] = [
            line for line in log.splitlines()
            if "duplicate address" in line.lower()][-5:]
    return link


def snapshot(details: bool = True) -> Dict[str, Any]:
    """Reads the current Wi-Fi link.

    Args:
        details: Also read IP settings and the conflict log.

    Returns:
        Link facts. Keys the system does not report are absent or None.
    """
    system = platform.system()
    if system == "Darwin":
        return _mac_snapshot(details)
    if system == "Linux":
        return _linux_snapshot(details)
    return {}


def arp_table() -> Dict[str, str]:
    """Returns the IP to MAC table this computer currently holds."""
    return parse_arp(run(["arp", "-an"]))
