#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_asus_ap_kuma_monitor.py

Unit tests for asus_ap_kuma_monitor.sh.
Validates CLI argument handling, help output, version flags,
dry-run execution paths, and switch CRC delta tracking logic.

Usage:
    pytest tests/test_asus_ap_kuma_monitor.py
    python3 tests/test_asus_ap_kuma_monitor.py
"""

import os
import subprocess
import sys
import pytest

SCRIPT_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "asus_ap_kuma_monitor.sh")


SETTINGS = ["--ssid-24", "ExampleNet", "--ssid-5", "ExampleNet5"]
CONFIG_KEYS = ["KUMA_URL", "ASUS_AP_LIST", "ASUS_AP_SSID_24", "ASUS_AP_SSID_5", "ASUS_AP_SKIP_SSID", "ASUS_AP_SSH_USER", "ASUS_AP_SET"]


@pytest.fixture
def empty_env(tmp_path):
    """Path of an empty env file, so no real .env is read during a test."""
    path = tmp_path / "empty.env"
    path.write_text("")
    return str(path)


def run_script(*args, env=None):
    """Execute the monitor script with the given arguments.

    The caller's own configuration variables are removed so a real .env or
    environment never leaks into a test.
    """
    cmd = [SCRIPT_PATH] + list(args)
    proc_env = {k: v for k, v in os.environ.items() if k not in CONFIG_KEYS}
    if env:
        proc_env.update(env)
    result = subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=proc_env,
    )
    return result


def test_script_exists_and_executable():
    """Verify script file existence and executable permission."""
    assert os.path.isfile(SCRIPT_PATH)
    assert os.access(SCRIPT_PATH, os.X_OK)


def test_help_flag():
    """Verify that -h and --help print usage information and exit 0."""
    res_short = run_script("-h")
    assert res_short.returncode == 0
    assert "asus_ap_kuma_monitor.sh - ASUS Access Point Health Monitor" in res_short.stdout
    assert "--state-dir" in res_short.stdout

    res_long = run_script("--help")
    assert res_long.returncode == 0
    assert "OPTIONS:" in res_long.stdout


def test_version_flag():
    """Verify that -v and --version print version information and exit 0."""
    res_short = run_script("-v")
    assert res_short.returncode == 0
    assert "asus_ap_kuma_monitor.sh version 1.6.2" in res_short.stdout

    res_long = run_script("--version")
    assert res_long.returncode == 0
    assert "1.6.2" in res_long.stdout


def test_invalid_argument():
    """Verify that an unknown argument prints an error and exits 1."""
    res = run_script("--invalid-option-xyz")
    assert res.returncode == 1
    assert "Unknown option" in res.stderr


def test_dry_run_unreachable_target(empty_env):
    """Verify that targeting an unreachable IP fails gracefully with exit code 1."""
    res = run_script("--dry-run", "--env-file", empty_env, "--aps", "192.0.2.1:1", *SETTINGS)
    assert res.returncode == 1
    assert "unreachable via SSH" in res.stderr


def test_crc_delta_tracking_workflow(tmp_path, empty_env):
    """Verify CRC delta tracking across consecutive monitor runs."""
    fake_bin_dir = tmp_path / "bin"
    fake_bin_dir.mkdir()
    fake_ssh = fake_bin_dir / "ssh"
    crc_file = tmp_path / "mock_crc.txt"
    crc_file.write_text("500")

    # Mock SSH script that responds with simulated swconfig and iwconfig
    fake_ssh.write_text(f"""#!/bin/bash
RX_CRC=$(cat "{crc_file}")
cat << EOF
Global attributes:
	enable_vlan: 0
Port 2:
	mib: Port 2 MIB counters
TxCRC      : 0
RxCRC      : $RX_CRC
	link: port:2 link:up speed:1000baseT full-duplex
