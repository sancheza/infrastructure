#!/usr/bin/env python3
"""scripts/wifi_locate.py

Reports which access point or extender a wireless device is currently
connected to, along with its signal strength, SSID, band, channel, and rate.

Defaults to checking this computer when no target is provided. Reads access
point definitions from `wifi_diag.toml` and credentials from `.env`.

Usage:
    wifi_locate.py
    wifi_locate.py macbook-air
    wifi_locate.py 192.168.0.175
    wifi_locate.py --all
    wifi_locate.py macbook-air --no-ssh --json
"""

import argparse
import concurrent.futures
import json
import os
from pathlib import Path
import sys
from typing import Any, Dict, List, Optional

VERSION = "1.0.0"
REPO_ROOT = Path(__file__).resolve().parent.parent

# ADR 0020 ANSI Colors
COLOR_RESET = "\033[0m"
COLOR_BOLD = "\033[1m"
COLOR_DIM = "\033[90m"
COLOR_INFO = "\033[32m"
COLOR_WARN = "\033[38;5;214m"
COLOR_ERROR = "\033[31m"
COLOR_CYAN = "\033[36m"


def build_parser() -> argparse.ArgumentParser:
    """Builds the command-line parser."""
    parser = argparse.ArgumentParser(
        description="Find which access point or extender a wireless device "
                    "is connected to and its current signal strength.",
        epilog="Examples:\n"
               "  wifi_locate.py                  # check this computer\n"
               "  wifi_locate.py macbook-air      # match device by name, IP or MAC\n"
               "  wifi_locate.py --all            # list all wireless clients\n"
               "  wifi_locate.py --no-ssh         # query Verizon/Netgear only",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("-v", "--version", action="version",
                        version=f"%(prog)s {VERSION}")
    parser.add_argument(
        "target", nargs="?", default=None,
        help="Device name, IP, or MAC address (default: this computer)")
    parser.add_argument("-a", "--all", action="store_true",
                        help="Show all connected wireless devices")
    parser.add_argument("--routers",
                        help="Comma-separated [type:]host overrides")
    parser.add_argument("--config", type=Path,
                        help="Path to wifi_diag.toml settings file")
    parser.add_argument("--reservations", type=Path,
                        help="MAC,IP,Name file (default: the live reservation list)")
    parser.add_argument("--no-ssh", action="store_true",
                        help="Skip SSH-based APs (ASUS); query HTTP/HTTPS APs only")
    parser.add_argument("--json", action="store_true",
                        help="Emit results as JSON")
    parser.add_argument("--no-color", action="store_true",
                        help="Disable ANSI colors")
    return parser


def _use_color(no_color: bool) -> bool:
    if no_color or os.environ.get("NO_COLOR"):
        return False
    if os.environ.get("FORCE_COLOR"):
        return True
    return sys.stdout.isatty()


def _style(text: str, code: str, enabled: bool) -> str:
    if not enabled or not code:
        return text
    return f"{code}{text}{COLOR_RESET}"


def _signal_color(rssi_dbm: Optional[int]) -> str:
    if rssi_dbm is None:
        return COLOR_DIM
    if rssi_dbm >= -60:
        return COLOR_INFO
    if rssi_dbm >= -74:
        return COLOR_WARN
    return COLOR_ERROR


def _format_signal(rssi_dbm: Optional[int], quality: str) -> str:
    if rssi_dbm is None:
        return "N/A"
    return f"{rssi_dbm} dBm ({quality})"


def _print_warnings(errors: List[Dict[str, str]], color: bool) -> None:
    prefix = _style("WARNING:", COLOR_WARN, color)
    for item in errors:
        print(f"{prefix}  {item['ap_name']} ({item['ap_ip']}): {item['error']}")


def _print_single(
    station: Dict[str, Any],
    quality: str,
    local_link: Optional[Dict[str, Any]],
    color: bool,
) -> None:
    name = station.get("device_name") or "Unknown"
    ip = station.get("ip") or "Unknown"
    mac = station["mac"]
    ap_label = f"{station['ap_name']} ({station['ap_ip']})"
    band = station.get("band")
    band_str = f"{band} GHz" if band in ("2.4", "5", "6") else (band or "Unknown")
    details = []
    if station.get("channel"):
        details.append(f"ch {station['channel']}")
    if station.get("bssid"):
        details.append(f"BSSID {station['bssid']}")
    band_full = f"{band_str} ({', '.join(details)})" if details else band_str

    rssi = station.get("rssi_dbm")
    sig_text = _format_signal(rssi, quality)
    if station.get("snr_db") is not None and rssi is not None:
        sig_text = f"{rssi} dBm ({quality}, SNR {station['snr_db']} dB)"
    sig_colored = _style(sig_text, _signal_color(rssi), color)
    if local_link and local_link.get("rssi_dbm") is not None:
        local_rssi = int(round(local_link["rssi_dbm"]))
        noise = (f", noise {int(round(local_link['noise_dbm']))} dBm"
                 if local_link.get("noise_dbm") is not None else "")
        sig_colored += f"  [local: {local_rssi} dBm{noise}]"

    rate = station.get("tx_mbps") or station.get("rx_mbps")
    rate_str = f"{rate} Mbps" if rate is not None else "N/A"

    print(f"{_style('Device    ', COLOR_BOLD, color)} {name} ({ip}, {mac})")
    print(f"{_style('AP        ', COLOR_BOLD, color)} {_style(ap_label, COLOR_CYAN, color)}")
    print(f"{_style('SSID      ', COLOR_BOLD, color)} {station.get('ssid') or 'Unknown'}")
    print(f"{_style('Band      ', COLOR_BOLD, color)} {band_full}")
    print(f"{_style('Signal    ', COLOR_BOLD, color)} {sig_colored}")
    print(f"{_style('Rate      ', COLOR_BOLD, color)} {rate_str}")


def _print_table(
    stations: List[Dict[str, Any]],
    quality_fn: Any,
    color: bool,
) -> None:
    rows = []
    for s in stations:
        rssi = s.get("rssi_dbm")
        band = s.get("band")
        band_str = f"{band} GHz" if band in ("2.4", "5", "6") else (band or "--")
        rate = s.get("tx_mbps") or s.get("rx_mbps")
        rows.append({
            "name": str(s.get("device_name") or "Unknown"),
            "ip": str(s.get("ip") or "--"),
            "ap": f"{s['ap_name']} ({s['ap_ip']})",
            "ssid": str(s.get("ssid") or "--"),
            "band": band_str,
            "ch": str(s.get("channel") or "--"),
            "sig": _format_signal(rssi, quality_fn(rssi)),
            "rssi": rssi,
            "rate": f"{rate} Mbps" if rate is not None else "--",
        })

    w_name = max(6, max((len(r["name"]) for r in rows), default=6))
    w_ip = max(2, max((len(r["ip"]) for r in rows), default=2))
    w_ap = max(13, max((len(r["ap"]) for r in rows), default=13))
    w_ssid = max(4, max((len(r["ssid"]) for r in rows), default=4))
    w_band = max(4, max((len(r["band"]) for r in rows), default=4))
    w_ch = max(2, max((len(r["ch"]) for r in rows), default=2))
    w_sig = max(6, max((len(r["sig"]) for r in rows), default=6))
    w_rate = max(4, max((len(r["rate"]) for r in rows), default=4))

    hdr = (f"{'DEVICE':<{w_name}}  {'IP':<{w_ip}}  {'AP / EXTENDER':<{w_ap}}  "
           f"{'SSID':<{w_ssid}}  {'BAND':<{w_band}}  {'CH':>{w_ch}}  "
           f"{'SIGNAL':<{w_sig}}  {'RATE':>{w_rate}}")
    div = (f"{'-' * w_name}  {'-' * w_ip}  {'-' * w_ap}  "
           f"{'-' * w_ssid}  {'-' * w_band}  {'-' * w_ch}  "
           f"{'-' * w_sig}  {'-' * w_rate}")
    print(_style(hdr, COLOR_BOLD, color))
    print(_style(div, COLOR_DIM, color))
    for r in rows:
        sig_cell = _style(f"{r['sig']:<{w_sig}}", _signal_color(r["rssi"]), color)
        ap_cell = _style(f"{r['ap']:<{w_ap}}", COLOR_CYAN, color)
        print(f"{r['name']:<{w_name}}  {r['ip']:<{w_ip}}  {ap_cell}  "
              f"{r['ssid']:<{w_ssid}}  {r['band']:<{w_band}}  {r['ch']:>{w_ch}}  "
              f"{sig_cell}  {r['rate']:>{w_rate}}")


def main(argv: Optional[List[str]] = None) -> int:
    """Runs the device AP/signal lookup and returns exit status."""
    args = build_parser().parse_args(argv)
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    try:
        from core import reservation_list
        from core import wifi_client
        from core import wifi_collect
        from core import wifi_locate
    except ModuleNotFoundError as error:
        print(f"error: {error}. Run from the infrastructure repo.",
              file=sys.stderr)
        return 1

    color = _use_color(args.no_color)
    try:
        config = wifi_collect.load_config(args.config)
    except wifi_collect.ConfigError as error:
        print(f"{_style('ERROR:', COLOR_ERROR, color)}   {error}", file=sys.stderr)
        return 1

    specs = wifi_locate.parse_router_specs(config, args.routers, args.no_ssh)
    if not specs:
        print(f"{_style('ERROR:', COLOR_ERROR, color)}   no access points to query",
              file=sys.stderr)
        return 1

    need_local = args.target is None and not args.all
    local_link: Optional[Dict[str, Any]] = None
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        ap_future = pool.submit(wifi_locate.query_aps, specs)
        local_future = (pool.submit(wifi_client.snapshot, False)
                        if need_local else None)
        stations, errors = ap_future.result()
        if local_future is not None:
            local_link = local_future.result()

    res_path = args.reservations or reservation_list.current_file(
        config.get("reservation_service") or reservation_list.service_url(),
        REPO_ROOT / config.get("reservations", "dhcp_reservations.csv"))[0]
    stations, reservations = wifi_locate.enrich_stations(stations, res_path)
    stations.sort(key=lambda s: (
        s.get("ap_ip") or "",
        str(s.get("device_name") or ""),
        s["mac"],
    ))

    if args.all:
        if args.json:
            print(json.dumps({"stations": stations, "errors": errors}, indent=2))
            return 0
        if errors:
            _print_warnings(errors, color)
        if not stations:
            print("No active wireless devices found.")
            return 0
        _print_table(stations, wifi_locate.signal_quality, color)
        return 0

    target = args.target or (local_link or {}).get("mac")
    if not target:
        print(f"{_style('ERROR:', COLOR_ERROR, color)}   "
              "could not determine this computer's Wi-Fi MAC address",
              file=sys.stderr)
        return 1

    matches, offline = wifi_locate.find_matches(stations, target, reservations)

    if args.json:
        print(json.dumps({
            "query": target,
            "matches": matches,
            "offline": offline,
            "local": local_link,
            "errors": errors,
        }, indent=2))
        return 0 if matches else 1

    if errors:
        _print_warnings(errors, color)
    if len(matches) == 1:
        sta = matches[0]
        local_for_match = (local_link if local_link and
                           local_link.get("mac") == sta["mac"] else None)
        _print_single(
            sta, wifi_locate.signal_quality(sta.get("rssi_dbm")),
            local_for_match, color)
        return 0
    if len(matches) > 1:
        _print_table(matches, wifi_locate.signal_quality, color)
        return 0
    if offline:
        for item in offline:
            print(f"{item['device_name']} ({item['ip']}, {item['mac']}) "
                  "is not connected to any queried Wi-Fi AP or extender.")
        return 1
    print(f"No wireless device matching '{target}' is currently connected.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
