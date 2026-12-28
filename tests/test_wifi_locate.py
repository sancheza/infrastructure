"""Tests for core.wifi_verizon topology, core.wifi_netgear clients,
core.wifi_locate, and scripts/wifi_locate.py.

All names, MACs, and IP addresses are synthetic.
"""

import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from core import wifi_locate
from core import wifi_netgear
from core import wifi_verizon

SCRIPT = str(Path(__file__).resolve().parent.parent / "scripts" / "wifi_locate.py")

SAMPLE_OWL_JS = """
addROD("dump_toplogy_map_info", {
  "nodes": [
    {
      "device_mac": "02:00:00:00:01:01",
      "device_name": "CR1000A",
      "device_ip": "192.0.2.1",
      "bssid_2g": "02:00:00:00:01:10",
      "essid_2g": "ExampleNet",
      "bssid_5g": "02:00:00:00:01:11",
      "essid_5g": "ExampleNet",
      "bssid_6g": "02:00:00:00:01:12",
      "essid_6g": "ExampleNet",
      "connected_role": "configured_master",
      "connected_rootap": "1",
      "model_name": "CR1000A"
    },
    {
      "device_mac": "02:00:00:00:01:04",
      "device_name": "E3200-EXT",
      "device_ip": "192.0.2.4",
      "bssid_5g": "02:00:00:00:01:41",
      "essid_5g": "ExampleNet",
      "bssid_5g_h": "02:00:00:00:01:42",
      "essid_5g_h": "ExampleNet",
      "connected_role": "configured_slave",
      "connected_rootap": "0",
      "model_name": "E3200"
    }
  ]
});
addROD("dump_toplogy_station_info", {
  "stations": [
    {
      "station_mac": "02:00:00:00:02:10",
      "station_ip": "192.0.2.50",
      "parent_id": "02:00:00:00:01:04",
      "parent_mac": "02:00:00:00:01:04",
      "connect_bssid": "02:00:00:00:01:41",
      "connect_type": "5G",
      "link_rate": "1200Mbps",
      "tx_link_rate": "1200Mbps",
      "snr": "55",
      "channel": "48",
      "signal_strength": "-22",
      "online": "1"
    },
    {
      "station_mac": "02:00:00:00:02:11",
      "station_ip": "192.0.2.51",
      "parent_id": "02:00:00:00:01:01",
      "parent_mac": "02:00:00:00:01:01",
      "connect_bssid": "02:00:00:00:01:12",
      "connect_type": "6G",
      "link_rate": "1729Mbps",
      "tx_link_rate": "1729Mbps",
      "snr": "30",
      "channel": "37",
      "signal_strength": "-62",
      "online": "1"
    },
    {
      "station_mac": "02:00:00:00:02:12",
      "station_ip": "192.0.2.52",
      "parent_id": "02:00:00:00:01:01",
      "connect_bssid": "00:00:00:00:00:00",
      "connect_type": "Ether",
      "link_rate": "1000Mbps",
      "tx_link_rate": "1000Mbps",
      "snr": "0",
      "channel": "0",
      "signal_strength": "0",
      "online": "1"
    },
    {
      "station_mac": "02:00:00:00:02:13",
      "station_ip": "192.0.2.53",
      "parent_id": "02:00:00:00:01:04",
      "connect_bssid": "02:00:00:00:01:41",
      "connect_type": "5G",
      "link_rate": "866Mbps",
      "tx_link_rate": "866Mbps",
      "snr": "40",
      "channel": "48",
      "signal_strength": "-45",
      "online": "0"
    }
  ]
});
"""


def test_script_cli_help_and_version_outside_repo(tmp_path):
    """ADR 0040: --version and --help run directly from outside the repo."""
    ver = subprocess.run([SCRIPT, "--version"], cwd=tmp_path,
                         capture_output=True, text=True, check=False)
    assert ver.returncode == 0
    assert "wifi_locate.py" in ver.stdout

    hlp = subprocess.run([SCRIPT, "--help"], cwd=tmp_path,
                         capture_output=True, text=True, check=False)
    assert hlp.returncode == 0
    assert "--no-ssh" in hlp.stdout


