#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tasmota_update.py

Tasmota Fleet Scanner, Interrogator, and Batch Configuration Manager.

Discovers Tasmota smart devices on the configured subnets, interrogates their
operational parameters and firmware status, and presents an interactive modern
TUI menu to batch configure settings (e.g. Belkin/Hue emulation, power-on states,
telemetry reporting rates, dynamic sleep latency, Home Assistant integration,
LED behavior, MQTT broker settings, OTA firmware updates, and arbitrary commands).

Usage Examples:
    # 1. Interactive TUI mode (scans the subnets in tasmota_update.toml):
    tasmota_update.py

    # 2. Scan a specific CIDR subnet:
    tasmota_update.py --subnet 192.168.0.0/24

    # 3. Target specific IPs directly (bypasses full subnet scan):
    tasmota_update.py --ips 192.168.0.81,192.168.0.84

    # 4. Headless batch update (e.g. disable emulation on all discovered devices):
    tasmota_update.py --all --emulation 0

    # 5. Dry-run simulation (interrogate and show planned changes without sending):
    tasmota_update.py --all --emulation 0 --dry-run

    # 6. Execute custom raw command non-interactively:
    tasmota_update.py --all --command "TelePeriod 60"

ADR Compliance:
    - ADR 0004: Python formatting, explicit typing, Google-style docstrings.
    - ADR 0005: Command-line interface with argparse, -h/--help, -v/--version, --dry-run.
    - ADR 0020: Column-aligned terminal logging with standard 256-color amber warnings.
