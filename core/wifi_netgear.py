"""Reads channel settings and connected wireless clients from a Netgear
router's web interface.

One request with the admin password. Only channel, speed mode, and connected
wireless station rows are kept.
"""

import http.cookiejar
import os
import re
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

import wifi_ap_survey

_PAGE = "WLG_wireless_dual_band.htm"
_DEVICES_PAGE = "DEV_device.htm"
# Speed mode value to channel width in MHz.
_WIDTHS = {"g and b": 20, "145Mbps": 20, "300Mbps": 40, "HT80": 80}


class RouterError(Exception):
    """The router could not be read."""


def _build_opener(host: str) -> Tuple[urllib.request.OpenerDirector, str]:
    """Builds an HTTP Basic Auth opener using `NETGEAR_PASSWORD`."""
    wifi_ap_survey.load_dotenv_file()
    password = os.getenv("NETGEAR_PASSWORD", "")
    if not password:
        raise RouterError("NETGEAR_PASSWORD is not set")
    url = f"http://{host}/"
    manager = urllib.request.HTTPPasswordMgrWithDefaultRealm()
    manager.add_password(None, url, "admin", password)
    opener = urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()),
        urllib.request.HTTPBasicAuthHandler(manager))
    return opener, url


def parse_channels(page: str) -> List[Dict[str, Any]]:
    """Reads both radios from the wireless settings page.

    Returns:
        `{up, band, channel, width, auto}` per radio. A radio set to channel 0
        (Auto) is left out, because the page gives no current channel for it.
    """
    radios = []
    for band, field, mode in (("2.4", "initChannel", "opmode"),
                              ("5", "initChannel_an", "opmode_an")):
        channel = re.search(
            rf'name=["\']?{field}["\']?\s+value=["\']?(\d+)', page)
        if not channel or channel.group(1) == "0":
            continue
        select = re.search(
            rf'<select[^>]*name=["\']?{mode}["\'\s>].*?</select>', page,
            re.S | re.I)
        chosen = re.search(
            r'<option\s+value="([^"]*)"\s*selected', select.group(0)
        ) if select else None
        radios.append({
            "up": True, "band": band, "channel": int(channel.group(1)),
            "width": _WIDTHS.get(chosen.group(1)) if chosen else None,
            "auto": False,
        })
    return radios


def parse_ssids(page: str) -> List[str]:
    """Reads the 2.4 GHz and 5 GHz SSIDs from `WLG_wireless_dual_band.htm`."""
    ssids: List[str] = []
    for field in ("ssid", "ssid_an"):
        match = re.search(rf'name=["\']?{field}["\']?\s+value=["\']([^"\']*)["\']',
                          page, re.I)
        if match and match.group(1) and match.group(1) not in ssids:
            ssids.append(match.group(1))
    return ssids


def parse_clients(page: str, ssids: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    """Reads connected wireless devices from `DEV_device.htm`."""
    if "Wireless Devices" not in page:
        return []
    wireless_part = page.split("Wireless Devices", 1)[1]
    rows = re.findall(
        r'<td[^>]*><span class="ttext">([0-9.]+)</span></td>\s*'
        r'<td[^>]*><span class="ttext">([^<]*)</span></td>\s*'
        r'<td[^>]*><span class="ttext">([0-9A-Fa-f:]{17})</span></td>',
        wireless_part)
    ssid = " / ".join(ssids) if ssids else None
    clients: List[Dict[str, Any]] = []
    for ip, name, mac in rows:
        cleaned = name.strip()
        clients.append({
            "mac": mac.upper(),
            "ip": ip,
            "hostname": cleaned if cleaned not in ("--", "") else None,
            "ssid": ssid,
            "band": "2.4/5",
            "rssi_dbm": None,
            "tx_mbps": None,
            "rx_mbps": None,
        })
    return clients


def read_radios(host: str) -> List[Dict[str, Any]]:
    """Fetches the settings page.

    The password is `NETGEAR_PASSWORD`, loaded the way `wifi_ap_survey.py`
    loads it.

    Raises:
        RouterError: No password, the request failed, or no channels found.
    """
    opener, url = _build_opener(host)
    request = urllib.request.Request(url + _PAGE,
                                     headers={"User-Agent": "curl/7.68.0"})
    radios: List[Dict[str, Any]] = []
    try:
        for _ in (1, 2):  # the first reply can be a session notice
            with opener.open(request, timeout=8) as reply:
                radios = parse_channels(reply.read().decode("utf-8", "ignore"))
            if radios:
                return radios
    except urllib.error.HTTPError as error:
        raise RouterError(f"HTTP {error.code}") from error
    except OSError as error:
        raise RouterError(str(error)) from error
    raise RouterError("no fixed channel on the settings page")


def read_clients(host: str) -> List[Dict[str, Any]]:
    """Fetches connected wireless clients and SSIDs from a Netgear router."""
    opener, url = _build_opener(host)
    headers = {"User-Agent": "curl/7.68.0"}
    ssids: List[str] = []
    try:
        try:
            with opener.open(urllib.request.Request(url + _PAGE, headers=headers),
                             timeout=5) as reply:
                ssids = parse_ssids(reply.read().decode("utf-8", "ignore"))
        except (OSError, urllib.error.HTTPError):
            pass
        with opener.open(urllib.request.Request(url + _DEVICES_PAGE, headers=headers),
                         timeout=8) as reply:
            return parse_clients(reply.read().decode("utf-8", "ignore"), ssids)
    except urllib.error.HTTPError as error:
        raise RouterError(f"HTTP {error.code}") from error
    except OSError as error:
        raise RouterError(str(error)) from error
