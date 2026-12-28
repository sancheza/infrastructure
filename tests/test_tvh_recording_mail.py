"""Tests for the failed-recording email and how tvh_kuma_monitor.sh uses it.

No test opens an SMTP connection: the send function is replaced, and SMTP
raises if anything reaches it.

Usage:
    pytest tests/test_tvh_recording_mail.py
"""

import os
from pathlib import Path
import smtplib
import subprocess
import time

import pytest

import tvh_recording_mail as mail

HERE = Path(__file__).resolve().parent.parent
LINE = 'Dec 26 14:59:32 host tvheadend[1]: dvr: Recording unable to start: "Show": No assigned adapters'
LOG = 'dvr: "Show" on "ROAR" recorder starting\n'


@pytest.fixture(autouse=True)
def no_smtp(monkeypatch):
    """Fails a test that tries to open a real SMTP connection."""
    def refuse(*args, **kwargs):
        raise AssertionError("a test tried to send real mail")
    monkeypatch.setattr(smtplib, "SMTP", refuse)


@pytest.fixture()
def env_file(tmp_path):
    """A complete settings file with placeholder values."""
    path = tmp_path / "mail.env"
    path.write_text("SMTP_USERNAME=sender\nSMTP_PASSWORD=not-real\n")
    return path


def test_message_names_show_channel_and_reason(env_file):
    message = mail.build_message(LINE, LOG, mail.read_settings(env_file))
    assert message["Subject"] == "Recording failed: Show (ROAR): No assigned adapters"
    assert message["To"] == "sender"


def test_only_standard_names_count_and_spaces_are_dropped(tmp_path):
    path = tmp_path / "mail.env"
    path.write_text("SMTP_USERNAME=sender\nSMTP_PASSWORD=aaaa bbbb cccc dddd\n")
    assert mail.read_settings(path)["SMTP_PASSWORD"] == "aaaabbbbccccdddd"
    path.write_text("SMTP_USERNAME=sender\nSMTP_APP_PASSWORD=aaaa\n")
    assert mail.read_settings(path) is None


def test_check_fails_without_settings(tmp_path):
    assert mail.main(["--check", "--env-file", str(tmp_path / "none")]) == 1


def test_send_failure_returns_1(env_file, monkeypatch):
    def fail(message, settings):
        raise smtplib.SMTPException("refused")
    monkeypatch.setattr(mail, "send", fail)
    monkeypatch.setattr(mail, "recent_log", lambda: LOG)
    assert mail.main(["--line", LINE, "--env-file", str(env_file)]) == 1


@pytest.mark.parametrize("check_status, send_status, expected_down, expected_mail", [
    (0, 0, False, True),
    (0, 1, True, True),
    (1, 0, True, False),
])
def test_monitor_mails_instead_of_marking_down(tmp_path, check_status, send_status, expected_down, expected_mail):
    """A failed recording is mailed; it marks Tvheadend down only when mail is not possible."""
    curl_log, mail_log = tmp_path / "curl.log", tmp_path / "mail.log"
    fakes = {
        "curl": 'echo "$@" >> "%s"' % curl_log,
        "stdbuf": 'echo \'%s\'; sleep 3' % LINE,
        "logger": "true",
        "fakemail": 'if [ "$1" = --check ]; then exit %d; fi; echo "$@" >> "%s"; exit %d' % (check_status, mail_log, send_status),
    }
    for name, body in fakes.items():
        path = tmp_path / name
        path.write_text("#!/bin/bash\n%s\n" % body)
        path.chmod(0o755)
    env = dict(os.environ, PATH="%s:%s" % (tmp_path, os.environ["PATH"]), KUMA_URL="http://kuma.invalid/push",
               TVH_RECORDING_MAIL=str(tmp_path / "fakemail"), TVH_ERROR_FLAG=str(tmp_path / "flag"),
               TVH_ENV_FILE=str(tmp_path / "none"))
    process = subprocess.Popen(["bash", str(HERE / "tvh_kuma_monitor.sh")], env=env, start_new_session=True,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(2)
    os.killpg(process.pid, 9)
    assert ("status=down" in (curl_log.read_text() if curl_log.exists() else "")) is expected_down
    assert mail_log.exists() is expected_mail
