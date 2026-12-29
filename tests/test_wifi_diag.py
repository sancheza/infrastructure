"""Tests for wifi_diag. All names and addresses are made up."""

import asyncio
import datetime
import json
import subprocess
import sys
from pathlib import Path

import pytest
from textual.widgets import DataTable, Select

import wifi_diag_app
import wifi_diag_help
from core import wifi_channel_store, wifi_channels, wifi_client
from core import wifi_crowding, wifi_devices
from core import wifi_collect, wifi_findings
from core import wifi_mediatek, wifi_netgear, wifi_recommend
from core import wifi_reservations, wifi_spot
from core import wifi_verizon

SCRIPT = str(Path(__file__).resolve().parent.parent / "wifi_diag.py")
BSSID_A, BSSID_B = "02:00:00:00:00:0A", "02:00:00:00:00:0B"
STATION = "02:00:00:00:00:01"

OUTPUT = f"""@@MODEL
TEST-AP
@@NVRAM
wl0_channel=6
wl1_channel=0
@@DAT
HT_BW=0;0;0;0;0;0;1;1;1;1;1;1;
VHT_BW=0;0;0;0;0;0;1;1;1;1;1;1;
TxPower=100;80
AutoChannelSelect=0;0
@@IWCONFIG
ra0       RTWIFI SoftAP  ESSID:"example-net"
          Mode:Master  Channel=6  Access Point: {BSSID_A}

ra1       RTWIFI SoftAP  ESSID:"example-net"
          Mode:Master  Channel=6  Access Point: {BSSID_B}

rai0      RTWIFI SoftAP  ESSID:"example-5g"
          Mode:Master  Channel=149  Access Point: 02:00:00:00:00:0C
@@FLAGS
ra0 0x1303
ra1 0x1303
rai0 0x1303
@@BRIDGE
bridge name bridge id  STP enabled interfaces
br0  8000.020000000000  no  vlan1
                               ra0
                               rai0
@@SURVEY rai0
rai0      get_site_survey:
Ch  SSID                             BSSID             Enc      Auth            Siganl(%)W-Mode
149 other net                        02:00:00:00:00:0d AES      WPA2-Personal   80       11ac
@@STAT ra0
Tx success                      = 900
Tx fail count                   = 100, PER=10.0%
Rx success                      = 500
Rx with CRC                     = 5, PER=1.0%
@@STAT rai0
Tx success                      = 1000
Tx fail count                   = 0, PER=0.0%
@@STATIONS
[1.0] Show_MacTable_Proc(): arg=
[1.1] 02:00:00:00:00:99  STA   1   1  6 1 1 3  -50/-52/-127/-127  VHT/VHT  80M/80M  2S-M7/1S-M9  1/0  0/0  4  10/10  0  0
[2.0] Show_MacTable_Proc(): arg=
[2.1] {STATION}  STA   16   1      6   1   1   3      -35/-40/-127/-127   VHT/VHT     80M/80M  2S-M7/1S-M9   1/0    0/0       478    650/6   0      0         , 0, 0%
[2.2]                MaxCap:VHT   80M   wdev6  Time:0000:53:39
"""


def test_overlap_math():
    assert wifi_channels.occupied("5", 153, 80) == [149, 153, 157, 161]
    assert wifi_channels.overlap("5", (153, 40), (149, 80)) == "contained"
    assert wifi_channels.overlap("5", (149, 80), (157, 80)) == "co-channel"
    assert wifi_channels.overlap("5", (36, 80), (149, 80)) is None
    assert wifi_channels.overlap("2.4", (1, 20), (6, 20)) is None
    assert wifi_channels.overlap("2.4", (1, 20), (3, 20)) == "partial"
    assert wifi_channels.overlap("6", (1, 160), (29, 20)) == "contained"


