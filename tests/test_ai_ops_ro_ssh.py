"""Unit tests for scripts/ai_ops_ro_ssh.py and scripts/install_ai_ops_ro.sh."""

import importlib.util
import os
from pathlib import Path
import stat
import subprocess
import sys
from typing import Any, List, Optional

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "ai_ops_ro_ssh.py"
INSTALLER = REPO_ROOT / "scripts" / "install_ai_ops_ro.sh"

spec = importlib.util.spec_from_file_location("ai_ops_ro_ssh", SCRIPT)
assert spec is not None and spec.loader is not None
mod = importlib.util.module_from_spec(spec)
sys.modules["ai_ops_ro_ssh"] = mod
spec.loader.exec_module(mod)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BAO_SSH_ROLE_ID", raising=False)
    monkeypatch.delenv("BAO_SSH_SECRET_ID", raising=False)


def test_script_is_executable_with_shebang() -> None:
    assert SCRIPT.read_text(encoding="utf-8").startswith("#!/usr/bin/env python3")
    assert SCRIPT.stat().st_mode & stat.S_IXUSR


def test_missing_credentials_returns_exit_2(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    rc = mod.main(["--host", "192.168.0.23", "--env-file", str(tmp_path / "missing.env")])
    assert rc == 2
    assert "BAO_SSH_ROLE_ID" in capsys.readouterr().err


def test_signs_ephemeral_cert_and_cleans_up_temp_files(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    env_file = tmp_path / ".env.ai"
    env_file.write_text("BAO_SSH_ROLE_ID=role-1\nBAO_SSH_SECRET_ID=sec-1\n", encoding="utf-8")

    api_calls: List[tuple] = []
    ran_cmds: List[List[str]] = []
    seen_key_paths: List[Path] = []

    def fake_api(
        address: str,
        path: str,
        ca_file: Optional[Path],
        insecure: bool = False,
        token: Optional[str] = None,
        body: Optional[dict] = None,
    ) -> Any:
        api_calls.append((address, path, token, body))
        if path == "auth/approle/login":
            return {"auth": {"client_token": "tok-ephemeral"}}
        if path == "ssh/sign/ai-ops-ro":
            return {"data": {"signed_key": "ssh-ed25519-cert-v01@openssh.com AAAAfake"}}
        raise AssertionError(f"unexpected path {path}")

    def fake_runner(argv: list[str]) -> int:
        ran_cmds.append(list(argv))
        if argv[0] == "ssh-keygen":
            idx = argv.index("-f")
            key_path = Path(argv[idx + 1])
            seen_key_paths.append(key_path)
            key_path.write_text("PRIVATE-KEY", encoding="utf-8")
            Path(f"{key_path}.pub").write_text("ssh-ed25519 AAAAephemeral", encoding="utf-8")
            return 0
        if argv[0] == "ssh":
            assert any(arg.startswith("CertificateFile=") for arg in argv)
            assert "ai-ops-ro@192.168.0.23" in argv
            assert argv[-2:] == ["journalctl", "-n"]
            return 0
        raise AssertionError(f"unexpected cmd {argv}")

    rc = mod.main(
        [
            "--host",
            "192.168.0.23",
            "--env-file",
            str(env_file),
            "--openbao-url",
            "https://openbao.home.lan",
            "--",
            "journalctl",
            "-n",
        ],
        api_call=fake_api,
        runner=fake_runner,
    )
    assert rc == 0
    assert api_calls[0][1] == "auth/approle/login"
    assert api_calls[1][1] == "ssh/sign/ai-ops-ro"
    assert api_calls[1][2] == "tok-ephemeral"
    assert api_calls[1][3] == {"public_key": "ssh-ed25519 AAAAephemeral", "valid_principals": "ai-ops-ro"}
    assert ran_cmds[0][0] == "ssh-keygen"
    assert ran_cmds[1][0] == "ssh"
    # Ephemeral keypair and signed cert must be removed once main() exits.
    assert seen_key_paths and not seen_key_paths[0].exists()
    out = capsys.readouterr()
    assert "sec-1" not in out.out and "tok-ephemeral" not in out.out


def test_dry_run_signs_without_running_ssh(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    env_file = tmp_path / ".env.ai"
    env_file.write_text("BAO_SSH_ROLE_ID=role-1\nBAO_SSH_SECRET_ID=sec-1\n", encoding="utf-8")
    ran_ssh = False

    def fake_api(address, path, ca_file, insecure=False, token=None, body=None):
        if path == "auth/approle/login":
            return {"auth": {"client_token": "tok"}}
        return {"data": {"signed_key": "ssh-ed25519-cert-v01@openssh.com AAAA"}}

    def fake_runner(argv):
        nonlocal ran_ssh
        if argv[0] == "ssh-keygen":
            kp = Path(argv[argv.index("-f") + 1])
            kp.write_text("k", encoding="utf-8")
            Path(f"{kp}.pub").write_text("ssh-ed25519 AAA", encoding="utf-8")
            return 0
        if argv[0] == "ssh":
            ran_ssh = True
        return 0

    rc = mod.main(["--host", "192.168.0.23", "--env-file", str(env_file), "--dry-run"], api_call=fake_api, runner=fake_runner)
    assert rc == 0
    assert not ran_ssh
    assert "[DRY-RUN]" in capsys.readouterr().out


def test_help_explains_token_and_cert_workflow() -> None:
    help_res = subprocess.run([sys.executable, str(SCRIPT), "--help"], capture_output=True, text=True, check=False)
    assert help_res.returncode == 0
    assert "auth/approle/login" in help_res.stdout
    assert "ssh/sign/ai-ops-ro" in help_res.stdout
    assert "BAO_SSH_ROLE_ID" in help_res.stdout
    assert "trusted-user-ca-keys.pub" in help_res.stdout


def test_verbose_logs_each_step_without_exposing_secrets(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    env_file = tmp_path / ".env.ai"
    env_file.write_text("BAO_SSH_ROLE_ID=role-xyz\nBAO_SSH_SECRET_ID=secret-xyz\n", encoding="utf-8")

    def fake_api(address, path, ca_file, insecure=False, token=None, body=None):
        if path == "auth/approle/login":
            return {"auth": {"client_token": "tok-secret-value", "lease_duration": 900, "policies": ["ai-ops-ro-ssh"]}}
        return {"data": {"signed_key": "ssh-ed25519-cert-v01@openssh.com AAAA", "serial_number": "12345"}}

    def fake_runner(argv):
        if argv[0] == "ssh-keygen":
            kp = Path(argv[argv.index("-f") + 1])
            kp.write_text("k", encoding="utf-8")
            Path(f"{kp}.pub").write_text("ssh-ed25519 AAA", encoding="utf-8")
            return 0
        return 0

    rc = mod.main(
        ["--host", "homarr-lxc", "--env-file", str(env_file), "--verbose"],
        api_call=fake_api,
        runner=fake_runner,
    )
    assert rc == 0
    out = capsys.readouterr().out
    for step in ("Step 1/5:", "Step 2/5:", "Step 3/5:", "Step 4/5:", "Step 5/5:", "TTL: 900s", "serial: 12345", "Removed ephemeral keypair"):
        assert step in out
    assert "role-xyz" not in out
    assert "secret-xyz" not in out
    assert "tok-secret-value" not in out


def test_installer_help_version_and_validation(tmp_path: Path) -> None:
    help_res = subprocess.run([str(INSTALLER), "--help"], capture_output=True, text=True, check=False)
    assert help_res.returncode == 0
    assert "--ca-pubkey" in help_res.stdout
    assert "--remove-static-keys" in help_res.stdout
    assert "--no-docker-logs" in help_res.stdout
    assert "--no-hostnames" in help_res.stdout
    assert "--range" in help_res.stdout
    assert "--first" not in help_res.stdout
    assert "--last" not in help_res.stdout
    assert "id_ed25519_ai_ops.pub" in help_res.stdout

    ver_res = subprocess.run([str(INSTALLER), "--version"], capture_output=True, text=True, check=False)
    assert ver_res.returncode == 0
    assert "1.3.0" in ver_res.stdout

    no_default_key = {**os.environ, "HOME": str(tmp_path)}
    bad_res = subprocess.run(
        [str(INSTALLER), "--dry-run"], capture_output=True, text=True, check=False, env=no_default_key
    )
    assert bad_res.returncode == 2


def test_installer_uses_default_pubkey_when_present(tmp_path: Path) -> None:
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    (home / ".ssh" / "id_ed25519_ai_ops.pub").write_text("ssh-ed25519 AAAAtest default\n", encoding="utf-8")
    env = {**os.environ, "HOME": str(home)}
    res = subprocess.run(
        [str(INSTALLER), "--dry-run", "--host", "127.0.0.1", "--port", "1", "--no-hostnames"],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    assert res.returncode == 0
    assert "Scanning 1 address" in res.stdout
    assert "127.0.0.1  unreachable" in res.stdout
    assert "not found" not in res.stderr


def test_installer_rejects_bad_range(tmp_path: Path) -> None:
    env = {**os.environ, "HOME": str(tmp_path)}
    for bad in ("50-10", "abc", "10", "0-300", "10-", "-50"):
        res = subprocess.run(
            [str(INSTALLER), "--dry-run", "--range", bad],
            capture_output=True,
            text=True,
            check=False,
            env=env,
        )
        assert res.returncode == 2, bad
        assert "--range" in res.stderr, bad


def test_installer_accepts_leading_zero_octet(tmp_path: Path) -> None:
    key = tmp_path / "k.pub"
    key.write_text("ssh-ed25519 AAAA\n", encoding="utf-8")
    res = subprocess.run(
        [
            str(INSTALLER),
            "--dry-run",
            "--range",
            "08-08",
            "--host",
            "127.0.0.1",
            "--port",
            "1",
            "--no-hostnames",
            "--pubkey",
            str(key),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0
    assert "value too great" not in res.stderr