===WIFI===
ra0       RTWIFI SoftAP  ESSID:"ExampleNet"
rai0      RTWIFI SoftAP  ESSID:"ExampleNet5"
===STATS===
EOF
exit 0
""")
    fake_ssh.chmod(0o755)

    test_env = {"PATH": f"{fake_bin_dir}:{os.environ.get('PATH', '')}"}
    state_dir = str(tmp_path / "state")

    # Run 1: Baseline established (500 cumulative errors). Delta is 0. Expected: Pass (exit 0)
    res1 = run_script("--env-file", empty_env, *SETTINGS, "--aps", "127.0.0.1:2", "--state-dir", state_dir, "--dry-run", "--verbose", env=test_env)
    assert res1.returncode == 0
    assert "Port 2 CRC errors within limits" in res1.stdout

    # Now run without dry-run to persist state file
    res1_save = run_script("--env-file", empty_env, *SETTINGS, "--aps", "127.0.0.1:2", "--state-dir", state_dir, env=test_env)
    assert res1_save.returncode == 0

    # Run 2: RxCRC increments to 505 (+5 errors, below threshold 10). Expected: Pass (exit 0)
    crc_file.write_text("505")
    res2 = run_script("--env-file", empty_env, *SETTINGS, "--aps", "127.0.0.1:2", "--state-dir", state_dir, "--verbose", env=test_env)
    assert res2.returncode == 0
    assert "Delta Rx: 5" in res2.stdout

    # Run 3: RxCRC increments to 525 (+20 errors, above threshold 10). Expected: Fail (exit 1)
    crc_file.write_text("525")
    res3 = run_script("--env-file", empty_env, *SETTINGS, "--aps", "127.0.0.1:2", "--state-dir", state_dir, "--verbose", env=test_env)
    assert res3.returncode == 1
    assert "Elevated switch CRC errors" in res3.stdout or "CRC_Delta" in res3.stderr or "CRC_Delta" in res3.stdout

    # Run 4: Counter reset (AP reboot). RxCRC drops to 3. Expected: Pass (exit 0)
    crc_file.write_text("3")
    res4 = run_script("--env-file", empty_env, *SETTINGS, "--aps", "127.0.0.1:2", "--state-dir", state_dir, "--verbose", env=test_env)
    assert res4.returncode == 0
    assert "Delta Rx: 3" in res4.stdout


def test_missing_settings_reported(empty_env):
    """Verify that missing access points and SSIDs are reported and exit 1."""
    res = run_script("--env-file", empty_env, "--dry-run")
    assert res.returncode == 1
    assert "ASUS_AP_LIST" in res.stderr
    assert "ASUS_AP_SSID_24" in res.stderr
    assert "ASUS_AP_SSID_5" in res.stderr


def test_missing_env_file_is_an_error(tmp_path):
    """Verify that an explicit --env-file that does not exist exits 1."""
    res = run_script("--env-file", str(tmp_path / "absent.env"), "--dry-run")
    assert res.returncode == 1
    assert "Env file not found" in res.stderr


def _fake_ssh(tmp_path, ssids):
    """Create a fake ssh on PATH that reports a healthy AP with the given SSIDs."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_ssh = bin_dir / "ssh"
    wifi = "\n".join(f'ra{i}       RTWIFI SoftAP  ESSID:"{name}"' for i, name in enumerate(ssids))
    fake_ssh.write_text(f"""#!/bin/bash
cat << EOF
Port 2:
	mib: Port 2 MIB counters
TxCRC      : 0
RxCRC      : 0
	link: port:2 link:up speed:1000baseT full-duplex
===WIFI===
{wifi}
===STATS===
EOF
""")
    fake_ssh.chmod(0o755)
    return {"PATH": f"{bin_dir}:{os.environ.get('PATH', '')}"}


def test_settings_loaded_from_env_file(tmp_path):
    """Verify that access points and SSIDs are read from the env file."""
    env_file = tmp_path / "monitor.env"
    env_file.write_text(
        "# comment\n"
        "ASUS_AP_LIST=127.0.0.1:2\n"
        'ASUS_AP_SSID_24="Home Net"\n'
        "export ASUS_AP_SSID_5='Home Net 5'\n"
        "UNRELATED_KEY=ignored\n"
    )
    env = _fake_ssh(tmp_path, ["Home Net", "Home Net 5"])
    res = run_script("--env-file", str(env_file), "--dry-run", "--verbose", env=env)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "AP 127.0.0.1: 2.4 GHz SSID 'Home Net' broadcasting." in res.stdout
    assert "AP 127.0.0.1: 5 GHz SSID 'Home Net 5' broadcasting." in res.stdout


def test_missing_ssid_fails_check(tmp_path, empty_env):
    """Verify that an SSID not broadcast by the AP fails the check."""
    env = _fake_ssh(tmp_path, ["ExampleNet"])
    res = run_script("--env-file", empty_env, *SETTINGS, "--aps", "127.0.0.1:2",
                     "--dry-run", env=env)
    assert res.returncode == 1
    assert "5 GHz SSID 'ExampleNet5' not broadcasting" in res.stderr


