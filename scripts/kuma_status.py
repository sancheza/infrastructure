#!/usr/bin/env python3
"""scripts/kuma_status.py

Headless command-line tool to inspect Uptime Kuma monitors, real-time
latencies, and active incidents without requiring a web browser.

Usage:
    scripts/kuma_status.py --url http://192.168.0.23:3001 check
    scripts/kuma_status.py --url http://192.168.0.23:3001 monitors
    scripts/kuma_status.py --url http://192.168.0.23:3001 incidents
    scripts/kuma_status.py --url http://192.168.0.23:3001 status 5 --json

Compliance: dev ADR 0004, ADR 0005, ADR 0020.
"""

import argparse
from dataclasses import asdict
import json
import os
from pathlib import Path
import sys
from typing import List, Optional

# Allow importing first-party modules from repository root
REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.kuma_client import KumaClient, KumaClientError

VERSION = "1.0.0"

# ADR 0020 Terminal Colors
COLOR_GREEN = "\033[32m"
COLOR_AMBER = "\033[38;5;214m"
COLOR_RED = "\033[31m"
COLOR_RESET = "\033[0m"


def log_info(msg: str) -> None:
    """Print INFO message with green prefix (ADR 0020)."""
    print(f"{COLOR_GREEN}{'INFO':<8}{COLOR_RESET} {msg}")


def log_warn(msg: str) -> None:
    """Print WARNING message with amber prefix (ADR 0020)."""
    print(f"{COLOR_AMBER}{'WARNING':<8}{COLOR_RESET} {msg}")


def log_error(msg: str) -> None:
    """Print ERROR message with red prefix (ADR 0020)."""
    print(f"{COLOR_RED}{'ERROR':<8}{COLOR_RESET} {msg}", file=sys.stderr)


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    """Parse command line arguments according to ADR 0005.

    Args:
        argv: Command-line arguments.

    Returns:
        Parsed arguments namespace.
    """
    common_parent = argparse.ArgumentParser(add_help=False)
    common_parent.add_argument(
        "--json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Output results as structured JSON",
    )
    common_parent.add_argument(
        "--dry-run",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Validate parameters and test socket.io handshake without logging in",
    )

    parser = argparse.ArgumentParser(
        description="Inspect Uptime Kuma monitors and incidents headlessly.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        parents=[common_parent],
    )
    parser.add_argument("-v", "--version", action="version", version=f"%(prog)s {VERSION}")
    parser.add_argument(
        "--url",
        default=os.environ.get("KUMA_URL", "http://192.168.0.23:3001"),
        help="Base URL of Uptime Kuma instance (default: %(default)s or $KUMA_URL)",
    )
    parser.add_argument(
        "--username",
        default=os.environ.get("KUMA_USERNAME"),
        help="Admin username for Uptime Kuma authentication",
    )
    parser.add_argument(
        "--password",
        default=os.environ.get("KUMA_PASSWORD"),
        help="Admin password for Uptime Kuma authentication",
    )

    subparsers = parser.add_subparsers(dest="command", help="Operational action to perform")
    subparsers.add_parser("check", parents=[common_parent], help="Test reachability and liveness of Uptime Kuma")
    subparsers.add_parser("monitors", parents=[common_parent], help="List all monitors with current status and latency")
    subparsers.add_parser("incidents", parents=[common_parent], help="List monitors currently in failing or down state")

    status_parser = subparsers.add_parser("status", parents=[common_parent], help="Get status of a specific monitor")
    status_parser.add_argument("target", help="Monitor ID or exact name")

    args = parser.parse_args(argv)
    args.json = bool(getattr(args, "json", False))
    args.dry_run = bool(getattr(args, "dry_run", False))
    if not args.command:
        args.command = "check"
    return args


def main(argv: Optional[List[str]] = None) -> int:
    """Main CLI entry point.

    Args:
        argv: Command-line arguments.

    Returns:
        Exit code: 0 on success, non-zero on failure.
    """
    args = parse_args(argv)
    client = KumaClient(base_url=args.url)

    if args.dry_run:
        log_info(f"DRY-RUN: Validating connectivity to {client.base_url}...")
        try:
            health = client.check_health()
            if args.json:
                print(json.dumps({"dry_run": True, "status": "REACHABLE", "health": health}, indent=2))
            else:
                log_info(f"Uptime Kuma socket.io reachable (Session ID: {health.get('sid')})")
            return 0
        except KumaClientError as exc:
            log_error(f"DRY-RUN check failed: {exc}")
            return 1

    try:
        if args.command == "check":
            health = client.check_health()
            if args.json:
                print(json.dumps({"status": "ONLINE", "server": health}, indent=2))
            else:
                log_info(f"Uptime Kuma at {client.base_url} is ONLINE (sid: {health.get('sid')})")
            return 0

        # Commands requiring authentication / data fetch
        monitors = client.authenticate_and_fetch(username=args.username, password=args.password)

        if args.command == "monitors":
            if args.json:
                data = [asdict(m) for m in monitors.values()]
                print(json.dumps(data, indent=2))
            else:
                log_info(f"Found {len(monitors)} monitor(s) configured on Uptime Kuma:")
                print(f"{'ID':<6} {'STATUS':<12} {'TYPE':<10} {'PING (ms)':<10} {'NAME':<24} {'TARGET'}")
                print("-" * 75)
                for m in sorted(monitors.values(), key=lambda x: x.id):
                    ping_str = f"{m.ping:.1f}" if m.ping is not None else "N/A"
                    color = COLOR_GREEN if m.status_label == "UP" else (COLOR_AMBER if m.status_label == "PAUSED" else COLOR_RED)
                    status_col = f"{color}{m.status_label:<12}{COLOR_RESET}"
                    print(f"{m.id:<6} {status_col} {m.type:<10} {ping_str:<10} {m.name:<24} {m.target or 'N/A'}")
            return 0

        if args.command == "incidents":
            incidents = client.get_incidents()
            if args.json:
                data = [asdict(m) for m in incidents]
                print(json.dumps(data, indent=2))
            else:
                if not incidents:
                    log_info("All active monitors are healthy (0 incidents).")
                else:
                    log_warn(f"{len(incidents)} monitor(s) currently DOWN:")
                    for inc in incidents:
                        print(f" - [{inc.id}] {inc.name} ({inc.target or 'N/A'})")
            return 0

        if args.command == "status":
            # Search by ID or name
            match = None
            if args.target.isdigit():
                match = monitors.get(int(args.target))
            if not match:
                for m in monitors.values():
                    if m.name.lower() == args.target.lower():
                        match = m
                        break

            if not match:
                log_error(f"Monitor '{args.target}' not found.")
                return 2

            if args.json:
                print(json.dumps(asdict(match), indent=2))
            else:
                color = COLOR_GREEN if match.status_label == "UP" else COLOR_RED
                print(f"Monitor [{match.id}]: {match.name}")
                print(f"Status:   {color}{match.status_label}{COLOR_RESET}")
                print(f"Type:     {match.type}")
                print(f"Target:   {match.target or 'N/A'}")
                print(f"Interval: {match.interval}s")
                print(f"Latency:  {match.ping or 'N/A'} ms")
            return 0

    except KumaClientError as exc:
        log_error(str(exc))
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
