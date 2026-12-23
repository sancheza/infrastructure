#!/usr/bin/env -S uv run --script
# -*- coding: utf-8 -*-
# /// script
# requires-python = ">=3.11"
# dependencies = ["python-nmap", "scapy", "rich"]
# ///
"""
network_scanner.py

Comprehensive network scanner tool for local networks.
It performs an ARP scan for fast discovery and uses Nmap for detailed interrogation
(Hostname, OS, MAC Vendor, and Port Status), presenting the results in a 
numerically sorted terminal table and optionally exporting them to CSV.

With --watch it rescans until Ctrl-C and reports each device that comes online,
marked as new or seen before.

Usage:
    ./network_scanner.py [cidr] [--export]
    ./network_scanner.py [cidr] --watch [--interval SECONDS] [--dry-run]

Needs uv, which installs the packages listed above. Asks for the sudo password.
"""
import argparse
import ipaddress
import csv
import json
import os
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import wave
from datetime import datetime
from pathlib import Path

import nmap
from scapy.all import Ether, ARP, conf, get_if_addr, srp
from scapy.error import Scapy_Exception
from rich.console import Console
from rich.table import Table

# --- Configuration Constants ---
__version__ = "1.1.0"
DEFAULT_CIDR = "192.168.0.0/24"
SCAN_TIMEOUT_ARP = 1.0
# Seconds between ARP requests. A burst of broadcasts can stall a Wi-Fi link.
ARP_SEND_GAP = 0.01
NMAP_PROCESS_TIMEOUT = 90.0
TARGET_PORTS = "22,80" 
NMAP_ARGS_FULL = f"-O -Pn -sT -p {TARGET_PORTS} -T4" 
MAX_CELL_WIDTH = 30 # Max characters allowed in a table cell before truncation
WATCH_INTERVAL = 15.0
# One ARP scan often misses a sleeping or Wi-Fi device, so scan for a while first.
BASELINE_SECONDS = 60.0
CHIME_RATE = 22050
# (frequency in Hz, seconds) of each note played when a device arrives.
CHIME_NOTES = (
    (587, 0.08), (740, 0.08), (880, 0.08), (1175, 0.16),
    (880, 0.08), (1175, 0.08), (1480, 0.30),
)
DEFAULT_STATE_FILE = Path(__file__).resolve().parent / "data" / "seen_devices.json"
BASELINE_FILE = Path(__file__).resolve().parent / "cache" / "baseline.json"

def truncate_text(text: str, max_width: int) -> str:
    """
    Truncates text to ensure it fits within a single line. Handles None/newlines.
    """
    if text is None:
        return 'N/A'
    
    # Ensure text is string and replace newlines with space for single-line enforcement
    text = str(text).replace('\n', ' ') 
    
    if len(text) > max_width:
        return text[:max_width-3] + '...'
    return text

def get_port_color(status: str) -> str:
    """Returns the color based on port status."""
    status_lower = status.lower()
    if 'open' in status_lower:
        return "green"
    elif 'closed' in status_lower or 'filtered' in status_lower:
        return "red"
    return "white"

def get_mac_ip_table(cidr_range: str, console: Console, quiet: bool = False) -> list[dict]:
    """
    Performs a fast ARP scan on the local subnet to discover live devices (IP and MAC).

    Args:
        cidr_range (str): The subnet in CIDR notation (e.g., '192.168.0.0/24').
        console (Console): Rich console object for printing.
        quiet (bool): Skip the progress line.

    Returns:
        list[dict]: A list of dictionaries containing 'ip' and 'mac' for discovered devices.
    """
    if not quiet:
        console.print(f"📡 [bold yellow]Stage 1:[/bold yellow] Performing ARP scan on {cidr_range}...")
    
    # A layer 2 send does not follow the routing table, so pick the interface here.
    network = ipaddress.ip_network(cidr_range, strict=False)
    iface = conf.route.route(str(network[1]))[0]
    own_ip = get_if_addr(iface)
    targets = [str(ip) for ip in network.hosts() if str(ip) != own_ip]
    packet = Ether(dst="ff:ff:ff:ff:ff:ff") / ARP(pdst=targets)
    answered_list, _ = srp(
        packet, timeout=SCAN_TIMEOUT_ARP, inter=ARP_SEND_GAP, iface=iface,
        promisc=False, verbose=0
    )
    
    devices = []
    for sent, received in answered_list:
        devices.append({
            "ip": received.psrc,
            "mac": received.hwsrc
        })
        
    return devices

