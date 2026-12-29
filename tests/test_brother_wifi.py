"""Tests for scripts/brother_wifi.py against a stand-in printer on this machine."""

import http.server
import threading
import urllib.parse

import pytest

from scripts import brother_wifi

NEW_KEY = "new pass&word=1"
PAGE = """<FORM METHOD=POST ACTION="/bio/post/wlan.html?tab=1" NAME="WLAN">
<SELECT NAME="Com_Mode" SIZE=1><OPTION VALUE=1 SELECTED>Infrastructure<OPTION VALUE=2 >Ad-hoc</SELECT>
<INPUT TYPE=TEXT NAME="WLan_SSID" VALUE="oldnet">
<INPUT TYPE="button" VALUE="Browse">
<SELECT NAME="WLan_Channel"><OPTION VALUE=1 >1<OPTION VALUE=4 SELECTED>4</SELECT>
<SELECT NAME="auth"><OPTION VALUE=1 >Open<OPTION VALUE=3 SELECTED>WPA</SELECT>
<INPUT TYPE="hidden" NAME="def_authentication" VALUE="3">
<SELECT NAME="WLan_Encryption"><OPTION VALUE=3 >TKIP<OPTION VALUE=4 SELECTED>AES</SELECT>
<INPUT TYPE="hidden" NAME="def_WLan_Encryption" VALUE="4">
<INPUT TYPE=RADIO NAME="wep_key" VALUE="1" CHECKED disabled>
<INPUT TYPE=PASSWORD NAME="WLan_WepKeyName_1" VALUE="***" disabled>
<INPUT TYPE=PASSWORD NAME="WLan_NetworkKey" VALUE="***">
<INPUT TYPE="button" VALUE="Submit">
</FORM>"""


@pytest.fixture(autouse=True)
def fixture_no_real_settings(monkeypatch, tmp_path):
    """Keeps the tests away from the real settings file and password."""
    monkeypatch.setattr(brother_wifi, "CONFIG_FILE", tmp_path / "brother_wifi.toml")
    monkeypatch.delenv(brother_wifi.PASSWORD_NAME, raising=False)
    monkeypatch.delenv(brother_wifi.HOST_NAME, raising=False)


@pytest.fixture(name="printer")
def fixture_printer():
    """A local web server that serves the form and records every POST."""
    posts = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self._reply(PAGE)

        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"])).decode()
            posts.append((self.path, body))
            self._reply("ok")

        def _reply(self, text):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(text.encode())

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"127.0.0.1:{server.server_port}", posts
    server.shutdown()
    server.server_close()


def answer(monkeypatch, passwords, confirm):
    """Script the two password prompts and the confirmation."""
    replies = iter(passwords)
    monkeypatch.setattr(brother_wifi.getpass, "getpass", lambda prompt: next(replies))
    monkeypatch.setattr("builtins.input", lambda prompt: confirm)


def test_change_posts_the_form_fields_once(printer, monkeypatch, capsys):
    host, posts = printer
    answer(monkeypatch, [NEW_KEY, NEW_KEY], "newnet")
    assert brother_wifi.main(["--host", host, "--ssid", "newnet"]) == 0
    assert len(posts) == 1
    path, body = posts[0]
    assert path == "/bio/post/wlan.html?tab=1"
    assert urllib.parse.parse_qsl(body) == [
        ("Com_Mode", "1"), ("WLan_SSID", "newnet"), ("WLan_Channel", "4"), ("auth", "3"),
        ("def_authentication", "3"), ("WLan_Encryption", "4"), ("def_WLan_Encryption", "4"),
        ("WLan_NetworkKey", NEW_KEY)]
    assert NEW_KEY not in capsys.readouterr().out


@pytest.mark.parametrize("argv, passwords, confirm", [
    (["--status"], [], ""),
    (["--ssid", "newnet", "--dry-run"], [], ""),
    (["--ssid", "newnet"], [NEW_KEY, "different1"], "newnet"),
    (["--ssid", "newnet"], ["short", "short"], "newnet"),
    (["--ssid", "newnet"], ["abc***defg", "abc***defg"], "newnet"),
    (["--ssid", "newnet"], [NEW_KEY, NEW_KEY], "no"),
    (["--ssid", "x" * 33], [], ""),
])
def test_nothing_is_posted(printer, monkeypatch, argv, passwords, confirm):
    host, posts = printer
    answer(monkeypatch, passwords, confirm)
    brother_wifi.main(["--host", host] + argv)
    assert not posts


def test_unknown_form_is_refused():
    with pytest.raises(brother_wifi.PrinterError):
        brother_wifi.parse_form(PAGE.replace("def_authentication", "other"))


def test_address_comes_from_the_settings_file(printer):
    host, _ = printer
    brother_wifi.CONFIG_FILE.write_text(f'host = "{host}"\n')
    assert brother_wifi.main(["--status"]) == 0


def test_no_address_is_an_error(capsys):
    assert brother_wifi.main(["--status"]) == 1
    assert "No printer address" in capsys.readouterr().err


@pytest.mark.parametrize("text", ['host = 5\n', 'host = \n'])
def test_bad_settings_file_is_an_error(text):
    brother_wifi.CONFIG_FILE.write_text(text)
    assert brother_wifi.main(["--status"]) == 1


@pytest.mark.parametrize("variable, option, expected", [
    ("", None, "file"), ("env", None, "env"), ("env", "option", "option")])
def test_address_layers(monkeypatch, capsys, variable, option, expected):
    brother_wifi.CONFIG_FILE.write_text('host = "file"\n')
    monkeypatch.setenv(brother_wifi.HOST_NAME, variable)
    monkeypatch.setattr(brother_wifi, "request", lambda host, password, path: (200, PAGE))
    assert brother_wifi.main(["--status"] + (["--host", option] if option else [])) == 0
    assert f"Wireless settings on {expected}:" in capsys.readouterr().out


def test_password_in_the_settings_file_is_refused(capsys):
    brother_wifi.CONFIG_FILE.write_text('host = "file"\nadmin_password = "made-up"\n')
    assert brother_wifi.main(["--status"]) == 1
    error = capsys.readouterr().err
    assert "Remove admin_password" in error and "made-up" not in error
