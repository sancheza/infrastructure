"""core.zyxel_snmp

Read-only SNMP reader and configuration checks for a Zyxel GS1900 switch.

Only `snmpwalk` is run, so nothing on the switch can change. The community string
is handed to `snmpwalk` through a private temporary configuration file and never
appears on a command line, in output, or in an error message.

Compliance: dev ADR 0004, ADR 0034.
"""

from dataclasses import dataclass, field
import os
from pathlib import Path
import subprocess
import tempfile
from typing import Callable, Dict, List, Optional, Set, Tuple

SNMPWALK = "/usr/bin/snmpwalk"
TIMEOUT_SECONDS = 4

OID_SYS_DESCR = ".1.3.6.1.2.1.1.1"
OID_ZYXEL_FIRMWARE = ".1.3.6.1.4.1.890.1.15.3.1.6"
OID_ZYXEL_HARDWARE = ".1.3.6.1.4.1.890.1.15.3.1.15"
OID_FDB_PORT = ".1.3.6.1.2.1.17.7.1.2.2.1.2"
OID_SYS_NAME = ".1.3.6.1.2.1.1.5"
OID_SYS_UPTIME = ".1.3.6.1.2.1.1.3"
OID_IF_NAME = ".1.3.6.1.2.1.31.1.1.1.1"
OID_IF_ALIAS = ".1.3.6.1.2.1.31.1.1.1.18"
OID_IF_HIGH_SPEED = ".1.3.6.1.2.1.31.1.1.1.15"
OID_IF_OPER = ".1.3.6.1.2.1.2.2.1.8"
OID_IF_IN_ERRORS = ".1.3.6.1.2.1.2.2.1.14"
OID_IF_OUT_ERRORS = ".1.3.6.1.2.1.2.2.1.20"
OID_BRIDGE_PORT_IF = ".1.3.6.1.2.1.17.1.4.1.2"
OID_VLAN_NAME = ".1.3.6.1.2.1.17.7.1.4.3.1.1"
OID_VLAN_EGRESS = ".1.3.6.1.2.1.17.7.1.4.3.1.2"
OID_VLAN_UNTAGGED = ".1.3.6.1.2.1.17.7.1.4.3.1.4"
OID_PVID = ".1.3.6.1.2.1.17.7.1.4.5.1.1"

# walk(oid, as_hex) returns (index suffix, value) pairs.
Walker = Callable[[str, bool], List[Tuple[str, str]]]


class SnmpError(Exception):
    """The switch could not be read."""


@dataclass
class Port:
    """One switch port."""

    number: int
    name: str = ""
    alias: str = ""
    up: bool = False
    speed_mbps: int = 0
    in_errors: int = 0
    out_errors: int = 0
    pvid: Optional[int] = None

    @property
    def physical(self) -> bool:
        """True for a front-panel port; false for a virtual port."""
        return "Ethernet" in self.name


@dataclass
class Vlan:
    """One VLAN and its member ports (bridge port numbers)."""

    vlan_id: int
    name: str = ""
    member: Set[int] = field(default_factory=set)
    untagged: Set[int] = field(default_factory=set)

    @property
    def tagged(self) -> Set[int]:
        """Ports that carry this VLAN with a tag."""
        return self.member - self.untagged


@dataclass
class Snapshot:
    """Everything read from the switch."""

    description: str = ""
    firmware: str = ""
    hardware: str = ""
    name: str = ""
    uptime: str = ""
    macs: Dict[str, int] = field(default_factory=dict)
    ports: Dict[int, Port] = field(default_factory=dict)
    vlans: Dict[int, Vlan] = field(default_factory=dict)


@dataclass
class Finding:
    """One result of the checks."""

    level: str
    message: str


