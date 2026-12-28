#!/usr/bin/env python3
"""scripts/zyxel_snmp_audit.py

Reads a Zyxel GS1900 switch over SNMP with a read-only community and reports
its firmware, ports, VLANs and the configuration problems SNMP can show.
Nothing on the switch is changed. The community string is never printed.

Reads `ZYXEL_SNMP_RO_COMMUNITY` from the environment or an env file (default:
`~/dev/infrastructure/.env.ai`).

Usage:
    zyxel_snmp_audit.py --host 192.0.2.9
    zyxel_snmp_audit.py --host 192.0.2.9 --expect-firmware "V2.90(AAHJ.4)"
"""

import argparse
import os
from pathlib import Path
import shutil
import sys
from typing import Optional

VERSION = "1.0.0"
REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ENV_FILE = REPO_ROOT / ".env.ai"
ENV_NAME = "ZYXEL_SNMP_RO_COMMUNITY"


def build_parser() -> argparse.ArgumentParser:
    """Builds the command-line parser."""
    parser = argparse.ArgumentParser(
        description="Read-only audit of a Zyxel GS1900 switch over SNMP.",
        epilog="Example: zyxel_snmp_audit.py --host 192.0.2.9 "
               "--expect-firmware 'V2.90(AAHJ.4)'")
    parser.add_argument("-v", "--version", action="version",
                        version=f"%(prog)s {VERSION}")
    parser.add_argument("--host", required=True, help="Switch address")
    parser.add_argument("--env-file", type=Path, default=DEFAULT_ENV_FILE,
                        help="Env file holding the community string")
    parser.add_argument("--reservations", type=Path, default=None,
                        help="MAC,IP,Name file used to name devices on ports "
                             "(default: the live reservation list)")
    parser.add_argument("--expect-firmware", default=None,
                        help="Text the firmware description must contain")
    return parser


def load_names(path: Path) -> dict:
    """Maps MAC address to host name from the reservation list."""
    names: dict = {}
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            fields = [f.strip() for f in line.split(",")]
            if len(fields) >= 3 and not line.startswith("#"):
                names[fields[0].upper()] = fields[-1]
    return names


def main(argv: Optional[list] = None) -> int:
    """Runs the audit."""
    args = build_parser().parse_args(argv)
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    from core import env_file
    from core import reservation_list
    from core import zyxel_snmp

    community = (os.environ.get(ENV_NAME)
                 or env_file.read_env_file(args.env_file).get(ENV_NAME))
    if not community:
        print(f"error: {ENV_NAME} is not set in the environment or "
              f"{args.env_file}.", file=sys.stderr)
        return 1
    if not shutil.which(zyxel_snmp.SNMPWALK):
        print(f"error: {zyxel_snmp.SNMPWALK} not found; install net-snmp.",
              file=sys.stderr)
        return 1
    try:
        snap = zyxel_snmp.collect(zyxel_snmp.make_walker(args.host, community))
    except zyxel_snmp.SnmpError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1

    print(f"Switch: {snap.name or '-'} at {args.host}")
    print(f"Model: {snap.description}, hardware {snap.hardware or '-'}")
    print(f"Firmware: {snap.firmware or '-'}")
    print(f"Uptime: {snap.uptime}\n")
    print("Ports")
    print(f"{'Port':<5}{'Link':<6}{'Mbit/s':<8}{'Untagged VLAN':<15}"
          f"{'Tagged VLANs':<14}{'Errors in/out':<15}Description")
    for number, port in sorted(snap.ports.items()):
        if not port.physical:
            continue
        untagged = [v.vlan_id for v in snap.vlans.values()
                    if number in v.untagged]
        tagged = [v.vlan_id for v in snap.vlans.values()
                  if number in v.tagged]
        print(f"{number:<5}{'up' if port.up else 'down':<6}"
              f"{port.speed_mbps if port.up else '-':<8}"
              f"{zyxel_snmp.port_ranges(untagged):<15}{zyxel_snmp.port_ranges(tagged):<14}"
              f"{str(port.in_errors) + '/' + str(port.out_errors):<15}"
              f"{port.alias}")
    print("\nVLANs")
    print(f"{'ID':<6}{'Name':<20}{'Untagged ports':<18}Tagged ports")
    for vlan in sorted(snap.vlans.values(), key=lambda v: v.vlan_id):
        print(f"{vlan.vlan_id:<6}{vlan.name:<20}"
              f"{zyxel_snmp.port_ranges(vlan.untagged):<18}{zyxel_snmp.port_ranges(vlan.tagged)}")
    names = load_names(args.reservations or reservation_list.current_file(
        reservation_list.service_url())[0])
    print("\nDevices seen on each port (MAC table; names from the "
          "reservation list)")
    for number, port in sorted(snap.ports.items()):
        macs = sorted(m for m, p in snap.macs.items() if p == number)
        if not port.physical or not macs:
            continue
        known = sorted(names[m] for m in macs if m in names)
        shown = ", ".join(known[:8]) + (", ..." if len(known) > 8 else "")
        print(f"{number:<5}{len(macs)} MAC(s): {shown or '-'}"
              f"{'; ' + str(len(macs) - len(known)) + ' unnamed' if len(macs) > len(known) else ''}")
    print("\nFindings")
    findings = zyxel_snmp.check(snap, args.expect_firmware)
    for finding in findings:
        print(f"{finding.level:<8} {finding.message}")
    if not findings:
        print("None.")
    print("\nNot readable over SNMP; check in the web interface: which "
          "management services are on (HTTP, HTTPS, SSH, Telnet), access "
          "control lists, spanning tree, storm control, IGMP snooping, the "
          "management VLAN, and the SNMP community list.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
