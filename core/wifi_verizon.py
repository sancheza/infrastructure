"""Reads channel settings from a Verizon router or extender (including the
Verizon E3200) through its web interface.

One login, one page, then logout. Channel and width values are kept, with the
nearby networks the router lists on the same page.
"""

import contextlib
import http.cookiejar
import json
import os
import re
import ssl
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List

import wifi_ap_survey

# Page name of each radio and the band it is on.
RADIOS = (("24G", "2.4"), ("5G", "5"), ("5G_H", "5"), ("6G", "6"))
_PAGE = "cgi/cgi_wifi_channel_settings.js"


class RouterError(Exception):
    """The router could not be read."""


def parse_channels(script: str) -> List[Dict[str, Any]]:
    """Reads the radios from the channel settings script.

    Args:
        script: Text of `cgi_wifi_channel_settings.js`.

    Returns:
        `{up, band, channel, width, auto}` for each radio with a current
        channel. A configured channel of 0 is read as Auto.
    """
    def value(name: str) -> str:
        match = re.search(
            rf'addROD\(\s*"{name}"\s*,\s*\'?(\d+)\'?\s*\)', script)
        return match.group(1) if match else ""

    radios = []
    for suffix, band in RADIOS:
        channel = value(f"curr_channel{suffix}")
        if not channel:
            continue
        configured = re.search(
            rf'addCfg\(\s*"wireless_channel{suffix}"\s*,\s*"[^"]*"\s*,'
            r'\s*"(\d+)"', script)
        width = value(f"channel_width{suffix}")
        radios.append({
            "up": True, "band": band, "channel": int(channel),
            "width": int(width) if width else None,
            "auto": bool(configured) and configured.group(1) == "0",
        })
    return radios


def parse_neighbors(script: str) -> List[Dict[str, Any]]:
    """Reads the nearby networks the settings script lists.

    Returns:
        `{ssid, channel, width, rssi_dbm, seen}`, where seen is a date.
    """
    found = []
    for block in re.findall(r"\{[^{}]*\}", script):
        try:
            item = json.loads(block)
            found.append({
                "ssid": str(item.get("ssid", "")),
                "channel": int(item.get("primary_channel") or item["channel"]),
                "width": int(item.get("bw") or 20),
                "rssi_dbm": int(item["rssi"]),
                "seen": str(item.get("timestamp", ""))[:10] or None,
            })
        except (ValueError, KeyError, TypeError):
            continue  # not a network entry
    return found


def read_radios(host: str) -> List[Dict[str, Any]]:
    """Logs in, reads the channel settings and logs out.

    The password is `VERIZON_PASSWORD`, loaded the way `wifi_ap_survey.py`
    loads it. One login attempt is made, to stay clear of the router's lockout.

    Raises:
        RouterError: No password, login refused, or no channels on the page.
    """
    wifi_ap_survey.load_dotenv_file()
    password = os.getenv("VERIZON_PASSWORD", "")
    if not password:
        raise RouterError("VERIZON_PASSWORD is not set")
    # These routers use self-signed certificates.
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    opener = urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=context),
        urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    base = f"https://{host}"
    encode = wifi_ap_survey.VerizonCollector
    try:
        with opener.open(f"{base}/loginStatus.cgi", timeout=6) as reply:
            token = json.load(reply).get("loginToken", "")
        if not token:
            raise RouterError("no login token")
        form = urllib.parse.urlencode({
            "luci_username": encode._arc_md5(
                os.getenv("VERIZON_USERNAME", "admin")),
            "luci_password": encode._login_encode(password, token),
            "luci_view": "Desktop", "luci_token": token,
            "luci_keep_login": "0"}).encode()
        with opener.open(urllib.request.Request(f"{base}/login.cgi",
                                                data=form), timeout=6):
            pass
        try:
            with opener.open(f"{base}/{_PAGE}", timeout=8) as reply:
                script = reply.read().decode("utf-8", "ignore")
            radios = parse_channels(script)
            neighbors = parse_neighbors(script)
            for radio in radios:
                radio["neighbors"] = [
                    n for n in neighbors
                    if (n["channel"] <= 14) == (radio["band"] == "2.4")]
        finally:
            _logout(opener, base)
    except urllib.error.HTTPError as error:
        raise RouterError(f"HTTP {error.code}") from error
    except (OSError, ValueError) as error:
        raise RouterError(str(error)) from error
    if not radios:
        raise RouterError("no channels on the settings page")
    return radios


def _logout(opener: urllib.request.OpenerDirector, base: str) -> None:
    """Ends the session so the router's session slots do not fill up."""
    with contextlib.suppress(OSError, ValueError):
        with opener.open(f"{base}/loginStatus.cgi", timeout=3) as reply:
            session = json.load(reply).get("token", "")
        data = urllib.parse.urlencode({"token": session}).encode()
        opener.open(urllib.request.Request(f"{base}/logout.cgi", data=data),
                    timeout=4)
