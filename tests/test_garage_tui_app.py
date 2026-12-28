"""Tests for the Garage TUI: screens, read-only enforcement, writes, secrets.

The app runs under Textual's test pilot against a fake admin API that records
every request.
"""

import asyncio
import os
import re
from typing import Any, Awaitable, Callable

import pytest
from textual.widgets import Button, Input, Static

import fake_garage_server as fake
import garage_client
import garage_tui
import garage_tui_app

TAB_KEYS = {"overview": "1", "layout": "2", "buckets": "3", "keys": "4",
            "workers": "5", "blocks": "6", "nodes": "7"}


@pytest.fixture(name="server")
def server_fixture():
    """Runs a fake Garage admin API for one test."""
    garage = fake.FakeGarage()
    yield garage
    garage.stop()


def make_client(server, tmp_path, **kwargs):
    """Builds a client with audit and debug logs in the test folder."""
    return garage_client.GarageClient(
        server.url, fake.READ_TOKEN, fake.WRITE_TOKEN, timeout=2, node_timeout=2,
        audit_path=str(tmp_path / "audit.log"),
        debug_path=str(tmp_path / "debug.log"), **kwargs)


def run_app(server, tmp_path, scenario: Callable[..., Awaitable[Any]],
            **client_args: Any) -> Any:
    """Starts the app, runs a scenario, and returns its result."""
    client = make_client(server, tmp_path, **client_args)
    app = garage_tui_app.GarageApp(
        client, interval=60, s3_endpoint="http://127.0.0.1:3900",
        s3_region="garage", export_dir=str(tmp_path))

    async def go() -> Any:
        async with app.run_test(size=(180, 50)) as pilot:
            await settle(app, pilot)
            return await scenario(app, pilot)

    return asyncio.run(go())


async def settle(app, pilot) -> None:
    """Waits for background loads and writes to finish and draws the screen."""
    await app.workers.wait_for_complete()
    await pilot.pause()
    await app.workers.wait_for_complete()
    await pilot.pause()


async def goto(app, pilot, tab: str) -> None:
    """Switches to a screen and waits for its data."""
    await pilot.press(TAB_KEYS[tab])
    await settle(app, pilot)


async def type_text(pilot, text: str) -> None:
    """Types text one character at a time."""
    for char in text:
        await pilot.press(char)


def text_of(widget) -> str:
    """Returns the plain text a widget shows."""
    return str(widget.render())


def status(app) -> str:
    """Returns the status line text."""
    return text_of(app.query_one("#status", Static))


def test_overview_shows_health_and_the_node(server, tmp_path):
    """The Overview screen reports health and one row per node."""
    async def scenario(app, pilot):
        panel = app.panel("overview")
        info = text_of(panel.query_one(".info", Static))
        assert "Cluster OK" in info and "healthy" in info
        assert "partitions all ok 256/256" in info
        assert "objects 1,203" in info
        assert panel.table.row_count == 1
        row = [c.plain() for c in panel.data.rows[0]]
        assert row[1] == "testnode" and row[4] == "OK"
        assert "1,234" in row[8]

    run_app(server, tmp_path, scenario)


@pytest.mark.parametrize("tab,rows", [
    ("overview", 1), ("layout", 1), ("buckets", 2), ("keys", 1),
    ("workers", 3), ("blocks", 0), ("nodes", 1)])
def test_every_screen_loads(server, tmp_path, tab, rows):
    """Each screen draws its table from the API."""
    async def scenario(app, pilot):
        await goto(app, pilot, tab)
        panel = app.panel(tab)
        assert panel.data is not None and panel.error is None
        assert panel.table.row_count == rows
        if rows == 0:
            assert text_of(panel.query_one(".empty", Static)) == \
                "No block errors."

    run_app(server, tmp_path, scenario)


