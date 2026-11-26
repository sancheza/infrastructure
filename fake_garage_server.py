"""fake_garage_server.py

A fake Garage admin API v2 for tests. It serves responses shaped like the real API
(synthetic data) and records every request it receives.
"""

import copy
import dataclasses
import http.server
import json
import threading
import time
import urllib.parse
from typing import Any, Callable, Dict, List, Optional, Tuple

NODE = "a1" * 32
READ_TOKEN = "read-token-value-0123456789"
WRITE_TOKEN = "write-token-value-9876543210"
SECRET = "s3cr3t-key-value-do-not-leak"


@dataclasses.dataclass
class Recorded:
    """One request the server received."""

    method: str
    path: str
    query: Dict[str, str]
    body: Any
    auth: str


def fixtures() -> Dict[str, Any]:
    """Returns synthetic responses keyed by operation name."""
    bucket = {
        "id": "b2" * 32, "created": "2026-11-25T17:44:16.009Z",
        "globalAliases": ["backups"], "bytes": 5_000_000_000, "objects": 1200,
        "quotas": {"maxSize": 10_000_000_000, "maxObjects": None},
        "websiteAccess": False, "websiteConfig": None, "corsRules": None,
        "lifecycleRules": None, "unfinishedUploads": 2,
        "unfinishedMultipartUploads": 1, "unfinishedMultipartUploadParts": 3,
        "unfinishedMultipartUploadBytes": 1024,
        "keys": [{"accessKeyId": "GKtest1", "name": "client-key",
                  "bucketLocalAliases": [],
                  "permissions": {"owner": False, "read": True, "write": True}}],
    }
    other = dict(bucket, id="c3" * 32, globalAliases=["music"], bytes=100,
                 objects=3, quotas={"maxSize": None, "maxObjects": None},
                 keys=[], unfinishedUploads=0)
    return {
        "GetClusterHealth": {
            "status": "healthy", "knownNodes": 1, "connectedNodes": 1,
            "storageNodes": 1, "storageNodesUp": 1, "partitions": 256,
            "partitionsQuorum": 256, "partitionsAllOk": 256},
        "GetClusterStatus": {"layoutVersion": 1, "nodes": [{
            "id": NODE, "garageVersion": "v2.6.0", "addr": "127.0.0.1:3901",
            "hostname": "testnode", "isUp": True, "lastSeenSecsAgo": None,
            "draining": False, "resyncQueueLen": 1234,
            "role": {"zone": "local", "tags": [], "capacity": 7_000_000_000_000},
            "dataPartition": {"available": 6_000_000_000_000,
                              "total": 7_000_000_000_000},
            "metadataPartition": {"available": 20_000_000_000,
                                  "total": 200_000_000_000}}]},
        "GetClusterStatistics": {
            "freeform": "", "bucketCount": 2, "totalObjectCount": 1203,
            "totalObjectBytes": 5_000_000_100, "dataAvail": 6_000_000_000_000,
            "metadataAvail": 20_000_000_000, "incompleteAvailInfo": False},
        "GetClusterLayout": {
            "version": 1, "partitionSize": 27_343_750_000,
            "parameters": {"zoneRedundancy": "maximum"},
            "stagedParameters": None, "stagedRoleChanges": [],
            "roles": [{"id": NODE, "zone": "local", "tags": [],
                       "capacity": 7_000_000_000_000, "storedPartitions": 256,
                       "usableCapacity": 7_000_000_000_000}]},
        "GetClusterLayoutHistory": {
            "currentVersion": 1, "minAck": 1, "updateTrackers": None,
            "versions": [{"version": 1, "status": "Current", "storageNodes": 1,
                          "gatewayNodes": 0}]},
        "PreviewClusterLayoutChanges": {"message": ["No changes."],
                                        "newLayout": {}, "statistics": None},
        "ListBucketsInfo": [bucket, other],
        "GetBucketInfo": bucket,
        "ListKeysInfo": [{
            "accessKeyId": "GKtest1", "name": "client-key",
            "created": "2026-11-25T17:44:20.000Z", "expiration": None,
            "expired": False, "secretAccessKey": None,
            "permissions": {"createBucket": False},
            "buckets": [{"id": bucket["id"], "globalAliases": ["backups"],
                         "localAliases": [],
                         "permissions": {"owner": False, "read": True,
                                         "write": True}}]}],
        "GetCurrentAdminTokenInfo": {
            "id": "tok1", "name": "garage-tui-read", "created": None,
            "expiration": "2099-01-01T00:00:00Z", "expired": False,
            "scope": ["*"]},
        "GetNodeInfo": {"success": {NODE: {
            "nodeId": NODE, "hostname": "testnode", "garageVersion": "v2.6.0",
            "rustVersion": "1.90.0", "dbEngine": "sqlite", "addr": None,
            "dataPartition": {"available": 6_000_000_000_000,
                              "total": 7_000_000_000_000},
            "metadataPartition": {"available": 20_000_000_000,
                                  "total": 200_000_000_000}}}, "error": {}},
        "ListWorkers": {"success": {NODE: [
            {"id": 1, "name": "Block resync worker #1", "state": "busy",
             "errors": 0, "consecutiveErrors": 0, "lastError": None,
             "tranquility": 2, "progress": None, "queueLength": 1234,
             "persistentErrors": None, "freeform": []},
            {"id": 2, "name": "Block scrub worker", "state": "idle",
             "errors": 3, "consecutiveErrors": 0,
             "lastError": {"message": "read failed", "secsAgo": 120},
             "tranquility": 4, "progress": None, "queueLength": None,
             "persistentErrors": None, "freeform": []},
            {"id": 3, "name": "Table sync", "state": {"throttled": {
                "durationSecs": 5.0}}, "errors": 0, "consecutiveErrors": 0,
             "lastError": None, "tranquility": None, "progress": "40%",
             "queueLength": 7, "persistentErrors": None, "freeform": []}]},
            "error": {}},
        "ListBlockErrors": {"success": {NODE: []}, "error": {}},
        "CreateBucket": bucket,
        "UpdateBucket": bucket,
        "DeleteBucket": None,
        "AddBucketAlias": bucket,
        "RemoveBucketAlias": bucket,
        "CreateKey": {"accessKeyId": "GKnew", "name": "new-key",
                      "secretAccessKey": SECRET, "created": None,
                      "expiration": None, "expired": False, "buckets": [],
                      "permissions": {"createBucket": False}},
        "UpdateKey": {},
        "DeleteKey": None,
        "AllowBucketKey": bucket,
        "DenyBucketKey": bucket,
        "UpdateClusterLayout": {},
        "ApplyClusterLayout": {"message": ["done"], "layout": {}},
        "RevertClusterLayout": {},
    }