def test_parse_access_point():
    ap = wifi_mediatek.parse_full(OUTPUT)
    two, five = ap["radios"]
    assert (two["width"], five["width"], five["auto"]) == (20, 80, True)
    assert two["counters"]["tx_fail"] == 100
    assert five["neighbors"][0]["signal_percent"] == 80
    assert ap["stations"] == [{"mac": STATION, "rssi_dbm": -35, "band": "5",
                               "ap_tx_mbps": 650, "ap_rx_mbps": 6}]


def test_neighbor_list_without_line_breaks():
    text = ("Ch  SSID    BSSID    Enc  Auth  Siganl(%)W-Mode\n"
            "1   my net          02:00:00:00:00:01 AES  WPA2PSKWPA3PSK  100      11bgnax "
            "4                   02:00:00:00:00:02 AES  WPA2-Personal   60       11b/g/n "
            "11  other           02:00:00:00:00:03 AES  WPA2-Personal   15       11b/g/n")
    found = wifi_mediatek.parse_survey(text)
    assert [(n["channel"], n["ssid"], n["signal_percent"]) for n in found] == [
        (1, "my net", 100), (4, "", 60), (11, "other", 15)]


def test_parse_without_interfaces_fails():
    with pytest.raises(wifi_mediatek.AccessPointError):
        wifi_mediatek.parse_full("@@IWCONFIG\n")


def test_duplicate_broadcast_and_unbridged():
    ap = {"name": "a", **wifi_mediatek.parse_full(OUTPUT)}
    titles = [f["title"] for f in wifi_findings.duplicate_findings([ap])]
    assert "a: duplicate 2.4 GHz broadcast" in titles
    assert "a: ra1 is not bridged" in titles


def _ap(name, channel, width, neighbors=()):
    return {"name": name, "radios": [{
        "band": "5", "channel": channel, "width": width, "bssid": name,
        "neighbors": list(neighbors)}]}


def test_overlap_severity_follows_proximity():
    near = [{"bssid": "b", "signal_percent": 90}]
    far = wifi_findings.channel_findings([_ap("a", 149, 80), _ap("b", 153, 40)])
    close = wifi_findings.channel_findings(
        [_ap("a", 149, 80, near), _ap("b", 153, 40)])
    weak = wifi_findings.channel_findings(
        [_ap("a", 149, 80, [{"bssid": "b", "signal_percent": 30}]),
         _ap("b", 153, 40)])
    assert [r[0]["severity"] for r in (far, weak, close)] == [
        "Info", "Warning", "Critical"]


@pytest.mark.parametrize("value,expected", [
    (49, None), (50, "Warning"), (69, "Warning"), (70, "Critical")])
def test_channel_busy_thresholds(value, expected):
    assert wifi_findings.level(value, 50, 70) == expected


@pytest.mark.parametrize("ok,failed,average_bad,severity,words", [
    (550, 160, True, "Warning", "failing now"),
    (118, 2, True, "Info", "fine now"),
    (17, 24, True, "Info", "not enough traffic"),
    (118, 2, False, None, "")])
def test_only_current_failures_warn(ok, failed, average_bad, severity, words):
    before = {"tx_ok": 0, "tx_fail": 0}
    radio = {"band": "2.4", "channel": 6, "width": 20,
             "counters": {"tx_ok": 800, "tx_fail": 200 if average_bad else 1},
             "tx_now": wifi_findings.measure(
                 before, {"tx_ok": ok, "tx_fail": failed}, 60)}
    found = wifi_findings.radio_findings([{"name": "a", "radios": [radio]}])
    assert [f["severity"] for f in found] == ([severity] if severity else [])
    assert not severity or words in found[0]["title"]


def _device(mac, loss, signal=-45):
    return {"mac": mac, "name": None, "loss_percent": loss,
            "signal_dbm": signal, "speed_mbps": 26}


@pytest.mark.parametrize("loss,titles", [
    (3.0, ["is losing data"]), (0.0, ["but no data lost"]),
    (None, ["failing now"])])
