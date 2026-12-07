#!/bin/bash
#
# install_ai_ops_ro.sh - Provisions the read-only Linux account "ai-ops-ro" on reachable
# Linux hosts in 192.168.0.10 to 192.168.0.50 (excluding sensitive control-plane hosts
# .17 and .18 by default).
#
# Supports authorizing a static SSH public key (--pubkey), trusting an OpenBao SSH User CA
# public key (--ca-pubkey), removing static authorized_keys (--remove-static-keys), and
# optionally granting passwordless "sudo docker logs *" (--docker-logs).
#
# Requirements:
#   - bash 3.2 or later on the machine that runs this script.
#   - OpenSSH client (ssh) and netcat (nc) with the -G option.
#   - dig or host (optional) for reverse-DNS host names on each line.
#   - An admin account that can log in to each target host as root, or with --sudo.
#   - Docker is optional; --docker-logs is skipped on hosts without Docker and reported as
#     FAILED on hosts that have Docker but no sudo/visudo.
#
# Defaults:
#   With no options, uses ~/.ssh/id_ed25519_ai_ops.pub when that file exists and
#   adds the "sudo docker logs *" rule. Range 192.168.0.10-192.168.0.50 (--range 10-50), minus .17/.18.
#   Each line shows the host's reverse-DNS name when the resolver has one.
#   Colors (green = already provisioned, amber = changes pending or unreachable, red = error)
#   are used only on a terminal; they are off when piped, with NO_COLOR, or TERM=dumb.
#
# Usage:
#   install_ai_ops_ro.sh [-h|--help] [-v|--version] [--dry-run]
#                        [--pubkey FILE] [--ca-pubkey FILE] [--remove-static-keys]
#                        [--range N-M] [--prefix 192.168.0] [--exclude IP,IP]
#                        [--admin-user USER] [--sudo] [--port N] [--host ADDRESS ...]
#                        [--docker-logs] [--no-docker-logs] [--no-hostnames]
#
#   -h, --help             Print this help and exit.
#   -v, --version          Print version and exit.
#   --pubkey FILE          Static SSH public key to add to authorized_keys.
#                          Default ~/.ssh/id_ed25519_ai_ops.pub when it exists.
#   --ca-pubkey FILE       OpenBao SSH CA public key to install at /etc/ssh/trusted-user-ca-keys.pub.
#   --remove-static-keys   Remove /home/ai-ops-ro/.ssh/authorized_keys during CA cutover.
#   --dry-run              Per host, report changes needed, already provisioned, or unreachable; change nothing.
#   --range N-M            Final-octet range to scan, e.g. 10-50. Default 10-50.
#   --prefix               First three octets. Default 192.168.0.
#   --exclude IP,IP        Comma-separated IPs to skip in range scans. Default 192.168.0.17,192.168.0.18.
#   --admin-user USER      Account used to make the change. Default root.
#   --sudo                 Run remote payload via "sudo bash -s" (for non-root admin user).
#   --port N               SSH port. Default 22.
#   --host ADDRESS         Only this address (repeatable). Replaces the range.
#   --docker-logs          Allow "sudo docker logs *" for ai-ops-ro. On by default.
#   --no-docker-logs       Do not add the "sudo docker logs *" rule.
#   --no-hostnames         Skip the reverse-DNS lookup; print each line with the IP only.

VERSION="1.3.0"
ACCOUNT="ai-ops-ro"
SSH_OPTS=(-o BatchMode=yes -o ConnectTimeout=6 -o StrictHostKeyChecking=accept-new)

USE_COLOR=0
if [ -t 1 ] || { [ -n "${FORCE_COLOR:-}" ] && [ "${FORCE_COLOR}" != 0 ]; }; then USE_COLOR=1; fi
if [ -n "${NO_COLOR:-}" ] || [ "${TERM:-}" = "dumb" ]; then USE_COLOR=0; fi
if [ "$USE_COLOR" = 1 ]; then
  C_RESET=$'\033[0m'; C_RED=$'\033[31m'; C_AMBER=$'\033[38;5;214m'; C_GREEN=$'\033[32m'
else
  C_RESET=""; C_RED=""; C_AMBER=""; C_GREEN=""
fi

