#!/usr/bin/env python3
"""scripts/proxmox_safe_reboot.py

Safely shuts down all running QEMU VMs and LXC containers on a Proxmox VE host,
flushes filesystems, and reboots the hypervisor.

By default, runs from a workstation over SSH against `--host` (default:
`root@192.168.0.6`) using an SSH ControlMaster multiplexed socket so all
commands reuse one connection (crucial if `pam_systemd` on the host is slow or
timing out). Pass `--local` to run directly on the Proxmox host as root.

If host PID 1 (systemd) is frozen and refuses D-Bus reboot requests, the script
verifies that zero guests remain running, flushes disks with `sync`, and falls
back to `reboot -f` (unless `--no-force-reboot` is passed).

Usage:
    proxmox_safe_reboot.py --dry-run
    proxmox_safe_reboot.py
    proxmox_safe_reboot.py --host root@192.168.0.6 --timeout 180
    proxmox_safe_reboot.py --local --no-reboot

Compliance: dev ADR 0004, ADR 0005, ADR 0020.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import time
from typing import Callable, List, Optional, Sequence, Tuple

VERSION = "1.1.0"
DEFAULT_HOST = "root@192.168.0.6"
DEFAULT_TIMEOUT = 120

COLOR_GREEN = "\033[32m"
COLOR_AMBER = "\033[38;5;214m"
COLOR_RED = "\033[31m"
COLOR_RESET = "\033[0m"

Runner = Callable[[Sequence[str], int], Tuple[int, str]]
Sleeper = Callable[[float], None]


@dataclass(frozen=True)
class Guest:
    """Represents a running Proxmox VM or LXC container.

    Attributes:
        kind: "vm" (QEMU) or "ct" (LXC).
        vmid: Numeric guest identifier.
        name: Guest name.
    """

    kind: str
    vmid: int
    name: str


def log_info(msg: str) -> None:
    """Print INFO message to stdout (ADR 0020)."""
    prefix = f"{'INFO':<8}"
    if sys.stdout.isatty():
        prefix = f"{COLOR_GREEN}{prefix}{COLOR_RESET}"
    print(f"{prefix} {msg}", flush=True)


def log_warn(msg: str) -> None:
    """Print WARNING message to stdout (ADR 0020)."""
    prefix = f"{'WARNING':<8}"
    if sys.stdout.isatty():
        prefix = f"{COLOR_AMBER}{prefix}{COLOR_RESET}"
    print(f"{prefix} {msg}", flush=True)


def log_error(msg: str) -> None:
    """Print ERROR message to stderr (ADR 0020)."""
    prefix = f"{'ERROR':<8}"
    if sys.stderr.isatty():
        prefix = f"{COLOR_RED}{prefix}{COLOR_RESET}"
    print(f"{prefix} {msg}", file=sys.stderr, flush=True)


def local_runner(argv: Sequence[str], timeout: int) -> Tuple[int, str]:
    """Run a local command with a timeout.

    Args:
        argv: Command and arguments.
        timeout: Timeout in seconds.

    Returns:
        (exit_code, combined_output); 124 on timeout, 127 if binary missing.
    """
    try:
        done = subprocess.run(
            list(argv),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return 124, "timed out"
    except FileNotFoundError as exc:
        return 127, str(exc)
    return done.returncode, (done.stdout + done.stderr).strip()


class SshRunner:
    """Executes Proxmox commands over a multiplexed SSH connection."""

    def __init__(
        self,
        host: str,
        ssh_key: Optional[str] = None,
        control_path: Optional[str] = None,
        base_run: Runner = local_runner,
    ) -> None:
        """Initialize the SSH runner.

        Args:
            host: SSH destination (`user@host`).
            ssh_key: Optional path to private key.
            control_path: Optional ControlPath socket template.
            base_run: Underlying local command runner.
        """
        self.host = host
        self.ssh_key = ssh_key
        self._temp_dir: Optional[tempfile.TemporaryDirectory[str]] = None
        if control_path:
            self.control_path = control_path
        else:
            self._temp_dir = tempfile.TemporaryDirectory(prefix="pve-reboot-")
            self.control_path = str(Path(self._temp_dir.name) / "ctrl.sock")
        self.base_run = base_run

    def _ssh_prefix(self) -> List[str]:
        cmd = [
            "ssh",
            "-o", "BatchMode=yes",
            "-o", "ConnectTimeout=10",
            "-o", "ControlMaster=auto",
            "-o", f"ControlPath={self.control_path}",
            "-o", "ControlPersist=300",
        ]
        if self.ssh_key:
            cmd.extend(["-i", self.ssh_key])
        cmd.append(self.host)
        return cmd

    def __call__(self, argv: Sequence[str], timeout: int) -> Tuple[int, str]:
        """Run a remote command via SSH over the multiplexed control socket."""
        remote_cmd = " ".join(shlex.quote(arg) for arg in argv)
        # Allow extra headroom on the first multiplexed handshake (e.g., slow pam_systemd).
        return self.base_run(self._ssh_prefix() + [remote_cmd], max(timeout, 45))

    def close(self) -> None:
        """Close the multiplexed SSH control master if open."""
        self.base_run(
            ["ssh", "-O", "exit", "-o", f"ControlPath={self.control_path}", self.host],
            5,
        )
        if self._temp_dir is not None:
            self._temp_dir.cleanup()
            self._temp_dir = None


def parse_qm_list(text: str) -> List[Guest]:
    """Parse running QEMU VMs from `qm list` output.

    Args:
        text: Output of `qm list`.

    Returns:
        List of running VM Guest records.
    """
    running: List[Guest] = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 3 and parts[0].isdigit() and parts[2] == "running":
            running.append(Guest("vm", int(parts[0]), parts[1]))
    return running


def parse_pct_list(text: str) -> List[Guest]:
    """Parse running LXC containers from `pct list` output.

    Args:
        text: Output of `pct list`.

    Returns:
        List of running CT Guest records.
    """
    running: List[Guest] = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 3 and parts[0].isdigit() and parts[1] == "running":
            running.append(Guest("ct", int(parts[0]), parts[-1]))
    return running


def list_running_guests(run: Runner) -> List[Guest]:
    """Return all currently running QEMU VMs and LXC containers.

    Args:
        run: Command runner.

    Returns:
        Sorted list of running guests.

    Raises:
        RuntimeError: If `qm list` or `pct list` fails unexpectedly.
    """
    guests: List[Guest] = []
    code_qm, out_qm = run(["qm", "list"], 15)
    if code_qm == 0:
        guests.extend(parse_qm_list(out_qm))
    elif code_qm != 127:
        raise RuntimeError(f"qm list failed (exit {code_qm}): {out_qm}")

    code_pct, out_pct = run(["pct", "list"], 15)
    if code_pct == 0:
        guests.extend(parse_pct_list(out_pct))
    elif code_pct != 127:
        raise RuntimeError(f"pct list failed (exit {code_pct}): {out_pct}")

    return sorted(guests, key=lambda g: (g.kind, g.vmid))


def _shutdown_one(run: Runner, guest: Guest, timeout: int, force: bool = False) -> Tuple[Guest, int, str]:
    """Shut down or force-stop a single guest."""
    tool = "qm" if guest.kind == "vm" else "pct"
    if force:
        argv = [tool, "stop", str(guest.vmid)]
        cmd_timeout = 30
    else:
        argv = [tool, "shutdown", str(guest.vmid), "--timeout", str(timeout)]
        cmd_timeout = timeout + 15
    code, out = run(argv, cmd_timeout)
    return guest, code, out


def shutdown_guests(
    run: Runner,
    guests: Sequence[Guest],
    timeout: int,
    stop_on_timeout: bool,
    dry_run: bool,
) -> bool:
    """Gracefully shut down all listed guests in parallel.

    Args:
        run: Command runner.
        guests: Running guests to stop.
        timeout: Per-guest graceful shutdown timeout in seconds.
        stop_on_timeout: If True, run `qm/pct stop` for guests still running.
        dry_run: When True, log planned commands without executing them.

    Returns:
        True when all guests are confirmed stopped, False otherwise.
    """
    if not guests:
        log_info("No running VMs or containers found.")
        return True

    for guest in guests:
        tool = "qm" if guest.kind == "vm" else "pct"
        if dry_run:
            log_info(f"[DRY-RUN] Would run: {tool} shutdown {guest.vmid} ({guest.name}) --timeout {timeout}")
        else:
            log_info(f"Shutting down {guest.kind.upper()} {guest.vmid} ({guest.name})...")

    if dry_run:
        return True

    with ThreadPoolExecutor(max_workers=min(8, len(guests))) as pool:
        futures = [pool.submit(_shutdown_one, run, g, timeout, False) for g in guests]
        for fut in as_completed(futures):
            guest, code, out = fut.result()
            if code != 0:
                log_warn(
                    f"Graceful shutdown returned exit {code} for {guest.kind.upper()} "
                    f"{guest.vmid} ({guest.name}): {out[:120]}"
                )

    remaining = list_running_guests(run)
    if remaining and stop_on_timeout:
        log_warn(f"{len(remaining)} guest(s) still running after timeout; issuing hard stop...")
        with ThreadPoolExecutor(max_workers=min(8, len(remaining))) as pool:
            futures = [pool.submit(_shutdown_one, run, g, timeout, True) for g in remaining]
            for fut in as_completed(futures):
                guest, code, out = fut.result()
                if code != 0:
                    log_error(f"Force stop failed for {guest.kind.upper()} {guest.vmid}: {out[:120]}")
        remaining = list_running_guests(run)

    if remaining:
        names = ", ".join(f"{g.kind.upper()} {g.vmid} ({g.name})" for g in remaining)
        log_error(f"Aborting: guest(s) still running: {names}")
        return False

    log_info("All VMs and containers are stopped.")
    return True


def flush_filesystems(run: Runner, dry_run: bool, sleep: Sleeper) -> bool:
    """Flush OS and ZFS buffers to disk before reboot.

    Args:
        run: Command runner.
        dry_run: Skip execution when True.
        sleep: Sleep callable.

    Returns:
        True on success.
    """
    if dry_run:
        log_info("[DRY-RUN] Would flush filesystems (`sync` and `zpool sync` if present).")
        return True

    log_info("Flushing filesystems to disk (`sync`)...")
    code, out = run(["sync"], 30)
    if code != 0:
        log_error(f"sync failed (exit {code}): {out}")
        return False

    zcode, zout = run(["zpool", "sync"], 30)
    if zcode not in (0, 127):
        log_warn(f"zpool sync returned exit {zcode}: {zout[:120]}")

    sleep(1.0)
    return True


def is_systemd_responsive(run: Runner) -> bool:
    """Return True if host PID 1 systemd answers D-Bus within 5 seconds."""
    code, out = run(["systemctl", "is-system-running"], 5)
    if code == 124:
        return False
    lower = out.lower()
    if "timed out" in lower or "org.freedesktop.systemd1" in lower:
        return False
    return True


def reboot_host(run: Runner, dry_run: bool, allow_force_if_frozen: bool) -> int:
    """Reboot the Proxmox host cleanly, or with `reboot -f` if PID 1 is frozen.

    Args:
        run: Command runner.
        dry_run: Preview without rebooting.
        allow_force_if_frozen: Fall back to `reboot -f` if systemd D-Bus hangs.

    Returns:
        0 on success, 1 on failure.
    """
    responsive = is_systemd_responsive(run)
    if dry_run:
        method = "systemctl reboot" if responsive else "reboot -f (PID 1 unresponsive)"
        log_info(f"[DRY-RUN] Would reboot host via `{method}`.")
        return 0

    if responsive:
        log_info("Rebooting host via `systemctl reboot`...")
        code, out = run(["systemctl", "reboot"], 15)
        if code == 0:
            return 0
        # SSH disconnects cleanly (exit 255) if `systemctl reboot` already kicked off reboot
        if "closed by remote host" in out.lower():
            return 0
        log_warn(f"`systemctl reboot` failed (exit {code}): {out[:120]}")
        if not allow_force_if_frozen:
            return 1

    if not allow_force_if_frozen:
        log_error("Host systemd PID 1 is unresponsive and --no-force-reboot is set; aborting reboot.")
        return 1

    log_warn("Host systemd PID 1 is unresponsive; triggering kernel reboot via `reboot -f`...")
    code, out = run(["reboot", "-f"], 10)
    # Over SSH, `reboot -f` immediately drops the connection (exit 255) as the kernel resets.
    if code == 0 or (code == 255 and "closed by remote host" in out.lower()):
        log_info("Host reboot initiated.")
        return 0
    if code != 0:
        log_error(f"`reboot -f` failed (exit {code}): {out}")
        return 1
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Build CLI argument parser (ADR 0005)."""
    parser = argparse.ArgumentParser(
        description="Safely shut down all Proxmox VMs and LXCs, flush disks, and reboot the host.",
        epilog=(
            "Examples:\n"
            "  %(prog)s --dry-run\n"
            "  %(prog)s\n"
            "  %(prog)s --host root@192.168.0.6 --timeout 180\n"
            "  %(prog)s --local --no-reboot"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("-v", "--version", action="version", version=f"%(prog)s {VERSION}")
    parser.add_argument(
        "--host",
        default=DEFAULT_HOST,
        help=f"SSH target for the Proxmox host (default: {DEFAULT_HOST}; ignored with --local)",
    )
    parser.add_argument(
        "-i",
        "--ssh-key",
        default=None,
        help="Optional SSH private key path",
    )
    parser.add_argument(
        "--local",
        action="store_true",
        help="Run directly on the Proxmox host instead of over SSH",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=DEFAULT_TIMEOUT,
        help=f"Seconds to wait per guest for graceful shutdown (default: {DEFAULT_TIMEOUT})",
    )
    parser.add_argument(
        "--stop-on-timeout",
        action="store_true",
        help="Force-stop (`qm/pct stop`) any guest still running after --timeout",
    )
    parser.add_argument(
        "--no-reboot",
        action="store_true",
        help="Shut down all guests and flush disks, then exit without rebooting",
    )
    parser.add_argument(
        "--no-force-reboot",
        action="store_true",
        help="Do not fall back to `reboot -f` when PID 1 systemd is unresponsive",
    )
    parser.add_argument(
        "-n",
        "--dry-run",
        action="store_true",
        help="Preview running guests and planned actions without stopping anything or rebooting",
    )
    return parser


def main(
    argv: Optional[Sequence[str]] = None,
    run: Optional[Runner] = None,
    sleep: Sleeper = time.sleep,
    geteuid: Callable[[], int] = os.geteuid,
) -> int:
    """CLI entry point.

    Args:
        argv: Command-line arguments.
        run: Command runner (injected in tests; defaults to SSH or local).
        sleep: Sleep callable (injected in tests).
        geteuid: Effective UID lookup (injected in tests).

    Returns:
        Exit status (0 on success, 1 on failure).
    """
    args = build_parser().parse_args(argv)
    if args.timeout < 1:
        log_error("--timeout must be at least 1 second.")
        return 1

    if args.local and not args.dry_run and geteuid() != 0:
        log_error("Must run as root when using --local (or use --dry-run).")
        return 1

    ssh_runner: Optional[SshRunner] = None
    active_run: Runner
    if run is not None:
        active_run = run
    elif args.local:
        active_run = local_runner
    else:
        ssh_runner = SshRunner(args.host, ssh_key=args.ssh_key)
        active_run = ssh_runner

    try:
        try:
            running = list_running_guests(active_run)
        except RuntimeError as exc:
            log_error(str(exc))
            return 1

        if not shutdown_guests(active_run, running, args.timeout, args.stop_on_timeout, args.dry_run):
            return 1

        if not flush_filesystems(active_run, args.dry_run, sleep):
            return 1

        if args.no_reboot:
            log_info("All guests stopped and disks flushed (--no-reboot set).")
            return 0

        return reboot_host(active_run, args.dry_run, allow_force_if_frozen=not args.no_force_reboot)
    finally:
        if ssh_runner is not None:
            ssh_runner.close()


if __name__ == "__main__":
    sys.exit(main())
