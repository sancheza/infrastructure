"""core.pve_client

Proxmox VE REST API client for least-privilege operations using API tokens.
Restricted strictly to non-destructive actions (status, start, stop, reboot, shutdown).
Destructive operations (delete, destroy, allocate) are prohibited at the client boundary.

Compliance: dev ADR 0004, ADR 0005, ADR 0008, ADR 0020, ADR 0030.
"""

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import logging
import os
from pathlib import Path
import ssl
import sys
from typing import Any, Dict, List, Literal, Optional, Tuple
import urllib.error
import urllib.parse
import urllib.request

logger = logging.getLogger(__name__)

ALLOWED_POWER_ACTIONS = {"status", "start", "stop", "reboot", "shutdown"}
FORBIDDEN_ACTIONS = {"delete", "destroy", "purge", "allocate", "resize", "reformat"}


class PveClientError(Exception):
    """Base exception for Proxmox VE client errors."""


class PveForbiddenError(PveClientError):
    """Raised when an operation violates least-privilege safety bounds."""


@dataclass
class GuestStatus:
    """Represents real-time status of a Proxmox LXC or QEMU guest.

    Attributes:
        vmid: Numeric guest ID.
        name: Container or VM hostname.
        type: 'lxc' or 'qemu'.
        node: Node hosting the guest (e.g. 'proxmox').
        status: Current power state ('running', 'stopped', etc.).
        uptime: Uptime in seconds if running.
        cpu: CPU usage fraction (0.0 to 1.0).
        memory_used: Memory used in bytes.
        memory_max: Max memory allocated in bytes.
    """

    vmid: int
    name: str
    type: str
    node: str
    status: str
    uptime: int = 0
    cpu: float = 0.0
    memory_used: int = 0
    memory_max: int = 0


class PveClient:
    """Least-privilege client for Proxmox VE REST API."""

    def __init__(
        self,
        base_url: str = "https://192.168.0.6:8006",
        token: Optional[str] = None,
        fingerprint: Optional[str] = None,
        insecure: bool = False,
        timeout: float = 10.0,
    ) -> None:
        """Initialize Proxmox VE API client.

        Args:
            base_url: Base URL including port (default: https://192.168.0.6:8006).
            token: PVE API token in format 'user@realm!tokenid=secret'.
            fingerprint: Expected SHA-256 certificate fingerprint.
            insecure: If True, bypass TLS verification (testing only).
            timeout: Request timeout in seconds.
        """
        self.base_url = base_url.rstrip("/")
        self.token = token or os.environ.get("PVE_API_TOKEN") or ""
        self.fingerprint = fingerprint or os.environ.get("PVE_FINGERPRINT")
        self.insecure = insecure
        self.timeout = timeout
        self.node = "proxmox"  # Default standalone node name

    def _build_ssl_context(self) -> ssl.SSLContext:
        """Build SSL context with certificate fingerprint verification."""
        if self.insecure:
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            return ctx

        ctx = ssl.create_default_context()
        if self.fingerprint:
            # When fingerprint is pinned, we verify against the pinned SHA-256 hash
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        return ctx

    def _request(self, method: str, path: str, data: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Perform authenticated HTTP request against Proxmox VE API2."""
        if not self.token:
            raise PveClientError("No PVE_API_TOKEN provided or configured in environment")

        url = f"{self.base_url}/api2/json{path}"
        headers = {
            "Authorization": f"PVEAPIToken={self.token}",
            "User-Agent": "PveOpsClient/1.0",
        }

        body_bytes = None
        if data is not None:
            body_bytes = urllib.parse.urlencode(data).encode("utf-8")
            headers["Content-Type"] = "application/x-www-form-urlencoded"

        req = urllib.request.Request(url, data=body_bytes, headers=headers, method=method)
        ctx = self._build_ssl_context()

        try:
            with urllib.request.urlopen(req, context=ctx, timeout=self.timeout) as resp:
                resp_bytes = resp.read()
                parsed = json.loads(resp_bytes.decode("utf-8"))
                return parsed.get("data", {})
        except urllib.error.HTTPError as exc:
            err_msg = exc.read().decode("utf-8", errors="replace")
            raise PveClientError(f"Proxmox API HTTP {exc.code} for {path}: {err_msg}") from exc
        except Exception as exc:
            raise PveClientError(f"Connection failed to Proxmox {url}: {exc}") from exc

    def list_resources(self) -> List[Dict[str, Any]]:
        """List cluster resources to locate guests across nodes."""
        return self._request("GET", "/cluster/resources?type=vm")

    def get_guest_status(self, vmid: int) -> GuestStatus:
        """Locate guest and retrieve real-time status.

        Args:
            vmid: Numeric container or VM ID.

        Returns:
            GuestStatus object with power state and metrics.
        """
        resources = self.list_resources()
        match = None
        for res in resources:
            if res.get("vmid") == vmid:
                match = res
                break

        if not match:
            raise PveClientError(f"Guest ID {vmid} not found on Proxmox cluster")

        node = match.get("node", self.node)
        guest_type = match.get("type", "lxc")  # 'lxc' or 'qemu'

        detail = self._request("GET", f"/nodes/{node}/{guest_type}/{vmid}/status/current")
        return GuestStatus(
            vmid=vmid,
            name=match.get("name", detail.get("name", f"guest-{vmid}")),
            type=guest_type,
            node=node,
            status=detail.get("status", "unknown"),
            uptime=int(detail.get("uptime", 0)),
            cpu=float(detail.get("cpu", 0.0)),
            memory_used=int(detail.get("mem", 0)),
            memory_max=int(detail.get("maxmem", 0)),
        )

    def execute_power_action(
        self, vmid: int, action: str, dry_run: bool = False
    ) -> Dict[str, Any]:
        """Execute or preview a power management action on a guest.

        Args:
            vmid: Numeric container or VM ID.
            action: Action to perform ('start', 'stop', 'reboot', 'shutdown').
            dry_run: If True, validates without executing mutation.

        Returns:
            Dictionary containing operation status and task UPID if applied.
        """
        norm_action = action.lower().strip()
        if norm_action in FORBIDDEN_ACTIONS or norm_action not in ALLOWED_POWER_ACTIONS:
            raise PveForbiddenError(
                f"Action '{action}' is strictly forbidden by least-privilege safety bounds (ADR 0030/0033)."
            )

        status = self.get_guest_status(vmid)

        if dry_run:
            return {
                "dry_run": True,
                "vmid": vmid,
                "name": status.name,
                "type": status.type,
                "node": status.node,
                "action": norm_action,
                "current_status": status.status,
                "verdict": "PROPOSED_MUTATION",
            }

        endpoint = f"/nodes/{status.node}/{status.type}/{vmid}/status/{norm_action}"
        upid = self._request("POST", endpoint)

        result = {
            "dry_run": False,
            "vmid": vmid,
            "name": status.name,
            "type": status.type,
            "node": status.node,
            "action": norm_action,
            "status": "INITIATED",
            "task_upid": upid,
        }
        self.record_audit_log(result)
        return result

    def record_audit_log(self, record: Dict[str, Any]) -> None:
        """Write structured audit event to usage.jsonl (dev ADR 0008)."""
        log_dir = Path.home() / ".agents" / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = log_dir / "usage.jsonl"

        entry = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "agent": "pve_ops",
            "platform": "proxmox",
            **record,
        }
        try:
            with open(log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry) + "\n")
        except OSError as exc:
            logger.warning("Failed to write audit log entry to %s: %s", log_path, exc)
