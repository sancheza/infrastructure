#!/bin/bash

# ==============================================================================
# Script Name: check_wifi.sh
# Description:
#   Continuously monitors and displays Wi-Fi signal strength (RSSI, in dBm)
#   as a live, in-place dashboard (not scrolling rows), with running session
#   stats (min / max / mean / median / std dev) and a color-coded quality key.
#
#   Works on:
#     - macOS   : via `wdutil info` (requires sudo). Real dBm.
#     - Linux   : via `iw` or `iwconfig` (no sudo needed). Real dBm.
#                 Falls back to `nmcli` (no sudo needed) if neither is
#                 installed, which only reports a 0-100% signal quality;
#                 that gets converted to an *approximate* dBm.
#     - Windows : via Git Bash, MSYS2, Cygwin, or WSL. A PowerShell helper
#                 asks the Windows WLAN API for the signal alone, which gives
#                 real dBm and does not need Location services. If the helper
#                 cannot run, falls back to `netsh.exe`, which needs Location
#                 services, an English-language Windows, and only reports a
#                 0-100% quality (converted to an *approximate* dBm).
#                 Native cmd.exe/PowerShell cannot run this script directly.
#
#   Approximate readings (the netsh and nmcli fallbacks) are marked with "~"
#   next to the value, since they're derived from a 0-100% signal quality
#   reading rather than a direct radio dBm measurement.
#
#   Signal quality reference (RSSI is in dBm; values closer to 0 are better):
#     Excellent : >= -50 dBm         - as strong as it gets
#     Good      : -50 to -60 dBm     - strong, reliable connection
#     Fair      : -60 to -67 dBm     - usable, but may see slowdowns
#     Poor      : -67 to -75 dBm     - noticeable drops / slow speeds
#     Bad       : <  -75 dBm         - barely usable / frequent drops
#   (Std Dev is colored on stability instead: <3 dBm green, 3-7 dBm yellow, >7 dBm red)
#
#   Useful for:
#   - Troubleshooting Wi-Fi dead zones.
#   - Aligning antennas or positioning routers.
#   - Monitoring signal stability over time.
#
# Usage:
#   macOS:         sudo ./check_wifi.sh
#   Linux/Windows: ./check_wifi.sh   (no sudo needed)
#
# Requirements:
#   - macOS (root) with wdutil, OR
#   - Linux with iw, iwconfig, or nmcli, OR
#   - Windows, run from WSL, Git Bash, MSYS2, or Cygwin, with powershell.exe
#     (or netsh.exe, the fallback) reachable.
#
# ==============================================================================

# --- Help Function ---
show_help() {
    cat << EOF
check_wifi.sh - Wi-Fi Signal Strength (RSSI) Monitor

USAGE:
  macOS:         sudo ./check_wifi.sh
  Linux/Windows: ./check_wifi.sh   (no sudo needed)

OPTIONS:
  -h, --help     Show this help message and exit.

DESCRIPTION:
  Continuously monitors and displays Wi-Fi signal strength (RSSI, in dBm)
  as a live, in-place dashboard with running session stats (min / max / mean /
  median / std dev) and a color-coded quality key.

PLATFORMS:
  - macOS:   requires root (sudo) via wdutil. Real dBm.
  - Linux:   via iw or iwconfig (real dBm), falling back to nmcli (approximate).
  - Windows: via WSL, Git Bash, MSYS2, or Cygwin using the WLAN API (real dBm).
EOF
}

# --- Option Parsing ---
while [ "$#" -gt 0 ]; do
    case "$1" in
        -h|--help)
            show_help
            exit 0
            ;;
        *)
            echo "Error: Unknown option $1" >&2
            show_help >&2
            exit 1
            ;;
    esac
done

detect_platform() {
    case "$(uname -s)" in
        Darwin) echo "macos" ;;
        Linux)
            if grep -qiE 'microsoft|wsl' /proc/version 2>/dev/null; then
                echo "wsl"
            else
                echo "linux"
            fi
            ;;
        MINGW*|MSYS*|CYGWIN*) echo "windows" ;;
        *) echo "unknown" ;;
    esac
}

PLATFORM=$(detect_platform)
WIFI_IFACE=""
NETSH_BIN=""
PLATFORM_LABEL=""
SOURCE_IS_APPROX=0
WIN_HELPER=0

