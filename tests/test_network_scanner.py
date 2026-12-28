#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_network_scanner.py

Unit and regression tests for network_scanner.py.
Validates text truncation, port color coding, IP sorting, CSV export,
metadata integrity, and command-line argument parsing.

Usage:
    pytest tests/test_network_scanner.py
    python3 tests/test_network_scanner.py [-v] [-h]
"""

import argparse
import csv
import json
import os
import shutil
import subprocess
import sys
import pytest
from rich.console import Console

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import network_scanner as ns


PLAY_CHIPTUNE = ns.play_chiptune


@pytest.fixture(autouse=True)
def silent(monkeypatch):
    """Tests make no sound."""
    monkeypatch.setattr(ns, "play_chiptune", lambda console: None)


def test_play_chiptune_runs_player_on_a_wav(monkeypatch):
    """The player gets a playable WAV file."""
    played = []

    def fake_run(command, **kwargs):
        with ns.wave.open(command[1]) as f:
            played.append(f.getnframes() / f.getframerate())
        return argparse.Namespace(returncode=0)

    monkeypatch.setattr(ns.shutil, "which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr(ns.subprocess, "run", fake_run)
    PLAY_CHIPTUNE(Console(quiet=True))
    assert played and 0.5 < played[0] < 2


def test_truncate_text_none():
    """Verify that None returns 'N/A'."""
    assert ns.truncate_text(None, 30) == "N/A"


def test_truncate_text_short():
    """Verify that short text remains unmodified."""
    assert ns.truncate_text("short text", 30) == "short text"


def test_truncate_text_exact():
    """Verify that text at exact max_width is not truncated."""
    text = "a" * 30
    assert ns.truncate_text(text, 30) == text


def test_truncate_text_long():
    """Verify that text exceeding max_width is truncated with ellipsis."""
    text = "a" * 35
    truncated = ns.truncate_text(text, 30)
    assert len(truncated) == 30
    assert truncated.endswith("...")
    assert truncated == ("a" * 27) + "..."


def test_truncate_text_newlines():
    """Verify that newlines are converted to spaces."""
    text = "line1\nline2"
    assert ns.truncate_text(text, 30) == "line1 line2"


def test_get_port_color_open():
    """Verify open port returns green."""
    assert ns.get_port_color("open") == "green"
    assert ns.get_port_color("Open") == "green"


def test_get_port_color_closed_and_filtered():
    """Verify closed and filtered ports return red."""
    assert ns.get_port_color("closed") == "red"
    assert ns.get_port_color("filtered") == "red"
    assert ns.get_port_color("Closed") == "red"


def test_get_port_color_unknown():
    """Verify other statuses default to white."""
    assert ns.get_port_color("unknown") == "white"
    assert ns.get_port_color("N/A") == "white"


def test_sort_by_ip():
    """Verify that results are sorted numerically by IPv4 address."""
    records = [
        {"IP": "192.168.1.100"},
        {"IP": "192.168.1.2"},
        {"IP": "192.168.1.20"},
        {"IP": "192.168.1.1"},
    ]
    sorted_records = ns.sort_by_ip(records)
    expected_order = [
        "192.168.1.1",
        "192.168.1.2",
        "192.168.1.20",
        "192.168.1.100",
    ]
    assert [r["IP"] for r in sorted_records] == expected_order


def test_export_to_csv(tmp_path):
    """Verify that export_to_csv writes valid CSV output."""
    output_file = tmp_path / "test_inventory.csv"
    console = Console(quiet=True)
    records = [
        {
            "Hostname": "router.lan",
            "OS": "Linux",
            "IP": "192.168.1.1",
            "MAC": "00:11:22:33:44:55",
            "Vendor": "RouterCorp",
            "SSH_22": "open",
            "HTTP_80": "open",
        }
    ]
    ns.export_to_csv(records, str(output_file), console)
    assert output_file.exists()

    with open(output_file, mode="r", newline="", encoding="utf-8") as f:
        reader = list(csv.DictReader(f))
    assert len(reader) == 1
    assert reader[0]["Hostname"] == "router.lan"
    assert reader[0]["IP"] == "192.168.1.1"


def test_export_to_csv_empty(tmp_path):
    """Verify that export_to_csv handles empty results without error."""
    output_file = tmp_path / "empty.csv"
    console = Console(quiet=True)
    ns.export_to_csv([], str(output_file), console)
    assert not output_file.exists()


def test_metadata_no_stale_name():
    """Verify that network_scanner.py docstrings and help do not reference network_inventory.py."""
    assert "network_inventory.py" not in ns.__doc__


def test_find_arrivals_reports_each_device_once_per_run():
    """A device seen earlier in the run is never reported again."""
    device = {"ip": "192.168.0.5", "mac": "aa:bb:cc:dd:ee:ff"}
    known = set()
    assert ns.find_arrivals([device], known) == [{"ip": "192.168.0.5", "mac": "AA:BB:CC:DD:EE:FF"}]
    assert ns.find_arrivals([], known) == []
    assert ns.find_arrivals([device], known) == []


def test_watch_baseline_covers_later_scans(tmp_path, monkeypatch):
    """A device first answering late in the preliminary scan is not reported."""
    router = {"ip": "192.168.0.1", "mac": "00:00:00:00:00:01"}
    slow = {"ip": "192.168.0.7", "mac": "00:00:00:00:00:07"}
    fresh = {"ip": "192.168.0.9", "mac": "00:00:00:00:00:09"}
    scans = iter([[router], [router, slow], [router, slow, fresh]])
    clock = iter([0, 30, 70, 80])

    def fake_scan(*args, **kwargs):
        try:
            return next(scans)
        except StopIteration:
            raise KeyboardInterrupt

    monkeypatch.setattr(ns, "get_mac_ip_table", fake_scan)
    monkeypatch.setattr(ns, "resolve_name", lambda ip: "")
    monkeypatch.setattr(ns.time, "sleep", lambda s: None)
    monkeypatch.setattr(ns.time, "monotonic", lambda: next(clock))
    console = Console(record=True, width=120)

    ns.watch("192.168.0.0/24", 0, tmp_path / "s.json", True, console, baseline=60)
    text = console.export_text()
    assert slow["mac"] not in text
    assert fresh["mac"] in text


def test_watch_marks_new_and_seen_before(tmp_path, monkeypatch):
    """Baseline devices are silent; arrivals are labelled and saved."""
    router = {"ip": "192.168.0.1", "mac": "00:00:00:00:00:01"}
    known = {"ip": "192.168.0.5", "mac": "00:00:00:00:00:05"}
    fresh = {"ip": "192.168.0.9", "mac": "00:00:00:00:00:09"}
    state = tmp_path / "data" / "seen.json"
    ns.save_seen(state, {known["mac"]: {"name": "oldpi"}})
    scans = iter([[router], [router, known, fresh]])

    def fake_scan(*args, **kwargs):
        try:
            return next(scans)
        except StopIteration:
            raise KeyboardInterrupt

    monkeypatch.setattr(ns, "get_mac_ip_table", fake_scan)
    monkeypatch.setattr(ns, "resolve_name", lambda ip: "")
    monkeypatch.setattr(ns.time, "sleep", lambda s: None)
    console = Console(record=True, width=120)

    assert ns.watch("192.168.0.0/24", 0, state, False, console, baseline=0) == 0
    lines = console.export_text().splitlines()
    assert any("seen before" in l and "oldpi" in l for l in lines)
    assert any("NEW" in l and fresh["ip"] in l for l in lines)
    assert not any(router["mac"] in l for l in lines)
    assert set(ns.load_seen(state)) == {router["mac"], known["mac"], fresh["mac"]}


def test_watch_dry_run_writes_nothing(tmp_path, monkeypatch):
    """--dry-run leaves no state file."""
    scans = iter([[{"ip": "192.168.0.1", "mac": "00:00:00:00:00:01"}]])

    def fake_scan(*args, **kwargs):
        try:
            return next(scans)
        except StopIteration:
            raise KeyboardInterrupt

    monkeypatch.setattr(ns, "get_mac_ip_table", fake_scan)
    monkeypatch.setattr(ns, "resolve_name", lambda ip: "")
    monkeypatch.setattr(ns.time, "sleep", lambda s: None)
    state = tmp_path / "seen.json"
    ns.watch("192.168.0.0/24", 0, state, True, Console(quiet=True), baseline=0)
    assert not state.exists()


def test_watch_reuses_saved_baseline(tmp_path, monkeypatch):
    """A second run skips the preliminary scan; only other devices are reported."""
    router = {"ip": "192.168.0.1", "mac": "00:00:00:00:00:01"}
    fresh = {"ip": "192.168.0.9", "mac": "00:00:00:00:00:09"}
    cache = tmp_path / "cache" / "baseline.json"
    monkeypatch.setattr(ns, "resolve_name", lambda ip: "")
    monkeypatch.setattr(ns.time, "sleep", lambda s: None)

    def run(devices, cidr="192.168.0.0/24"):
        scans = iter([devices])

        def fake_scan(*args, **kwargs):
            try:
                return next(scans)
            except StopIteration:
                raise KeyboardInterrupt

        monkeypatch.setattr(ns, "get_mac_ip_table", fake_scan)
        console = Console(record=True, width=200)
        ns.watch(cidr, 0, tmp_path / "seen.json", False, console,
                 baseline=0, baseline_file=cache)
        return console.export_text()

    assert "Preliminary scan of" in run([router])
    second = run([router, fresh])
    assert f"rm {cache}" in second
    assert fresh["mac"] in second and router["mac"] not in second
    assert fresh["mac"] in run([router, fresh])
    assert "Preliminary scan of" in run([router], cidr="10.0.0.0/24")


def test_arp_scan_is_paced_and_skips_own_address(monkeypatch):
    """Requests are spaced out, not promiscuous, and never ask for our own IP."""
    sent = {}

    def fake_srp(packet, **kwargs):
        sent.update(kwargs, targets=list(packet[ns.ARP].pdst))
        return [], []

    monkeypatch.setattr(ns, "srp", fake_srp)
    monkeypatch.setattr(ns, "get_if_addr", lambda iface: "192.168.0.175")
    ns.get_mac_ip_table("192.168.0.0/24", Console(quiet=True))
    assert len(sent["targets"]) == 253
    assert "192.168.0.175" not in sent["targets"]
    assert sent["inter"] == ns.ARP_SEND_GAP
    assert sent["promisc"] is False


def test_script_dependencies_are_in_requirements():
    """Every package the script declares is also in requirements.txt."""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(root, "network_scanner.py"), encoding="utf-8") as f:
        line = next(l for l in f if l.startswith("# dependencies = "))
    with open(os.path.join(root, "requirements.txt"), encoding="utf-8") as f:
        required = set(f.read().split())
    assert set(json.loads(line.split("=", 1)[1])) <= required


@pytest.mark.skipif(shutil.which("uv") is None, reason="uv is not installed")
def test_version_runs_by_its_own_command(tmp_path):
    """The script starts from another directory with no activated environment."""
    script = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "network_scanner.py")
    env = {k: v for k, v in os.environ.items() if k != "VIRTUAL_ENV"}
    result = subprocess.run(
        [script, "--version"], cwd=tmp_path, env=env, capture_output=True, text=True
    )
    assert result.returncode == 0
    assert ns.__version__ in result.stdout


def main():
    """Run pytest suite with optional verbosity flag."""
    parser = argparse.ArgumentParser(
        description="Run test suite for network_scanner.py."
    )
    parser.add_argument(
        "-v", "--verbose",
        action="store_true",
        help="Run tests in verbose mode."
    )
    args = parser.parse_args()

    pytest_args = [__file__]
    if args.verbose:
        pytest_args.append("-v")

    sys.exit(pytest.main(pytest_args))


if __name__ == "__main__":
    main()
