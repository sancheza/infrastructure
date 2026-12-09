"""tests.test_pve_ops

Unit tests for Proxmox VE least-privilege client and CLI tool.
Compliance: dev ADR 0004, ADR 0005, ADR 0022.
"""

from unittest.mock import MagicMock, patch
import pytest

from core.pve_client import GuestStatus, PveClient, PveClientError, PveForbiddenError
from scripts.pve_ops import parse_args, main


@pytest.fixture
def mock_pve_client():
    """Create a PveClient instance with test token."""
    return PveClient(base_url="https://fake-pve:8006", token="ai-ops@pve!ops=secret", insecure=True)


def test_forbidden_actions_rejected(mock_pve_client):
    """Ensure destructive actions (delete, destroy, purge) are strictly rejected."""
    for bad_action in ["delete", "destroy", "purge", "allocate"]:
        with pytest.raises(PveForbiddenError, match="strictly forbidden"):
            mock_pve_client.execute_power_action(105, bad_action, dry_run=False)


def test_dry_run_power_action(mock_pve_client):
    """Verify dry-run mode returns proposed mutation without making POST request."""
    fake_status = GuestStatus(
        vmid=105, name="test-lxc", type="lxc", node="proxmox", status="running"
    )
    with patch.object(mock_pve_client, "get_guest_status", return_value=fake_status):
        with patch.object(mock_pve_client, "_request") as mock_req:
            res = mock_pve_client.execute_power_action(105, "reboot", dry_run=True)
            assert res["dry_run"] is True
            assert res["verdict"] == "PROPOSED_MUTATION"
            assert res["action"] == "reboot"
            assert mock_req.call_count == 0  # No POST mutation was made


def test_live_power_action(mock_pve_client):
    """Verify live power action triggers correct endpoint and records UPID."""
    fake_status = GuestStatus(
        vmid=105, name="test-lxc", type="lxc", node="proxmox", status="running"
    )
    with patch.object(mock_pve_client, "get_guest_status", return_value=fake_status):
        with patch.object(mock_pve_client, "_request", return_value="UPID:proxmox:000123:reboot"):
            with patch.object(mock_pve_client, "record_audit_log") as mock_audit:
                res = mock_pve_client.execute_power_action(105, "reboot", dry_run=False)
                assert res["dry_run"] is False
                assert res["status"] == "INITIATED"
                assert res["task_upid"] == "UPID:proxmox:000123:reboot"
                assert mock_audit.call_count == 1


def test_cli_parse_args():
    """Verify CLI argument parsing."""
    args = parse_args(["--dry-run", "--json", "reboot", "105"])
    assert args.command == "reboot"
    assert args.vmid == 105
    assert args.dry_run is True
    assert args.json is True


def test_cli_main_dry_run_reboot():
    """Verify CLI main in dry-run mode."""
    with patch("core.pve_client.PveClient.execute_power_action") as mock_exec:
        mock_exec.return_value = {
            "dry_run": True,
            "vmid": 105,
            "name": "test-ct",
            "current_status": "running",
        }
        exit_code = main(["--token", "fake!token=sec", "--dry-run", "reboot", "105"])
        assert exit_code == 0


def test_token_comes_from_the_ai_credentials_file_without_printing_it(tmp_path, capsys):
    """With no --token and no environment, the AI token is read from the env file, never printed."""
    from scripts.pve_ops import parse_args, resolve_credentials
    env = tmp_path / "ai.env"
    env.write_text("# AI credentials\nPVE_AI_OPS_TOKEN=ai-ops@pve!ops=SECRETVALUE\nPVE_FINGERPRINT=AA:BB\nOTHER=x\n")
    args = parse_args(["--env-file", str(env), "status", "121"])
    resolve_credentials(args, {})
    assert args.token == "ai-ops@pve!ops=SECRETVALUE" and args.fingerprint == "AA:BB"
    assert "SECRETVALUE" not in capsys.readouterr().out


def test_token_precedence_is_flag_then_environment_then_file(tmp_path):
    from scripts.pve_ops import parse_args, resolve_credentials
    env = tmp_path / "ai.env"
    env.write_text("PVE_AI_OPS_TOKEN=from-file\n")
    by_flag = parse_args(["--token", "from-flag", "--env-file", str(env), "status", "1"])
    resolve_credentials(by_flag, {"PVE_API_TOKEN": "from-env"})
    assert by_flag.token == "from-flag"
    by_env = parse_args(["--env-file", str(env), "status", "1"])
    resolve_credentials(by_env, {"PVE_API_TOKEN": "from-env", "PVE_AI_OPS_TOKEN": "ai-env"})
    assert by_env.token == "from-env"
    by_ai_env = parse_args(["--env-file", str(env), "status", "1"])
    resolve_credentials(by_ai_env, {"PVE_AI_OPS_TOKEN": "ai-env"})
    assert by_ai_env.token == "ai-env"
    missing = parse_args(["--env-file", str(tmp_path / "none.env"), "status", "1"])
    resolve_credentials(missing, {})
    assert not missing.token


def test_env_file_reader_ignores_comments_and_export_prefix(tmp_path):
    from core.env_file import read_env_file
    path = tmp_path / "x.env"
    path.write_text("# c\n\nexport A='1'\nB=\"2\"\nnoequals\n")
    assert read_env_file(path) == {"A": "1", "B": "2"}
    assert read_env_file(tmp_path / "missing") == {}
