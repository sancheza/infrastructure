"""garage_tui_app.py

Textual interface for the Garage admin API (library used by garage_tui.py).

Screens: Overview, Layout, Buckets, Keys, Workers, Blocks, Nodes. Every request
goes through a `garage_client.GarageClient`, which blocks writes unless the
program started with --allow-writes.
"""

import csv
import dataclasses
import datetime
import os
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from rich.text import Text
from textual import events
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.coordinate import Coordinate
from textual.screen import ModalScreen
from textual.widgets import (Button, DataTable, Footer, Header, Input, Label,
                             Static, TabbedContent, TabPane)

import garage_client

AMBER = "#ffaf00"
OK_STYLE, WARN_STYLE, DOWN_STYLE = "green", AMBER, "red"

GLOSSARY: Dict[str, str] = {
    "State": "OK means the node answers; DOWN means it does not; DRAIN means its data is moving off.",
    "Node": "First 16 characters of the node's ID, a 64-character public key.",
    "ID": "Unique identifier. Buckets and nodes use a 64-character hex ID; shown shortened.",
    "Hostname": "Name the node reports for itself.",
    "Address": "Network address other Garage nodes use to reach this node (RPC port).",
    "Zone": "Failure domain label from the layout, such as a site or rack. Data copies spread across zones.",
    "Capacity": "Disk space the layout assigns to this node for data, in bytes (binary units).",
    "Data free": "Free space on the data disk: free amount and percent of the disk. Below 10 percent is a warning.",
    "Meta free": "Free space on the disk that holds the metadata database.",
    "Resync queue": "Data blocks waiting to be checked or copied. It rises after bulk writes and drains by itself; 0 is idle.",
    "Version": "Garage version the node runs.",
    "Last seen": "Time since this node last answered another node. Empty for the node you are connected to.",
    "Tags": "Free-form labels from the layout.",
    "Partitions": "Number of the 256 data partitions this node stores. All partitions are stored when the cluster has one node.",
    "Usable": "Capacity the layout can really use after replication and zone rules.",
    "Bucket": "Bucket name: its first global alias, or its ID when it has no alias.",
    "Aliases": "Names that point to the bucket. Global aliases are visible to every key; local aliases belong to one key.",
    "Objects": "Number of objects stored in the bucket.",
    "Size": "Total size of the bucket's objects in binary units.",
    "Quota": "Limits on the bucket: maximum size and maximum object count. None means no limit.",
    "Keys": "Number of access keys that have any permission on the bucket.",
    "Uploads": "Multipart uploads that were started and never finished. They use space until cleaned up.",
    "Created": "Date the item was created (UTC).",
    "Name": "Name given when the item was created.",
    "Key ID": "Access key ID that clients send with S3 requests. The secret key is never shown here.",
    "Expires": "Date the key stops working. Never means it has no expiry.",
    "Bucket access": "Number of buckets the key can use.",
    "Create buckets": "Whether the key may create new buckets.",
    "TID": "Worker thread number on the node.",
    "Worker": "Background job, such as block resync, scrub, or table sync.",
    "Queue": "Items the worker still has to process.",
    "Errors": "Number of errors the worker has recorded.",
    "Consecutive": "Errors in a row since the last success.",
    "Last error": "Most recent error message and how long ago it happened.",
    "Progress": "Worker-reported progress text, when it has any.",
    "Block": "First 16 characters of the data block's hash.",
    "Error count": "Times Garage failed to read or copy the block.",
    "Last try": "Time since the last attempt on the block.",
    "Next try": "Time until the next retry.",
    "References": "Objects that still use the block.",
    "Rust": "Rust compiler version the node was built with.",
    "Database": "Engine that stores the node's metadata: sqlite, lmdb or fjall.",
    "Section": "Current layout, staged change, or past layout version.",
    "Status": "Health of the layout version.",
    "Storage nodes": "Nodes that store data in this layout version.",
    "Gateway nodes": "Nodes that only route requests in this layout version.",
}

TABS: List[Tuple[str, str, str]] = [
    ("overview", "Overview", "1"), ("layout", "Layout", "2"),
    ("buckets", "Buckets", "3"), ("keys", "Keys", "4"),
    ("workers", "Workers", "5"), ("blocks", "Blocks", "6"),
    ("nodes", "Nodes", "7"),
]
# Screens that refresh themselves, and how many intervals pass between refreshes.
# Requests that go through the cluster RPC are slow on a busy node, so they wait longer.
AUTO_REFRESH = {"overview": 1, "workers": 3}


@dataclasses.dataclass
class Cell:
    """One table cell.

    Attributes:
        text: What the table shows.
        key: Value used for sorting; the plain text is used when None.
    """

    text: Any
    key: Any = None

    def plain(self) -> str:
        """Returns the cell as plain text."""
        return self.text.plain if isinstance(self.text, Text) else str(self.text)


@dataclasses.dataclass
class TabData:
    """Everything one screen needs to draw itself.

    Attributes:
        columns: Column headers.
        rows: Table rows.
        row_keys: Identifier of each row, used by write actions.
        info: Text shown above the table.
        details: Text shown below the table for the highlighted row.
        empty: Message shown when there are no rows.
    """

    columns: List[str]
    rows: List[List[Cell]]
    row_keys: List[str]
    info: Any = ""
    details: Dict[str, Any] = dataclasses.field(default_factory=dict)
    empty: str = "Nothing to show."


def status_text(label: str) -> Text:
    """Colors a status label: OK green, WARN amber, anything else red.

    Args:
        label: `OK`, `WARN`, `DRAIN`, `DOWN`, or similar.

    Returns:
        The label as colored text. The label itself carries the meaning, so the
        status reads correctly without color.
    """
    style = {"OK": OK_STYLE, "WARN": WARN_STYLE, "DRAIN": WARN_STYLE}.get(
        label, DOWN_STYLE)
    return Text(label, style=style)


def short(value: Optional[str], size: int = 16) -> str:
    """Shortens an identifier.

    Args:
        value: Identifier or None.
        size: Characters to keep.

    Returns:
        The first `size` characters, or `-` for None.
    """
    return "-" if not value else value[:size]


def free_text(partition: Optional[Dict[str, Any]]) -> Cell:
    """Formats a disk partition's free space.

    Args:
        partition: `{available, total}` from the API, or None.

    Returns:
        A cell with the free amount and percentage; amber under 10 percent.
    """
    if not partition or not partition.get("total"):
        return Cell("-", -1)
    percent = 100.0 * partition["available"] / partition["total"]
    text = Text(f"{garage_client.human_bytes(partition['available'])} "
                f"({percent:.0f}%)")
    if percent < 10:
        text.stylize(WARN_STYLE)
    return Cell(text, partition["available"])


