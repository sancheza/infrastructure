"""
Tests for macaddr_reservation_service.py.

Covers: section parsing, free-IP allocation, sorted insertion, add-only
duplicate rejection, dry-run behavior, token loading, the allowed-network
connection filter, and an end-to-end HTTP round trip.

Run with: pytest tests/test_macaddr_reservation_service.py
"""

import http.client
import ipaddress
import json
import os
import sys
import threading

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import macaddr_reservation_service as svc
import pihole_importer
from core import reservation_list

SAMPLE_MACADDR_TXT = """# Servers .01 to .50
AC:91:9B:00:00:07,192.168.0.1,fios
7C:10:C9:00:00:05,192.168.0.2,router
A8:A1:59:00:00:06,192.168.0.6,proxmox

# IoT-trusted .51 to .53
34:D2:70:00:00:02,192.168.0.51,echo-one
44:D5:CC:00:00:09,192.168.0.53,echo-two

# Endpoints .151 to .151
34:5A:60:00:00:08,192.168.0.151,desktop-one
"""


def _write_sample(path):
    path.write_text(SAMPLE_MACADDR_TXT)
    return path


# ---------- Parsing ----------

def test_parse_sections_matches_real_format(tmp_path):
    path = _write_sample(tmp_path / "macaddr.txt")
    lines, trailing = svc.read_reservations(str(path))
    assert trailing is True

    sections = svc.parse_sections(lines)
    labels = [(s.label, s.start, s.end) for s in sections]
    assert labels == [
        ("Servers", 1, 50),
        ("IoT-trusted", 51, 53),
        ("Endpoints", 151, 151),
    ]
    assert [e.ip for e in sections[0].entries] == [
        "192.168.0.1", "192.168.0.2", "192.168.0.6",
    ]


def test_find_section_case_insensitive(tmp_path):
    path = _write_sample(tmp_path / "macaddr.txt")
    lines, _ = svc.read_reservations(str(path))
    sections = svc.parse_sections(lines)

    assert svc.find_section(sections, "servers").label == "Servers"
    assert svc.find_section(sections, "SERVERS").label == "Servers"
    assert svc.find_section(sections, "iot-trusted").label == "IoT-trusted"
    assert svc.find_section(sections, "nonexistent") is None


def test_find_existing_detects_mac_and_hostname(tmp_path):
    path = _write_sample(tmp_path / "macaddr.txt")
    lines, _ = svc.read_reservations(str(path))
    sections = svc.parse_sections(lines)

    mac_kind, mac_ip, mac_section = svc.find_existing(
        sections, "AC:91:9B:00:00:07", "newname")
    assert (mac_kind, mac_ip, mac_section.label) == ("mac", "192.168.0.1", "Servers")

    host_kind, host_ip, host_section = svc.find_existing(
        sections, "00:00:00:00:00:00", "proxmox")
    assert (host_kind, host_ip, host_section.label) == (
        "hostname", "192.168.0.6", "Servers")

    assert svc.find_existing(sections, "00:00:00:00:00:00", "newname") is None


def test_find_existing_detects_exact_repeat(tmp_path):
    path = _write_sample(tmp_path / "macaddr.txt")
    lines, _ = svc.read_reservations(str(path))
    sections = svc.parse_sections(lines)

    kind, ip, section = svc.find_existing(sections, "ac:91:9b:00:00:07", "FIOS")
    assert (kind, ip, section.label) == ("exact", "192.168.0.1", "Servers")


# ---------- IP allocation ----------

def test_find_free_ip_skips_used(tmp_path):
    path = _write_sample(tmp_path / "macaddr.txt")
    lines, _ = svc.read_reservations(str(path))
    sections = svc.parse_sections(lines)
    used = {e.ip for s in sections for e in s.entries}

    servers = svc.find_section(sections, "servers")
    assert svc.find_free_ip(servers, used, "192.168.0.") == "192.168.0.3"


def test_find_free_ip_returns_none_when_full(tmp_path):
    path = _write_sample(tmp_path / "macaddr.txt")
    lines, _ = svc.read_reservations(str(path))
    sections = svc.parse_sections(lines)
    used = {e.ip for s in sections for e in s.entries}

    endpoints = svc.find_section(sections, "endpoints")  # range is .151 to .151, and .151 is used
    assert svc.find_free_ip(endpoints, used, "192.168.0.") is None


