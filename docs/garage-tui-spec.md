# Garage TUI: Specification

Status: **Built and deployed to `root@garage` on 2026-11-26. All phases are implemented and tested. Owner review pending.**

Related: dev ADR 0004 (Python source), 0005 (command line), 0020 (terminal colors), 0027 (repository boundaries); `garage-ansible-runbook.md`; `remote-backup-plan.md`.

---

## 1. Summary

| Item | Value |
|---|---|
| Purpose | Terminal dashboard for the Garage S3 object store on `root@garage`, with guarded write actions |
| Runs on | `root@garage` (Raspberry Pi 3), over SSH, inside `tmux` |
| Talks to | Garage admin API **v2** at `http://127.0.0.1:3903` (Garage 2.x) |
| Language | Python 3, Textual; the API client uses only the standard library |
| Files | `garage_tui.py` (script), `garage_client.py` (API client), `garage_tui_app.py` (Textual screens), all in the `infrastructure` repo root |
| Tests | `tests/test_garage_client.py`, `tests/test_garage_tui_app.py`, `fake_garage_server.py` (test support) |
| Default mode | Read-only; writes need `--allow-writes` |
| Out of scope | Object browsing (use `stu`), metrics graphs, repair and scrub launching, per-node table statistics |

---

## 2. Target Environment

| Fact | Value | Source |
|---|---|---|
| Hardware | Raspberry Pi 3 Model B Rev 1.2, aarch64, 905 MB RAM | `/proc/device-tree/model`, `free -m` |
| OS and Python | Debian 13 (trixie), Python 3.13.5 | `/etc/os-release`, `python3 --version` |
| Garage | `dxflrs/garage:v2.6.0` in Docker Compose (`/home/pi/garage/docker-compose.yml`), host network | `docker inspect garage` |
| Cluster | One node, `replication_factor = 1`, `db_engine = "sqlite"`, zone `local`, 7.0 TB capacity | `/etc/garage/garage.toml`, `garage status` |
| Buckets | `temp`, `hosted-apps`, `truenas-backup`, `pics`, `music`, `backups` | `garage bucket list` |
| Admin API | `api_bind_addr = "127.0.0.1:3903"`; not reachable from the network | `/etc/garage/garage.toml` |
| S3 API | `0.0.0.0:3900`; TrueNAS (`192.168.0.13`) writes to it | `ss -ltn` |
| Install | `/opt/garage-tui/`: venv (Textual 8.2.8), the three program files, `read-token`, `write-token` (mode 0600), `garage_tui.log` | `ls -la /opt/garage-tui` |
| Memory | The TUI uses about 48 MB resident; the Pi has about 500 MB available | `ps`, `free -m` |

---

## 3. Reference Material

