#!/usr/bin/env python3
"""scripts/pve_ops.py

Least-privilege operational tool for Proxmox VE guest lifecycle.
Executes non-destructive operations (status, start, stop, reboot, shutdown)
via the Proxmox VE REST API using the ai-ops@pve!ops token.

Usage:
    scripts/pve_ops.py status 105
    scripts/pve_ops.py reboot 105 --dry-run
    scripts/pve_ops.py reboot 105
    scripts/pve_ops.py start 105 --json

Compliance: dev ADR 0004, ADR 0005, ADR 0008, ADR 0020, ADR 0030, ADR 0033.
"""

import argparse
from dataclasses import asdict
import json
import os
from pathlib import Path
import sys
from typing import Dict, List, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core import env_file
from core.pve_client import PveClient, PveClientError, PveForbiddenError

VERSION = "1.1.0"
DEFAULT_ENV_FILE = REPO_ROOT / ".env.ai"
AI_TOKEN_NAME = "PVE_AI_OPS_TOKEN"

# ADR 0020 Colors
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
    """Parse command line arguments according to ADR 0005."""
    common_parent = argparse.ArgumentParser(add_help=False)
    common_parent.add_argument(
        "--json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Output structured JSON",
    )
    common_parent.add_argument(
        "--dry-run",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Preview proposed mutation without modifying hypervisor state",
    )

    parser = argparse.ArgumentParser(
        description="Least-privilege Proxmox VE guest lifecycle operations.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        parents=[common_parent],
    )
    parser.add_argument("-v", "--version", action="version", version=f"%(prog)s {VERSION}")
    parser.add_argument(
        "--url",
        default=os.environ.get("PVE_API_URL", "https://192.168.0.6:8006"),
        help="Proxmox VE API URL (default: %(default)s or $PVE_API_URL)",
    )
    parser.add_argument(
        "--token",
        default=os.environ.get("PVE_API_TOKEN"),
        help="Proxmox API token in format user@realm!id=secret (default: $PVE_API_TOKEN, then "
             "$PVE_AI_OPS_TOKEN, then PVE_AI_OPS_TOKEN in --env-file)",
    )
    parser.add_argument(
        "--env-file",
        type=Path,
        default=DEFAULT_ENV_FILE,
        help="Credentials file read for PVE_AI_OPS_TOKEN and PVE_FINGERPRINT when they are not in the "
             "environment (default: %(default)s). The values are never printed.",
    )
    parser.add_argument(
        "--fingerprint",
        default=os.environ.get("PVE_FINGERPRINT"),
        help="SHA-256 certificate fingerprint (default: $PVE_FINGERPRINT)",
    )
    parser.add_argument(
        "--insecure",
        action="store_true",
        help="Bypass TLS certificate verification (testing only)",
    )

    subparsers = parser.add_subparsers(dest="command", help="Operation to execute")

    # status
    p_status = subparsers.add_parser("status", parents=[common_parent], help="Query real-time guest status")
    p_status.add_argument("vmid", type=int, help="Numeric container or VM ID")

    # start
    p_start = subparsers.add_parser("start", parents=[common_parent], help="Power on a stopped guest")
    p_start.add_argument("vmid", type=int, help="Numeric container or VM ID")

    # stop
    p_stop = subparsers.add_parser("stop", parents=[common_parent], help="Stop a running guest immediately")
    p_stop.add_argument("vmid", type=int, help="Numeric container or VM ID")

    # reboot
    p_reboot = subparsers.add_parser("reboot", parents=[common_parent], help="Reboot a running guest")
    p_reboot.add_argument("vmid", type=int, help="Numeric container or VM ID")

    # shutdown
    p_shutdown = subparsers.add_parser("shutdown", parents=[common_parent], help="Graceful ACPI shutdown of a guest")
    p_shutdown.add_argument("vmid", type=int, help="Numeric container or VM ID")

    args = parser.parse_args(argv)
    args.json = bool(getattr(args, "json", False))
    args.dry_run = bool(getattr(args, "dry_run", False))

    if not args.command:
        parser.print_help(sys.stderr)
        sys.exit(2)
    return args


def resolve_credentials(args: argparse.Namespace, environ: Dict[str, str]) -> None:
    """Fills `args.token` and `args.fingerprint` from the environment, then the credentials file.

    Args:
        args: Parsed arguments; `token` and `fingerprint` are set in place when empty.
        environ: The process environment.
    """
    from_file = env_file.read_env_file(args.env_file)
    if not args.token:
        args.token = (environ.get("PVE_API_TOKEN") or environ.get(AI_TOKEN_NAME)
                      or from_file.get(AI_TOKEN_NAME) or from_file.get("PVE_API_TOKEN") or None)
    if not args.fingerprint:
        args.fingerprint = environ.get("PVE_FINGERPRINT") or from_file.get("PVE_FINGERPRINT") or None


def main(argv: Optional[List[str]] = None) -> int:
    """Main CLI entry point."""
    args = parse_args(argv)
    resolve_credentials(args, dict(os.environ))

    client = PveClient(
        base_url=args.url,
        token=args.token,
        fingerprint=args.fingerprint,
        insecure=args.insecure,
    )

    try:
        if args.command == "status":
            guest = client.get_guest_status(args.vmid)
            if args.json:
                print(json.dumps(asdict(guest), indent=2))
            else:
                color = COLOR_GREEN if guest.status == "running" else COLOR_AMBER
                log_info(f"Guest [{guest.vmid}] {guest.name} on {guest.node} ({guest.type}):")
                print(f"Status:   {color}{guest.status.upper()}{COLOR_RESET}")
                print(f"Uptime:   {guest.uptime}s")
                print(f"CPU:      {guest.cpu * 100:.1f}%")
                print(f"Memory:   {guest.memory_used / (1024 * 1024):.1f} MB / {guest.memory_max / (1024 * 1024):.1f} MB")
            return 0

        # Power actions: start, stop, reboot, shutdown
        result = client.execute_power_action(args.vmid, args.command, dry_run=args.dry_run)
        if args.json:
            print(json.dumps(result, indent=2))
        else:
            if result.get("dry_run"):
                log_warn(
                    f"DRY-RUN: Proposed '{args.command.upper()}' on guest [{result['vmid']}] "
                    f"{result['name']} (Current: {result['current_status']}). No action taken."
                )
            else:
                log_info(
                    f"Action '{args.command.upper()}' initiated on guest [{result['vmid']}] {result['name']} "
                    f"(Task UPID: {result.get('task_upid', 'N/A')})"
                )
        return 0

    except PveForbiddenError as exc:
        log_error(f"FORBIDDEN: {exc}")
        return 3
    except PveClientError as exc:
        log_error(f"PVE Error: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