def date_text(value: Optional[str]) -> str:
    """Returns the date part of an ISO timestamp.

    Args:
        value: ISO timestamp or None.

    Returns:
        `YYYY-MM-DD`, or `-` for None.
    """
    return "-" if not value else value[:10]


def node_ids(client: garage_client.GarageClient) -> List[str]:
    """Lists the IDs of the nodes the cluster knows.

    Args:
        client: Admin API client.

    Returns:
        Node IDs from `GetClusterStatus`.
    """
    return [n["id"] for n in client.call("GetClusterStatus")["nodes"]]


def multi(client: garage_client.GarageClient, name: str,
          body: Optional[Dict[str, Any]] = None
          ) -> Tuple[Dict[str, Any], Dict[str, str]]:
    """Calls a node-scoped operation on every node.

    Args:
        client: Admin API client.
        name: Operation name.
        body: Request body, when the operation takes one.

    Returns:
        A pair of dictionaries keyed by node ID: successes and error messages.
    """
    good: Dict[str, Any] = {}
    bad: Dict[str, str] = {}
    for node in node_ids(client):
        try:
            reply = client.call(name, {"node": node}, body)
        except garage_client.GarageError as error:
            bad[node] = str(error)
            continue
        good.update((reply or {}).get("success", {}))
        bad.update((reply or {}).get("error", {}))
    return good, bad


def load_overview(client: garage_client.GarageClient) -> TabData:
    """Builds the Overview screen from health, status and statistics."""
    health = client.call("GetClusterHealth")
    status = client.call("GetClusterStatus")
    try:
        stats = client.call("GetClusterStatistics")
    except garage_client.GarageError:
        stats = None
    level = {"healthy": "OK", "degraded": "WARN"}.get(health["status"], "DOWN")
    info = Text()
    info.append("Cluster ")
    info.append_text(status_text(level))
    info.append(
        f"  {health['status']}  |  nodes {health['connectedNodes']}/"
        f"{health['knownNodes']} connected  |  storage nodes "
        f"{health['storageNodesUp']}/{health['storageNodes']} up  |  partitions "
        f"all ok {health['partitionsAllOk']}/{health['partitions']}, quorum "
        f"{health['partitionsQuorum']}/{health['partitions']}  |  layout "
        f"v{status['layoutVersion']}")
    if stats and stats.get("totalObjectCount") is not None:
        info.append(
            f"\nBuckets {stats.get('bucketCount')}  |  objects "
            f"{stats['totalObjectCount']:,}  |  stored "
            f"{garage_client.human_bytes(stats.get('totalObjectBytes'))}  |  "
            f"free for new data {garage_client.human_bytes(stats.get('dataAvail'))}")
    columns = ["Node", "Hostname", "Address", "Zone", "State", "Capacity",
               "Data free", "Meta free", "Resync queue", "Version", "Last seen"]
    rows, keys = [], []
    for node in status["nodes"]:
        role = node.get("role") or {}
        if not node["isUp"]:
            label = "DOWN"
        elif node.get("draining"):
            label = "DRAIN"
        else:
            label = "OK"
        capacity = role.get("capacity")
        rows.append([
            Cell(short(node["id"]), node["id"]),
            Cell(node.get("hostname") or "-"),
            Cell(node.get("addr") or "-"),
            Cell(role.get("zone", "(no role)")),
            Cell(status_text(label), label),
            Cell(garage_client.human_bytes(capacity) if capacity
                 else ("gateway" if role else "-"), capacity or 0),
            free_text(node.get("dataPartition")),
            free_text(node.get("metadataPartition")),
            Cell(f"{node['resyncQueueLen']:,}" if node.get("resyncQueueLen")
                 is not None else "-", node.get("resyncQueueLen") or 0),
            Cell(node.get("garageVersion") or "-"),
            Cell(garage_client.human_age(node.get("lastSeenSecsAgo")),
                 node.get("lastSeenSecsAgo") or 0),
        ])
        keys.append(node["id"])
    return TabData(columns, rows, keys, info, empty="No nodes reported.")


def role_cells(section: str, role: Dict[str, Any],
               extra: Optional[List[Cell]] = None) -> List[Cell]:
    """Builds a layout-table row for one node role."""
    capacity = role.get("capacity")
    row = [Cell(section), Cell(short(role["id"]), role["id"]),
           Cell(role.get("zone", "-")),
           Cell(", ".join(role.get("tags", [])) or "-"),
           Cell(garage_client.human_bytes(capacity) if capacity
                else "gateway", capacity or 0)]
    return row + (extra or [Cell("-"), Cell("-")])


def load_layout(client: garage_client.GarageClient) -> TabData:
    """Builds the Layout screen: current roles, staged changes and history."""
    layout = client.call("GetClusterLayout")
    history = client.call("GetClusterLayoutHistory")
    columns = ["Section", "Node", "Zone", "Tags", "Capacity", "Partitions",
               "Usable"]
    rows, keys = [], []
    for role in layout["roles"]:
        rows.append(role_cells("Current", role, [
            Cell(str(role.get("storedPartitions", "-")),
                 role.get("storedPartitions", 0)),
            Cell(garage_client.human_bytes(role.get("usableCapacity")),
                 role.get("usableCapacity") or 0)]))
        keys.append(role["id"])
    for change in layout.get("stagedRoleChanges", []):
        if change.get("remove"):
            row = [Cell(Text("Staged", style=WARN_STYLE)),
                   Cell(short(change["id"]), change["id"]),
                   Cell("(remove)"), Cell("-"), Cell("-"), Cell("-"), Cell("-")]
        else:
            row = role_cells("Staged", change)
            row[0] = Cell(Text("Staged", style=WARN_STYLE))
        rows.append(row)
        keys.append(f"staged:{change['id']}")
    zone = layout["parameters"]["zoneRedundancy"]
    zone_text = zone if isinstance(zone, str) else f"at least {zone['atLeast']}"
    info = Text(
        f"Layout version {layout['version']}  |  partition size "
        f"{garage_client.human_bytes(layout['partitionSize'])}  |  zone "
        f"redundancy {zone_text}")
    staged = len(layout.get("stagedRoleChanges", []))
    if staged:
        info.append(f"\n{staged} staged change(s) are not applied. Press v to "
                    f"preview, y to apply, z to revert.", style=WARN_STYLE)
    lines = [f"Version {v['version']}: {v['status']} (storage nodes "
             f"{v['storageNodes']}, gateway nodes {v['gatewayNodes']})"
             for v in history.get("versions", [])]
    info.append("\nHistory: " + "; ".join(lines))
    return TabData(columns, rows, keys, info, empty="The layout has no roles.")


