#!/bin/bash

VERSION="1.0.2"

show_help() {
    echo "Usage: $0 <server_ip>"
    echo ""
    echo "Measures latency and throughput between this device and a wireless LAN peer."
    echo ""
    echo "Options:"
    echo "  -h          Show this help message"
    echo "  -v          Show version"
    echo ""
    echo "Example:"
    echo "  $0 192.168.1.100"
    exit 0
}

if [[ "$1" == "-h" ]]; then
    show_help
elif [[ "$1" == "-v" ]]; then
    echo "$0 version $VERSION"
    exit 0
elif [[ -z "$1" ]]; then
    show_help
fi

SERVER_IP="$1"
DURATION=10  # iperf3 test duration in seconds
PING_COUNT=50

echo "Running latency test (ICMP ping)..."
PING_OUTPUT=$(ping -c $PING_COUNT "$SERVER_IP")

MEAN_LATENCY=$(echo "$PING_OUTPUT" | tail -1 | awk -F '/' '{print $5}')
LATENCIES=$(echo "$PING_OUTPUT" | grep -oE 'time=[0-9.]+' | cut -d= -f2 | sort -n)
PEAK_LATENCY=$(echo "$LATENCIES" | tail -1)
MEDIAN_LATENCY=$(echo "$LATENCIES" | awk '{ a[i++]=$1 } END { print a[int(i/2)] }')

echo "Running throughput test (iperf3)..."
IPERF_OUTPUT=$(iperf3 -c "$SERVER_IP" -t $DURATION)

# Extract throughput stats in Mbits/sec from the per-second lines. The
# sender and receiver summary lines are not samples.
THROUGHPUTS=$(echo "$IPERF_OUTPUT" | grep -E ' sec .*bits/sec' |
    grep -vE '(sender|receiver)' |
    awk '{
        for (i = 2; i <= NF; i++) {
            if ($i ~ /^[KMG]?bits\/sec$/) {
                scale = 0.000001
                if ($i ~ /^K/) scale = 0.001
                if ($i ~ /^M/) scale = 1
                if ($i ~ /^G/) scale = 1000
                printf "%.1f\n", $(i - 1) * scale
            }
        }
    }' | sort -n)
THROUGHPUT_MEDIAN=$(echo "$THROUGHPUTS" | awk '{ a[i++]=$1 } END { print a[int(i/2)] }')
THROUGHPUT_MEAN=$(echo "$THROUGHPUTS" | awk 'NF { total += $1; n++ } END { if (n) printf "%.1f", total / n }')
THROUGHPUT_PEAK=$(echo "$THROUGHPUTS" | tail -1)

echo ""
echo "Latency (ms):"
echo "  Peak  : $PEAK_LATENCY"
echo "  Median: $MEDIAN_LATENCY"
echo "  Mean  : $MEAN_LATENCY"

echo ""
echo "Throughput (Mbps):"
echo "  Peak  : $THROUGHPUT_PEAK"
echo "  Median: $THROUGHPUT_MEDIAN"
echo "  Mean  : $THROUGHPUT_MEAN"