def test_failing_radio_is_judged_by_its_devices(loss, titles):
    ap = {"name": "a", "uptime_s": 7200.0, "stations": [
        {"mac": STATION, "band": "2.4"}], "radios": [{
            "band": "2.4", "tx_error_percent": 40.0,
            "tx_now": {"percent": 40.0, "failed": 40, "sent": 100,
                       "seconds": 60}}]}
    reply = {"received": 0 if loss is None else 45, "loss_percent": loss}
    wifi_devices.check([ap], {STATION: "192.0.2.9"}, {},
                       ping=lambda host: reply)
    found = wifi_findings.radio_findings([ap])
    assert [t in f["title"] for t, f in zip(titles, found)] == [True]
    assert "2.0 hours ago" in wifi_findings.restart_findings([ap])[0]["title"]


def test_losing_device_with_weak_signal_among_fine_ones():
    devices = [_device("a", 12.0, -62), _device("b", 0.0), _device("c", 0.0)]
    found = wifi_findings.losing_findings("x 2.4 GHz", devices)
    assert [f["severity"] for f in found] == ["Critical"]
    assert "2 other device(s)" in found[0]["detail"]
    assert "weaker" in found[0]["action"]


def test_device_switching_access_points():
    log = "[ 100.0] New Sta:02:00:00:00:00:01\n[ 900.0] Del Sta:02:00:00:00:00:01"
    first = wifi_mediatek.parse_events(log, 1000)
    assert [(e["joined"], e["age_s"]) for e in first] == [(True, 900), (False, 100)]

    def ap(name, *joins):
        return {"name": name, "events": [
            {"mac": STATION, "joined": True, "age_s": a} for a in joins]}

    assert wifi_findings.hop_findings([ap("a", 900, 100), ap("b", 500)], {})
    assert not wifi_findings.hop_findings([ap("a", 900), ap("b", 500)], {})


def test_overlap_advice_matches_the_channel_plan():
    near = [{"bssid": "02:00:00:00:01:09", "signal_percent": 100,
             "channel": 11, "ssid": "mine"}]
    aps = [
        {"name": "a", "radios": [{"band": "2.4", "channel": 11, "width": 20,
                                  "neighbors": near}]},
        {"name": "b", "mac": "02:00:00:00:01:06",
         "radios": [{"band": "2.4", "channel": 11, "width": 20}]}]
    plan = wifi_recommend.recommend(aps, {"mine"})
    found = wifi_findings.channel_findings(aps, plan)[0]
    assert found["severity"] == "Info" and "Leave it" in found["action"]
    assert "hear each other at 100%" in found["detail"]
    plan[0].update(change=True, suggested="1 @ 20")
    found = wifi_findings.channel_findings(aps, plan)[0]
    assert found["severity"] == "Warning" and "channel 1;" in found["action"]


def test_too_many_transmitters_in_one_spot():
    def heard(ssid, channel, percent, address):
        return {"ssid": ssid, "channel": channel, "signal_percent": percent,
                "bssid": address}

    near = [heard("home", 1, 100, "02:00:00:00:01:01"),
            heard("home-IoT", 1, 100, "06:00:00:00:01:01"),
            heard("home", 11, 90, "02:00:00:00:02:01"),
            heard("hub", 6, 95, "02:00:00:00:03:01"),
            heard("neighbor", 6, 99, "02:00:00:00:04:01"),
            heard("home", 6, 20, "02:00:00:00:05:01")]
    ap = {"name": "a", "radios": [
        {"band": "2.4", "channel": 6, "width": 20, "neighbors": near}]}
    found = wifi_crowding.crowding_findings(
        [ap], {"home", "home-IoT"}, {"hub"})
    assert "4 of yours, 3 channels" in found[0]["title"]
    assert not wifi_crowding.crowding_findings([ap], {"home"}, set())


def test_moves_during_a_radio_restart_are_ignored():
    def event(mac, age):
        return {"mac": mac, "joined": True, "age_s": age}

    others = [event(f"02:00:00:00:00:0{i}", 900) for i in (2, 3, 4)]
    aps = [{"name": "a", "events": [event(STATION, 900), *others]},
           {"name": "b", "events": [event(STATION, 880)]}]
    assert not wifi_findings.hop_findings(aps, {})