# PowerShell helper for Windows. Once a second it writes the RSSI of the first
# connected Wi-Fi adapter (an empty line if there is none), and it exits when
# the pipe it writes to closes. It queries only the RSSI (opcode 0x10000102),
# which Windows allows without location access, unlike `netsh wlan show
# interfaces`.
read -r -d '' WLAN_PS <<'EOF'
$ErrorActionPreference = 'Stop'
$api = Add-Type -Name Wlan -Namespace Native -PassThru -MemberDefinition '
[DllImport("wlanapi.dll")] public static extern int WlanOpenHandle(int version, IntPtr reserved, out int negotiated, out IntPtr handle);
[DllImport("wlanapi.dll")] public static extern int WlanEnumInterfaces(IntPtr handle, IntPtr reserved, out IntPtr list);
[DllImport("wlanapi.dll")] public static extern int WlanQueryInterface(IntPtr handle, byte[] guid, int opcode, IntPtr reserved, out int size, out IntPtr data, IntPtr type);
[DllImport("kernel32.dll")] public static extern IntPtr GetStdHandle(int which);
[DllImport("wlanapi.dll")] public static extern void WlanFreeMemory(IntPtr memory);
'
$m = [Runtime.InteropServices.Marshal]
$version = 0
$handle = [IntPtr]::Zero
if ($api::WlanOpenHandle(2, [IntPtr]::Zero, [ref]$version, [ref]$handle) -ne 0) { exit 1 }
# [Console]::Out ignores a closed pipe; a FileStream throws, which ends the loop.
$stdout = New-Object Microsoft.Win32.SafeHandles.SafeFileHandle($api::GetStdHandle(-11), $false)
$out = New-Object IO.StreamWriter((New-Object IO.FileStream($stdout, [IO.FileAccess]::Write)))
$out.AutoFlush = $true
while ($true) {
    $rssi = ''
    $list = [IntPtr]::Zero
    if ($api::WlanEnumInterfaces($handle, [IntPtr]::Zero, [ref]$list) -eq 0) {
        for ($i = 0; $i -lt $m::ReadInt32($list); $i++) {
            # Each entry is 532 bytes: GUID (16), description (512), state (4).
            $offset = 8 + 532 * $i
            if ($m::ReadInt32($list, $offset + 528) -ne 1) { continue }
            $guid = New-Object byte[] 16
            $m::Copy([IntPtr]::Add($list, $offset), $guid, 0, 16)
            $size = 0
            $data = [IntPtr]::Zero
            if ($api::WlanQueryInterface($handle, $guid, 0x10000102, [IntPtr]::Zero, [ref]$size, [ref]$data, [IntPtr]::Zero) -eq 0) {
                $rssi = $m::ReadInt32($data)
                $api::WlanFreeMemory($data)
                break
            }
        }
        $api::WlanFreeMemory($list)
    }
    $out.WriteLine($rssi)
    Start-Sleep -Seconds 1
}
EOF

# Prints the helper's newest reading, waiting for one if none is queued.
# Fails if the helper has exited or has gone quiet.
read_win_helper() {
    local val newer
    IFS= read -r -t 15 -u 3 val || return 1
    while read -t 0 -u 3 && IFS= read -r -t 1 -u 3 newer; do
        val=$newer
    done
    printf '%s' "${val%$'\r'}"
}

# Starts the helper with its output on fd 3, and waits for a first reading.
start_win_helper() {
    local ps_bin="powershell.exe"
    command -v "$ps_bin" >/dev/null 2>&1 || ps_bin="/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
    command -v "$ps_bin" >/dev/null 2>&1 || return 1
    exec 3< <("$ps_bin" -NoProfile -NonInteractive -Command "$WLAN_PS" </dev/null 2>/dev/null)
    [[ -n "$(read_win_helper)" ]]
}

