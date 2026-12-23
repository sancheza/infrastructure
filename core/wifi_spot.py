"""Pings several targets at once and works out where packets are being lost."""

import concurrent.futures
import re
import subprocess
import time
from typing import Any, Callable, Dict, List, Optional

LOSS_PERCENT = 2.0
_REPLY = re.compile(r"icmp_seq[= ](\d+) .*?time[=<]([\d.]+) ms")


def summarize(sent: int, times: List[float]) -> Dict[str, Any]:
    """Computes loss and round-trip figures for one target."""
    received = len(times)
    ordered = sorted(times)
    return {
        "sent": sent, "received": received,
        "loss_percent": round(100.0 * (sent - received) / sent, 1)
        if sent else 0.0,
        "avg_ms": round(sum(ordered) / received, 1) if received else None,
        "p95_ms": round(ordered[int(0.95 * (received - 1))], 1)
        if received else None,
        "max_ms": round(ordered[-1], 1) if received else None,
    }


def ping(host: str, count: int, interval: float,
         progress: Optional[Callable[[int], None]] = None,
         size: Optional[int] = None) -> Dict[str, Any]:
    """Sends `count` pings to one host.

    Args:
        host: Target address.
        count: Packets to send.
        interval: Seconds between packets.
        progress: Called with the number of replies so far.
        size: Data bytes per ping; None for the system default.

    Returns:
        The summary from `summarize`, plus `error` when ping did not run.
    """
    argv = ["ping", "-n", "-c", str(count), "-i", str(interval)]
    argv += ["-s", str(size)] if size else []
    argv.append(host)
    seen: Dict[int, float] = {}
    try:
        with subprocess.Popen(argv, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True) as process:
            deadline = time.monotonic() + count * interval + 15
            output = []
            for line in process.stdout:
                output.append(line)
                match = _REPLY.search(line)
                if match:
                    seen[int(match.group(1))] = float(match.group(2))
                    if progress:
                        progress(len(seen))
                if time.monotonic() > deadline:
                    process.kill()
                    break
    except OSError as error:
        return {**summarize(0, []), "error": str(error)}
    transmitted = re.search(r"(\d+) packets transmitted", "".join(output))
    if not transmitted and not seen:
        return {**summarize(0, []), "error": "".join(output[-2:]).strip()}
    sent = int(transmitted.group(1)) if transmitted else count
    return summarize(sent, list(seen.values()))


def run_targets(targets: List[Dict[str, str]], duration: float,
                interval: float) -> List[Dict[str, Any]]:
    """Pings every target at the same time.

    Args:
        targets: `{name, host, kind}`; kind is gateway, dns, ap or wan.
        duration: Seconds to test.
        interval: Seconds between packets.

    Returns:
        Each target with its results.
    """
    count = max(int(duration / interval), 1)
    with concurrent.futures.ThreadPoolExecutor(len(targets) or 1) as pool:
        results = pool.map(lambda t: ping(t["host"], count, interval), targets)
        return [{**t, **r} for t, r in zip(targets, results)]


def _lossy(result: Dict[str, Any]) -> bool:
    lost = result["sent"] - result["received"]
    return lost >= 2 and result["loss_percent"] >= LOSS_PERCENT


def classify(results: List[Dict[str, Any]]) -> Dict[str, str]:
    """Names the part of the path that is losing packets.

    A target that never answers is left out, because it may simply not reply to
    ping.

    Returns:
        `{verdict, detail}`.
    """
    usable = [r for r in results if r.get("received")]
    silent = [r["name"] for r in results if not r.get("received")]
    note = f" No reply at all from: {', '.join(silent)}." if silent else ""
    if not usable:
        return {"verdict": "No replies",
                "detail": "No target answered. The link is down or ping is "
                          "blocked." + note}
    lossy = [r for r in usable if _lossy(r)]
    if not lossy:
        return {"verdict": "No significant loss",
                "detail": f"Every target lost under {LOSS_PERCENT}%." + note}
    local = [r for r in usable if r["kind"] != "wan"]
    gateway = [r for r in local if r["kind"] == "gateway"]
    lossy_local = [r for r in lossy if r["kind"] != "wan"]
    names = ", ".join(f"{r['name']} {r['loss_percent']}%" for r in lossy)
    if (gateway and _lossy(gateway[0])
            and len(lossy_local) >= max(1, (len(local) + 1) // 2)):
        verdict = "Loss on the local Wi-Fi hop"
    elif not lossy_local:
        verdict = "Loss upstream of the router"
    elif len(lossy_local) == 1:
        verdict = f"Loss to one device: {lossy_local[0]['name']}"
    else:
        verdict = "Loss to some local devices"
    return {"verdict": verdict, "detail": names + "." + note}
