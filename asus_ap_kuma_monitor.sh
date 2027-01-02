#!/bin/bash
# ==============================================================================
# Script Name: asus_ap_kuma_monitor.sh
# Description:
#   Monitors ASUS access points (RT-AX1800S, and RT-AC68R/U running FreshTomato)
#   for link speed downshifts (<1 Gbps), hardware switch CRC cable errors, and
#   wireless radio status.
#   Reports status to an Uptime Kuma Push monitor URL.
#
# Usage:
#   asus_ap_kuma_monitor.sh [-h|--help] [-v|--version] [-n|--dry-run] [OPTIONS]
#
# Configuration:
#   Site-specific values come from a .env file (see .env.example) or from the
#   matching environment variables. Precedence: command-line option, then
#   environment variable, then .env file.
#
# Requirements: bash 3.2 or later, ssh, curl.
#
# ADR Compliance:
#   - ADR 0005: Command-line standards (argparse, help, version, dry-run).
#   - ADR 0006: Bash shell standards.
#   - ADR 0020: Terminal logging standards (color-coded prefixes, column-aligned).
# ==============================================================================

set -euo pipefail

SCRIPT_NAME="asus_ap_kuma_monitor.sh"
VERSION="1.6.2"

# Default Configuration
DEFAULT_SSH_USER="admin"
DEFAULT_SSH_KEY="${HOME}/.ssh/id_ed25519"
DEFAULT_CRC_THRESHOLD=10
DEFAULT_STATE_DIR="/tmp"
DEFAULT_SSH_RETRIES=2
DEFAULT_SSH_BACKOFF=2
DEFAULT_FAIL_THRESHOLD=2
DEFAULT_MAX_RUNTIME=45
SSH_ATTEMPT_TIMEOUT=15

# ADR 0020 Color Palette
COLOR_RESET="\033[0m"
COLOR_INFO="\033[32m"         # Green
COLOR_WARN="\033[38;5;214m"   # 256-color Amber
COLOR_ERROR="\033[31m"        # Red

log_info() {
    printf "${COLOR_INFO}%-8s${COLOR_RESET} %s\n" "INFO" "$*"
}

log_warn() {
    printf "${COLOR_WARN}%-8s${COLOR_RESET} %s\n" "WARNING" "$*"
}

log_error() {
    printf "${COLOR_ERROR}%-8s${COLOR_RESET} %s\n" "ERROR" "$*" >&2
}

show_help() {
    cat << EOF
$SCRIPT_NAME - ASUS Access Point Health Monitor for Uptime Kuma

DESCRIPTION:
  Monitors physical Ethernet link negotiation (detects 100 Mbps downshifts),
  switch port CRC corruption counters, and Wi-Fi radio status on ASUS
  RT-AX1800S and RT-AC68R/U (FreshTomato) access points. Reports health status to an Uptime Kuma Push URL.

Usage:
  $SCRIPT_NAME [OPTIONS]

OPTIONS:
  -h, --help                Show this help message and exit.
  -v, --version             Show script version and exit.
  -e, --env-file <FILE>     Read settings from FILE.
                            (Default: first existing of <script dir>/.env,
                            /usr/local/bin/.env, ~/.env).
  -k, --kuma-url <URL>      Uptime Kuma Push Monitor URL (.env: KUMA_URL).
  -a, --aps <IP:PORT,...>   Comma-separated list of AP_IP:BACKHAUL_PORT
                            (.env: ASUS_AP_LIST). Required.
      --ssid-24 <NAME>      2.4 GHz SSID expected on every AP
                            (.env: ASUS_AP_SSID_24). Required.
      --ssid-5 <NAME>       5 GHz SSID expected on every AP
                            (.env: ASUS_AP_SSID_5). Required.
      --skip-ssid <IP:BAND,...>
                            Do not check the SSID of BAND (2.4 or 5) on that AP
                            (.env: ASUS_AP_SKIP_SSID). Other checks still run.
      --ap-set <IP:KEY=VALUE,...>
                            Settings for one AP that replace the general ones
                            (.env: ASUS_AP_SET). KEY is port (backhaul switch
                            port), user (SSH username), ssid24 (2.4 GHz SSID)
                            or retries (SSH retry attempts).
  -u, --user <USER>         SSH username (.env: ASUS_AP_SSH_USER; Default: $DEFAULT_SSH_USER).
  -i, --identity <KEY>      SSH private key path (Default: auto-detect).
  -c, --crc-threshold <NUM> Maximum allowed CRC error delta between runs (Default: $DEFAULT_CRC_THRESHOLD).
  -s, --state-dir <DIR>     Directory for state tracking files (Default: $DEFAULT_STATE_DIR).
      --ssh-retries <NUM>   SSH retry attempts on failure (Default: $DEFAULT_SSH_RETRIES).
      --ssh-backoff <SEC>   Seconds to wait between SSH retries (Default: $DEFAULT_SSH_BACKOFF).
      --fail-threshold <N>  Consecutive failed runs before pushing down (Default: $DEFAULT_FAIL_THRESHOLD).
      --max-runtime <SEC>   Stop SSH retries once the run has taken this long (.env: ASUS_AP_MAX_RUNTIME;
                            Default: $DEFAULT_MAX_RUNTIME). Each SSH attempt is also capped at ${SSH_ATTEMPT_TIMEOUT}s.
  -n, --dry-run             Run health checks without pushing to Uptime Kuma.
  -V, --verbose             Enable detailed diagnostics output.

EXAMPLES:
  # Dry-run health check using the settings in .env
  $SCRIPT_NAME --dry-run --verbose

  # Push to Uptime Kuma, overriding the URL from .env
  $SCRIPT_NAME --kuma-url "http://kuma.lan:3001/api/push/TOKEN"

EOF
}

