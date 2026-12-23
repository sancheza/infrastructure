"""Reads channel settings from a Netgear router's wireless settings page.

One request with the admin password. Only channel and speed mode are kept.
"""

import http.cookiejar
import os
import re
import urllib.request
from typing import Any, Dict, List

import wifi_ap_survey

_PAGE = "WLG_wireless_dual_band.htm"
# Speed mode value to channel width in MHz.
_WIDTHS = {"g and b": 20, "145Mbps": 20, "300Mbps": 40, "HT80": 80}


class RouterError(Exception):
    """The router could not be read."""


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


def read_radios(host: str) -> List[Dict[str, Any]]:
    """Fetches the settings page.

    The password is `NETGEAR_PASSWORD`, loaded the way `wifi_ap_survey.py`
    loads it.

    Raises:
        RouterError: No password, the request failed, or no channels found.
    """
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
    request = urllib.request.Request(url + _PAGE,
                                     headers={"User-Agent": "curl/7.68.0"})
    radios: List[Dict[str, Any]] = []
    try:
        for _ in (1, 2):  # the first reply can be a session notice
            with opener.open(request, timeout=8) as reply:
                radios = parse_channels(reply.read().decode("utf-8", "ignore"))
            if radios:
                return radios
    except OSError as error:
        raise RouterError(str(error)) from error
    raise RouterError("no fixed channel on the settings page")