def get_nmap_info(ip_list: list[str], console: Console) -> dict:
    """
    Uses python-nmap to perform Hostname, OS, Port Status, and MAC Vendor detection.

    Args:
        ip_list (list[str]): List of IP addresses found in the ARP scan.
        console (Console): Rich console object for printing.

    Returns:
        dict: A dictionary mapping IP addresses to detailed scan results.
    """
    console.print(f"🔎 [bold yellow]Stage 2:[/bold yellow] Running Nmap ({NMAP_ARGS_FULL}) on {len(ip_list)} discovered hosts...")
    
    nm = nmap.PortScanner()
    targets = ' '.join(ip_list)
    
    try:
        nm.scan(hosts=targets, arguments=NMAP_ARGS_FULL, sudo=True, timeout=NMAP_PROCESS_TIMEOUT) 
    except nmap.PortScannerError as e:
        console.print(f"[bold red]❌ Nmap Scan Error:[/bold red] Details: {e}")
        return {}

    nmap_results = {}
    for host in nm.all_hosts():
        # --- 1. Hostname Fix: Look through all hostnames provided by Nmap for the first non-empty name ---
        hostname = 'N/A'
        if nm[host]['hostnames']:
            for h in nm[host]['hostnames']:
                if h.get('name') and h.get('name').strip():
                    hostname = h['name'].strip()
                    break
                elif h.get('type') and h.get('type').strip():
                    hostname = h['type'].strip()
                    break

        # --- 2. OS ---
        os_info = 'N/A'
        if 'osmatch' in nm[host] and nm[host]['osmatch']:
            os_info = nm[host]['osmatch'][0].get('name', 'N/A')

        # --- 3. MAC Vendor & Port Status ---
        mac = nm[host].get('addresses', {}).get('mac')
        vendor = 'N/A'
        if mac and 'vendor' in nm[host] and mac in nm[host]['vendor']:
            vendor = nm[host]['vendor'][mac]

        ssh_status = nm[host].get('tcp', {}).get(22, {}).get('state', 'N/A')
        http_status = nm[host].get('tcp', {}).get(80, {}).get('state', 'N/A')

        nmap_results[host] = {
            'Hostname': hostname,
            'OS': os_info,
            'Vendor': vendor,
            'SSH_22': ssh_status.capitalize(),
            'HTTP_80': http_status.capitalize(),
        }
    
    return nmap_results

def sort_by_ip(results: list[dict]) -> list[dict]:
    """
    Sorts the final results list numerically by IP address.

    Args:
        results (list[dict]): The list of discovered devices.

    Returns:
        list[dict]: The sorted list.
    """
    return sorted(
        results,
        key=lambda x: ipaddress.IPv4Address(x['IP'])
    )

def export_to_csv(results: list[dict], filename: str, console: Console):
    """
    Exports the final scan results to a CSV file.

    Args:
        results (list[dict]): The list of discovered devices.
        filename (str): The name of the CSV file.
        console (Console): Rich console object for printing.
    """
    if not results:
        console.print("[bold red]⚠️ Export failed: No results to export.[/bold red]")
        return

    keys = results[0].keys()
    try:
        with open(filename, 'w', newline='', encoding='utf-8') as output_file:
            dict_writer = csv.DictWriter(output_file, fieldnames=keys)
            dict_writer.writeheader()
            dict_writer.writerows(results)
        console.print(f"💾 [bold white]Results successfully exported to:[/bold white] {filename}")
    except Exception as e:
        console.print(f"[bold red]❌ CSV Export Error:[/bold red] {e}")


