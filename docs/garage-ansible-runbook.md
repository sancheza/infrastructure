# Garage on Raspberry Pi: Ansible Runbook

Status: **Role, playbook and tests written 2026-11-26 in `~/dev/iac` (uncommitted). A dry run against the reference Pi finished with no failures. Not yet applied to a new Pi. The TUI role is not written.**

Related: `garage-tui-spec.md`, `remote-backup-plan.md`, `~/dev/iac/README.md`.

---

## 1. Summary

| Item | Value |
|---|---|
| Goal | Install and configure a single-node Garage S3 store on a new Raspberry Pi with one command |
| Tool | Ansible. OpenTofu has nothing to provision for a Raspberry Pi. |
| Lives in | `~/dev/iac`: role `ansible/roles/garage`, playbook `ansible/playbooks/provision_garage_pi.yml`, inventory `ansible/inventory/garage_pis.ini` with `host_vars/`, tests `tests/test_garage_role.py` |
| Cluster shape | Each Pi is its own single-node cluster (`replication_factor = 1`) |
| Garage version | Pinned in a variable; current target `v2.6.0` |
| Never automated | Flashing the SD card, formatting the data drive |

---

## 2. Reference Pi (`root@garage`, observed 2026-11-26)

| Item | Value |
|---|---|
| Hardware | Raspberry Pi 3 Model B Rev 1.2, 905 MB RAM |
| OS | Debian 13 (trixie), `dpkg` architecture `arm64`, Python 3.13.5 |
| Docker | Installed; Garage runs from `/home/pi/garage/docker-compose.yml` |
| Config | `/etc/garage/garage.toml`, mounted read-only at `/etc/garage.toml` |
| Data drive | `/dev/sda1`, ext4, label `REMOTE_BACKUP`, 7.3 TB, mounted at `/mnt/usbhd` with `defaults,noatime,nofail,x-systemd.device-timeout=60s` |
| Garage paths | `/mnt/usbhd/garage/meta` (sqlite), `/mnt/usbhd/garage/data` |
| Network | Host network. S3 on `0.0.0.0:3900`; RPC `127.0.0.1:3901`; admin API `127.0.0.1:3903` |
| Tailscale | `tailscaled` running |

| Finding | Action in the role |
|---|---|
| `garage.toml` has mode 644 and contains `rpc_secret` and `admin_token` | Role sets mode 0600, owner root |
| Kernel log shows `Undervoltage detected!` | Role cannot fix it. The Pi's supply or cable is under-rated; use a 5 V 2.5 A supply and a short cable. The data drive has its own power. |
| `tmux` not installed | Role installs it |
| Compose file is in `/home/pi/garage/` | New Pis use `/opt/garage/` (`garage_compose_dir`); the reference Pi's `host_vars` keeps its path |

---

## 3. Fit With `~/dev/iac`

| Existing piece | Fit for a Pi | Change |
|---|---|---|
| `bootstrap` role | Written for Proxmox LXC (waits for DHCP, checks MAC, injects a key) | Not used. A Pi gets the SSH key at flash time. |
| `docker` role | Hardcoded `arch=amd64` in the apt repository line | Changed: `docker_apt_arch` maps `x86_64` to `amd64`, `aarch64` to `arm64`, `armv7l` to `armhf` |
| `tailscale` role | Contains service-specific files for other apps | Not used. Tailscale is installed manually. |
| Atlantis `tofu plan` and `apply` flow | Triggered by OpenTofu workspaces | Not used. The playbook is run from the runner like `ansible/playbooks/provision_truenas_pbs.yml`. |
| `tests/` | `test_configs.py`, `test_docs.py` pattern | Added `test_garage_role.py` (section 10) |

---

## 4. Inputs

Set per host in `ansible/inventory/host_vars/<host>.yml`. Defaults are in `ansible/roles/garage/defaults/main.yml`.

