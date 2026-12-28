"""Keeps every test away from the real network and the real saved reservation list."""

import socket

import pytest

from core import reservation_list

_connect = socket.socket.connect


def _loopback_only(sock, address):
    if sock.family in (socket.AF_INET, socket.AF_INET6) and address[0] not in ("127.0.0.1", "::1"):
        raise OSError(f"tests may not connect to {address[0]}")
    return _connect(sock, address)


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    monkeypatch.setattr(socket.socket, "connect", _loopback_only)
    monkeypatch.setattr(reservation_list, "SAVED_COPY", tmp_path / "saved" / "reservations.csv")
    monkeypatch.setattr(reservation_list, "SETTINGS_FILE", tmp_path / "no-settings.toml")
    monkeypatch.delenv(reservation_list.URL_NAME, raising=False)
    reservation_list._recent.clear()