# ---------- Sorted insertion ----------

def test_insert_line_in_section_numeric_order(tmp_path):
    path = _write_sample(tmp_path / "macaddr.txt")
    lines, _ = svc.read_reservations(str(path))
    sections = svc.parse_sections(lines)
    servers = svc.find_section(sections, "servers")

    new_line = "AA:BB:CC:DD:EE:FF,192.168.0.3,newhost"
    result = svc.insert_line_in_section(lines, servers, "192.168.0.3", new_line)

    # Must land between .2 and .6, i.e. right after the .2 row.
    idx_of_2 = next(i for i, l in enumerate(result) if l.startswith("7C:10:C9"))
    assert result[idx_of_2 + 1] == new_line


def test_insert_line_in_section_at_start_of_empty_range(tmp_path):
    text = (
        "# Servers .01 to .50\n"
        "\n"
        "# IoT-trusted .51 to .100\n"
        "34:D2:70:00:00:02,192.168.0.51,echo\n"
    )
    path = tmp_path / "macaddr.txt"
    path.write_text(text)
    lines, _ = svc.read_reservations(str(path))
    sections = svc.parse_sections(lines)
    servers = svc.find_section(sections, "servers")

    new_line = "AA:BB:CC:DD:EE:FF,192.168.0.1,newhost"
    result = svc.insert_line_in_section(lines, servers, "192.168.0.1", new_line)
    assert result[servers.header_index + 1] == new_line


# ---------- MAC normalization ----------

@pytest.mark.parametrize("raw", [
    "aa:bb:cc:dd:ee:ff", "AA-BB-CC-DD-EE-FF", "aabb.ccdd.eeff", "AABBCCDDEEFF",
])
def test_normalize_mac(raw):
    assert svc._normalize_mac(raw) == "AA:BB:CC:DD:EE:FF"


# ---------- process_reservation ----------

def _config(tmp_path, monkeypatch, importer_result=None, token="secret", read_token="read-secret"):
    reservations_file = str(_write_sample(tmp_path / "macaddr.txt"))
    importer_path = str(tmp_path / "pihole_importer.py")
    with open(importer_path, "w", encoding="utf-8"):
        pass

    if importer_result is None:
        importer_result = {"returncode": 0, "stdout": "ok", "stderr": ""}
    monkeypatch.setattr(svc, "run_importer", lambda config: importer_result)
    # Reservations probe the machine's ARP cache; keep tests independent of the
    # network they run on.
    monkeypatch.setattr(svc, "check_arp_neighbor", lambda ip: None)

    return svc.ServiceConfig(
        reservations_file=reservations_file,
        importer_path=importer_path,
        python_bin=sys.executable,
        network_prefix="192.168.0.",
        token=token,
        read_token=read_token,
    )


def test_process_reservation_creates_and_runs_importer(tmp_path, monkeypatch):
    config = _config(tmp_path, monkeypatch)
    result = svc.process_reservation(
        {"mac": "AA:BB:CC:DD:EE:FF", "hostname": "newhost", "host_type": "servers"},
        config, pihole_importer,
    )

    assert result["status"] == "created"
    assert result["ip"] == "192.168.0.3"
    assert result["importer_ok"] is True

    with open(config.reservations_file, encoding="utf-8") as f:
        written = f.read()
    assert "AA:BB:CC:DD:EE:FF,192.168.0.3,newhost" in written
    # Backup was created and the section stayed add-only (nothing removed).
    assert "AC:91:9B:00:00:07,192.168.0.1,fios" in written


def test_process_reservation_dry_run_does_not_write(tmp_path, monkeypatch):
    config = _config(tmp_path, monkeypatch)
    with open(config.reservations_file, encoding="utf-8") as f:
        before = f.read()

    result = svc.process_reservation(
        {
            "mac": "AA:BB:CC:DD:EE:FF", "hostname": "newhost",
            "host_type": "servers", "dry_run": True,
        },
        config, pihole_importer,
    )

    assert result["status"] == "dry-run"
    assert result["ip"] == "192.168.0.3"
    with open(config.reservations_file, encoding="utf-8") as f:
        assert f.read() == before