def test_load_ping_adds_up_streams(monkeypatch):
    def fake(host, count, interval, progress=None, size=None):
        lost = 0 if size is None else 3
        return {"sent": count, "received": count - lost}

    monkeypatch.setattr(wifi_spot, "ping", fake)
    assert wifi_devices.load_ping("192.0.2.9") == {
        "received": 294, "loss_percent": 2.0}


def test_restarted_counters_are_not_measured():
    assert wifi_findings.measure(
        {"tx_ok": 10, "tx_fail": 1}, {"tx_ok": 1, "tx_fail": 0}, 60) is None


def test_client_strong_signal_and_inform():
    client = {"rssi_dbm": -51, "cca_percent": 80, "tx_mbps": 866,
              "rx_mbps": 1, "config_method": "INFORM", "mac": STATION}
    found = {f["title"]: f["severity"] for f in
             wifi_findings.client_findings(client, [], under_load=True)}
    assert found["Strong signal, poor link"] == "Critical"
    assert found["Receive rate has collapsed"] == "Critical"
    assert found["Fixed IP address with router from DHCP (INFORM)"] == "Critical"


def test_radio_wide_failures_do_not_make_this_link_critical():
    client = {"rssi_dbm": -50, "ap_radio": {"tx_error_percent": 13.0},
              "mac": STATION}
    found = wifi_findings.client_findings(client, [])
    assert [f["severity"] for f in found if f["severity"] != "Info"] == [
        "Warning"]


def test_address_mismatch():
    reservations = {BSSID_A: ("192.0.2.5", "printer"),
                    BSSID_B: ("192.0.2.6", "tv")}
    arp = {"192.0.2.5": STATION, "192.0.2.6": STATION}
    found = wifi_findings.address_findings(
        reservations, arp, {}, {"192.0.2.5"})
    assert [f["severity"] for f in found] == ["Warning", "Info"]


def _fake_service(entries):
    """Answers like the service: entries are (mac, name, ip), first match wins."""
    def ask(mac, name):
        for e_mac, e_name, ip in entries:
            if (mac, name) == (e_mac, e_name):
                return 200, {"ip": ip}
            if mac == e_mac or name == e_name:
                return 409, {"existing_ip": ip}
        return 404, {}
    return ask


def test_live_reservations_override_a_stale_file():
    old, new, stranger = BSSID_A, BSSID_B, STATION
    service = _fake_service([(new, "laptop", "192.0.2.5"),
                             ("02:00:00:00:00:0C", "tv", "192.0.2.6")])
    live = {"192.0.2.5": new, "192.0.2.6": stranger,
            "192.0.2.7": "02:00:00:00:00:0D", "192.0.2.255": "FF:FF:FF:FF:FF:FF"}
    file_map = {old: ("192.0.2.5", "laptop"),
                "02:00:00:00:00:0C": ("192.0.2.6", "tv")}
    found = wifi_reservations.check(service, live, file_map, {"192.0.2.5"})
    assert [f["title"] for f in found] == [
        "Other addresses differing from live reservations: 1",
        "The reservations file is out of date"]
    assert "192.0.2.6 is reserved for tv" in found[0]["detail"]


def test_unreachable_service_falls_back_to_the_file(monkeypatch):
    def fail(mac, name):
        raise wifi_reservations.ServiceError("timed out")

    monkeypatch.setattr(wifi_reservations, "read_token", lambda: "x")
    monkeypatch.setattr(wifi_reservations, "client_for", lambda u, t: fail)
    found = wifi_collect.address_check(
        {"reservation_service": "http://192.0.2.8:8600",
         "reservations": "absent.csv"}, [], {}, {"192.0.2.5": STATION})
    assert found[-1]["title"] == "Reservation service not used"


VERIZON_PAGE = """
addCfg("wireless_channel24G", "xx==", "1")
addCfg("wireless_channel5G", "xx==", "0")
addROD("channel_width24G", 20)
addROD("channel_width5G", '80');
addROD("channel_width5G_H", '80');
addROD("curr_channel24G", 1)
addROD("curr_channel5G", '48')
addROD("curr_channel5G_H", '140')
"""