| Source | Used for |
|---|---|
| [Garage admin API reference](https://garagehq.deuxfleurs.fr/documentation/reference-manual/admin-api/) | Authentication, versions |
| [Garage admin API v2 OpenAPI](https://garagehq.deuxfleurs.fr/api/garage-admin-v2.json) | Endpoints, request and response shapes (spec version v2.6.0) |
| [khairul169/garage-webui](https://github.com/khairul169/garage-webui) | Feature inventory (section 6). Repository archived 2026-11-22. |
| [Migrating from 1.0 to 2.0](https://garagehq.deuxfleurs.fr/documentation/working-documents/migration-2/) | Upgrade procedure (section 4) |

---

## 4. Prerequisite: Garage v2.6.0

Upgraded from v1.0.1 on 2026-11-26. Verified: `/health` returns "Garage is fully operational", `GetClusterHealth` returns `healthy` with 256 of 256 partitions ok, six buckets listed, one S3 write, read and delete succeeded with a temporary key. A cold copy of the v1.0.1 metadata and config is at `/mnt/usbhd/garage-backup-v1.0.1-20261126`. The upgrade procedure is in `garage-ansible-runbook.md` section 9.

---

## 5. Goals and Non-Goals

| Goals | Non-Goals |
|---|---|
| One screen answers "is the cluster healthy?" | Object upload, download, or browsing |
| Browse nodes, layout, buckets, keys, workers, block errors | Metrics graphs and alerting |
| Safe, confirmed key, bucket, and layout changes over SSH | A web UI or multi-user login |
| Stay usable on a slow, busy node | Managing the Garage container or its config file |

---

## 6. Features

| garage-webui feature | Fit | TUI treatment |
|---|---|---|
| Garage health status | Yes | Overview |
| Cluster and layout management | Yes | Layout screen: view, stage a node, preview, apply, revert |
| Create, update, or view bucket information | Yes | Buckets screen: view, create, quota, aliases, delete |
| Integrated objects/bucket browser | No | Uses the S3 API with separate credentials. The bucket detail shows an `stu` command for it. |
| Create and assign access keys | Yes | Keys screen: view, create, grant, revoke, delete |

Additions: Workers, Blocks, Nodes, token expiry, CSV export, filter, sort, a glossary for every column.

Admin API operations the client can call (`garage_client.ENDPOINTS`):

| Kind | Operations | Token |
|---|---|---|
| Read (13) | `GetClusterStatus`, `GetClusterHealth`, `GetClusterStatistics`, `GetClusterLayout`, `GetClusterLayoutHistory`, `PreviewClusterLayoutChanges`, `ListBucketsInfo`, `GetBucketInfo`, `ListKeysInfo`, `GetCurrentAdminTokenInfo`, `GetNodeInfo`, `ListWorkers`, `ListBlockErrors` | Read |
| Write (13) | `CreateBucket`, `UpdateBucket`, `DeleteBucket`, `AddBucketAlias`, `RemoveBucketAlias`, `CreateKey`, `UpdateKey`, `DeleteKey`, `AllowBucketKey`, `DenyBucketKey`, `UpdateClusterLayout`, `ApplyClusterLayout`, `RevertClusterLayout` | Write |

`GetKeyInfo` is not called, so a secret key is never requested; `ListKeysInfo` returns keys without secrets. `GetNodeStatistics` is not called (section 12).

---

## 7. Connection and Credentials

| Setting | Flag | Default |
|---|---|---|
| Admin API URL | `--url` | `http://127.0.0.1:3903` |
| Read token file | `--token-file` | `/opt/garage-tui/read-token` |
| Write token file | `--write-token-file` | `/opt/garage-tui/write-token` (read only with `--allow-writes`) |
| Writes | `--allow-writes` | off |
| Dry run | `-n`, `--dry-run` | off; needs `--allow-writes` |
| Refresh interval | `--interval` | 5 seconds (minimum 2) |
| Ordinary read timeout | `--timeout` | 15 seconds |
| RPC and write timeout | `--node-timeout` | 120 seconds |
| S3 endpoint and region shown in the `stu` command | `--s3-endpoint`, `--s3-region` | `http://127.0.0.1:3900`, `garage` |
| Token scope list | `--print-scope read` or `write` | prints the comma-separated operation names |
| Request log | `--debug` | writes `garage_tui_debug.log` next to the script |

| Rule | Detail |
|---|---|
| Read token | `garage-tui-read`: scope of the 13 read operations, 90-day expiry |
| Write token | `garage-tui-write`: scope of the 13 write operations, 30-day expiry. Read only when `--allow-writes` is set. |
| Token source | A file, mode 0600, owned by root. The TUI refuses a file readable by group or others and prints `chmod 600 <file>`. |
| No token on the command line or in an environment variable | Keeps it out of the process list and shell history |
| Token never displayed or logged | Redacted in every message; the audit and debug logs hold no token |
| Read-only enforcement | The client raises `WriteBlocked` before any request when `--allow-writes` is off. Garage also refuses writes with the read token (403). |
| Expiry | The Nodes screen shows the days left on the read token; under 14 days is amber, past expiry is red |

Create the tokens (run on the Pi, the token appears once):

```
docker exec garage /garage admin-token create -q --expires-in 90d --scope "$(/opt/garage-tui/venv/bin/python /opt/garage-tui/garage_tui.py --print-scope read)" garage-tui-read
```

> [!NOTE]
> Remember to save the output to `/opt/garage-tui/read-token` with `chmod 600`, and repeat with `write`, `30d` and `garage-tui-write` for the write token. Replace the tokens before they expire.

---

## 8. Screens

| Key | Screen | Content | Refresh |
|---|---|---|---|
| `1` | Overview | Health, partitions, object totals; per node: state, zone, capacity, free space, resync queue, version | Every interval |
| `2` | Layout | Current roles, staged changes, history | On demand |
| `3` | Buckets | Name, ID, aliases, objects, size, quota, keys, unfinished uploads; detail with keys and the `stu` command | On demand |
| `4` | Keys | Name, ID, created, expiry, bucket count; detail with bucket permissions | On demand |
| `5` | Workers | Every background worker: state, queue, errors, last error, progress | Every 3 intervals |
| `6` | Blocks | Blocks that failed to sync | On demand |
| `7` | Nodes | Version, Rust version, database engine, free space, resync queue; token expiry | On demand |
| `?` | Help | Key bindings and the meaning of every column on screen | |
| `q` | Quit | | |

| Behavior | Rule |
|---|---|
| Refresh | `r` refreshes the active screen. Requests run in background threads, so the screen stays usable while a slow request runs. |
| Filter | `/` filters the visible table on text in any column; `Esc` clears it |
| Sort | `s` cycles ascending and descending through each column; numbers sort as numbers |
| Export | `e` writes the visible table to `garage_<screen>_<date>_<time>.csv` in the current directory |
| Empty state | Names the filter that produced it |
| Glossary | Each column header has an entry in `GLOSSARY`. Moving the cursor onto a cell shows its column's explanation in the status line. A test fails when a column has none. |
| Stale data | A failed refresh keeps the last data and the status line shows `STALE, data is <age> old` with the reason |
| Colors | Green OK, amber (`#ffaf00`) warning, red down; the label is always text (`OK`, `WARN`, `DRAIN`, `DOWN`) (ADR 0020) |

---

## 9. Write Actions

Keys work only with `--allow-writes`. Without it, each key shows "Writes are disabled. Start with --allow-writes." and sends nothing.

| Screen | Key | Action | Confirmation |
|---|---|---|---|
| Buckets | `n` | Create bucket | Form |
| Buckets | `u` | Set size and object quotas (empty means no limit) | Form |
| Buckets | `a`, `x` | Add or remove a global alias | Form |
| Buckets | `d` | Delete bucket | Type the bucket name |
| Keys | `n` | Create key; the secret is shown once in a dialog | Form |
| Keys | `p` | Grant or revoke read, write, owner on a bucket | Form |
| Keys | `d` | Delete key | Type the key name |
| Layout | `g` | Stage a node role (node ID, zone, capacity, tags) | Form |
| Layout | `v` | Preview staged changes (`PreviewClusterLayoutChanges`) | none; read-only |
| Layout | `y` | Apply staged changes as the next layout version | Type `apply` |
| Layout | `z` | Revert staged changes | Confirm |

| Rule | Detail |
|---|---|
| `--dry-run` | Shows the request (method, path, body) in a dialog and sends nothing |
| One write at a time | No bulk actions |
| Waiting | Writes wait up to `--node-timeout`. A write that times out says the change may still have been applied and to refresh. |
| Secret keys | Shown once; never written to disk, the audit log, or the debug log |
| Audit log | Each write appends `<UTC time> <operation> <target> <ok, error <status>, or no response>` to `garage_tui.log` next to the script |

---

## 10. Technical Design

| Area | Decision |
|---|---|
| Layout | `garage_tui.py` parses arguments with the standard library only, then imports `garage_client` and `garage_tui_app` inside `main()` (ADR 0004). `--help`, `--version` and `--print-scope` work without Textual. |
| Command line | `argparse`, `-h`, `-v/--version`, exit through `sys.exit(main())`; usage errors exit 2, fatal errors exit 1 on stderr (ADR 0005) |
| HTTP | `urllib.request`; no `requests` dependency |
| Dependencies | `textual` in `requirements.txt` |
| Startup check | Before the screen opens, `GetClusterStatus` is called, waiting up to 30 seconds. A rejected token, an unreachable API, a timeout, or a 404 (Garage older than 2.0.0) prints one plain message to stderr and exits 1. |
| Versions | Garage 2.x; Textual 8.2.8 on Python 3.13 (Pi) and 3.15 (tests) |
| Pi 3 budget | About 48 MB resident; 3 requests per Overview refresh at 0.5 to 1.5 seconds each under load |

---

## 11. Deployment on the Pi

**Starting Host & Directory:** the Mac, `~/dev/infrastructure`, for the copy step; `root@garage` for the rest.

| Step | Command |
|---|---|
| 1. Install `tmux` | `apt-get install -y tmux` |
| 2. Create the venv | `mkdir -p /opt/garage-tui && python3 -m venv /opt/garage-tui/venv` |
| 3. Install Textual | `/opt/garage-tui/venv/bin/pip install textual` |
| 4. Copy the files (Mac) | `scp garage_tui.py garage_client.py garage_tui_app.py root@garage:/opt/garage-tui/` |
| 5. Create and save both tokens | Section 7 |
| 6. Run read-only | `tmux new -A -s garage /opt/garage-tui/venv/bin/python /opt/garage-tui/garage_tui.py` |
| 6. Run with writes | `tmux new -A -s garage /opt/garage-tui/venv/bin/python /opt/garage-tui/garage_tui.py --allow-writes` |

Expected output of the first line when the TUI starts, before the screen opens:

```
Connected to Garage v2.6.0 at http://127.0.0.1:3903
```

---

## 12. Behavior on a Busy Pi

Observed on the Pi with the TrueNAS sync running and a resync queue of about 287,000 blocks.

| Request | Time | Decision |
|---|---|---|
| Overview requests (`GetClusterStatus`, `GetClusterHealth`, `GetClusterStatistics`) | 0.5 to 2.3 seconds each | Refresh every interval |
| `ListBucketsInfo`, `ListKeysInfo`, layout requests | 0.4 to 1.5 seconds | On demand |
| `ListWorkers` | 2.5 to 10 seconds | Refresh every 3 intervals |
| `GetNodeInfo` | 3 to 12 seconds | On demand |
| `ListBlockErrors` | 37 to 41 seconds | On demand; `--node-timeout` is 120 seconds |
| `GetNodeStatistics` | No answer within 240 seconds | Not called |
| Writes | Several seconds | Wait up to `--node-timeout` |

When the cluster RPC is saturated, `garage` CLI commands and node-scoped admin calls fail with "Handshake timeout"; the screens show the error and keep the previous data.

---

## 13. Acceptance Tests

`pytest tests/test_garage_client.py tests/test_garage_tui_app.py` runs against a fake admin API that records every request. Result: **83 passed**.

| # | Test | Result |
|---|---|---|
| 1 | `-h`, `-v`, `--print-scope` work without Textual installed | Pass |
| 2 | Wrong token | Pass: exit 1, "401 token rejected", no traceback, token not echoed |
| 3 | Server fails after the first load | Pass: data kept, status `STALE`, recovers on refresh |
| 4 | Every screen and every write key without `--allow-writes` | Pass: only read operations reach the server, all with the read token |
| 5 | Write key without `--allow-writes` | Pass: nothing sent, "Writes are disabled" |
| 6 | Key requests | Pass: no secret key parameter |
| 7 | `--dry-run` | Pass: dialog shows the request, server sees nothing |
| 8 | Layout apply | Pass: refused with nothing staged; needs the typed word `apply`; one request with version + 1 |
| 9 | Create key | Pass: secret shown once; absent from the screen after, the audit log, and the debug log |
| 10 | Token file mode 644 | Pass: refused with `chmod 600 <file>` |
| 11 | Statuses without color | Pass: labels are text |
| 12 | Token value in screen text, audit log, debug log | Pass: not found |
| 13 | Garage 1.x (404) | Pass: "Garage 2.0.0 or later", exit 1 |
| 14 | Write timeout | Pass: message says the change may have been applied; audit line says `no response` |
| 15 | Delete bucket or key | Pass: OK stays disabled until the exact name is typed |
| 16 | Every column header has a glossary entry | Pass |

Run on the Pi (2026-11-26) with temporary objects: create, quota, add and remove alias, create key with the secret dialog, grant, revoke, delete key, delete bucket, stage, preview, revert layout, dry run, filter, sort, CSV export, help. The six buckets, the one key and layout version 1 were unchanged afterward.

---

## 14. Decisions

| # | Decision | Date |
|---|---|---|
| 1 | Python 3 with Textual | 2026-11-26 |
| 2 | Runs on the Pi, not the Mac | 2026-11-26 |
| 3 | Writes supported, off by default | 2026-11-26 |
| 4 | Lives in the `infrastructure` repo | 2026-11-26 |
| 5 | Bucket detail shows a `stu` hand-off command | 2026-11-26 |
| 6 | No metrics screen | 2026-11-26 |
| 7 | Targets admin API v2; the Pi runs Garage v2.6.0 | 2026-11-26 |
| 8 | Standard-library HTTP client; no `requests` | 2026-11-26 |
| 9 | Per-node statistics and repair launching are not included | 2026-11-26 |

---

## 15. Open Items

| Item | Detail |
|---|---|
| Master admin token | `admin_token` in `garage.toml` has scope `*` and never expires. The TUI uses scoped tokens, so it can be removed (needs a Garage restart, about 9 minutes). |
| `garage.toml` mode | 644; holds the RPC secret and the master token. |
| `garage_tui` Ansible role | Not written; steps are in section 11. |