| Variable | Meaning | Default |
|---|---|---|
| `garage_version` | Image tag | `v2.6.0` |
| `garage_data_label` | Filesystem label of the data drive | `REMOTE_BACKUP` |
| `garage_mount` | Mount point | `/mnt/usbhd` |
| `garage_manage_fstab` | Add the drive to `/etc/fstab` as `LABEL=<label>`; `false` keeps an existing entry | `true` |
| `garage_compose_dir` | Directory of the compose file | `/opt/garage` |
| `garage_stop_timeout` | Seconds Docker waits for Garage to stop | `120` |
| `garage_zone` | Zone name in the layout | `local` |
| `garage_capacity` | Capacity to assign in the layout, with suffix (`B`, `KB`, `MB`, `GB`, `TB`, `PB`) | none; required |
| `garage_region` | S3 region name | `garage` |
| `garage_buckets` | List of bucket names | `[]` |
| `garage_keys` | List of `{name, buckets: [{bucket, read, write, owner}]}` | `[]` |
| `garage_s3_bind` | S3 listen address | `0.0.0.0:3900` |
| `garage_admin_bind` | Admin API listen address | `[::]:3903` |
| `garage_tune_pi_memory` | Apply Raspberry Pi headless memory/swap tuning | `true` |
| `garage_gpu_mem` | GPU memory split in `/boot/firmware/config.txt` (MB) | `16` |
| `garage_vm_swappiness` | `vm.swappiness` in `/etc/sysctl.d/99-garage-vm.conf` | `10` |
| `garage_vm_vfs_cache_pressure` | `vm.vfs_cache_pressure` in `/etc/sysctl.d/99-garage-vm.conf` | `200` |

> [!NOTE]
> Remember to set `garage_capacity` to the usable size of the new drive. It has no default.

---

## 5. Role Tasks

Each task is idempotent: a second run reports `changed=0`.

| # | Task file | Task | Guard |
|---|---|---|---|
| 1 | `main.yml` | Fail unless `garage_capacity` is set with a unit suffix | `assert` |
| 2 | `install.yml` | Install `ca-certificates`, `curl`, `openssl`, `tmux` (Docker comes from the `docker` role, run first by the playbook) | `apt` state |
| 3 | `memory.yml` | Trim `/boot/firmware/config.txt` (`gpu_mem=16`, disable audio/camera/display/KMS), switch `rpi-swap` to `zram` only and remove `/var/swap`, set `vm.swappiness`/`vm.vfs_cache_pressure`, and default systemd to `multi-user.target` (`config.txt` takes effect on reboot) | `garage_tune_pi_memory` |
| 4 | `storage.yml` | Fail when `/dev/disk/by-label/<label>` is absent | The role never formats a disk |
| 5 | `storage.yml` | Add `LABEL=<label>` to `/etc/fstab`, reload systemd, mount when not mounted | `garage_manage_fstab`, `mountpoint -q` |
| 6 | `storage.yml` | Create `meta` and `data` directories | `file` state |
| 7 | `config.yml` | Create `secrets.yml` (mode 0600, `force: false`) from the existing `garage.toml` if present, otherwise from `openssl rand -hex 32` (RPC secret) and `openssl rand -base64 32` (admin and metrics tokens) | Skipped when `secrets.yml` exists |
| 8 | `config.yml` | Template `/etc/garage/garage.toml`, mode 0600 | `template` |
| 9 | `config.yml` | Template the compose file with the pinned image | `template` |
| 10 | `cluster.yml` | `docker compose up -d`; restart the container when only `garage.toml` changed | Compose output |
| 11 | `cluster.yml` | Wait for `<admin url>/health` to return 200 | Up to `garage_health_retries` x `garage_health_delay` seconds (15 minutes by default) |
| 12 | `cluster.yml` | Assign the layout and apply it | `GetClusterLayout` shows no roles |
| 13 | `resources.yml` | Create each bucket in `garage_buckets` | `garage bucket info` fails |
| 14 | `resources.yml` | Create each key in `garage_keys`, save its ID and secret to `/root/garage-keys/<name>` (0600, `force: false`), grant its bucket permissions | `garage key list` |

The TUI (`garage-tui-spec.md`) is not installed by this role yet.

`garage.toml` template, by section:

| Section | Keys |
|---|---|
| Top level | `metadata_dir`, `data_dir`, `db_engine = "sqlite"`, `replication_factor = 1`, `consistency_mode = "consistent"`, `block_size = "1M"`, `rpc_bind_addr = "127.0.0.1:3901"`, `rpc_public_addr = "127.0.0.1:3901"`, `rpc_secret` |
| `[s3_api]` | `api_bind_addr`, `s3_region`, `root_domain` |
| `[admin]` | `api_bind_addr = "[::]:3903"`, `admin_token`, `metrics_token` |

Layout commands used by task 11 (syntax from `garage layout assign --help` and `garage layout apply --help` on v2.6.0; the version number is the current layout version plus one):

