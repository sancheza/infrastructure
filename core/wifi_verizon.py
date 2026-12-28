"""Reads channel settings and connected stations from a Verizon router or
extender (including the Verizon CR1000A and E3200) through its web interface.

One login, the requested page(s), then logout. Channel and width values are
kept, with nearby networks and SON topology stations when available.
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
from typing import Any, Dict, Iterator, List, Optional, Tuple

from core import wifi_client
import wifi_ap_survey

# Page name of each radio and the band it is on.
RADIOS = (("24G", "2.4"), ("5G", "5"), ("5G_H", "5"), ("6G", "6"))
_PAGE = "cgi/cgi_wifi_channel_settings.js"
_OWL_PAGE = "cgi/cgi_owl.js"
_BASIC_PAGE = "cgi/cgi_basic.js"
_KNOWN_PAGE = "cgi/cgi_known_devices.js"
_PRIMARY_PAGE = "cgi/cgi_wifi_primary.js"
_IOT_PAGE = "cgi/cgi_wifi_iot.js"

_BSSID_FIELDS = (
    ("bssid_2g", "essid_2g", "2.4"),
    ("bssid_2g_iot", "essid_2g_iot", "2.4"),
    ("bssid_2g_gst", "essid_2g_gst", "2.4"),
    ("bssid_5g", "essid_5g", "5"),
    ("bssid_5g_h", "essid_5g_h", "5"),
    ("bssid_5g_gst", "essid_5g_gst", "5"),
    ("bssid_5g_h_gst", "essid_5g_h_gst", "5"),
    ("bssid_6g", "essid_6g", "6"),
)


class RouterError(Exception):
    """The router could not be read."""


def parse_channels(script: str) -> List[Dict[str, Any]]:
    """Reads the radios from the channel settings script.

    Args:
        script: Text of `cgi_wifi_channel_settings.js`.

    Returns:
        `{up, band, channel, width, auto}` for each radio with a current
        channel. A configured channel of 0 is read as Auto. `up` is False
        when the radio is switched off; its channel is still listed.
    """
    def value(name: str) -> str:
        match = re.search(
            rf'addROD\(\s*"{name}"\s*,\s*\'?(\d+)\'?\s*\)', script)
        return match.group(1) if match else ""

    def switch(name: str, state: str) -> bool:
        return bool(re.search(
            rf'addCfg\(\s*"{name}"\s*,\s*"[^"]*"\s*,\s*"{state}"', script))

    radios = []
    for suffix, band in RADIOS:
        channel = value(f"curr_channel{suffix}")
        if not channel:
            continue
        configured = re.search(
            rf'addCfg\(\s*"wireless_channel{suffix}"\s*,\s*"[^"]*"\s*,'
            r'\s*"(\d+)"', script)
        width = value(f"channel_width{suffix}")
        # Either switch turns the radio off. The separate IoT network is on
        # 2.4 GHz and keeps that radio transmitting.
        main_off = switch(f"wl_enable{suffix}", "0") and not (
            suffix == "24G" and switch("iot_enable", "1"))
        up = not (switch(f"Wireless_enable{suffix}", "0") or main_off)
        radios.append({
            "up": up, "band": band, "channel": int(channel),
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


def _extract_addrod_json(script: str, name: str) -> Any:
    """Extracts a JSON object or array argument from an `addROD` call."""
    pattern = re.compile(rf'addROD\(\s*["\']{re.escape(name)}["\']\s*,\s*')
    match = pattern.search(script)
    if not match:
        return None
    try:
        value, _ = json.JSONDecoder().raw_decode(script[match.end():])
        return value
    except ValueError:
        return None


def _parse_int(value: Any) -> Optional[int]:
    match = re.search(r"-?\d+", str(value or ""))
    return int(match.group()) if match else None


def parse_topology_nodes(script: str) -> Dict[str, Dict[str, Any]]:
    """Reads Verizon SON mesh nodes from `dump_toplogy_map_info`.

    Returns:
        Mapping from uppercase node MAC to `{mac, ip, model, name, role,
        master, bssids}` where `bssids` maps uppercase BSSID to `(band, ssid)`.
    """
    payload = _extract_addrod_json(script, "dump_toplogy_map_info")
    if not isinstance(payload, dict):
        return {}
    nodes: Dict[str, Dict[str, Any]] = {}
    for node in payload.get("nodes", []):
        raw_mac = str(node.get("device_mac") or node.get("device_id") or "")
        if ":" not in raw_mac:
            continue
        mac = wifi_client.normalize_mac(raw_mac)
        bssids: Dict[str, Tuple[str, str]] = {}
        for b_key, s_key, band in _BSSID_FIELDS:
            bssid = str(node.get(b_key, "")).strip()
            ssid = str(node.get(s_key, "")).strip()
            if ":" in bssid and bssid != "00:00:00:00:00:00":
                bssids[wifi_client.normalize_mac(bssid)] = (band, ssid)
        role = str(node.get("connected_role", ""))
        nodes[mac] = {
            "mac": mac,
            "ip": str(node.get("device_ip", "")).strip() or None,
            "model": str(node.get("model_name") or node.get("product_id") or "").strip() or None,
            "name": str(node.get("device_name", "")).strip() or None,
            "role": role,
            "master": role == "configured_master" or str(node.get("connected_rootap", "")) == "1",
            "bssids": bssids,
        }
    return nodes


def parse_topology_stations(script: str) -> List[Dict[str, Any]]:
    """Reads active wireless stations across all SON nodes from `cgi_owl.js`."""
    nodes = parse_topology_nodes(script)
    payload = _extract_addrod_json(script, "dump_toplogy_station_info")
    if not isinstance(payload, dict):
        return []
    stations: List[Dict[str, Any]] = []
    for item in payload.get("stations", []):
        if str(item.get("online", "")) != "1":
            continue
        conn_type = str(item.get("connect_type", "")).strip()
        if conn_type.lower() in ("", "ether", "ethernet", "moca", "unknown"):
            continue
        raw_mac = str(item.get("station_mac", ""))
        if ":" not in raw_mac:
            continue
        mac = wifi_client.normalize_mac(raw_mac)
        parent_raw = str(item.get("parent_id") or item.get("parent_mac") or "")
        parent = nodes.get(wifi_client.normalize_mac(parent_raw), {}) if ":" in parent_raw else {}
        bssid_raw = str(item.get("connect_bssid", "")).strip()
        bssid = (wifi_client.normalize_mac(bssid_raw)
                 if ":" in bssid_raw and bssid_raw != "00:00:00:00:00:00" else None)
        band, ssid = parent.get("bssids", {}).get(bssid or "", (None, None))
        if not band:
            if "2.4" in conn_type:
                band = "2.4"
            elif "6" in conn_type:
                band = "6"
            elif "5" in conn_type:
                band = "5"
        rssi = _parse_int(item.get("signal_strength"))
        snr = _parse_int(item.get("snr"))
        channel = _parse_int(item.get("channel"))
        tx_mbps = _parse_int(item.get("tx_link_rate"))
        rx_mbps = _parse_int(item.get("link_rate"))
        stations.append({
            "mac": mac,
            "ip": str(item.get("station_ip", "")).strip() or None,
            "ap_ip": parent.get("ip"),
            "ap_model": parent.get("model"),
            "ap_name": parent.get("name"),
            "bssid": bssid,
            "ssid": ssid or None,
            "band": band,
            "channel": channel if channel and channel > 0 else None,
            "rssi_dbm": rssi if rssi is not None and rssi < 0 else None,
            "snr_db": snr if snr and snr > 0 else None,
            "tx_mbps": tx_mbps if tx_mbps and tx_mbps > 0 else None,
            "rx_mbps": rx_mbps if rx_mbps and rx_mbps > 0 else None,
        })
    return stations


@contextlib.contextmanager
def _session(host: str) -> Iterator[Tuple[urllib.request.OpenerDirector, str]]:
    """Authenticates to a Verizon router/extender and logs out cleanly."""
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
        username = os.getenv("VERIZON_USERNAME", "admin")
        candidates = [username]
        alt = username.lower() if username != username.lower() else username.capitalize()
        if alt not in candidates:
            candidates.append(alt)
        logged_in = False
        last_error: Optional[Exception] = None
        for candidate in candidates:
            form = urllib.parse.urlencode({
                "luci_username": encode._arc_md5(candidate),
                "luci_password": encode._login_encode(password, token),
                "luci_view": "Desktop", "luci_token": token,
                "luci_keep_login": "0"}).encode()
            try:
                with opener.open(urllib.request.Request(f"{base}/login.cgi",
                                                        data=form), timeout=6):
                    logged_in = True
                    break
            except urllib.error.HTTPError as error:
                last_error = error
                if error.code != 403:
                    raise
        if not logged_in and last_error is not None:
            raise last_error
        try:
            yield opener, base
        finally:
            _logout(opener, base)
    except urllib.error.HTTPError as error:
        raise RouterError(f"HTTP {error.code}") from error
    except (OSError, ValueError) as error:
        raise RouterError(str(error)) from error


def read_radios(host: str) -> List[Dict[str, Any]]:
    """Logs in, reads the channel settings and logs out.

    The password is `VERIZON_PASSWORD`, loaded the way `wifi_ap_survey.py`
    loads it. One login attempt is made, to stay clear of the router's lockout.

    Raises:
        RouterError: No password, login refused, or no channels on the page.
    """
    with _session(host) as (opener, base):
        try:
            with opener.open(f"{base}/{_PAGE}", timeout=8) as reply:
                script = reply.read().decode("utf-8", "ignore")
            radios = parse_channels(script)
            neighbors = parse_neighbors(script)
            for radio in radios:
                radio["neighbors"] = [
                    n for n in neighbors
                    if (n["channel"] <= 14) == (radio["band"] == "2.4")]
        except urllib.error.HTTPError as error:
            raise RouterError(f"HTTP {error.code}") from error
        except (OSError, ValueError) as error:
            raise RouterError(str(error)) from error
    if not radios:
        raise RouterError("no channels on the settings page")
    return radios


def _read_legacy_stations(opener: urllib.request.OpenerDirector,
                          base: str, host: str) -> List[Dict[str, Any]]:
    """Fallback station reader using `cgi_known_devices.js`."""
    ssid_primary = "Primary"
    ssid_iot = "IoT"
    ssid_guest = "Guest"
    with contextlib.suppress(OSError, urllib.error.HTTPError):
        with opener.open(f"{base}/{_PRIMARY_PAGE}", timeout=4) as reply:
            text = reply.read().decode("utf-8", errors="ignore")
            m_pri = re.search(
                r'addCfg\s*\(\s*["\']wl_ssid(?:24G|5G|6G)["\']\s*,\s*[^,]+\s*,\s*["\']([^"\']+)["\']',
                text)
            if m_pri:
                ssid_primary = m_pri.group(1)
            m_gst = re.search(
                r'addCfg\s*\(\s*["\']guest_ssid["\']\s*,\s*[^,]+\s*,\s*["\']([^"\']+)["\']',
                text)
            if m_gst:
                ssid_guest = m_gst.group(1)
    with contextlib.suppress(OSError, urllib.error.HTTPError):
        with opener.open(f"{base}/{_IOT_PAGE}", timeout=4) as reply:
            text = reply.read().decode("utf-8", errors="ignore")
            m_iot = re.search(
                r'addCfg\s*\(\s*["\']iot_ssid["\']\s*,\s*[^,]+\s*,\s*["\']([^"\']+)["\']',
                text)
            if m_iot:
                ssid_iot = m_iot.group(1)
    with opener.open(f"{base}/{_KNOWN_PAGE}", timeout=6) as reply:
        dev_js = reply.read().decode("utf-8", errors="ignore")
    match = re.search(
        r'addROD\s*\(\s*["\']get_wlan_stat_info["\']\s*,\s*(\[.*?\])\s*\);',
        dev_js, re.DOTALL)
    if not match:
        return []
    raw_list = re.sub(r",\s*\]", "]", match.group(1).replace("'", '"'))
    stations: List[Dict[str, Any]] = []
    for entry in json.loads(raw_list):
        if len(entry) < 8:
            continue
        mac, iface, _mode, _mimo, rssi, snr, _pkts, rate_kbps = entry[:8]
        if "ath0" in iface:
            band, ssid = "5", ssid_primary
        elif "ath2" in iface:
            band, ssid = "6", ssid_primary
        elif "ath12" in iface:
            band, ssid = "2.4", ssid_iot
        elif "ath11" in iface:
            band, ssid = "2.4", ssid_guest
        else:
            band, ssid = "2.4", ssid_primary
        rssi_val = _parse_int(rssi)
        snr_val = _parse_int(snr)
        rate_val = round(float(rate_kbps) / 1000) if rate_kbps else None
        stations.append({
            "mac": wifi_client.normalize_mac(mac),
            "ip": None,
            "ap_ip": host,
            "ap_model": "Verizon Fios Router",
            "ap_name": None,
            "bssid": None,
            "ssid": ssid,
            "band": band,
            "channel": None,
            "rssi_dbm": rssi_val if rssi_val is not None and rssi_val < 0 else None,
            "snr_db": snr_val if snr_val and snr_val > 0 else None,
            "tx_mbps": rate_val,
            "rx_mbps": rate_val,
        })
    return stations


def read_topology(host: str) -> Dict[str, Any]:
    """Reads SON nodes and active wireless stations from a Verizon router or extender.

    When run against an E3200 extender (`configured_slave`), follows the
    master router IP in `dump_toplogy_map_info` and returns the topology from
    the master with `requested_host` preserved.
    """
    master_host: Optional[str] = None
    with _session(host) as (opener, base):
        try:
            with opener.open(f"{base}/{_OWL_PAGE}", timeout=8) as reply:
                script = reply.read().decode("utf-8", "ignore")
            nodes = parse_topology_nodes(script)
            stations = parse_topology_stations(script)
            if nodes or stations:
                return {"nodes": nodes, "stations": stations}
        except urllib.error.HTTPError as error:
            if error.code != 500:
                raise RouterError(f"HTTP {error.code}") from error
        except (OSError, ValueError) as error:
            raise RouterError(str(error)) from error

        # E3200 extenders return HTTP 500 on cgi_owl.js and cgi_known_devices.js;
        # cgi_basic.js identifies the master router IP.
        with contextlib.suppress(urllib.error.HTTPError, OSError, ValueError):
            with opener.open(f"{base}/{_BASIC_PAGE}", timeout=6) as reply:
                basic_js = reply.read().decode("utf-8", "ignore")
            nodes = parse_topology_nodes(basic_js)
            for node in nodes.values():
                if node.get("master") and node.get("ip") and node["ip"] != host:
                    master_host = node["ip"]
                    break

        if not master_host:
            try:
                return {
                    "nodes": {},
                    "stations": _read_legacy_stations(opener, base, host),
                }
            except urllib.error.HTTPError as error:
                raise RouterError(f"HTTP {error.code}") from error
            except (OSError, ValueError) as error:
                raise RouterError(str(error)) from error

    return read_topology(master_host)


def read_stations(host: str, all_nodes: bool = False) -> List[Dict[str, Any]]:
    """Returns active wireless stations for `host` (or all SON nodes if `all_nodes`)."""
    topo = read_topology(host)
    stations = topo["stations"]
    if all_nodes or not topo["nodes"]:
        return stations
    return [s for s in stations if s.get("ap_ip") == host]


def _logout(opener: urllib.request.OpenerDirector, base: str) -> None:
    """Ends the session so the router's session slots do not fill up."""
    with contextlib.suppress(OSError, ValueError):
        with opener.open(f"{base}/loginStatus.cgi", timeout=3) as reply:
            session = json.load(reply).get("token", "")
        data = urllib.parse.urlencode({"token": session}).encode()
        opener.open(urllib.request.Request(f"{base}/logout.cgi", data=data),
                    timeout=4)
