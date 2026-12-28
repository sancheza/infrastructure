"""Gathers access point, client and ping data into one report."""

import concurrent.futures
import contextlib
import datetime
import io
import pathlib
import time
import tomllib
from typing import Any, Callable, Dict, List, Optional, Set

from core import wifi_channel_store
from core import wifi_client
from core import wifi_crowding
from core import wifi_devices
from core import wifi_findings
from core import wifi_mediatek
from core import wifi_netgear
from core import wifi_recommend
from core import reservation_list
from core import wifi_reservations
from core import wifi_spot
from core import wifi_verizon
import wifi_ap_survey

SCHEMA_VERSION = 1
ROOT = pathlib.Path(__file__).resolve().parent.parent
WATCH_SECONDS = 60
AUDIT_STEPS = ["Find access points", "Read access points",
               "Read this computer", "Measure failed packets", "Check devices",
               "Analyze"]
SPOT_STEPS = ["Find access points", "Read access points",
              "Read this computer", "Ping all targets", "Read again",
              "Check devices", "Analyze"]
Progress = Callable[[str], None]


class ConfigError(Exception):
    """The settings file is unreadable or wrong."""


def load_config(path: Optional[pathlib.Path]) -> Dict[str, Any]:
    """Reads the local settings file; a missing default file gives `{}`.

    Raises:
        ConfigError: A named file is missing, or a file is not valid.
    """
    target = path or ROOT / "wifi_diag.toml"
    if not target.is_file():
        if path:
            raise ConfigError(f"no such settings file: {target}")
        return {}
    try:
        config = tomllib.loads(target.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise ConfigError(f"{target}: {error}") from error
    for ap in config.get("ap", []):
        if ap.get("type") not in ("asus", "verizon", "netgear", "manual"):
            raise ConfigError(
                f"{target}: ap type must be asus, verizon, netgear or manual")
        if ap["type"] != "manual" and not ap.get("host"):
            raise ConfigError(f"{target}: a {ap['type']} ap needs a host")
    return config


def configured_aps(config: Dict[str, Any],
                   routers: Optional[str] = None) -> List[Dict[str, Any]]:
    """Returns access points from `--routers`, the settings file, or discovery."""
    if routers:
        return [{"type": "asus", "host": h.strip(), "name": h.strip()}
                for h in routers.split(",") if h.strip()]
    if config.get("ap"):
        return [{**ap, "name": ap.get("name") or ap.get("host", "manual")}
                for ap in config["ap"]]
    # The survey tool prints progress, which must not mix into our output.
    with contextlib.redirect_stdout(io.StringIO()):
        wifi_ap_survey.load_dotenv_file()
        found = wifi_ap_survey.auto_discover_aps(
            str(reservation_list.current_file(reservation_list.service_url())[0]))
    return [{"type": brand if brand in ("asus", "verizon", "netgear") else "manual", "host": ip,
             "name": f"{brand} {ip}", "brand": brand} for ip, brand in found]


def manual_radios(entries: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Turns typed-in channel entries into radio records."""
    return [{"up": True, "auto": bool(r.get("auto")), "band": str(r["band"]),
             "channel": int(r["channel"]),
             "width": None if r.get("width", 20) is None
             else int(r.get("width", 20))} for r in entries]


def read_ap(spec: Dict[str, Any], scan: bool = False) -> Dict[str, Any]:
    """Reads one access point, or returns its hand-written radio settings."""
    ap = {"name": spec["name"], "host": spec.get("host"), "type": spec["type"],
          "radios": [], "interfaces": [], "stations": [], "error": None}
    typed = manual_radios(
        wifi_channel_store.load().get(spec.get("host") or "")
        or spec.get("radios", []))
    if spec["type"] == "manual":
        ap["radios"] = typed
        return ap
    try:
        if spec["type"] == "verizon":
            ap["radios"] = wifi_verizon.read_radios(spec["host"])
        elif spec["type"] == "netgear":
            ap["radios"] = wifi_netgear.read_radios(spec["host"])
        else:
            ap.update(wifi_mediatek.read_full(
                spec["host"], scan=scan, user=spec.get("user", "admin"),
                identity=spec.get("identity")))
    except wifi_mediatek.AccessPointError as error:
        ap["error"] = str(error)
    except (wifi_verizon.RouterError, wifi_netgear.RouterError) as error:
        ap["error"] = str(error)
        ap["radios"] = typed  # fall back to what was typed in
    return ap


def _read_aps(specs: List[Dict[str, Any]],
              scan: bool = False) -> List[Dict[str, Any]]:
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        return list(pool.map(lambda s: read_ap(s, scan), specs))


def _sample(specs: List[Dict[str, Any]]) -> Dict[str, Any]:
    def one(spec):
        try:
            return spec["name"], wifi_mediatek.read_sample(
                spec["host"], user=spec.get("user", "admin"),
                identity=spec.get("identity"))
        except wifi_mediatek.AccessPointError:
            return spec["name"], None
    readable = [s for s in specs if s["type"] == "asus"]
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        return dict(pool.map(one, readable))


def _add_measurements(aps: List[Dict[str, Any]], first: Dict[str, Any],
                      last: Dict[str, Any], seconds: float) -> None:
    """Puts each radio's failed packets over a time window into the report."""
    for ap in aps:
        before, after = first.get(ap["name"]), last.get(ap["name"])
        for radio in ap["radios"]:
            name = radio.get("interface")
            if before and after and name:
                radio["tx_now"] = wifi_findings.measure(
                    before["counters"][name], after["counters"][name], seconds)
                radio["tx_error_percent"] = (
                    radio["tx_now"] or {}).get("percent")


def locate_client(client: Dict[str, Any], aps: List[Dict[str, Any]]) -> None:
    """Finds the access point this computer is on and adds its view of it.

    The access point's send rate is this computer's receive rate, which macOS
    does not report itself.
    """
    matches = []
    for ap in aps:
        for station in ap.get("stations", []):
            if station["mac"] == client.get("mac"):
                matches.append((ap, station))
    band = client.get("band")
    matches.sort(key=lambda m: m[1].get("band") != band)
    if not matches:
        return
    ap, station = matches[0]
    client["ap_name"] = ap["name"]
    client.setdefault("rx_mbps", station["ap_tx_mbps"])
    client["ap_rssi_dbm"] = station["rssi_dbm"]
    for radio in ap["radios"]:
        if radio["band"] == station["band"]:
            client["ap_radio"] = radio
            client.setdefault("bssid", radio.get("bssid"))


def spot_targets(config: Dict[str, Any], client: Dict[str, Any],
                 specs: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    """Lists the gateway, DNS server, access points and an outside address."""
    targets, seen = [], set()
    wanted = [("Router", client.get("router"), "gateway"),
              ("DNS server", client.get("dns"), "dns")]
    wanted += [(s["name"], s.get("host"), "ap") for s in specs]
    wanted.append(("Internet", config.get("external", "1.1.1.1"), "wan"))
    for name, host, kind in wanted:
        if host and host not in seen:
            seen.add(host)
            targets.append({"name": name, "host": host, "kind": kind})
    return targets


def reservations_file(config: Dict[str, Any]) -> pathlib.Path:
    """The live list's saved copy, or the configured file when there is none."""
    fallback = ROOT / config.get("reservations", "dhcp_reservations.csv")
    url = config.get("reservation_service")
    if not url:
        return fallback
    return reservation_list.current_file(url, fallback)[0]


def address_check(config: Dict[str, Any], aps: List[Dict[str, Any]],
                  client: Dict[str, Any],
                  arp: Dict[str, str]) -> List[Dict[str, str]]:
    """Checks addresses against the reservation service, or else the file.

    The service is used when `reservation_service` is set in the settings file
    and the read-only token is available.
    """
    path = reservations_file(config)
    reservations, _ = wifi_ap_survey.load_network_inventory(str(path))
    important = {a["host"] for a in aps if a["host"]}
    live = dict(arp)
    if client.get("ip") and client.get("mac"):
        live[client["ip"]] = client["mac"]
        important.add(client["ip"])
    live = {ip: wifi_client.normalize_mac(mac) for ip, mac in live.items()}
    reason = None
    url = config.get("reservation_service")
    if url:
        token = wifi_reservations.read_token()
        if not token:
            reason = f"{wifi_reservations.TOKEN_NAME} is not set"
        else:
            try:
                return wifi_reservations.check(
                    wifi_reservations.client_for(url, token), live,
                    reservations, important)
            except wifi_reservations.ServiceError as error:
                reason = str(error)
    source = path.name
    if path.is_file():
        saved = datetime.date.fromtimestamp(path.stat().st_mtime)
        source = f"{path.name} (saved {saved.isoformat()})"
    found = wifi_findings.address_findings(
        reservations, arp, client, important, source)
    if reason:
        found.append(wifi_findings.finding(
            wifi_findings.INFO, "Reservation service not used",
            f"{reason}. Addresses were compared with {source}, which can be "
            "out of date."))
    return found


def own_networks(config: Dict[str, Any],
                 aps: List[Dict[str, Any]]) -> Set[str]:
    """Your network names: from the settings and the ASUS radios."""
    names = set(config.get("my_networks", []))
    names.update(r["ssid"] for ap in aps for r in ap["radios"] if r.get("ssid"))
    return names


def check_devices(config: Dict[str, Any], aps: List[Dict[str, Any]],
                  client: Dict[str, Any]) -> None:
    """Pings every device connected to the ASUS radios."""
    if not any(ap["stations"] for ap in aps):
        return
    router = client.get("router") or ""
    if router:
        # One ping each fills this computer's address table.
        base = router.rsplit(".", 1)[0]
        wifi_spot.run_targets(
            [{"name": str(i), "host": f"{base}.{i}", "kind": "ap"}
             for i in range(2, 255)], 1, 0.5)
    addresses = {mac: ip for ip, mac in wifi_client.arp_table().items()}
    reservations, _ = wifi_ap_survey.load_network_inventory(
        str(reservations_file(config)))
    wifi_devices.check(aps, addresses, reservations, client.get("mac") or "")


def build_report(config: Dict[str, Any], aps: List[Dict[str, Any]],
                 client: Dict[str, Any], arp: Dict[str, str],
                 spot: Optional[Dict[str, Any]] = None,
                 addresses: Optional[List[Dict[str, str]]] = None
                 ) -> Dict[str, Any]:
    """Runs every check and returns the report that `--json` prints."""
    lossy = bool(spot) and spot["verdict"].startswith("Loss")
    findings = []
    for ap in aps:
        if ap["error"]:
            findings.append(wifi_findings.finding(
                wifi_findings.WARNING, f"{ap['name']}: could not be read",
                ap["error"], "Check its login and that it is powered on."))
        elif ap["type"] == "manual" and not ap["radios"]:
            findings.append(wifi_findings.finding(
                wifi_findings.INFO, f"{ap['name']}: channels not entered",
                "This tool cannot read this model, so overlap with it is not "
                "checked.", "Press c in the dashboard to enter its channels."))
            findings[-1]["ap"] = ap["host"]
    for ap in aps:
        if ap["host"] in arp:
            ap["mac"] = wifi_client.normalize_mac(arp[ap["host"]])
    suggestions = wifi_recommend.recommend(
        aps, own_networks(config, aps), bool(config.get("allow_dfs")))
    findings += wifi_crowding.crowding_findings(
        aps, own_networks(config, aps), set(config.get("my_hubs", [])),
        bool(config.get("allow_dfs")))
    findings += wifi_findings.channel_findings(aps, suggestions)
    findings += wifi_findings.duplicate_findings(aps)
    findings += wifi_findings.radio_findings(aps)
    findings += wifi_findings.restart_findings(aps)
    names, _ = wifi_ap_survey.load_network_inventory(
        str(reservations_file(config)))
    findings += wifi_findings.hop_findings(aps, names)
    findings += wifi_findings.client_findings(client, aps, lossy, bool(spot))
    if addresses is None:
        addresses = address_check(config, aps, client, arp)
    findings += addresses
    if lossy:
        findings.append(wifi_findings.finding(
            wifi_findings.CRITICAL, spot["verdict"], spot["detail"]))
    findings.sort(key=lambda f: wifi_findings.ORDER[f["severity"]])
    return {
        "schema_version": SCHEMA_VERSION,
        "created": datetime.datetime.now().astimezone().isoformat(
            timespec="seconds"),
        "findings": findings, "access_points": aps, "client": client,
        "address_findings": addresses,
        "suggestions": suggestions,
        "spot_test": spot,
    }


def run(config: Dict[str, Any], routers: Optional[str] = None,
        spot: bool = False, duration: float = 30, interval: float = 0.2,
        progress: Optional[Progress] = None,
        watch: float = WATCH_SECONDS, scan: bool = False) -> Dict[str, Any]:
    """Runs an audit, with a spot test when asked.

    Args:
        config: Settings from `load_config`.
        routers: Comma-separated access point addresses that replace the config.
        spot: Also ping every target while watching the radios.
        duration: Spot test length in seconds.
        interval: Seconds between pings.
        progress: Called with each step name as it starts.
        watch: Seconds to count failed packets when there is no spot test.
        scan: Have the ASUS access points scan for nearby networks first.

    Returns:
        The report.
    """
    step = progress or (lambda name: None)
    step(AUDIT_STEPS[0])
    specs = configured_aps(config, routers)
    step(AUDIT_STEPS[1])
    aps = _read_aps(specs, scan)
    read_at = time.monotonic()
    step(AUDIT_STEPS[2])
    client = wifi_client.snapshot()
    locate_client(client, aps)
    result = None
    if not spot:
        step(AUDIT_STEPS[3])
        readable = any(a["type"] == "asus" and not a["error"] for a in aps)
        if watch and readable:
            time.sleep(max(watch - (time.monotonic() - read_at), 0))
            first = {a["name"]: {"counters": {
                r["interface"]: r["counters"] for r in a["radios"]}}
                for a in aps if a["type"] == "asus"}
            _add_measurements(aps, first, _sample(specs),
                              time.monotonic() - read_at)
    else:
        step(SPOT_STEPS[3])
        targets = spot_targets(config, client, specs)
        before = _sample(specs)
        started = time.monotonic()
        with concurrent.futures.ThreadPoolExecutor(1) as pool:
            pinging = pool.submit(
                wifi_spot.run_targets, targets, duration, interval)
            time.sleep(duration / 2)
            during = _sample(specs)
            pings = pinging.result()
        step(SPOT_STEPS[4])
        after = _sample(specs)
        later = wifi_client.snapshot(details=False)
        _add_measurements(aps, before, after, time.monotonic() - started)
        middle = [s for data in during.values() if data
                  for s in data["stations"] if s["mac"] == client.get("mac")]
        if middle:
            client["rx_mbps"] = middle[0]["ap_tx_mbps"]
        roamed = any(client.get(k) != later.get(k) and later.get(k) is not None
                     for k in ("channel", "bssid") if k in later
                     and (k != "bssid" or later.get("wdutil")))
        result = {
            "duration_s": duration, "interval_s": interval, "targets": pings,
            "roamed": roamed, "client_after": {
                k: v for k, v in later.items() if k != "nearby"},
            **wifi_spot.classify(pings),
        }
        if roamed:
            result["detail"] += " The computer changed channel or access point."
    step("Check devices")
    check_devices(config, aps, client)
    step("Analyze")
    return build_report(config, aps, client, wifi_client.arp_table(), result)