def test_process_reservation_duplicate_mac_is_conflict(tmp_path, monkeypatch):
    config = _config(tmp_path, monkeypatch)
    with pytest.raises(svc.ReservationError) as excinfo:
        svc.process_reservation(
            {"mac": "AC:91:9B:00:00:07", "hostname": "somethingnew", "host_type": "servers"},
            config, pihole_importer,
        )
    assert excinfo.value.status == 409
    assert excinfo.value.extra["existing_ip"] == "192.168.0.1"


def test_process_reservation_duplicate_hostname_is_conflict(tmp_path, monkeypatch):
    config = _config(tmp_path, monkeypatch)
    with pytest.raises(svc.ReservationError) as excinfo:
        svc.process_reservation(
            {"mac": "AA:BB:CC:DD:EE:FF", "hostname": "proxmox", "host_type": "servers"},
            config, pihole_importer,
        )
    assert excinfo.value.status == 409
    assert excinfo.value.extra["existing_ip"] == "192.168.0.6"


def test_process_reservation_exact_repeat_is_idempotent(tmp_path, monkeypatch):
    config = _config(tmp_path, monkeypatch)
    with open(config.reservations_file, encoding="utf-8") as f:
        before = f.read()

    result = svc.process_reservation(
        {"mac": "ac:91:9b:00:00:07", "hostname": "FIOS", "host_type": "servers"},
        config, pihole_importer,
    )

    assert result["status"] == "exists"
    assert result["ip"] == "192.168.0.1"
    assert result["host_type"] == "Servers"
    with open(config.reservations_file, encoding="utf-8") as f:
        assert f.read() == before


def test_process_reservation_unknown_host_type(tmp_path, monkeypatch):
    config = _config(tmp_path, monkeypatch)
    with pytest.raises(svc.ReservationError) as excinfo:
        svc.process_reservation(
            {"mac": "AA:BB:CC:DD:EE:FF", "hostname": "newhost", "host_type": "guests"},
            config, pihole_importer,
        )
    assert excinfo.value.status == 404
    assert "Servers" in excinfo.value.extra["valid_host_types"]


def test_process_reservation_section_full(tmp_path, monkeypatch):
    config = _config(tmp_path, monkeypatch)
    with pytest.raises(svc.ReservationError) as excinfo:
        svc.process_reservation(
            {"mac": "AA:BB:CC:DD:EE:FF", "hostname": "newhost", "host_type": "endpoints"},
            config, pihole_importer,
        )
    assert excinfo.value.status == 503


def test_process_reservation_invalid_mac(tmp_path, monkeypatch):
    config = _config(tmp_path, monkeypatch)
    with pytest.raises(svc.ReservationError) as excinfo:
        svc.process_reservation(
            {"mac": "not-a-mac", "hostname": "newhost", "host_type": "servers"},
            config, pihole_importer,
        )
    assert excinfo.value.status == 400


def test_process_reservation_invalid_hostname(tmp_path, monkeypatch):
    config = _config(tmp_path, monkeypatch)
    with pytest.raises(svc.ReservationError) as excinfo:
        svc.process_reservation(
            {"mac": "AA:BB:CC:DD:EE:FF", "hostname": "not valid!", "host_type": "servers"},
            config, pihole_importer,
        )
    assert excinfo.value.status == 400


# ---------- Token loading ----------

def test_load_token_prefers_env_var(tmp_path, monkeypatch):
    monkeypatch.setenv("MACADDR_SERVICE_TOKEN", "from-env")
    assert svc.load_token(str(tmp_path / "missing")) == "from-env"


def test_load_token_missing_file_returns_none(tmp_path, monkeypatch):
    monkeypatch.delenv("MACADDR_SERVICE_TOKEN", raising=False)
    assert svc.load_token(str(tmp_path / "missing")) is None


def test_load_token_reads_file(tmp_path, monkeypatch):
    monkeypatch.delenv("MACADDR_SERVICE_TOKEN", raising=False)
    token_file = tmp_path / "token"
    token_file.write_text("from-file\n")
    os.chmod(token_file, 0o600)
    assert svc.load_token(str(token_file)) == "from-file"


