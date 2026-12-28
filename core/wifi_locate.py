"""Locates which access point or extender a wireless device is connected to
and reports its current signal strength.

Queries Verizon routers and E3200 extenders (`wifi_verizon`), ASUS MediaTek
access points (`wifi_mediatek`), and Netgear access points (`wifi_netgear`)
in parallel, then matches devices by name, IP, or MAC address.
"""

import concurrent.futures
import pathlib
import re
from typing import Any, Dict, List, Optional, Tuple

from core import reservation_list
from core import wifi_client
from core import wifi_collect
from core import wifi_mediatek
from core import wifi_netgear
from core import wifi_verizon
import wifi_ap_survey

ROOT = pathlib.Path(__file__).resolve().parent.parent


def signal_quality(rssi_dbm: Optional[int]) -> str:
    """Returns a human-readable quality label for an RSSI reading in dBm."""
    if rssi_dbm is None:
        return "N/A"
    if rssi_dbm >= -50:
        return "Excellent"
    if rssi_dbm >= -60:
        return "Good"
    if rssi_dbm >= -67:
        return "Fair"
    if rssi_dbm >= -75:
        return "Poor"
    return "Bad"


def normalize_mac_query(text: str) -> Optional[str]:
    """Normalizes a MAC-like string (colon or hyphen separated) if valid."""
    cleaned = text.strip().replace("-", ":")
    if re.fullmatch(r"([0-9a-fA-F]{1,2}:){5}[0-9a-fA-F]{1,2}", cleaned):
        return wifi_client.normalize_mac(cleaned)
    return None


def parse_router_specs(config: Dict[str, Any],
                       routers: Optional[str] = None,
                       no_ssh: bool = False) -> List[Dict[str, Any]]:
    """Builds AP specs from `--routers`, `wifi_diag.toml`, or discovery."""
    if routers:
        specs: List[Dict[str, Any]] = []
        for item in [r.strip() for r in routers.split(",") if r.strip()]:
            if ":" in item:
                kind, host = item.split(":", 1)
                ap_type = kind.strip().lower()
                host = host.strip()
            else:
                host = item
                ap_type = wifi_ap_survey.fingerprint_ap(host) or "asus"
            specs.append({"type": ap_type, "host": host, "name": host})
    else:
        specs = wifi_collect.configured_aps(config, None)

    if no_ssh:
        specs = [s for s in specs if s.get("type") not in ("asus", "openwrt")]
    return specs


def _query_asus(spec: Dict[str, Any]) -> List[Dict[str, Any]]:
    host = spec["host"]
    data = wifi_mediatek.read_full(
        host, scan=False, user=spec.get("user", "admin"),
        identity=spec.get("identity"))
    radios_by_band = {r["band"]: r for r in data.get("radios", [])}
    records: List[Dict[str, Any]] = []
    for sta in data.get("stations", []):
        band = sta.get("band")
        radio = radios_by_band.get(band or "", {})
        records.append({
            "mac": wifi_client.normalize_mac(sta["mac"]),
            "ip": None,
            "ap_name": spec.get("name") or host,
            "ap_ip": host,
            "ap_type": "asus",
            "bssid": radio.get("bssid"),
            "ssid": radio.get("ssid"),
            "band": band,
            "channel": radio.get("channel"),
            "rssi_dbm": sta.get("rssi_dbm"),
            "snr_db": None,
            "tx_mbps": sta.get("ap_tx_mbps"),
            "rx_mbps": sta.get("ap_rx_mbps"),
        })
    return records


def _query_netgear(spec: Dict[str, Any]) -> List[Dict[str, Any]]:
    host = spec["host"]
    clients = wifi_netgear.read_clients(host)
    return [{
        "mac": wifi_client.normalize_mac(c["mac"]),
        "ip": c.get("ip"),
        "hostname": c.get("hostname"),
        "ap_name": spec.get("name") or host,
        "ap_ip": host,
        "ap_type": "netgear",
        "bssid": None,
        "ssid": c.get("ssid"),
        "band": c.get("band"),
        "channel": None,
        "rssi_dbm": None,
        "snr_db": None,
        "tx_mbps": None,
        "rx_mbps": None,
    } for c in clients]