def perm_letters(perm: Dict[str, bool]) -> str:
    """Formats read, write and owner permissions as `RWO` with dashes."""
    return "".join(letter if perm.get(name) else "-"
                   for letter, name in (("R", "read"), ("W", "write"),
                                        ("O", "owner")))


def load_buckets(client: garage_client.GarageClient,
                 s3_endpoint: str = "", s3_region: str = "") -> TabData:
    """Builds the Buckets screen with a detail text for each bucket."""
    buckets = client.call("ListBucketsInfo")
    columns = ["Bucket", "ID", "Aliases", "Objects", "Size", "Quota", "Keys",
               "Uploads", "Created"]
    rows, keys, details = [], [], {}
    for bucket in buckets:
        name = (bucket["globalAliases"] or [short(bucket["id"])])[0]
        quotas = bucket.get("quotas") or {}
        quota = " / ".join(filter(None, [
            garage_client.human_bytes(quotas["maxSize"])
            if quotas.get("maxSize") else "",
            f"{quotas['maxObjects']:,} objects"
            if quotas.get("maxObjects") else ""])) or "none"
        rows.append([
            Cell(name), Cell(short(bucket["id"]), bucket["id"]),
            Cell(", ".join(bucket["globalAliases"]) or "-"),
            Cell(f"{bucket['objects']:,}", bucket["objects"]),
            Cell(garage_client.human_bytes(bucket["bytes"]), bucket["bytes"]),
            Cell(quota), Cell(str(len(bucket["keys"])), len(bucket["keys"])),
            Cell(str(bucket["unfinishedUploads"]), bucket["unfinishedUploads"]),
            Cell(date_text(bucket["created"])),
        ])
        keys.append(bucket["id"])
        lines = [f"Bucket {name}", f"ID {bucket['id']}",
                 f"Created {bucket['created']}",
                 "Website " + ("enabled" if bucket["websiteAccess"]
                               else "disabled"),
                 f"Unfinished uploads {bucket['unfinishedUploads']} "
                 f"({garage_client.human_bytes(bucket['unfinishedMultipartUploadBytes'])})",
                 "Keys: " + (", ".join(
                     f"{k['name']} {perm_letters(k['permissions'])}"
                     for k in bucket["keys"]) or "none")]
        if s3_endpoint:
            lines.append(f"Browse objects with stu: stu -e {s3_endpoint} -r "
                         f"{s3_region} -b {name}   (set AWS_ACCESS_KEY_ID and "
                         f"AWS_SECRET_ACCESS_KEY first; see stu --help)")
        details[bucket["id"]] = "\n".join(lines)
    return TabData(columns, rows, keys,
                   f"{len(buckets)} bucket(s)", details, "No buckets exist.")


def load_keys(client: garage_client.GarageClient) -> TabData:
    """Builds the Keys screen. Secret keys are never requested."""
    infos = client.call("ListKeysInfo")
    columns = ["Name", "Key ID", "Created", "Expires", "Bucket access",
               "Create buckets"]
    rows, keys, details = [], [], {}
    for key in infos:
        rows.append([
            Cell(key["name"]), Cell(key["accessKeyId"]),
            Cell(date_text(key.get("created"))),
            Cell(date_text(key["expiration"]) if key.get("expiration")
                 else "Never"),
            Cell(str(len(key["buckets"])), len(key["buckets"])),
            Cell("yes" if key["permissions"].get("createBucket") else "no"),
        ])
        keys.append(key["accessKeyId"])
        lines = [f"Key {key['name']} ({key['accessKeyId']})"]
        for bucket in key["buckets"]:
            label = (bucket["globalAliases"] or bucket["localAliases"]
                     or [short(bucket["id"])])[0]
            lines.append(f"  {label}: {perm_letters(bucket['permissions'])}")
        if not key["buckets"]:
            lines.append("  No bucket permissions.")
        details[key["accessKeyId"]] = "\n".join(lines)
    return TabData(columns, rows, keys, f"{len(infos)} key(s)", details,
                   "No access keys exist.")


def worker_state(state: Any) -> Tuple[str, str]:
    """Names a worker state and the text color for it.

    Args:
        state: `busy`, `idle`, `done`, or `{"throttled": {...}}` from the API.

    Returns:
        A pair: label and style name ("" for the default color).
    """
    if isinstance(state, dict):
        seconds = state.get("throttled", {}).get("durationSecs", 0)
        return f"throttled {seconds:.0f}s", OK_STYLE
    return str(state), OK_STYLE if state == "busy" else ""


def load_workers(client: garage_client.GarageClient) -> TabData:
    """Builds the Workers screen from every node's worker list."""
    good, bad = multi(client, "ListWorkers",
                      {"busyOnly": False, "errorOnly": False})
    columns = ["Node", "TID", "Worker", "State", "Queue", "Errors",
               "Consecutive", "Last error", "Progress"]
    rows, keys = [], []
    busy = failing = 0
    for node, workers in good.items():
        for worker in workers:
            label, style = worker_state(worker["state"])
            busy += label == "busy"
            failing += bool(worker["errors"])
            error = worker.get("lastError")
            queue = worker.get("queueLength")
            rows.append([
                Cell(short(node), node), Cell(str(worker["id"]), worker["id"]),
                Cell(worker["name"]),
                Cell(Text(label, style=style), label),
                Cell(f"{queue:,}" if queue is not None else "-", queue or 0),
                Cell(Text(str(worker["errors"]),
                          style=WARN_STYLE if worker["errors"] else ""),
                     worker["errors"]),
                Cell(str(worker["consecutiveErrors"]),
                     worker["consecutiveErrors"]),
                Cell(f"{error['message'][:60]} "
                     f"({garage_client.human_age(error['secsAgo'])} ago)"
                     if error else "-"),
                Cell(worker.get("progress") or "-"),
            ])
            keys.append(f"{node}:{worker['id']}")
    info = Text(f"{len(rows)} worker(s)  |  {busy} busy  |  {failing} with errors")
    for node, message in bad.items():
        info.append(f"\nNode {short(node)}: {message}", style=WARN_STYLE)
    return TabData(columns, rows, keys, info, empty="No workers reported.")