case "$PLATFORM" in
    macos)
        if [ "$EUID" -ne 0 ]; then
            echo "Error: This script must be run as root on macOS (wdutil requires it)."
            echo "Please use: sudo $0"
            exit 1
        fi
        if ! command -v wdutil >/dev/null 2>&1; then
            echo "Error: 'wdutil' not found (expected on macOS)."
            exit 1
        fi
        PLATFORM_LABEL="macOS (wdutil)"
        ;;
    linux)
        if command -v iw >/dev/null 2>&1; then
            WIFI_IFACE=$(iw dev 2>/dev/null | awk '$1=="Interface"{print $2; exit}')
        fi
        if [[ -z "$WIFI_IFACE" ]]; then
            for d in /sys/class/net/*/wireless; do
                [[ -d "$d" ]] || continue
                WIFI_IFACE=$(basename "$(dirname "$d")")
                break
            done
        fi
        if command -v iw >/dev/null 2>&1 && [[ -n "$WIFI_IFACE" ]]; then
            PLATFORM_LABEL="Linux (iw, $WIFI_IFACE)"
        elif command -v iwconfig >/dev/null 2>&1 && [[ -n "$WIFI_IFACE" ]]; then
            PLATFORM_LABEL="Linux (iwconfig, $WIFI_IFACE)"
        elif command -v nmcli >/dev/null 2>&1; then
            PLATFORM_LABEL="Linux (nmcli, ~approx. from signal %)"
            SOURCE_IS_APPROX=1
        else
            echo "Error: No Wi-Fi tool found. Install one of: iw, iwconfig (wireless-tools), or nmcli (NetworkManager)."
            echo "  Debian/Ubuntu: sudo apt install iw"
            echo "  Fedora:        sudo dnf install iw"
            exit 1
        fi
        ;;
    wsl|windows)
        if [[ "$PLATFORM" == "wsl" ]]; then
            win_env="Windows via WSL"
        else
            win_env="Windows via Git Bash/MSYS/Cygwin"
        fi
        if start_win_helper; then
            WIN_HELPER=1
            PLATFORM_LABEL="$win_env (WLAN API)"
        else
            if command -v netsh.exe >/dev/null 2>&1; then
                NETSH_BIN="netsh.exe"
            elif [[ -x /mnt/c/Windows/System32/netsh.exe ]]; then
                NETSH_BIN="/mnt/c/Windows/System32/netsh.exe"
            else
                echo "Error: cannot read the signal with powershell.exe, and 'netsh.exe' was not found."
                exit 1
            fi
            PLATFORM_LABEL="$win_env (netsh, ~approx. from signal %)"
            SOURCE_IS_APPROX=1
        fi
        ;;
    *)
        echo "Error: Unsupported platform ($(uname -s))."
        echo "This script supports macOS, Linux, and Windows (via WSL, Git Bash, MSYS2, or Cygwin)."
        exit 1
        ;;
esac

# --- Signal thresholds (dBm) - tune to taste ---
RSSI_EXCELLENT=-50   # >= this is "Excellent"
RSSI_GOOD=-60        # >= this (and < EXCELLENT) is "Good"
RSSI_FAIR=-67         # >= this (and < GOOD) is "Fair"
RSSI_POOR=-75         # >= this (and < FAIR) is "Poor"; below this is "Bad"

# --- Stability thresholds (std dev, dBm) ---
STDDEV_GOOD=3   # std dev < this is stable (green)
STDDEV_FAIR=7   # std dev < this (and >= STDDEV_GOOD) is somewhat stable (yellow); above is unstable (red)

# --- Colors ---
BRIGHT_GREEN='\033[1;32m'
GREEN='\033[0;32m'
YELLOW='\033[0;33m'
RED='\033[0;31m'
BRIGHT_RED='\033[1;31m'
BOLD='\033[1m'
RESET='\033[0m'

readings=()

# Prints the ANSI color code for a given RSSI value (higher/less negative = better)
color_for_rssi() {
    local rssi=$1
    if (( rssi >= RSSI_EXCELLENT )); then
        printf '%s' "$BRIGHT_GREEN"
    elif (( rssi >= RSSI_GOOD )); then
        printf '%s' "$GREEN"
    elif (( rssi >= RSSI_FAIR )); then
        printf '%s' "$YELLOW"
    elif (( rssi >= RSSI_POOR )); then
        printf '%s' "$RED"
    else
        printf '%s' "$BRIGHT_RED"
    fi
}

# Prints the ANSI color code for a std dev value (lower = more stable = better)
color_for_stddev() {
    local sd=$1
    local sd_int=${sd%.*}
    if (( sd_int < STDDEV_GOOD )); then
        printf '%s' "$GREEN"
    elif (( sd_int < STDDEV_FAIR )); then
        printf '%s' "$YELLOW"
    else
        printf '%s' "$RED"
    fi
}

rating_for_rssi() {
    local rssi=$1
    if (( rssi >= RSSI_EXCELLENT )); then
        printf 'Excellent'
    elif (( rssi >= RSSI_GOOD )); then
        printf 'Good'
    elif (( rssi >= RSSI_FAIR )); then
        printf 'Fair'
    elif (( rssi >= RSSI_POOR )); then
        printf 'Poor'
    else
        printf 'Bad'
    fi
}

# Fetches one RSSI reading (dBm, integer) for the detected platform.
# Whether the value is a direct radio dBm reading or an approximation from a
# 0-100% signal quality reading is fixed per-platform in SOURCE_IS_APPROX
# (set once during preflight) - not tracked here, since this function is
# always invoked as `rssi=$(get_rssi)`, and a command-substitution subshell
# can't hand a variable assignment back to the caller.
get_rssi() {
    local val pct

    case "$PLATFORM" in
        macos)
            val=$(wdutil info 2>/dev/null | grep -m1 -E 'RSSI' | grep -oE -- '-?[0-9]+' | head -1)
            ;;
        linux)
            if command -v iw >/dev/null 2>&1 && [[ -n "$WIFI_IFACE" ]]; then
                val=$(iw dev "$WIFI_IFACE" link 2>/dev/null | awk '/signal:/{print $2; exit}')
            fi
            if [[ -z "$val" ]] && command -v iwconfig >/dev/null 2>&1 && [[ -n "$WIFI_IFACE" ]]; then
                val=$(iwconfig "$WIFI_IFACE" 2>/dev/null | grep -oE 'Signal level=-?[0-9]+' | grep -oE -- '-?[0-9]+')
            fi
            if [[ -z "$val" ]] && command -v nmcli >/dev/null 2>&1; then
                pct=$(nmcli -t -f active,signal dev wifi 2>/dev/null | awk -F: '$1=="yes"{print $2; exit}')
                [[ -n "$pct" ]] && val=$(( pct / 2 - 100 ))
            fi
            ;;
        wsl|windows)
            if (( WIN_HELPER )); then
                val=$(read_win_helper)
            else
                pct=$("$NETSH_BIN" wlan show interfaces 2>/dev/null | grep -m1 -E 'Signal' | grep -oE '[0-9]+%' | tr -d '%')
                [[ -n "$pct" ]] && val=$(( pct / 2 - 100 ))
            fi
            ;;
    esac

    printf '%s' "$val"
}

# Computes "min max mean median stddev" from the readings array.
# Sorts externally with `sort -n` since the default macOS /usr/bin/awk
# has no built-in sort function (that's a gawk-only extension).
compute_stats() {
    printf '%s\n' "${readings[@]}" | sort -n | awk '
        { vals[NR] = $1; sum += $1; sumsq += $1 * $1; n++ }
        END {
            if (n == 0) { print "0 0 0 0 0"; exit }
            min = vals[1]; max = vals[n]
            mean = sum / n
            if (n % 2 == 1) { median = vals[(n + 1) / 2] }
            else { median = (vals[n / 2] + vals[n / 2 + 1]) / 2 }
            variance = (sumsq / n) - (mean * mean)
            if (variance < 0) variance = 0
            stddev = sqrt(variance)
            printf "%d %d %.1f %.1f %.1f\n", min, max, mean, median, stddev
        }'
}

cleanup() {
    tput cnorm  # restore cursor
    echo
    exit 0
}
trap cleanup INT TERM

tput civis  # hide cursor
clear

# --- Static content (plain text, used both to print and to size the separators) ---
TITLE="Wi-Fi RSSI Monitor (Press Ctrl+C to stop)"
PLATFORM_LINE="Platform: $PLATFORM_LABEL"
KEY_HEADING="Key (signal quality by RSSI):"
DESC_LINES=(
    "RSSI (Received Signal Strength Indicator) measures how strong the Wi-Fi"
    "signal is at this device, in dBm. It is a negative number, and closer to"
    "zero is better (e.g. -40 is stronger than -80). It gets worse with:"
    "  distance from the router/AP, walls/floors/metal or concrete obstructions,"
    "  interference from other Wi-Fi networks, microwaves, Bluetooth, and"
    "  cordless phones, and a weak/older antenna or crowded Wi-Fi channel."
    "To improve it: move closer, reduce obstructions, switch channels/bands,"
    "or add an access point/mesh node."
)
if [[ "$SOURCE_IS_APPROX" -eq 1 ]]; then
    DESC_LINES+=(
        "Note: this platform only exposes signal quality as a percentage, so"
        "values marked with '~' are an approximate dBm, not a direct radio reading."
    )
fi
CAT_NAME=("Excellent" "Good" "Fair" "Poor" "Bad")
CAT_RANGE=(">= -50 dBm" "-50 to -60 dBm" "-60 to -67 dBm" "-67 to -75 dBm" "<  -75 dBm")
CAT_DESC=("as strong as it gets" "strong, reliable" "usable, may see slowdowns" "noticeable drops" "barely usable")
CAT_COLOR=("$BRIGHT_GREEN" "$GREEN" "$YELLOW" "$RED" "$BRIGHT_RED")

KEY_LINES=()
for i in "${!CAT_NAME[@]}"; do
    printf -v line "  %-10s %-15s - %s" "${CAT_NAME[$i]}" "${CAT_RANGE[$i]}" "${CAT_DESC[$i]}"
    KEY_LINES+=("$line")
done

# Worst-case renderings of the live dashboard lines below (3-digit dBm, decimals,
# approx marker), so the separators are wide enough even before real readings come in.
SAMPLE_CURRENT_LINE="Current RSSI: ~-100 dBm (Excellent, approx.)"
SAMPLE_STATS_LINE="Min: -100 dBm  Max: -100 dBm  Mean: -100.0 dBm  Median: -100.0 dBm  StdDev: 100.0 dBm"

# Size the separator lines to the widest line of actual content, rather than a fixed width.
WIDTH=${#TITLE}
for line in "$PLATFORM_LINE" "${DESC_LINES[@]}" "$KEY_HEADING" "${KEY_LINES[@]}" "$SAMPLE_CURRENT_LINE" "$SAMPLE_STATS_LINE"; do
    (( ${#line} > WIDTH )) && WIDTH=${#line}
done
SEP_EQ=$(printf '=%.0s' $(seq 1 "$WIDTH"))
SEP_DASH=$(printf -- '-%.0s' $(seq 1 "$WIDTH"))

# --- Print the static header + Key once; the live dashboard redraws below it ---
echo "$TITLE"
echo "$PLATFORM_LINE"
echo "$SEP_EQ"
for line in "${DESC_LINES[@]}"; do
    echo "$line"
done
echo "$SEP_EQ"
echo "$KEY_HEADING"
for i in "${!CAT_NAME[@]}"; do
    printf "  ${CAT_COLOR[$i]}%-10s${RESET} %-15s - %s\n" "${CAT_NAME[$i]}" "${CAT_RANGE[$i]}" "${CAT_DESC[$i]}"
done
echo "$SEP_EQ"

# The live region is 5 lines (Current RSSI, separator, Samples, stats, separator).
# Cursor is repositioned *relatively* (cursor-up N lines) rather than to an
# absolute row, since an absolute `tput cup` breaks if the terminal has had
# to scroll to fit the header + dashboard - it would then point at whatever
# now occupies that row instead of the live region, and every redraw appends
# a new block instead of overwriting the last one.
DASHBOARD_LINES=5
first_frame=1

while true; do
    rssi=$(get_rssi)
    approx=$SOURCE_IS_APPROX

    if [[ -n "$rssi" ]]; then
        readings+=("$rssi")
    fi

    read -r min max mean median stddev <<< "$(compute_stats)"

    if (( first_frame )); then
        first_frame=0
    else
        tput cuu "$DASHBOARD_LINES"
    fi
    tput el
    if [[ -n "$rssi" ]]; then
        color=$(color_for_rssi "$rssi")
        rating=$(rating_for_rssi "$rssi")
        if [[ "$approx" -eq 1 ]]; then
            printf "Current RSSI: ${color}${BOLD}~%d dBm (%s, approx.)${RESET}\n" "$rssi" "$rating"
        else
            printf "Current RSSI: ${color}${BOLD}%d dBm (%s)${RESET}\n" "$rssi" "$rating"
        fi
    else
        printf "Current RSSI: n/a (waiting for data...)\n"
    fi
    tput el
    echo "$SEP_DASH"
    tput el
    printf "Samples: %d\n" "${#readings[@]}"
    tput el

    if [[ -n "$rssi" ]]; then
        min_c=$(color_for_rssi "$min")
        max_c=$(color_for_rssi "$max")
        mean_c=$(color_for_rssi "${mean%.*}")
        median_c=$(color_for_rssi "${median%.*}")
        sd_c=$(color_for_stddev "$stddev")
        printf "Min: ${min_c}%d dBm${RESET}  Max: ${max_c}%d dBm${RESET}  Mean: ${mean_c}%s dBm${RESET}  Median: ${median_c}%s dBm${RESET}  StdDev: ${sd_c}%s dBm${RESET}\n" \
            "$min" "$max" "$mean" "$median" "$stddev"
    else
        printf "Min: --  Max: --  Mean: --  Median: --  StdDev: --\n"
    fi
    tput el
    echo "$SEP_EQ"
    tput el

    # The Windows helper paces the loop itself: each read waits for its next line.
    if (( ! WIN_HELPER )) || [[ -z "$rssi" ]]; then
        sleep 1
    fi
done
