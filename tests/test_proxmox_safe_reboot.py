"""tests.test_proxmox_safe_reboot

Unit tests for scripts/proxmox_safe_reboot.py.
Compliance: dev ADR 0004, ADR 0005, ADR 0022.
"""

from pathlib import Path
import sys
from typing import Dict, List, Sequence, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts import proxmox_safe_reboot as psr


class FakeProxmoxRunner:
    """Simulates Proxmox host CLI tools (`qm`, `pct`, `systemctl`, `sync`, `reboot`)."""

    def __init__(
        self,
        systemd_frozen: bool = False,
        sticky_ct: bool = False,
        ssh_drop_on_reboot: bool = False,
    ) -> None:
        self.vms: Dict[int, Tuple[str, str]] = {9012: ("lab-vuln", "running"), 9000: ("lab-base", "stopped")}
        self.cts: Dict[int, Tuple[str, str]] = {120: ("tvheadend-lxc", "running"), 141: ("twenty-lxc", "running")}
        self.systemd_frozen = systemd_frozen
        self.sticky_ct = sticky_ct
        self.ssh_drop_on_reboot = ssh_drop_on_reboot
        self.calls: List[List[str]] = []

    def __call__(self, argv: Sequence[str], timeout: int) -> Tuple[int, str]:
        args = list(argv)
        self.calls.append(args)

        if args == ["qm", "list"]:
            lines = ["      VMID NAME                 STATUS     MEM(MB)    BOOTDISK(GB) PID"]
            for vmid, (name, st) in sorted(self.vms.items()):
                lines.append(f"      {vmid} {name:<20} {st:<10} 2048              16.00 100")
            return 0, "\n".join(lines)

        if args == ["pct", "list"]:
            lines = ["VMID       Status     Lock         Name"]
            for vmid, (name, st) in sorted(self.cts.items()):
                lines.append(f"{vmid:<10} {st:<10}              {name}")
            return 0, "\n".join(lines)

        if args[:2] == ["qm", "shutdown"]:
            vmid = int(args[2])
            self.vms[vmid] = (self.vms[vmid][0], "stopped")
            return 0, ""

        if args[:2] == ["pct", "shutdown"]:
            vmid = int(args[2])
            if not (self.sticky_ct and vmid == 141):
                self.cts[vmid] = (self.cts[vmid][0], "stopped")
                return 0, ""
            return 1, "shutdown timed out"

        if args[:2] == ["pct", "stop"]:
            vmid = int(args[2])
            self.cts[vmid] = (self.cts[vmid][0], "stopped")
            return 0, ""

        if args in (["sync"], ["zpool", "sync"]):
            return 0, ""

        if args == ["systemctl", "is-system-running"]:
            if self.systemd_frozen:
                return 124, "timed out"
            return 0, "running"

        if args in (["systemctl", "reboot"], ["reboot", "-f"]):
            if self.ssh_drop_on_reboot:
                return 255, "Connection to 192.168.0.6 closed by remote host."
            return 0, ""

        return 127, f"unexpected: {args}"


def test_dry_run_stops_nothing_and_does_not_reboot(capsys):
    """--dry-run prints planned actions without mutating guests or rebooting."""
    fake = FakeProxmoxRunner(systemd_frozen=True)
    code = psr.main(["--dry-run"], run=fake, sleep=lambda _s: None, geteuid=lambda: 1000)
    assert code == 0
    out = capsys.readouterr().out
    assert "Would run: qm shutdown 9012" in out
    assert "Would run: pct shutdown 120" in out
    assert "Would reboot host via `reboot -f (PID 1 unresponsive)`" in out
    assert not any(c[:2] in (["qm", "shutdown"], ["pct", "shutdown"], ["reboot", "-f"]) for c in fake.calls)


