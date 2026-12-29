# Wi-Fi device policy: specification

Status: **Draft for review. Not built.**

Related: dev ADR 0005 (command line), 0009 (saved data), 0024 and 0031
(sensitive files), 0033 (infrastructure as code).

Find the Wi-Fi devices that are on the wrong network, have weak signal or are
losing data, without checking them one by one. You set the rules once,
`wifi_diag.py` lists what needs fixing, suggests a better network for devices
that can scan, and measures whether a move helped.

## 1. Goals

| In scope | Out of scope |
| --- | --- |
| Flag devices that break their group rules | Moving devices between networks |
| Flag weak signal and data loss | Changing access point settings |
| Rank networks for devices that can scan | Predicting signal for devices that cannot |
| Compare a device before and after a move | |

## 2. Groups and devices

The policy file lists **groups** of devices with the same needs. Each device is
in exactly one group. The rules are a starting point, corrected from firewall
logs.

```toml
[service]
dns = "UDP/TCP 53, local DNS server"
internet = "TCP 80/443 to the internet"

[group.plugs]
title = "Plugs"
network = "iot"
allow = ["dns"]
update_only = ["internet"]
unconfirmed = []
devices = ["porch-plug"]
```

| Key | Meaning |
| --- | --- |
| `network` | `iot`, `main` (not restricted) or `undecided` |
| `allow` | Entries in `[service]` the devices may start connections to |
| `update_only` | Allowed only while updating |
| `unconfirmed` | In `allow` or `update_only`, not yet proven |
| `inbound` | If set, the only senders the devices accept |
| `wider` | Extra access beyond the services listed |
| `devices` | Names registered in DNS, or MAC addresses |

- A device that is not listed gets the group `default`.
- A device listed twice, or an unknown service, rejects the file.
- Devices on the `main` network are not restricted by the firewall.
- Signal and loss limits are -67 dBm and 2%.

## 3. Keeping the policy in infrastructure as code

The policy file holds real device names and addresses, so it is kept in the
private infrastructure repo and changed by pull request.

| Item | Value |
| --- | --- |
| File | `wifi/wifi_policy.toml` in the private infrastructure repo |
| How the tool finds it | `policy_file` in `wifi_diag.toml`, or `--policy-file PATH` |
| If neither is set | `wifi_policy.toml` beside the tool, ignored by git |
| Change | Edit, open a pull request, merge, pull |
| Apply step | None. The tool only reads the file |
| Check before merging | `wifi_diag.py --policy --dry-run` reports errors and reaches no device |

The policy describes what each device should be on. It does not move devices or
configure routers.

## 4. Checks

| Result | Condition |
| --- | --- |
| Wrong network | Network or band is not allowed by the group |
| Weak signal | Below -67 dBm |
| Losing data | Ping loss above 2% |
| Better network available | A scanning device hears an allowed network clearly stronger than its own |
| Signal unknown | Its access point does not list its connected devices |
| Loss unknown | It does not answer ping |

## 5. Scanning

A device that can report the networks it hears is listed under `[scan]` with
the method to use. This is separate from its group.

```toml
[scan]
music-player = "volumio"
```

| Method | Devices | Access | State |
| --- | --- | --- | --- |
| `volumio` | Volumio players | Its web interface, no login | Works |
| `ssh` | Linux computers | SSH, within dev ADR 0033 section 2.2 | Not built |
| `tasmota` | Tasmota plugs and sensors | Its web commands | Not verified |

> **Warning:** A scan can interrupt the device's traffic. Scan only when asked,
> and measure loss before scanning.

## 6. Commands

| Command | Does |
| --- | --- |
| `wifi_diag.py --policy` | Checks every device; scans nothing |
| `wifi_diag.py --policy --scan-device NAME` | Also ranks the networks that device hears |
| `wifi_diag.py --measure NAME` | Saves signal, link speed and loss, and compares with the last saved result |

`--policy` works with `--report` and `--json`. With `-n`/`--dry-run`,
`--policy` only checks the file, and `--measure` saves nothing. Saved
measurements go under `data/`, ignored by git.

### Measuring a move

1. Run `--measure NAME`.
2. Move the device in its own settings.
3. Run `--measure NAME` again.

Loss is the middle value of three runs of 100 pings.

## 7. Requirements

Listed in build order.

| ID | Requirement | Check | Status |
| --- | --- | --- | --- |
| P1 | A bad policy file is rejected, naming the fault | Unit test per fault in section 2 | Not verified |
| P2 | Each device is in exactly one group | Unit test | Not verified |
| P3 | `--policy` lists every result in section 4 and changes no device | Unit test per result | Not verified |
| P4 | The policy file can be read from another repo | Unit test with `--policy-file` | Not verified |
| P5 | `--measure` compares with the last saved result | Unit test; one real move | Not verified |
| P6 | A Volumio player's networks are ranked | Run against a real player | Not verified |

Other scan methods are added one at a time after P6.

## 8. Limits

- Connected devices are read only from the ASUS access points. A device on a
  Verizon or Netgear radio shows as "Signal unknown". Its loss is still measured.
- A scan reports network names, not which access point sends them. A name sent
  by several access points cannot be ranked per access point.
- Signal bars from a device are coarse. Confirm a move with `--measure`.

## 9. Decisions for you

| Question | Proposed |
| --- | --- |
| Signal limit | -67 dBm |
| Loss limit | 2%, as the existing findings use |
| Dashboard tab as well as the report | Later, with a tooltip on each column (dev ADR 0018) |