```
docker exec garage /garage layout assign -z <zone> -c <capacity> <node-id>
docker exec garage /garage layout apply --version <version>
```

> [!NOTE]
> Remember to replace `<zone>`, `<capacity>`, `<node-id>` and `<version>`. The role takes the node ID from `garage node id -q`.

---

## 6. Secrets

| Secret | Where it lives | Rule |
|---|---|---|
| `rpc_secret`, `admin_token`, `metrics_token` | `/etc/garage/secrets.yml` (source) and `/etc/garage/garage.toml` (rendered) on the Pi | Mode 0600. Generated once; a rerun never replaces them. A Pi that already has a `garage.toml` keeps its existing values. |
| Key secrets (S3) | `/root/garage-keys/<name>` on the Pi, mode 0600 | Shown once by Garage; not in the repo, the inventory, or Ansible output (`no_log: true`) |

The repo holds no secret values. Secrets exist only on the Pi. Tasks that handle them set `no_log: true`.

---

## 7. Procedure: Provision a New Pi

**Starting Host & Directory:** the runner host (or the Mac), `~/dev/iac`.

| Step | Objective | Command |
|---|---|---|
| 1 | Flash Raspberry Pi OS Lite (64-bit) with the Imager: hostname, SSH key, user | Manual |
| 2 | Format the data drive ext4 with the label `REMOTE_BACKUP`, attach it, boot | Manual (`mkfs.ext4 -L REMOTE_BACKUP /dev/sdX1` on the Pi, after checking the device with `lsblk`) |
| 3 | Add the host to the inventory and create its `host_vars` file | Edit `ansible/inventory/garage_pis.ini` and `ansible/inventory/host_vars/<host>.yml` (below) |
| 4 | Dry run | `ansible-playbook -i ansible/inventory/garage_pis.ini ansible/playbooks/provision_garage_pi.yml --limit <host> --check --diff` |
| 5 | Apply | `ansible-playbook -i ansible/inventory/garage_pis.ini ansible/playbooks/provision_garage_pi.yml --limit <host>` |
| 6 | Verify | Section 8 |

```ini
[garage_pis]
<host> ansible_host=<address> ansible_user=root
```

```yaml
# ansible/inventory/host_vars/<host>.yml
garage_capacity: <usable size with unit>
garage_buckets: [<bucket>]
```

> [!WARNING]
> Step 2 destroys data on the target device. Confirm the device name with `lsblk` before running `mkfs`.

> [!NOTE]
> Remember to replace `<host>`, `<address>`, `<usable size with unit>` and `<bucket>`.

Expected output of step 5 ends with:

```
PLAY RECAP ***
<host> : ok=NN changed=NN unreachable=0 failed=0
```

Expected output of a second run of step 5: `changed=0`.

---

## 8. Verification

**Starting Host & Directory:** the new Pi, any directory.

| Check | Command | Expected |
|---|---|---|
| Container | `docker ps --filter name=garage --format '{{.Image}} {{.Status}}'` | `dxflrs/garage:v2.6.0 Up ...` |
| Health | `curl -s http://127.0.0.1:3903/health` | `Garage is fully operational` |
| Cluster | `docker exec garage /garage json-api GetClusterHealth` | `"status": "healthy"`, `"partitionsAllOk": 256` |
| Node | `docker exec garage /garage status` | One node, `Version v2.6.0` |
| Buckets | `docker exec garage /garage bucket list` | The names in `garage_buckets` |
| Config mode | `stat -c '%a' /etc/garage/garage.toml` | `600` |
| S3 round trip | `curl --aws-sigv4 "aws:amz:<region>:s3" --user "<key-id>:<secret>" -T <file> http://127.0.0.1:3900/<bucket>/<object>` | HTTP 200; a GET returns the file; a DELETE returns 204 |
| Mount survives reboot | `reboot`, then the Container and Health checks | Both pass |

> [!NOTE]
> Remember to replace `<region>`, `<key-id>`, `<secret>`, `<file>`, `<bucket>` and `<object>`. Use a temporary key and delete it after the test.

---

## 9. Upgrading Garage

**Starting Host & Directory:** the new or existing Pi.

