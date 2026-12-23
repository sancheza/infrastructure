"""Checks addresses in use against the live MAC reservation service.

The service (`macaddr_reservation_service.py`) answers about one MAC and
hostname pair at a time. Asking with a name that nothing uses returns what is
reserved for the MAC alone. Only `GET` requests are sent.
"""

import concurrent.futures
import json
import os
import pathlib
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from core import env_file
from core import wifi_findings

TOKEN_NAME = "MACADDR_SERVICE_READ_TOKEN"
TOKEN_FILE = pathlib.Path(__file__).resolve().parent.parent / ".env.ai"
_NO_SUCH_NAME = "wifi-diag-lookup"
Ask = Callable[[str, str], Tuple[int, Dict[str, Any]]]


class ServiceError(Exception):
    """The reservation service could not answer."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Keeps the token from following a redirect to another host."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def read_token() -> Optional[str]:
    """Returns the read-only token from the environment or the credentials file."""
    return (os.environ.get(TOKEN_NAME)
            or env_file.read_env_file(TOKEN_FILE).get(TOKEN_NAME))


def client_for(url: str, token: str) -> Ask:
    """Builds the function that asks about one MAC and hostname."""
    opener = urllib.request.build_opener(_NoRedirect)

    def ask(mac: str, hostname: str) -> Tuple[int, Dict[str, Any]]:
        query = urllib.parse.urlencode({"mac": mac, "hostname": hostname})
        request = urllib.request.Request(
            f"{url.rstrip('/')}/reservations?{query}",
            headers={"Authorization": f"Bearer {token}"})
        try:
            with opener.open(request, timeout=6) as reply:
                return reply.status, json.load(reply)
        except urllib.error.HTTPError as error:
            # 404 means not reserved; 409 means one of the two is reserved.
            if error.code not in (404, 409):
                raise ServiceError(f"HTTP {error.code}") from error
            try:
                return error.code, json.load(error)
            except ValueError as bad:
                raise ServiceError("unreadable reply") from bad
        except (OSError, ValueError) as error:
            raise ServiceError(str(error)) from error

    return ask


def _is_device(mac: str) -> bool:
    """False for broadcast and multicast addresses."""
    return not int(mac.split(":")[0], 16) & 1


def check(ask: Ask, live: Dict[str, str], file_map: Dict[str, Any],
          important: Set[str]) -> List[Dict[str, str]]:
    """Compares each address in use with the live reservations.

    Args:
        ask: Function from `client_for`.
        live: IP to MAC for the addresses in use.
        file_map: MAC to `(ip, name)` from the reservations file.
        important: This computer's and the access points' addresses.

    Returns:
        Findings.

    Raises:
        ServiceError: The service did not answer.
    """
    names = {ip: name for ip, name in file_map.values()}
    file_owner = {ip: mac for mac, (ip, _) in file_map.items()}

    def one(item):
        ip, mac = item
        status, body = ask(mac, _NO_SUCH_NAME)
        reserved = body.get("existing_ip") if status == 409 else None
        if reserved == ip:
            return ip, mac, "ok", ""
        if reserved:
            return ip, mac, "elsewhere", reserved
        if ip in names:
            status, body = ask(mac, names[ip])
            if status == 409 and body.get("existing_ip") == ip:
                return ip, mac, "taken", names[ip]
        return ip, mac, "unreserved", names.get(ip, "")

    devices = sorted((i, m) for i, m in live.items() if _is_device(m))
    # One request first, so an unreachable service fails once and quickly.
    results = [one(d) for d in devices[:1]]
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        results += pool.map(one, devices[1:])

    found, others, stale = [], [], []
    for ip, mac, state, extra in results:
        if state == "ok":
            if ip in file_owner and file_owner[ip] != mac:
                stale.append(ip)
            continue
        if state == "elsewhere":
            text = f"{mac} is reserved for {extra} but is using {ip}."
        elif state == "taken":
            text = (f"{ip} is reserved for {extra} with a different hardware "
                    f"address; {mac} is using it.")
        elif extra or ip in important:
            text = f"{mac} is using {ip} and has no reservation."
        else:
            continue  # an ordinary lease on an address nothing claims
        if ip in important:
            found.append(wifi_findings.finding(
                wifi_findings.WARNING, f"{ip}: address and reservation differ",
                text + " Checked with the reservation service.",
                "Fix the reservation or the device's address."))
        else:
            others.append(text)
    if others:
        found.append(wifi_findings.finding(
            wifi_findings.INFO,
            f"Other addresses differing from live reservations: {len(others)}",
            " ".join(others)))
    if stale:
        found.append(wifi_findings.finding(
            wifi_findings.INFO, "The reservations file is out of date",
            f"The live service confirms the device now using {', '.join(stale)};"
            " the file lists another.", "Refresh the file."))
    return found
