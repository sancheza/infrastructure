#!/usr/bin/env python3
"""scripts/check_endpoints_page.py

Compares the address table of the Endpoints wiki page with the live reservation list and reports
rows that differ. Changes nothing.

Usage:
    check_endpoints_page.py --page ~/wiki/Endpoints.md
    check_endpoints_page.py --page ~/wiki/Endpoints.md --url http://192.0.2.8:8600
"""

import argparse
from pathlib import Path
import re
import sys
from typing import Dict, List, Optional

VERSION = "1.0.0"
REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core import reservation_list  # noqa: E402
from core import wifi_reservations  # noqa: E402

SECTION = "Endpoints"
_ROW = re.compile(r"^\|\s*((?:\d{1,3}\.){3}\d{1,3})\s*\|\s*([^|]*?)\s*\|")


def differences(page: str, rows: List[Dict[str, str]]) -> List[str]:
    """Lists how the page's table differs from the live reservations.

    Args:
        page: Markdown text of the page.
        rows: Live reservations.

    Returns:
        One line per difference.
    """
    listed = {m.group(1): m.group(2) for m in map(_ROW.match, page.splitlines()) if m}
    live: Dict[str, List[str]] = {}
    for row in rows:
        live.setdefault(row["ip"], []).append(row["hostname"])
    found = []
    for ip, name in listed.items():
        if ip not in live:
            found.append(f"{ip} {name}: on the page, not reserved")
        elif name.lower() not in (n.lower() for n in live[ip]):
            found.append(f"{ip} {name}: reserved as {', '.join(live[ip])}")
    found += [f"{r['ip']} {r['hostname']}: reserved, not on the page"
              for r in rows if r["section"] == SECTION and r["ip"] not in listed]
    return found


def main(argv: Optional[List[str]] = None) -> int:
    """Runs the check. Exits 0 when the page matches, 1 when it differs, 2 on failure."""
    parser = argparse.ArgumentParser(description="Compare the Endpoints wiki page with the live reservations.")
    parser.add_argument("-v", "--version", action="version", version=f"%(prog)s {VERSION}")
    parser.add_argument("--page", type=Path, required=True, help="Markdown file of the Endpoints page")
    parser.add_argument("--url", default=None, help="Reservation service address (default: from the settings)")
    args = parser.parse_args(argv)

    url = args.url or reservation_list.service_url()
    token = wifi_reservations.read_token()
    if not url or not token:
        print("error: the service address or read token is not set.", file=sys.stderr)
        return 2
    try:
        rows = reservation_list.fetch(url, token)
        found = differences(args.page.read_text(encoding="utf-8"), rows)
    except (OSError, wifi_reservations.ServiceError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    for line in found:
        print(line)
    print(f"{len(found)} difference(s)")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
