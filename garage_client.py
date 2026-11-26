"""garage_client.py

HTTP client for the Garage admin API v2 (Garage 2.0.0 or later).

The client separates read endpoints from write endpoints. A write request needs
`allow_writes=True`; without it the client raises `WriteBlocked` before any network
call. In dry-run mode a write request returns a `DryRun` result and sends nothing.
Tokens are never placed in messages, logs, or exceptions.

Standard library only, so the TUI can import it without third-party packages.
"""

import dataclasses
import datetime
import json
import os
import re
import socket
import stat
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional

BINARY_UNITS = {"B": 1, "K": 1024, "KB": 1000, "KIB": 1024, "M": 1024 ** 2,
                "MB": 1000 ** 2, "MIB": 1024 ** 2, "G": 1024 ** 3,
                "GB": 1000 ** 3, "GIB": 1024 ** 3, "T": 1024 ** 4,
                "TB": 1000 ** 4, "TIB": 1024 ** 4}


class GarageError(Exception):
    """Base class for every error the client raises."""


class GarageConnectionError(GarageError):
    """The admin API could not be reached or did not answer in time."""


class GarageApiError(GarageError):
    """The admin API answered with an error status.

    Attributes:
        status: HTTP status code.
    """

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


class WriteBlocked(GarageError):
    """A write request was attempted without `--allow-writes`."""


class TokenFileError(GarageError):
    """A token file is missing, empty, or readable by other users."""


@dataclasses.dataclass(frozen=True)
class Endpoint:
    """One admin API operation.

    Attributes:
        name: Operation name, also the token scope name.
        method: HTTP method.
        path: URL path.
        write: True when the operation changes the cluster.
        node: True when the operation needs a `node` query parameter and is
            served through the cluster RPC, which can be slow under load.
    """

    name: str
    method: str
    path: str
    write: bool = False
    node: bool = False


def _ep(name: str, method: str, write: bool = False,
        node: bool = False) -> Endpoint:
    return Endpoint(name, method, f"/v2/{name}", write, node)


ENDPOINTS: Dict[str, Endpoint] = {e.name: e for e in [
    _ep("GetClusterStatus", "GET"),
    _ep("GetClusterHealth", "GET"),
    _ep("GetClusterStatistics", "GET"),
    _ep("GetClusterLayout", "GET"),
    _ep("GetClusterLayoutHistory", "GET"),
    _ep("PreviewClusterLayoutChanges", "POST"),
    _ep("ListBucketsInfo", "GET"),
    _ep("GetBucketInfo", "GET"),
    _ep("ListKeysInfo", "GET"),
    _ep("GetCurrentAdminTokenInfo", "GET"),
    _ep("GetNodeInfo", "GET", node=True),
    _ep("ListWorkers", "POST", node=True),
    _ep("ListBlockErrors", "GET", node=True),
    _ep("CreateBucket", "POST", write=True),
    _ep("UpdateBucket", "POST", write=True),
    _ep("DeleteBucket", "POST", write=True),
    _ep("AddBucketAlias", "POST", write=True),
    _ep("RemoveBucketAlias", "POST", write=True),
    _ep("CreateKey", "POST", write=True),
    _ep("UpdateKey", "POST", write=True),
    _ep("DeleteKey", "POST", write=True),
    _ep("AllowBucketKey", "POST", write=True),
    _ep("DenyBucketKey", "POST", write=True),
    _ep("UpdateClusterLayout", "POST", write=True),
    _ep("ApplyClusterLayout", "POST", write=True),
    _ep("RevertClusterLayout", "POST", write=True),
]}

READ_SCOPE: List[str] = [n for n, e in ENDPOINTS.items() if not e.write]
WRITE_SCOPE: List[str] = [n for n, e in ENDPOINTS.items() if e.write]