def parse_walk(text: str, base: str) -> List[Tuple[str, str]]:
    """Splits `snmpwalk -On -Oq` output into (index suffix, value) pairs.

    Args:
        text: Raw snmpwalk output.
        base: The OID that was walked, with a leading dot.

    Returns:
        Pairs of the part of the OID after `base`, and the value without quotes.
    """
    rows: List[Tuple[str, str]] = []
    prefix = base.rstrip(".") + "."
    for line in text.splitlines():
        oid, _, value = line.strip().partition(" ")
        if not oid.startswith(prefix):
            continue
        rows.append((oid[len(prefix):], value.strip().strip('"')))
    return rows


def ports_from_bitmap(hex_text: str) -> Set[int]:
    """Returns the port numbers set in an SNMP port bitmap.

    Port 1 is the highest bit of the first byte.

    Args:
        hex_text: Bytes in hex, with or without spaces.
    """
    digits = "".join(hex_text.split())
    ports: Set[int] = set()
    for byte_index in range(len(digits) // 2):
        byte = int(digits[byte_index * 2:byte_index * 2 + 2], 16)
        for bit in range(8):
            if byte & (0x80 >> bit):
                ports.add(byte_index * 8 + bit + 1)
    return ports


def make_walker(host: str, community: str,
                runner: Callable[..., "subprocess.CompletedProcess[str]"]
                = subprocess.run) -> Walker:
    """Builds a walker that reads the switch with `snmpwalk`.

    Args:
        host: Switch address.
        community: Read-only community string. Passed in a private temporary
            configuration file, never on the command line.
        runner: Replaceable for tests.
    """

    def walk(oid: str, as_hex: bool = False) -> List[Tuple[str, str]]:
        with tempfile.TemporaryDirectory() as directory:
            conf = Path(directory) / "snmp.conf"
            descriptor = os.open(conf, os.O_WRONLY | os.O_CREAT, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                handle.write(f"defCommunity {community}\ndefVersion 2c\n")
            options = ["-On", "-Oq"] + (["-Ox"] if as_hex else [])
            command = [SNMPWALK, "-v2c", *options, "-m", "", "-t",
                       str(TIMEOUT_SECONDS), "-r", "1", host, oid]
            env = dict(os.environ, SNMPCONFPATH=directory)
            result = runner(command, capture_output=True, text=True, env=env,
                            check=False)
        if result.returncode != 0:
            raise SnmpError(f"snmpwalk {oid} failed with exit status "
                            f"{result.returncode}")
        return parse_walk(result.stdout, oid)

    return walk


def _numbers(rows: List[Tuple[str, str]]) -> Dict[int, str]:
    return {int(index.split(".")[-1]): value for index, value in rows}


def collect(walk: Walker) -> Snapshot:
    """Reads the system, port and VLAN tables.

    Args:
        walk: Function that reads one table.

    Raises:
        SnmpError: The switch did not answer.
    """
    snap = Snapshot()
    descr = walk(OID_SYS_DESCR, False)
    if not descr:
        raise SnmpError("the switch returned no system description")
    snap.description = descr[0][1]
    snap.firmware = (walk(OID_ZYXEL_FIRMWARE, False) or [("", "")])[0][1]
    snap.hardware = (walk(OID_ZYXEL_HARDWARE, False) or [("", "")])[0][1]
    snap.name = (walk(OID_SYS_NAME, False) or [("", "")])[0][1]
    snap.uptime = (walk(OID_SYS_UPTIME, False) or [("", "")])[0][1]

    names = _numbers(walk(OID_IF_NAME, False))
    aliases = _numbers(walk(OID_IF_ALIAS, False))
    speeds = _numbers(walk(OID_IF_HIGH_SPEED, False))
    oper = _numbers(walk(OID_IF_OPER, False))
    in_err = _numbers(walk(OID_IF_IN_ERRORS, False))
    out_err = _numbers(walk(OID_IF_OUT_ERRORS, False))
    bridge_to_if = {int(k): int(v)
                    for k, v in _numbers(walk(OID_BRIDGE_PORT_IF, False)).items()}
    for bridge_port, if_index in bridge_to_if.items():
        snap.ports[bridge_port] = Port(
            number=bridge_port,
            name=names.get(if_index, ""),
            alias=aliases.get(if_index, ""),
            up=oper.get(if_index, "").startswith("up")
            or oper.get(if_index) == "1",
            speed_mbps=int(speeds.get(if_index, "0") or 0),
            in_errors=int(in_err.get(if_index, "0") or 0),
            out_errors=int(out_err.get(if_index, "0") or 0))
    for bridge_port, value in _numbers(walk(OID_PVID, False)).items():
        if bridge_port in snap.ports:
            snap.ports[bridge_port].pvid = int(value)

    vlan_names = _numbers(walk(OID_VLAN_NAME, False))
    egress = _numbers(walk(OID_VLAN_EGRESS, True))
    untagged = _numbers(walk(OID_VLAN_UNTAGGED, True))
    for vlan_id, name in vlan_names.items():
        snap.vlans[vlan_id] = Vlan(
            vlan_id=vlan_id, name=name,
            member=ports_from_bitmap(egress.get(vlan_id, "")),
            untagged=ports_from_bitmap(untagged.get(vlan_id, "")))
    for index, value in walk(OID_FDB_PORT, False):
        octets = index.split(".")[-6:]
        mac = ":".join(f"{int(o):02X}" for o in octets)
        snap.macs[mac] = int(value)
    return snap


def port_ranges(ports: Set[int]) -> str:
    """Formats port numbers as ranges, for example `1-3,5`."""
    ordered = sorted(ports)
    parts: List[str] = []
    start = prev = None
    for number in ordered + [None]:
        if start is None:
            start = prev = number
        elif number is not None and number == prev + 1:
            prev = number
        else:
            parts.append(str(start) if start == prev else f"{start}-{prev}")
            start = prev = number
    return ",".join(parts) or "-"


def check(snap: Snapshot, expected_firmware: Optional[str] = None
          ) -> List[Finding]:
    """Applies the configuration checks that SNMP can answer.

    Args:
        snap: What was read from the switch.
        expected_firmware: Text that must appear in the system description.
    """
    found: List[Finding] = []
    if expected_firmware and expected_firmware not in snap.firmware:
        found.append(Finding("WARNING", f"Firmware does not match "
                             f"{expected_firmware}: {snap.firmware}"))
    if set(snap.vlans) <= {1}:
        found.append(Finding("INFO", "Only VLAN 1 exists; no VLANs are "
                             "configured."))
    for number, port in sorted(snap.ports.items()):
        if not port.physical:
            continue
        label = f"Port {number} ({port.alias or port.name})"
        if port.up and 0 < port.speed_mbps < 1000:
            found.append(Finding("WARNING", f"{label} linked at "
                                 f"{port.speed_mbps} Mbit/s, below 1000: "
                                 "check the cable and the device."))
        if port.in_errors or port.out_errors:
            found.append(Finding("WARNING", f"{label} has {port.in_errors} "
                                 f"receive and {port.out_errors} transmit "
                                 "errors since the counters last reset."))
        owners = [v.vlan_id for v in snap.vlans.values()
                  if number in v.untagged]
        if owners and port.pvid is not None and port.pvid not in owners:
            found.append(Finding("WARNING", f"{label} is untagged in VLAN "
                                 f"{owners} but its default VLAN is "
                                 f"{port.pvid}: untagged frames from the "
                                 "device land in the wrong VLAN."))
        if port.up and not port.alias:
            found.append(Finding("INFO", f"{label} is in use but has no "
                                 "description."))
    for vlan in sorted(snap.vlans.values(), key=lambda v: v.vlan_id):
        if vlan.vlan_id != 1 and not vlan.member:
            found.append(Finding("INFO", f"VLAN {vlan.vlan_id} "
                                 f"({vlan.name}) has no member ports."))
    return found
