#!/usr/bin/env python3
"""tvh_recording_mail.py

Sends a "Recording failed" email for one Tvheadend log line. tvh_kuma_monitor.sh
runs it, so a failed recording is reported by email instead of marking
Tvheadend down.

The settings file uses the hosting standard's key names: SMTP_USERNAME and
SMTP_APP_PASSWORD (a Gmail app password), and optionally SMTP_HOST, SMTP_PORT
(STARTTLS, default 587), SMTP_FROM and MAIL_TO.

Usage:
    tvh_recording_mail.py --check
    tvh_recording_mail.py --line 'dvr: Recording unable to start: "Show": No assigned adapters'
    tvh_recording_mail.py --line '...' --dry-run
"""

import argparse
from email.message import EmailMessage
from pathlib import Path
import re
import smtplib
import ssl
import subprocess
import sys
from typing import Dict, Optional, Sequence

VERSION = "1.0.0"
DEFAULT_ENV_FILE = Path("/usr/local/bin/.env")  # also holds the monitor's KUMA_URL
FAILURE = re.compile(r'Recording unable to start: "(?P<title>.*)": (?P<reason>.*)$')
TIMEOUT_SECONDS = 30


def read_settings(path: Path) -> Optional[Dict[str, str]]:
    """Reads the KEY=VALUE settings file.

    Args:
        path: Settings file.

    Returns:
        The settings, or None when the file or a required value is missing.
    """
    if not path.is_file():
        return None
    values: Dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        key, separator, value = line.strip().removeprefix("export ").partition("=")
        if separator and not key.startswith("#"):
            values[key.strip()] = value.strip().strip("'\"")
    # Google shows an app password in groups of four; the spaces are not part of it.
    values["SMTP_APP_PASSWORD"] = "".join(values.get("SMTP_APP_PASSWORD", "").split())
    if not values.get("SMTP_USERNAME") or not values["SMTP_APP_PASSWORD"]:
        return None
    return values


def find_channel(title: str, log: str) -> Optional[str]:
    """Finds the channel of the latest recording start for a show.

    Args:
        title: Show title.
        log: Tvheadend journal text.

    Returns:
        The channel name, or None when the log has no start line for the show.
    """
    found = re.findall(r'dvr: "%s" on "(.*?)" recorder starting' % re.escape(title), log)
    return found[-1] if found else None


def recent_log() -> str:
    """Returns the latest Tvheadend journal lines."""
    result = subprocess.run(
        ["journalctl", "SYSLOG_IDENTIFIER=tvheadend", "-n", "200", "--no-pager"],
        capture_output=True, text=True, check=False,
    )
    return result.stdout


def build_message(line: str, log: str, settings: Dict[str, str]) -> EmailMessage:
    """Builds the email for a failure line.

    Args:
        line: Tvheadend log line.
        log: Tvheadend journal text, used to name the channel.
        settings: Mail settings.

    Returns:
        The message.

    Raises:
        ValueError: The line is not a failed recording.
    """
    match = FAILURE.search(line)
    if not match:
        raise ValueError("not a failed-recording line: %s" % line)
    title, reason = match["title"], match["reason"]
    channel = find_channel(title, log)
    show = "%s (%s)" % (title, channel) if channel else title
    message = EmailMessage()
    message["Subject"] = "Recording failed: %s: %s" % (show, reason)
    message["From"] = settings.get("SMTP_FROM") or settings["SMTP_USERNAME"]
    message["To"] = settings.get("MAIL_TO") or settings["SMTP_USERNAME"]
    message.set_content("Tvheadend could not record %s.\n\nReason: %s\n\nLog line: %s\n" % (show, reason, line))
    return message


def send(message: EmailMessage, settings: Dict[str, str]) -> None:
    """Sends the message over SMTP with STARTTLS.

    Args:
        message: Email to send.
        settings: Mail settings.
    """
    host = settings.get("SMTP_HOST") or "smtp.gmail.com"
    port = int(settings.get("SMTP_PORT") or 587)
    with smtplib.SMTP(host, port, timeout=TIMEOUT_SECONDS) as server:
        server.starttls(context=ssl.create_default_context())
        server.login(settings["SMTP_USERNAME"], settings["SMTP_APP_PASSWORD"])
        server.send_message(message)


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Checks the settings or sends one email.

    Args:
        argv: Command-line arguments.

    Returns:
        0 on success, 1 when mail is not set up or could not be sent.
    """
    parser = argparse.ArgumentParser(description="Email a failed Tvheadend recording.")
    parser.add_argument("-v", "--version", action="version", version="%(prog)s " + VERSION)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--check", action="store_true", help="Exit 0 when mail is set up.")
    action.add_argument("--line", help="Tvheadend log line of the failed recording.")
    parser.add_argument("--env-file", type=Path, default=DEFAULT_ENV_FILE,
                        help="Mail settings file (default: %(default)s).")
    parser.add_argument("--dry-run", action="store_true", help="Print the email instead of sending it.")
    args = parser.parse_args(argv)

    settings = read_settings(args.env_file)
    if settings is None:
        print("WARNING  email not sent: SMTP_USERNAME or SMTP_APP_PASSWORD is not set in %s" % args.env_file)
        return 1
    if args.check:
        return 0
    try:
        message = build_message(args.line, recent_log(), settings)
        if args.dry_run:
            print("To: %s\nSubject: %s\n\n%s" % (message["To"], message["Subject"], message.get_content()))
        else:
            send(message, settings)
    except (OSError, smtplib.SMTPException, ValueError) as error:
        print("ERROR    email not sent: %s" % error)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
