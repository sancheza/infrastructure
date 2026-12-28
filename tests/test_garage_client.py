"""Tests for garage_client: read and write separation, errors, tokens, helpers."""

import json
import os
import stat

import pytest

import fake_garage_server as fake
import garage_client


@pytest.fixture(name="server")
def server_fixture():
    """Runs a fake Garage admin API for one test."""
    garage = fake.FakeGarage()
    yield garage
    garage.stop()


def make_client(server, **kwargs):
    """Builds a client for the fake server."""
    return garage_client.GarageClient(
        server.url, fake.READ_TOKEN, fake.WRITE_TOKEN, timeout=2,
        node_timeout=2, **kwargs)


def test_read_uses_the_read_token_and_encodes_the_query(server):
    """A read request carries the read token and the node parameter."""
    client = make_client(server)
    reply = client.call("GetNodeInfo", {"node": fake.NODE})
    assert reply["success"][fake.NODE]["hostname"] == "testnode"
    request = server.requests[-1]
    assert request.method == "GET"
    assert request.path == "/v2/GetNodeInfo"
    assert request.query == {"node": fake.NODE}
    assert request.auth == f"Bearer {fake.READ_TOKEN}"


def test_post_read_sends_its_body(server):
    """ListWorkers is a POST that reads; it sends its JSON body."""
    client = make_client(server)
    client.call("ListWorkers", {"node": fake.NODE}, {"busyOnly": False})
    request = server.requests[-1]
    assert request.method == "POST"
    assert request.body == {"busyOnly": False}


def test_write_is_blocked_without_allow_writes_and_sends_nothing(server):
    """A write raises before any request is made."""
    client = make_client(server)
    with pytest.raises(garage_client.WriteBlocked):
        client.call("CreateBucket", None, {"globalAlias": "x"})
    assert not server.requests


@pytest.mark.parametrize("name", garage_client.WRITE_SCOPE)
def test_every_write_endpoint_is_blocked_by_default(server, name):
    """No write endpoint can be reached without allow_writes."""
    client = make_client(server)
    with pytest.raises(garage_client.WriteBlocked):
        client.call(name, {"id": "x"}, {})
    assert not server.requests


def test_dry_run_returns_the_request_and_sends_nothing(server):
    """In dry-run mode a write returns what it would send."""
    client = make_client(server, allow_writes=True, dry_run=True)
    result = client.call("DeleteBucket", {"id": "abc"})
    assert isinstance(result, garage_client.DryRun)
    assert result.method == "POST" and result.path == "/v2/DeleteBucket?id=abc"
    assert not server.requests


def test_write_uses_the_write_token(server):
    """A write carries the write token, never the read token."""
    client = make_client(server, allow_writes=True)
    client.call("CreateBucket", None, {"globalAlias": "x"})
    assert server.requests[-1].auth == f"Bearer {fake.WRITE_TOKEN}"


def test_empty_post_sends_an_empty_body(server):
    """A POST without a body still sends a request (RevertClusterLayout)."""
    client = make_client(server, allow_writes=True)
    client.call("RevertClusterLayout")
    assert server.requests[-1].method == "POST"


@pytest.mark.parametrize("status,needle", [
    (401, "401 token rejected"), (403, "not allowed to call"),
    (404, "Garage 2.0.0 or later")])
def test_http_errors_give_a_plain_message(server, status, needle):
    """401, 403 and 404 explain what to check."""
    server.status_override = status
    client = make_client(server)
    with pytest.raises(garage_client.GarageApiError) as caught:
        client.call("GetClusterStatus")
    assert needle in str(caught.value)
    assert caught.value.status == status


def test_a_wrong_token_is_rejected(server):
    """The fake server rejects an unknown token with 401."""
    client = garage_client.GarageClient(server.url, "wrong-token", timeout=2)
    with pytest.raises(garage_client.GarageApiError) as caught:
        client.call("GetClusterStatus")
    assert caught.value.status == 401
    assert "wrong-token" not in str(caught.value)


def test_connection_refused_is_reported(server):
    """A dead server raises a connection error that names the URL."""
    url = server.url
    server.stop()
    client = garage_client.GarageClient(url, fake.READ_TOKEN, timeout=1)
    with pytest.raises(garage_client.GarageConnectionError) as caught:
        client.call("GetClusterStatus")
    assert url in str(caught.value)


def test_a_slow_node_times_out_with_a_clear_message(server):
    """A request that outlasts the timeout says the node may be busy."""
    server.delay = 1.5
    client = garage_client.GarageClient(server.url, fake.READ_TOKEN, timeout=0.3)
    with pytest.raises(garage_client.GarageConnectionError) as caught:
        client.call("GetClusterStatus")
    assert "timed out" in str(caught.value)


def test_node_requests_use_the_longer_timeout(server):
    """A node-scoped request waits for node_timeout, not timeout."""
    server.delay = 0.6
    client = garage_client.GarageClient(
        server.url, fake.READ_TOKEN, timeout=0.2, node_timeout=3)
    assert client.call("GetNodeInfo", {"node": fake.NODE})
    with pytest.raises(garage_client.GarageConnectionError):
        client.call("GetClusterStatus")


