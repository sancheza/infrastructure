"""Reads radio settings and counters from an ASUS access point with MediaTek
radios over SSH.

The commands change no setting. `show stainfo` makes the driver print its
station table into the access point's kernel log, which is where it is read.
Only named settings are read from the driver files, so passwords and WPS codes
never leave the access point.
"""

import re
import subprocess
from typing import Any, Dict, List, Optional

RADIOS = (("ra0", "2.4", "wl0", 0), ("rai0", "5", "wl1", 6))

_SAMPLE_COMMAND = (
    "for i in ra0 rai0; do echo @@STAT $i; iwpriv $i stat | "
    "grep -E '^(Tx success|Tx fail|Rx success|Rx with CRC)'; done; "
    "iwpriv rai0 show stainfo >/dev/null 2>&1; echo @@STATIONS; "
    "dmesg | tail -n 300"
)
_FULL_COMMAND = (
    "echo @@UPTIME; cat /proc/uptime; "
    "echo @@EVENTS; dmesg | grep -E '(New|Del) Sta:' | tail -n 80; "
    "echo @@MODEL; nvram get productid; "
    "echo @@NVRAM; for w in wl0 wl1; do for k in channel 1_bss_enabled "
    "2_bss_enabled 3_bss_enabled; do case $k in channel) n=${w}_$k;; "
    "*) n=$w.$k;; esac; echo $n=$(nvram get $n); done; done; "
    "echo @@DAT; grep -E '^(HT_BW|VHT_BW|TxPower|AutoChannelSelect)=' "
    "/etc/Wireless/RT2860/DBDC_card0.dat; "
    "echo @@IWCONFIG; iwconfig 2>/dev/null; "
    "echo @@FLAGS; for i in $(ls /sys/class/net | grep -E '^(ra|rai)[0-9]'); "
    "do echo $i $(cat /sys/class/net/$i/flags); done; "
    "echo @@BRIDGE; brctl show; "
    # The driver returns about 1000 characters; ask again from the next entry.
    "for i in ra0 rai0; do echo @@SURVEY $i; s=0; while [ $s -lt 96 ]; do "
    "out=$(iwpriv $i get_site_survey $s); echo \"$out\"; "
    "n=$(echo \"$out\" | grep -oiE '([0-9a-f]{2}:){5}[0-9a-f]{2} +[^ ]+ +[^ ]+ "
    "+[0-9]+ +11' | wc -l); [ $n -eq 0 ] && break; s=$((s+n)); done; done; "
    + _SAMPLE_COMMAND
)

_STATION = re.compile(
    r"([0-9A-F]{2}(?::[0-9A-F]{2}){5})\s+STA\s+(?:\d+\s+){6}"
    r"(-?\d+(?:/-?\d+)+)\s+\S+\s+(\S+)\s+\S+\s+\S+\s+\S+\s+\d+\s+(\d+)/(\d+)")
# The driver can send the whole list with no line breaks between entries.
_SURVEY = re.compile(
    r"(?<!\S)(\d{1,3}) +(.{0,33}?) *([0-9a-f]{2}(?::[0-9a-f]{2}){5}) +\S+ +\S+"
    r" +(\d+) +11[a-z/]+", re.IGNORECASE)


_SCAN_COMMAND = (
    "iwpriv ra0 set SiteSurvey=1; iwpriv rai0 set SiteSurvey=1; sleep 8; ")


class AccessPointError(Exception):
    """The access point could not be read."""


def sections(output: str) -> Dict[str, str]:
    """Splits command output at its `@@NAME [argument]` marker lines."""
    result: Dict[str, List[str]] = {}
    name = ""
    for line in output.splitlines():
        if line.startswith("@@"):
            name = line[2:].strip()
            result[name] = []
        elif name:
            result[name].append(line)
    return {key: "\n".join(lines) for key, lines in result.items()}