def test_verizon_parse_topology_stations():
    stations = wifi_verizon.parse_topology_stations(SAMPLE_OWL_JS)
    assert len(stations) == 2

    ext_sta = stations[0]
    assert ext_sta["mac"] == "02:00:00:00:02:10"
    assert ext_sta["ap_ip"] == "192.0.2.4"
    assert ext_sta["ap_model"] == "E3200"
    assert ext_sta["ssid"] == "ExampleNet"
    assert ext_sta["band"] == "5"
    assert ext_sta["channel"] == 48
    assert ext_sta["rssi_dbm"] == -22
    assert ext_sta["snr_db"] == 55
    assert ext_sta["tx_mbps"] == 1200

    router_sta = stations[1]
    assert router_sta["ap_ip"] == "192.0.2.1"
    assert router_sta["band"] == "6"
    assert router_sta["channel"] == 37
    assert router_sta["rssi_dbm"] == -62


def test_netgear_parse_clients_and_ssids():
    wlg = '<input name="ssid" value="GarageNet"><input name="ssid_an" value="GarageNet5">'
    ssids = wifi_netgear.parse_ssids(wlg)
    assert ssids == ["GarageNet", "GarageNet5"]

    dev = (
        "<b>Wireless Devices</b>"
        '<tr><td><span class="ttext">192.0.2.60</span></td>'
        '<td><span class="ttext">sensor-1</span></td>'
        '<td><span class="ttext">02:00:00:00:03:01</span></td></tr>'
    )
    clients = wifi_netgear.parse_clients(dev, ssids)
    assert clients == [{
        "mac": "02:00:00:00:03:01",
        "ip": "192.0.2.60",
        "hostname": "sensor-1",
        "ssid": "GarageNet / GarageNet5",
        "band": "2.4/5",
        "rssi_dbm": None,
        "tx_mbps": None,
        "rx_mbps": None,
    }]


def test_signal_quality_thresholds():
    assert wifi_locate.signal_quality(-40) == "Excellent"
    assert wifi_locate.signal_quality(-55) == "Good"
    assert wifi_locate.signal_quality(-65) == "Fair"
    assert wifi_locate.signal_quality(-72) == "Poor"
    assert wifi_locate.signal_quality(-82) == "Bad"
    assert wifi_locate.signal_quality(None) == "N/A"


def test_query_aps_deduplicates_verizon_master_and_extender(monkeypatch):
    topo = {
        "nodes": wifi_verizon.parse_topology_nodes(SAMPLE_OWL_JS),
        "stations": wifi_verizon.parse_topology_stations(SAMPLE_OWL_JS),
    }
    verizon_calls = []

    def fake_read_topology(host):
        verizon_calls.append(host)
        return topo

    monkeypatch.setattr(wifi_verizon, "read_topology", fake_read_topology)
    monkeypatch.setattr(
        "core.wifi_mediatek.read_full",
        lambda host, **kw: {
            "radios": [{"band": "2.4", "ssid": "ExampleIoT", "channel": 6,
                        "bssid": "02:00:00:00:01:20"}],
            "stations": [{"mac": "02:00:00:00:02:20", "rssi_dbm": -48,
                          "band": "2.4", "ap_tx_mbps": 72, "ap_rx_mbps": 72}],
        },
    )
    monkeypatch.setattr(wifi_netgear, "read_clients", lambda host: [])

    specs = [
        {"name": "E3200 extender", "type": "verizon", "host": "192.0.2.4"},
        {"name": "Verizon router", "type": "verizon", "host": "192.0.2.1"},
        {"name": "ASUS Den", "type": "asus", "host": "192.0.2.2"},
        {"name": "Netgear Garage", "type": "netgear", "host": "192.0.2.11"},
    ]
    stations, errors = wifi_locate.query_aps(specs)
    assert errors == []
    assert verizon_calls == ["192.0.2.1"]
    assert len(stations) == 3
    by_mac = {s["mac"]: s for s in stations}
    assert by_mac["02:00:00:00:02:10"]["ap_name"] == "E3200 extender"
    assert by_mac["02:00:00:00:02:11"]["ap_name"] == "Verizon router"
    assert by_mac["02:00:00:00:02:20"]["ap_name"] == "ASUS Den"
    assert by_mac["02:00:00:00:02:20"]["ssid"] == "ExampleIoT"