def test_verizon_channels():
    radios = wifi_verizon.parse_channels(VERIZON_PAGE)
    assert [(r["band"], r["channel"], r["width"], r["auto"]) for r in radios] == [
        ("2.4", 1, 20, False), ("5", 48, 80, True), ("5", 140, 80, False)]


@pytest.mark.parametrize("flags, up", [
    ({}, True),
    ({"Wireless_enable24G": 1, "wl_enable24G": 1}, True),
    ({"Wireless_enable24G": 0}, False),
    ({"Wireless_enable24G": 1, "wl_enable24G": 0, "iot_enable": 0}, False),
    ({"Wireless_enable24G": 1, "wl_enable24G": 0, "iot_enable": 1}, True),
    ({"Wireless_enable24G": 0, "iot_enable": 1}, False),
])
def test_verizon_switched_off_radio(flags, up):
    page = VERIZON_PAGE + "".join(
        f'addCfg("{name}", "xx==", "{value}")\n' for name, value in flags.items())
    radios = wifi_verizon.parse_channels(page)
    assert [r["up"] for r in radios] == [up, True, True]


def test_netgear_channels():
    page = (
        '<input type="hidden" name="initChannel" value="1">\n'
        '<input type="hidden" name="initChannel_an" value="0">\n'
        '<select name="opmode"><option value="g and b" >a</option>'
        '<option value="145Mbps" selected>b</option></select>')
    assert wifi_netgear.parse_channels(page) == [
        {"up": True, "band": "2.4", "channel": 1, "width": 20, "auto": False}]


def test_unreadable_router_uses_typed_channels(monkeypatch):
    def fail(host):
        raise wifi_verizon.RouterError("login refused")

    monkeypatch.setattr(wifi_verizon, "read_radios", fail)
    monkeypatch.setattr(wifi_channel_store, "load", dict)
    ap = wifi_collect.read_ap(
        {"name": "v", "type": "verizon", "host": "192.0.2.1",
         "radios": [{"band": "5", "channel": 36, "width": 80}]})
    assert ap["error"] == "login refused" and ap["radios"][0]["channel"] == 36


def _radio(name, channel, neighbors=(), losses=(5.0, 5.0)):
    return {"name": name, "radios": [{
        "band": "2.4", "channel": channel, "width": 20,
        "neighbors": list(neighbors),
        "devices": [{"loss_percent": x} for x in losses]}]}


def _heard_on(channel, percent, ssid="other", **extra):
    return {"channel": channel, "signal_percent": percent, "ssid": ssid,
            **extra}


def test_recommends_away_from_strong_neighbors():
    heard = [_heard_on(6, 100), _heard_on(4, 60), _heard_on(11, 90)]
    plan = wifi_recommend.recommend([_radio("a", 6, heard)], set())[0]
    assert (plan["suggested"], plan["change"]) == ("1 @ 20", True)
    assert "2 strong" in plan["reason"]


@pytest.mark.parametrize("losses,level", [
    ((0.0, 0.0), "could"), ((), "could"), ((5.0, 0.0, 0.0), "try")])
def test_less_crowded_channel_is_offered_by_measured_need(losses, level):
    heard = [_heard_on(6, 100), _heard_on(4, 60)]
    plan = wifi_recommend.recommend(
        [_radio("a", 6, heard, losses)], set())[0]
    assert (plan["level"], plan["change"]) == (level, level == "try")
    assert plan["suggested"] != "6 @ 20"


def test_keeps_channel_without_a_clear_gain():
    heard = [_heard_on(1, 40), _heard_on(6, 40), _heard_on(11, 40)]
    assert not wifi_recommend.recommend(
        [_radio("a", 6, heard)], set())[0]["change"]


