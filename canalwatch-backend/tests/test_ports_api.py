from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from canalwatch.api import create_app
from canalwatch.ports import match_port_rows, parse_hopa
from conftest import NOW


HTML = """<html>
<table><tr><th>Vessel Name</th><th>Expected Arrival Date</th><th>Berth</th></tr><tr><td>Test Freighter</td><td>Sep 16 2026 6:00AM</td><td>14</td></tr></table>
<table><tr><th>Vessel Name</th><th>Arrival Date</th><th>Next Port</th></tr><tr><td>Docked Ship</td><td>Sep 15 2026 6:00AM</td><td>Toronto</td></tr></table>
<table><tr><th>Vessel Name</th><th>Departure Date</th><th>Next Port</th></tr><tr><td>Departed Ship</td><td>Sep 15 2026 8:00PM</td><td>Montreal</td></tr></table>
</html>"""


def test_hopa_tables_have_provenance_and_stable_ids():
    first = parse_hopa(HTML, NOW)
    second = parse_hopa(HTML, NOW + timedelta(minutes=15))
    assert len(first["rows"]) == 3
    assert first["rows"][0]["id"] == second["rows"][0]["id"]
    assert first["rows"][0]["at"].startswith("2026-09-16T10:00")
    assert first["rows"][0]["timezone_assumed"] == "America/Toronto"
    assert "hopa" in first["rows"][0]["source"]


def test_port_structure_change_does_not_wipe_cache():
    with pytest.raises(ValueError):
        parse_hopa("<html>Access denied</html>", NOW)


def test_ambiguous_vessel_names_do_not_link():
    snapshot = parse_hopa(HTML, NOW)
    vessels = [
        {"name": "Test Freighter", "mmsi": "316000001"},
        {"name": "TEST FREIGHTER", "mmsi": "316000002"},
    ]
    assert match_port_rows(snapshot, vessels)[0]["matched_mmsi"] is None
    match = match_port_rows(snapshot, vessels[:1])[0]
    assert match["matched_mmsi"] == "316000001"
    assert match["match_confirmed"] is False


def test_api_no_key_live_not_ready_geojson_and_no_false_down(tmp_path, monkeypatch):
    monkeypatch.delenv("AISSTREAM_API_KEY", raising=False)
    monkeypatch.delenv("AISSTREAM_API_KEY_FILE", raising=False)
    with TestClient(create_app(tmp_path, background=False)) as client:
        assert client.get("/health/live").status_code == 200
        assert client.get("/health/ready").status_code == 503
        state = client.get("/v1/status").json()
        assert state["bridge"]["next_lift"] is None
        assert state["bridge"]["confirmed_bridge_state"] == "unknown"
        point = client.get("/v1/map").json()["features"][0]["geometry"]["coordinates"]
        assert point[0] < -79 and point[1] > 43
        response = client.get("/v1/bridge?arrival_offset_minutes=15").json()
        assert response["no_overlap_means_bridge_down"] is False
        assert client.get("/v1/bridge?arrival_offset_minutes=-1").status_code == 422
        assert client.get("/v1/vessels/not-mmsi/track").status_code == 422


def test_admin_auth_persistent_profile_no_secret_in_status(tmp_path, monkeypatch):
    monkeypatch.setenv("ADMIN_TOKEN", "test-admin-secret")
    monkeypatch.setenv("AISSTREAM_API_KEY", "test-ais-secret")
    app = create_app(tmp_path, background=False)
    with TestClient(app) as client:
        body = {
            "source": "Owner measured height",
            "air_draft_m": 3,
            "verified_on": "2026-01-01",
            "valid_until": "2026-12-31",
        }
        assert client.put("/v1/profiles/316001234", json=body).status_code == 401
        response = client.put(
            "/v1/profiles/316001234", json=body, headers={"Authorization": "Bearer test-admin-secret"}
        )
        assert response.status_code == 200
        assert "test-ais-secret" not in client.get("/v1/status").text
    with TestClient(create_app(tmp_path, background=False)) as client:
        profiles = client.get("/v1/profiles", headers={"Authorization": "Bearer test-admin-secret"}).json()
        assert profiles["profiles"]["316001234"]["air_draft_m"] == 3


def test_optional_read_auth_and_disabled_admin(tmp_path, monkeypatch):
    monkeypatch.setenv("READ_TOKEN", "read-secret")
    monkeypatch.delenv("ADMIN_TOKEN", raising=False)
    monkeypatch.delenv("ADMIN_TOKEN_FILE", raising=False)
    with TestClient(create_app(tmp_path, background=False)) as client:
        assert client.get("/v1/map").status_code == 401
        assert client.get("/v1/map", headers={"Authorization": "Bearer read-secret"}).status_code == 200
        assert client.get("/health/live").status_code == 200
        assert client.delete("/v1/profiles/316001234").status_code == 503


def test_unreadable_read_token_file_fails_closed(tmp_path, monkeypatch):
    monkeypatch.setenv("READ_TOKEN_FILE", str(tmp_path / "does-not-exist"))
    with TestClient(create_app(tmp_path, background=False)) as client:
        assert client.get("/v1/status").status_code == 503