show_version() {
    echo "$SCRIPT_NAME version $VERSION"
}

# --- Argument Parsing ---
# Site-specific settings start from the environment; a command-line option
# overrides them and the .env file only fills settings that are still empty.
KUMA_URL="${KUMA_URL:-}"
ASUS_AP_LIST="${ASUS_AP_LIST:-}"
ASUS_AP_SSID_24="${ASUS_AP_SSID_24:-}"
ASUS_AP_SSID_5="${ASUS_AP_SSID_5:-}"
ASUS_AP_SKIP_SSID="${ASUS_AP_SKIP_SSID:-}"
ASUS_AP_SET="${ASUS_AP_SET:-}"
ASUS_AP_SSH_USER="${ASUS_AP_SSH_USER:-}"
ASUS_AP_SSH_RETRIES="${ASUS_AP_SSH_RETRIES:-}"
ASUS_AP_SSH_BACKOFF="${ASUS_AP_SSH_BACKOFF:-}"
ASUS_AP_FAIL_THRESHOLD="${ASUS_AP_FAIL_THRESHOLD:-}"
ASUS_AP_MAX_RUNTIME="${ASUS_AP_MAX_RUNTIME:-}"
ENV_FILE=""
SSH_KEY=""
CRC_THRESHOLD="$DEFAULT_CRC_THRESHOLD"
STATE_DIR="$DEFAULT_STATE_DIR"
DRY_RUN=false
VERBOSE=false

while [[ $# -gt 0 ]]; do
    case "$1" in
        -h|--help)
            show_help
            exit 0
            ;;
        -v|--version)
            show_version
            exit 0
            ;;
        -e|--env-file)
            ENV_FILE="$2"
            shift 2
            ;;
        -k|--kuma-url)
            KUMA_URL="$2"
            shift 2
            ;;
        -a|--aps)
            ASUS_AP_LIST="$2"
            shift 2
            ;;
        --ssid-24)
            ASUS_AP_SSID_24="$2"
            shift 2
            ;;
        --ssid-5)
            ASUS_AP_SSID_5="$2"
            shift 2
            ;;
        --skip-ssid)
            ASUS_AP_SKIP_SSID="$2"
            shift 2
            ;;
        --ap-set)
            ASUS_AP_SET="$2"
            shift 2
            ;;
        -u|--user)
            ASUS_AP_SSH_USER="$2"
            shift 2
            ;;
        -i|--identity)
            SSH_KEY="$2"
            shift 2
            ;;
        -c|--crc-threshold)
            CRC_THRESHOLD="$2"
            shift 2
            ;;
        -s|--state-dir)
            STATE_DIR="$2"
            shift 2
            ;;
        --ssh-retries)
            ASUS_AP_SSH_RETRIES="$2"
            shift 2
            ;;
        --ssh-backoff)
            ASUS_AP_SSH_BACKOFF="$2"
            shift 2
            ;;
        --fail-threshold)
            ASUS_AP_FAIL_THRESHOLD="$2"
            shift 2
            ;;
        --max-runtime)
            ASUS_AP_MAX_RUNTIME="$2"
            shift 2
            ;;
        -n|--dry-run)
            DRY_RUN=true
            shift
            ;;
        -V|--verbose)
            VERBOSE=true
            shift
            ;;
        *)
            log_error "Unknown option: $1"
            echo "Try '$SCRIPT_NAME --help' for more information." >&2
            exit 1
            ;;
    esac