def test_load_token_read_prefers_env_var(tmp_path, monkeypatch):
    monkeypatch.setenv("MACADDR_SERVICE_READ_TOKEN", "read-from-env")
    assert svc.load_token(str(tmp_path / "missing"), env_var="MACADDR_SERVICE_READ_TOKEN", token_name="read") == "read-from-env"


def test_load_token_read_reads_file(tmp_path, monkeypatch):
    monkeypatch.delenv("MACADDR_SERVICE_READ_TOKEN", raising=False)
    token_file = tmp_path / "read_token"
    token_file.write_text("read-from-file\n")
    os.chmod(token_file, 0o600)
    assert svc.load_token(str(token_file), env_var="MACADDR_SERVICE_READ_TOKEN", token_name="read") == "read-from-file"


def test_load_token_read_missing_returns_none(tmp_path, monkeypatch):
    monkeypatch.delenv("MACADDR_SERVICE_READ_TOKEN", raising=False)
    assert svc.load_token(str(tmp_path / "missing"), env_var="MACADDR_SERVICE_READ_TOKEN", token_name="read") is None


# ---------- query_reservation (read-only) ----------

def test_query_reservation_returns_existing_ip(tmp_path, monkeypatch):
    config = _config(tmp_path, monkeypatch)
    with open(config.reservations_file, encoding="utf-8") as f:
        before = f.read()

    result = svc.query_reservation("AC:91:9B:00:00:07", "fios", config, pihole_importer)
    assert result == {
        "status": "exists",
        "mac": "AC:91:9B:00:00:07",
        "hostname": "fios",
        "host_type": "Servers",
        "ip": "192.168.0.1",
    }
    # No files modified
    with open(config.reservations_file, encoding="utf-8") as f:
        assert f.read() == before


def test_query_reservation_not_found(tmp_path, monkeypatch):
    config = _config(tmp_path, monkeypatch)
    with pytest.raises(svc.ReservationError) as excinfo:
        svc.query_reservation("AA:BB:CC:DD:EE:99", "nonexistent", config, pihole_importer)
    assert excinfo.value.status == 404
    assert excinfo.value.message == "reservation not found"


def test_query_reservation_conflict_mac(tmp_path, monkeypatch):
    config = _config(tmp_path, monkeypatch)
    # AC:91:9B:00:00:07 exists with hostname 'fios', so 'otherhost' collides
    with pytest.raises(svc.ReservationError) as excinfo:
        svc.query_reservation("AC:91:9B:00:00:07", "otherhost", config, pihole_importer)
    assert excinfo.value.status == 409
    assert excinfo.value.message == "mac already reserved"
    assert excinfo.value.extra["existing_ip"] == "192.168.0.1"


def test_query_reservation_conflict_hostname(tmp_path, monkeypatch):
    config = _config(tmp_path, monkeypatch)
    # 'proxmox' exists with mac A8:A1:59:00:00:06, so different mac collides
    with pytest.raises(svc.ReservationError) as excinfo:
        svc.query_reservation("AA:BB:CC:DD:EE:99", "proxmox", config, pihole_importer)
    assert excinfo.value.status == 409
    assert excinfo.value.message == "hostname already reserved"
    assert excinfo.value.extra["existing_ip"] == "192.168.0.6"


def test_query_reservation_validates_inputs(tmp_path, monkeypatch):
    config = _config(tmp_path, monkeypatch)

    with pytest.raises(svc.ReservationError) as exc:
        svc.query_reservation("", "host", config, pihole_importer)
    assert exc.value.status == 400

    with pytest.raises(svc.ReservationError) as exc:
        svc.query_reservation("AA:BB:CC:DD:EE:FF", "", config, pihole_importer)
    assert exc.value.status == 400

    with pytest.raises(svc.ReservationError) as exc:
        svc.query_reservation("invalid-mac", "host", config, pihole_importer)
    assert exc.value.status == 400

    with pytest.raises(svc.ReservationError) as exc:
        svc.query_reservation("AA:BB:CC:DD:EE:FF", "invalid host!", config, pihole_importer)
    assert exc.value.status == 400


