import asyncio
import json

from fastapi.testclient import TestClient

from canalwatch import __version__
from canalwatch.api import create_app, snapshot_frame
from canalwatch.service import Service


def frame_payload(frame):
    lines = frame.strip().split("\n")
    assert lines[1] == "event: snapshot"
    return json.loads(lines[2].removeprefix("data: "))


def test_status_reports_backend_version_and_capabilities(tmp_path):
    with TestClient(create_app(tmp_path, background=False)) as client:
        status = client.get("/v1/status").json()
    assert status["backend_version"] == __version__
    assert "commuter_risk" in status["capabilities"]
    assert "sse_ports_on_change" in status["capabilities"]


def test_stream_sends_port_board_on_connect_and_on_change_only(tmp_path, monkeypatch):
    async def started():
        svc = Service(tmp_path)
        await svc.refresh()
        return svc

    svc = asyncio.run(started())
    try:
        first, sent = snapshot_frame(svc, None)
        assert "ports" in frame_payload(first)
        assert {"status", "map"} <= frame_payload(first).keys()

        unchanged, sent = snapshot_frame(svc, sent)
        assert "ports" not in frame_payload(unchanged)

        # The fetch age ticks every second; that alone is not a change.
        ports = svc.ports
        monkeypatch.setattr(svc, "ports", lambda: {**ports(), "age_seconds": 12345})
        aged, sent = snapshot_frame(svc, sent)
        assert "ports" not in frame_payload(aged)

        svc.port_rows = [{"id": "row-1", "kind": "expected_arrival", "vessel_name": "Test Freighter"}]
        changed, sent = snapshot_frame(svc, sent)
        assert frame_payload(changed)["ports"]["port_board"][0]["id"] == "row-1"

        # A reconnecting client starts again with the full snapshot.
        reconnect, _ = snapshot_frame(svc, None)
        assert "ports" in frame_payload(reconnect)
    finally:
        svc.store.db.close()