def test_find_matches_and_offline_lookup(tmp_path):
    res_file = tmp_path / "reservations.csv"
    res_file.write_text(
        "02:00:00:00:02:10,192.0.2.50,test-laptop\n"
        "02:00:00:00:02:99,192.0.2.99,test-offline\n",
        encoding="utf-8",
    )
    stations = [{
        "mac": "02:00:00:00:02:10",
        "ip": None,
        "ap_name": "E3200 extender",
        "ap_ip": "192.0.2.4",
        "ssid": "ExampleNet",
        "band": "5",
        "channel": 48,
        "rssi_dbm": -22,
        "tx_mbps": 1200,
    }]
    enriched, reservations = wifi_locate.enrich_stations(
        stations, reservations_path=res_file, arp_by_ip={})
    assert enriched[0]["device_name"] == "test-laptop"
    assert enriched[0]["ip"] == "192.0.2.50"

    matches, offline = wifi_locate.find_matches(enriched, "laptop", reservations)
    assert len(matches) == 1 and offline == []

    matches, offline = wifi_locate.find_matches(enriched, "02-00-00-00-02-10", reservations)
    assert len(matches) == 1

    matches, offline = wifi_locate.find_matches(enriched, "test-offline", reservations)
    assert matches == []
    assert offline == [{"mac": "02:00:00:00:02:99", "ip": "192.0.2.99",
                        "device_name": "test-offline"}]


def test_cli_json_and_no_ssh(monkeypatch, tmp_path, capsys):
    import scripts.wifi_locate as cli

    res_file = tmp_path / "reservations.csv"
    res_file.write_text("02:00:00:00:02:10,192.0.2.50,test-laptop\n",
                        encoding="utf-8")
    cfg_file = tmp_path / "wifi_diag.toml"
    cfg_file.write_text(
        '[[ap]]\nname = "ASUS Den"\ntype = "asus"\nhost = "192.0.2.2"\n'
        '[[ap]]\nname = "E3200 extender"\ntype = "verizon"\nhost = "192.0.2.4"\n',
        encoding="utf-8",
    )

    queried_types = []

    def fake_query_aps(specs):
        queried_types.extend(s["type"] for s in specs)
        return [{
            "mac": "02:00:00:00:02:10",
            "ip": "192.0.2.50",
            "ap_name": "E3200 extender",
            "ap_ip": "192.0.2.4",
            "ap_type": "verizon",
            "bssid": "02:00:00:00:01:41",
            "ssid": "ExampleNet",
            "band": "5",
            "channel": 48,
            "rssi_dbm": -22,
            "snr_db": 55,
            "tx_mbps": 1200,
            "rx_mbps": 1200,
        }], []

    monkeypatch.setattr(wifi_locate, "query_aps", fake_query_aps)
    monkeypatch.setattr("core.wifi_client.arp_table", dict)

    rc = cli.main([
        "test-laptop",
        "--config", str(cfg_file),
        "--reservations", str(res_file),
        "--no-ssh",
        "--json",
    ])
    assert rc == 0
    assert queried_types == ["verizon"]
    payload = json.loads(capsys.readouterr().out)
    assert payload["matches"][0]["ap_name"] == "E3200 extender"
    assert payload["matches"][0]["rssi_dbm"] == -22


def test_cli_uses_reservation_list_when_flag_omitted(monkeypatch, tmp_path, capsys):
    import scripts.wifi_locate as cli
    from core import reservation_list

    saved_file = tmp_path / "live_reservations.csv"
    saved_file.write_text("02:00:00:00:02:10,192.0.2.50,test-laptop\n",
                          encoding="utf-8")
    cfg_file = tmp_path / "wifi_diag.toml"
    cfg_file.write_text(
        '[[ap]]\nname = "E3200 extender"\ntype = "verizon"\nhost = "192.0.2.4"\n',
        encoding="utf-8",
    )

    monkeypatch.setattr(reservation_list, "current_file",
                        lambda url, fallback=None: (saved_file, "live reservation list"))
    monkeypatch.setattr(
        wifi_locate, "query_aps",
        lambda specs: ([{
            "mac": "02:00:00:00:02:10",
            "ip": None,
            "ap_name": "E3200 extender",
            "ap_ip": "192.0.2.4",
            "ap_type": "verizon",
            "bssid": "02:00:00:00:01:41",
            "ssid": "ExampleNet",
            "band": "5",
            "channel": 48,
            "rssi_dbm": -22,
            "snr_db": 55,
            "tx_mbps": 1200,
            "rx_mbps": 1200,
        }], []),
    )
    monkeypatch.setattr("core.wifi_client.arp_table", dict)

    rc = cli.main([
        "test-laptop",
        "--config", str(cfg_file),
        "--json",
    ])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["matches"][0]["device_name"] == "test-laptop"
    assert payload["matches"][0]["ip"] == "192.0.2.50"
