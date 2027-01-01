"""Tests scripts/network_throughput_check.sh with made-up ping and iperf3."""

import os
import subprocess
from pathlib import Path

SCRIPT = (Path(__file__).resolve().parent.parent
          / "scripts" / "network_throughput_check.sh")

PING = """64 bytes from 192.0.2.1: icmp_seq=0 ttl=64 time=9.000 ms
64 bytes from 192.0.2.1: icmp_seq=1 ttl=64 time=1.000 ms
64 bytes from 192.0.2.1: icmp_seq=2 ttl=64 time=2.000 ms

3 packets transmitted, 3 packets received, 0.0% packet loss
round-trip min/avg/max/stddev = 1.000/4.000/9.000/3.559 ms"""

IPERF = """[ ID] Interval           Transfer     Bitrate         Retr  Cwnd
[  4]   0.00-1.00   sec  6.00 MBytes  50.0 Mbits/sec    0   4.00 MBytes
[  4]   1.00-2.00   sec   112 MBytes  1.20 Gbits/sec    0   4.00 MBytes
[  4]   2.00-3.00   sec  7.00 MBytes  60.0 Mbits/sec    0   4.00 MBytes
- - - - - - - - - - - - - - - - - - - - - - - - -
[  4]   0.00-3.00   sec   125 MBytes   437 Mbits/sec    0     sender
[  4]   0.00-3.00   sec   125 MBytes   437 Mbits/sec          receiver"""


def run(tmp_path, ping, iperf):
    for name, text in (("ping", ping), ("iperf3", iperf)):
        fake = tmp_path / name
        fake.write_text(f"#!/bin/sh\ncat <<'EOF'\n{text}\nEOF\n")
        fake.chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"}
    result = subprocess.run([str(SCRIPT), "192.0.2.1"], env=env, text=True,
                            capture_output=True, check=True)
    assert result.stderr == ""
    latency, throughput = result.stdout.split("Throughput (Mbps):")
    values = [
        [line.split(":", 1)[1].strip()
         for line in block.splitlines() if line.startswith("  ")]
        for block in (latency, throughput)
    ]
    return values


def test_latency_and_throughput_are_read_and_converted(tmp_path):
    latency, throughput = run(tmp_path, PING, IPERF)
    assert latency == ["9.000", "2.000", "4.000"]
    # 1.20 Gbits/sec is 1200 Mbits/sec; the summary lines are not samples.
    assert throughput == ["1200.0", "60.0", "436.7"]


def test_no_results_leaves_blanks_without_errors(tmp_path):
    latency, throughput = run(tmp_path, "", "iperf3: error - unable to connect")
    assert latency == ["", "", ""]
    assert throughput == ["", "", ""]