def test_skip_ssid_turns_off_one_band_on_one_ap(tmp_path, empty_env):
    """Only the named AP and band are skipped; the same gap elsewhere still fails."""
    env = _fake_ssh(tmp_path, ["ExampleNet5"])
    base = ["--env-file", empty_env, *SETTINGS, "--dry-run", "--skip-ssid", "127.0.0.1:2.4"]
    res = run_script(*base, "--aps", "127.0.0.1:2", env=env)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "2.4 GHz SSID check turned off" in res.stdout
    res = run_script(*base, "--aps", "127.0.0.1:2,127.0.0.2:2", env=env)
    assert res.returncode == 1
    assert "AP 127.0.0.2: 2.4 GHz SSID 'ExampleNet' not broadcasting" in res.stderr


def test_invalid_skip_ssid_rejected(empty_env):
    """A band other than 2.4 or 5 is an error."""
    res = run_script("--env-file", empty_env, *SETTINGS, "--aps", "127.0.0.1:2",
                     "--skip-ssid", "127.0.0.1:6", "--dry-run")
    assert res.returncode == 1
    assert "Invalid --skip-ssid entry" in res.stderr


def test_option_overrides_environment_and_env_file(tmp_path):
    """Verify precedence: command-line option, then environment, then env file."""
    env_file = tmp_path / "monitor.env"
    env_file.write_text(
        "ASUS_AP_LIST=192.0.2.1:2\nASUS_AP_SSID_24=FromFile\nASUS_AP_SSID_5=FromFile5\n"
    )
    env = _fake_ssh(tmp_path, ["FromOption", "FromEnv5"])
    env["ASUS_AP_SSID_5"] = "FromEnv5"
    res = run_script("--env-file", str(env_file), "--aps", "127.0.0.1:2",
                     "--ssid-24", "FromOption", "--dry-run", "--verbose", env=env)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "SSID 'FromOption' broadcasting" in res.stdout
    assert "SSID 'FromEnv5' broadcasting" in res.stdout


def test_ssh_retry_recovers_on_subsequent_attempt(tmp_path, empty_env):
    """Verify transient SSH failures retry and recover without failing the run."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    counter_file = tmp_path / "ssh_attempts.txt"
    counter_file.write_text("0")
    fake_ssh = bin_dir / "ssh"
    fake_ssh.write_text(f"""#!/bin/bash
n=$(cat "{counter_file}")
n=$((n + 1))
echo "$n" > "{counter_file}"
if [ "$n" -lt 3 ]; then
    echo "Connection timed out" >&2
    exit 255
fi
cat << EOF
Port 2:
	mib: Port 2 MIB counters
TxCRC      : 0
RxCRC      : 0
	link: port:2 link:up speed:1000baseT full-duplex