def resolve_name(ip: str) -> str:
    """Returns the reverse DNS name for an address, or '' if there is none."""
    try:
        return socket.gethostbyaddr(ip)[0]
    except OSError:
        return ""


def write_chiptune(path: Path):
    """Writes the arrival tune as a square-wave WAV file."""
    frames = bytearray()
    for frequency, seconds in CHIME_NOTES:
        total = int(CHIME_RATE * seconds)
        for i in range(total):
            high = (i * frequency * 2 // CHIME_RATE) % 2 == 0
            level = 40 * (1 - i / total)  # fade each note out
            frames.append(int(128 + (level if high else -level)))
    with wave.open(str(path), "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(1)
        f.setframerate(CHIME_RATE)
        f.writeframes(bytes(frames))


def play_chiptune(console: Console):
    """Plays the arrival tune, or rings the terminal bell if nothing can play it."""
    player = next((p for p in ("afplay", "paplay", "aplay") if shutil.which(p)), None)
    if player:
        with tempfile.TemporaryDirectory() as folder:
            tune = Path(folder) / "arrival.wav"
            write_chiptune(tune)
            if subprocess.run([player, str(tune)], capture_output=True).returncode == 0:
                return
    console.bell()


def load_seen(path: Path) -> dict:
    """Returns the saved devices keyed by MAC address; empty if there is no file."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def save_seen(path: Path, seen: dict):
    """Writes the saved devices, owned by the user who ran sudo."""
    created_dir = not path.parent.exists()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(seen, indent=2), encoding="utf-8")
    tmp.replace(path)
    uid, gid = os.environ.get("SUDO_UID"), os.environ.get("SUDO_GID")
    if uid and gid:
        for target in [path] + ([path.parent] if created_dir else []):
            os.chown(target, int(uid), int(gid))


def find_arrivals(devices: list[dict], known: set) -> list[dict]:
    """
    Returns the devices not yet seen in this run.

    Args:
        devices (list[dict]): 'ip' and 'mac' of every device that answered.
        known (set): MAC addresses already seen in this run. Updated in place.

    Returns:
        list[dict]: 'ip' and 'mac' of the devices seen for the first time.
    """
    arrivals = []
    for device in devices:
        mac = device["mac"].upper()
        if mac not in known:
            known.add(mac)
            arrivals.append({"ip": device["ip"], "mac": mac})
    return arrivals


def record_device(device: dict, seen: dict, lookup: bool = True) -> tuple[bool, str]:
    """
    Saves a device in 'seen'. Returns whether it is new, and its name.

    A name lookup can take seconds, so 'lookup' is off for the first scan.
    """
    previous = seen.get(device["mac"])
    name = (resolve_name(device["ip"]) if lookup else "") or (previous or {}).get("name", "")
    seen[device["mac"]] = {
        "ip": device["ip"],
        "name": name,
        "last_seen": datetime.now().isoformat(timespec="seconds"),
    }
    return previous is None, name


def load_baseline(path: Path, cidr_range: str) -> dict:
    """Returns the saved preliminary scan of this subnet, or {} if there is none."""
    saved = load_seen(path)
    return saved if saved.get("cidr") == cidr_range else {}


def watch(cidr_range: str, interval: float, state_file: Path, dry_run: bool,
          console: Console, baseline: float = BASELINE_SECONDS,
          baseline_file: Path | None = None) -> int:
    """
    Rescans until Ctrl-C and reports each device that comes online, with a tune.

    Devices that answer during the preliminary scan are never reported. The scan
    is saved to 'baseline_file', and later runs use it instead of scanning again.

    Returns:
        int: Exit status.
    """
    seen = load_seen(state_file)
    saved = load_baseline(baseline_file, cidr_range) if baseline_file else {}
    known = set(saved.get("macs", []))
    in_baseline = not saved
    if saved:
        console.print(
            f"Using the preliminary scan saved {saved['saved']}: {len(known)} devices "
            "are ignored. [bold green]Power on your device now.[/] Ctrl-C to stop.",
            highlight=False
        )
        console.print(
            f"For a fresh preliminary scan, stop and run: rm {shlex.quote(str(baseline_file))}",
            markup=False, highlight=False, soft_wrap=True
        )
    else:
        console.print(
            f"Preliminary scan of {cidr_range} for {baseline:g}s to record what is already "
            "online. [bold yellow]Do not power on your device yet.[/]", highlight=False
        )
    status = console.status("Scanning...")
    try:
        with status:
            end = time.monotonic() + baseline
            while True:
                devices = get_mac_ip_table(cidr_range, console, quiet=True)
                arrivals = find_arrivals(devices, known)
                for device in arrivals:
                    is_new, name = record_device(device, seen, lookup=not in_baseline)
                    if in_baseline:
                        continue
                    label = "[bold green]NEW[/]        " if is_new else "[cyan]seen before[/]"
                    console.print(
                        f"{datetime.now():%H:%M:%S}  {label}  {device['ip']:<15}  "
                        f"{device['mac']}  {name or '(no name)'}", highlight=False
                    )
                if arrivals and not in_baseline:
                    play_chiptune(console)
                if arrivals and not dry_run:
                    save_seen(state_file, seen)
                remaining = end - time.monotonic()
                if in_baseline and remaining <= 0:
                    in_baseline = False
                    if baseline_file and not dry_run:
                        save_seen(baseline_file, {
                            "cidr": cidr_range,
                            "saved": datetime.now().isoformat(sep=" ", timespec="minutes"),
                            "macs": sorted(known),
                        })
                    console.print(
                        f"{len(known)} devices already online. "
                        "[bold green]Power on your device now.[/] Ctrl-C to stop.",
                        highlight=False
                    )
                    console.bell()
                if in_baseline:
                    status.update(
                        f"Preliminary scan: {remaining:.0f}s left, {len(known)} devices so far."
                    )
                else:
                    status.update(
                        f"Watching for new arrivals. Last scan {datetime.now():%H:%M:%S}."
                    )
                time.sleep(interval)
    except KeyboardInterrupt:
        console.print("\nStopped.")
        return 0
    except (PermissionError, Scapy_Exception) as e:
        console.print(f"Scan failed: {e}\nRun with sudo.", markup=False)
        return 1


def main():
    """Main function to parse arguments and execute the scan."""
    parser = argparse.ArgumentParser(
        description=(
            "Network Inventory Scanner\n"
            "\n"
            "Performs a two-stage device discovery on a local subnet:\n"
            "  1) ARP sweep for fast detection of live hosts (IP + MAC)\n"
            "  2) Nmap interrogation for Hostname, OS fingerprint, MAC vendor,\n"
            "     and port states for SSH (22) and HTTP (80)\n"
            "\n"
            "Results are presented in a sorted Rich table with truncated columns\n"
            "and color-coded port status indicators. Optional CSV export available."
        ),
        epilog=(
            "Notes:\n"
            "  • Needs root; asks for the sudo password itself.\n"
            "  • ARP scanning works only on local networks.\n"
            "  • Nmap must be installed and accessible in PATH.\n"
            "\n"
            "Example:\n"
            "  ./network_scanner.py 192.168.1.0/24 --export\n"
            "  ./network_scanner.py --watch\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter
    )

    parser.add_argument(
        "cidr",
        nargs="?",
        default=DEFAULT_CIDR,
        help=(
            "CIDR subnet to scan (e.g., 192.168.1.0/24). "
            f"Defaults to {DEFAULT_CIDR} if omitted."
        )
    )

    parser.add_argument(
        "--export",
        action="store_true",
        help=(
            "Export scan results to a CSV file named 'network_inventory.csv' "
            "in the current directory."
        )
    )

    parser.add_argument(
        "--watch",
        action="store_true",
        help="Rescan until Ctrl-C and report each device that comes online."
    )

    parser.add_argument(
        "--interval",
        type=float,
        default=WATCH_INTERVAL,
        help=f"Seconds between scans with --watch (default: {WATCH_INTERVAL:g})."
    )

    parser.add_argument(
        "--baseline",
        type=float,
        default=BASELINE_SECONDS,
        help=f"Seconds of preliminary scanning with --watch (default: {BASELINE_SECONDS:g})."
    )

    parser.add_argument(
        "--state-file",
        type=Path,
        default=DEFAULT_STATE_FILE,
        help="File of devices seen by --watch (default: data/seen_devices.json)."
    )

    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="With --watch, do not write the state file."
    )

    parser.add_argument(
        "-v", "--version",
        action="version",
        version=f"%(prog)s {__version__}",
        help="Show program version and exit."
    )
    
    args = parser.parse_args()
    console = Console()

    if args.watch and args.export:
        parser.error("--export cannot be used with --watch")

    # Scanning needs root. Checked after parsing so -h and -v need no password.
    if os.geteuid() != 0:
        console.print(
            "Finding devices means sending raw ARP packets, which needs administrator "
            "rights. sudo may ask for your password.", highlight=False
        )
        sys.stdout.flush()
        os.execvp("sudo", ["sudo", sys.executable, os.path.abspath(__file__), *sys.argv[1:]])

    if args.watch:
        sys.exit(watch(args.cidr, args.interval, args.state_file, args.dry_run,
                       console, args.baseline, BASELINE_FILE))
    
    # 1. Perform ARP Scan
    discovered_devices = get_mac_ip_table(args.cidr, console)
    
    if not discovered_devices:
        console.print(f"\n[bold red]❌ No devices found in {args.cidr}.[/bold red]")
        return

    ip_list = [d["ip"] for d in discovered_devices]

    # 2. Perform Nmap Scan
    nmap_data = get_nmap_info(ip_list, console)
    
    # 3. Combine Data and Finalize Results
    final_results = []
    for device in discovered_devices:
        ip = device["ip"]
        mac = device["mac"].upper()
        
        host_info = nmap_data.get(ip, {})
        
        final_results.append({
            "Hostname": host_info.get("Hostname", "N/A"),
            "OS": host_info.get("OS", "N/A"),
            "IP": ip,
            "MAC": mac,
            "Vendor": host_info.get("Vendor", "N/A"),
            "SSH_22": host_info.get("SSH_22", "N/A"),
            "HTTP_80": host_info.get("HTTP_80", "N/A"),
        })
        
    # 4. Sort Results by IP Address
    sorted_results = sort_by_ip(final_results)
        
    # 5. Display Results in a Rich Table
    table = Table(title=f"✅ Network Inventory: {args.cidr}", show_header=True, header_style="bold white", border_style="white")
    
    # Define columns with default white color
    table.add_column("Hostname", style="white", justify="left", max_width=MAX_CELL_WIDTH)
    table.add_column("OS", style="white", max_width=MAX_CELL_WIDTH)
    table.add_column("Vendor", style="white", max_width=MAX_CELL_WIDTH)
    table.add_column("IP Address", style="white", max_width=MAX_CELL_WIDTH)
    table.add_column("MAC Address", style="white", max_width=MAX_CELL_WIDTH)
    table.add_column("SSH (22)", justify="center")
    table.add_column("HTTP (80)", justify="center")
    
    # Add rows with truncation and conditional coloring
    for row in sorted_results:
        table.add_row(
            truncate_text(row["Hostname"], MAX_CELL_WIDTH),
            truncate_text(row["OS"], MAX_CELL_WIDTH),
            truncate_text(row["Vendor"], MAX_CELL_WIDTH),
            truncate_text(row["IP"], MAX_CELL_WIDTH),
            truncate_text(row["MAC"], MAX_CELL_WIDTH),
            f"[{get_port_color(row['SSH_22'])}]{row['SSH_22']}[/]",
            f"[{get_port_color(row['HTTP_80'])}]{row['HTTP_80']}[/]",
        )

    console.print("\n--- Network Scan Complete ---")
    console.print(table)
    console.print(f"Total Devices Found: [bold white]{len(sorted_results)}[/bold white]")

    # 6. Export to CSV if requested
    if args.export:
        export_to_csv(sorted_results, "network_inventory.csv", console)

if __name__ == "__main__":
    main()