def load_blocks(client: garage_client.GarageClient) -> TabData:
    """Builds the Blocks screen from every node's block errors."""
    good, bad = multi(client, "ListBlockErrors")
    columns = ["Node", "Block", "Error count", "Last try", "Next try",
               "References"]
    rows, keys = [], []
    for node, errors in good.items():
        for item in errors:
            rows.append([
                Cell(short(node), node), Cell(short(item["blockHash"]),
                                              item["blockHash"]),
                Cell(str(item["errorCount"]), item["errorCount"]),
                Cell(garage_client.human_age(item["lastTrySecsAgo"]) + " ago",
                     item["lastTrySecsAgo"]),
                Cell("in " + garage_client.human_age(item["nextTryInSecs"]),
                     item["nextTryInSecs"]),
                Cell(str(item["refcount"]), item["refcount"]),
            ])
            keys.append(f"{node}:{item['blockHash']}")
    info = Text(f"{len(rows)} block error(s)")
    for node, message in bad.items():
        info.append(f"\nNode {short(node)}: {message}", style=WARN_STYLE)
    return TabData(columns, rows, keys, info, empty="No block errors.")


def token_line(token: Dict[str, Any]) -> Text:
    """Describes the API token in use and when it expires."""
    expiry = token.get("expiration")
    text = Text(f"API token {token.get('name')}  |  ")
    if not expiry:
        text.append("does not expire")
        return text
    when = datetime.datetime.fromisoformat(expiry.replace("Z", "+00:00"))
    days = (when - datetime.datetime.now(datetime.timezone.utc)).days
    style = WARN_STYLE if days < 14 else OK_STYLE
    text.append(f"expires in {days} day(s)" if days >= 0 else "EXPIRED",
                style=style if days >= 0 else DOWN_STYLE)
    return text


def load_nodes(client: garage_client.GarageClient) -> TabData:
    """Builds the Nodes screen from the cluster status and each node's info.

    Per-node statistics are not requested: on a node with a large metadata
    database they take minutes to compute.
    """
    status = client.call("GetClusterStatus")
    columns = ["Node", "Hostname", "Address", "Version", "Rust", "Database",
               "Data free", "Meta free", "Resync queue"]
    rows, keys, notes = [], [], []
    for node in status["nodes"]:
        node_id = node["id"]
        try:
            detail = client.call("GetNodeInfo", {"node": node_id}
                                 )["success"][node_id]
        except (garage_client.GarageError, KeyError) as error:
            notes.append(f"Node {short(node_id)} details: {error}")
            detail = {}
        queue = node.get("resyncQueueLen")
        rows.append([
            Cell(short(node_id), node_id),
            Cell(node.get("hostname") or "-"), Cell(node.get("addr") or "-"),
            Cell(node.get("garageVersion") or "-"),
            Cell(detail.get("rustVersion", "-")),
            Cell(detail.get("dbEngine", "-")),
            free_text(node.get("dataPartition")),
            free_text(node.get("metadataPartition")),
            Cell(f"{queue:,}" if queue is not None else "-", queue or 0),
        ])
        keys.append(node_id)
    info_text = Text()
    try:
        info_text.append_text(token_line(client.call("GetCurrentAdminTokenInfo")))
    except garage_client.GarageError as error:
        info_text.append(f"Token: {error}", style=WARN_STYLE)
    for note in notes:
        info_text.append("\n" + note, style=WARN_STYLE)
    return TabData(columns, rows, keys, info_text, empty="No nodes reported.")


class FormModal(ModalScreen):
    """Asks for a few values and returns them as a dictionary, or None."""

    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    def __init__(self, title: str, fields: List[Tuple[str, str, str, str]],
                 note: str = "") -> None:
        """Creates the form.

        Args:
            title: Heading.
            fields: Tuples of key, label, placeholder (the empty state), and help
                text (where examples go).
            note: Extra text under the heading.
        """
        super().__init__()
        self._title, self._fields, self._note = title, fields, note

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Label(self._title, classes="dialog-title")
            if self._note:
                yield Static(self._note, classes="hint")
            for key, label, placeholder, hint in self._fields:
                yield Label(label)
                yield Input(placeholder=placeholder, id=f"f-{key}")
                if hint:
                    yield Static(hint, classes="hint")
            with Horizontal(classes="buttons"):
                yield Button("OK", id="ok", variant="primary")
                yield Button("Cancel", id="cancel")

    def on_mount(self) -> None:
        self.query(Input).first().focus()

    def _values(self) -> Dict[str, str]:
        return {key: self.query_one(f"#f-{key}", Input).value.strip()
                for key, _, _, _ in self._fields}

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        inputs = list(self.query(Input))
        index = inputs.index(event.input)
        if index + 1 < len(inputs):
            inputs[index + 1].focus()
        else:
            self.dismiss(self._values())

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(self._values() if event.button.id == "ok" else None)

    def action_cancel(self) -> None:
        self.dismiss(None)


class ConfirmModal(ModalScreen):
    """Asks for confirmation; optionally the user must type a name."""

    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    def __init__(self, title: str, message: str,
                 require: Optional[str] = None) -> None:
        """Creates the dialog.

        Args:
            title: Heading.
            message: What will happen.
            require: Text the user must type before OK is enabled.
        """
        super().__init__()
        self._title, self._message, self._require = title, message, require

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Label(self._title, classes="dialog-title")
            yield Static(self._message)
            if self._require:
                yield Static(f"Type {self._require} to confirm.", classes="hint")
                yield Input(placeholder="Type the name shown above", id="typed")
            with Horizontal(classes="buttons"):
                yield Button("OK", id="ok", variant="error",
                             disabled=bool(self._require))
                yield Button("Cancel", id="cancel")

    def on_mount(self) -> None:
        if self._require:
            self.query_one("#typed", Input).focus()

    def on_input_changed(self, event: Input.Changed) -> None:
        self.query_one("#ok", Button).disabled = (
            event.value.strip() != self._require)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        if not self.query_one("#ok", Button).disabled:
            self.dismiss(True)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "ok")

    def action_cancel(self) -> None:
        self.dismiss(False)


