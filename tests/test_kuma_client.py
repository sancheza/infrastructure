"""tests.test_kuma_client

Unit tests for headless Uptime Kuma client and CLI script.
Compliance: dev ADR 0004, ADR 0005, ADR 0022.
"""

from unittest.mock import MagicMock, patch
import pytest

from core.kuma_client import KumaClient, KumaClientError, Monitor
from scripts.kuma_status import parse_args, main


def test_monitor_status_labels():
    """Verify human-readable status label resolution."""
    m_up = Monitor(id=1, name="web", type="http", active=True, status=1, target="http://example", interval=60)
    assert m_up.status_label == "UP"

    m_down = Monitor(id=2, name="db", type="port", active=True, status=0, target="1.2.3.4", interval=60)
    assert m_down.status_label == "DOWN"

    m_paused = Monitor(id=3, name="old", type="ping", active=False, status=1, target="1.2.3.5", interval=60)
    assert m_paused.status_label == "PAUSED"

    m_maint = Monitor(id=4, name="patching", type="http", active=True, status=3, target="http://test", interval=60)
    assert m_maint.status_label == "MAINTENANCE"


def test_kuma_client_check_health_mock():
    """Test socket.io handshake check."""
    client = KumaClient(base_url="http://fake-kuma:3001")
    fake_body = '0{"sid":"fake_sid_123","pingInterval":25000}'
    with patch.object(client, "_http_get", return_value=(200, fake_body)):
        health = client.check_health()
        assert health["sid"] == "fake_sid_123"
        assert client.sid == "fake_sid_123"


def test_kuma_client_check_health_error():
    """Test handshake error handling."""
    client = KumaClient(base_url="http://fake-kuma:3001")
    with patch.object(client, "_http_get", return_value=(500, "Internal Server Error")):
        with pytest.raises(KumaClientError, match="Failed to handshake"):
            client.check_health()


def test_parse_args_defaults():
    """Test CLI argument parser defaults."""
    args = parse_args(["check"])
    assert args.command == "check"
    assert args.url == "http://192.168.0.23:3001"
    assert not args.dry_run
    assert not args.json


def test_parse_args_options():
    """Test CLI argument parser options."""
    args = parse_args(["--dry-run", "--json", "monitors"])
    assert args.command == "monitors"
    assert args.dry_run is True
    assert args.json is True


def test_cli_dry_run_success():
    """Test CLI main in dry-run mode."""
    with patch("core.kuma_client.KumaClient.check_health", return_value={"sid": "test_sid"}):
        exit_code = main(["--dry-run", "check"])
        assert exit_code == 0
