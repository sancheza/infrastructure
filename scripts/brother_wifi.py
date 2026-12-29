#!/usr/bin/env python3
"""brother_wifi.py

Reads or changes the Wi-Fi network of a Brother HL-2270DW printer through the form on its own web page
(/bio/wlan.html). A change sends the same fields a browser would send, for WPA/WPA2-PSK with AES.

The printer's address comes from --host, then the BROTHER_WIFI_HOST environment variable, then `host` in
brother_wifi.toml (copy brother_wifi.example.toml).
The Wi-Fi password is asked for at a prompt. The printer's web password comes from the
BROTHER_ADMIN_PASSWORD environment variable, or is Brother's factory default. It is never read from the
settings file.

Usage:
    brother_wifi.py --status
    brother_wifi.py --ssid NAME --dry-run      read the page, show what would be sent, send nothing
    brother_wifi.py --ssid NAME                change the network after confirmation
"""

import argparse
import base64
import getpass
import http.client
import os
import sys
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from pathlib import Path
from typing import Dict, List, Optional, Tuple

VERSION = "1.2.0"
CONFIG_FILE = Path(__file__).resolve().parent.parent / "brother_wifi.toml"
PAGE_PATH = "/bio/wlan.html"
POST_PATH = "/bio/post/wlan.html?tab=1"
HOST_NAME = "BROTHER_WIFI_HOST"
PASSWORD_NAME = "BROTHER_ADMIN_PASSWORD"
FACTORY_ADMIN_PASSWORD = "access"
TIMEOUT_SECONDS = 15
EXPECTED_FIELDS = ["Com_Mode", "WLan_SSID", "WLan_Channel", "auth", "def_authentication",
                   "WLan_Encryption", "def_WLan_Encryption", "WLan_NetworkKey"]
INFRASTRUCTURE = "1"
WPA_PSK = "3"
AES = "4"


class PrinterError(Exception):
    """The printer could not be reached, or its page is not the expected one."""


class WirelessForm(HTMLParser):
    """Collects what a browser would submit from the form named WLAN."""

    def __init__(self) -> None:
        super().__init__()
        self.action: Optional[str] = None
        self.fields: List[Tuple[str, str]] = []
        self._inside = False
        self._select: Optional[str] = None
        self._options: List[Tuple[str, bool]] = []

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        values = dict(attrs)
        if tag == "form" and values.get("name") == "WLAN":
            self._inside = True
            self.action = values.get("action")
        if not self._inside:
            return
        if tag == "select" and "disabled" not in values:
            self._select = values.get("name")
            self._options = []
        elif tag == "option" and self._select:
            self._options.append(((values.get("value") or "").strip(), "selected" in values))
        elif tag == "input":
            self._add_input(values)

    def _add_input(self, values: Dict[str, Optional[str]]) -> None:
        kind = (values.get("type") or "text").lower()
        if "disabled" in values or not values.get("name") or kind in ("button", "submit", "reset"):
            return
        if kind in ("radio", "checkbox") and "checked" not in values:
            return
        self.fields.append((values["name"], values.get("value") or ""))

    def handle_endtag(self, tag: str) -> None:
        if tag == "select" and self._select:
            chosen = [value for value, selected in self._options if selected]
            first = [value for value, _ in self._options[:1]]
            self.fields.append((self._select, (chosen or first or [""])[0]))
            self._select = None
        elif tag == "form":
            self._inside = False


def parse_form(page: str) -> Dict[str, str]:
    """Read the wireless form and confirm it is the one this script knows.

    Args:
        page: The HTML of the wireless page.

    Returns:
        Field names and current values, in the order a browser sends them.

    Raises:
        PrinterError: The form's target or fields differ from the HL-2270DW's.
    """
    form = WirelessForm()
    form.feed(page)
    names = [name for name, _ in form.fields]
    if form.action != POST_PATH or names != EXPECTED_FIELDS:
        raise PrinterError(f"Unexpected wireless form (target {form.action}, fields {names}). "
                           "Nothing was sent.")
    return dict(form.fields)


def build_change(current: Dict[str, str], ssid: str, passphrase: str) -> Dict[str, str]:
    """Build the fields to submit for a new network.

    Args:
        current: The form's current values.
        ssid: New network name.
        passphrase: New Wi-Fi password.

    Returns:
        The fields to send, in the form's order.
    """
    change = dict(current)
    change.update({"Com_Mode": INFRASTRUCTURE, "WLan_SSID": ssid, "auth": WPA_PSK,
                   "WLan_Encryption": AES, "WLan_NetworkKey": passphrase})
    return change


def check_values(ssid: str, passphrase: Optional[str]) -> None:
    """Reject a network name or password the printer could store wrongly.

    Args:
        ssid: Network name.
        passphrase: Wi-Fi password, or None to check only the name.

    Raises:
        PrinterError: A value is out of range or has characters outside plain ASCII.
    """
    if not 1 <= len(ssid) <= 32 or not (ssid.isascii() and ssid.isprintable()):
        raise PrinterError("The network name must be 1 to 32 plain ASCII characters.")
    if passphrase is None:
        return
    if not 8 <= len(passphrase) <= 63 or not (passphrase.isascii() and passphrase.isprintable()):
        raise PrinterError("The Wi-Fi password must be 8 to 63 plain ASCII characters.")
    if "***" in passphrase:
        raise PrinterError("The printer reads *** as 'keep the old password'. Choose another password.")