class FakeGarage:
    """A running fake admin API.

    Attributes:
        url: Base URL.
        requests: Every request received, in order.
        responses: Operation name to response; replace entries to change replies.
        status_override: When set, every `/v2/` request gets this HTTP status.
        delay: Seconds to wait before answering `/v2/` requests.
    """

    def __init__(self) -> None:
        self.requests: List[Recorded] = []
        self.responses = fixtures()
        self.status_override: Optional[int] = None
        self.delay = 0.0
        self.tokens = {READ_TOKEN, WRITE_TOKEN}
        owner = self

        class Handler(http.server.BaseHTTPRequestHandler):
            """Answers one admin API request."""

            def _reply(self, status: int, payload: Any) -> None:
                raw = b"" if payload is None else json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                try:
                    self.wfile.write(raw)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def _handle(self, method: str) -> None:
                parsed = urllib.parse.urlparse(self.path)
                query = dict(urllib.parse.parse_qsl(parsed.query))
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                body = json.loads(raw) if raw else None
                auth = self.headers.get("Authorization", "")
                owner.requests.append(
                    Recorded(method, parsed.path, query, body, auth))
                if parsed.path == "/health":
                    self._reply(200, "ok")
                    return
                if owner.delay:
                    time.sleep(owner.delay)
                if owner.status_override:
                    self._reply(owner.status_override, {"message": "forced"})
                    return
                if auth.replace("Bearer ", "") not in owner.tokens:
                    self._reply(401, {"message": "bad token"})
                    return
                name = parsed.path.rsplit("/", 1)[-1]
                if name not in owner.responses:
                    self._reply(404, {"message": "no such endpoint"})
                    return
                self._reply(200, copy.deepcopy(owner.responses[name]))

            def do_GET(self) -> None:  # pylint: disable=invalid-name
                self._handle("GET")

            def do_POST(self) -> None:  # pylint: disable=invalid-name
                self._handle("POST")

            def log_message(self, *args: Any) -> None:
                pass

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"
        self._thread = threading.Thread(target=self._server.serve_forever,
                                        daemon=True)
        self._thread.start()

    def names(self) -> List[str]:
        """Returns the operation name of every `/v2/` request received."""
        return [r.path.rsplit("/", 1)[-1] for r in self.requests
                if r.path.startswith("/v2/")]

    def stop(self) -> None:
        """Stops the server."""
        self._server.shutdown()
        self._server.server_close()