def test_tokens_are_redacted(server):
    """redact() removes both tokens from any text."""
    client = make_client(server)
    text = f"x {fake.READ_TOKEN} y {fake.WRITE_TOKEN}"
    assert fake.READ_TOKEN not in client.redact(text)
    assert fake.WRITE_TOKEN not in client.redact(text)


def test_audit_log_records_writes_only_and_no_secrets(server, tmp_path):
    """Each write adds one line; reads add none; no token or secret appears."""
    audit = tmp_path / "audit.log"
    client = make_client(server, allow_writes=True, audit_path=str(audit))
    client.call("GetClusterStatus")
    assert not audit.exists()
    client.call("CreateKey", None, {"name": "new-key"}, target="key new-key")
    text = audit.read_text()
    assert text.count("\n") == 1
    assert "CreateKey key new-key ok" in text
    assert fake.SECRET not in text
    assert fake.WRITE_TOKEN not in text and fake.READ_TOKEN not in text


def test_debug_log_has_no_tokens(server, tmp_path):
    """The debug log lists requests without credentials."""
    debug = tmp_path / "debug.log"
    client = make_client(server, debug_path=str(debug))
    client.call("GetClusterStatus")
    text = debug.read_text()
    assert "GetClusterStatus" in text
    assert fake.READ_TOKEN not in text


def test_token_file_must_be_private(tmp_path):
    """A group- or world-readable token file is refused with the fix."""
    path = tmp_path / "token"
    path.write_text("abc\n")
    os.chmod(path, 0o644)
    with pytest.raises(garage_client.TokenFileError) as caught:
        garage_client.load_token(str(path))
    assert f"chmod 600 {path}" in str(caught.value)
    os.chmod(path, 0o600)
    assert garage_client.load_token(str(path)) == "abc"


def test_token_file_errors(tmp_path):
    """Missing and empty token files raise TokenFileError."""
    with pytest.raises(garage_client.TokenFileError):
        garage_client.load_token(str(tmp_path / "missing"))
    path = tmp_path / "empty"
    path.write_text("\n")
    os.chmod(path, 0o600)
    with pytest.raises(garage_client.TokenFileError):
        garage_client.load_token(str(path))
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


def test_scopes_split_reads_from_writes():
    """The two token scopes are disjoint and together list every endpoint."""
    read, write = set(garage_client.READ_SCOPE), set(garage_client.WRITE_SCOPE)
    assert not read & write
    assert read | write == set(garage_client.ENDPOINTS)
    for name in read:
        assert name.startswith(("Get", "List", "Preview")), name
    for name in write:
        assert name.startswith(("Create", "Update", "Delete", "Add", "Remove",
                                "Allow", "Deny", "Apply", "Revert")), name


def test_fixtures_cover_every_endpoint():
    """The fake server answers every endpoint the client knows."""
    assert set(garage_client.ENDPOINTS) <= set(fake.fixtures())


@pytest.mark.parametrize("text,expected", [
    ("", None), ("500", 500), ("10G", 10 * 1024 ** 3), ("1.5TB", 1_500_000_000_000),
    ("2 GiB", 2 * 1024 ** 3)])
def test_parse_size(text, expected):
    """Sizes accept bare bytes and unit suffixes."""
    assert garage_client.parse_size(text) == expected


@pytest.mark.parametrize("text", ["abc", "10X", "-5", "1..2"])
def test_parse_size_rejects_nonsense(text):
    """Text that is not a size raises ValueError with an example."""
    with pytest.raises(ValueError) as caught:
        garage_client.parse_size(text)
    assert "examples" in str(caught.value)


def test_formatting_helpers():
    """Bytes and ages read naturally."""
    assert garage_client.human_bytes(None) == "-"
    assert garage_client.human_bytes(7 * 1024 ** 4) == "7.0 TiB"
    assert garage_client.human_bytes(512) == "512 B"
    assert garage_client.human_age(None) == "-"
    assert garage_client.human_age(45) == "45s"
    assert garage_client.human_age(3 * 3600) == "3h"
    assert json.dumps(garage_client.human_age(86400 * 3)) == '"3d"'


def test_writes_wait_for_the_long_timeout(server):
    """A slow write is not abandoned after the short read timeout."""
    server.delay = 0.6
    client = garage_client.GarageClient(
        server.url, fake.READ_TOKEN, fake.WRITE_TOKEN, timeout=0.2,
        node_timeout=3, allow_writes=True)
    assert client.call("CreateBucket", None, {"globalAlias": "x"}) is not None


def test_a_write_timeout_says_the_change_may_have_applied(server, tmp_path):
    """After a write times out the message says to refresh, and the audit says no response."""
    server.delay = 1.2
    audit = tmp_path / "audit.log"
    client = garage_client.GarageClient(
        server.url, fake.READ_TOKEN, fake.WRITE_TOKEN, timeout=0.2,
        node_timeout=0.4, allow_writes=True, audit_path=str(audit))
    with pytest.raises(garage_client.GarageConnectionError) as caught:
        client.call("CreateBucket", None, {"globalAlias": "x"},
                    target="bucket x")
    assert "may still have been applied" in str(caught.value)
    assert audit.read_text().strip().endswith("CreateBucket bucket x no response")