def load_settings(path: Path) -> Dict[str, str]:
    """Read the settings file.

    Args:
        path: The TOML file. A missing file gives no settings.

    Returns:
        The settings that are present: `host`.

    Raises:
        PrinterError: The file is not valid TOML, `host` is not text, or the file holds a password.
    """
    if not path.is_file():
        return {}
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as error:
        raise PrinterError(f"{path} is not valid TOML (line details hidden).") from error
    if "admin_password" in data:
        raise PrinterError(f"Remove admin_password from {path}. Passwords are not read from it; "
                           f"set {PASSWORD_NAME}.")
    settings = {name: data[name] for name in ("host",) if name in data}
    if not all(isinstance(value, str) for value in settings.values()):
        raise PrinterError(f"host in {path} must be text in quotes.")
    return settings


def request(host: str, password: str, path: str,
            body: Optional[Dict[str, str]] = None) -> Tuple[int, str]:
    """Send one request to the printer, without retrying.

    Args:
        host: Printer address, optionally with a port.
        password: The printer's web password.
        path: Page path.
        body: Form fields to POST, or None for a GET.

    Returns:
        The HTTP status and the page.

    Raises:
        PrinterError: The login was refused or the request failed.
    """
    data = urllib.parse.urlencode(body).encode("ascii") if body is not None else None
    message = urllib.request.Request(f"http://{host}{path}", data=data)
    token = base64.b64encode(f"admin:{password}".encode()).decode()
    message.add_header("Authorization", f"Basic {token}")
    try:
        with urllib.request.urlopen(message, timeout=TIMEOUT_SECONDS) as reply:
            return reply.status, reply.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as error:
        if error.code == 401:
            raise PrinterError(f"The printer refused the web password. Set {PASSWORD_NAME}.") from error
        raise PrinterError(f"The printer answered HTTP {error.code} for {path}") from error
    except (OSError, http.client.HTTPException) as error:
        raise PrinterError(f"Request to {host} failed: {error}") from error


def show(title: str, fields: Dict[str, str]) -> None:
    """Print form fields with the password hidden.

    Args:
        title: Heading line.
        fields: Field names and values.
    """
    print(title)
    for name, value in fields.items():
        print(f"  {name} = {'<hidden>' if name == 'WLan_NetworkKey' else value}")


def build_parser() -> argparse.ArgumentParser:
    """Build the command-line parser.

    Returns:
        The parser.
    """
    parser = argparse.ArgumentParser(
        description="Read or change the Wi-Fi network of a Brother HL-2270DW printer.",
        epilog="Examples: --status | --ssid NAME --dry-run | --ssid NAME",
    )
    parser.add_argument("-v", "--version", action="version", version=f"%(prog)s {VERSION}")
    parser.add_argument("--host", help=f"Printer address (default: ${HOST_NAME}, then host in the settings file)")
    parser.add_argument("--config", type=Path, help=f"Settings file (default {CONFIG_FILE.name} in the repo)")
    parser.add_argument("-n", "--dry-run", action="store_true",
                        help="Show what would be sent and send nothing")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--status", action="store_true", help="Show the current Wi-Fi settings")
    action.add_argument("--ssid", help="Network name to move the printer to (WPA/WPA2-PSK, AES)")
    return parser


def change_network(args: argparse.Namespace, password: str, current: Dict[str, str]) -> int:
    """Ask for the Wi-Fi password, confirm, and submit the form.

    Args:
        args: Parsed arguments.
        password: The printer's web password.
        current: The form's current values.

    Returns:
        The exit status.

    Raises:
        PrinterError: A value is invalid or the printer did not accept the request.
    """
    check_values(args.ssid, None)
    if args.dry_run:
        show(f"Would POST to http://{args.host}{POST_PATH} (nothing sent):",
             build_change(current, args.ssid, "placeholder"))
        return 0
    passphrase = getpass.getpass(f"Wi-Fi password for {args.ssid}: ")
    if getpass.getpass("Again: ") != passphrase:
        raise PrinterError("The two passwords differ. Nothing was sent.")
    check_values(args.ssid, passphrase)
    change = build_change(current, args.ssid, passphrase)
    show("Will send:", change)
    print(f"The printer is on '{current['WLan_SSID']}' now. A wrong name or password takes it offline.")
    if input("Type the new network name to continue: ") != args.ssid:
        print("Cancelled. Nothing was sent.")
        return 1
    try:
        status, _ = request(args.host, password, POST_PATH, change)
    except PrinterError as error:
        raise PrinterError(f"{error}\nThe printer may or may not have applied the change. "
                           "Check its network before trying again.") from error
    print(f"The printer accepted the form (HTTP {status}). This does not prove it joined "
          f"'{args.ssid}'.\nTurn the printer off, wait 10 seconds and turn it on, so it gets an "
          "address on the new network.\nThen run: brother_wifi.py --status --host ADDRESS\n"
          "If the address changed, update host in brother_wifi.toml.")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    """Read the printer's wireless page, then show or change the network.

    Args:
        argv: Arguments, or None for sys.argv.

    Returns:
        0 on success, 1 otherwise.
    """
    args = build_parser().parse_args(argv)
    try:
        settings = load_settings(args.config or CONFIG_FILE)
        args.host = args.host or os.environ.get(HOST_NAME) or settings.get("host")
        if not args.host:
            raise PrinterError(f"No printer address. Use --host, set {HOST_NAME}, or set host in "
                               "brother_wifi.toml (copy brother_wifi.example.toml).")
        password = os.environ.get(PASSWORD_NAME) or FACTORY_ADMIN_PASSWORD
        current = parse_form(request(args.host, password, PAGE_PATH)[1])
        if args.status:
            show(f"Wireless settings on {args.host}:",
                 {k: v for k, v in current.items() if k != "WLan_NetworkKey"})
            return 0
        return change_network(args, password, current)
    except PrinterError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
