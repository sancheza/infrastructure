#!/usr/bin/env python3
"""garage_tui.py

Terminal dashboard for a Garage S3 object store, using the admin API v2.
Screens: Overview, Layout, Buckets, Keys, Workers, Blocks, Nodes. Read-only
unless started with --allow-writes.

Usage:
    garage_tui.py
    garage_tui.py --url http://127.0.0.1:3903 --token-file /opt/garage-tui/read-token
    garage_tui.py --allow-writes
    garage_tui.py --allow-writes --dry-run
    garage_tui.py --print-scope read
"""

import argparse
import os
import sys
from typing import List, Optional

VERSION = "1.0.1"
INSTALL_DIR = "/opt/garage-tui"
STARTUP_TIMEOUT = 30.0  # seconds the first request may take on a busy node


def build_parser() -> argparse.ArgumentParser:
    """Builds the command-line parser from standard-library code only."""
    parser = argparse.ArgumentParser(
        description="Terminal dashboard for the Garage admin API v2. "
                    "Read-only unless --allow-writes is given.",
        epilog="Create the read token with: garage admin-token create "
               "--expires-in 90d --scope \"$(garage_tui.py --print-scope read)\" "
               "garage-tui-read")
    parser.add_argument("-v", "--version", action="version",
                        version=f"%(prog)s {VERSION}")
    parser.add_argument("--url", default="http://127.0.0.1:3903",
                        help="Admin API URL (default: %(default)s)")
    parser.add_argument("--token-file", default=f"{INSTALL_DIR}/read-token",
                        help="File holding the read token (default: %(default)s)")
    parser.add_argument("--write-token-file",
                        default=f"{INSTALL_DIR}/write-token",
                        help="File holding the write token, used only with "
                             "--allow-writes (default: %(default)s)")
    parser.add_argument("--allow-writes", action="store_true",
                        help="Enable write actions (phase 3)")
    parser.add_argument("-n", "--dry-run", action="store_true",
                        help="Show each write request and send nothing")
    parser.add_argument("--interval", type=float, default=5.0,
                        help="Seconds between automatic refreshes, at least 2 "
                             "(default: %(default)s)")
    parser.add_argument("--timeout", type=float, default=15.0,
                        help="Seconds to wait for an ordinary read request "
                             "(default: %(default)s)")
    parser.add_argument("--node-timeout", type=float, default=120.0,
                        help="Seconds to wait for a request that goes through "
                             "the cluster RPC, and for every write "
                             "(default: %(default)s)")
    parser.add_argument("--s3-endpoint", default="http://127.0.0.1:3900",
                        help="S3 endpoint shown in the stu hand-off text "
                             "(default: %(default)s)")
    parser.add_argument("--s3-region", default="garage",
                        help="S3 region shown in the stu hand-off text "
                             "(default: %(default)s)")
    parser.add_argument("--print-scope", choices=("read", "write"),
                        help="Print the comma-separated token scope for the "
                             "read or write token, then exit")
    parser.add_argument("--debug", action="store_true",
                        help="Log each request to garage_tui_debug.log")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    """Runs the dashboard.

    Args:
        argv: Command-line arguments; defaults to `sys.argv[1:]`.

    Returns:
        Process exit status.
    """
    args = build_parser().parse_args(argv)
    import garage_client  # pylint: disable=import-outside-toplevel
    if args.print_scope:
        scope = (garage_client.READ_SCOPE if args.print_scope == "read"
                 else garage_client.WRITE_SCOPE)
        print(",".join(scope))
        return 0
    if args.dry_run and not args.allow_writes:
        print("error: --dry-run applies to write actions; add --allow-writes.",
              file=sys.stderr)
        return 2
    try:
        import garage_tui_app  # pylint: disable=import-outside-toplevel
    except ModuleNotFoundError as error:
        print(f"error: {error}. Install the dependencies with: "
              f"pip install textual", file=sys.stderr)
        return 1

    here = os.path.dirname(os.path.abspath(__file__))
    try:
        read_token = garage_client.load_token(args.token_file)
        write_token = (garage_client.load_token(args.write_token_file)
                       if args.allow_writes else None)
    except garage_client.TokenFileError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    client = garage_client.GarageClient(
        args.url, read_token, write_token, timeout=args.timeout,
        node_timeout=args.node_timeout, allow_writes=args.allow_writes,
        dry_run=args.dry_run, audit_path=os.path.join(here, "garage_tui.log"),
        debug_path=os.path.join(here, "garage_tui_debug.log")
        if args.debug else None)

    client.timeout = max(args.timeout, STARTUP_TIMEOUT)
    try:
        status = client.call("GetClusterStatus")
    except garage_client.GarageError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    client.timeout = args.timeout
    versions = sorted({n.get("garageVersion") or "unknown"
                       for n in status["nodes"]})
    print(f"Connected to Garage {', '.join(versions)} at {args.url}")

    garage_tui_app.GarageApp(
        client, interval=args.interval, s3_endpoint=args.s3_endpoint,
        s3_region=args.s3_region, export_dir=os.getcwd()).run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