def test_query_reservation_never_runs_importer_and_changes_no_files(tmp_path, monkeypatch):
    importer_called = []
    monkeypatch.setattr(svc, "run_importer", lambda cfg: importer_called.append(1))
    config = _config(tmp_path, monkeypatch)

    stat_before = os.stat(config.reservations_file)
    svc.query_reservation("AC:91:9B:00:00:07", "fios", config, pihole_importer)
    stat_after = os.stat(config.reservations_file)

    assert stat_before.st_mtime == stat_after.st_mtime
    assert len(importer_called) == 0


# ---------- Trusted-network connection filter ----------

def test_verify_request_allows_only_configured_network():
    handler_cls = svc.make_handler(
        svc.ServiceConfig("", "", "", "", "secret"), pihole_importer
    )
    server = svc.TrustedNetworkServer(
        ("127.0.0.1", 0), handler_cls, ipaddress.ip_network("127.0.0.0/8")
    )
    try:
        assert server.verify_request(None, ("127.0.0.1", 5000)) is True
        assert server.verify_request(None, ("10.0.0.5", 5000)) is False
    finally:
        server.server_close()


# ---------- End-to-end HTTP round trip ----------

def test_end_to_end_http_roundtrip(tmp_path, monkeypatch):
    config = _config(tmp_path, monkeypatch)
    handler_cls = svc.make_handler(config, pihole_importer)
    server = svc.TrustedNetworkServer(
        ("127.0.0.1", 0), handler_cls, ipaddress.ip_network("127.0.0.0/8")
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)

        # Missing token -> 401.
        conn.request("POST", "/reservations", body=json.dumps({}), headers={
            "Content-Type": "application/json",
        })
        resp = conn.getresponse()
        assert resp.status == 401
        resp.read()

        # Valid request -> 201, with the reservation actually written.
        body = json.dumps({
            "mac": "AA:BB:CC:DD:EE:FF", "hostname": "newhost", "host_type": "servers",
        })
        conn.request("POST", "/reservations", body=body, headers={
            "Authorization": "Bearer secret",
            "Content-Type": "application/json",
        })
        resp = conn.getresponse()
        payload = json.loads(resp.read())
        assert resp.status == 201
        assert payload["ip"] == "192.168.0.3"

        # Repeating the same request -> 200, idempotent, no new IP assigned.
        conn.request("POST", "/reservations", body=body, headers={
            "Authorization": "Bearer secret",
            "Content-Type": "application/json",
        })
        resp = conn.getresponse()
        payload = json.loads(resp.read())
        assert resp.status == 200
        assert payload["status"] == "exists"
        assert payload["ip"] == "192.168.0.3"

        conn.request("GET", "/healthz")
        resp = conn.getresponse()
        assert resp.status == 200
        resp.read()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_end_to_end_token_isolation_and_queries(tmp_path, monkeypatch):
    """Verify read/write token isolation and GET /reservations behavior."""
    config = _config(tmp_path, monkeypatch, token="write-token", read_token="read-token")
    handler_cls = svc.make_handler(config, pihole_importer)
    server = svc.TrustedNetworkServer(
        ("127.0.0.1", 0), handler_cls, ipaddress.ip_network("127.0.0.0/8")
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)

        # 1. Read token can successfully query GET /reservations
        conn.request(
            "GET",
            "/reservations?mac=AC:91:9B:00:00:07&hostname=fios",
            headers={"Authorization": "Bearer read-token"},
        )
        resp = conn.getresponse()
        payload = json.loads(resp.read())
        assert resp.status == 200
        assert payload["status"] == "exists"
        assert payload["ip"] == "192.168.0.1"

        # 2. Querying non-existent pair returns 404
        conn.request(
            "GET",
            "/reservations?mac=00:11:22:33:44:55&hostname=unknownhost",
            headers={"Authorization": "Bearer read-token"},
        )
        resp = conn.getresponse()
        payload = json.loads(resp.read())
        assert resp.status == 404
        assert payload["error"] == "reservation not found"

        # 3. Querying with MAC collision returns 409
        conn.request(
            "GET",
            "/reservations?mac=AC:91:9B:00:00:07&hostname=differenthost",
            headers={"Authorization": "Bearer read-token"},
        )
        resp = conn.getresponse()
        payload = json.loads(resp.read())
        assert resp.status == 409
        assert payload["error"] == "mac already reserved"
        assert payload["existing_ip"] == "192.168.0.1"

        # 4. Querying with hostname collision returns 409
        conn.request(
            "GET",
            "/reservations?mac=00:11:22:33:44:55&hostname=proxmox",
            headers={"Authorization": "Bearer read-token"},
        )
        resp = conn.getresponse()
        payload = json.loads(resp.read())
        assert resp.status == 409
        assert payload["error"] == "hostname already reserved"
        assert payload["existing_ip"] == "192.168.0.6"

        # 5. Missing query parameters returns 400
        conn.request(
            "GET",
            "/reservations?mac=AC:91:9B:00:00:07",
            headers={"Authorization": "Bearer read-token"},
        )
        resp = conn.getresponse()
        assert resp.status == 400
        resp.read()

        # 6. Read token MUST NOT authorize POST /reservations -> 401
        post_body = json.dumps({
            "mac": "AA:BB:CC:DD:EE:11", "hostname": "writehost", "host_type": "servers",
        })
        conn.request(
            "POST",
            "/reservations",
            body=post_body,
            headers={"Authorization": "Bearer read-token", "Content-Type": "application/json"},
        )
        resp = conn.getresponse()
        assert resp.status == 401
        resp.read()

        # 7. Write token MUST NOT authorize GET /reservations -> 401
        conn.request(
            "GET",
            "/reservations?mac=AC:91:9B:00:00:07&hostname=fios",
            headers={"Authorization": "Bearer write-token"},
        )
        resp = conn.getresponse()
        assert resp.status == 401
        resp.read()

        # 8. Missing token on GET /reservations -> 401
        conn.request("GET", "/reservations?mac=AC:91:9B:00:00:07&hostname=fios")
        resp = conn.getresponse()
        assert resp.status == 401
        resp.read()

        # 9. Write token can still POST /reservations -> 201
        conn.request(
            "POST",
            "/reservations",
            body=post_body,
            headers={"Authorization": "Bearer write-token", "Content-Type": "application/json"},
        )
        resp = conn.getresponse()
        payload = json.loads(resp.read())
        assert resp.status == 201
        assert payload["ip"] == "192.168.0.3"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


