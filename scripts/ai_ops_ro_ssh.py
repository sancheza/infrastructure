#!/usr/bin/env python3
"""scripts/ai_ops_ro_ssh.py

Connects to a Linux host as the read-only `ai-ops-ro` user using an ephemeral
Ed25519 keypair signed for 15 minutes by the OpenBao SSH User CA (`ssh/sign/ai-ops-ro`).

Reads `BAO_SSH_ROLE_ID` and `BAO_SSH_SECRET_ID` from environment variables or an
env file (default: `~/dev/infrastructure/.env.ai`), obtains a short-lived OpenBao
token via AppRole login, signs a fresh temporary keypair, runs `ssh`, and deletes
the private key and certificate immediately on exit.

Usage:
    ai_ops_ro_ssh.py --host 192.168.0.23 --dry-run
    ai_ops_ro_ssh.py --host 192.168.0.23 -- journalctl -n 20 --no-pager
    ai_ops_ro_ssh.py --host twenty-lxc -- sudo docker logs --tail 50 twenty-twenty-1

Compliance: dev ADR 0004, ADR 0005, ADR 0020, ADR 0034, ADR 0035.
"""

import argparse
import json
import os
from pathlib import Path
import ssl
import subprocess
import sys
import tempfile
from typing import Callable, Dict, List, Optional, Sequence, Tuple
import urllib.error
import urllib.request

VERSION = "1.0.0"
REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ENV_FILE = REPO_ROOT / ".env.ai"
DEFAULT_OPENBAO_URL = "https://openbao.home.lan"
DEFAULT_CADDY_CA = Path.home() / ".config" / "homelab-wiki" / "caddy-root.pem"
DEFAULT_DIRECT_CA = Path.home() / "dev" / "iac" / "provisioning" / "openbao-config" / "openbao-ca.pem"
SSH_ROLE = "ai-ops-ro"
SSH_USER = "ai-ops-ro"
HTTP_TIMEOUT_SECONDS = 15

COLOR_GREEN = "\033[32m"
COLOR_AMBER = "\033[38;5;214m"
COLOR_RED = "\033[31m"
COLOR_RESET = "\033[0m"

ApiCaller = Callable[[str, str, Optional[Path], bool, Optional[str], Optional[dict]], dict]
CommandRunner = Callable[[Sequence[str]], int]


def log(level: str, message: str, stream=None) -> None:
    """Writes an ADR 0020 formatted log line."""
    target = stream or sys.stdout
    colors = {"INFO": COLOR_GREEN, "WARNING": COLOR_AMBER, "ERROR": COLOR_RED}
    color = colors.get(level, "")
    reset = COLOR_RESET if color and target.isatty() else ""
    prefix = color if target.isatty() else ""
    print(f"{prefix}{level:<8}{reset} {message}", file=target)


def read_env_file(path: Path) -> Dict[str, str]:
    """Reads KEY=VALUE pairs from an env file without executing it.

    Args:
        path: Path to the env file.

    Returns:
        Mapping of variable names to stripped values.
    """
    values: Dict[str, str] = {}
    if not path.is_file():
        return values
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        clean_key = key.strip().removeprefix("export ").strip()
        values[clean_key] = val.strip().strip("'\"")
    return values


def get_approle_credentials(env_file: Path) -> Optional[Tuple[str, str]]:
    """Resolves `BAO_SSH_ROLE_ID` and `BAO_SSH_SECRET_ID` from env or env file.

    Args:
        env_file: Fallback env file path.

    Returns:
        `(role_id, secret_id)` tuple, or `None` if either is missing.
    """
    file_vals = read_env_file(env_file)
    role_id = (os.environ.get("BAO_SSH_ROLE_ID") or file_vals.get("BAO_SSH_ROLE_ID", "")).strip()
    secret_id = (os.environ.get("BAO_SSH_SECRET_ID") or file_vals.get("BAO_SSH_SECRET_ID", "")).strip()
    if not role_id or not secret_id:
        return None
    return role_id, secret_id


def resolve_ca_file(openbao_url: str, explicit_ca: Optional[Path]) -> Optional[Path]:
    """Selects the appropriate CA bundle for the OpenBao endpoint.

    Args:
        openbao_url: Target OpenBao URL.
        explicit_ca: Optional CA path passed on CLI.

    Returns:
        Path to a readable CA PEM file, or None to use system trust roots.
    """
    if explicit_ca is not None:
        return explicit_ca
    if "openbao-lxc" in openbao_url or "192.168.0.18" in openbao_url:
        if DEFAULT_DIRECT_CA.is_file():
            return DEFAULT_DIRECT_CA
    if DEFAULT_CADDY_CA.is_file():
        return DEFAULT_CADDY_CA
    return None


def openbao_call(
    address: str,
    path: str,
    ca_file: Optional[Path],
    insecure: bool = False,
    token: Optional[str] = None,
    body: Optional[dict] = None,
) -> dict:
    """Executes one JSON HTTP request against OpenBao `/v1/<path>`.

    Args:
        address: Base OpenBao URL.
        path: API path below `/v1/`.
        ca_file: CA certificate file for TLS verification.
        insecure: Disable TLS verification when True.
        token: Optional `X-Vault-Token`.
        body: Optional JSON payload (POST when given, GET otherwise).

    Returns:
        Parsed JSON dictionary.
    """
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-Vault-Token"] = token
    payload = json.dumps(body).encode("utf-8") if body is not None else None
    url = f"{address.rstrip('/')}/v1/{path.lstrip('/')}"
    req = urllib.request.Request(
        url,
        data=payload,
        headers=headers,
        method="POST" if body is not None else "GET",
    )
    if insecure:
        context = ssl._create_unverified_context()  # noqa: SLF001
    elif ca_file is not None and ca_file.is_file():
        context = ssl.create_default_context(cafile=str(ca_file))
    else:
        context = ssl.create_default_context()
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_SECONDS, context=context) as resp:
        return json.load(resp)


