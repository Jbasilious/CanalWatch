from __future__ import annotations

import asyncio
import hmac
import json
import os
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from . import __version__
from .config import Profile, Settings, iso, now_utc, read_secret
from .service import Service
from .events import arrival_risk


def validate_mmsi(value: str) -> str:
    if len(value) != 9 or not value.isdigit():
        raise HTTPException(422, "MMSI must be nine digits")
    return value


def snapshot_frame(svc: Service, sent_ports: str | None) -> tuple[str, str]:
    """One SSE snapshot event for a connection that last sent the port board `sent_ports`.

    The port board is close to half of a snapshot but changes only when HOPA is fetched
    or a vessel match changes, so it is sent on connect and on change; clients keep their
    last copy. age_seconds is left out of the comparison because it changes every second
    and clients derive the age from fetched_at.
    """
    ports = svc.ports()
    key = json.dumps({k: v for k, v in ports.items() if k != "age_seconds"}, separators=(",", ":"))
    payload = {"status": svc.snapshot, "map": svc.geojson()}
    if key != sent_ports:
        payload["ports"] = ports
    data = json.dumps(payload, separators=(",", ":"))
    return f"id: {svc.revision}\nevent: snapshot\ndata: {data}\n\n", key


def create_app(data_dir: Path | None = None, background=True) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        service = Service(data_dir or Path(os.environ.get("DATA_DIR", "/data")))
        app.state.service = service
        if background:
            await service.start()
        else:
            await service.refresh()
        yield
        await service.stop()

    app = FastAPI(
        title="CanalWatch",
        version=__version__,
        description="Burlington Canal Lift Bridge estimates, AIS vessel map data, and Hamilton port events. Times are UTC unless labelled otherwise. No actual bridge-state sensor is connected.",
        lifespan=lifespan,
    )
    static_dir = Path(__file__).parent / "static"
    app.mount("/static", StaticFiles(directory=static_dir), name="dashboard-assets")
    origins = [x.strip() for x in os.environ.get("CORS_ORIGINS", "").split(",") if x.strip()]
    if origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=origins,
            allow_credentials=False,
            allow_methods=["GET"],
            allow_headers=["Authorization", "Last-Event-ID"],
        )

    async def read_access(request: Request):
        token = read_secret("READ_TOKEN")
        if os.environ.get("READ_TOKEN_FILE") and not token:
            raise HTTPException(503, "Read authentication unavailable; check token file")
        if token and not hmac.compare_digest(request.headers.get("Authorization", ""), "Bearer " + token):
            raise HTTPException(401, "Read token required", headers={"WWW-Authenticate": "Bearer"})

    async def admin_access(request: Request):
        token = read_secret("ADMIN_TOKEN")
        if not token:
            raise HTTPException(503, "Admin API disabled; configure ADMIN_TOKEN or ADMIN_TOKEN_FILE")
        if not hmac.compare_digest(request.headers.get("Authorization", ""), "Bearer " + token):
            raise HTTPException(401, "Admin token required", headers={"WWW-Authenticate": "Bearer"})

    def service(request: Request) -> Service:
        return request.app.state.service

    @app.get("/", response_class=FileResponse, include_in_schema=False)
    async def root():
        return FileResponse(static_dir / "index.html", headers={"Cache-Control": "no-cache"})

    @app.get("/health/live", tags=["Health"])
    async def live(svc: Service = Depends(service)):
        healthy = (now_utc() - svc.last_tick).total_seconds() < 90 and all(not t.done() for t in svc.tasks)
        return JSONResponse(
            {"status": "ok" if healthy else "failed", "version": __version__},
            status_code=200 if healthy else 503,
        )

    @app.get("/health/ready", tags=["Health"], dependencies=[Depends(read_access)])
    async def ready(svc: Service = Depends(service)):
        state = svc.snapshot["data_quality"]["state"]
        ready = state in ("receiving_ais", "off_season")
        return JSONResponse(
            {"status": "ready" if ready else "degraded", "reason": state}, status_code=200 if ready else 503
        )

    @app.get("/v1/status", tags=["Bridge"], dependencies=[Depends(read_access)])
    async def status(svc: Service = Depends(service)):
        return svc.snapshot

    @app.get("/v1/bridge", tags=["Bridge"], dependencies=[Depends(read_access)])
    async def bridge(
        arrival_offset_minutes: float = Query(0, ge=0, le=180),
        arrival_uncertainty_minutes: float | None = Query(None, ge=0, le=30),
        crossing_minutes: float | None = Query(None, ge=0.1, le=10),
        svc: Service = Depends(service),
    ):
        arrival = now_utc() + timedelta(minutes=arrival_offset_minutes)
        windows = [
            w
            for w in svc.snapshot["bridge"]["closure_windows"]
            if datetime.fromisoformat(w["opening_earliest"])
            <= arrival
            <= datetime.fromisoformat(w["road_reopens_latest"])
        ]
        quality = svc.snapshot["data_quality"]["state"]
        assessment = "possible_lift_overlap" if windows else "no_predicted_overlap"
        if quality != "receiving_ais":
            assessment = "off_season_collection_paused" if quality == "off_season" else "unknown"
        return {
            **svc.snapshot["bridge"],
            "generated_at": svc.snapshot["generated_at"],
            "arrival_at": iso(arrival),
            "arrival_assessment": assessment,
            "arrival_windows": windows,
            "data_quality": svc.snapshot["data_quality"],
            "no_overlap_means_bridge_down": False,
            "arrival_risk": arrival_risk(
                svc.snapshot["bridge"],
                arrival_offset_minutes,
                now_utc(),
                quality,
                arrival_uncertainty_minutes,
                crossing_minutes,
            ),
        }

    @app.get("/v1/vessels", tags=["Map"], dependencies=[Depends(read_access)])
    async def vessels(svc: Service = Depends(service)):
        return {"generated_at": svc.snapshot["generated_at"], "vessels": svc.public_vessels()}

    @app.get("/v1/vessels/{mmsi}/track", tags=["Map"], dependencies=[Depends(read_access)])
    async def track(
        mmsi: str,
        hours: float = Query(6, gt=0, le=168),
        limit: int = Query(2000, ge=2, le=5000),
        svc: Service = Depends(service),
    ):
        points = svc.store.track(validate_mmsi(mmsi), iso(now_utc() - timedelta(hours=hours)), limit)
        # Split at reception gaps; do not draw a straight trip across missing hours.
        segments, segment = [], []
        for point in points:
            if (
                segment
                and (
                    datetime.fromisoformat(point["at"]) - datetime.fromisoformat(segment[-1]["at"])
                ).total_seconds()
                > 600
            ):
                if len(segment) >= 2:
                    segments.append(segment)
                segment = []
            segment.append(point)
        if len(segment) >= 2:
            segments.append(segment)
        return {
            "type": "Feature",
            "geometry": {
                "type": "MultiLineString",
                "coordinates": [[[p["lon"], p["lat"]] for p in segment] for segment in segments],
            },
            "properties": {
                "mmsi": mmsi,
                "points": points,
                "truncated": len(points) == limit,
                "gap_split_seconds": 600,
            },
        }

    @app.get("/v1/map", tags=["Map"], dependencies=[Depends(read_access)])
    async def map_data(svc: Service = Depends(service)):
        return svc.geojson()

    @app.get("/v1/ports", tags=["Port"], dependencies=[Depends(read_access)])
    async def ports(svc: Service = Depends(service)):
        return svc.ports()

    @app.get("/v1/ports/events", tags=["Port"], dependencies=[Depends(read_access)])
    async def port_events(
        mmsi: str | None = None, limit: int = Query(100, ge=1, le=1000), svc: Service = Depends(service)
    ):
        return {"events": svc.store.events(limit, validate_mmsi(mmsi) if mmsi else None)}

    @app.get("/v1/ports/history", tags=["Port"], dependencies=[Depends(read_access)])
    async def port_history(limit: int = Query(100, ge=1, le=1000), svc: Service = Depends(service)):
        return {"records": svc.store.get_meta("hopa_history", [])[:limit]}

    @app.get("/v1/predictions/history", tags=["Bridge"], dependencies=[Depends(read_access)])
    async def prediction_history(limit: int = Query(100, ge=1, le=1000), svc: Service = Depends(service)):
        return {"predictions": svc.store.prediction_history(limit), "observed_lifts": False}

    @app.get("/v1/events", tags=["Live updates"], dependencies=[Depends(read_access)])
    async def events(request: Request, svc: Service = Depends(service)):
        async def generate():
            # Always send a full snapshot on (re)connect; event IDs aren't a durable replay cursor.
            sent_ports = None
            while not await request.is_disconnected():
                frame, sent_ports = snapshot_frame(svc, sent_ports)
                yield frame
                try:
                    async with svc.changed:
                        await asyncio.wait_for(svc.changed.wait(), timeout=20)
                except TimeoutError:
                    yield ": keepalive\n\n"

        return StreamingResponse(
            generate(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.get("/v1/settings", tags=["Configuration"], dependencies=[Depends(read_access)])
    async def settings(svc: Service = Depends(service)):
        return {
            "settings": svc.config.settings.model_dump(mode="json"),
            "error": svc.config.error,
            "api_key_configured": bool(read_secret("AISSTREAM_API_KEY")),
            "admin_enabled": bool(read_secret("ADMIN_TOKEN")),
        }

    @app.put("/v1/settings", tags=["Configuration"], dependencies=[Depends(admin_access)])
    async def update_settings(value: Settings, svc: Service = Depends(service)):
        svc.config.replace(value)
        await svc.refresh()
        return {"settings": value.model_dump(mode="json"), "season": svc.snapshot["season"]}

    @app.get("/v1/profiles", tags=["Configuration"], dependencies=[Depends(admin_access)])
    async def profiles(svc: Service = Depends(service)):
        return {
            "profiles": {
                r["mmsi"]: json.loads(r["data"]) for r in svc.store.db.execute("SELECT * FROM profiles")
            }
        }

    @app.put("/v1/profiles/{mmsi}", tags=["Configuration"], dependencies=[Depends(admin_access)])
    async def set_profile(mmsi: str, value: Profile, svc: Service = Depends(service)):
        svc.store.profile(validate_mmsi(mmsi), value.model_dump(mode="json"))
        await svc.refresh()
        return {"mmsi": mmsi, "profile": value}

    @app.delete("/v1/profiles/{mmsi}", tags=["Configuration"], dependencies=[Depends(admin_access)])
    async def delete_profile(mmsi: str, svc: Service = Depends(service)):
        svc.store.profile(validate_mmsi(mmsi), None)
        await svc.refresh()
        return {"mmsi": mmsi, "deleted": True}

    return app


app = create_app()