def test_without_allow_writes_only_read_requests_are_sent(server, tmp_path):
    """Visiting every screen and pressing every write key sends no write."""
    async def scenario(app, pilot):
        for tab in TAB_KEYS:
            await goto(app, pilot, tab)
            for key in "ndua" "xpgvyz":
                await pilot.press(key)
                await settle(app, pilot)
                assert "Writes are disabled" in status(app)
        assert app.screen.__class__.__name__ == "Screen"

    run_app(server, tmp_path, scenario)
    assert server.names()
    assert not set(server.names()) & set(garage_client.WRITE_SCOPE)
    assert set(server.names()) <= set(garage_client.READ_SCOPE)
    assert all(r.auth == f"Bearer {fake.READ_TOKEN}" for r in server.requests
               if r.path.startswith("/v2/"))


def test_buckets_screen_shows_details_and_the_stu_hand_off(server, tmp_path):
    """The highlighted bucket's keys and the stu command appear below the table."""
    async def scenario(app, pilot):
        await goto(app, pilot, "buckets")
        detail = text_of(app.panel("buckets").query_one(".detail", Static))
        assert "client-key RW-" in detail
        assert "stu -e http://127.0.0.1:3900 -r garage -b backups" in detail
        row = [c.plain() for c in app.panel("buckets").data.rows[0]]
        assert row[0] == "backups" and row[3] == "1,200"
        assert row[5] == "9.3 GiB"

    run_app(server, tmp_path, scenario)


def test_keys_screen_never_asks_for_secrets(server, tmp_path):
    """Key requests do not ask for secret key material and none is shown."""
    async def scenario(app, pilot):
        await goto(app, pilot, "keys")
        assert app.panel("keys").table.row_count == 1
        assert fake.SECRET not in app.export_screenshot()

    run_app(server, tmp_path, scenario)
    keys_requests = [r for r in server.requests if "Key" in r.path]
    assert keys_requests
    assert all("showSecretKey" not in r.query for r in keys_requests)


def test_workers_screen_reports_states_and_errors(server, tmp_path):
    """Busy, idle and throttled workers appear; workers with errors are counted."""
    async def scenario(app, pilot):
        await goto(app, pilot, "workers")
        panel = app.panel("workers")
        states = [c[3].plain() for c in panel.data.rows]
        assert states == ["busy", "idle", "throttled 5s"]
        info = text_of(panel.query_one(".info", Static))
        assert "3 worker(s)" in info and "1 busy" in info and "1 with errors" in info
        assert "read failed (2m ago)" in panel.data.rows[1][7].plain()

    run_app(server, tmp_path, scenario)


def test_a_node_that_fails_shows_its_error_and_the_rest_still_loads(
        server, tmp_path):
    """A per-node error appears in the info line instead of failing the screen."""
    server.responses["ListWorkers"] = {
        "success": {}, "error": {fake.NODE: "RPC timeout"}}

    async def scenario(app, pilot):
        await goto(app, pilot, "workers")
        info = text_of(app.panel("workers").query_one(".info", Static))
        assert "RPC timeout" in info

    run_app(server, tmp_path, scenario)


def test_nodes_screen_shows_token_expiry(server, tmp_path):
    """The Nodes screen shows the token name and the days left."""
    async def scenario(app, pilot):
        await goto(app, pilot, "nodes")
        info = text_of(app.panel("nodes").query_one(".info", Static))
        assert "garage-tui-read" in info and "expires in" in info
        row = [c.plain() for c in app.panel("nodes").data.rows[0]]
        assert row[4] == "1.90.0" and row[5] == "sqlite" and row[8] == "1,234"

    run_app(server, tmp_path, scenario)