def run_local(argv: Sequence[str]) -> int:
    """Runs a subprocess synchronously inheriting stdio."""
    done = subprocess.run(list(argv), check=False)
    return done.returncode


def build_parser() -> argparse.ArgumentParser:
    """Builds the CLI argument parser."""
    parser = argparse.ArgumentParser(
        description="Connect to a host as read-only `ai-ops-ro` using a 15-min OpenBao SSH cert.",
        epilog=(
            "Examples:\n"
            "  %(prog)s --host 192.168.0.23 --dry-run\n"
            "  %(prog)s --host 192.168.0.23 -- journalctl -n 20 --no-pager\n"
            "  %(prog)s --host twenty-lxc -- sudo docker logs --tail 50 twenty-twenty-1"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("-v", "--version", action="version", version=f"%(prog)s {VERSION}")
    parser.add_argument("--host", required=True, help="Target hostname or IP address")
    parser.add_argument("--port", type=int, default=22, help="Target SSH port (default: 22)")
    parser.add_argument("--user", default=SSH_USER, help=f"Remote SSH user (default: {SSH_USER})")
    parser.add_argument(
        "--env-file",
        type=Path,
        default=DEFAULT_ENV_FILE,
        help=f"Env file containing BAO_SSH_ROLE_ID and BAO_SSH_SECRET_ID (default: {DEFAULT_ENV_FILE})",
    )
    parser.add_argument(
        "--openbao-url",
        default=os.environ.get("BAO_ADDR", DEFAULT_OPENBAO_URL),
        help=f"OpenBao base URL (default: {DEFAULT_OPENBAO_URL})",
    )
    parser.add_argument("--ca-file", type=Path, default=None, help="CA certificate PEM for OpenBao TLS")
    parser.add_argument("--insecure", action="store_true", help="Skip OpenBao TLS certificate verification")
    parser.add_argument("--dry-run", action="store_true", help="Mint/verify cert path without opening SSH")
    parser.add_argument("--verbose", action="store_true", help="Print diagnostic progress")
    parser.add_argument("remote_cmd", nargs=argparse.REMAINDER, help="Optional remote command to run")
    return parser


def main(
    argv: Optional[Sequence[str]] = None,
    api_call: ApiCaller = openbao_call,
    runner: CommandRunner = run_local,
) -> int:
    """Runs the AppRole login, ephemeral key signing, and SSH invocation."""
    args = build_parser().parse_args(argv)
    creds = get_approle_credentials(args.env_file)
    if creds is None:
        log(
            "ERROR",
            f"BAO_SSH_ROLE_ID and BAO_SSH_SECRET_ID are required (env or {args.env_file}).",
            stream=sys.stderr,
        )
        return 2

    role_id, secret_id = creds
    ca_file = resolve_ca_file(args.openbao_url, args.ca_file)
    remote_cmd = list(args.remote_cmd)
    if remote_cmd and remote_cmd[0] == "--":
        remote_cmd = remote_cmd[1:]

    try:
        login = api_call(
            args.openbao_url,
            "auth/approle/login",
            ca_file,
            args.insecure,
            None,
            {"role_id": role_id, "secret_id": secret_id},
        )
        token = login["auth"]["client_token"]
    except (urllib.error.URLError, OSError, KeyError, TypeError, json.JSONDecodeError) as exc:
        log("ERROR", f"OpenBao AppRole login failed ({type(exc).__name__}).", stream=sys.stderr)
        return 1

    with tempfile.TemporaryDirectory(prefix="ai-ops-ro-") as tmpdir:
        os.chmod(tmpdir, 0o700)
        key_path = Path(tmpdir) / "id_ed25519"
        pub_path = Path(tmpdir) / "id_ed25519.pub"
        cert_path = Path(tmpdir) / "id_ed25519-cert.pub"

        keygen_cmd = ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "ai-ops-ro-ephemeral", "-f", str(key_path)]
        if runner(keygen_cmd) != 0:
            log("ERROR", "ssh-keygen failed to create ephemeral keypair.", stream=sys.stderr)
            return 1

        try:
            pubkey = pub_path.read_text(encoding="utf-8").strip()
            signed = api_call(
                args.openbao_url,
                f"ssh/sign/{SSH_ROLE}",
                ca_file,
                args.insecure,
                token,
                {"public_key": pubkey, "valid_principals": args.user},
            )
            signed_key = signed["data"]["signed_key"]
        except (urllib.error.URLError, OSError, KeyError, TypeError, json.JSONDecodeError) as exc:
            log("ERROR", f"OpenBao SSH cert signing failed ({type(exc).__name__}).", stream=sys.stderr)
            return 1

        cert_path.write_text(signed_key if signed_key.endswith("\n") else f"{signed_key}\n", encoding="utf-8")
        os.chmod(cert_path, 0o600)

        ssh_cmd: List[str] = [
            "ssh",
            "-i",
            str(key_path),
            "-o",
            f"CertificateFile={cert_path}",
            "-o",
            "IdentitiesOnly=yes",
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=8",
            "-p",
            str(args.port),
            f"{args.user}@{args.host}",
            *remote_cmd,
        ]

        if args.dry_run:
            log("INFO", f"[DRY-RUN] Signed ephemeral cert via OpenBao; would run: ssh -p {args.port} {args.user}@{args.host} {' '.join(remote_cmd)}".strip())
            return 0

        if args.verbose:
            log("INFO", f"Signed ephemeral cert for {args.user}@{args.host}; connecting...")
        return runner(ssh_cmd)


if __name__ == "__main__":
    sys.exit(main())