say() { printf '%s%s%s\n' "$1" "$2" "$C_RESET"; }

usage() { sed -n '3,/^VERSION=/p' "$0" | sed '$d' | sed 's/^# \{0,1\}//'; }

remote_script() {
  cat <<'REMOTE'
set -u
[ "$(uname -s)" = "Linux" ] || { echo "SKIP not Linux"; exit 0; }
command -v useradd >/dev/null 2>&1 || { echo "SKIP no useradd"; exit 0; }
did=""
if ! id "$ACCOUNT" >/dev/null 2>&1; then
  if [ "$DRY" = 1 ]; then did="$did create-account"; else
    useradd --create-home --shell /bin/bash "$ACCOUNT" && passwd -l "$ACCOUNT" >/dev/null && did="$did created-account"
  fi
fi
for g in adm systemd-journal; do
  if getent group "$g" >/dev/null 2>&1 && id "$ACCOUNT" >/dev/null 2>&1 && ! id -nG "$ACCOUNT" | tr ' ' '\n' | grep -qx "$g"; then
    if [ "$DRY" = 1 ]; then did="$did add-to-$g"; else usermod -aG "$g" "$ACCOUNT" && did="$did added-to-$g"; fi
  fi
done
home="/home/$ACCOUNT"
if [ -n "$KEY" ]; then
  if ! grep -qsF "$KEY" "$home/.ssh/authorized_keys"; then
    if [ "$DRY" = 1 ]; then did="$did add-key"; else
      install -d -m 700 -o "$ACCOUNT" -g "$ACCOUNT" "$home/.ssh" &&
      printf '%s\n' "$KEY" >> "$home/.ssh/authorized_keys" &&
      chown "$ACCOUNT:$ACCOUNT" "$home/.ssh/authorized_keys" && chmod 600 "$home/.ssh/authorized_keys" && did="$did added-key"
    fi
  fi
fi
if [ -n "$CA_KEY" ]; then
  ca_file="/etc/ssh/trusted-user-ca-keys.pub"
  dropin="/etc/ssh/sshd_config.d/50-openbao-ssh-ca.conf"
  need_reload=0
  if [ ! -f "$ca_file" ] || [ "$(tr -d '\r\n' < "$ca_file" 2>/dev/null)" != "$CA_KEY" ]; then
    if [ "$DRY" = 1 ]; then did="$did install-ca-key"; else
      printf '%s\n' "$CA_KEY" > "$ca_file" && chmod 644 "$ca_file" && chown root:root "$ca_file" &&
      did="$did installed-ca-key" && need_reload=1
    fi
  fi
  if ! grep -Eqs '^Include[[:space:]]+/etc/ssh/sshd_config\.d/\*\.conf' /etc/ssh/sshd_config; then
    if [ "$DRY" = 1 ]; then did="$did add-sshd-include"; else
      tmp="$(mktemp)"
      printf 'Include /etc/ssh/sshd_config.d/*.conf\n' > "$tmp"
      cat /etc/ssh/sshd_config >> "$tmp"
      mv "$tmp" /etc/ssh/sshd_config && chmod 644 /etc/ssh/sshd_config &&
      did="$did added-sshd-include" && need_reload=1
    fi
  fi
  want_dropin="TrustedUserCAKeys $ca_file"
  if [ ! -f "$dropin" ] || [ "$(tr -d '\r\n' < "$dropin" 2>/dev/null)" != "$want_dropin" ]; then
    if [ "$DRY" = 1 ]; then did="$did configure-sshd-ca"; else
      mkdir -p /etc/ssh/sshd_config.d &&
      printf '%s\n' "$want_dropin" > "$dropin" && chmod 644 "$dropin" && chown root:root "$dropin" &&
      did="$did configured-sshd-ca" && need_reload=1
    fi
  fi
  if [ "$need_reload" = 1 ] && [ "$DRY" = 0 ]; then
    if sshd -t 2>/dev/null; then
      (systemctl reload ssh 2>/dev/null || systemctl reload sshd 2>/dev/null || service ssh reload 2>/dev/null || true)
    else
      echo "FAIL sshd-t-failed"; exit 1
    fi
  fi
fi
if [ "$REMOVE_STATIC" = 1 ] && [ -f "$home/.ssh/authorized_keys" ]; then
  if [ "$DRY" = 1 ]; then did="$did remove-static-keys"; else
    rm -f "$home/.ssh/authorized_keys" && did="$did removed-static-keys"
  fi
fi
if [ "$DOCKER_LOGS" = 1 ] && command -v docker >/dev/null 2>&1; then
  rule="$ACCOUNT ALL=(root) NOPASSWD: $(command -v docker) logs *"
  file="/etc/sudoers.d/$ACCOUNT"
  if ! grep -qsxF "$rule" "$file"; then
    if ! command -v visudo >/dev/null 2>&1 || ! command -v sudo >/dev/null 2>&1; then
      echo "FAIL docker-logs: sudo/visudo not installed"
    elif [ "$DRY" = 1 ]; then did="$did add-docker-logs-rule"; else
      tmp="$(mktemp)"; printf '%s\n' "$rule" > "$tmp"
      if visudo -cf "$tmp" >/dev/null 2>&1; then
        install -m 440 -o root -g root "$tmp" "$file" && did="$did added-docker-logs-rule" || echo "FAIL docker-logs: could not write $file"
      else
        echo "FAIL docker-logs: visudo rejected rule"
      fi
      rm -f "$tmp"
    fi
  fi
fi
echo "OK${did:- nothing-to-change}"
REMOTE
}