def test_filter_sort_and_empty_state(server, tmp_path):
    """Filtering narrows the rows and the empty state names the filter."""
    async def scenario(app, pilot):
        await goto(app, pilot, "buckets")
        panel = app.panel("buckets")
        await pilot.press("slash")
        await type_text(pilot, "music")
        await pilot.pause()
        assert panel.table.row_count == 1
        assert panel.visible_rows[0][1][0].plain() == "music"
        await pilot.press("escape")
        await pilot.pause()
        assert panel.table.row_count == 2
        panel.filter_text = "zzz"
        panel.render_rows()
        assert "match the filter 'zzz'" in text_of(
            panel.query_one(".empty", Static))
        panel.filter_text = ""
        panel.render_rows()
        await pilot.press("s")
        assert panel.sort_column == 0 and not panel.sort_reverse
        assert [r[1][0].plain() for r in panel.visible_rows] == \
            ["backups", "music"]
        await pilot.press("s")
        assert panel.sort_reverse
        assert [r[1][0].plain() for r in panel.visible_rows] == \
            ["music", "backups"]

    run_app(server, tmp_path, scenario)


def test_numeric_columns_sort_by_value(server, tmp_path):
    """Objects sort as numbers, not as text."""
    async def scenario(app, pilot):
        await goto(app, pilot, "buckets")
        panel = app.panel("buckets")
        panel.sort_column, panel.sort_reverse = 3, False
        panel.render_rows()
        assert [r[1][3].plain() for r in panel.visible_rows] == ["3", "1,200"]

    run_app(server, tmp_path, scenario)


def test_csv_export_writes_the_visible_rows(server, tmp_path):
    """E writes the filtered table to a CSV file with a header."""
    async def scenario(app, pilot):
        await goto(app, pilot, "buckets")
        await pilot.press("e")
        assert "Wrote 2 row(s)" in status(app)

    run_app(server, tmp_path, scenario)
    files = [f for f in os.listdir(tmp_path) if f.endswith(".csv")]
    assert len(files) == 1
    lines = open(tmp_path / files[0], encoding="utf-8").read().splitlines()
    assert lines[0].startswith("Bucket,ID,Aliases,Objects,Size,Quota")
    assert len(lines) == 3


def test_a_failed_refresh_keeps_the_data_and_marks_it_stale(server, tmp_path):
    """After the server fails, the table stays and the status says STALE."""
    async def scenario(app, pilot):
        panel = app.panel("overview")
        assert panel.table.row_count == 1
        server.status_override = 500
        await pilot.press("r")
        await settle(app, pilot)
        assert panel.error and panel.table.row_count == 1
        assert str(panel.freshness()).startswith("STALE")
        server.status_override = None
        await pilot.press("r")
        await settle(app, pilot)
        assert panel.error is None
        assert str(panel.freshness()).startswith("Updated")

    run_app(server, tmp_path, scenario)


def test_a_rejected_token_shows_on_the_status_line(server, tmp_path):
    """A token that stops working produces a plain message, not a traceback."""
    async def scenario(app, pilot):
        server.tokens.clear()
        await pilot.press("r")
        await settle(app, pilot)
        assert "401 token rejected" in str(app.panel("overview").freshness())

    run_app(server, tmp_path, scenario)


def test_every_column_header_has_a_glossary_entry(server, tmp_path):
    """A column without an explanation fails this test."""
    client = make_client(server, tmp_path)
    app = garage_tui_app.GarageApp(client)
    for tab, loader in app._loaders.items():  # pylint: disable=protected-access
        data = loader()
        for column in data.columns:
            assert column in garage_tui_app.GLOSSARY, (tab, column)


def test_help_screen_lists_keys_and_column_meanings(server, tmp_path):
    """The help dialog explains the keys and each column on screen."""
    async def scenario(app, pilot):
        await pilot.press("question_mark")
        await pilot.pause()
        body = " ".join(text_of(w) for w in app.screen.query(Static))
        assert "--allow-writes" in body
        assert "Resync queue:" in body
        await pilot.press("escape")

    run_app(server, tmp_path, scenario)


