"""Channels typed in for access points the tool cannot read.

They are kept in a private JSON file that git ignores, keyed by access point
address.
"""

import json
import os
import pathlib
from typing import Any, Dict, List

PATH = pathlib.Path(__file__).resolve().parent.parent / "wifi_diag_channels.json"


def load(path: pathlib.Path = PATH) -> Dict[str, List[Dict[str, Any]]]:
    """Returns the saved radios; a missing or damaged file gives `{}`."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save(key: str, radios: List[Dict[str, Any]],
         path: pathlib.Path = PATH) -> None:
    """Stores the radios of one access point; an empty list removes it.

    Args:
        key: Access point address.
        radios: `{band, channel, width, auto}`; width is None when unknown.
        path: File to write.

    Raises:
        OSError: The file cannot be written.
    """
    data = load(path)
    if radios:
        data[key] = radios
    else:
        data.pop(key, None)
    temporary = path.with_suffix(".tmp")
    with open(temporary, "w", encoding="utf-8",
              opener=lambda p, f: os.open(p, f, 0o600)) as handle:
        json.dump(data, handle, indent=2)
    os.replace(temporary, path)