def _query_verizon_group(
    verizon_specs: List[Dict[str, Any]],
    names_by_ip: Dict[str, str],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, str]]]:
    """Queries Verizon routers/extenders while avoiding duplicate SON logins."""
    records: List[Dict[str, Any]] = []
    errors: List[Dict[str, str]] = []
    covered_ips: set = set()
    # Query non-extender / lowest IP first so a master router covers its
    # extenders in a single SON topology request.
    ordered = sorted(
        verizon_specs,
        key=lambda s: ("extender" in (s.get("name") or "").lower(),
                       tuple(int(p) for p in s["host"].split("."))
                       if re.fullmatch(r"(\d+\.){3}\d+", s.get("host", ""))
                       else (999,)),
    )
    seen_keys: set = set()
    for spec in ordered:
        host = spec["host"]
        if host in covered_ips:
            continue
        try:
            topo = wifi_verizon.read_topology(host)
        except wifi_verizon.RouterError as error:
            errors.append({
                "ap_name": spec.get("name") or host,
                "ap_ip": host,
                "error": str(error),
            })
            continue
        nodes = topo.get("nodes", {})
        if nodes:
            for node in nodes.values():
                if node.get("ip"):
                    covered_ips.add(node["ip"])
            # When the user only asked for specific Verizon host(s) that are
            # not all nodes, filter unless all requested hosts are covered.
            requested = {s["host"] for s in verizon_specs}
        else:
            covered_ips.add(host)
            requested = {host}

        for sta in topo.get("stations", []):
            ap_ip = sta.get("ap_ip") or host
            if nodes and ap_ip not in requested and host not in requested:
                continue
            key = (ap_ip, sta["mac"], sta.get("bssid"))
            if key in seen_keys:
                continue
            seen_keys.add(key)
            ap_name = names_by_ip.get(ap_ip) or sta.get("ap_model") or ap_ip
            records.append({
                **sta,
                "ap_name": ap_name,
                "ap_ip": ap_ip,
                "ap_type": "verizon",
            })
    return records, errors


def query_aps(
    specs: List[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, str]]]:
    """Queries all configured APs and extenders in parallel."""
    verizon_specs = [s for s in specs if s.get("type") == "verizon" and s.get("host")]
    other_specs = [s for s in specs if s.get("type") in ("asus", "netgear") and s.get("host")]
    names_by_ip = {s["host"]: s.get("name") or s["host"]
                   for s in specs if s.get("host")}

    stations: List[Dict[str, Any]] = []
    errors: List[Dict[str, str]] = []

    def run_other(spec: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], Optional[Dict[str, str]]]:
        try:
            if spec["type"] == "asus":
                return _query_asus(spec), None
            return _query_netgear(spec), None
        except (wifi_mediatek.AccessPointError, wifi_netgear.RouterError) as error:
            return [], {
                "ap_name": spec.get("name") or spec["host"],
                "ap_ip": spec["host"],
                "error": str(error),
            }

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        v_future = (pool.submit(_query_verizon_group, verizon_specs, names_by_ip)
                    if verizon_specs else None)
        other_futures = [pool.submit(run_other, spec) for spec in other_specs]

        if v_future is not None:
            v_records, v_errors = v_future.result()
            stations.extend(v_records)
            errors.extend(v_errors)
        for fut in other_futures:
            recs, err = fut.result()
            stations.extend(recs)
            if err:
                errors.append(err)

    return stations, errors


def enrich_stations(
    stations: List[Dict[str, Any]],
    reservations_path: Optional[pathlib.Path] = None,
    arp_by_ip: Optional[Dict[str, str]] = None,
) -> Tuple[List[Dict[str, Any]], Dict[str, Tuple[str, str]]]:
    """Fills in `device_name` and missing `ip` from reservations and ARP."""
    res_path = str(
        reservations_path
        or reservation_list.current_file(reservation_list.service_url())[0]
    )
    mac_inv, ip_inv = wifi_ap_survey.load_network_inventory(res_path)
    arp = arp_by_ip if arp_by_ip is not None else wifi_client.arp_table()
    ip_by_mac = {mac: ip for ip, mac in arp.items()}

    for sta in stations:
        mac = sta["mac"]
        ip = sta.get("ip")
        if mac in mac_inv:
            inv_ip, inv_name = mac_inv[mac]
            sta["device_name"] = inv_name
            if not ip or ip == "Unknown":
                sta["ip"] = inv_ip or ip_by_mac.get(mac)
        else:
            if not ip or ip == "Unknown":
                sta["ip"] = ip_by_mac.get(mac)
                ip = sta["ip"]
            sta["device_name"] = (
                ip_inv.get(ip or "")
                or sta.get("hostname")
                or "Unknown"
            )
    return stations, mac_inv


def find_matches(
    stations: List[Dict[str, Any]],
    target: str,
    reservations: Dict[str, Tuple[str, str]],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, str]]]:
    """Matches connected stations and known reservations against `target`.

    Returns:
        `(matched_stations, offline_known_devices)` where each offline entry is
        `{"mac", "ip", "device_name"}` from `reservations` when no live station
        matched that MAC.
    """
    needle = target.strip()
    mac_needle = normalize_mac_query(needle)
    lowered = needle.lower()

    if mac_needle:
        exact = [s for s in stations if s["mac"] == mac_needle]
    else:
        exact = [
            s for s in stations
            if (s.get("ip") or "").lower() == lowered
            or (s.get("device_name") or "").lower() == lowered
        ]
    if exact:
        return exact, []

    partial = [
        s for s in stations
        if lowered in (s.get("device_name") or "").lower()
        or lowered in (s.get("ip") or "").lower()
        or lowered in s["mac"].lower()
    ]
    if partial:
        return partial, []

    offline: List[Dict[str, str]] = []
    for mac, (ip, name) in reservations.items():
        if (mac_needle and mac == mac_needle) or (
            not mac_needle and (
                lowered == ip.lower()
                or lowered == name.lower()
                or lowered in name.lower()
            )
        ):
            offline.append({"mac": mac, "ip": ip, "device_name": name})
    return [], offline