"""

from __future__ import annotations

import argparse
import base64
import concurrent.futures
from dataclasses import dataclass, field
import functools
import ipaddress
import json
import logging
import os
from pathlib import Path
import resource
import socket
import sys
import tomllib
from typing import Any, Dict, List, Optional, Tuple
import urllib.error
import urllib.parse
import urllib.request

try:
    from rich.console import Console
    from rich.panel import Panel
    from rich.progress import Progress, SpinnerColumn, TextColumn
    from rich.table import Table
    from rich.text import Text
    RICH_AVAILABLE = True
except ImportError:
    RICH_AVAILABLE = False
    Console = None  # type: ignore[assignment,misc]

try:
    import questionary
    QUESTIONARY_AVAILABLE = True
except ImportError:
    QUESTIONARY_AVAILABLE = False


__version__ = "1.0.0"

# --- Network Defaults ---
DEFAULT_TIMEOUT: float = 8.0  # devices have taken 6s to answer
DEFAULT_WORKERS: int = 512  # two /24 subnets at once
DEFAULT_HTTP_PORT: int = 80
LATEST_RELEASE_URL: str = "https://api.github.com/repos/arendst/Tasmota/releases/latest"
CONFIG_FILE: Path = Path(__file__).resolve().with_name("tasmota_update.toml")


# --- Terminal Logging Setup (ADR 0020) ---
class ADR0020Formatter(logging.Formatter):
    """ADR 0020 compliant console formatter with column alignment and 256-color amber."""

    COLOR_MAP = {
        logging.DEBUG: "\033[36m",          # Cyan
        logging.INFO: "\033[32m",           # Green
        logging.WARNING: "\033[38;5;214m",   # ANSI 256 amber
        logging.ERROR: "\033[31m",          # Red
        logging.CRITICAL: "\033[1;31m",     # Bold Red
    }
    RESET = "\033[0m"

    def format(self, record: logging.LogRecord) -> str:
        """Formats the log record with aligned severity prefixes and colors."""
        levelname = record.levelname
        color = self.COLOR_MAP.get(record.levelno, "")
        # Format level to 8 chars total width: '{levelname}:{spaces}'
        sep_len = max(1, 8 - len(levelname))
        prefix = f"{color}{levelname}:{self.RESET}{' ' * sep_len}"

        # Strip redundant leading level name from message if present
        msg = record.getMessage()
        msg_upper = msg.upper()
        if msg_upper.startswith(levelname):
            msg = msg[len(levelname):].lstrip(": ")

        return f"{prefix} {msg}"


def setup_logger(verbose: bool = False, quiet: bool = False) -> logging.Logger:
    """Configures and returns the application logger.

    Args:
        verbose: When True, sets log level to DEBUG.
        quiet: When True, sets log level to ERROR.

    Returns:
        Configured logging.Logger instance.
    """
    logger = logging.getLogger("tasmota_update")
    logger.handlers.clear()
    logger.propagate = False

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(ADR0020Formatter())
    logger.addHandler(handler)

    if quiet:
        logger.setLevel(logging.ERROR)
    elif verbose:
        logger.setLevel(logging.DEBUG)
    else:
        logger.setLevel(logging.INFO)

    return logger


# --- Data Models ---
@dataclass
class TasmotaDevice:
    """Represents an interrogated Tasmota device on the local network.

    Attributes:
        ip: IPv4 address string of the device.
        device_name: Configured human-readable device name.
        friendly_name: First friendly name or device name fallback.
        hostname: Network hostname reported by device.
        mac: Hardware MAC address string.
        firmware: Tasmota firmware version string.
        emulation: Emulation mode (0=None, 1=Belkin, 2=Hue).
        power_on_state: Boot power relay state (0=Off, 1=On, 2=Toggle, 3=Keep).
        tele_period: Telemetry publication interval in seconds.
        sleep: Dynamic sleep cycle in milliseconds (0=Disabled/low latency).
        led_state: Current LED operational state code.
        wifi_ssid: Connected Wi-Fi SSID.
        wifi_rssi: Wi-Fi RSSI signal quality percentage (0-100%).
        auth_required: Indicates whether HTTP authentication was enforced.
        raw_status: Raw dictionary returned from Tasmota Status interrogation.
    """

    ip: str
    device_name: str = "Unknown"
    friendly_name: str = "Unknown"
    hostname: str = ""
    mac: str = ""
    firmware: str = ""
    emulation: int = 0
    power_on_state: int = 3
    tele_period: int = 300
    sleep: int = 50
    led_state: int = 1
    wifi_ssid: str = ""
    wifi_rssi: int = 0
    auth_required: bool = False
    raw_status: Dict[str, Any] = field(default_factory=dict)

    @property
    def emulation_label(self) -> str:
        """Returns human-readable emulation mode description."""
        mapping = {0: "0 (None)", 1: "1 (Belkin WeMo)", 2: "2 (Hue Bridge)"}
        return mapping.get(self.emulation, f"{self.emulation} (Custom)")

    @property
    def power_on_state_label(self) -> str:
        """Returns human-readable PowerOnState description."""
        mapping = {
            0: "0 (Keep Off)",
            1: "1 (Turn On)",
            2: "2 (Toggle)",
            3: "3 (Restore Last)",
        }
        return mapping.get(self.power_on_state, str(self.power_on_state))


# --- Network Discovery & Interrogation ---
def detect_local_subnet() -> str:
    """Detects the active IPv4 /24 subnet for the primary network interface.

    Returns:
        Subnet in CIDR notation (e.g. '192.168.0.0/24'). Defaults to '192.168.0.0/24'
        if auto-detection cannot resolve a routable gateway.
    """
    fallback = "192.168.0.0/24"
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            # Use public DNS to discover default outbound interface route
            s.connect(("8.8.8.8", 80))
            local_ip = s.getsockname()[0]
            parts = local_ip.split(".")
            if len(parts) == 4:
                return f"{parts[0]}.{parts[1]}.{parts[2]}.0/24"
    except Exception:
        pass
    return fallback


def configured_subnets(cli_value: str = "") -> List[str]:
    """Chooses the subnets to scan.

    Args:
        cli_value: Value of --subnet, a comma-separated list of CIDR subnets.

    Returns:
        The --subnet values if given, else the config file's list, else the local /24.
    """
    if cli_value:
        return [item.strip() for item in cli_value.split(",") if item.strip()]
    if CONFIG_FILE.is_file():
        with CONFIG_FILE.open("rb") as handle:
            subnets = tomllib.load(handle).get("subnets", [])
        if subnets:
            return subnets
    return [detect_local_subnet()]


def make_http_request(
    url: str,
    timeout: float = DEFAULT_TIMEOUT,
    username: str = "",
    password: str = "",
) -> Tuple[int, str]:
    """Executes an HTTP GET request against a target URL with credential handling.

    Args:
        url: Full URL to request.
        timeout: Maximum seconds to wait for connection/response.
        username: Optional HTTP basic auth username.
        password: Optional HTTP basic auth password.

    Returns:
        Tuple of (HTTP status code, response body string). Returns (0, error message)
        on transport/network failures.
    """
    req = urllib.request.Request(url)
    req.add_header("User-Agent", "TasmotaFleetManager/1.0")
    req.add_header("Connection", "close")

    if username or password:
        token = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
        req.add_header("Authorization", f"Basic {token}")

    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            body = response.read().decode("utf-8", errors="replace")
            return response.status, body
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace") if hasattr(e, "read") else ""
        return e.code, body
    except urllib.error.URLError as e:
        return 0, str(e.reason)
    except TimeoutError:
        return 0, "Timeout"
    except Exception as e:
        return 0, str(e)


def version_tuple(version: str) -> Tuple[int, ...]:
    """Turns '14.2.0(tasmota)' or 'v14.2.0' into (14, 2, 0); () if unreadable."""
    number = version.split("(")[0].strip().lstrip("v")
    try:
        return tuple(int(part) for part in number.split("."))
    except ValueError:
        return ()


@functools.lru_cache(maxsize=1)
def latest_firmware() -> str:
    """Looks up the newest Tasmota release on GitHub, once per run.

    Returns:
        Version such as '16.1.0', or '' if the check failed.
    """
    status_code, body = make_http_request(LATEST_RELEASE_URL, timeout=5.0)
    if status_code != 200:
        return ""
    try:
        tag = str(json.loads(body)["tag_name"])
    except (json.JSONDecodeError, KeyError, TypeError):
        return ""
    return tag.lstrip("v") if version_tuple(tag) else ""


def firmware_label(installed: str, latest: str) -> str:
    """Formats a firmware version, with ' *' if a newer release exists."""
    if not installed:
        return "N/A"
    number = installed.split("(")[0]
    current = version_tuple(installed)
    if current and current < version_tuple(latest):
        return f"{number} *"
    return number


def firmware_note(latest: str) -> str:
    """Explains the asterisk, or says that no check was possible."""
    if not latest:
        return "Could not check for newer firmware"
    return f"* newer firmware available (latest: {latest})"


def interrogate_device(
    ip: str,
    timeout: float = DEFAULT_TIMEOUT,
    username: str = "",
    password: str = "",
) -> Optional[TasmotaDevice]:
    """Interrogates an IP to determine whether it is a Tasmota device and extracts state.

    Queries /cm?cmnd=Status 0 to parse full operational telemetry. Falls back
    to specific command probes if emulation or other fields require direct inspection.

    Args:
        ip: IPv4 address string to interrogate.
        timeout: Network timeout in seconds.
        username: Optional HTTP basic auth username.
        password: Optional HTTP basic auth password.

    Returns:
        Populated TasmotaDevice instance if target is a confirmed Tasmota device,
        or None if device is unreachable or not running Tasmota.
    """
    query_params = urllib.parse.urlencode({"cmnd": "Status 0"})
    url = f"http://{ip}/cm?{query_params}"

    status_code, body = make_http_request(url, timeout=timeout, username=username, password=password)

    auth_required = False
    if status_code == 401:
        # Routers, cameras and other devices also answer 401. Tasmota's /cm names
        # the missing parameters, so anything else is skipped and never sent credentials.
        if "Need user=" not in body:
            return None
        auth_required = True
        # Try appending user/password directly into query parameters if credentials provided
        if username or password:
            query_params = urllib.parse.urlencode({
                "user": username,
                "password": password,
                "cmnd": "Status 0",
            })
            url = f"http://{ip}/cm?{query_params}"
            status_code, body = make_http_request(url, timeout=timeout)
        else:
            # Device acknowledged Tasmota endpoint but is password-protected
            return TasmotaDevice(
                ip=ip,
                device_name=f"Tasmota-Locked ({ip})",
                auth_required=True,
            )

    if status_code != 200 or not body:
        return None

    try:
        data = json.loads(body)
    except json.JSONDecodeError:
        return None

    # Verify signature keys present in Tasmota status responses
    if not isinstance(data, dict):
        return None
    if "Status" not in data and "StatusNET" not in data and "StatusFWR" not in data:
        return None

    status_sec = data.get("Status", {})
    net_sec = data.get("StatusNET", {})
    fwr_sec = data.get("StatusFWR", {})
    log_sec = data.get("StatusLOG", {})
    prm_sec = data.get("StatusPRM", {})
    sts_sec = data.get("StatusSTS", {})
    wifi_sec = sts_sec.get("Wifi", {})

    device_name = status_sec.get("DeviceName") or f"Tasmota-{ip}"
    friendly_names = status_sec.get("FriendlyName", [])
    friendly_name = friendly_names[0] if (friendly_names and isinstance(friendly_names, list)) else device_name
    hostname = net_sec.get("Hostname", "")
    mac = net_sec.get("Mac", "")
    firmware = fwr_sec.get("Version", "")
    power_on_state = status_sec.get("PowerOnState", 3)
    tele_period = log_sec.get("TelePeriod", 300)
    sleep = prm_sec.get("Sleep", 50)
    led_state = status_sec.get("LedState", 1)
    wifi_ssid = wifi_sec.get("SSId") or (log_sec.get("SSId", [""])[0] if log_sec.get("SSId") else "")
    wifi_rssi = wifi_sec.get("RSSI", 0)

    # Interrogate Emulation value (not always in Status 0)
    emulation = 0
    emul_query = urllib.parse.urlencode({"cmnd": "Emulation"})
    emul_url = f"http://{ip}/cm?{emul_query}"
    emul_code, emul_body = make_http_request(emul_url, timeout=timeout, username=username, password=password)
    if emul_code == 200 and emul_body:
        try:
            emul_json = json.loads(emul_body)
            if isinstance(emul_json, dict) and "Emulation" in emul_json:
                emulation = int(emul_json["Emulation"])
        except (json.JSONDecodeError, ValueError):
            pass

    return TasmotaDevice(
        ip=ip,
        device_name=device_name,
        friendly_name=friendly_name,
        hostname=hostname,
        mac=mac,
        firmware=firmware,
        emulation=emulation,
        power_on_state=power_on_state,
        tele_period=tele_period,
        sleep=sleep,
        led_state=led_state,
        wifi_ssid=wifi_ssid,
        wifi_rssi=wifi_rssi,
        auth_required=auth_required,
        raw_status=data,
    )


def raise_open_file_limit(workers: int) -> None:
    """Allows one open connection per worker; macOS terminals often stop at 256."""
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    wanted = workers + 64
    if hard != resource.RLIM_INFINITY:
        wanted = min(wanted, hard)
    if soft != resource.RLIM_INFINITY and soft < wanted:
        resource.setrlimit(resource.RLIMIT_NOFILE, (wanted, hard))


def scan_subnets(
    cidrs: List[str],
    timeout: float = DEFAULT_TIMEOUT,
    workers: int = DEFAULT_WORKERS,
    username: str = "",
    password: str = "",
    progress_callback: Optional[Any] = None,
) -> List[TasmotaDevice]:
    """Scans CIDR networks together, concurrently, and returns discovered Tasmota devices.

    Args:
        cidrs: Subnets in CIDR format (e.g. ['192.168.0.0/24']).
        timeout: Individual probe timeout in seconds.
        workers: Maximum concurrent thread workers.
        username: Optional HTTP basic auth username.
        password: Optional HTTP basic auth password.
        progress_callback: Optional callable invoked as progress advances.

    Returns:
        List of confirmed TasmotaDevice objects sorted numerically by IP address.
    """
    hosts: List[str] = []
    for cidr in cidrs:
        try:
            net = ipaddress.IPv4Network(cidr, strict=False)
        except ValueError as e:
            logging.getLogger("tasmota_update").error("Invalid CIDR network '%s': %s", cidr, e)
            continue
        hosts.extend(str(ip) for ip in net.hosts())

    raise_open_file_limit(workers)
    discovered: List[TasmotaDevice] = []

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as executor:
        future_to_ip = {
            executor.submit(interrogate_device, ip, timeout, username, password): ip
            for ip in hosts
        }
        for future in concurrent.futures.as_completed(future_to_ip):
            if progress_callback:
                progress_callback()
            try:
                device = future.result()
                if device is not None:
                    discovered.append(device)
            except Exception:
                pass

    # Sort numerically by IP address
    discovered.sort(key=lambda d: [int(octet) for octet in d.ip.split(".")])
    return discovered


def send_tasmota_command(
    ip: str,
    command: str,
    dry_run: bool = False,
    timeout: float = DEFAULT_TIMEOUT,
    username: str = "",
    password: str = "",
) -> Tuple[bool, str]:
    """Dispatches a command to a single Tasmota device.

    Args:
        ip: Target device IP address.
        command: Tasmota command string (e.g. 'Emulation 0', 'TelePeriod 60').
        dry_run: When True, simulates the action without network transmission.
        timeout: Request timeout in seconds.
        username: Optional HTTP basic auth username.
        password: Optional HTTP basic auth password.

    Returns:
        Tuple of (success boolean, response/status description string).
    """
    if dry_run:
        return True, f"[DRY-RUN] Simulated execution: '{command}'"

    params = {"cmnd": command}
    if username or password:
        params["user"] = username
        params["password"] = password

    query_string = urllib.parse.urlencode(params)
    url = f"http://{ip}/cm?{query_string}"

    status_code, body = make_http_request(url, timeout=timeout, username=username, password=password)

    if status_code == 200:
        clean_body = body.strip().replace("\n", " ")
        return True, clean_body
    if status_code == 401:
        return False, "Authentication Required (HTTP 401)"
    if status_code == 0:
        return False, f"Connection Failed: {body}"
    return False, f"HTTP Error {status_code}: {body.strip()[:60]}"


def batch_execute_commands(
    targets: List[TasmotaDevice],
    command: str,
    dry_run: bool = False,
    timeout: float = DEFAULT_TIMEOUT,
    username: str = "",
    password: str = "",
    workers: int = 16,
) -> List[Tuple[TasmotaDevice, bool, str]]:
    """Executes a command across multiple Tasmota devices in parallel.

    Args:
        targets: List of TasmotaDevice instances to modify.
        command: Tasmota command string to run.
        dry_run: When True, simulates the actions.
        timeout: Request timeout in seconds per device.
        username: Optional HTTP basic auth username.
        password: Optional HTTP basic auth password.
        workers: Thread concurrency count.

    Returns:
        List of tuples: (device, success_flag, response_message).
    """
    results: List[Tuple[TasmotaDevice, bool, str]] = []

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(workers, len(targets) or 1)) as executor:
        future_map = {
            executor.submit(send_tasmota_command, dev.ip, command, dry_run, timeout, username, password): dev
            for dev in targets
        }
        for future in concurrent.futures.as_completed(future_map):
            dev = future_map[future]
            try:
                success, msg = future.result()
            except Exception as e:
                success, msg = False, f"Exception: {e}"
            results.append((dev, success, msg))

    # Sort results by IP
    results.sort(key=lambda item: [int(octet) for octet in item[0].ip.split(".")])
    return results


# --- Modern TUI Presentation & Interaction ---
def render_fleet_table(devices: List[TasmotaDevice], console: Console) -> None:
    """Renders a stylish Rich table summarizing all discovered Tasmota devices.

    Args:
        devices: Discovered Tasmota devices.
        console: Rich console instance for terminal rendering.
    """
    latest = latest_firmware()
    table = Table(
        title="Discovered Tasmota Smart Fleet",
        caption=f"Total Devices: {len(devices)}\n{firmware_note(latest)}",
        show_header=True,
        header_style="bold cyan",
        border_style="bright_blue",
    )

    table.add_column("IP Address", style="bold green", no_wrap=True)
    table.add_column("Device Name", style="white")
    table.add_column("Hostname", style="dim")
    table.add_column("MAC Address", style="dim")
    table.add_column("Firmware", style="cyan")
    table.add_column("Emulation", style="yellow")
    table.add_column("PowerOn", style="magenta")
    table.add_column("TelePeriod", style="blue")
    table.add_column("Sleep", style="green")
    table.add_column("SSID")
    table.add_column("Wi-Fi RSSI", justify="right")

    for dev in devices:
        rssi_str = f"{dev.wifi_rssi}%" if dev.wifi_rssi > 0 else "N/A"
        rssi_style = "green" if dev.wifi_rssi >= 70 else ("yellow" if dev.wifi_rssi >= 45 else "red")

        emul_display = dev.emulation_label
        if dev.emulation == 0:
            emul_display = "[dim green]0 (None)[/dim green]"
        else:
            emul_display = f"[bold amber]{emul_display}[/bold amber]"

        table.add_row(
            dev.ip,
            dev.device_name,
            dev.hostname or "N/A",
            dev.mac or "N/A",
            firmware_label(dev.firmware, latest),
            emul_display,
            dev.power_on_state_label,
            f"{dev.tele_period}s",
            f"{dev.sleep}ms",
            dev.wifi_ssid or "N/A",
            f"[{rssi_style}]{rssi_str}[/{rssi_style}]",
        )

    console.print(table)


def render_results_table(
    results: List[Tuple[TasmotaDevice, bool, str]],
    command: str,
    console: Console,
) -> None:
    """Displays a summary table of batch execution results.

    Args:
        results: List of execution result tuples (device, success, response).
        command: Command string executed.
        console: Rich console instance.
    """
    table = Table(
        title=f"Batch Execution Results: [cyan]{command}[/cyan]",
        show_header=True,
        header_style="bold blue",
        border_style="dim",
    )
    table.add_column("IP Address", style="bold")
    table.add_column("Device Name")
    table.add_column("Status", justify="center")
    table.add_column("Device Response Payload")

    for dev, success, msg in results:
        status_text = "[bold green]SUCCESS[/bold green]" if success else "[bold red]FAILED[/bold red]"
        if "[DRY-RUN]" in msg:
            status_text = "[bold cyan]DRY-RUN[/bold cyan]"

        table.add_row(dev.ip, dev.device_name, status_text, msg)

    console.print(table)


def select_target_devices_tui(devices: List[TasmotaDevice]) -> List[TasmotaDevice]:
    """Prompts the user to select one, several, or all devices using Questionary checkbox.

    Args:
        devices: Full list of discovered devices.

    Returns:
        List of user-selected TasmotaDevice instances.
    """
    if not QUESTIONARY_AVAILABLE or not sys.stdin.isatty():
        return devices

    choices = []
    for d in devices:
        title = f"{d.ip:<15} │ {d.device_name:<22} │ FW: {firmware_label(d.firmware, latest_firmware()):<10} │ Emul: {d.emulation} │ PowerOn: {d.power_on_state}"
        choices.append(questionary.Choice(title=title, value=d, checked=True))

    selected = questionary.checkbox(
        "Select target Tasmota devices to configure (Space: toggle, 'a': all, Enter: confirm):",
        choices=choices,
    ).ask()

    return selected or []


def build_parameter_menu_choice(
    console: Console,
) -> Optional[Tuple[str, str, str]]:
    """Presents the modern TUI parameter menu to select and specify a batch setting.

    Returns:
        Tuple of (setting_name, command_string, human_description), or None to exit.
    """
    if not QUESTIONARY_AVAILABLE or not sys.stdin.isatty():
        return None

    menu_choices = [
        "1. Emulation Mode (Belkin WeMo / Hue Bridge / None)",
        "2. PowerOnState (Relay boot behavior: Off / On / Toggle / Restore)",
        "3. TelePeriod (Telemetry transmission interval in seconds)",
        "4. Dynamic Sleep (Energy saving vs latency: 0ms to 250ms)",
        "5. Home Assistant Discovery (SetOption19: 0=Off, 1=On)",
        "6. Fast Switch Reaction (SetOption13: 0=Normal, 1=Instant)",
        "7. LED State (LedState: 0=Off, 1=Power, 2=Mqtt, 3=Link)",
        "8. NTP Server (NtpServer1 address)",
        "9. MQTT Host & Port (MqttHost broker address)",
        "10. OTA Firmware Upgrade URL (OtaUrl)",
        "11. Trigger OTA Firmware Upgrade (Upgrade 1)",
        "12. Reboot Devices (Restart 1)",
        "13. Custom Raw Command (Arbitrary Tasmota command)",
        "14. Exit",
    ]

    choice = questionary.select(
        "Select parameter to batch change across target devices:",
        choices=menu_choices,
    ).ask()

    if not choice or choice.startswith("14."):
        return None

    if choice.startswith("1."):
        sub = questionary.select(
            "Select Emulation Mode:",
            choices=[
                "0: Disabled / None (Recommended for clean networks)",
                "1: Belkin WeMo (Single relay Alexa discovery)",
                "2: Hue Bridge (Multi-relay Alexa/Philips discovery)",
            ],
        ).ask()
        if not sub:
            return None
        val = sub.split(":")[0].strip()
        return "Emulation", f"Emulation {val}", f"Set Emulation to {val}"

    if choice.startswith("2."):
        sub = questionary.select(
            "Select PowerOnState (state applied upon device reboot):",
            choices=[
                "0: Keep relay OFF after power loss",
                "1: Turn relay ON after power loss",
                "2: TOGGLE relay after power loss",
                "3: RESTORE previous saved power state (Default)",
            ],
        ).ask()
        if not sub:
            return None
        val = sub.split(":")[0].strip()
        return "PowerOnState", f"PowerOnState {val}", f"Set PowerOnState to {val}"

    if choice.startswith("3."):
        val = questionary.text(
            "Enter TelePeriod in seconds [10 - 3600] (Default 300):",
            default="300",
            validate=lambda t: t.isdigit() and 10 <= int(t) <= 3600 or "Enter an integer between 10 and 3600",
        ).ask()
        if not val:
            return None
        return "TelePeriod", f"TelePeriod {val}", f"Set Telemetry Period to {val}s"

    if choice.startswith("4."):
        val = questionary.text(
            "Enter Sleep in milliseconds [0=Disabled/fastest response, 50=Standard dynamic]:",
            default="50",
            validate=lambda t: t.isdigit() and 0 <= int(t) <= 250 or "Enter an integer between 0 and 250",
        ).ask()
        if not val:
            return None
        return "Sleep", f"Sleep {val}", f"Set Dynamic Sleep to {val}ms"

    if choice.startswith("5."):
        sub = questionary.select(
            "Select Home Assistant Auto-Discovery (SetOption19):",
            choices=["0: Disabled / Off", "1: Enabled / On (Native HA MQTT discovery)"],
        ).ask()
        if not sub:
            return None
        val = sub.split(":")[0].strip()
        return "SetOption19", f"SetOption19 {val}", f"Set SetOption19 (HA Discovery) to {val}"

    if choice.startswith("6."):
        sub = questionary.select(
            "Select Fast Switch Reaction (SetOption13):",
            choices=[
                "0: Normal (Supports multi-press and hold detection)",
                "1: Instant (Immediate relay switch, disables multi-press latency)",
            ],
        ).ask()
        if not sub:
            return None
        val = sub.split(":")[0].strip()
        return "SetOption13", f"SetOption13 {val}", f"Set SetOption13 (Fast Switch) to {val}"

    if choice.startswith("7."):
        sub = questionary.select(
            "Select LED State (LedState):",
            choices=[
                "0: LED Off",
                "1: LED reflects power state (Default)",
                "2: LED reflects MQTT status",
                "3: LED reflects Wi-Fi and MQTT connectivity",
            ],
        ).ask()
        if not sub:
            return None
        val = sub.split(":")[0].strip()
        return "LedState", f"LedState {val}", f"Set LedState to {val}"

    if choice.startswith("8."):
        val = questionary.text(
            "Enter NTP Server address (e.g. pool.ntp.org or local router IP):",
            default="pool.ntp.org",
        ).ask()
        if not val:
            return None
        return "NtpServer1", f"NtpServer1 {val}", f"Set NtpServer1 to '{val}'"

    if choice.startswith("9."):
        val = questionary.text("Enter MQTT Broker hostname or IP:").ask()
        if not val:
            return None
        return "MqttHost", f"MqttHost {val}", f"Set MqttHost to '{val}'"

    if choice.startswith("10."):
        val = questionary.text(
            "Enter OTA Firmware URL (.bin or .bin.gz):",
            default="http://ota.tasmota.com/tasmota/release/tasmota.bin.gz",
        ).ask()
        if not val:
            return None
        return "OtaUrl", f"OtaUrl {val}", f"Set OtaUrl to '{val}'"

    if choice.startswith("11."):
        confirm = questionary.confirm(
            "Trigger live OTA firmware upgrade on all selected devices now?",
            default=False,
        ).ask()
        if not confirm:
            return None
        return "Upgrade", "Upgrade 1", "Trigger OTA Firmware Upgrade (Upgrade 1)"

    if choice.startswith("12."):
        confirm = questionary.confirm(
            "Reboot selected devices now?",
            default=False,
        ).ask()
        if not confirm:
            return None
        return "Restart", "Restart 1", "Reboot Device (Restart 1)"

    if choice.startswith("13."):
        val = questionary.text("Enter raw Tasmota command to dispatch (e.g. 'Status 0', 'Power 0'):").ask()
        if not val:
            return None
        return "Custom", val.strip(), f"Custom Command: '{val.strip()}'"

    return None


def run_interactive_tui(
    devices: List[TasmotaDevice],
    dry_run: bool = False,
    username: str = "",
    password: str = "",
    console: Console = None,
) -> int:
    """Runs the main interactive loop for device selection and batch updates.

    Args:
        devices: Discovered Tasmota devices.
        dry_run: Dry-run simulation flag.
        username: HTTP basic auth username.
        password: HTTP basic auth password.
        console: Rich console object.

    Returns:
        Exit status code (0 for success).
    """
    if not devices:
        console.print("[bold red]No Tasmota devices found or selected.[/bold red]")
        return 1

    console.print()
    render_fleet_table(devices, console)
    console.print()

    # Step 1: Select target devices
    targets = select_target_devices_tui(devices)
    if not targets:
        console.print("[yellow]No devices selected. Exiting.[/yellow]")
        return 0

    console.print(f"[green]Selected {len(targets)} of {len(devices)} device(s) for batch operations.[/green]\n")

    # Step 2: Parameter change loop
    while True:
        param_choice = build_parameter_menu_choice(console)
        if param_choice is None:
            console.print("[cyan]Exiting Tasmota Fleet Manager.[/cyan]")
            break

        name, cmd, desc = param_choice

        # Confirmation summary
        summary_panel = Panel(
            f"[bold cyan]Action:[/bold cyan] {desc}\n"
            f"[bold cyan]Command String:[/bold cyan] [bold green]{cmd}[/bold green]\n"
            f"[bold cyan]Target Devices:[/bold cyan] {len(targets)} device(s)\n"
            f"[bold cyan]Mode:[/bold cyan] {'[bold yellow]DRY-RUN (Simulated)[/bold yellow]' if dry_run else '[bold green]LIVE EXECUTION[/bold green]'}",
            title="Batch Update Confirmation",
            border_style="cyan",
        )
        console.print(summary_panel)

        confirm = questionary.confirm(
            f"Proceed with dispatching '{cmd}' to {len(targets)} device(s)?",
            default=True,
        ).ask()

        if not confirm:
            console.print("[yellow]Operation cancelled by user.[/yellow]\n")
            continue

        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            console=console,
        ) as progress:
            task = progress.add_task(f"Dispatching '{cmd}'...", total=None)
            results = batch_execute_commands(
                targets=targets,
                command=cmd,
                dry_run=dry_run,
                username=username,
                password=password,
            )
            progress.update(task, completed=True)

        render_results_table(results, cmd, console)
        console.print()

        # Update local representations for known parameters
        if not dry_run:
            if name == "Emulation":
                try:
                    val = int(cmd.split()[-1])
                    for t in targets:
                        t.emulation = val
                except ValueError:
                    pass
            elif name == "PowerOnState":
                try:
                    val = int(cmd.split()[-1])
                    for t in targets:
                        t.power_on_state = val
                except ValueError:
                    pass
            elif name == "TelePeriod":
                try:
                    val = int(cmd.split()[-1])
                    for t in targets:
                        t.tele_period = val
                except ValueError:
                    pass
            elif name == "Sleep":
                try:
                    val = int(cmd.split()[-1])
                    for t in targets:
                        t.sleep = val
                except ValueError:
                    pass

        again = questionary.confirm(
            "Perform another batch update on the selected devices?",
            default=False,
        ).ask()
        if not again:
            break

    return 0


# --- CLI Parser & Entry Point ---
def parse_arguments() -> argparse.Namespace:
    """Parses command-line arguments using standard argparse conventions (ADR 0005).

    Returns:
        Populated argparse.Namespace object.
    """
    parser = argparse.ArgumentParser(
        description="Tasmota Fleet Scanner, Interrogator, and Batch Configuration Manager.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""\
Examples:
  # Scan the subnets in tasmota_update.toml and launch the interactive TUI:
  tasmota_update.py

  # Scan a designated subnet:
  tasmota_update.py --subnet 192.168.0.0/24

  # Target specific devices and disable emulation headlessly:
  tasmota_update.py --ips 192.168.0.81,192.168.0.84 --emulation 0

  # Simulate disabling emulation on all discovered devices (dry-run):
  tasmota_update.py --all --emulation 0 --dry-run
""",
    )

    parser.add_argument(
        "-v", "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    parser.add_argument(
        "--subnet",
        type=str,
        default="",
        help=(
            "Comma-separated subnets in CIDR format (e.g. '192.168.0.0/24'). "
            "Defaults to the list in tasmota_update.toml, else the local /24."
        ),
    )
    parser.add_argument(
        "--ips",
        type=str,
        default="",
        help="Comma-separated list of target IPs (bypasses full subnet discovery scan).",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="Select all discovered devices automatically without interactive device selection prompt.",
    )
    parser.add_argument(
        "--emulation",
        type=int,
        choices=[0, 1, 2],
        help="Batch set Emulation mode (0=None, 1=Belkin WeMo, 2=Hue Bridge).",
    )
    parser.add_argument(
        "--power-on-state",
        type=int,
        choices=[0, 1, 2, 3],
        help="Batch set PowerOnState (0=Off, 1=On, 2=Toggle, 3=Restore last state).",
    )
    parser.add_argument(
        "--tele-period",
        type=int,
        help="Batch set telemetry reporting interval in seconds (10-3600).",
    )
    parser.add_argument(
        "--sleep",
        type=int,
        help="Batch set dynamic sleep in milliseconds (0-250).",
    )
    parser.add_argument(
        "--command",
        type=str,
        help="Execute arbitrary raw Tasmota command across target devices.",
    )
    parser.add_argument(
        "--username",
        type=str,
        default=os.getenv("TASMOTA_USER", ""),
        help="HTTP basic auth username (or env TASMOTA_USER).",
    )
    parser.add_argument(
        "--password",
        type=str,
        default=os.getenv("TASMOTA_PASSWORD", ""),
        help="HTTP basic auth password (or env TASMOTA_PASSWORD).",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT,
        help=f"HTTP probe timeout in seconds (default: {DEFAULT_TIMEOUT}s).",
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=DEFAULT_WORKERS,
        help=f"Number of parallel threads for scanning (default: {DEFAULT_WORKERS}).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Simulate execution without modifying device state.",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable verbose debug logging.",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="Suppress informational log messages.",
    )

    return parser.parse_args()


