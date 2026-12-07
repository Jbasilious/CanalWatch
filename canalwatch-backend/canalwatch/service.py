from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import random
import time
from datetime import datetime, timedelta
from pathlib import Path

from websockets.asyncio.client import connect

from . import __version__
from .ais import MESSAGE_TYPES, decode
from .config import BRIDGE_SOURCE, HOPA_SOURCE, ConfigStore, iso, now_utc, read_secret, season_state
from .geometry import channel_features, geo_point
from .ports import correlate_port_calls, fetch_hopa
from .predictor import Predictor, age_seconds
from .storage import Store

log = logging.getLogger("canalwatch")


# commuter_risk: candidates carry closure scenarios and bridge.commuter_settings.
# sse_ports_on_change: /v1/events omits "ports" while the port board is unchanged.
CAPABILITIES = ("commuter_risk", "sse_ports_on_change")


class Service:
    def __init__(self, data_dir: Path):
        data_dir.mkdir(parents=True, exist_ok=True)
        self.config = ConfigStore(data_dir)
        self.store = Store(data_dir / "canalwatch.sqlite3")
        self.store.route_model.learned = self.store.get_meta("learned_routes", [])
        self.predictor = Predictor(self.store.prediction_history(2000), self.store.route_model)
        self.learning_due = None
        self.history_info = {}
        self.started_at = now_utc()
        self.stopping = asyncio.Event()
        self.changed = asyncio.Condition()
        self.dirty = asyncio.Event()
        self.revision = 0
        self.tasks = []
        self.snapshot = {}
        self.vessels = []
        self.port_rows = []
        self.last_tick = self.started_at
        self.last_ais_at = None
        self.collector = {
            "state": "starting",
            "connected": False,
            "subscription_confirmed": False,
            "compression_enabled": None,
            "messages": 0,
            "accepted": 0,
            "rejected": 0,
            "reconnects": 0,
            "last_error": None,
        }
        self.hopa_status = {
            "state": "starting",
            "last_attempt_at": None,
            "last_success_at": self.store.get_meta("hopa", {}).get("fetched_at"),
            "last_error": None,
        }

    async def start(self):
        await self.refresh()
        self.tasks = [
            asyncio.create_task(self.maintenance(), name="maintenance"),
            asyncio.create_task(self.collect(), name="ais"),
            asyncio.create_task(self.port_poll(), name="hopa"),
        ]

    async def stop(self):
        self.stopping.set()
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        self.store.close()

    async def delay(self, seconds):
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self.stopping.wait(), timeout=seconds)

    async def refresh(self, now=None):
        now = now or now_utc()
        self.config.reload()
        s = self.config.settings
        season = season_state(s, now)
        self.vessels = self.store.vessels(now)
        self.port_rows = correlate_port_calls(
            self.store.get_meta("hopa", {}), self.vessels, s, now, self.store.events(500)
        )
        self.store.port_contexts = {v["mmsi"]: v.get("port_context") for v in self.vessels}
        crossings = {e["mmsi"]: e for e in reversed(self.store.events(500))}
        for v in self.vessels:
            if v["mmsi"] in crossings:
                v["latest_ais_crossing"] = crossings[v["mmsi"]]
        if self.learning_due is None or now >= self.learning_due:
            new = self.store.collect_passages(s)
            if new or self.learning_due is None:
                await asyncio.to_thread(self.store.route_model.train, self.store.passages(), s)
                self.store.set_meta("learned_routes", self.store.route_model.learned)
            self.history_info = self.store.history_stats()
            self.learning_due = now + timedelta(minutes=1)
        result = self.predictor.update(self.vessels, s, now, season["active"])
        self.store.save_predictions(result.pop("history_updates"), now, s)
        age = age_seconds(self.last_ais_at, now) if self.last_ais_at else None
        if not season["active"]:
            quality = "off_season"
        elif not read_secret("AISSTREAM_API_KEY"):
            quality = "needs_api_key"
        elif not self.collector["connected"]:
            quality = "disconnected"
        elif age is None:
            quality = "warming_up"
        elif age > s.position_fresh_seconds:
            quality = "stale"
        else:
            quality = "receiving_ais"
        # A stale saved forecast isn't promoted to a live headline after restart/outage.
        if quality != "receiving_ais":
            result["next_lift"] = None
            result["current_lift"] = None
            result["waiting_lift"] = None
            result["next_event"] = None
            result["current_event"] = None
            result["arrival_risk_curve"] = []
            result["bridge_events"] = []
            result["closure_windows"] = []
            result["state"] = "UNKNOWN" if quality != "off_season" else "OFF_SEASON"
        self.revision += 1
        self.snapshot = {
            "api_version": "1",
            "backend_version": __version__,
            # Clients test for features here instead of comparing version strings.
            "capabilities": list(CAPABILITIES),
            "generated_at": iso(now),
            "revision": self.revision,
            "bridge": {
                "id": "burlington-canal",
                "name": "Burlington Canal Lift Bridge",
                "latitude": s.bridge_lat,
                "longitude": s.bridge_lon,
                "timezone": "America/Toronto",
                "source_url": BRIDGE_SOURCE,
                "nominal_lowered_clearance_m": s.lowered_clearance_m,
                "clearance_safety_margin_m": s.clearance_safety_margin_m,
                "conservative_clearance_m": s.conservative_clearance_m,
                **result,
            },
            "season": season,
            "data_quality": {
                "state": quality,
                "last_ais_position_at": self.last_ais_at,
                "last_ais_age_seconds": round(age) if age is not None else None,
                "position_fresh_seconds": s.position_fresh_seconds,
                "fresh_vessels": sum(
                    v["approach"].get("age_seconds", 999999) <= s.position_fresh_seconds for v in self.vessels
                ),
                "continuous_since": iso(self.started_at),
                "config_error": self.config.error,
            },
            "collector": dict(self.collector),
            "port_source": dict(self.hopa_status),
            "history": {
                **self.history_info,
                "archive_enabled": s.archive_enabled,
                "archive_retention_days": s.archive_retention_days,
                "indexed_retention_days": s.history_retention_days,
            },
            "learning": {
                "learned_route_count": len(self.store.route_model.learned),
                "minimum_passages_per_route": s.route_min_passages,
                "route_basis": "Completed AIS canal transits; seed corridors until enough observations",
                "road_timing_calibrated": False,
            },
            "early_port_watch": [
                r
                for r in self.port_rows
                if r.get("kind") == "expected_arrival"
                and r.get("canal_status") not in ("position_in_harbour", "stale_port_record")
                and r.get("at")
                and now
                < datetime.fromisoformat(r["at"])
                <= now + timedelta(hours=s.hopa_intent_horizon_hours)
            ][:30],
        }
        self.last_tick = now
        async with self.changed:
            self.changed.notify_all()

    async def maintenance(self):
        prune_at = now_utc()
        last_refresh = 0
        while not self.stopping.is_set():
            # New AIS/static data wakes prediction immediately; coalesce bursts
            # to at most one snapshot per second. The timer still ages quiet data.
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self.dirty.wait(), timeout=5)
            await self.delay(max(0, 1 - (time.monotonic() - last_refresh)))
            self.dirty.clear()
            try:
                await self.refresh()
                last_refresh = time.monotonic()
                if now_utc() >= prune_at:
                    self.store.prune(now_utc(), self.config.settings)
                    prune_at = now_utc() + timedelta(hours=6)
            except Exception as exc:
                # Don't log payloads or exception text (may contain connection secrets).
                log.error("Maintenance failed (%s)", type(exc).__name__)

    async def collect(self):
        failures = 0
        while not self.stopping.is_set():
            s = self.config.settings
            if not season_state(s, now_utc())["active"]:
                self.collector.update(state="off_season", connected=False)
                await self.delay(15)
                continue
            key = read_secret("AISSTREAM_API_KEY")
            if not key:
                self.collector.update(state="needs_api_key", connected=False)
                await self.delay(15)
                continue
            self.collector.update(state="connecting", subscription_confirmed=False, compression_enabled=None)
            connected_at = None
            try:
                # Fixed service URL. Compression avoids AISStream's uncompressed throttling.
                async with connect(
                    "wss://stream.aisstream.io/v0/stream",
                    compression="deflate",
                    open_timeout=20,
                    ping_interval=20,
                    ping_timeout=30,
                    close_timeout=5,
                    max_size=1_000_000,
                    max_queue=64,
                ) as socket:
                    await socket.send(
                        json.dumps(
                            {
                                "APIKey": key,
                                "BoundingBoxes": [s.bounding_box],
                                "FilterMessageTypes": MESSAGE_TYPES,
                            }
                        )
                    )
                    connected_at = now_utc()
                    self.collector.update(state="connected", connected=True, last_error=None)
                    self.dirty.set()
                    while not self.stopping.is_set():
                        if (
                            not season_state(self.config.settings, now_utc())["active"]
                            or read_secret("AISSTREAM_API_KEY") != key
                            or self.config.settings.bounding_box != s.bounding_box
                        ):
                            break
                        try:
                            raw = await asyncio.wait_for(socket.recv(), timeout=10)
                        except TimeoutError:
                            continue  # a quiet harbour is not a failed WebSocket
                        received = now_utc()
                        self.collector["messages"] += 1
                        try:
                            obj = json.loads(raw)
                            if not isinstance(obj, dict):
                                raise ValueError("Expected object")
                            if obj.get("MessageType") == "SubscriptionConfirmation":
                                self.collector.update(
                                    subscription_confirmed=True,
                                    compression_enabled=(obj.get("Message") or {}).get("CompressionEnabled"),
                                )
                                failures = 0
                                continue
                            if "error" in obj or "Error" in obj:
                                raise ConnectionError("AIS provider rejected subscription")
                            event = decode(obj, received)
                            if event and self.store.ingest(event, self.config.settings):
                                self.collector["accepted"] += 1
                                if "position" in event:
                                    self.last_ais_at = max(self.last_ais_at or event["at"], event["at"])
                                self.dirty.set()
                            else:
                                self.collector["rejected"] += 1
                        except (ValueError, TypeError, KeyError, AttributeError):
                            self.collector["rejected"] += 1
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.collector.update(
                    state="retrying",
                    last_error=f"AIS connection failed ({type(exc).__name__}); check key, account limits, and network",
                )
                log.warning("AIS reconnect needed (%s)", type(exc).__name__)
                self.collector["reconnects"] += 1
                if connected_at and (now_utc() - connected_at).total_seconds() > 120:
                    failures = 0
                failures += 1
            finally:
                self.collector["connected"] = False
                self.dirty.set()
            # Poll in small pieces so winter hibernation doesn't wait for a long backoff.
            retry_seconds = min(300, 2 ** min(failures, 8)) + random.uniform(0, 3)
            await self.delay(retry_seconds)

    async def port_poll(self):
        due = now_utc()
        while not self.stopping.is_set():
            s = self.config.settings
            if not s.hopa_enabled or not season_state(s, now_utc())["active"]:
                self.hopa_status["state"] = "disabled" if not s.hopa_enabled else "off_season"
                await self.delay(15)
                continue
            if now_utc() < due:
                await self.delay(15)
                continue
            now = now_utc()
            self.hopa_status.update(state="fetching", last_attempt_at=iso(now))
            try:
                data = await asyncio.to_thread(fetch_hopa, now)
                self.store.set_meta("hopa", data)
                self.store.record_port_snapshot(data)
                history = {row["id"]: row for row in self.store.get_meta("hopa_history", [])}
                for row in data["rows"]:
                    history[row["id"]] = row
                cutoff = iso(now - timedelta(days=s.event_retention_days))
                retained = [row for row in history.values() if row["fetched_at"] >= cutoff]
                self.store.set_meta(
                    "hopa_history", sorted(retained, key=lambda r: r["fetched_at"], reverse=True)[:10000]
                )
                self.hopa_status.update(state="available", last_success_at=iso(now), last_error=None)
                self.dirty.set()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.hopa_status.update(
                    state="unavailable",
                    last_error=f"Public port table unavailable ({type(exc).__name__}); cached data and AIS crossings remain available",
                )
                log.warning("HOPA fetch unavailable (%s)", type(exc).__name__)
            due = now_utc() + timedelta(minutes=s.hopa_poll_minutes)

    def public_vessels(self) -> list[dict]:
        return [{k: value for k, value in v.items() if k not in ("track", "profile")} for v in self.vessels]

    def geojson(self) -> dict:
        features = channel_features(self.config.settings)
        features.extend(self.store.route_model.features(self.config.settings))
        for v in self.public_vessels():
            p = v.get("position")
            if p:
                features.append(geo_point(p["lat"], p["lon"], {**v, "kind": "vessel"}, v["mmsi"]))
        return {
            "type": "FeatureCollection",
            "generated_at": self.snapshot["generated_at"],
            "features": features,
        }

    def ports(self) -> dict:
        cached = self.store.get_meta("hopa", {})
        fetched = cached.get("fetched_at")
        age = age_seconds(fetched, now_utc()) if fetched else None
        return {
            "source_url": HOPA_SOURCE,
            "source_status": dict(self.hopa_status),
            "fetched_at": fetched,
            "age_seconds": round(age) if age is not None else None,
            "stale": age is None or age > self.config.settings.hopa_poll_minutes * 120,
            "port_board": self.port_rows,
            "ais_crossings": self.store.events(100),
            "notes": [
                "HOPA berth arrivals/departures and AIS canal crossings are different events.",
                "Fresh port arrivals/departures are cross-referenced with AIS position and direction to support canal-passage forecasts.",
                "Port schedules and declared AIS ETA do not directly establish a lift time.",
                "Name-only port matches are suggestions, not verified vessel identity.",
            ],
        }
