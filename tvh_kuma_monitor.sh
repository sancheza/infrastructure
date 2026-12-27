#!/bin/bash

# script to monitor tvheadend and send alerts to uptime kuma
# Be sure to have a .env file in /usr/local/bin with the entry KUMA_URL=http://[IP_ADDRESS]:3001/api/push/[KEY]

VERSION="1.1.0"

case "${1:-}" in
    -h|--help)
        echo "Usage: tvh_kuma_monitor.sh [-h|--help] [-v|--version]"
        echo "Reports Tvheadend errors to an Uptime Kuma push monitor and emails failed recordings."
        echo "Settings: KUMA_URL in /usr/local/bin/.env"
        exit 0
        ;;
    -v|--version)
        echo "tvh_kuma_monitor.sh version $VERSION"
        exit 0
        ;;
esac

# 1. Manual Environment Load
ENV_FILE="${TVH_ENV_FILE:-/usr/local/bin/.env}"
RECORDING_MAIL="${TVH_RECORDING_MAIL:-/usr/local/bin/tvh_recording_mail.py}"
ERROR_FLAG="${TVH_ERROR_FLAG:-/tmp/tvh_error_active}"

if [ -f "$ENV_FILE" ]; then
    set -a
    # shellcheck disable=SC1090  # intentionally untracked, host-specific secrets file
    source "$ENV_FILE"
    set +a
fi

# 2. Safety Check
if [ -z "$KUMA_URL" ]; then
    logger -t tvh-monitor "CRITICAL: KUMA_URL not found in /usr/local/bin/.env"
    exit 1
fi

# 3. Clear old locks on startup
rm -f "$ERROR_FLAG"

# Marks Tvheadend down in Kuma, then clears the mark after 55 seconds.
push_down() {
    touch "$ERROR_FLAG"
    curl -s -G --data-urlencode "status=down" --data-urlencode "msg=$1" "$KUMA_URL" > /dev/null

    # Auto-recover after 55 seconds to ensure Kuma receives heartbeas at least every 60 seconds
    (sleep 55 && rm -f "$ERROR_FLAG") &
}

# 4. Heartbeat Loop (Background)
(
  while true; do
    if [ ! -f "$ERROR_FLAG" ]; then
        curl -s -G --data-urlencode "status=up" --data-urlencode "msg=Service_Running" "$KUMA_URL" > /dev/null
    fi
    sleep 50
  done
) &

# 5. Monitoring Loop
stdbuf -oL journalctl SYSLOG_IDENTIFIER=tvheadend -p 0..3 -f -n0 --no-pager | while read -r line; do
    
    # Filter noise
    [[ "$line" == *"spawn:"* ]] || [[ "$line" == *"frame="* ]] && continue

    # Clean the message
    CLEAN_MSG=$(echo "$line" | sed 's/^.*tvheadend.*: //; s/[^a-zA-Z0-9 ]//g')

    # A failed recording is emailed; it is Down only when the email cannot be sent.
    if [[ "$line" == *"Recording unable to start"* ]] && "$RECORDING_MAIL" --check; then
        ("$RECORDING_MAIL" --line "$line" || push_down "$CLEAN_MSG") &
        continue
    fi

    push_down "$CLEAN_MSG"
done
