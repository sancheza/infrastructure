"""core.kuma_client

Client module for headless communication with Uptime Kuma.
Implements Engine.IO v4 / Socket.IO protocol over HTTP long-polling
to inspect monitor state, heartbeat records, and incident status
without requiring a full browser or GUI.

Compliance: dev ADR 0004, ADR 0005, ADR 0020.
"""

from dataclasses import dataclass
import json
import logging
import os
import re
import sys
import time
from typing import Any, Dict, List, Optional, Tuple
import urllib.error
import urllib.parse
import urllib.request

logger = logging.getLogger(__name__)


@dataclass
class Monitor:
    """Represents a single Uptime Kuma monitor.

    Attributes:
        id: Monitor unique identifier.
        name: Human-readable monitor name.
        type: Monitor type (http, ping, port, push, etc.).
        active: True if monitoring is active.
        status: Current health status (1 = UP, 0 = DOWN, 2 = PENDING, 3 = MAINTENANCE).
        target: Target URL, hostname, or IP.
        interval: Check interval in seconds.
        ping: Most recent response time in milliseconds.
    """

    id: int
    name: str
    type: str
    active: bool
    status: Optional[int]
    target: Optional[str]
    interval: int
    ping: Optional[float] = None

    @property
    def status_label(self) -> str:
        """Return human-readable status label."""
        if not self.active:
            return "PAUSED"
        if self.status == 1:
            return "UP"
        if self.status == 0:
            return "DOWN"
        if self.status == 2:
            return "PENDING"
        if self.status == 3:
            return "MAINTENANCE"
        return "UNKNOWN"


class KumaClientError(Exception):
    """Base exception for Uptime Kuma client errors."""