done

# Directory holding the real script file, following symlinks (the script is
# normally run through a symlink in ~/.local/bin).
script_dir() {
    local src="${BASH_SOURCE[0]}" dir
    while [[ -L "$src" ]]; do
        dir="$(cd -P "$(dirname "$src")" && pwd)"
        src="$(readlink "$src")"
        [[ "$src" != /* ]] && src="${dir}/${src}"
    done
    cd -P "$(dirname "$src")" && pwd
}

# Fill each setting that is still empty from FILE. Only the settings below are
# read, and the file is parsed as KEY=VALUE lines rather than executed.
load_env_file() {
    local file="$1" line key value
    while IFS= read -r line || [[ -n "$line" ]]; do
        line="${line%$'\r'}"
        [[ "$line" =~ ^[[:space:]]*(#|$) ]] && continue
        line="${line#export }"
        key="${line%%=*}"
        value="${line#*=}"
        key="${key//[[:space:]]/}"
        # Strip one pair of surrounding quotes.
        if [[ "$value" =~ ^\"(.*)\"$ || "$value" =~ ^\'(.*)\'$ ]]; then
            value="${BASH_REMATCH[1]}"
        fi
        case "$key" in
            KUMA_URL|ASUS_AP_LIST|ASUS_AP_SSID_24|ASUS_AP_SSID_5|ASUS_AP_SKIP_SSID|ASUS_AP_SET|ASUS_AP_SSH_USER|ASUS_AP_SSH_RETRIES|ASUS_AP_SSH_BACKOFF|ASUS_AP_FAIL_THRESHOLD|ASUS_AP_MAX_RUNTIME)
                if [[ -z "${!key}" ]]; then
                    printf -v "$key" '%s' "$value"
                fi
                ;;
        esac
    done < "$file"
}

if [[ -n "$ENV_FILE" ]]; then
    if [[ ! -f "$ENV_FILE" ]]; then
        log_error "Env file not found: $ENV_FILE"
        exit 1
    fi
    load_env_file "$ENV_FILE"
else
    for candidate in "$(script_dir)/.env" "/usr/local/bin/.env" "${HOME}/.env"; do
        if [[ -f "$candidate" ]]; then
            load_env_file "$candidate"
            break
        fi
    done
fi

APS="$ASUS_AP_LIST"
SKIP_SSID="$ASUS_AP_SKIP_SSID"
SSID_24="$ASUS_AP_SSID_24"
SSID_5="$ASUS_AP_SSID_5"
SSH_USER="${ASUS_AP_SSH_USER:-$DEFAULT_SSH_USER}"
SSH_RETRIES="${ASUS_AP_SSH_RETRIES:-$DEFAULT_SSH_RETRIES}"
SSH_BACKOFF="${ASUS_AP_SSH_BACKOFF:-$DEFAULT_SSH_BACKOFF}"
FAIL_THRESHOLD="${ASUS_AP_FAIL_THRESHOLD:-$DEFAULT_FAIL_THRESHOLD}"
MAX_RUNTIME="${ASUS_AP_MAX_RUNTIME:-$DEFAULT_MAX_RUNTIME}"

for num_pair in "ssh-retries:${SSH_RETRIES}" "ssh-backoff:${SSH_BACKOFF}" "fail-threshold:${FAIL_THRESHOLD}" "max-runtime:${MAX_RUNTIME}" "crc-threshold:${CRC_THRESHOLD}"; do
    opt_name="${num_pair%%:*}"
    opt_val="${num_pair#*:}"
    if [[ ! "$opt_val" =~ ^[0-9]+$ ]]; then
        log_error "Invalid numeric value for --${opt_name}: ${opt_val}"
        exit 1
    fi
done
if [[ "$FAIL_THRESHOLD" -lt 1 ]]; then
    log_error "--fail-threshold must be at least 1"
    exit 1
fi

missing=()
[[ -z "$APS" ]] && missing+=("access points (ASUS_AP_LIST or --aps)")
[[ -z "$SSID_24" ]] && missing+=("2.4 GHz SSID (ASUS_AP_SSID_24 or --ssid-24)")
[[ -z "$SSID_5" ]] && missing+=("5 GHz SSID (ASUS_AP_SSID_5 or --ssid-5)")
if [[ ${#missing[@]} -gt 0 ]]; then
    for item in "${missing[@]}"; do
        log_error "Missing setting: ${item}"
    done
    echo "Set them in a .env file (see .env.example) or pass the options. Try '$SCRIPT_NAME --help'." >&2
    exit 1
fi

IFS="," read -ra SKIP_ARRAY <<< "$SKIP_SSID"
for skip_entry in ${SKIP_ARRAY[@]+"${SKIP_ARRAY[@]}"}; do
    if [[ ! "$skip_entry" =~ ^[^:]+:(2\.4|5)$ ]]; then
        log_error "Invalid --skip-ssid entry: ${skip_entry} (expected IP:2.4 or IP:5)"
        exit 1
    fi
done

# True when the SSID check of band $2 is turned off for AP $1.
ssid_skipped() {
    [[ ",${SKIP_SSID}," == *",$1:$2,"* ]]
}

IFS="," read -ra SET_ARRAY <<< "$ASUS_AP_SET"
for set_entry in ${SET_ARRAY[@]+"${SET_ARRAY[@]}"}; do
    if [[ ! "$set_entry" =~ ^[^:]+:(port=[0-9]+|retries=[0-9]+|user=[A-Za-z0-9_.-]+|ssid24=.+)$ ]]; then
        log_error "Invalid --ap-set entry: ${set_entry} (expected IP:port=N, IP:retries=N, IP:user=NAME or IP:ssid24=NAME)"
        exit 1
    fi
done

# Value of setting $2 for AP $1, or $3 when --ap-set does not name it.
ap_setting() {
    local entry
    for entry in ${SET_ARRAY[@]+"${SET_ARRAY[@]}"}; do
        if [[ "$entry" == "$1:$2="* ]]; then
            printf '%s' "${entry#*=}"
            return
        fi
    done
    printf '%s' "$3"
}

# Detect SSH key if not explicitly provided
if [[ -z "$SSH_KEY" ]]; then
    if [[ -f "$DEFAULT_SSH_KEY" ]]; then
        SSH_KEY="$DEFAULT_SSH_KEY"
    elif [[ -f "${HOME}/.ssh/id_rsa" ]]; then
        SSH_KEY="${HOME}/.ssh/id_rsa"
    fi
fi

send_kuma() {
    local status="$1"
    local msg="$2"
    local ping_time="${3:-}"

    if [[ "$DRY_RUN" = true ]]; then
        log_info "[DRY-RUN] Would push to Kuma: status=$status msg=\"$msg\" ping=$ping_time"
        return 0
    fi

    if [[ -z "$KUMA_URL" ]]; then
        log_warn "KUMA_URL not configured. Skipping push notification."
        return 0
    fi

    local query="status=${status}&msg=${msg}"
    if [[ -n "$ping_time" ]]; then
        query="${query}&ping=${ping_time}"
    fi

    curl -s -G --data-urlencode "status=${status}" \
               --data-urlencode "msg=${msg}" \
               ${ping_time:+--data-urlencode "ping=${ping_time}"} \
               "$KUMA_URL" > /dev/null || log_warn "Failed to deliver push to Uptime Kuma."
}

# --- Main Inspection Workflow ---
TOTAL_ERRORS=0
FIRST_ERROR_MSG=""
START_TIME=$(date +%s%N 2>/dev/null || date +%s)
RUN_START_S=$(date +%s)

# Cap each SSH attempt so a stalled session cannot hold the run past the Kuma window.
SSH_CMD=(ssh)
if command -v timeout >/dev/null 2>&1; then
    SSH_CMD=(timeout "$SSH_ATTEMPT_TIMEOUT" ssh)
fi

IFS="," read -ra AP_ARRAY <<< "$APS"

for ap_entry in "${AP_ARRAY[@]}"; do
    IFS=":" read -r ap_ip backhaul_port <<< "$ap_entry"
    backhaul_port="$(ap_setting "$ap_ip" port "$backhaul_port")"
    ap_user="$(ap_setting "$ap_ip" user "$SSH_USER")"
    ap_ssid_24="$(ap_setting "$ap_ip" ssid24 "$SSID_24")"

    if [[ "$VERBOSE" = true ]]; then
        log_info "Inspecting AP at ${ap_ip} (monitored backhaul port: ${backhaul_port})..."
    fi

    # 1. SSH Reachability & Switch Status (with retries and short backoff)
    SSH_OPTS=(-o ConnectTimeout=5 -o ServerAliveInterval=5 -o ServerAliveCountMax=2 -o BatchMode=yes -o StrictHostKeyChecking=accept-new)
    if [[ -n "$SSH_KEY" ]]; then
        SSH_OPTS+=(-i "$SSH_KEY")
    fi

    SWCONFIG_SCRIPT="swconfig dev switch0 show; echo '===WIFI==='; iwconfig ra0 2>/dev/null; iwconfig rai0 2>/dev/null; iwconfig ra1 2>/dev/null; iwconfig rai1 2>/dev/null; echo '===STATS==='; iwpriv rai0 stat 2>/dev/null; iwpriv rai1 stat 2>/dev/null"
    # FreshTomato (Broadcom) has no swconfig. Print its port, CRC and radio state in
    # the same form. MIB counters are on switch page 0x20 + port; RxFCSErrors is at 0x84.
    ROBOCFG_SCRIPT="p=${backhaul_port}; page=$(printf '0x%x' $((32 + backhaul_port)))"
    # shellcheck disable=SC2016  # expands on the access point
    ROBOCFG_SCRIPT+='
s=$(robocfg showports | grep "^Port $p:")
case "$s" in
    *DOWN*) echo "link: port:$p link:down" ;;
    *FD*|*HD*) echo "link: port:$p link:up speed:$(echo "$s" | sed "s/^Port $p: *\([0-9]*\).*/\1/")baseT" ;;
esac
echo "Port $p MIB counters"
crc=$(et -i eth0 robord $page 0x84 4) && echo "RxCRC      : $((crc))"
echo "===WIFI==="
for i in eth1 eth2; do
    [ "$(wl -i $i isup)" = 1 ] && wl -i $i ssid | sed "s/^Current SSID: /ESSID:/"
done
true'
    REMOTE_SCRIPT="if [ -x /usr/sbin/robocfg ]; then
${ROBOCFG_SCRIPT}
else
${SWCONFIG_SCRIPT}
fi"

    max_attempts=$(($(ap_setting "$ap_ip" retries "$SSH_RETRIES") + 1))
    attempt=1
    attempt_count=0
    ssh_ok=false
    raw_output=""
    while [[ "$attempt" -le "$max_attempts" ]]; do
        attempt_count="$attempt"
        # shellcheck disable=SC2029  # REMOTE_SCRIPT is intended to expand on the client side
        if raw_output=$("${SSH_CMD[@]}" "${SSH_OPTS[@]}" "${ap_user}@${ap_ip}" "$REMOTE_SCRIPT" 2>&1) && [[ "$raw_output" == *"===WIFI==="* ]]; then
            ssh_ok=true
            break
        fi
        if [[ $(( $(date +%s) - RUN_START_S )) -ge "$MAX_RUNTIME" ]]; then
            log_warn "AP ${ap_ip}: run time limit of ${MAX_RUNTIME}s reached after SSH attempt ${attempt}/${max_attempts}; no more retries."
            break
        fi
        if [[ "$attempt" -lt "$max_attempts" ]]; then
            log_warn "AP ${ap_ip}: SSH attempt ${attempt}/${max_attempts} failed; retrying in ${SSH_BACKOFF}s..."
            if [[ "$SSH_BACKOFF" -gt 0 ]]; then
                sleep "$SSH_BACKOFF"
            fi
        fi
        attempt=$((attempt + 1))
    done

    if [[ "$ssh_ok" != true ]]; then
        log_error "AP ${ap_ip} is unreachable via SSH after ${attempt_count} attempt(s)."
        ssh_error=$(grep -v -e '^\*\*' -e '^[[:space:]]*$' <<< "$raw_output" | tail -n 1 | cut -c1-200 || true)
        log_error "AP ${ap_ip}: ssh as ${ap_user} said: ${ssh_error:-nothing (timed out)}"
        TOTAL_ERRORS=$((TOTAL_ERRORS + 1))
        [[ -z "$FIRST_ERROR_MSG" ]] && FIRST_ERROR_MSG="AP_${ap_ip}_SSH_Unreachable"
        continue
    fi

    # 2. Check Backhaul Port Link Speed
    port_link=$(echo "$raw_output" | grep "link: port:${backhaul_port}" | head -n 1 || true)
    if [[ -z "$port_link" ]]; then
        log_error "AP ${ap_ip}: Port ${backhaul_port} not found in switch output."
        TOTAL_ERRORS=$((TOTAL_ERRORS + 1))
        [[ -z "$FIRST_ERROR_MSG" ]] && FIRST_ERROR_MSG="AP_${ap_ip}_Port${backhaul_port}_NotFound"
    elif [[ "$port_link" == *"link:down"* ]]; then
        log_error "AP ${ap_ip}: Backhaul port ${backhaul_port} is DOWN."
        TOTAL_ERRORS=$((TOTAL_ERRORS + 1))
        [[ -z "$FIRST_ERROR_MSG" ]] && FIRST_ERROR_MSG="AP_${ap_ip}_Port${backhaul_port}_Down"
    elif [[ "$port_link" != *"speed:1000baseT"* ]]; then
        # Capture negotiated speed (e.g. 100baseT or 10baseT)
        negotiated_speed=$(echo "$port_link" | sed -n 's/.*speed:\([^ ]*\).*/\1/p')
        log_error "AP ${ap_ip}: Port ${backhaul_port} downshifted to ${negotiated_speed} (expected 1000baseT)!"
        TOTAL_ERRORS=$((TOTAL_ERRORS + 1))
        [[ -z "$FIRST_ERROR_MSG" ]] && FIRST_ERROR_MSG="AP_${ap_ip}_Port${backhaul_port}_${negotiated_speed}"
    else
        if [[ "$VERBOSE" = true ]]; then
            log_info "AP ${ap_ip}: Port ${backhaul_port} verified at 1000baseT full-duplex."
        fi
    fi

    # 3. Check Hardware MIB CRC Counters (Delta Tracking)
    rx_crc=$(echo "$raw_output" | awk "/Port ${backhaul_port} MIB counters/,/Port $((backhaul_port + 1)) MIB counters/" | grep -E '^RxCRC' | awk '{print $3}' | head -n 1 || echo 0)
    tx_crc=$(echo "$raw_output" | awk "/Port ${backhaul_port} MIB counters/,/Port $((backhaul_port + 1)) MIB counters/" | grep -E '^TxCRC' | awk '{print $3}' | head -n 1 || echo 0)
    rx_crc=${rx_crc:-0}
    tx_crc=${tx_crc:-0}

    state_file="${STATE_DIR}/asus_ap_crc_${ap_ip//./_}_port${backhaul_port}.state"
    prev_rx_crc=0
    prev_tx_crc=0

    if [[ -f "$state_file" ]]; then
        read -r prev_rx_crc prev_tx_crc < "$state_file" 2>/dev/null || { prev_rx_crc=0; prev_tx_crc=0; }
        [[ "$prev_rx_crc" =~ ^[0-9]+$ ]] || prev_rx_crc=0
        [[ "$prev_tx_crc" =~ ^[0-9]+$ ]] || prev_tx_crc=0
    else
        # Initialize baseline on first observation
        prev_rx_crc="$rx_crc"
        prev_tx_crc="$tx_crc"
    fi

    # Detect counter resets (e.g. AP reboot)
    if [[ "$rx_crc" -lt "$prev_rx_crc" ]]; then
        delta_rx="$rx_crc"
    else
        delta_rx=$((rx_crc - prev_rx_crc))
    fi

    if [[ "$tx_crc" -lt "$prev_tx_crc" ]]; then
        delta_tx="$tx_crc"
    else
        delta_tx=$((tx_crc - prev_tx_crc))
    fi

    # Update state file when not in dry-run mode
    if [[ "$DRY_RUN" = false ]]; then
        mkdir -p "$STATE_DIR"
        printf "%s %s\n" "$rx_crc" "$tx_crc" > "$state_file"
    fi

    if [[ "$delta_rx" -gt "$CRC_THRESHOLD" || "$delta_tx" -gt "$CRC_THRESHOLD" ]]; then
        log_warn "AP ${ap_ip}: Elevated switch CRC errors on port ${backhaul_port} (Delta RxCRC: ${delta_rx}, Delta TxCRC: ${delta_tx}, Cumulative Rx: ${rx_crc}, Cumulative Tx: ${tx_crc})."
        TOTAL_ERRORS=$((TOTAL_ERRORS + 1))
        [[ -z "$FIRST_ERROR_MSG" ]] && FIRST_ERROR_MSG="AP_${ap_ip}_Port${backhaul_port}_CRC_Delta_Rx${delta_rx}_Tx${delta_tx}"
    elif [[ "$VERBOSE" = true ]]; then
        log_info "AP ${ap_ip}: Port ${backhaul_port} CRC errors within limits (Delta Rx: ${delta_rx}, Delta Tx: ${delta_tx}, Cumulative Rx: ${rx_crc}, Cumulative Tx: ${tx_crc})."
    fi

    # 4. Check Wi-Fi SSID Presence
    if ssid_skipped "$ap_ip" 2.4; then
        log_info "AP ${ap_ip}: 2.4 GHz SSID check turned off."
    elif ! grep -qF "ESSID:\"${ap_ssid_24}\"" <<< "$raw_output"; then
        log_error "AP ${ap_ip}: 2.4 GHz SSID '${ap_ssid_24}' not broadcasting."
        TOTAL_ERRORS=$((TOTAL_ERRORS + 1))
        [[ -z "$FIRST_ERROR_MSG" ]] && FIRST_ERROR_MSG="AP_${ap_ip}_SSID_2.4GHz_Down"
    elif [[ "$VERBOSE" = true ]]; then
        log_info "AP ${ap_ip}: 2.4 GHz SSID '${ap_ssid_24}' broadcasting."
    fi

    if ssid_skipped "$ap_ip" 5; then
        log_info "AP ${ap_ip}: 5 GHz SSID check turned off."
    elif ! grep -qF "ESSID:\"${SSID_5}\"" <<< "$raw_output"; then
        log_error "AP ${ap_ip}: 5 GHz SSID '${SSID_5}' not broadcasting."
        TOTAL_ERRORS=$((TOTAL_ERRORS + 1))
        [[ -z "$FIRST_ERROR_MSG" ]] && FIRST_ERROR_MSG="AP_${ap_ip}_SSID_5GHz_Down"
    elif [[ "$VERBOSE" = true ]]; then
        log_info "AP ${ap_ip}: 5 GHz SSID '${SSID_5}' broadcasting."
    fi
done

# Calculate execution duration (in ms) for Uptime Kuma ping metric
END_TIME=$(date +%s%N 2>/dev/null || date +%s)
DURATION_MS=0
if [[ "$START_TIME" =~ ^[0-9]{19}$ && "$END_TIME" =~ ^[0-9]{19}$ ]]; then
    DURATION_MS=$(( (END_TIME - START_TIME) / 1000000 ))
fi

# --- Report Outcome ---
fail_state_file="${STATE_DIR}/asus_ap_fail_count.state"

if [[ "$TOTAL_ERRORS" -gt 0 ]]; then
    prev_fail_count=0
    if [[ -f "$fail_state_file" ]]; then
        read -r prev_fail_count < "$fail_state_file" 2>/dev/null || prev_fail_count=0
        [[ "$prev_fail_count" =~ ^[0-9]+$ ]] || prev_fail_count=0
    fi
    new_fail_count=$((prev_fail_count + 1))
    if [[ "$DRY_RUN" = false ]]; then
        mkdir -p "$STATE_DIR"
        printf "%s\n" "$new_fail_count" > "$fail_state_file"
    fi

    log_error "Health check completed with ${TOTAL_ERRORS} issue(s). Reason: ${FIRST_ERROR_MSG}"
    if [[ "$new_fail_count" -lt "$FAIL_THRESHOLD" ]]; then
        log_warn "Transient failure (${new_fail_count} of ${FAIL_THRESHOLD}); holding Kuma down push."
        send_kuma "up" "Transient_${new_fail_count}_of_${FAIL_THRESHOLD}_${FIRST_ERROR_MSG}" "$DURATION_MS"
    else
        send_kuma "down" "$FIRST_ERROR_MSG" "$DURATION_MS"
    fi
    exit 1
else
    if [[ "$DRY_RUN" = false ]]; then
        rm -f "$fail_state_file"
    fi
    log_info "All APs healthy: all backhaul links 1 Gbps, 0 critical CRC errors, all SSIDs broadcasting."
    send_kuma "up" "OK_All_APs_1Gbps" "$DURATION_MS"
    exit 0
fi