def main() -> int:
    """Main application entry point.

    Returns:
        Process exit code (0 for success, non-zero on failure).
    """
    args = parse_arguments()
    logger = setup_logger(verbose=args.verbose, quiet=args.quiet)
    console = Console() if RICH_AVAILABLE else None

    # Step 1: Determine target IPs or scan subnet
    discovered: List[TasmotaDevice] = []

    if args.ips:
        ip_list = [ip.strip() for ip in args.ips.split(",") if ip.strip()]
        logger.info(f"Interrogating {len(ip_list)} specified target IP(s)...")
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(len(ip_list), args.concurrency)) as executor:
            future_to_ip = {
                executor.submit(interrogate_device, ip, args.timeout, args.username, args.password): ip
                for ip in ip_list
            }
            for fut in concurrent.futures.as_completed(future_to_ip):
                ip = future_to_ip[fut]
                try:
                    dev = fut.result()
                    if dev:
                        discovered.append(dev)
                    else:
                        logger.warning(f"Device at {ip} did not respond or is not a Tasmota device")
                except Exception as e:
                    logger.error(f"Error interrogating {ip}: {e}")
        discovered.sort(key=lambda d: [int(octet) for octet in d.ip.split(".")])
    else:
        cidrs = configured_subnets(args.subnet)
        label = ", ".join(cidrs)
        logger.info(f"Scanning {label} for Tasmota devices (timeout: {args.timeout}s)...")
        scan_options = dict(
            cidrs=cidrs,
            timeout=args.timeout,
            workers=args.concurrency,
            username=args.username,
            password=args.password,
        )

        if RICH_AVAILABLE and sys.stdin.isatty() and not args.quiet:
            with Progress(
                SpinnerColumn(),
                TextColumn("[progress.description]{task.description}"),
                console=console,
            ) as progress:
                task = progress.add_task(f"Scanning {label}...", total=None)
                discovered = scan_subnets(**scan_options)
                progress.update(task, completed=True)
        else:
            discovered = scan_subnets(**scan_options)

        logger.info(f"Scan complete: Found {len(discovered)} Tasmota device(s)")

    if not discovered:
        logger.warning("No Tasmota devices found.")
        return 0

    # Determine command if specified via CLI flags
    cli_commands: List[Tuple[str, str]] = []
    if args.emulation is not None:
        cli_commands.append(("Emulation", f"Emulation {args.emulation}"))
    if args.power_on_state is not None:
        cli_commands.append(("PowerOnState", f"PowerOnState {args.power_on_state}"))
    if args.tele_period is not None:
        cli_commands.append(("TelePeriod", f"TelePeriod {args.tele_period}"))
    if args.sleep is not None:
        cli_commands.append(("Sleep", f"Sleep {args.sleep}"))
    if args.command:
        cli_commands.append(("Custom", args.command.strip()))

    # If CLI commands are provided or --all is flagged in non-interactive environment
    if cli_commands:
        targets = discovered
        if not args.all and sys.stdin.isatty() and QUESTIONARY_AVAILABLE:
            if RICH_AVAILABLE:
                render_fleet_table(discovered, console)
            targets = select_target_devices_tui(discovered)
            if not targets:
                logger.warning("No devices selected. Exiting.")
                return 0

        for name, cmd in cli_commands:
            logger.info(f"Dispatching '{cmd}' to {len(targets)} device(s) (dry_run={args.dry_run})...")
            results = batch_execute_commands(
                targets=targets,
                command=cmd,
                dry_run=args.dry_run,
                username=args.username,
                password=args.password,
            )
            if RICH_AVAILABLE and console:
                render_results_table(results, cmd, console)
            else:
                for dev, success, msg in results:
                    status_lbl = "SUCCESS" if success else "FAILED"
                    logger.info(f"[{status_lbl}] {dev.ip} ({dev.device_name}): {msg}")

        return 0

    # If running interactively, launch modern TUI menu
    if sys.stdin.isatty() and QUESTIONARY_AVAILABLE and RICH_AVAILABLE:
        return run_interactive_tui(
            devices=discovered,
            dry_run=args.dry_run,
            username=args.username,
            password=args.password,
            console=console,
        )

    # Fallback non-interactive summary display
    if RICH_AVAILABLE and console:
        render_fleet_table(discovered, console)
    else:
        latest = latest_firmware()
        logger.info(firmware_note(latest))
        for dev in discovered:
            logger.info(
                f"{dev.ip:<15} {dev.device_name:<20} FW: {firmware_label(dev.firmware, latest):<12} Emul: {dev.emulation} PowerOn: {dev.power_on_state}"
            )

    return 0


if __name__ == "__main__":
    sys.exit(main())