@dataclasses.dataclass
class DryRun:
    """What a write request would have sent.

    Attributes:
        method: HTTP method.
        path: URL path with its query string.
        body: Request body, or None.
    """

    method: str
    path: str
    body: Optional[Dict[str, Any]]

    def describe(self) -> str:
        """Returns the request as readable text."""
        text = f"{self.method} {self.path}"
        if self.body is not None:
            text += "\n" + json.dumps(self.body, indent=2, sort_keys=True)
        return text


def load_token(path: str) -> str:
    """Reads a token from a file that only its owner can read.

    Args:
        path: Token file path.

    Returns:
        The token without surrounding whitespace.

    Raises:
        TokenFileError: The file is missing, empty, or readable by group or others.
    """
    try:
        mode = os.stat(path).st_mode
    except OSError as error:
        raise TokenFileError(f"Cannot read token file {path}: "
                             f"{error.strerror}.") from error
    if mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise TokenFileError(
            f"Token file {path} is readable by other users. "
            f"Run: chmod 600 {path}")
    with open(path, encoding="utf-8") as handle:
        token = handle.readline().strip()
    if not token:
        raise TokenFileError(f"Token file {path} is empty.")
    return token


def parse_size(text: str) -> Optional[int]:
    """Parses a size such as `500`, `10G` or `1.5TiB` into bytes.

    Args:
        text: Size text. An empty string means no limit.

    Returns:
        The size in bytes, or None for an empty string.

    Raises:
        ValueError: The text is not a size.
    """
    text = text.strip()
    if not text:
        return None
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([A-Za-z]*)", text)
    unit = match.group(2).upper() if match else ""
    if not match or (unit and unit not in BINARY_UNITS):
        raise ValueError(f"'{text}' is not a size (examples: 500, 10G, 1.5TB)")
    return int(float(match.group(1)) * BINARY_UNITS.get(unit, 1))


def human_bytes(value: Optional[float]) -> str:
    """Formats a byte count with a binary unit.

    Args:
        value: Bytes, or None.

    Returns:
        Text such as `6.4 TiB`, or `-` for None.
    """
    if value is None:
        return "-"
    size = float(value)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB", "PiB"):
        if abs(size) < 1024 or unit == "PiB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} PiB"


def human_age(seconds: Optional[float]) -> str:
    """Formats a duration in seconds.

    Args:
        seconds: Duration, or None.

    Returns:
        Text such as `45s`, `12m` or `3h`, or `-` for None.
    """
    if seconds is None:
        return "-"
    seconds = int(seconds)
    if seconds < 90:
        return f"{seconds}s"
    if seconds < 5400:
        return f"{round(seconds / 60)}m"
    if seconds < 172800:
        return f"{round(seconds / 3600)}h"
    return f"{round(seconds / 86400)}d"