# ---------- Active Lease and ARP Awareness (Layer 2) ----------

def test_read_active_leases_parses_dnsmasq_format(tmp_path):
    """Verify read_active_leases correctly parses valid dnsmasq lease files."""
    leases_file = tmp_path / "dhcp.leases"
    leases_file.write_text(
        "1790999056 44:d5:cc:00:00:0a 192.168.0.26 test02 01:44:d5:cc:00:00:0a\n"
        "1791059506 2a:aa:0f:00:00:0b 192.168.0.221 Pixel-10 01:2a:aa:0f:00:00:0b\n"
        "# Comment line\n"
        "\n"
    )
    leases = svc.read_active_leases(str(leases_file))
    assert leases == {
        "192.168.0.26": "44:D5:CC:00:00:0A",
        "192.168.0.221": "2A:AA:0F:00:00:0B",
    }


def test_read_active_leases_handles_missing_file():
    """Verify read_active_leases returns empty dict if file does not exist."""
    assert svc.read_active_leases("/nonexistent/dhcp.leases") == {}


def test_find_free_ip_skips_active_lease_for_different_mac(tmp_path):
    """Candidate IP present in dhcp.leases for another device must be skipped."""
    path = _write_sample(tmp_path / "macaddr.txt")
    lines, _ = svc.read_reservations(str(path))
    sections = svc.parse_sections(lines)
    used = {e.ip for s in sections for e in s.entries}
    servers = svc.find_section(sections, "servers")

    # 192.168.0.3 is the first free IP in macaddr.txt, but leased to a different MAC
    leases = {"192.168.0.3": "44:D5:CC:00:00:0A"}
    target_mac = "BC:24:11:00:00:0E"

    free_ip = svc.find_free_ip(
        servers, used, "192.168.0.", target_mac=target_mac, leases_map=leases
    )
    # Should skip .3 and allocate .4
    assert free_ip == "192.168.0.4"