class KumaClient:
    """Headless client for Uptime Kuma."""

    def __init__(self, base_url: str = "http://192.168.0.23:3001", timeout: float = 10.0) -> None:
        """Initialize Uptime Kuma client.

        Args:
            base_url: Base URL of the Uptime Kuma instance.
            timeout: Network request timeout in seconds.
        """
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.sid: Optional[str] = None
        self.monitors: Dict[int, Monitor] = {}
        self.heartbeats: Dict[int, List[Dict[str, Any]]] = {}

    def _http_get(self, path: str, params: Optional[Dict[str, str]] = None) -> Tuple[int, str]:
        """Perform HTTP GET request."""
        url = f"{self.base_url}{path}"
        if params:
            url += f"?{urllib.parse.urlencode(params)}"
        req = urllib.request.Request(url, headers={"User-Agent": "KumaHeadlessClient/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return resp.status, resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8", errors="replace")
        except Exception as exc:
            raise KumaClientError(f"HTTP GET failed to {url}: {exc}") from exc

    def _http_post(self, path: str, body: str, params: Optional[Dict[str, str]] = None) -> Tuple[int, str]:
        """Perform HTTP POST request."""
        url = f"{self.base_url}{path}"
        if params:
            url += f"?{urllib.parse.urlencode(params)}"
        req = urllib.request.Request(
            url,
            data=body.encode("utf-8"),
            headers={"Content-Type": "text/plain;charset=UTF-8", "User-Agent": "KumaHeadlessClient/1.0"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return resp.status, resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8", errors="replace")
        except Exception as exc:
            raise KumaClientError(f"HTTP POST failed to {url}: {exc}") from exc

    def check_health(self) -> Dict[str, Any]:
        """Check server liveness and socket.io reachability.

        Returns:
            Dictionary with server metadata and pingInterval.
        """
        code, body = self._http_get("/socket.io/", {"EIO": "4", "transport": "polling"})
        if code != 200 or not body.startswith("0"):
            raise KumaClientError(f"Failed to handshake with Uptime Kuma socket.io (HTTP {code}): {body[:100]}")
        try:
            payload = json.loads(body[1:])
            self.sid = payload.get("sid")
            return payload
        except json.JSONDecodeError as exc:
            raise KumaClientError(f"Invalid handshake payload from server: {body[:100]}") from exc

    def authenticate_and_fetch(
        self, username: Optional[str] = None, password: Optional[str] = None, token: Optional[str] = None
    ) -> Dict[int, Monitor]:
        """Connect via Socket.IO polling, authenticate, and collect monitor state.

        Args:
            username: Admin username.
            password: Admin password.
            token: Optional 2FA token.

        Returns:
            Dictionary mapping monitor ID to Monitor dataclass.
        """
        handshake = self.check_health()
        sid = handshake.get("sid")
        if not sid:
            raise KumaClientError("No session ID returned in handshake")

        # Socket.IO Connect packet: "40"
        self._http_post("/socket.io/", "40", {"EIO": "4", "transport": "polling", "sid": sid})
        time.sleep(0.1)

        # Poll connect confirmation
        self._http_get("/socket.io/", {"EIO": "4", "transport": "polling", "sid": sid})

        # Send Login packet: 42["login", {...}]
        login_payload = {
            "username": username or "",
            "password": password or "",
            "token": token or "",
        }
        msg = "42" + json.dumps(["login", login_payload])
        self._http_post("/socket.io/", msg, {"EIO": "4", "transport": "polling", "sid": sid})

        # Poll messages for monitorList and heartbeatList
        start_time = time.time()
        monitors_raw: Dict[str, Any] = {}
        heartbeats_raw: Dict[str, Any] = {}

        while time.time() - start_time < 5.0:
            code, resp_body = self._http_get("/socket.io/", {"EIO": "4", "transport": "polling", "sid": sid})
            if code != 200 or not resp_body:
                time.sleep(0.2)
                continue

            for packet in self._parse_packets(resp_body):
                if packet.startswith("42"):
                    try:
                        event_data = json.loads(packet[2:])
                        event_name = event_data[0]
                        payload = event_data[1] if len(event_data) > 1 else None

                        if event_name == "monitorList" and isinstance(payload, dict):
                            monitors_raw = payload
                        elif event_name == "heartbeatList" and isinstance(payload, dict):
                            heartbeats_raw = payload
                        elif event_name == "connect_error":
                            raise KumaClientError(f"Login failed: {payload}")
                    except (json.JSONDecodeError, IndexError):
                        continue

            if monitors_raw:
                break
            time.sleep(0.2)

        # Assemble Monitor objects
        self.monitors = {}
        for mid_str, mdata in monitors_raw.items():
            try:
                mid = int(mid_str)
                # Find latest heartbeat ping and status
                latest_hb = None
                hb_list = heartbeats_raw.get(str(mid)) or heartbeats_raw.get(mid) or []
                if hb_list:
                    latest_hb = hb_list[-1]

                status_val = latest_hb.get("status") if latest_hb else (1 if mdata.get("active") else 0)
                ping_val = latest_hb.get("ping") if latest_hb else None

                self.monitors[mid] = Monitor(
                    id=mid,
                    name=mdata.get("name", f"monitor-{mid}"),
                    type=mdata.get("type", "unknown"),
                    active=bool(mdata.get("active", True)),
                    status=status_val,
                    target=mdata.get("url") or mdata.get("hostname"),
                    interval=mdata.get("interval", 60),
                    ping=ping_val,
                )
            except (ValueError, TypeError):
                continue

        return self.monitors

    def _parse_packets(self, raw_body: str) -> List[str]:
        """Extract individual Engine.IO packets from a polling payload."""
        packets = []
        # In Engine.IO v4, packets may be separated by record separator \x1e (0x1E)
        if "\x1e" in raw_body:
            for part in raw_body.split("\x1e"):
                if part.strip():
                    packets.append(part.strip())
        else:
            packets.append(raw_body.strip())
        return packets

    def get_incidents(self) -> List[Monitor]:
        """Return monitors that are currently down or failing."""
        return [m for m in self.monitors.values() if m.active and m.status == 0]