def test_cell_focus_shows_the_column_explanation(server, tmp_path):
    """Moving onto a cell explains its column in the status line."""
    async def scenario(app, pilot):
        await goto(app, pilot, "overview")
        panel = app.panel("overview")
        panel.table.move_cursor(column=8)
        await pilot.pause()
        assert "Resync queue:" in status(app)

    run_app(server, tmp_path, scenario)


def test_no_token_reaches_the_screen(server, tmp_path):
    """Neither token appears in any rendered screen."""
    async def scenario(app, pilot):
        for tab in TAB_KEYS:
            await goto(app, pilot, tab)
            shot = app.export_screenshot()
            assert fake.READ_TOKEN not in shot
            assert fake.WRITE_TOKEN not in shot

    run_app(server, tmp_path, scenario, allow_writes=True)


def test_dry_run_shows_the_request_and_sends_nothing(server, tmp_path):
    """A dry-run write opens a dialog with the request; the server sees nothing."""
    async def scenario(app, pilot):
        await goto(app, pilot, "buckets")
        await pilot.press("n")
        await pilot.pause()
        await type_text(pilot, "newbucket")
        await pilot.press("enter")
        await settle(app, pilot)
        body = " ".join(text_of(w) for w in app.screen.query(Static))
        assert "POST /v2/CreateBucket" in body and "newbucket" in body

    run_app(server, tmp_path, scenario, allow_writes=True, dry_run=True)
    assert "CreateBucket" not in server.names()


def test_create_bucket_sends_one_request_and_is_audited(server, tmp_path):
    """Create bucket posts the alias with the write token and logs one line."""
    async def scenario(app, pilot):
        await goto(app, pilot, "buckets")
        await pilot.press("n")
        await pilot.pause()
        await type_text(pilot, "newbucket")
        await pilot.press("enter")
        await settle(app, pilot)
        assert "CreateBucket bucket newbucket: done" in status(app)

    run_app(server, tmp_path, scenario, allow_writes=True)
    sent = [r for r in server.requests if r.path.endswith("CreateBucket")]
    assert len(sent) == 1
    assert sent[0].body == {"globalAlias": "newbucket", "localAlias": None}
    assert sent[0].auth == f"Bearer {fake.WRITE_TOKEN}"
    audit = (tmp_path / "audit.log").read_text()
    assert audit.count("\n") == 1
    assert re.search(r"Z CreateBucket bucket newbucket ok$", audit.strip())


def test_delete_needs_the_typed_name(server, tmp_path):
    """Delete stays disabled until the exact name is typed."""
    async def scenario(app, pilot):
        await goto(app, pilot, "buckets")
        await pilot.press("d")
        await pilot.pause()
        assert app.screen.query_one("#ok", Button).disabled
        await pilot.press("enter")
        await settle(app, pilot)
        assert "DeleteBucket" not in server.names()
        await type_text(pilot, "wrong")
        assert app.screen.query_one("#ok", Button).disabled
        app.screen.query_one("#typed", Input).value = ""
        await type_text(pilot, "backups")
        assert not app.screen.query_one("#ok", Button).disabled
        await pilot.press("enter")
        await settle(app, pilot)

    run_app(server, tmp_path, scenario, allow_writes=True)
    sent = [r for r in server.requests if r.path.endswith("DeleteBucket")]
    assert len(sent) == 1 and sent[0].query == {"id": "b2" * 32}


def test_quota_form_sends_parsed_limits(server, tmp_path):
    """The quota form turns 5G and 100 into bytes and a count."""
    async def scenario(app, pilot):
        await goto(app, pilot, "buckets")
        await pilot.press("u")
        await pilot.pause()
        await type_text(pilot, "5G")
        await pilot.press("enter")
        await type_text(pilot, "100")
        await pilot.press("enter")
        await settle(app, pilot)

    run_app(server, tmp_path, scenario, allow_writes=True)
    sent = [r for r in server.requests if r.path.endswith("UpdateBucket")]
    assert sent[0].query == {"id": "b2" * 32}
    assert sent[0].body == {"quotas": {"maxSize": 5 * 1024 ** 3,
                                       "maxObjects": 100}}


