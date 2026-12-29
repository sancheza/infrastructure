#!/usr/bin/env python3
"""scripts/opnsense_log.py

Shows the OPNsense firewall log as a table: time, source, destination, protocol and action.

The API key is read from OpenBao (secret/infrastructure/opnsense) with your own sign-in, or from
OPNSENSE_API_KEY and OPNSENSE_API_SECRET. It is never printed.

Usage:
    opnsense_log.py                        last lines from the IoT VLAN
    opnsense_log.py --summary              one line per source, destination, port and action, with a count
    opnsense_log.py --src 192.168.30.101 --action block
    opnsense_log.py --all --follow         both networks, new lines as they arrive
"""

import argparse
import base64
import collections
import ipaddress
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from rich import box
from rich.console import Console
from rich.table import Table
from rich.text import Text

VERSION = "1.2.0"
IOT_CARD = "vtnet0"
NETWORKS = {"vtnet0": "iot", "vtnet1": "main"}
ACTION_STYLES = {"pass": "bold green", "block": "bold red"}
NET_STYLES = {"iot": "magenta", "main": "cyan"}
# Widths of the columns, so lines printed while following stay aligned.
TIME_WIDTH, NET_WIDTH, END_WIDTH, PROTO_WIDTH, ACTION_WIDTH = 10, 4, 28, 5, 6
CA_FILE = Path.home() / ".config/homelab-wiki/caddy-root.pem"
BAO_PATH = "secret/infrastructure/opnsense"
Row = Dict[str, Any]


class LogError(Exception):
    """The log could not be read."""