class GarageClient:
    """Client for the Garage admin API v2.

    Attributes:
        url: Base URL of the admin API.
        allow_writes: True when write endpoints may be called.
        dry_run: True when write endpoints return a `DryRun` and send nothing.
    """

    def __init__(self, url: str, read_token: str,
                 write_token: Optional[str] = None, timeout: float = 5.0,
                 node_timeout: float = 30.0, allow_writes: bool = False,
                 dry_run: bool = False, audit_path: Optional[str] = None,
                 debug_path: Optional[str] = None) -> None:
        """Creates a client.

        Args:
            url: Admin API base URL, for example `http://127.0.0.1:3903`.
            read_token: Token used for read requests.
            write_token: Token used for write requests; defaults to the read token.
            timeout: Seconds to wait for an ordinary read request.
            node_timeout: Seconds to wait for a request served through the
                cluster RPC, and for every write.
            allow_writes: Permit write endpoints.
            dry_run: Return a `DryRun` for writes instead of sending them.
            audit_path: File that receives one line per write.
            debug_path: File that receives one line per request.
        """
        self.url = url.rstrip("/")
        self.allow_writes = allow_writes
        self.dry_run = dry_run
        self.timeout = timeout
        self.node_timeout = node_timeout
        self._read_token = read_token
        self._write_token = write_token or read_token
        self._audit_path = audit_path
        self._debug_path = debug_path

    def redact(self, text: str) -> str:
        """Removes both tokens from a text.

        Args:
            text: Any text.

        Returns:
            The text with every token replaced by `<token>`.
        """
        for token in {self._read_token, self._write_token}:
            if token:
                text = text.replace(token, "<token>")
        return text

    def _log(self, path: Optional[str], line: str) -> None:
        if not path:
            return
        stamp = datetime.datetime.now(datetime.timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ")
        try:
            with open(path, "a", encoding="utf-8") as handle:
                handle.write(f"{stamp} {self.redact(line)}\n")
        except OSError:
            pass

    def call(self, name: str, query: Optional[Dict[str, str]] = None,
             body: Optional[Dict[str, Any]] = None, target: str = "") -> Any:
        """Calls one admin API operation.

        Args:
            name: Operation name from `ENDPOINTS`.
            query: Query parameters.
            body: JSON request body.
            target: Text naming what a write acts on, for the audit log.

        Returns:
            The parsed JSON response, a `DryRun` for a dry-run write, or None
            for an empty response.

        Raises:
            WriteBlocked: A write was requested without `allow_writes`.
            GarageApiError: The API answered with an error status.
            GarageConnectionError: The API did not answer.
        """
        endpoint = ENDPOINTS[name]
        if endpoint.write and not self.allow_writes:
            raise WriteBlocked("Writes are disabled. Start with --allow-writes.")
        path = endpoint.path
        if query:
            path += "?" + urllib.parse.urlencode(query)
        if endpoint.write and self.dry_run:
            return DryRun(endpoint.method, path, body)
        token = self._write_token if endpoint.write else self._read_token
        data = json.dumps(body).encode("utf-8") if body is not None else None
        if data is None and endpoint.method == "POST":
            data = b""
        request = urllib.request.Request(
            self.url + path, data=data, method=endpoint.method)
        request.add_header("Authorization", f"Bearer {token}")
        if body is not None:
            request.add_header("Content-Type", "application/json")
        timeout = (self.node_timeout if endpoint.node or endpoint.write
                   else self.timeout)
        started = time.monotonic()
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                raw = response.read()
                status = response.status
        except urllib.error.HTTPError as error:
            detail = error.read().decode("utf-8", "replace")[:300]
            self._finish(endpoint, target, started, error.code, detail)
            raise GarageApiError(
                error.code, self._explain(error.code, name, detail)) from error
        except (urllib.error.URLError, socket.timeout, TimeoutError,
                ConnectionError) as error:
            reason = getattr(error, "reason", error)
            self._finish(endpoint, target, started, 0, str(reason))
            if isinstance(reason, (socket.timeout, TimeoutError)):
                hint = (" The change may still have been applied; refresh to "
                        "check." if endpoint.write else " The node may be busy.")
                raise GarageConnectionError(
                    f"{name} timed out after {timeout:.0f}s.{hint}") from error
            raise GarageConnectionError(
                f"Cannot reach {self.url}: {self.redact(str(reason))}") from error
        self._finish(endpoint, target, started, status, "")
        if not raw.strip():
            return None
        return json.loads(raw)

    def _explain(self, status: int, name: str, detail: str) -> str:
        if status == 401:
            return "401 token rejected. Check the token file and its expiry."
        if status == 403:
            return f"403 the token is not allowed to call {name}."
        if status == 404:
            return (f"404 {name} not found. Garage 2.0.0 or later is required "
                    f"for admin API v2.")
        return self.redact(f"{status} {name}: {detail}".strip())

    def _finish(self, endpoint: Endpoint, target: str, started: float,
                status: int, detail: str) -> None:
        elapsed = time.monotonic() - started
        self._log(self._debug_path,
                  f"{endpoint.method} {endpoint.path} -> {status} "
                  f"{elapsed:.2f}s {detail[:120]}".rstrip())
        if endpoint.write:
            result = ("ok" if 200 <= status < 300 else
                      f"error {status}" if status else "no response")
            self._log(self._audit_path,
                      f"{endpoint.name} {target} {result}".replace("  ", " "))
