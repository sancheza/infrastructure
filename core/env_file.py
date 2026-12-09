"""core.env_file

Reads KEY=VALUE pairs from an env file without executing it. Shared by the scripts that look up
an AI credential in the assistant's own credentials file, so the credential is passed in memory
and never printed.

Compliance: dev ADR 0004, ADR 0034.
"""

from pathlib import Path
from typing import Dict


def read_env_file(path: Path) -> Dict[str, str]:
    """Reads KEY=VALUE pairs from an env file without executing it.

    Args:
        path: Path to the env file. A missing file gives an empty mapping.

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