===WIFI===
ra0       RTWIFI SoftAP  ESSID:"ExampleNet"
rai0      RTWIFI SoftAP  ESSID:"ExampleNet5"
===STATS===
EOF
""")
    fake_ssh.chmod(0o755)
    env = {"PATH": f"{bin_dir}:{os.environ.get('PATH', '')}"}
    res = run_script("--env-file", empty_env, *SETTINGS, "--aps", "127.0.0.1:2",
                     "--state-dir", str(tmp_path / "state"),
                     "--ssh-retries", "2", "--ssh-backoff", "0", "--dry-run", env=env)
    assert res.returncode == 0, res.stdout + res.stderr
    assert counter_file.read_text().strip() == "3"
    assert "SSH attempt 1/3 failed" in res.stdout
    assert "All APs healthy" in res.stdout


def test_consecutive_fail_threshold_holds_transient_then_pushes_down(tmp_path, empty_env):
    """Verify Kuma down push is held until consecutive failures reach fail-threshold."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    should_fail = tmp_path / "fail.flag"
    should_fail.write_text("1")
    curl_log = tmp_path / "curl.log"

    fake_ssh = bin_dir / "ssh"
    fake_ssh.write_text(f"""#!/bin/bash
if [ -f "{should_fail}" ]; then
    echo "ssh failed" >&2
    exit 255
fi
cat << EOF
Port 2:
	mib: Port 2 MIB counters
TxCRC      : 0
RxCRC      : 0
	link: port:2 link:up speed:1000baseT full-duplex
===WIFI===
ra0       RTWIFI SoftAP  ESSID:"ExampleNet"
rai0      RTWIFI SoftAP  ESSID:"ExampleNet5"
===STATS===
EOF
""")
    fake_ssh.chmod(0o755)

    fake_curl = bin_dir / "curl"
    fake_curl.write_text(f"""#!/bin/bash
echo "$*" >> "{curl_log}"
exit 0
""")
    fake_curl.chmod(0o755)

    env = {"PATH": f"{bin_dir}:{os.environ.get('PATH', '')}"}
    state_dir = str(tmp_path / "state")
    common = ["--env-file", empty_env, *SETTINGS, "--aps", "127.0.0.1:2",
              "--state-dir", state_dir, "--kuma-url", "http://kuma.local:3001/api/push/TOK",
              "--ssh-retries", "1", "--ssh-backoff", "0", "--fail-threshold", "2"]

    # Run 1 fails: holds down push, sends status=up with Transient_1_of_2
    r1 = run_script(*common, env=env)
    assert r1.returncode == 1
    assert "Transient failure (1 of 2)" in r1.stdout
    pushes = curl_log.read_text().splitlines()
    assert len(pushes) == 1
    assert "status=up" in pushes[0] and "Transient_1_of_2" in pushes[0]

    # Run 2 fails: reaches threshold (2), sends status=down
    r2 = run_script(*common, env=env)
    assert r2.returncode == 1
    pushes = curl_log.read_text().splitlines()
    assert len(pushes) == 2
    assert "status=down" in pushes[1] and "AP_127.0.0.1_SSH_Unreachable" in pushes[1]

    # Run 3 recovers: resets fail counter and sends status=up OK_All_APs_1Gbps
    should_fail.unlink()
    r3 = run_script(*common, env=env)
    assert r3.returncode == 0
    pushes = curl_log.read_text().splitlines()
    assert len(pushes) == 3
    assert "status=up" in pushes[2] and "OK_All_APs_1Gbps" in pushes[2]

    # Run 4 fails again: counter was reset, so held as 1 of 2 again
    should_fail.write_text("1")
    r4 = run_script(*common, env=env)
    assert r4.returncode == 1
    pushes = curl_log.read_text().splitlines()
    assert len(pushes) == 4
    assert "status=up" in pushes[3] and "Transient_1_of_2" in pushes[3]


def _fake_freshtomato(tmp_path, port_state="1000FD enabled", radio="1"):
    """Fake ssh that runs the remote script against stand-in FreshTomato tools."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    tools = {
        "robocfg": f'echo "Port 1: {port_state} stp: none vlan: 1"',
        "et": '[ "$4" = 0x21 ] && echo 0x0000000a',
        "wl": f'case "$3" in isup) [ "$2" = eth1 ] && echo {radio} || echo 0 ;; '
              """ssid) echo 'Current SSID: "Den-Net"' ;; esac""",
        # The stand-in has no /usr/sbin/robocfg, so the platform test is answered here.
        "ssh": 'echo "$*" >> "$(dirname "$0")/ssh.log"\n'
               'script="${@: -1}"\n'
               'exec /bin/sh -c "$(echo "$script" | sed "s|-x /usr/sbin/robocfg|-n robocfg|")"',
    }
    for name, body in tools.items():
        tool = bin_dir / name
        tool.write_text(f"#!/bin/bash\n{body}\n")
        tool.chmod(0o755)
    return {"PATH": f"{bin_dir}:{os.environ.get('PATH', '')}"}


FRESHTOMATO = ["--aps", "127.0.0.1:4", "--skip-ssid", "127.0.0.1:5",
               "--ap-set", "127.0.0.1:port=1,127.0.0.1:user=root,127.0.0.1:ssid24=Den-Net"]


def test_freshtomato_access_point_is_healthy(tmp_path, empty_env):
    """Port, CRC and SSID are read from FreshTomato tools with the AP's own settings."""
    env = _fake_freshtomato(tmp_path)
    res = run_script("--env-file", empty_env, *SETTINGS, *FRESHTOMATO,
                     "--state-dir", str(tmp_path / "state"), "--dry-run", "--verbose", env=env)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "Port 1 verified at 1000baseT" in res.stdout
    assert "Cumulative Rx: 10" in res.stdout
    assert "2.4 GHz SSID 'Den-Net' broadcasting" in res.stdout
    assert "root@127.0.0.1" in (tmp_path / "bin" / "ssh.log").read_text()


