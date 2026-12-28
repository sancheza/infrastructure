"""core.reservation_list

Gets the full address reservation list from `macaddr_reservation_service.py` and keeps a saved
copy for use when the service cannot be reached. Only `GET` requests are sent.

The saved copy is a `MAC,IP,Hostname` file outside the repository, so every tool that reads a
reservations file can read it.

Compliance: dev ADR 0004, ADR 0009, ADR 0034.
"""

import datetime
import json
import os
import pathlib
import re
import time
import tomllib
import urllib.error
import urllib.request
from typing import Dict, List, Optional, Tuple

from core import wifi_reservations

ROOT = pathlib.Path(__file__).resolve().parent.parent
URL_NAME = "MACADDR_SERVICE_URL"
SETTINGS_FILE = ROOT / "wifi_diag.toml"
SAVED_COPY = pathlib.Path.home() / ".cache" / "macaddr-reservations" / "reservations.csv"
LEGACY_FILE = ROOT / "dhcp_reservations.csv"
REFRESH_SECONDS = 300

_MAC = re.compile(r"^[0-9A-Fa-f]{2}(:[0-9A-Fa-f]{2}){5}$")
_IP = re.compile(r"^(\d{1,3}\.){3}\d{1,3}$")
_NAME = re.compile(r"^[^,\s]+$")
_recent: Dict[Tuple[str, pathlib.Path], float] = {}


def service_url(settings_file: Optional[pathlib.Path] = None) -> Optional[str]:
    """Returns the service address from the environment or the settings file."""
    if os.environ.get(URL_NAME):
        return os.environ[URL_NAME]
    path = settings_file or SETTINGS_FILE
    if not path.is_file():
        return None
    try:
        return tomllib.loads(path.read_text(encoding="utf-8")).get("reservation_service")
    except tomllib.TOMLDecodeError:
        return None


def fetch(url: str, token: str, timeout: float = 6) -> List[Dict[str, str]]:
    """Asks the service for every reservation.

    Args:
        url: Address of the service.
        token: Read-only token.
        timeout: Seconds to wait.

    Returns:
        Entries with `mac`, `ip`, `hostname` and `section`.

    Raises:
        wifi_reservations.ServiceError: No answer, or an answer that is not a usable list.
    """
    opener = urllib.request.build_opener(wifi_reservations._NoRedirect)
    request = urllib.request.Request(f"{url.rstrip('/')}/reservations/all",
                                     headers={"Authorization": f"Bearer {token}"})
    try:
        with opener.open(request, timeout=timeout) as reply:
            rows = json.load(reply)["reservations"]
        usable = bool(rows) and all(
            _MAC.match(r["mac"]) and _IP.match(r["ip"]) and _NAME.match(r["hostname"])
            for r in rows)
    except urllib.error.HTTPError as error:
        raise wifi_reservations.ServiceError(f"HTTP {error.code}") from error
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise wifi_reservations.ServiceError(str(error)) from error
    if not usable:
        raise wifi_reservations.ServiceError("the reply is not a reservation list")
    return rows


def save(rows: List[Dict[str, str]], path: pathlib.Path) -> None:
    """Writes the list as `MAC,IP,Hostname` lines, replacing the file in one step."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# Saved from the reservation service. Do not edit: it is overwritten."]
    lines += [f"{r['mac']},{r['ip']},{r['hostname']}" for r in rows]
    partial = path.with_name(f"{path.name}.{os.getpid()}")
    partial.touch(mode=0o600)
    partial.write_text("\n".join(lines) + "\n", encoding="utf-8")
    partial.replace(path)


def current_file(url: Optional[str], fallback: Optional[pathlib.Path] = None,
                 copy: Optional[pathlib.Path] = None) -> Tuple[pathlib.Path, str]:
    """Returns the best reservations file available, refreshing the saved copy first.

    Args:
        url: Address of the service, or None.
        fallback: File to use when there is no saved copy. Defaults to the hand-kept file.
        copy: Where the saved copy lives.

    Returns:
        `(path, note)`. The note says which source the path is.
    """
    copy = copy or SAVED_COPY
    reason = "no service address is set"
    if url:
        if time.monotonic() - _recent.get((url, copy), -REFRESH_SECONDS) < REFRESH_SECONDS:
            return copy, "live reservation list"
        token = wifi_reservations.read_token()
        if not token:
            reason = f"{wifi_reservations.TOKEN_NAME} is not set"
        else:
            try:
                save(fetch(url, token), copy)
                _recent[(url, copy)] = time.monotonic()
                return copy, "live reservation list"
            except wifi_reservations.ServiceError as error:
                reason = str(error)
    if copy.is_file():
        saved = datetime.date.fromtimestamp(copy.stat().st_mtime).isoformat()
        return copy, f"list saved {saved} ({reason})"
    path = fallback or LEGACY_FILE
    return path, f"{path.name} ({reason})"
