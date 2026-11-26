#!/bin/bash
# garage_tui_launch.sh
#
# Opens the Garage dashboard in a tmux session named "garage", so it keeps running
# when the SSH connection drops. Install on the Pi as /usr/local/bin/garage-tui.
#
# Usage:
#   garage-tui                  read-only dashboard
#   garage-tui --allow-writes   dashboard with write actions
#   garage-tui -h               this help, then the dashboard options
#   garage-tui -v               launcher and dashboard versions
#
# Any other option is passed to garage_tui.py. If the session already exists,
# garage-tui attaches to it and ignores options.

VERSION="1.0.0"
INSTALL_DIR="${GARAGE_TUI_DIR:-/opt/garage-tui}"
PY="$INSTALL_DIR/venv/bin/python"
APP="$INSTALL_DIR/garage_tui.py"
SESSION="garage"

case "$1" in
    -h|--help)
        sed -n '4,14p' "$0" | sed 's/^# \{0,1\}//'
        echo
        "$PY" "$APP" --help
        exit 0
        ;;
    -v|--version)
        echo "garage-tui $VERSION"
        "$PY" "$APP" --version
        exit 0
        ;;
esac

for needed in tmux "$PY" "$APP"; do
    if ! command -v "$needed" >/dev/null 2>&1; then
        echo "error: $needed not found. See docs/garage-tui-spec.md section 11." >&2
        exit 1
    fi
done

if tmux has-session -t "$SESSION" 2>/dev/null; then
    if [ "$#" -gt 0 ]; then
        echo "Session '$SESSION' is already running; attaching. Options are ignored."
        echo "To change them: press q inside the dashboard, then run garage-tui again."
        sleep 2
    fi
    exec tmux attach-session -t "$SESSION"
fi

printf -v command '%q ' "$PY" "$APP" "$@"
exec tmux new-session -s "$SESSION" "$command"