def test_own_and_old_networks_are_not_counted():
    day = datetime.date(2026, 6, 30)
    own = [_heard_on(6, 100, "mine")]
    old = [{"channel": 6, "rssi_dbm": -30, "ssid": "x", "seen": "2026-05-01"}]
    first = wifi_recommend.recommend([_radio("a", 6, own)], {"mine"},
                                     today=day)[0]
    second = wifi_recommend.recommend([_radio("a", 6, old)], set(),
                                      today=day)[0]
    assert first["suggested"] == "-" and second["suggested"] == "-"
    assert "too old" in second["data"]


def test_no_suggestion_without_neighbor_data():
    plan = wifi_recommend.recommend([_radio("a", 6), _radio("b", 6)], set())
    assert [(p["suggested"], p["change"]) for p in plan] == [("-", False)] * 2


def test_moves_away_from_an_own_router_it_cannot_see():
    heard = [_heard_on(1, 30), _heard_on(6, 30), _heard_on(11, 30)]
    plan = {p["ap"]: p for p in wifi_recommend.recommend(
        [_radio("a", 6, heard), _radio("b", 6)], set())}
    assert plan["a"]["change"] and not plan["b"]["change"]


def test_verizon_neighbors():
    page = ('addROD("wlchannels", { "wlchannels": [ { "ssid": "n", '
            '"wlname": "wl0", "channel": 6, "primary_channel": 6, "bw": 20, '
            '"rssi": -40, "timestamp": "2026-06-30T01:00:00" } ] });')
    assert wifi_verizon.parse_neighbors(page) == [{
        "ssid": "n", "channel": 6, "width": 20, "rssi_dbm": -40,
        "seen": "2026-06-30"}]


def test_client_parsers():
    summary = ("IPv4 : <array> {\n ConfigMethod : INFORM\n Addresses : <array> {"
               "\n 0 : 192.0.2.9\n }\n Router : 192.0.2.1\n}\nIPv6 : <array> {")
    parsed = wifi_client.parse_ipconfig(summary)
    assert (parsed["config_method"], parsed["ip"]) == ("INFORM", "192.0.2.9")
    link = wifi_client.parse_iw_link(
        "Connected to 02:00:00:00:00:0a (on wlan0)\n freq: 5745\n signal: -50 dBm"
        "\n rx bitrate: 1.0 MBit/s\n tx bitrate: 866.7 MBit/s")
    assert (link["channel"], link["rx_mbps"]) == (149, 1.0)
    assert wifi_client.parse_wdutil("  CCA : 66 %\n RSSI : -51 dBm") == {
        "cca_percent": 66.0, "rssi_dbm": -51.0}
    assert wifi_client.parse_wdutil(
        "    BSSID                : <redacted>\n    CCA                  : 10 %\n"
        "    Tx Rate              : 864.0 Mbps") == {
            "cca_percent": 10.0, "tx_mbps": 864.0}
    assert wifi_client.is_private_mac("0E:00:00:00:00:00")
    assert wifi_client.normalize_mac("2:0:0:0:0:a") == BSSID_A


def _result(name, kind, received):
    return {"name": name, "kind": kind, "sent": 100, "received": received,
            "loss_percent": 100.0 - received}


@pytest.mark.parametrize("router,ap,wan,verdict", [
    (100, 100, 100, "No significant loss"),
    (90, 88, 90, "Loss on the local Wi-Fi hop"),
    (100, 80, 100, "Loss to one device: ap"),
    (100, 100, 80, "Loss upstream of the router")])
def test_loss_classification(router, ap, wan, verdict):
    results = [_result("router", "gateway", router), _result("ap", "ap", ap),
               _result("net", "wan", wan), _result("mute", "ap", 0)]
    assert wifi_spot.classify(results)["verdict"] == verdict


def _report():
    ap = {"name": "a", "host": "192.0.2.2", "type": "asus", "error": None,
          **wifi_mediatek.parse_full(OUTPUT)}
    return wifi_collect.build_report(
        {"reservations": "absent.csv"}, [ap], {"mac": STATION}, {})


def test_report_is_stable_json_and_ranked():
    report = json.loads(json.dumps(_report()))
    assert report["schema_version"] == 1
    order = [wifi_findings.ORDER[f["severity"]] for f in report["findings"]]
    assert order == sorted(order)


