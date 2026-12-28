#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_tasmota_update.py

Unit and regression tests for tasmota_update.py.
Validates Tasmota device interrogation, ADR 0020 terminal logging,
subnet detection, command execution, dry-run simulation, and CLI argument parsing.

Usage:
    pytest tests/test_tasmota_update.py
    python3 tests/test_tasmota_update.py [-v] [-h]
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from unittest.mock import MagicMock, patch
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import tasmota_update as tu


def test_tasmota_device_labels():
    """Verify emulation and power-on state human-readable labels."""
    dev = tu.TasmotaDevice(
        ip="192.168.0.81",
        device_name="Test Device",
        emulation=0,
        power_on_state=3,
    )
    assert dev.emulation_label == "0 (None)"
    assert dev.power_on_state_label == "3 (Restore Last)"

    dev.emulation = 1
    assert dev.emulation_label == "1 (Belkin WeMo)"

    dev.emulation = 2
    assert dev.emulation_label == "2 (Hue Bridge)"

    dev.power_on_state = 0
    assert dev.power_on_state_label == "0 (Keep Off)"

    dev.power_on_state = 1
    assert dev.power_on_state_label == "1 (Turn On)"

    dev.power_on_state = 2
    assert dev.power_on_state_label == "2 (Toggle)"


def test_adr0020_formatter():
    """Verify log formatter adheres to ADR 0020 column alignment and color specs."""
    formatter = tu.ADR0020Formatter()

    record_info = logging.LogRecord("test", logging.INFO, "test.py", 10, "Service started", (), None)
    formatted_info = formatter.format(record_info)
    assert "\033[32m" in formatted_info  # Green
    assert "INFO:" in formatted_info
    assert "Service started" in formatted_info

    record_warn = logging.LogRecord("test", logging.WARNING, "test.py", 10, "Transient retry", (), None)
    formatted_warn = formatter.format(record_warn)
    assert "\033[38;5;214m" in formatted_warn  # ANSI 256-color amber
    assert "WARNING:" in formatted_warn

    record_err = logging.LogRecord("test", logging.ERROR, "test.py", 10, "Connection refused", (), None)
    formatted_err = formatter.format(record_err)
    assert "\033[31m" in formatted_err  # Red
    assert "ERROR:" in formatted_err


def test_detect_local_subnet():
    """Verify local subnet detection returns a valid IPv4 /24 CIDR."""
    cidr = tu.detect_local_subnet()
    assert cidr.endswith("/24")
    parts = cidr.replace("/24", "").split(".")
    assert len(parts) == 4
    assert parts[3] == "0"


@patch("urllib.request.urlopen")
def test_interrogate_device_success(mock_urlopen):
    """Verify successful device interrogation and metadata extraction."""
    status_0_payload = json.dumps({
        "Status": {
            "DeviceName": "Living Room Plug",
            "FriendlyName": ["Living Room Plug 1"],
            "PowerOnState": 3,
            "LedState": 1,
        },
        "StatusNET": {
            "Hostname": "tasmota-plug",
            "Mac": "AA:BB:CC:DD:EE:FF",
        },
        "StatusFWR": {
            "Version": "14.2.0(tasmota)",
        },
        "StatusLOG": {
            "TelePeriod": 60,
        },
        "StatusPRM": {
            "Sleep": 50,
        },
        "StatusSTS": {
            "Wifi": {"SSId": "HomeNetwork", "RSSI": 90},
        },
    }).encode("utf-8")

    emul_payload = json.dumps({"Emulation": 0}).encode("utf-8")

    # Mock responses for Status 0 and Emulation
    mock_resp_status = MagicMock()
    mock_resp_status.read.return_value = status_0_payload
    mock_resp_status.status = 200
    mock_resp_status.__enter__.return_value = mock_resp_status

    mock_resp_emul = MagicMock()
    mock_resp_emul.read.return_value = emul_payload
    mock_resp_emul.status = 200
    mock_resp_emul.__enter__.return_value = mock_resp_emul

    mock_urlopen.side_effect = [mock_resp_status, mock_resp_emul]

    dev = tu.interrogate_device("192.168.0.50")
    assert dev is not None
    assert dev.ip == "192.168.0.50"
    assert dev.device_name == "Living Room Plug"
    assert dev.hostname == "tasmota-plug"
    assert dev.mac == "AA:BB:CC:DD:EE:FF"
    assert dev.emulation == 0
    assert dev.tele_period == 60
    assert dev.sleep == 50
    assert dev.wifi_rssi == 90
    assert not dev.auth_required


@patch("urllib.request.urlopen")
def test_interrogate_device_locked_auth(mock_urlopen):
    """Verify detection of locked Tasmota devices requiring credentials."""
    mock_error = tu.urllib.error.HTTPError(
        url="http://192.168.0.60/cm?cmnd=Status+0",
        code=401,
        msg="Unauthorized",
        hdrs={},
        fp=None,
    )
    mock_urlopen.side_effect = mock_error

    dev = tu.interrogate_device("192.168.0.60")
    assert dev is not None
    assert dev.auth_required is True
    assert "Locked" in dev.device_name


@patch("urllib.request.urlopen")
def test_interrogate_device_non_tasmota(mock_urlopen):
    """Verify non-Tasmota HTTP servers return None."""
    mock_resp = MagicMock()
    mock_resp.read.return_value = b"<html>Welcome to Apache</html>"
    mock_resp.status = 200
    mock_urlopen.return_value = mock_resp

    dev = tu.interrogate_device("192.168.0.1")
    assert dev is None


def test_send_tasmota_command_dry_run():
    """Verify dry-run execution intercepts commands without network transmission."""
    success, msg = tu.send_tasmota_command("192.168.0.81", "Emulation 0", dry_run=True)
    assert success is True
    assert "[DRY-RUN]" in msg
    assert "Emulation 0" in msg


@patch("tasmota_update.make_http_request")
def test_send_tasmota_command_live_success(mock_http):
    """Verify live command execution parses successful responses."""
    mock_http.return_value = (200, '{"Emulation": 0}')
    success, msg = tu.send_tasmota_command("192.168.0.81", "Emulation 0", dry_run=False)
    assert success is True
    assert '{"Emulation": 0}' in msg


def test_batch_execute_commands():
    """Verify batch execution runs across devices in parallel."""
    dev1 = tu.TasmotaDevice(ip="192.168.0.81", device_name="Device 1")
    dev2 = tu.TasmotaDevice(ip="192.168.0.82", device_name="Device 2")

    results = tu.batch_execute_commands([dev1, dev2], "Emulation 0", dry_run=True)
    assert len(results) == 2
    assert results[0][0].ip == "192.168.0.81"
    assert results[0][1] is True
    assert results[1][0].ip == "192.168.0.82"
    assert results[1][1] is True


def test_cli_parsing():
    """Verify argparse option configuration complies with ADR 0005."""
    with patch("sys.argv", ["tasmota_update.py", "--subnet", "192.168.1.0/24", "--dry-run", "--emulation", "0"]):
        args = tu.parse_arguments()
        assert args.subnet == "192.168.1.0/24"
        assert args.dry_run is True
        assert args.emulation == 0