@pytest.mark.parametrize("port_state, radio, message", [
    ("100FD enabled", "1", "downshifted to 100baseT"),
    ("  DOWN enabled", "1", "Backhaul port 1 is DOWN"),
    ("1000FD enabled", "0", "2.4 GHz SSID 'Den-Net' not broadcasting"),
])
def test_freshtomato_faults_are_reported(tmp_path, empty_env, port_state, radio, message):
    """A slow or down port and a radio that is off each fail the run."""
    env = _fake_freshtomato(tmp_path, port_state, radio)
    res = run_script("--env-file", empty_env, *SETTINGS, *FRESHTOMATO,
                     "--state-dir", str(tmp_path / "state"), "--dry-run", env=env)
    assert res.returncode == 1
    assert message in res.stderr


def test_invalid_ap_set_rejected(empty_env):
    """An unknown per-AP setting is an error."""
    res = run_script("--env-file", empty_env, *SETTINGS, "--aps", "127.0.0.1:2",
                     "--ap-set", "127.0.0.1:speed=1", "--dry-run")
    assert res.returncode == 1
    assert "Invalid --ap-set entry" in res.stderr


def test_ap_set_retries_limits_the_attempts_on_one_ap(tmp_path, empty_env):
    """An access point that limits SSH connections can be tried once per run."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_ssh = bin_dir / "ssh"
    fake_ssh.write_text("#!/bin/bash\nexit 255\n")
    fake_ssh.chmod(0o755)
    env = {"PATH": f"{bin_dir}:{os.environ.get('PATH', '')}"}
    res = run_script("--env-file", empty_env, *SETTINGS, "--aps", "127.0.0.1:1",
                     "--ap-set", "127.0.0.1:retries=0", "--ssh-backoff", "0",
                     "--state-dir", str(tmp_path / "state"), "--dry-run", env=env)
    assert res.returncode == 1
    assert "unreachable via SSH after 1 attempt(s)" in res.stderr


def test_ssh_failure_reports_the_ssh_message(tmp_path, empty_env):
    """The log says why SSH failed and which user was tried."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_ssh = bin_dir / "ssh"
    fake_ssh.write_text("#!/bin/bash\necho 'Permission denied (publickey).' >&2\nexit 255\n")
    fake_ssh.chmod(0o755)
    env = {"PATH": f"{bin_dir}:{os.environ.get('PATH', '')}"}
    res = run_script("--env-file", empty_env, *SETTINGS, "--aps", "127.0.0.1:1", "--ssh-retries", "0",
                     "--state-dir", str(tmp_path / "state"), "--dry-run", env=env)
    assert "ssh as admin said: Permission denied (publickey)." in res.stderr


if __name__ == "__main__":
    sys.exit(pytest.main(["-v", __file__]))


def test_max_runtime_stops_retries(tmp_path, empty_env):
    """Verify no retry starts once the run time limit is reached."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    counter_file = tmp_path / "ssh_attempts.txt"
    counter_file.write_text("0")
    fake_ssh = bin_dir / "ssh"
    fake_ssh.write_text(f"""#!/bin/bash
n=$(cat "{counter_file}")
echo "$((n + 1))" > "{counter_file}"
sleep 2
echo "Connection timed out" >&2
exit 255
""")
    fake_ssh.chmod(0o755)
    env = {"PATH": f"{bin_dir}:{os.environ.get('PATH', '')}"}
    res = run_script("--env-file", empty_env, *SETTINGS, "--aps", "127.0.0.1:2",
                     "--state-dir", str(tmp_path / "state"),
                     "--ssh-retries", "5", "--ssh-backoff", "0",
                     "--max-runtime", "1", "--dry-run", env=env)
    assert res.returncode == 1, res.stdout + res.stderr
    assert counter_file.read_text().strip() == "1"
    assert "run time limit of 1s reached" in res.stdout
    assert "unreachable via SSH after 1 attempt(s)" in res.stderr


def test_invalid_max_runtime_rejected(empty_env):
    """Verify a non-numeric --max-runtime is an error."""
    res = run_script("--env-file", empty_env, *SETTINGS, "--aps", "127.0.0.1:2",
                     "--max-runtime", "soon", "--dry-run")
    assert res.returncode == 1
    assert "Invalid numeric value for --max-runtime" in res.stderr