| Step | Detail |
|---|---|
| 1 | Pause clients that write (for example the TrueNAS sync) and confirm no S3 connections: `ss -tn state established '( sport = :3900 )'` |
| 2 | Pull the new image: `docker pull dxflrs/garage:<tag>` |
| 3 | Stop the container: `docker stop -t 120 garage` |
| 4 | Copy `meta/` and `garage.toml` to a backup directory on the data drive, then `cmp` the copy of `db.sqlite` against the original |
| 5 | Change `garage_version` and rerun the playbook, or edit `image:` and run `docker compose up -d` |
| 6 | Wait for port 3903 to listen, then run the Verification checks |
| Rollback | Stop the container, restore `meta/` from the backup, set the old image tag, `docker compose up -d` |

| Fact | Detail |
|---|---|
| Metadata snapshot | `garage meta snapshot` on a loaded Pi 3 with an 838 MB database copied about 3 MB in 100 seconds. A stopped-container copy of the same database took a few minutes. |
| First start after a major version change | 8.5 minutes on a Pi 3 with an 838 MB sqlite database; the log stops at `Initialize block manager...` until the listeners open |
| Stop timeout | A 60-second stop timeout was exceeded under load (exit 137). Use 120 seconds or more. |
| Backlog after heavy writes | The block resync queue stays long (282,334 entries after a bulk sync) and drains in the background |

---

## 10. Tests for the Role

**Starting Host & Directory:** the Mac or runner, `~/dev/iac`.

| Test | Result (2026-11-26) |
|---|---|
| `pytest tests/test_garage_role.py`: YAML parses, templates render with no placeholders, 64-character RPC secret, no empty `metrics_token`, secrets files mode 0600 with `force: false`, `no_log` on secret tasks, no disk formatting, layout assigned only when no role exists, capacity pattern needs a unit, `docker` role architecture mapping, playbook roles and group, inventory hosts have a capacity | 21 passed |
| `pytest tests` (all of `~/dev/iac`) | 1067 passed |
| `ansible-playbook -i ansible/inventory/garage_pis.ini ansible/playbooks/provision_garage_pi.yml --syntax-check` | No errors |
| Same playbook with `--limit garage --check --diff` against the reference Pi | `ok=30 changed=6 failed=0`; changed nothing on the Pi |
| Real run on a fresh Pi, then a second run | Not yet run; the second run must report `changed=0` |
| Drive label absent | Not yet run on a host; the assertion is in `storage.yml` |

Differences the dry run reports on the reference Pi (`root@garage`):

| Item | Change |
|---|---|
| `/etc/garage` | Mode 0755 to 0750 |
| `/etc/garage/secrets.yml` | Created (0600) from the values in the existing `garage.toml` |
| `/etc/garage/garage.toml` | Rewritten from the template (content hidden by `no_log`) |
| `/home/pi/garage` | Owner `pi` (1000) to `root` |
| `docker-compose.yml` | Adds a header comment and `stop_grace_period: 120s` |

> [!WARNING]
> A real run on the reference Pi rewrites `garage.toml` and restarts Garage. The restart can take up to about 9 minutes with the current metadata database. Run it when no client is writing.

---

## 11. Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `Connection refused` from `garage status`, container `Up` | Garage is still starting (up to about 10 minutes after a major upgrade) | Wait for `Admin API server listening` in `docker logs garage` |
| Container exits 137 on stop | Stop timeout shorter than the shutdown time under load | `docker stop -t 120 garage` |
| `Undervoltage detected!` in `dmesg` | The Pi's power supply or cable is under-rated | Replace with a 5 V 2.5 A supply and a short cable |
| Task 3 fails with a missing label | Drive not formatted or labeled | Format and label it (section 7 step 2) |
| 403 from the admin API | Token expired or scope too narrow | Create a new token with `garage admin-token create` |
| Layout apply fails on `--version` | Version is not the previous version plus one | Read the current version with `garage layout show` and pass the next number |

---

## 12. Open Decisions

| # | Question | Recommendation |
|---|---|---|
| 1 | Install Tailscale in the `garage` role or leave it manual? | Manual at first; each site needs an auth key you create |
| 2 | Convert the reference Pi (`/home/pi/garage`) to `/opt/garage` or leave it? | Leave it; `host_vars/garage.yml` sets `garage_compose_dir` |
| 3 | Should the TrueNAS side (the S3 client config) be managed by the same playbook? | No; it is a separate play against TrueNAS |
| 4 | Multi-site replication between Pis? | Out of scope; each Pi is its own cluster |
| 5 | Write the `garage_tui` role once the TUI exists? | Yes; it installs the venv, the script, and the read token |
