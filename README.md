# Infrastructure & Network Utilities

A collection of scripts and tools designed for network administration, performance monitoring, and infrastructure configuration. These utilities cover macOS, Linux, and Windows environments.

Browse all 26 tools grouped by topic in [`tools.html`](tools.html) (generated from [`tools_catalog.toml`](tools_catalog.toml) via [`scripts/build_tool_directory.py`](scripts/build_tool_directory.py)).

## Repository Contents

| Category                      | Script                                                     | OS                  | Language   | Description                                                      |
|-------------------------------|------------------------------------------------------------|---------------------|------------|------------------------------------------------------------------|
| Network Discovery & Auditing  | **[network_scanner.py](#network-inventory-scanner)**       | Linux/macOS         | Python     | Subnet scanner with ARP & Nmap integration.                      |
| Network Discovery & Auditing  | **[proxmox_net_check.sh](#proxmox-lxc-network-auditor)**   | Proxmox             | Bash       | Rapidly audit network interfaces for LXC containers.             |
| Performance & Connectivity    | **[check_latency.py](#high-precision-latency-tester)**     | Linux/macOS         | Python     | Detailed latency and packet loss analysis tool.                  |
| Performance & Connectivity    | **[check_latency_win.ps1](#windows-latency-tester)**       | Windows             | PowerShell | Windows-native latency monitor with reports.                     |
| Performance & Connectivity    | **[check_wifi.sh](#wi-fi-signal-monitor)**                 | macOS/Linux/Windows | Bash       | Live RSSI dashboard with running signal-quality stats.           |
| Performance & Connectivity    | **[wifi_diag.py](#wi-fi-diagnostics)**                     | macOS/Linux         | Python     | Finds why Wi-Fi drops or stalls despite a strong signal.         |
| Performance & Connectivity    | **[monitor_smb.sh](#macos-smb--wi-fi-monitor)**            | macOS               | Bash       | Side-by-side monitoring of SMB and Wi-Fi quality.                |
| Infrastructure Configuration  | **[pihole_importer.py](#pi-hole-v6-reservation-importer)** | Pi-hole             | Python     | Bulk importer for static DHCP/DNS into Pi-hole v6.               |
| Infrastructure Configuration  | **[macaddr_reservation_service.py](#macaddr-reservation-service)** | Pi-hole     | Python     | Authenticated HTTP service that adds host reservations.          |
| Service Alerting & Monitoring | **[tvh_kuma_monitor.sh](#tvheadend--uptime-kuma-monitor)** | Linux (systemd)     | Bash       | Watches Tvheadend logs and pushes up/down status to Uptime Kuma. |
| Service Alerting & Monitoring | **[scripts/kuma_status.py](#uptime-kuma-headless-status)** | Linux/macOS         | Python     | Headless inspection of Uptime Kuma monitors and active incidents. |
| Operations & Lifecycle        | **[scripts/pve_ops.py](#proxmox-ve-lifecycle-operations)** | Proxmox VE          | Python     | Least-privilege API power lifecycle operations for Proxmox guests. |
| Operations & Lifecycle        | **[scripts/proxmox_safe_reboot.py](#proxmox-safe-reboot)** | Proxmox VE          | Python     | Shut down all running VMs/LXCs cleanly and reboot the hypervisor. |
| Operations & Lifecycle        | **[scripts/ai_ops_ro_ssh.py](#read-only-ssh-via-openbao-ca)** | Linux / macOS   | Python     | Connect as `ai-ops-ro` using an ephemeral OpenBao-signed SSH cert. |
| Infrastructure Configuration  | **[scripts/install_ai_ops_ro.sh](#read-only-linux-account-installer)** | Linux  | Bash       | Provision `ai-ops-ro` and OpenBao SSH User CA trust on `.10–.50`. |
| Backup                        | **[hosted_backup.py](#hosted-app-backup)**                 | Linux (systemd)     | Python     | Backs up hosted apps to restic repositories from per-app manifests. |

---

## Using These Tools on Windows

**You do not need WSL or a Linux distribution.** Install [Git for Windows](https://git-scm.com/download/win) and run the Bash script from **Git Bash**.

| Tool | On Windows |
|---|---|
| `check_wifi.sh` | Git Bash: `./check_wifi.sh` |
| `check_latency_win.ps1` | PowerShell: `.\check_latency_win.ps1` |
| `check_latency.py` | Use `check_latency_win.ps1` instead |
| `wifi_diag.py`, `network_scanner.py`, `monitor_smb.sh` | Not supported |

To install Git for Windows and start the Wi-Fi monitor from PowerShell:

```powershell
winget install --id Git.Git -e
& "C:\Program Files\Git\bin\bash.exe" ./check_wifi.sh
```

In PowerShell, plain `bash` starts WSL, not Git Bash, so use the full path.

`check_wifi.sh` does not need Location services. If it shows `~` values and stays at `n/a (waiting for data...)`, it has fallen back to `netsh`, which does: turn on **Location services** and **Let desktop apps access your location** in Settings > Privacy & security > Location.

**Readings can be stale on Windows.** With Location off, the signal value may only refresh when the computer rejoins the network. A value that never changes (`StdDev: 0.0`) does not show that the link is stable.

**If you want WSL anyway:** use Debian (`wsl --install -d Debian`), a small and widely supported distribution. Clone the repository inside WSL, because a Windows checkout can have CRLF line endings that Linux Bash rejects. WSL does not give Linux tools direct access to the Wi-Fi adapter, so it does not make `wifi_diag.py` work.

---

## Tool Details & Usage

### Network Discovery & Auditing

#### Network Inventory Scanner
**File:** `network_scanner.py`

https://github.com/user-attachments/assets/eb88e7a8-faef-427b-aaa4-ca444bc93742

What it does: a two-stage device inventory for a local subnet. Stage 1 sends a raw ARP sweep (via Scapy) across the given CIDR range to quickly find every live host's IP and MAC — this works even for devices that block ping. Stage 2 hands those discovered IPs to Nmap (`-O -Pn -sT -p 22,80 -T4`) to fingerprint OS, hostname, and MAC vendor, and to check whether SSH (22) and HTTP (80) are open. Results are printed as a sorted, color-coded table (Rich) and can be dumped to CSV for record-keeping.

Why it's useful: answers "what's actually on my network right now" in one pass — handy for auditing unknown devices, spotting rogue hosts, confirming IoT gear you expect is present, or building a baseline inventory you can diff against later.

- **Setup (once per machine):** `brew install uv` (or see [uv installation](https://docs.astral.sh/uv/getting-started/installation/)). The first run downloads the packages.
- **Usage:** `./network_scanner.py [cidr] [--export] [-v]`
- **Watch for devices coming online:** `./network_scanner.py [cidr] --watch [--interval 15] [--dry-run]`
  - Prints time, `NEW` or `seen before`, IP, MAC and name, and plays a short chiptune. Ctrl-C stops it.
  - Starts with a 60-second preliminary scan (`--baseline`). Power on your device after it says to.
  - The preliminary scan is saved to `cache/baseline.json` and reused. For a fresh one: `rm cache/baseline.json`.
  - Your own IP address is not scanned.
  - Devices seen during the preliminary scan are not reported. Each other device is reported once per run.
  - Seen devices are kept in `data/seen_devices.json` (change with `--state-file`). Copy the file to back it up.
  - `cidr` — subnet to scan, e.g. `192.168.1.0/24` (default: `192.168.0.0/24`)
  - `--export` — also write results to `network_inventory.csv` in the current directory
  - Asks for the `sudo` password (scanning needs raw-socket access). Needs Nmap installed and on `PATH`; only works on the local broadcast domain (ARP doesn't route).
  - Example: `./network_scanner.py 192.168.1.0/24 --export`

#### Proxmox LXC Network Auditor
**File:** `proxmox_net_check.sh`

What it does: walks a range of Proxmox container IDs, reads each container's `/etc/pve/lxc/<CTID>.conf`, and prints the CTID next to its raw `net0:` line (bridge, VLAN, IP/DHCP mode, firewall flag, etc.) for any CTID whose config file exists.

Why it's useful: on a host running dozens of LXCs, it's the fastest way to eyeball every container's network setup at once — e.g. confirming which CTs are still on the old bridge before a migration, or spotting one with a stale static IP — without opening each config file by hand.

- **Usage:** `./proxmox_net_check.sh [-s START_ID] [-e END_ID]` — must be run on the Proxmox VE host itself.
  - `-s, --start <ID>` — starting CTID (default: 100)
  - `-e, --end <ID>` — ending CTID (default: 130)
  - `-h, --help` / `-v, --version`
  - Example: `./proxmox_net_check.sh -s 200 -e 250`

### Performance & Connectivity Monitoring

#### High-Precision Latency Tester
**File:** `check_latency.py`

What it does: wraps the system `ping` with a fast, configurable interval (as low as fractions of a second) for the whole test duration, then parses the summary line for min/avg/max/stddev round-trip time and exact packet-loss percentage.

Why it's useful: a normal 1-ping-per-second check can miss brief drops. Pinging much more frequently over a longer window surfaces intermittent packet loss and jitter that would otherwise hide between samples — useful for diagnosing flaky Wi-Fi, a marginal ISP line, or VPN instability before escalating to your ISP or ripping out hardware.

- **Usage:** `python3 check_latency.py [-d DURATION] [-t TARGET] [-i INTERVAL]`
  - `-d, --duration` — test length in minutes (default: 10)
  - `-t, --target` — host/IP to ping (default: `8.8.8.8`)
  - `-i, --interval` — seconds between pings (default: 0.2)
  - Examples: `python3 check_latency.py` (default 10-min run against 8.8.8.8) · `python3 check_latency.py -d 5 -t 1.1.1.1` · `python3 check_latency.py -i 0.5`

#### Windows Latency Tester
**File:** `check_latency_win.ps1`

What it does: the Windows-native counterpart to `check_latency.py`, built on `Test-Connection` since Windows has no raw `ping -i <fractional>` equivalent. Pings once per second for the chosen duration, then computes packet loss, min/avg/max latency, and jitter (stddev), and writes a timestamped `NetworkTest_<timestamp>.txt` report to the Desktop (falling back to the current directory if the Desktop path isn't writable).

Why it's useful: gives Windows users the same latency/packet-loss visibility as the macOS/Linux script, plus a saved report file you can attach to a support ticket or compare across days.

- **Usage:** `.\check_latency_win.ps1 [-TargetHost <host>] [-DurationMinutes <n>]`
  - `-TargetHost` — host/IP to ping (default: `8.8.8.8`)
  - `-DurationMinutes` — test length in minutes (default: 10)
  - First run may require: `Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope CurrentUser`
  - Example: `.\check_latency_win.ps1 -TargetHost "1.1.1.1" -DurationMinutes 15`

#### Wi-Fi Signal Monitor
**File:** `check_wifi.sh`

What it does: a live, in-place (non-scrolling) terminal dashboard of Wi-Fi RSSI. It samples the signal once per second, colors the current reading by quality (Excellent/Good/Fair/Poor/Bad), and keeps a running min/max/mean/median/std-dev over the whole session, plus a printed key explaining the thresholds. It auto-detects the platform: macOS reads real dBm via `wdutil` (needs `sudo`); Linux reads real dBm via `iw`/`iwconfig`, falling back to `nmcli`'s 0-100% quality (converted to an approximate dBm, marked with `~`) if neither is present; Windows (via WSL, Git Bash, MSYS2, or Cygwin) reads real dBm from the Windows WLAN API through `powershell.exe`, falling back to `netsh.exe`'s approximate 0-100% quality.

Why it's useful: the running stats make it easy to tell a one-off dip from a chronically weak spot — point it at a laptop while walking around a house or office to find dead zones, decide where to place an access point/mesh node, or verify a channel change or antenna adjustment actually helped (falling std-dev = more stable link).

- **Usage:** `sudo ./check_wifi.sh` (macOS, requires root) or `./check_wifi.sh` (Linux/Windows, no sudo needed) — Ctrl+C to stop.

#### Wi-Fi Diagnostics
**File:** `wifi_diag.py`

Read-only dashboard that checks channel overlap, duplicate broadcasts, failed packets, this computer's link and IP settings, and packet loss to several targets at once.

| Task | Command |
|---|---|
| Dashboard | `./wifi_diag.py` |
| Dashboard with a spot test | `./wifi_diag.py --spot-test` |
| Print findings | `./wifi_diag.py --report` |
| Save a baseline | `./wifi_diag.py --spot-test --json > wifi_diag_before.json` |
| Show what would be contacted | `./wifi_diag.py --dry-run` |

| Requirement | Detail |
|---|---|
| Python | 3.11 or later, with `pip install -r requirements.txt` |
| ASUS access points (MediaTek radios) | SSH key login |
| Other access points | Listed by hand in `wifi_diag.toml` (copy `wifi_diag.example.toml`) |
| Channel busy on macOS | Run `sudo -v` first, then the tool without `sudo` |

Walkthrough and result meanings: [docs/wifi_diag.rst](docs/wifi_diag.rst).

> [!NOTE]
> `wifi_diag.toml` and `wifi_diag_*.json` hold network names and addresses. Git ignores both.

#### macOS SMB & Wi-Fi Monitor
**File:** `monitor_smb.sh`

What it does: polls every 5 seconds and prints, side-by-side, (1) each mounted SMB share's mount point, connection status, negotiated protocol version, and session-reconnect count via `smbutil statshares -a`, and (2) current Wi-Fi RSSI, noise floor, and derived SNR via the Apple80211 private framework (`airport -I`).

Why it's useful: SMB drops on macOS are frequently caused by a marginal Wi-Fi link, but the two symptoms show up in unrelated tools. Watching them together makes it obvious when a share disconnects (rising reconnect count) at the same moment SNR craters — confirming Wi-Fi as the root cause instead of the file server.

- **Usage:** `./monitor_smb.sh` — Ctrl+C to stop. Edit `WIFI_INTERFACE` (default `en0`) in the script if your Wi-Fi adapter has a different BSD device name.

### Infrastructure Configuration

#### Pi-hole v6 Reservation Importer
**File:** `pihole_importer.py`

What it does: bulk-imports static DHCP reservations and local DNS records into Pi-hole v6's `/etc/pihole/pihole.toml` from a plain `MAC,IP,Hostname` CSV/text file. It strictly validates every MAC (any common separator style), IPv4 address, and hostname/FQDN before touching anything, and aborts the whole run on the first invalid line. Before writing, it diffs the incoming entries against what's already in `pihole.toml` and reports four buckets — identical, conflicting (same IP/MAC/hostname but mismatched details), Pi-hole-only, and file-only — so nothing is silently overwritten. It always takes a timestamped backup (`pihole.toml.YYYYMMDD-HHMMSS`) before writing, and restarts the Pi-hole FTL service afterward so the new records take effect. It's idempotent — re-running with the same file is a no-op.

Why it's useful: hand-editing `pihole.toml` for dozens of static reservations is slow and error-prone (one bad MAC breaks DHCP for everyone). This turns "add these 40 devices" into a single reviewable command, with a safety net (backup + conflict report) if something in the file doesn't match reality.

- **Usage:** `sudo python3 pihole_importer.py [input_file] [--export] [--audit] [-v]`
  - `input_file` — path to the `MAC,IP,Hostname` file (default: `macaddr.txt`)
  - `--export` — dump Pi-hole's *current* entries to `macaddr.<timestamp>.csv` (useful for taking a snapshot or seeding a new input file)
  - `--audit` — compare the input file against Pi-hole without writing anything, showing same/conflicting/only-in-Pi-hole/only-in-file
  - Requires the `toml` Python package (`pip install toml` or `sudo apt install python3-toml`) and write access to `/etc/pihole/pihole.toml`, so it needs `sudo` on most systems.
  - Example: `sudo python3 pihole_importer.py ./reservations.txt`

#### macaddr Reservation Service
**Files:** `macaddr_reservation_service.py`, `macaddr-reservation-service.service`

What it does: a companion microservice to `pihole_importer.py` that lets callers query and add host reservations over HTTP instead of hand-editing `macaddr.txt`. `GET /reservations?mac=…&hostname=…` queries whether a reservation already exists, returning its IP (or 404/409) under a read lock without modifying files or executing the importer. `POST /reservations` with a MAC, a hostname, and a `host_type` (matched case-insensitively against one of the `# Label .START to .END` section headers in `macaddr.txt`) allocates the first free IP in that section's range, inserts `MAC,IP,HOSTNAME` immediately after the previous IP in numeric order, and runs `pihole_importer.py` against the updated file. Reservations are add-only — an existing MAC, IP, or hostname is never edited or removed, and a duplicate MAC or hostname is rejected with the IP it's already using. `GET /reservations/all` returns every reservation; the Wi-Fi and switch tools use it and keep a saved copy in `~/.cache/macaddr-reservations/`. `GET /healthz` is an unauthenticated liveness check. Every write is preceded by a timestamped backup and an advisory file lock serializes concurrent requests. Built on the standard library only (`http.server`), with no third-party dependencies.

Why it's useful: turns "check or reserve the next free IP for this new device" into authenticated API calls — from a provisioning script, an onboarding flow, an AI assistant, or a one-off `curl` — without SSH access to the Pi-hole host or a risk of hand-editing `macaddr.txt` out of order.

- **Auth:** separates write operations and read queries across distinct bearer tokens:
  - Write token (`MACADDR_SERVICE_TOKEN` or `--token-file`): authorizes `POST /reservations`.
  - Read token (`MACADDR_SERVICE_READ_TOKEN` or `--read-token-file`): authorizes `GET /reservations` and `GET /reservations/all`. A read token never authorizes writes.
  Generate both tokens and restrict them to root:
  ```bash
  # Write token
  openssl rand -hex 32 > /root/scripts/macaddr_service_token
  chmod 600 /root/scripts/macaddr_service_token

  # Read token
  openssl rand -hex 32 > /root/scripts/macaddr_service_read_token
  chmod 600 /root/scripts/macaddr_service_read_token
  ```
  Setting `MACADDR_SERVICE_TOKEN` and `MACADDR_SERVICE_READ_TOKEN` environment variables overrides the respective token files.
- **Network trust:** the service only accepts connections from `--allowed-cidr` (default `192.168.0.0/24`); every other source is silently dropped at the TCP level. It must run as root (Pi-hole's DHCP/DNS reservations and the systemd restart both require it), so `--allowed-cidr` — narrowed further with a host firewall if needed — is the primary control keeping it off anything but the trusted management network.
- **Usage:** `sudo python3 macaddr_reservation_service.py [--port PORT] [--allowed-cidr CIDR] [--reservations-file PATH] [--importer-path PATH] [--token-file PATH] [--read-token-file PATH] [-v]`
  - `--reservations-file` — path to `macaddr.txt` (default: `/root/scripts/macaddr.txt`)
  - `--importer-path` — path to `pihole_importer.py` (default: `/root/scripts/pihole_importer.py`)
  - `--token-file` — path to write token file (default: `/root/scripts/macaddr_service_token`)
  - `--read-token-file` — path to read token file (default: `/root/scripts/macaddr_service_read_token`)
  - `--port` — TCP port to listen on (default: `8600`)
  - `--allowed-cidr` — only accept connections from this network (default: `192.168.0.0/24`)
  - Example read query:
    ```bash
    curl -sS "http://192.168.0.8:8600/reservations?mac=AA:BB:CC:DD:EE:FF&hostname=newhost" \
      -H "Authorization: Bearer $READ_TOKEN"
    ```
  - Example write reservation:
    ```bash
    curl -sS -X POST http://192.168.0.8:8600/reservations \
      -H "Authorization: Bearer $WRITE_TOKEN" \
      -H "Content-Type: application/json" \
      -d '{"mac": "AA:BB:CC:DD:EE:FF", "hostname": "newhost", "host_type": "Servers"}'
    ```
    Add `"dry_run": true` to preview the allocated IP without writing anything.
- **Install as a service:**
  ```bash
  sudo cp macaddr_reservation_service.py macaddr-reservation-service.service pihole_importer.py /root/scripts/
  sudo cp macaddr-reservation-service.service /etc/systemd/system/
  sudo systemctl enable --now macaddr-reservation-service.service
  ```
  Check status/logs with `systemctl status macaddr-reservation-service` / `journalctl -u macaddr-reservation-service -f`.
- **Full docs:** architecture, a step-by-step how-to, and troubleshooting — see [Documentation](#documentation) below.

### Service Alerting & Monitoring

#### Tvheadend / Uptime Kuma Monitor
**Files:** `tvh_kuma_monitor.sh`, `tvh_recording_mail.py`, `tvh-monitor.service`

What it does: runs as a systemd service that (1) tails `journalctl` for the `tvheadend` syslog identifier in real time, filtering out routine noise (`spawn:`/`frame=` lines); (2) on any remaining error/warning/critical log line, strips it down to a clean message and pushes a "down" status plus that message to an Uptime Kuma push monitor, then auto-clears back to "up" after 55 seconds (long enough for Kuma to register the down event, short enough to self-heal without manual intervention); and (3) in parallel, sends an "up" heartbeat every 50 seconds whenever no error is currently active, so Kuma's push monitor (which expects a heartbeat at least every 60s) never times out and flags the host itself as unreachable.

A failed recording is emailed as `Recording failed: <show> (<channel>): <reason>` and leaves the monitor up. This needs `SMTP_USERNAME` and `SMTP_PASSWORD` in `/usr/local/bin/.env` (mode 0600), without spaces in the values; without it, or when sending fails, the failure is pushed as down.

Why it's useful: Tvheadend can fail quietly (a tuner drops, a muxer crashes) with nothing but a log line to show for it. This turns that log line into an actual alert in Uptime Kuma (and whatever notification channels Kuma is wired to — Slack, email, push, etc.) without needing to poll or watch logs manually.

- **Usage:**
  On `tvheadend-lxc`, the `tvheadend` role in `sancheza/iac` does steps 1 and 3; change the scripts here, then copy them to the role.

  1. Copy `tvh_kuma_monitor.sh` and `tvh_recording_mail.py` to `/usr/local/bin/` and make them executable.
  2. Create `/usr/local/bin/.env` (not tracked in this repo) with `KUMA_URL=http://<host>:3001/api/push/<key>` — the script refuses to start and logs a critical error via `logger` if this is missing.
  3. Install and start the service:
     ```bash
     sudo cp tvh-monitor.service /etc/systemd/system/
     sudo systemctl enable --now tvh-monitor.service
     ```
  4. Check status/logs with `systemctl status tvh-monitor` / `journalctl -u tvh-monitor -f`.

### Operations & Lifecycle

#### Proxmox Safe Reboot
**File:** `scripts/proxmox_safe_reboot.py`

What it does: cleanly shuts down every running QEMU VM and LXC container on a Proxmox VE host in parallel over a single multiplexed SSH `ControlMaster` connection (or locally on the host with `--local`), verifies zero guests remain running, flushes filesystems (`sync`), and reboots the hypervisor—falling back to `reboot -f` when host PID 1 `systemd` is wedged and refuses D-Bus reboots.

- **Usage:** `python3 scripts/proxmox_safe_reboot.py [--host HOST] [--timeout SECONDS] [--local] [--no-reboot] [--no-force-reboot] [--dry-run]`
  - `python3 scripts/proxmox_safe_reboot.py --dry-run`
  - `python3 scripts/proxmox_safe_reboot.py`
  - `python3 scripts/proxmox_safe_reboot.py --host root@192.168.0.6 --timeout 180`
  - `python3 scripts/proxmox_safe_reboot.py --local --no-reboot`
- **Tests:** `pytest tests/test_proxmox_safe_reboot.py`

#### Read-Only SSH via OpenBao CA
**File:** `scripts/ai_ops_ro_ssh.py`

What it does: logs in to OpenBao using the `ai-ops-ro-ssh` AppRole (`BAO_SSH_ROLE_ID` and `BAO_SSH_SECRET_ID` from `.env.ai` or the environment), generates an ephemeral Ed25519 keypair in a temporary directory, has OpenBao sign a 15-minute user certificate (`ssh/sign/ai-ops-ro`), executes `ssh` as `ai-ops-ro@<host>`, and deletes the keypair and certificate on exit.

- **Usage:** `python3 scripts/ai_ops_ro_ssh.py --host <host> [--dry-run] [-- <command...>]`
  - `python3 scripts/ai_ops_ro_ssh.py --host 192.168.0.23 --dry-run`
  - `python3 scripts/ai_ops_ro_ssh.py --host 192.168.0.23 -- journalctl -n 20 --no-pager`
- **Tests:** `pytest tests/test_ai_ops_ro_ssh.py`

#### Read-Only Linux Account Installer
**File:** `scripts/install_ai_ops_ro.sh`

What it does: provisions the locked-password `ai-ops-ro` Linux account (`adm`, `systemd-journal`, and `NOPASSWD: docker logs *`), installs an OpenBao SSH User CA (`TrustedUserCAKeys`), and can remove legacy static `authorized_keys` across `192.168.0.10 - .50` (excluding `.17` and `.18` by default).

- **Defaults:** with no flags it uses `~/.ssh/id_ed25519_ai_ops.pub` when present and adds the `sudo docker logs *` rule. Pass `--no-docker-logs` to skip the sudoers rule. Each report line shows the host's reverse-DNS name; pass `--no-hostnames` to print the IP only. On a terminal, lines are colored (green = already provisioned, amber = changes pending or unreachable, red = error); colors are off when piped, with `NO_COLOR`, or `TERM=dumb`.
- **Usage:** `./scripts/install_ai_ops_ro.sh [--ca-pubkey FILE] [--pubkey FILE] [--remove-static-keys] [--docker-logs|--no-docker-logs] [--no-hostnames] [--range N-M] [--host IP] [--sudo] [--dry-run]`
  - `./scripts/install_ai_ops_ro.sh --host 192.168.0.23 --admin-user asanchez --sudo`
  - `./scripts/install_ai_ops_ro.sh --ca-pubkey /tmp/openbao-ssh-ca.pub --host 192.168.0.23 --admin-user asanchez --sudo`
  - `./scripts/install_ai_ops_ro.sh --remove-static-keys --host 192.168.0.23 --admin-user asanchez --sudo`
- **Tests:** `pytest tests/test_ai_ops_ro_ssh.py` && `shellcheck scripts/install_ai_ops_ro.sh`

### Backup

#### Hosted App Backup
**Status:** removed from the Proxmox guests, which Proxmox Backup Server backs up nightly. Still the backup tool for hosts that PBS cannot back up, such as the Garage Pi. Also used to restore existing restic snapshots.

**Files:** `hosted_backup.py`, `hosted-backup.service`, `hosted-backup.timer`, `hosted-backup-maintenance.service`, `hosted-backup-maintenance.timer`

What it does: backs up every hosted app on a host to its own restic repository (S3 or a mounted path), driven by `/opt/<app>/backup.toml`. For each SQLite database it takes an online copy, empties the tables the manifest lists as re-creatable, vacuums and integrity-checks the copy, and stages it with the listed files under a fixed path before the restic backup. Retention is 7 daily and 4 weekly snapshots. One run holds a lock, so two runs never overlap. Standard library only; needs the `restic` package. Specified in `~/dev/docs/hosting-standard.md` section 9. Full guide: [`docs/hosted_backup.rst`](docs/hosted_backup.rst); `hosted-backup --help` covers everyday use.

| Command | Purpose |
|---|---|
| `run [app] [-n]` | Back up one app, or every app with a manifest. `-n` reports what would be backed up and creates nothing. |
| `list <app>` | List snapshots. |
| `restore <app> --snapshot latest --target <dir>` | Restore into an empty scratch directory outside the app directory. |
| `check [app] [--read-data-subset 5%]` | Check repository integrity. |
| `prune [app] [-n]` | Apply retention and remove unreferenced data. |

- **Credentials:** `/etc/hosted-backup/backup.env`, mode 600 (the tool refuses a looser mode): `S3_ENDPOINT`, `S3_BUCKET`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `RESTIC_PASSWORD`. For a mounted repository use `REPO_BASE` (and `REQUIRE_MOUNT`) instead of the S3 keys.
- **Install:** `scp hosted_backup.py root@<host>:/usr/local/bin/hosted-backup`, `chmod 755` it, copy the four units to `/etc/systemd/system`, then `systemctl enable --now hosted-backup.timer hosted-backup-maintenance.timer`. The daily timer runs at 03:15 local time; the maintenance timer (prune and a 5% integrity check) runs Sunday 04:30.
- **Usage:**
  ```bash
  hosted-backup run --dry-run
  hosted-backup run ticketsniper
  hosted-backup restore ticketsniper --snapshot latest --target /tmp/restore-test
  ```
- **Tests:** `pytest test_hosted_backup.py` (a fake `restic` records the calls; no network).

---

## Documentation

Full Sphinx docs for every tool in this repo are in `docs/`. Rebuild with:
```bash
cd docs && sphinx-build -b html . _build
```
Then open `docs/_build/index.html`. `macaddr_reservation_service.py` has a
deeper, multi-page treatment (`docs/macaddr_reservation_service/`) since
it's an HTTP service with its own security model; every other tool gets
one reference page.

## Dependencies

Install Python dependencies via:
```bash
pip install -r requirements.txt
```

- **Nmap**: Required for `network_scanner.py`.
- **macOS tools**: `wdutil`, `smbutil`, `airport` (all standard on macOS, used by `check_wifi.sh` and `monitor_smb.sh`).
- **Linux Wi-Fi tools** (for `check_wifi.sh`): `iw` or `iwconfig` (wireless-tools) for real dBm, or `nmcli` (NetworkManager) as an approximate fallback.
- **Windows**: `powershell.exe` (built-in) for `check_wifi.sh` and `check_latency_win.ps1`; `netsh.exe` is the fallback for `check_wifi.sh`. PowerShell execution policy may need `RemoteSigned` for the latency script.

## License & Contributing

- This project is licensed under the **MIT License**. See [LICENSE](LICENSE) for details.
- Contributions are welcome! Please read [CONTRIBUTING.md](CONTRIBUTING.md) for guidelines.
