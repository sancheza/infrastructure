#!/usr/bin/env python3
"""wifi_diag.py

Finds why Wi-Fi drops packets or stalls when the signal looks strong: channel
overlap between access points, duplicate broadcasts, failed-packet rates, this
computer's link and IP settings, and a multi-target ping test. Read-only.

Usage:
    wifi_diag.py                          # dashboard
    wifi_diag.py --spot-test              # dashboard, start a spot test
    wifi_diag.py --report                 # print findings and exit
    wifi_diag.py --spot-test --json       # report as JSON
    wifi_diag.py --dry-run                # show what would be contacted
"""

import argparse
import json
import pathlib
import sys
from typing import List, Optional

VERSION = "1.6.0"


def build_parser() -> argparse.ArgumentParser:
    """Builds the command-line parser."""
    parser = argparse.ArgumentParser(
        description="Wi-Fi contention, packet loss and channel diagnostics. "
                    "Changes nothing on access points or DHCP.",
        epilog="Settings are read from wifi_diag.toml beside this script "
               "(not committed); start from wifi_diag.example.toml. On macOS, run "
               "'sudo -v' first to add the channel busy figure; do "
               "not run the tool itself with sudo, which hides your SSH key.")
    parser.add_argument("-v", "--version", action="version",
                        version=f"%(prog)s {VERSION}")
    parser.add_argument("--spot-test", action="store_true",
                        help="Ping all targets while watching the radios")
    parser.add_argument("--duration", type=float, default=30,
                        help="Spot test seconds (default: %(default)s)")
    parser.add_argument("--interval", type=float, default=0.2,
                        help="Seconds between pings, at least 0.1 "
                             "(default: %(default)s)")
    parser.add_argument("--scan", action="store_true",
                        help="With --report or --json: have the ASUS units scan "
                             "for nearby networks first; devices may stall")
    parser.add_argument("--watch", type=float, default=60,
                        help="Seconds to count failed packets when there is no "
                             "spot test; 0 skips it (default: %(default)s)")
    parser.add_argument("--routers",
                        help="ASUS access point addresses, comma separated")
    parser.add_argument("--config", type=pathlib.Path,
                        help="Settings file")
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--report", action="store_true",
                        help="Print findings and channel plan, no dashboard")
    output.add_argument("--json", action="store_true",
                        help="Print the full report as JSON")
    parser.add_argument("-n", "--dry-run", action="store_true",
                        help="List what would be read and pinged, then exit")
    return parser


def print_report(report: dict) -> None:
    """Prints findings, the channel plan and any spot test."""
    from rich.console import Console
    from rich.table import Table
    import wifi_diag_app
    console = Console()
    for item in report["findings"]:
        console.print(f"[{wifi_diag_app.STYLES[item['severity']]}] "
                      f"{item['severity']:<8} [/] ", end="")
        console.print(item["title"], style="bold", markup=False)
        console.print(f"           {item['detail']} {item['action']}",
                      markup=False)
    rows = wifi_diag_app.table_rows(report)
    for plan in report["suggestions"]:
        if plan["level"] in ("try", "could"):
            verb = "try" if plan["level"] == "try" else "you could try"
            console.print(f"Suggestion: {verb} {plan['ap']} {plan['band']} GHz on "
                          f"channel {plan['suggested'].split()[0]}. "
                          f"{plan['reason']}", markup=False)
    for name, title in (("channels", "Channel plan"), ("spot", "Spot test")):
        if rows[name]:
            table = Table(*wifi_diag_app.TABLES[name], title=title)
            for row in rows[name]:
                table.add_row(*[str(c) if isinstance(c, int) else c
                                for c in row])
            console.print(table)
    if report["spot_test"]:
        console.print(f"{report['spot_test']['verdict']}: "
                      f"{report['spot_test']['detail']}", markup=False)


def main(argv: Optional[List[str]] = None) -> int:
    """Runs the tool and returns the exit status."""
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.interval < 0.1 or args.duration < 2:
        parser.error("--interval must be at least 0.1 and --duration at least 2")
    try:
        from core import wifi_collect
        import wifi_diag_app
    except ModuleNotFoundError as error:
        print(f"error: {error}. Install with: pip install -r requirements.txt",
              file=sys.stderr)
        return 1
    try:
        config = wifi_collect.load_config(args.config)
    except wifi_collect.ConfigError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    if args.dry_run:
        if args.routers or config.get("ap"):
            for ap in wifi_collect.configured_aps(config, args.routers):
                print(f"Would read {ap['type']} access point {ap['name']} "
                      f"{ap.get('host') or '(from settings)'}")
        else:
            print("Would scan the local /24 for access points, then read each.")
        print("Would read this computer's Wi-Fi link, IP settings and ARP table.")
        if args.spot_test:
            print(f"Would ping router, DNS server, access points and "
                  f"{config.get('external', '1.1.1.1')} for {args.duration:g}s.")
        return 0
    if args.json or args.report:
        report = wifi_collect.run(
            config, args.routers, args.spot_test, args.duration, args.interval,
            None if args.json else lambda name: print(f"{name}...", flush=True),
            args.watch, args.scan)
        if args.json:
            print(json.dumps(report, indent=2))
        else:
            print_report(report)
        return 0
    wifi_diag_app.WifiDiagApp(
        config, args.routers, args.duration, args.interval,
        start_spot=args.spot_test, watch=args.watch).run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