validate_key_file() {
  local file="$1" label="$2" line
  [ -r "$file" ] || { echo "$label must be readable: $file" >&2; return 2; }
  [ "$(wc -l < "$file" | tr -d ' ')" -le 1 ] || { echo "$file must hold one line" >&2; return 2; }
  line="$(tr -d '\r\n' < "$file")"
  case "$line" in ssh-*|ecdsa-*|sk-*) printf '%s' "$line" ;; *) echo "$file is not a public key" >&2; return 2 ;; esac
}

is_excluded() {
  local target="$1" item
  IFS=',' read -ra _excl <<< "$EXCLUDE"
  for item in "${_excl[@]}"; do
    [ "$target" = "$item" ] && return 0
  done
  return 1
}

host_label() {
  local ip="$1" name=""
  if command -v dig >/dev/null 2>&1; then
    name="$(dig +short +time=1 +tries=1 -x "$ip" 2>/dev/null | sed 's/\.$//' | head -n 1)"
  fi
  if [ -z "$name" ] && command -v host >/dev/null 2>&1; then
    name="$(host "$ip" 2>/dev/null | awk '/name pointer/ {sub(/\.$/,"",$NF); print $NF; exit}')"
  fi
  printf '%s' "$name"
}

process_host() {
  local ip="$1" out changes name prefix remote_cmd="bash -s" fail
  name=""
  [ "$HOSTNAMES" = 1 ] && name="$(host_label "$ip")"
  prefix="$ip"
  [ -n "$name" ] && prefix="$ip  $name"
  if ! nc -z -G 2 "$ip" "$PORT" >/dev/null 2>&1; then
    say "$C_AMBER" "$prefix  unreachable (no answer on port $PORT)"
    return 0
  fi
  [ "$USE_SUDO" = 1 ] && remote_cmd="sudo bash -s"
  out="$( { echo "ACCOUNT=$ACCOUNT"; echo "DRY=$DRY_FLAG"; echo "DOCKER_LOGS=$DOCKER_FLAG"; echo "REMOVE_STATIC=$REMOVE_STATIC_FLAG"; printf 'KEY=%q\n' "$KEY"; printf 'CA_KEY=%q\n' "$CA_KEY"; remote_script; } \
          | ssh "${SSH_OPTS[@]}" -p "$PORT" "$ADMIN_USER@$ip" "$remote_cmd" 2>&1 )" || true
  [ -n "$out" ] || out="login as $ADMIN_USER failed"
  fail="$(printf '%s\n' "$out" | grep -m1 '^FAIL ' || true)"
  if [ -n "$fail" ]; then
    say "$C_RED" "$prefix  FAILED: ${fail#FAIL }"
    return 0
  fi
  out="$(printf '%s\n' "$out" | tail -n 1)"
  case "$out" in
    OK*)
      changes="${out#OK }"
      if [ "$changes" = "nothing-to-change" ]; then
        say "$C_GREEN" "$prefix  already provisioned"
      else
        say "$C_AMBER" "$prefix  ${DRY_LABEL}${changes}"
      fi
      ;;
    SKIP*) say "" "$prefix  skipped (${out#SKIP })" ;;
    *)     say "$C_RED" "$prefix  NOT CHANGED: $out" ;;
  esac
}