def test_a_bad_quota_is_rejected_without_a_request(server, tmp_path):
    """Text that is not a size shows an error and sends nothing."""
    async def scenario(app, pilot):
        await goto(app, pilot, "buckets")
        await pilot.press("u")
        await pilot.pause()
        await type_text(pilot, "lots")
        await pilot.press("enter")
        await pilot.press("enter")
        await settle(app, pilot)
        assert "is not a size" in status(app)

    run_app(server, tmp_path, scenario, allow_writes=True)
    assert "UpdateBucket" not in server.names()


def test_grant_access_resolves_the_bucket_and_sends_flags(server, tmp_path):
    """Granting rw sends read and write true, owner false, with the bucket ID."""
    async def scenario(app, pilot):
        await goto(app, pilot, "keys")
        await pilot.press("p")
        await pilot.pause()
        await type_text(pilot, "backups")
        await pilot.press("enter")
        await type_text(pilot, "rw")
        await pilot.press("enter")
        await pilot.press("enter")
        await settle(app, pilot)

    run_app(server, tmp_path, scenario, allow_writes=True)
    sent = [r for r in server.requests if r.path.endswith("AllowBucketKey")]
    assert len(sent) == 1
    assert sent[0].body == {"accessKeyId": "GKtest1", "bucketId": "b2" * 32,
                            "permissions": {"read": True, "write": True,
                                            "owner": False}}
    assert "DenyBucketKey" not in server.names()
    lookup = [r for r in server.requests if r.path.endswith("GetBucketInfo")]
    assert lookup[0].query == {"globalAlias": "backups"}


def test_new_key_secret_is_shown_once_and_never_stored(server, tmp_path):
    """The secret appears in a dialog, then nowhere: screen, logs, or files."""
    async def scenario(app, pilot):
        await goto(app, pilot, "keys")
        await pilot.press("n")
        await pilot.pause()
        await type_text(pilot, "new-key")
        await pilot.press("enter")
        await settle(app, pilot)
        body = " ".join(text_of(w) for w in app.screen.query(Static))
        assert fake.SECRET in body
        await pilot.press("enter")
        await settle(app, pilot)
        assert fake.SECRET not in app.export_screenshot()
        assert fake.SECRET not in status(app)

    run_app(server, tmp_path, scenario, allow_writes=True)
    for name in os.listdir(tmp_path):
        assert fake.SECRET not in (tmp_path / name).read_text()


def test_layout_apply_needs_staged_changes_and_the_typed_word(server, tmp_path):
    """Apply refuses with nothing staged, and needs the word apply when staged."""
    async def scenario(app, pilot):
        await goto(app, pilot, "layout")
        await pilot.press("y")
        await settle(app, pilot)
        assert "No staged changes" in status(app)
        server.responses["GetClusterLayout"]["stagedRoleChanges"] = [{
            "id": fake.NODE, "zone": "local", "tags": [],
            "capacity": 8_000_000_000_000}]
        await pilot.press("r")
        await settle(app, pilot)
        staged = [r[0].plain() for r in app.panel("layout").data.rows]
        assert staged == ["Current", "Staged"]
        await pilot.press("y")
        await pilot.pause()
        assert app.screen.query_one("#ok", Button).disabled
        await type_text(pilot, "apply")
        await pilot.press("enter")
        await settle(app, pilot)

    run_app(server, tmp_path, scenario, allow_writes=True)
    sent = [r for r in server.requests if r.path.endswith("ApplyClusterLayout")]
    assert len(sent) == 1 and sent[0].body == {"version": 2}