def test_find_free_ip_allows_active_lease_for_same_mac(tmp_path):
    """Candidate IP currently leased to the requesting device should be retained."""
    path = _write_sample(tmp_path / "macaddr.txt")
    lines, _ = svc.read_reservations(str(path))
    sections = svc.parse_sections(lines)
    used = {e.ip for s in sections for e in s.entries}
    servers = svc.find_section(sections, "servers")

    target_mac = "BC:24:11:00:00:0E"
    leases = {"192.168.0.3": target_mac}

    free_ip = svc.find_free_ip(
        servers, used, "192.168.0.", target_mac=target_mac, leases_map=leases
    )
    # Target MAC already holds the lease on .3, so .3 is acceptable
    assert free_ip == "192.168.0.3"


def test_find_free_ip_skips_arp_neighbor_for_different_mac(tmp_path, monkeypatch):
    """Candidate IP responding in ARP cache with different MAC must be skipped."""
    path = _write_sample(tmp_path / "macaddr.txt")
    lines, _ = svc.read_reservations(str(path))
    sections = svc.parse_sections(lines)
    used = {e.ip for s in sections for e in s.entries}
    servers = svc.find_section(sections, "servers")

    # Stub check_arp_neighbor to simulate .3 being active with another MAC
    def _mock_arp(ip):
        if ip == "192.168.0.3":
            return "44:D5:CC:00:00:0A"
        return None

    monkeypatch.setattr(svc, "check_arp_neighbor", _mock_arp)

    free_ip = svc.find_free_ip(
        servers, used, "192.168.0.", target_mac="BC:24:11:00:00:0E", check_arp=True
    )
    assert free_ip == "192.168.0.4"


def test_process_dns_alias_enforces_caddy_ip_and_idempotency(tmp_path, monkeypatch):
    """POST /dns-aliases only permits config.caddy_ip, writes aliases, and is idempotent."""
    config = _config(tmp_path, monkeypatch)

    with pytest.raises(svc.ReservationError) as excinfo:
        svc.process_dns_alias({"hostname": "twenty", "ip": "192.168.0.99"}, config, pihole_importer)
    assert excinfo.value.status == 403

    dry = svc.process_dns_alias({"hostname": "twenty", "dry_run": True}, config, pihole_importer)
    assert dry["status"] == "dry-run"
    assert dry["ip"] == "192.168.0.16"

    created = svc.process_dns_alias({"hostname": "twenty"}, config, pihole_importer)
    assert created["status"] == "created"
    assert created["fqdn"] == "twenty.home.lan"
    assert created["importer_ok"] is True

    again = svc.process_dns_alias({"hostname": "twenty.home.lan"}, config, pihole_importer)
    assert again["status"] == "exists"

    queried = svc.query_dns_alias("twenty", config, pihole_importer)
    assert queried == {
        "status": "exists",
        "ip": "192.168.0.16",
        "fqdn": "twenty.home.lan",
        "hostname": "twenty",
    }


def test_list_all_reservations_needs_the_read_token(tmp_path, monkeypatch):
    """GET /reservations/all returns every row and rejects the write token."""
    config = _config(tmp_path, monkeypatch, token="write-token", read_token="read-token")
    server = svc.TrustedNetworkServer(
        ("127.0.0.1", 0), svc.make_handler(config, pihole_importer),
        ipaddress.ip_network("127.0.0.0/8"))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
        conn.request("GET", "/reservations/all", headers={"Authorization": "Bearer write-token"})
        resp = conn.getresponse()
        resp.read()
        assert resp.status == 401

        conn.request("GET", "/reservations/all", headers={"Authorization": "Bearer read-token"})
        resp = conn.getresponse()
        rows = json.loads(resp.read())["reservations"]
        assert resp.status == 200
        assert len(rows) == 6
        assert rows[0] == {"mac": "AC:91:9B:00:00:07", "ip": "192.168.0.1",
                           "hostname": "fios", "section": "Servers"}

        url = f"http://127.0.0.1:{server.server_address[1]}"
        assert reservation_list.fetch(url, "read-token") == rows
    finally:
        server.shutdown()
        server.server_close()
