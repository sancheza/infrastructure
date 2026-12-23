"""Tests for core.zyxel_snmp and scripts/zyxel_snmp_audit.py. All data is made up."""

import subprocess
import sys
from pathlib import Path

import pytest

from core import zyxel_snmp as z

SCRIPT = str(Path(__file__).resolve().parent.parent / "scripts" / "zyxel_snmp_audit.py")


def test_parse_walk_splits_index_and_strips_quotes():
    text = '.1.3.6.1.2.1.1.5.0 "lab-switch"\n.1.3.6.1.2.1.1.1.0 other\n'
    assert z.parse_walk(text, ".1.3.6.1.2.1.1.5") == [("0", "lab-switch")]


@pytest.mark.parametrize("hex_text,expected", [
    ("", set()),
    ("80", {1}),
    ("FF 00", set(range(1, 9))),
    ("01 80", {8, 9}),
])
def test_ports_from_bitmap(hex_text, expected):
    assert z.ports_from_bitmap(hex_text) == expected


@pytest.mark.parametrize("ports,expected", [
    (set(), "-"), ({1}, "1"), ({1, 2, 3, 5}, "1-3,5"), ({2, 4}, "2,4"),
])
def test_port_ranges(ports, expected):
    assert z.port_ranges(ports) == expected


def _snapshot():
    snap = z.Snapshot(firmware="V1.00", ports={
        1: z.Port(1, "GigabitEthernet1", "", True, 1000, pvid=1),
        2: z.Port(2, "GigabitEthernet2", "uplink", True, 100, 3, 0, pvid=30),
        3: z.Port(3, "GigabitEthernet3", "", False, pvid=1),
        1000: z.Port(1000, "Trunk", "", True, 1000)})
    snap.vlans = {1: z.Vlan(1, "default", {1, 2, 3}, {1, 2, 3}),
                  30: z.Vlan(30, "iot", set(), set())}
    return snap


def test_check_reports_each_problem_once():
    messages = [f.message for f in z.check(_snapshot(), "V2.00")]
    assert any("does not match V2.00" in m for m in messages)
    assert any("Port 2" in m and "100 Mbit/s" in m for m in messages)
    assert any("Port 2" in m and "3 receive" in m for m in messages)
    assert any("Port 2" in m and "default VLAN is 30" in m for m in messages)
    assert any("Port 1" in m and "no description" in m for m in messages)
    assert any("VLAN 30" in m and "no member ports" in m for m in messages)
    assert not any("Port 1000" in m for m in messages)
    assert not any("Port 3" in m for m in messages)


def test_check_reports_flat_network():
    snap = z.Snapshot(vlans={1: z.Vlan(1, "default")})
    assert any("Only VLAN 1" in f.message for f in z.check(snap))


def test_walker_keeps_community_off_the_command_line():
    seen = {}

    def runner(command, **kwargs):
        seen["command"] = command
        seen["conf"] = (Path(kwargs["env"]["SNMPCONFPATH"]) / "snmp.conf")
        seen["text"] = seen["conf"].read_text()
        seen["mode"] = seen["conf"].stat().st_mode & 0o777
        return subprocess.CompletedProcess(command, 0, ".1.3.6.1.2.1.1.5.0 x\n", "")

    rows = z.make_walker("192.0.2.1", "secret-value", runner)(
        ".1.3.6.1.2.1.1.5", False)
    assert rows == [("0", "x")]
    assert "secret-value" not in " ".join(seen["command"])
    assert "defCommunity secret-value" in seen["text"]
    assert seen["mode"] == 0o600
    assert not seen["conf"].exists()


def test_walker_error_does_not_include_community():
    def runner(command, **kwargs):
        return subprocess.CompletedProcess(command, 1, "", "Timeout secret-value")

    with pytest.raises(z.SnmpError) as error:
        z.make_walker("192.0.2.1", "secret-value", runner)(".1.3", False)
    assert "secret-value" not in str(error.value)


def test_script_version_and_missing_community(tmp_path):
    version = subprocess.run([sys.executable, SCRIPT, "--version"],
                             capture_output=True, text=True, check=False)
    assert version.returncode == 0 and "1.0.0" in version.stdout
    empty = tmp_path / "empty.env"
    empty.write_text("")
    run = subprocess.run([sys.executable, SCRIPT, "--host", "192.0.2.9", "--env-file",
                         str(empty)],
                         capture_output=True, text=True, check=False,
                         env={"PATH": "/usr/bin:/bin"})
    assert run.returncode == 1 and "ZYXEL_SNMP_RO_COMMUNITY" in run.stderr


def test_script_requires_host():
    run = subprocess.run([sys.executable, SCRIPT], capture_output=True,
                         text=True, check=False)
    assert run.returncode == 2 and "--host" in run.stderr
