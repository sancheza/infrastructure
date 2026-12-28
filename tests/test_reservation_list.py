"""Tests for core.reservation_list and scripts/check_endpoints_page.py. No network is used."""

import pytest

from core import reservation_list
from core import wifi_reservations
from scripts import check_endpoints_page

ROWS = [{"mac": "AA:BB:CC:00:00:01", "ip": "192.0.2.151", "hostname": "desktop", "section": "Endpoints"},
        {"mac": "AA:BB:CC:00:00:02", "ip": "192.0.2.6", "hostname": "server", "section": "Servers"}]


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    reservation_list._recent.clear()
    monkeypatch.setattr(wifi_reservations, "read_token", lambda: "test-token")


def _fail(*_args, **_kwargs):
    raise wifi_reservations.ServiceError("unreachable")


def test_live_list_is_saved_privately(tmp_path, monkeypatch):
    monkeypatch.setattr(reservation_list, "fetch", lambda *_: ROWS)
    copy = tmp_path / "cache" / "reservations.csv"

    path, note = reservation_list.current_file("http://service", copy=copy)

    assert (path, note) == (copy, "live reservation list")
    assert "AA:BB:CC:00:00:01,192.0.2.151,desktop" in copy.read_text()
    assert copy.stat().st_mode & 0o777 == 0o600


def test_saved_copy_is_used_when_the_service_fails(tmp_path, monkeypatch):
    copy = tmp_path / "reservations.csv"
    reservation_list.save(ROWS, copy)
    monkeypatch.setattr(reservation_list, "fetch", _fail)

    path, note = reservation_list.current_file("http://service", copy=copy)

    assert path == copy
    assert "unreachable" in note


def test_fallback_file_when_there_is_no_copy(tmp_path, monkeypatch):
    monkeypatch.setattr(reservation_list, "fetch", _fail)
    fallback = tmp_path / "hand.csv"

    path, _ = reservation_list.current_file("http://service", fallback, tmp_path / "none.csv")

    assert path == fallback


def test_page_differences():
    page = "| Address | Name |\n| 192.0.2.6 | Server |\n| 192.0.2.9 | gone |\n"

    assert check_endpoints_page.differences(page, ROWS) == [
        "192.0.2.9 gone: on the page, not reserved",
        "192.0.2.151 desktop: reserved, not on the page"]