def parse_counters(text: str) -> Dict[str, int]:
    """Reads the cumulative packet counters from `iwpriv <radio> stat`."""
    counters = {}
    for label, key in (("Tx success", "tx_ok"), ("Tx fail count", "tx_fail"),
                       ("Rx success", "rx_ok"), ("Rx with CRC", "rx_crc")):
        match = re.search(rf"^{label}\s*=\s*(\d+)", text, re.MULTILINE)
        if match:
            counters[key] = int(match.group(1))
    return counters


def parse_stations(dmesg: str) -> List[Dict[str, Any]]:
    """Reads the newest station table from the kernel log.

    Args:
        dmesg: Kernel log text that ends with a `show stainfo` dump.

    Returns:
        One record per station. `ap_tx_mbps` is the rate the access point sends
        at, which is the station's receive rate.
    """
    latest = dmesg.rsplit("Show_MacTable_Proc", 1)[-1]
    stations: Dict[str, Dict[str, Any]] = {}
    last: Optional[str] = None
    for line in latest.splitlines():
        match = _STATION.search(line.upper())
        if match:
            last = match.group(1)
            signals = [int(v) for v in match.group(2).split("/")
                       if int(v) != -127]
            stations[last] = {
                "mac": last,
                "rssi_dbm": max(signals) if signals else None,
                "band": "5" if match.group(3).startswith("80M") else None,
                "ap_tx_mbps": int(match.group(4)),
                "ap_rx_mbps": int(match.group(5)),
            }
            continue
        radio = re.search(r"\bwdev(\d+)\b", line)
        if radio and last:
            stations[last]["band"] = "2.4" if int(radio.group(1)) < 6 else "5"
    return list(stations.values())


def parse_iwconfig(text: str) -> Dict[str, Dict[str, Any]]:
    """Reads each wireless interface's network name, channel and address."""
    interfaces: Dict[str, Dict[str, Any]] = {}
    for block in re.split(r"\n(?=\S)", text.strip()):
        name = block.split()[0] if block.split() else ""
        ssid = re.search(r'ESSID:"(.*)"', block)
        if not name or not ssid:
            continue
        channel = re.search(r"Channel=(\d+)", block)
        address = re.search(r"Access Point:\s*([0-9A-Fa-f:]{17})", block)
        interfaces[name] = {
            "ssid": ssid.group(1),
            "channel": int(channel.group(1)) if channel else None,
            "bssid": address.group(1).upper() if address else None,
        }
    return interfaces


def parse_bridge(text: str) -> List[str]:
    """Lists the interfaces that belong to any bridge in `brctl show`."""
    members = []
    for line in text.splitlines()[1:]:
        parts = line.split()
        if len(parts) == 4:
            members.append(parts[3])
        elif len(parts) == 1:
            members.append(parts[0])
    return members


def parse_survey(text: str) -> List[Dict[str, Any]]:
    """Reads the neighbor list the access point already holds."""
    found = {match.group(3).upper(): {
        "channel": int(match.group(1)),
        "ssid": match.group(2).strip(),
        "bssid": match.group(3).upper(),
        "signal_percent": int(match.group(4)),
    } for match in _SURVEY.finditer(text)}
    return list(found.values())


def parse_events(log: str, uptime_s: float) -> List[Dict[str, Any]]:
    """Reads device join and leave lines from the kernel log.

    Returns:
        `{mac, joined, age_s}` per event.
    """
    return [{"mac": mac.upper(), "joined": kind == "New",
             "age_s": max(uptime_s - float(at), 0.0)}
            for at, kind, mac in re.findall(
                r"\[\s*([\d.]+)\]\s+(New|Del) Sta:([0-9a-fA-F:]{17})", log)]


def _setting(dat: str, key: str, index: int) -> Optional[int]:
    """Returns one value of a `;`-separated driver setting."""
    match = re.search(rf"^{key}=([\d;]+)", dat, re.MULTILINE)
    if not match:
        return None
    values = [v for v in match.group(1).split(";") if v]
    return int(values[index]) if index < len(values) else None