def test_layout_preview_shows_the_server_message(server, tmp_path):
    """Preview opens a dialog with the planner's message."""
    server.responses["PreviewClusterLayoutChanges"] = {
        "message": ["Partitions move: 12"], "newLayout": {}, "statistics": None}

    async def scenario(app, pilot):
        await goto(app, pilot, "layout")
        await pilot.press("v")
        await settle(app, pilot)
        body = " ".join(text_of(w) for w in app.screen.query(Static))
        assert "Partitions move: 12" in body

    run_app(server, tmp_path, scenario, allow_writes=True)


def test_stage_role_sends_capacity_in_bytes(server, tmp_path):
    """The stage form sends the zone, parsed capacity and tags."""
    async def scenario(app, pilot):
        await goto(app, pilot, "layout")
        await pilot.press("g")
        await pilot.pause()
        await type_text(pilot, fake.NODE)
        await pilot.press("enter")
        await type_text(pilot, "site1")
        await pilot.press("enter")
        await type_text(pilot, "7TB")
        await pilot.press("enter")
        await type_text(pilot, "a, b")
        await pilot.press("enter")
        await settle(app, pilot)

    run_app(server, tmp_path, scenario, allow_writes=True)
    sent = [r for r in server.requests if r.path.endswith("UpdateClusterLayout")]
    assert sent[0].body == {"parameters": None, "roles": [{
        "id": fake.NODE, "zone": "site1", "capacity": 7_000_000_000_000,
        "tags": ["a", "b"]}]}


def test_start_fails_plainly_for_a_wrong_token(server, tmp_path, capsys):
    """main() exits 1 with a plain message when the token is rejected."""
    token = tmp_path / "token"
    token.write_text("not-a-valid-token\n")
    os.chmod(token, 0o600)
    code = garage_tui.main(["--url", server.url, "--token-file", str(token)])
    err = capsys.readouterr().err
    assert code == 1 and "401 token rejected" in err
    assert "not-a-valid-token" not in err and "Traceback" not in err


def test_start_fails_on_garage_1(server, tmp_path, capsys):
    """Against an older Garage the program asks for 2.0.0 or later."""
    server.status_override = 404
    token = tmp_path / "token"
    token.write_text(fake.READ_TOKEN + "\n")
    os.chmod(token, 0o600)
    code = garage_tui.main(["--url", server.url, "--token-file", str(token)])
    assert code == 1
    assert "Garage 2.0.0 or later" in capsys.readouterr().err


def test_start_refuses_a_shared_token_file(server, tmp_path, capsys):
    """A token file readable by others is refused with the chmod command."""
    token = tmp_path / "token"
    token.write_text(fake.READ_TOKEN + "\n")
    os.chmod(token, 0o644)
    code = garage_tui.main(["--url", server.url, "--token-file", str(token)])
    assert code == 1
    assert f"chmod 600 {token}" in capsys.readouterr().err
    assert not server.requests


def test_print_scope_lists_endpoint_names(capsys):
    """--print-scope prints the comma-separated scopes for the tokens."""
    assert garage_tui.main(["--print-scope", "read"]) == 0
    read = capsys.readouterr().out.strip().split(",")
    assert garage_tui.main(["--print-scope", "write"]) == 0
    write = capsys.readouterr().out.strip().split(",")
    assert read == garage_client.READ_SCOPE and write == garage_client.WRITE_SCOPE


def test_dry_run_requires_allow_writes(capsys):
    """--dry-run alone is a usage error."""
    assert garage_tui.main(["--dry-run"]) == 2
    assert "--allow-writes" in capsys.readouterr().err


def test_update_status_safe_during_modal_and_teardown(server, tmp_path):
    """update_status does not crash when a modal is open or #status is removed."""
    async def scenario(app, pilot):
        await goto(app, pilot, "buckets")
        await pilot.press("d")
        await pilot.pause()
        app.update_status()
        await pilot.press("escape")
        await pilot.pause()
        app.screen_stack[0].query_one("#status", Static).remove()
        app.update_status()

    run_app(server, tmp_path, scenario, allow_writes=True)