def read_secret(field: str) -> str:
    """Reads one field of the API key from OpenBao with the current sign-in."""
    env = dict(os.environ)
    env.setdefault("BAO_ADDR", "https://openbao.home.lan")
    try:
        done = subprocess.run(["bao", "kv", "get", f"-field={field}", BAO_PATH], env=env,
                              capture_output=True, text=True, timeout=20, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise LogError(f"Could not run bao ({type(error).__name__}).") from error
    if done.returncode != 0:
        raise LogError("Could not read the key from OpenBao. Sign in first: bao login -method=userpass username=<you>")
    return done.stdout.strip()


def fetch(url: str, auth: str, limit: int, ca_file: Path) -> List[Row]:
    """Returns the newest log lines, newest first.

    Uses curl over HTTP/2: OPNsense cuts large answers off over HTTP/1.1. The key goes to curl on
    standard input, so it is not visible in the process list.
    """
    command = ["curl", "--silent", "--http2", "--max-time", "30", "--config", "-", "--write-out", "\\n%{http_code}"]
    if ca_file.is_file():
        command += ["--cacert", str(ca_file)]
    command.append(f"{url}/api/diagnostics/firewall/log?limit={limit}")
    try:
        done = subprocess.run(command, input=f'header = "Authorization: {auth}"\n', capture_output=True,
                              text=True, check=False)
    except OSError as error:
        raise LogError(f"Could not run curl ({type(error).__name__}).") from error
    if done.returncode != 0:
        raise LogError(f"Could not read the log (curl exit {done.returncode}).")
    body, _, status = done.stdout.rpartition("\n")
    if status != "200":
        raise LogError(f"OPNsense answered HTTP {status}.")
    try:
        rows = json.loads(body)
    except ValueError as error:
        raise LogError("OPNsense sent an incomplete or unreadable answer.") from error
    if not isinstance(rows, list):
        raise LogError("OPNsense did not return a list of log lines.")
    return rows


def select(rows: List[Row], args: argparse.Namespace) -> List[Row]:
    """Applies the filters."""
    kept = []
    for row in rows:
        if not args.all and row.get("interface") != IOT_CARD:
            continue
        if args.src and row.get("src") != args.src:
            continue
        if args.dst and row.get("dst") != args.dst:
            continue
        if args.port and args.port not in (row.get("srcport"), row.get("dstport")):
            continue
        if args.action and row.get("action") != args.action:
            continue
        kept.append(row)
    return kept


def make_namer(lookup: bool) -> Callable[[str], str]:
    """Returns a function that gives a home address its device name, when the DNS server knows one."""
    cache: Dict[str, str] = {}

    def name(address: str) -> str:
        if not lookup:
            return ""
        if address not in cache:
            cache[address] = ""
            try:
                parsed = ipaddress.ip_address(address)
                if parsed.is_private and not (parsed.is_multicast or parsed.is_unspecified):
                    cache[address] = socket.gethostbyaddr(address)[0].removesuffix(".home.lan")
            except (ValueError, OSError):
                pass
        return cache[address]

    return name


def end(row: Row, side: str, name: Callable[[str], str]) -> Text:
    """Formats one end of a connection as address:port, with the device name when known."""
    address = str(row.get(side, "?"))
    known = name(address)
    text = Text(known or address, style="bold" if known else "")
    port = row.get(f"{side}port")
    if port:
        text.append(f":{port}", style="yellow")
    return text


def new_table(header: bool) -> Table:
    """Returns the empty detail table."""
    table = Table(box=box.SIMPLE_HEAD if header else None, show_header=header, header_style="bold",
                  pad_edge=False, show_edge=False)
    for heading, width in (("Time (UTC)", TIME_WIDTH), ("Net", NET_WIDTH), ("Source", END_WIDTH),
                           ("Destination", END_WIDTH), ("Proto", PROTO_WIDTH), ("Action", ACTION_WIDTH)):
        table.add_column(heading, width=width, no_wrap=True, overflow="ellipsis")
    return table


def detail(rows: List[Row], name: Callable[[str], str], header: bool = True) -> Table:
    """One line per packet, oldest first."""
    table = new_table(header)
    for row in reversed(rows):
        net = NETWORKS.get(row.get("interface"), str(row.get("interface")))
        action = str(row.get("action", ""))
        table.add_row(Text(str(row.get("__timestamp__", ""))[11:19], style="dim"),
                      Text(net, style=NET_STYLES.get(net, "")), end(row, "src", name), end(row, "dst", name),
                      str(row.get("protoname", "")), Text(action, style=ACTION_STYLES.get(action, "")))
    return table


def summary(rows: List[Row], name: Callable[[str], str]) -> Table:
    """One line per source, destination, port, protocol and action, most frequent first."""
    counts = collections.Counter((str(row.get("src", "?")), str(row.get("dst", "?")), str(row.get("dstport") or ""),
                                  str(row.get("protoname", "")), str(row.get("action", ""))) for row in rows)
    table = Table(box=box.SIMPLE_HEAD, header_style="bold", pad_edge=False, show_edge=False)
    table.add_column("Count", justify="right")
    for heading in ("Source", "Destination", "Proto", "Action"):
        table.add_column(heading, overflow="fold")
    for (src, dst, port, proto, action), count in sorted(counts.items(), key=lambda item: (-item[1], item[0])):
        table.add_row(str(count), end({"src": src}, "src", name),
                      end({"dst": dst, "dstport": port}, "dst", name), proto,
                      Text(action, style=ACTION_STYLES.get(action, "")))
    return table


def build_parser() -> argparse.ArgumentParser:
    """Builds the command-line parser."""
    parser = argparse.ArgumentParser(description="Shows the OPNsense firewall log as a table.")
    parser.add_argument("-v", "--version", action="version", version=f"%(prog)s {VERSION}")
    parser.add_argument("-n", "--lines", type=int, default=500, help="log lines to read (default 500)")
    parser.add_argument("--all", action="store_true", help="both networks, not only the IoT VLAN")
    parser.add_argument("--src", help="only this source address")
    parser.add_argument("--dst", help="only this destination address")
    parser.add_argument("--port", help="only this source or destination port")
    parser.add_argument("--action", choices=["pass", "block", "rdr", "nat"], help="only this action")
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--summary", action="store_true", help="count each source, destination and action")
    output.add_argument("-f", "--follow", action="store_true", help="keep printing new lines; stop with Ctrl+C")
    parser.add_argument("--no-names", action="store_true", help="show addresses, not device names")
    parser.add_argument("--url", default="https://opnsense.home.lan", help="OPNsense address")
    parser.add_argument("--ca-file", type=Path, default=CA_FILE, help="authority that signed the web certificate")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    """Runs the tool."""
    args = build_parser().parse_args(argv)
    try:
        key = os.environ.get("OPNSENSE_API_KEY") or read_secret("key")
        secret = os.environ.get("OPNSENSE_API_SECRET") or read_secret("secret")
        auth = "Basic " + base64.b64encode(f"{key}:{secret}".encode()).decode()
        rows = fetch(args.url, auth, args.lines, args.ca_file)
        kept = select(rows, args)
        console = Console()
        name = make_namer(not args.no_names)
        if args.summary:
            console.print(summary(kept, name) if kept else "No matching lines.")
            return 0
        console.print(detail(kept, name) if kept else "No matching lines.")
        if args.follow:
            seen = {row.get("__digest__") for row in rows}
            while True:
                time.sleep(3)
                rows = fetch(args.url, auth, args.lines, args.ca_file)
                new = select([row for row in rows if row.get("__digest__") not in seen], args)
                seen = {row.get("__digest__") for row in rows}
                if new:
                    console.print(detail(new, name, header=False))
    except LogError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
