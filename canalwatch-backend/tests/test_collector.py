import asyncio
import json
from datetime import timedelta

from websockets.asyncio.client import connect as real_connect
from websockets.asyncio.server import serve

import canalwatch.service as service_module
from canalwatch.config import Settings, now_utc
from canalwatch.service import Service
from conftest import message


def test_real_compressed_websocket_ingestion_and_season_shutdown(tmp_path, monkeypatch):
    monkeypatch.setenv("AISSTREAM_API_KEY", "local-test-secret")

    async def scenario():
        subscribed = asyncio.Event()
        can_close = asyncio.Event()
        provider_closed = asyncio.Event()
        observed = {}

        async def provider(ws):
            observed.update(json.loads(await ws.recv()))
            await ws.send(
                json.dumps(
                    {"MessageType": "SubscriptionConfirmation", "Message": {"CompressionEnabled": True}}
                ).encode()
            )
            await ws.send(b"malformed-json")
            now = now_utc()
            for at, along in [(now - timedelta(seconds=60), 6240), (now, 6000)]:
                await ws.send(json.dumps(message(at=at, along=along)).encode())
            subscribed.set()
            await can_close.wait()
            await ws.send(json.dumps({"MessageType": "Unused"}))
            await ws.wait_closed()
            provider_closed.set()

        async with serve(provider, "127.0.0.1", 0, compression="deflate") as server:
            port = server.sockets[0].getsockname()[1]

            def local_connect(url, **kwargs):
                assert url == "wss://stream.aisstream.io/v0/stream"
                assert kwargs["compression"] == "deflate"
                return real_connect(f"ws://127.0.0.1:{port}", proxy=None, **kwargs)

            monkeypatch.setattr(service_module, "connect", local_connect)
            svc = Service(tmp_path)
            svc.config.replace(Settings(season_mode="active", hopa_enabled=False))
            await svc.start()
            try:
                await asyncio.wait_for(subscribed.wait(), 3)
                for _ in range(100):
                    if svc.collector["accepted"] == 2:
                        break
                    await asyncio.sleep(0.01)
                assert svc.collector["accepted"] == 2
                assert svc.collector["rejected"] == 1
                assert observed["APIKey"] == "local-test-secret"
                assert "StaticDataReport" in observed["FilterMessageTypes"]

                # Accepted AIS must reach the snapshot without an explicit
                # refresh or waiting for the five-second maintenance timer.
                async def live_forecast():
                    while svc.snapshot["bridge"]["next_lift"] is None:
                        await asyncio.sleep(0.01)

                await asyncio.wait_for(live_forecast(), 2)
                assert svc.snapshot["data_quality"]["state"] == "receiving_ais"
                assert svc.snapshot["bridge"]["confirmed_bridge_state"] == "unknown"
                svc.config.replace(Settings(season_mode="inactive", hopa_enabled=False))
                can_close.set()
                await asyncio.wait_for(provider_closed.wait(), 3)
                await svc.refresh()
                assert svc.snapshot["season"]["active"] is False
                assert svc.snapshot["data_quality"]["state"] == "off_season"
                assert svc.snapshot["bridge"]["candidates"] == []
            finally:
                can_close.set()
                await svc.stop()

    asyncio.run(scenario())


def test_offseason_never_opens_provider_connection(tmp_path, monkeypatch):
    monkeypatch.setenv("AISSTREAM_API_KEY", "local-test-secret")

    def forbidden(*args, **kwargs):
        raise AssertionError("Off-season collector attempted network connection")

    monkeypatch.setattr(service_module, "connect", forbidden)
    monkeypatch.setattr(service_module, "fetch_hopa", forbidden)

    async def scenario():
        svc = Service(tmp_path)
        svc.config.replace(Settings(season_mode="inactive", hopa_enabled=True))
        await svc.start()
        await asyncio.sleep(0.03)
        assert svc.collector["state"] == "off_season"
        assert svc.hopa_status["state"] == "off_season"
        await svc.stop()

    asyncio.run(scenario())