main() {
  local pubkey="" ca_pubkey="" range="10-50" prefix="192.168.0" hosts=() ip first last
  local default_pubkey="$HOME/.ssh/id_ed25519_ai_ops.pub"
  ADMIN_USER=root; PORT=22; DRY_FLAG=0; DOCKER_FLAG=1; REMOVE_STATIC_FLAG=0; USE_SUDO=0; HOSTNAMES=1
  DRY_LABEL=""; KEY=""; CA_KEY=""; EXCLUDE="192.168.0.17,192.168.0.18"
  while [ $# -gt 0 ]; do
    case "$1" in
      -h|--help) usage; return 0 ;;
      -v|--version) echo "install_ai_ops_ro.sh $VERSION"; return 0 ;;
      --dry-run) DRY_FLAG=1; DRY_LABEL="would: " ;;
      --docker-logs) DOCKER_FLAG=1 ;;
      --no-docker-logs) DOCKER_FLAG=0 ;;
      --no-hostnames) HOSTNAMES=0 ;;
      --remove-static-keys) REMOVE_STATIC_FLAG=1 ;;
      --sudo) USE_SUDO=1 ;;
      --pubkey) pubkey="${2:-}"; shift ;;
      --ca-pubkey) ca_pubkey="${2:-}"; shift ;;
      --exclude) EXCLUDE="${2:-}"; shift ;;
      --range) range="${2:-}"; shift ;;
      --prefix) prefix="${2:-}"; shift ;;
      --admin-user) ADMIN_USER="${2:-}"; shift ;;
      --port) PORT="${2:-}"; shift ;;
      --host) hosts+=("${2:-}"); shift ;;
      *) echo "Unknown option: $1" >&2; return 2 ;;
    esac
    shift
  done
  case "$range" in *-*) ;; *) echo "--range must be MIN-MAX, e.g. 10-50" >&2; return 2 ;; esac
  first="${range%-*}"; last="${range#*-}"
  case "$first" in ''|*[!0-9]*) echo "--range must be MIN-MAX with digits, e.g. 10-50" >&2; return 2 ;; esac
  case "$last" in ''|*[!0-9]*) echo "--range must be MIN-MAX with digits, e.g. 10-50" >&2; return 2 ;; esac
  first=$((10#$first)); last=$((10#$last))
  if [ "$first" -gt "$last" ] || [ "$last" -gt 255 ]; then
    echo "--range must satisfy MIN <= MAX <= 255" >&2
    return 2
  fi
  if [ -z "$pubkey" ] && [ "$REMOVE_STATIC_FLAG" = 0 ] && [ -r "$default_pubkey" ]; then
    pubkey="$default_pubkey"
  fi
  if [ -z "$pubkey" ] && [ -z "$ca_pubkey" ] && [ "$REMOVE_STATIC_FLAG" = 0 ]; then
    echo "Pass --pubkey FILE, --ca-pubkey FILE, or --remove-static-keys (default key $default_pubkey not found)" >&2
    return 2
  fi
  [ -n "$pubkey" ] && KEY="$(validate_key_file "$pubkey" "--pubkey")" || [ -z "$pubkey" ] || return 2
  [ -n "$ca_pubkey" ] && CA_KEY="$(validate_key_file "$ca_pubkey" "--ca-pubkey")" || [ -z "$ca_pubkey" ] || return 2
  if [ ${#hosts[@]} -eq 0 ]; then
    for ((i = first; i <= last; i++)); do
      ip="$prefix.$i"
      is_excluded "$ip" || hosts+=("$ip")
    done
  fi
  echo "${DRY_LABEL:+DRY RUN: }Scanning ${#hosts[@]} address(es) on port $PORT"
  for ip in "${hosts[@]}"; do process_host "$ip"; done
  echo "Done."
}

main "$@"