def test_clean_shutdown_and_normal_reboot():
    """All running guests stop, disks sync, and `systemctl reboot` runs when PID 1 answers."""
    fake = FakeProxmoxRunner(systemd_frozen=False)
    code = psr.main([], run=fake, sleep=lambda _s: None, geteuid=lambda: 1000)
    assert code == 0
    assert ["qm", "shutdown", "9012", "--timeout", "120"] in fake.calls
    assert ["pct", "shutdown", "120", "--timeout", "120"] in fake.calls
    assert ["pct", "shutdown", "141", "--timeout", "120"] in fake.calls
    assert ["sync"] in fake.calls
    assert ["systemctl", "reboot"] in fake.calls
    assert ["reboot", "-f"] not in fake.calls


def test_frozen_pid1_falls_back_to_force_reboot_and_handles_ssh_disconnect():
    """When PID 1 D-Bus times out, `reboot -f` runs and SSH disconnect counts as success."""
    fake = FakeProxmoxRunner(systemd_frozen=True, ssh_drop_on_reboot=True)
    code = psr.main([], run=fake, sleep=lambda _s: None, geteuid=lambda: 1000)
    assert code == 0
    assert ["sync"] in fake.calls
    assert ["reboot", "-f"] in fake.calls
    assert ["systemctl", "reboot"] not in fake.calls


def test_aborts_reboot_when_guest_fails_to_stop_without_force(capsys):
    """If a guest stays running, the script refuses to reboot."""
    fake = FakeProxmoxRunner(sticky_ct=True)
    code = psr.main([], run=fake, sleep=lambda _s: None, geteuid=lambda: 1000)
    assert code == 1
    assert "Aborting: guest(s) still running: CT 141 (twenty-lxc)" in capsys.readouterr().err
    assert ["systemctl", "reboot"] not in fake.calls
    assert ["reboot", "-f"] not in fake.calls


def test_stop_on_timeout_stops_stuck_guest_and_reboots():
    """With --stop-on-timeout, a stuck guest is force-stopped before rebooting."""
    fake = FakeProxmoxRunner(sticky_ct=True)
    code = psr.main(["--stop-on-timeout"], run=fake, sleep=lambda _s: None, geteuid=lambda: 1000)
    assert code == 0
    assert ["pct", "stop", "141"] in fake.calls
    assert ["systemctl", "reboot"] in fake.calls


def test_no_reboot_leaves_host_up_after_stopping_guests():
    """--no-reboot stops guests and flushes disks without rebooting."""
    fake = FakeProxmoxRunner()
    code = psr.main(["--no-reboot"], run=fake, sleep=lambda _s: None, geteuid=lambda: 1000)
    assert code == 0
    assert ["sync"] in fake.calls
    assert ["systemctl", "reboot"] not in fake.calls
    assert ["reboot", "-f"] not in fake.calls


def test_local_mode_requires_root_unless_dry_run(capsys):
    """Non-root live runs fail cleanly in --local mode."""
    fake = FakeProxmoxRunner()
    code = psr.main(["--local"], run=fake, sleep=lambda _s: None, geteuid=lambda: 1000)
    assert code == 1
    assert "Must run as root" in capsys.readouterr().err


def test_ssh_runner_uses_multiplexed_control_master_and_closes():
    """SshRunner wraps commands with ControlMaster options and tears down cleanly."""
    recorded: List[List[str]] = []

    def fake_local(argv: Sequence[str], timeout: int) -> Tuple[int, str]:
        recorded.append(list(argv))
        return 0, "ok"

    runner = psr.SshRunner("root@192.168.0.6", ssh_key="/tmp/k", control_path="/tmp/c.sock", base_run=fake_local)
    code, out = runner(["pct", "shutdown", "141", "--timeout", "120"], 135)
    assert code == 0 and out == "ok"
    assert recorded[0][:2] == ["ssh", "-o"]
    assert "ControlMaster=auto" in recorded[0]
    assert "ControlPath=/tmp/c.sock" in recorded[0]
    assert "-i" in recorded[0] and "/tmp/k" in recorded[0]
    assert recorded[0][-1] == "pct shutdown 141 --timeout 120"

    runner.close()
    assert recorded[1] == ["ssh", "-O", "exit", "-o", "ControlPath=/tmp/c.sock", "root@192.168.0.6"]