class InfoModal(ModalScreen):
    """Shows text until the user closes it. Used for secrets, previews, help."""

    BINDINGS = [Binding("escape", "close", "Close"),
                Binding("enter", "close", "Close")]

    def __init__(self, title: str, body: Any) -> None:
        super().__init__()
        self._title, self._body = title, body

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog", classes="wide"):
            yield Label(self._title, classes="dialog-title")
            with VerticalScroll():
                yield Static(self._body)
            yield Button("Close", id="close", variant="primary")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(None)

    def action_close(self) -> None:
        self.dismiss(None)


class DataPanel(Vertical):
    """An info line, a filterable and sortable table, and a detail area."""

    def __init__(self, tab_id: str, label: str) -> None:
        super().__init__(id=f"panel-{tab_id}")
        self.tab_id, self.label = tab_id, label
        self.data: Optional[TabData] = None
        self.last_ok: Optional[float] = None
        self.error: Optional[str] = None
        self.busy = False
        self.filter_text = ""
        self.sort_column: Optional[int] = None
        self.sort_reverse = False
        self.visible_rows: List[Tuple[str, List[Cell]]] = []

    def compose(self) -> ComposeResult:
        yield Static("Loading... Requests that go through the cluster RPC can take a minute on a busy node.", classes="info")
        yield Input(placeholder="Filter rows (text in any column)",
                    classes="filter")
        yield DataTable(cursor_type="cell", zebra_stripes=True)
        yield Static("", classes="empty")
        yield Static("", classes="detail")

    def on_mount(self) -> None:
        self.query_one(".filter", Input).display = False

    @property
    def table(self) -> DataTable:
        return self.query_one(DataTable)

    def selected_key(self) -> Optional[str]:
        """Returns the row key of the highlighted row, or None."""
        table = self.table
        if table.row_count == 0:
            return None
        try:
            return table.coordinate_to_cell_key(
                Coordinate(table.cursor_row, 0)).row_key.value
        except Exception:  # pylint: disable=broad-exception-caught
            return None

    def apply(self, data: TabData) -> None:
        """Shows new data and clears any error."""
        self.data = data
        self.last_ok = time.monotonic()
        self.error = None
        self.query_one(".info", Static).update(data.info)
        self.render_rows()

    def fail(self, message: str) -> None:
        """Keeps the old data and records why the refresh failed."""
        self.error = message
        if self.data is None:
            self.query_one(".info", Static).update(
                Text(message, style=DOWN_STYLE))

    def render_rows(self) -> None:
        """Redraws the table from the data with the filter and sort applied."""
        data = self.data
        if data is None:
            return
        previous = self.selected_key()
        rows = list(zip(data.row_keys, data.rows))
        needle = self.filter_text.lower()
        if needle:
            rows = [(k, r) for k, r in rows
                    if any(needle in c.plain().lower() for c in r)]
        if self.sort_column is not None and self.sort_column < len(data.columns):
            column = self.sort_column

            def sort_key(item: Tuple[str, List[Cell]]) -> Any:
                cell = item[1][column]
                return (0, cell.key) if isinstance(
                    cell.key, (int, float)) else (1, cell.plain().lower())
            rows.sort(key=sort_key, reverse=self.sort_reverse)
        self.visible_rows = rows
        table = self.table
        table.clear(columns=True)
        for index, name in enumerate(data.columns):
            marker = ""
            if index == self.sort_column:
                marker = " v" if self.sort_reverse else " ^"
            table.add_column(name + marker, key=name)
        for key, row in rows:
            table.add_row(*[c.text for c in row], key=key)
        if previous is not None:
            for index, (key, _) in enumerate(rows):
                if key == previous:
                    table.move_cursor(row=index)
                    break
        empty = self.query_one(".empty", Static)
        if rows:
            empty.update("")
        elif needle:
            empty.update(f"No {self.label.lower()} match the filter "
                         f"'{self.filter_text}'. Press / and clear it.")
        else:
            empty.update(data.empty)
        self.show_detail()

    def show_detail(self) -> None:
        """Shows the detail text for the highlighted row."""
        detail = self.query_one(".detail", Static)
        key = self.selected_key()
        text = self.data.details.get(key, "") if self.data and key else ""
        detail.update(text)

    def cycle_sort(self) -> str:
        """Moves the sort to the next column; returns a description."""
        if not self.data:
            return ""
        count = len(self.data.columns)
        if self.sort_column is None:
            self.sort_column, self.sort_reverse = 0, False
        elif self.sort_reverse:
            self.sort_column = self.sort_column + 1
            self.sort_reverse = False
            if self.sort_column >= count:
                self.sort_column = None
        else:
            self.sort_reverse = True
        self.render_rows()
        if self.sort_column is None:
            return "Sort cleared."
        direction = "descending" if self.sort_reverse else "ascending"
        return f"Sorted by {self.data.columns[self.sort_column]} ({direction})."

    def export_csv(self, directory: str) -> str:
        """Writes the visible rows to a CSV file.

        Args:
            directory: Folder that receives the file.

        Returns:
            The file path.
        """
        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        path = os.path.join(directory, f"garage_{self.tab_id}_{stamp}.csv")
        with open(path, "w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(self.data.columns if self.data else [])
            for _, row in self.visible_rows:
                writer.writerow([c.plain() for c in row])
        return path

    def freshness(self) -> Text:
        """Describes how old the data is, marking failed refreshes as stale."""
        if self.last_ok is None:
            return Text(self.error or "Loading...",
                        style=DOWN_STYLE if self.error else "")
        age = garage_client.human_age(time.monotonic() - self.last_ok)
        if self.error:
            return Text(f"STALE, data is {age} old. {self.error}",
                        style=WARN_STYLE)
        return Text(f"Updated {age} ago")


class GarageApp(App):
    """The Garage terminal dashboard."""

    TITLE = "Garage"
    CSS = """
    .info { padding: 0 1; height: auto; }
    .detail { padding: 0 1; height: auto; max-height: 12; color: $text-muted; }
    .empty { padding: 0 1; color: $text-muted; height: auto; }
    .filter { margin: 0 1; }
    #status { height: 1; padding: 0 1; background: $boost; }
    DataPanel { height: 1fr; }
    DataTable { height: 1fr; }
    ModalScreen { align: center middle; }
    #dialog { width: 72; height: auto; max-height: 90%; padding: 1 2;
              border: thick $accent; background: $surface; }
    #dialog.wide { width: 100; }
    .dialog-title { text-style: bold; margin-bottom: 1; }
    .hint { color: $text-muted; margin-bottom: 1; }
    .buttons { height: auto; margin-top: 1; }
    .buttons Button { margin-right: 2; }
    """
    BINDINGS = [Binding(key, f"show_tab('{tab_id}')", label)
                for tab_id, label, key in TABS] + [
        Binding("question_mark", "help", "Help"),
        Binding("r", "refresh", "Refresh"),
        Binding("slash", "filter", "Filter"),
        Binding("s", "sort", "Sort"),
        Binding("e", "export", "CSV"),
        Binding("n", "new_item", "New", show=False),
        Binding("d", "delete_item", "Delete", show=False),
        Binding("u", "edit_quota", "Quota", show=False),
        Binding("a", "add_alias", "Alias+", show=False),
        Binding("x", "remove_alias", "Alias-", show=False),
        Binding("p", "permissions", "Access", show=False),
        Binding("g", "stage_role", "Stage", show=False),
        Binding("v", "preview_layout", "Preview", show=False),
        Binding("y", "apply_layout", "Apply", show=False),
        Binding("z", "revert_layout", "Revert", show=False),
        Binding("q", "quit", "Quit"),
    ]

    def __init__(self, client: garage_client.GarageClient,
                 interval: float = 5.0, s3_endpoint: str = "",
                 s3_region: str = "", export_dir: str = ".") -> None:
        """Creates the app.

        Args:
            client: Admin API client.
            interval: Seconds between automatic refreshes.
            s3_endpoint: S3 endpoint shown in the stu hand-off text.
            s3_region: S3 region shown in the stu hand-off text.
            export_dir: Folder that receives CSV exports.
        """
        super().__init__()
        self.client = client
        self.interval = max(2.0, interval)
        self.s3_endpoint, self.s3_region = s3_endpoint, s3_region
        self.export_dir = export_dir
        self._message: Optional[Tuple[Text, float]] = None
        self._hint = ""
        self._loaders: Dict[str, Callable[[], TabData]] = {
            "overview": lambda: load_overview(self.client),
            "layout": lambda: load_layout(self.client),
            "buckets": lambda: load_buckets(self.client, self.s3_endpoint,
                                            self.s3_region),
            "keys": lambda: load_keys(self.client),
            "workers": lambda: load_workers(self.client),
            "blocks": lambda: load_blocks(self.client),
            "nodes": lambda: load_nodes(self.client),
        }

    def compose(self) -> ComposeResult:
        yield Header()
        with TabbedContent(initial="overview"):
            for tab_id, label, key in TABS:
                with TabPane(f"{key} {label}", id=tab_id):
                    yield DataPanel(tab_id, label)
        yield Static("", id="status")
        yield Footer()

    def on_mount(self) -> None:
        self.sub_title = "writes ON" if self.client.allow_writes else "read-only"
        self.refresh_tab("overview")
        self.set_interval(self.interval, self.auto_refresh)
        self.set_interval(1.0, self.update_status)

    @property
    def active_tab(self) -> str:
        base = self.screen_stack[0] if self.screen_stack else self
        return base.query_one(TabbedContent).active

    def panel(self, tab_id: Optional[str] = None) -> DataPanel:
        """Returns the panel of a tab (the active tab by default)."""
        base = self.screen_stack[0] if self.screen_stack else self
        return base.query_one(f"#panel-{tab_id or self.active_tab}", DataPanel)

    def set_status(self, message: str, level: str = "") -> None:
        """Shows a message in the status line for ten seconds."""
        style = {"warn": WARN_STYLE, "error": DOWN_STYLE, "ok": OK_STYLE}.get(
            level, "")
        self._message = (Text(message, style=style), time.monotonic() + 10)
        self.update_status()

    def update_status(self) -> None:
        """Redraws the status line: a recent message, else data freshness."""
        if not self.is_mounted or not self.screen_stack:
            return
        base = self.screen_stack[0]
        statuses = base.query("#status")
        if not statuses:
            return
        if self._message and time.monotonic() < self._message[1]:
            text = self._message[0]
        else:
            tabs = base.query(TabbedContent)
            if not tabs:
                return
            panels = base.query(f"#panel-{tabs.first(TabbedContent).active}")
            if not panels:
                return
            text = panels.first(DataPanel).freshness()
            if self._hint:
                text = text.copy()
                text.append(f"  |  {self._hint}")
        statuses.first(Static).update(text)

    def refresh_tab(self, tab_id: str) -> None:
        """Loads a tab's data in a background thread."""
        panel = self.panel(tab_id)
        if panel.busy:
            return
        panel.busy = True
        loader = self._loaders[tab_id]

        def work() -> None:
            try:
                data = loader()
            except garage_client.GarageError as error:
                self.call_from_thread(self._failed, tab_id, str(error))
            except (KeyError, TypeError, ValueError) as error:
                self.call_from_thread(
                    self._failed, tab_id,
                    f"Unexpected response from Garage: {error!r}")
            else:
                self.call_from_thread(self._loaded, tab_id, data)

        self.run_worker(work, thread=True, group=f"load-{tab_id}",
                        exclusive=True)

    def _loaded(self, tab_id: str, data: TabData) -> None:
        panel = self.panel(tab_id)
        panel.busy = False
        panel.apply(data)
        self.update_status()

    def _failed(self, tab_id: str, message: str) -> None:
        panel = self.panel(tab_id)
        panel.busy = False
        panel.fail(message)
        self.update_status()

    def auto_refresh(self) -> None:
        """Refreshes the active tab when it is one that updates itself."""
        tab = self.active_tab
        every = AUTO_REFRESH.get(tab)
        if every is None:
            return
        last = self.panel(tab).last_ok
        if last is None or time.monotonic() - last >= self.interval * every - 0.5:
            self.refresh_tab(tab)

    def on_tabbed_content_tab_activated(
            self, event: TabbedContent.TabActivated) -> None:
        tab_id = event.pane.id
        if tab_id and self.panel(tab_id).data is None:
            self.refresh_tab(tab_id)
        self.update_status()

    def on_data_table_cell_highlighted(
            self, event: DataTable.CellHighlighted) -> None:
        event.stop()
        self.panel().show_detail()
        table = event.data_table
        try:
            column = table.ordered_columns[event.coordinate.column].key.value
        except (IndexError, AttributeError):
            return
        hint = GLOSSARY.get(column)
        self._hint = f"{column}: {hint}" if hint else ""
        self.update_status()

    def on_input_changed(self, event: Input.Changed) -> None:
        if "filter" in event.input.classes:
            panel = self.panel()
            panel.filter_text = event.value
            panel.render_rows()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if "filter" in event.input.classes:
            event.input.display = False
            self.panel().table.focus()

    def on_key(self, event: events.Key) -> None:
        if event.key == "escape":
            panel = self.panel()
            filter_box = panel.query_one(".filter", Input)
            if filter_box.display:
                filter_box.value = ""
                filter_box.display = False
                panel.table.focus()
                event.stop()

    def action_show_tab(self, tab_id: str) -> None:
        self.query_one(TabbedContent).active = tab_id

    def action_refresh(self) -> None:
        self.refresh_tab(self.active_tab)
        self.set_status("Refreshing...")

    def action_filter(self) -> None:
        box = self.panel().query_one(".filter", Input)
        box.display = True
        box.focus()

    def action_sort(self) -> None:
        self.set_status(self.panel().cycle_sort())

    def action_export(self) -> None:
        panel = self.panel()
        if panel.data is None:
            self.set_status("Nothing to export yet.", "warn")
            return
        try:
            path = panel.export_csv(self.export_dir)
        except OSError as error:
            self.set_status(f"Export failed: {error.strerror}", "error")
            return
        self.set_status(f"Wrote {len(panel.visible_rows)} row(s) to {path}", "ok")

    def action_help(self) -> None:
        keys = [
            "1-7  switch screen        r  refresh        /  filter (Esc clears)",
            "s  cycle sort column      e  export CSV     q  quit",
            "Writes (start with --allow-writes):",
            "  Buckets: n new, u quota, a add alias, x remove alias, d delete",
            "  Keys:    n new, p grant or revoke access, d delete",
            "  Layout:  g stage a node, v preview, y apply, z revert",
            "",
            "Columns:",
        ]
        shown = {c for tab in TABS for c in (self.panel(tab[0]).data.columns
                                             if self.panel(tab[0]).data else [])}
        names = sorted(shown) or sorted(GLOSSARY)
        keys += [f"  {name}: {GLOSSARY.get(name, '')}" for name in names]
        self.push_screen(InfoModal("Help", "\n".join(keys)))

    def writes_ready(self) -> bool:
        """Tells whether writes are enabled, or says how to enable them."""
        if not self.client.allow_writes:
            self.set_status("Writes are disabled. Start with --allow-writes.",
                            "warn")
            return False
        return True

    def run_write(self, endpoint: str, target: str, query: Optional[Dict[str, str]],
                  body: Optional[Dict[str, Any]], tab_id: str,
                  secret_title: str = "") -> None:
        """Sends one write request in a background thread and reports it.

        Args:
            endpoint: Operation name.
            target: Text naming what is changed, for the audit log.
            query: Query parameters.
            body: Request body.
            tab_id: Screen to refresh afterwards.
            secret_title: When set, the response is shown once in a dialog.
        """
        def work() -> None:
            try:
                result = self.client.call(endpoint, query, body, target=target)
            except garage_client.GarageError as error:
                self.call_from_thread(self.set_status, str(error), "error")
                return
            self.call_from_thread(self._write_done, endpoint, target, result,
                                  tab_id, secret_title)

        self.run_worker(work, thread=True, group="write", exclusive=False)

    def _write_done(self, endpoint: str, target: str, result: Any, tab_id: str,
                    secret_title: str) -> None:
        if isinstance(result, garage_client.DryRun):
            self.push_screen(InfoModal("Dry run: nothing was sent",
                                       result.describe()))
            return
        self.set_status(f"{endpoint} {target}: done", "ok")
        if secret_title and isinstance(result, dict):
            lines = [f"Key ID:      {result.get('accessKeyId')}",
                     f"Secret key:  {result.get('secretAccessKey')}", "",
                     "This secret is shown once and is not stored. "
                     "Copy it now."]
            self.push_screen(InfoModal(secret_title, "\n".join(lines)))
        self.refresh_tab(tab_id)

    def resolve_bucket(self, name: str) -> Optional[Dict[str, Any]]:
        """Looks a bucket up by global alias or ID prefix, or reports why not."""
        try:
            return self.client.call("GetBucketInfo", {"globalAlias": name})
        except garage_client.GarageError as error:
            self.set_status(f"Bucket '{name}': {error}", "error")
            return None

    def action_new_item(self) -> None:
        if not self.writes_ready():
            return
        if self.active_tab == "buckets":
            self.push_screen(FormModal(
                "New bucket", [("alias", "Bucket name", "Required",
                                "Lowercase letters, digits and dashes.")]),
                             self._create_bucket)
        elif self.active_tab == "keys":
            self.push_screen(FormModal(
                "New access key", [("name", "Key name", "Required", "")]),
                             self._create_key)
        else:
            self.set_status("New works on the Buckets and Keys screens.", "warn")

    def _create_bucket(self, values: Optional[Dict[str, str]]) -> None:
        if values and values["alias"]:
            self.run_write("CreateBucket", f"bucket {values['alias']}", None,
                           {"globalAlias": values["alias"], "localAlias": None},
                           "buckets")

    def _create_key(self, values: Optional[Dict[str, str]]) -> None:
        if values and values["name"]:
            self.run_write("CreateKey", f"key {values['name']}", None,
                           {"name": values["name"], "neverExpires": True},
                           "keys", secret_title="New access key")

    def selected_bucket(self) -> Optional[Dict[str, Any]]:
        """Returns the highlighted bucket's row data, or reports there is none."""
        panel = self.panel("buckets")
        key = panel.selected_key()
        if self.active_tab != "buckets" or key is None:
            self.set_status("Select a bucket on the Buckets screen.", "warn")
            return None
        row = dict(panel.visible_rows)[key]
        return {"id": key, "name": row[0].plain()}

    def action_edit_quota(self) -> None:
        if not self.writes_ready() or not (bucket := self.selected_bucket()):
            return
        self.push_screen(FormModal(
            f"Quota for {bucket['name']}",
            [("size", "Maximum size", "No limit",
              "For example 500G or 2TB. Leave empty for no limit."),
             ("objects", "Maximum objects", "No limit",
              "A whole number. Leave empty for no limit.")]),
            lambda values: self._set_quota(bucket, values))

    def _set_quota(self, bucket: Dict[str, Any],
                   values: Optional[Dict[str, str]]) -> None:
        if values is None:
            return
        try:
            size = garage_client.parse_size(values["size"])
            objects = int(values["objects"]) if values["objects"] else None
        except ValueError as error:
            self.set_status(str(error), "error")
            return
        self.run_write("UpdateBucket", f"bucket {bucket['name']} quota",
                       {"id": bucket["id"]},
                       {"quotas": {"maxSize": size, "maxObjects": objects}},
                       "buckets")

    def action_add_alias(self) -> None:
        self._alias("AddBucketAlias", "Add alias")

    def action_remove_alias(self) -> None:
        self._alias("RemoveBucketAlias", "Remove alias")

    def _alias(self, endpoint: str, title: str) -> None:
        if not self.writes_ready() or not (bucket := self.selected_bucket()):
            return
        self.push_screen(FormModal(
            f"{title} for {bucket['name']}",
            [("alias", "Global alias", "Required", "")]),
            lambda values: self._send_alias(endpoint, bucket, values))

    def _send_alias(self, endpoint: str, bucket: Dict[str, Any],
                    values: Optional[Dict[str, str]]) -> None:
        if values and values["alias"]:
            self.run_write(endpoint, f"alias {values['alias']} of {bucket['name']}",
                           None, {"bucketId": bucket["id"],
                                  "globalAlias": values["alias"]}, "buckets")

    def action_permissions(self) -> None:
        if not self.writes_ready():
            return
        panel = self.panel("keys")
        key = panel.selected_key()
        if self.active_tab != "keys" or key is None:
            self.set_status("Select a key on the Keys screen.", "warn")
            return
        name = dict(panel.visible_rows)[key][0].plain()
        self.push_screen(FormModal(
            f"Bucket access for key {name}",
            [("bucket", "Bucket name", "Required", ""),
             ("grant", "Grant", "None",
              "Letters: r read, w write, o owner. For example rw."),
             ("revoke", "Revoke", "None", "Same letters.")]),
            lambda values: self._set_permissions(key, name, values))

    def _set_permissions(self, key: str, name: str,
                         values: Optional[Dict[str, str]]) -> None:
        if not values or not values["bucket"]:
            return
        bucket = self.resolve_bucket(values["bucket"])
        if bucket is None:
            return
        for endpoint, letters in (("AllowBucketKey", values["grant"]),
                                  ("DenyBucketKey", values["revoke"])):
            flags = {"read": "r" in letters.lower(),
                     "write": "w" in letters.lower(),
                     "owner": "o" in letters.lower()}
            if any(flags.values()):
                self.run_write(endpoint, f"key {name} on {values['bucket']}",
                               None, {"accessKeyId": key,
                                      "bucketId": bucket["id"],
                                      "permissions": flags}, "keys")

    def action_delete_item(self) -> None:
        if not self.writes_ready():
            return
        tab = self.active_tab
        panel = self.panel(tab)
        key = panel.selected_key()
        if tab not in ("buckets", "keys") or key is None:
            self.set_status("Select a bucket or a key to delete.", "warn")
            return
        name = dict(panel.visible_rows)[key][0].plain()
        kind = "bucket" if tab == "buckets" else "key"
        self.push_screen(ConfirmModal(
            f"Delete {kind} {name}",
            f"This permanently deletes the {kind} {name}."
            + (" Its objects become unreachable." if tab == "buckets" else ""),
            require=name),
            lambda ok: self._delete(tab, kind, key, name) if ok else None)

    def _delete(self, tab: str, kind: str, key: str, name: str) -> None:
        self.run_write("DeleteBucket" if kind == "bucket" else "DeleteKey",
                       f"{kind} {name}", {"id": key}, None, tab)

    def action_stage_role(self) -> None:
        if not self.writes_ready():
            return
        if self.active_tab != "layout":
            self.set_status("Stage works on the Layout screen.", "warn")
            return
        key = self.panel("layout").selected_key()
        self.push_screen(FormModal(
            "Stage a node role",
            [("node", "Node ID", "Required", "The full 64-character ID."),
             ("zone", "Zone", "Required", ""),
             ("capacity", "Capacity", "Gateway (no storage)",
              "For example 7TB. Leave empty for a gateway-only node."),
             ("tags", "Tags", "None", "Comma-separated.")],
            note=f"Highlighted node: {key}" if key else ""),
            self._stage_role)

    def _stage_role(self, values: Optional[Dict[str, str]]) -> None:
        if not values or not values["node"] or not values["zone"]:
            return
        try:
            capacity = garage_client.parse_size(values["capacity"])
        except ValueError as error:
            self.set_status(str(error), "error")
            return
        tags = [t.strip() for t in values["tags"].split(",") if t.strip()]
        self.run_write("UpdateClusterLayout", f"node {short(values['node'])}",
                       None, {"parameters": None, "roles": [{
                           "id": values["node"], "zone": values["zone"],
                           "capacity": capacity, "tags": tags}]}, "layout")

    def action_preview_layout(self) -> None:
        if not self.writes_ready():
            return

        def work() -> None:
            try:
                result = self.client.call("PreviewClusterLayoutChanges")
            except garage_client.GarageError as error:
                self.call_from_thread(self.set_status, str(error), "error")
                return
            lines = ((result or {}).get("message")
                     or [str((result or {}).get("error", "No changes."))])
            self.call_from_thread(self.push_screen,
                                  InfoModal("Layout preview", "\n".join(lines)))

        self.run_worker(work, thread=True, group="preview", exclusive=True)

    def action_apply_layout(self) -> None:
        if not self.writes_ready():
            return
        try:
            layout = self.client.call("GetClusterLayout")
        except garage_client.GarageError as error:
            self.set_status(str(error), "error")
            return
        if not layout.get("stagedRoleChanges"):
            self.set_status("No staged changes to apply.", "warn")
            return
        version = layout["version"] + 1
        self.push_screen(ConfirmModal(
            "Apply layout",
            f"Apply {len(layout['stagedRoleChanges'])} staged change(s) as "
            f"layout version {version}. Data may start moving between nodes.",
            require="apply"),
            lambda ok: self.run_write(
                "ApplyClusterLayout", f"layout v{version}", None,
                {"version": version}, "layout") if ok else None)

    def action_revert_layout(self) -> None:
        if not self.writes_ready():
            return
        self.push_screen(ConfirmModal(
            "Revert staged changes", "Discard every staged layout change."),
            lambda ok: self.run_write("RevertClusterLayout", "staged layout",
                                      None, None, "layout") if ok else None)