def parse_full(output: str) -> Dict[str, Any]:
    """Turns the full command output into radios, interfaces and stations.

    Args:
        output: Text printed by the full read command.

    Returns:
        `{model, radios, interfaces, stations}`.

    Raises:
        AccessPointError: The output holds no wireless interfaces.
    """
    parts = sections(output)
    interfaces = parse_iwconfig(parts.get("IWCONFIG", ""))
    if not interfaces:
        raise AccessPointError("no wireless interfaces in the reply")
    nvram = dict(line.split("=", 1) for line in
                 parts.get("NVRAM", "").splitlines() if "=" in line)
    flags = dict(line.split() for line in parts.get("FLAGS", "").splitlines()
                 if len(line.split()) == 2)
    bridged = parse_bridge(parts.get("BRIDGE", ""))
    for name, item in interfaces.items():
        item["name"] = name
        item["up"] = bool(int(flags.get(name, "0"), 16) & 1)
        item["bridged"] = name in bridged
    dat = parts.get("DAT", "")
    radios = []
    for position, (name, band, nv, offset) in enumerate(RADIOS):
        item = interfaces.get(name)
        if not item or item["channel"] is None:
            continue
        wide = _setting(dat, "HT_BW", offset)
        very_wide = _setting(dat, "VHT_BW", offset)
        width = None
        if wide is not None:
            width = 40 if wide else 20
            if wide and band == "5" and very_wide:
                width = {1: 80, 2: 160}.get(very_wide, 80)
        auto = (nvram.get(f"{nv}_channel") == "0"
                or _setting(dat, "AutoChannelSelect", position) not in (0, None))
        radios.append({
            "interface": name, "band": band, "channel": item["channel"],
            "width": width, "auto": auto, "ssid": item["ssid"],
            "bssid": item["bssid"], "up": item["up"],
            "tx_power_percent": _setting(dat, "TxPower", position),
            "counters": parse_counters(parts.get(f"STAT {name}", "")),
            "neighbors": parse_survey(parts.get(f"SURVEY {name}", "")),
        })
    model = parts.get("MODEL", "").strip()
    uptime = parts.get("UPTIME", "").split()
    return {"model": model, "radios": radios,
            "uptime_s": float(uptime[0]) if uptime else None,
            "events": parse_events(parts.get("EVENTS", ""),
                                   float(uptime[0]) if uptime else 0.0),
            "interfaces": list(interfaces.values()),
            "stations": parse_stations(parts.get("STATIONS", ""))}


def parse_sample(output: str) -> Dict[str, Any]:
    """Turns the short command output into counters and stations."""
    parts = sections(output)
    return {
        "counters": {name: parse_counters(parts.get(f"STAT {name}", ""))
                     for name, *_ in RADIOS},
        "stations": parse_stations(parts.get("STATIONS", "")),
    }


def run_ssh(host: str, command: str, user: str = "admin",
            identity: Optional[str] = None, timeout: float = 25) -> str:
    """Runs one command on the access point and returns its output.

    Raises:
        AccessPointError: SSH failed or timed out.
    """
    argv = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
            "-o", "StrictHostKeyChecking=accept-new"]
    if identity:
        argv += ["-i", identity]
    argv += [f"{user}@{host}", command]
    try:
        result = subprocess.run(argv, capture_output=True, text=True,
                                errors="replace", timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise AccessPointError(type(error).__name__) from error
    if result.returncode == 255:
        lines = result.stderr.strip().splitlines()
        raise AccessPointError(lines[-1] if lines else "SSH failed")
    return result.stdout


def read_full(host: str, scan: bool = False, **ssh: Any) -> Dict[str, Any]:
    """Reads settings, interfaces, neighbors, counters and stations.

    Args:
        host: Access point address.
        scan: First scan for nearby networks. Devices may stall briefly.
    """
    command = (_SCAN_COMMAND if scan else "") + _FULL_COMMAND
    return parse_full(run_ssh(host, command, timeout=60, **ssh))


def read_sample(host: str, **ssh: Any) -> Dict[str, Any]:
    """Reads only counters and stations."""
    return parse_sample(run_ssh(host, _SAMPLE_COMMAND, **ssh))
