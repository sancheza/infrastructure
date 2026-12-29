"""Tests for scripts/opnsense_log.py. All data is made up; nothing is contacted."""

import importlib.util
import subprocess
from pathlib import Path

import pytest
from rich.console import Console

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "opnsense_log.py"
spec = importlib.util.spec_from_file_location("opnsense_log", SCRIPT)
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)


def row(**changes):
    base = {"interface": "vtnet0", "src": "192.0.2.10", "srcport": "5000", "dst": "198.51.100.1", "dstport": "443",
            "protoname": "tcp", "action": "pass", "__timestamp__": "2026-01-02T03:04:05"}
    return {**base, **changes}


def args(*argv):
    return tool.build_parser().parse_args(list(argv))


def test_only_the_iot_vlan_is_shown_unless_asked() -> None:
    rows = [row(), row(interface="vtnet1")]
    assert len(tool.select(rows, args())) == 1
    assert len(tool.select(rows, args("--all"))) == 2


def test_filters_combine() -> None:
    rows = [row(), row(action="block"), row(action="block", src="192.0.2.11")]
    assert tool.select(rows, args("--action", "block", "--src", "192.0.2.10")) == [rows[1]]
    assert len(tool.select(rows, args("--port", "443"))) == 3


def render(table) -> str:
    console = Console(width=160, record=True, file=open("/dev/null", "w"))
    console.print(table)
    return console.export_text()


def test_the_table_shows_both_ends_protocol_and_action() -> None:
    text = render(tool.detail([row(), row(protoname="icmp", srcport="", dstport="")], lambda address: ""))
    assert "192.0.2.10:5000" in text and "198.51.100.1:443" in text
    assert "icmp" in text and "03:04:05" in text and "pass" in text


def test_a_known_device_is_shown_by_name() -> None:
    names = {"192.0.2.10": "porch-plug"}
    text = render(tool.detail([row()], lambda address: names.get(address, "")))
    assert "porch-plug:5000" in text and "192.0.2.10" not in text


def test_the_summary_counts_repeats_whatever_the_source_port() -> None:
    lines = [line.split() for line in render(tool.summary(
        [row(), row(srcport="5001"), row(dstport="80")], lambda address: "")).splitlines() if "192.0.2.10" in line]
    assert [line[0] for line in lines] == ["2", "1"]


def fake_curl(monkeypatch, stdout: str, code: int = 0) -> list:
    calls = []

    def run(command, **options):
        calls.append((command, options))
        return subprocess.CompletedProcess(command, code, stdout=stdout, stderr="")

    monkeypatch.setattr(tool.subprocess, "run", run)
    return calls


def test_the_key_goes_to_curl_on_standard_input_only(monkeypatch) -> None:
    calls = fake_curl(monkeypatch, '[{"src": "192.0.2.10"}]\n200')
    assert tool.fetch("https://fw.invalid", "Basic made-up", 5, Path("/nonexistent")) == [{"src": "192.0.2.10"}]
    command, options = calls[0]
    assert "--http2" in command and "made-up" not in " ".join(command)
    assert "made-up" in options["input"]


@pytest.mark.parametrize("stdout, code, message", [
    ("[]\n403", 0, "HTTP 403"),
    ('[{"src": "1\n200', 0, "incomplete"),
    ("", 56, "curl exit 56"),
])
def test_a_failed_request_is_explained(monkeypatch, stdout, code, message) -> None:
    fake_curl(monkeypatch, stdout, code)
    with pytest.raises(tool.LogError, match=message):
        tool.fetch("https://fw.invalid", "Basic made-up", 5, Path("/nonexistent"))