def test_config_errors(tmp_path):
    bad = tmp_path / "c.toml"
    bad.write_text('[[ap]]\ntype = "asus"\n')
    with pytest.raises(wifi_collect.ConfigError):
        wifi_collect.load_config(bad)


def test_every_column_is_explained():
    for columns in wifi_diag_app.TABLES.values():
        assert not set(columns) - set(wifi_diag_app.GLOSSARY)


def test_help_covers_every_tab_key_and_verdict():
    text = "".join(body for _, body in
                   wifi_diag_help.pages(wifi_diag_app.GLOSSARY))
    for binding in wifi_diag_app.WifiDiagApp.BINDINGS:
        assert f"| **{binding.key.replace('question_mark', '?')}** |" in text
    for tab in ("Findings", "Channel plan", "Radios", "This computer",
                "Spot test"):
        assert f"| **{tab}** |" in text
    assert "Loss upstream of the router" in text


def test_channel_form_saves_and_checks_overlap(monkeypatch, tmp_path):
    store = tmp_path / "channels.json"
    real_save = wifi_channel_store.save
    monkeypatch.setattr(wifi_channel_store, "save",
                        lambda key, radios: real_save(key, radios, store))
    monkeypatch.setattr(wifi_client, "arp_table", dict)
    asus = {"name": "a", "host": "192.0.2.2", "type": "asus", "error": None,
            **wifi_mediatek.parse_full(OUTPUT)}
    other = {"name": "b", "host": "192.0.2.3", "type": "manual", "error": None,
             "radios": [], "interfaces": [], "stations": []}
    config = {"reservations": "absent.csv"}
    report = wifi_collect.build_report(config, [asus, other], {}, {})
    monkeypatch.setattr(wifi_collect, "run", lambda *a, **k: report)

    async def go():
        app = wifi_diag_app.WifiDiagApp(config, None, 5, 0.2)
        async with app.run_test(size=(90, 24)) as pilot:
            await app.workers.wait_for_complete()
            await pilot.pause()
            await pilot.press("c")
            await pilot.pause()
            app.screen.query_one("#channel5", Select).value = 149
            app.screen.query_one("#width5", Select).value = 80
            await pilot.click("#save")
            await pilot.pause()
            titles = [f["title"] for f in app.report["findings"]]
            assert "5 GHz co-channel overlap: a and b" in titles
            assert "b: channels not entered" not in titles

    asyncio.run(go())
    assert wifi_channel_store.load(store)["192.0.2.3"][0]["channel"] == 149
    assert store.stat().st_mode & 0o777 == 0o600


def test_unknown_width_is_kept():
    assert wifi_collect.manual_radios(
        [{"band": "5", "channel": 36, "width": None}])[0]["width"] is None


def test_dashboard(monkeypatch):
    report = _report()
    monkeypatch.setattr(wifi_collect, "run", lambda *a, **k: dict(report))

    async def go():
        app = wifi_diag_app.WifiDiagApp({}, None, 5, 0.2)
        async with app.run_test(size=(120, 40)) as pilot:
            await app.workers.wait_for_complete()
            await pilot.pause()
            table = app.query_one("#findings", DataTable)
            assert table.row_count == len(report["findings"])
            await pilot.press("question_mark", "escape")

    asyncio.run(go())


@pytest.mark.parametrize("flag", ["--help", "--version"])
def test_cli_flags(flag):
    assert subprocess.run([sys.executable, SCRIPT, flag],
                          capture_output=True, check=False).returncode == 0


def test_dry_run_contacts_nothing(tmp_path):
    config = tmp_path / "c.toml"
    config.write_text('[[ap]]\nname="x"\ntype="asus"\nhost="192.0.2.2"\n')
    out = subprocess.run(
        [sys.executable, SCRIPT, "--dry-run", "--spot-test", "--config",
         str(config)], capture_output=True, text=True, check=True).stdout
    assert "Would read asus access point x" in out
