from __future__ import annotations

import json
import os
from datetime import date, datetime, time, timezone
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, model_validator

UTC = timezone.utc
TORONTO = ZoneInfo("America/Toronto")
BRIDGE_SOURCE = "https://www.canada.ca/en/public-services-procurement/services/infrastructure-buildings/bridges-docks-dams/burlington-bridge.html"
HOPA_SOURCE = "https://www.hopaports.ca/locations/port-of-hamilton/vessel-tracking/"


def iso(value: datetime | None) -> str | None:
    return value.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z") if value else None


def now_utc() -> datetime:
    return datetime.now(UTC)


class SeasonInterval(BaseModel):
    model_config = ConfigDict(extra="forbid")
    start: date
    end: date  # inclusive local calendar date
    source: str = Field(min_length=3, max_length=1000)

    @model_validator(mode="after")
    def ordered(self):
        if self.end < self.start:
            raise ValueError("Season end must be on or after its start")
        return self


class SpeedBand(BaseModel):
    model_config = ConfigDict(extra="forbid")
    remaining_m: float = Field(ge=0, le=50000)
    large_kn: float = Field(ge=0.8, le=25)
    other_kn: float = Field(ge=0.8, le=25)


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    season_mode: Literal["auto", "active", "inactive"] = "auto"
    # A conservative collection guard, not an assertion about official lift dates.
    fallback_start: str = "03-15"
    fallback_end: str = "01-15"
    season_intervals: list[SeasonInterval] = Field(default_factory=list)
    schedule_reviewed_on: date | None = None
    bridge_lat: float = Field(default=43.299105, ge=-90, le=90)
    bridge_lon: float = Field(default=-79.795317, ge=-180, le=180)
    canal_bearing_deg: float = Field(default=58, ge=0, lt=360)
    lowered_clearance_m: float = Field(default=5, ge=0, le=10)
    clearance_safety_margin_m: float = Field(default=0.75, ge=0, le=5)
    conservative_clearance_m: float = Field(default=3, gt=0, le=10)
    horizon_minutes: int = Field(default=180, ge=5, le=180)
    position_fresh_seconds: int = Field(default=180, ge=30, le=600)
    track_retention_days: int = Field(default=7, ge=1, le=90)
    event_retention_days: int = Field(default=365, ge=7, le=3650)
    commercial_lead_minutes: float = Field(default=8, ge=1, le=20)
    commercial_duration_minutes: float = Field(default=40, ge=15, le=90)
    recreational_duration_minutes: float = Field(default=10, ge=5, le=30)
    commercial_closure_lead_min: float = Field(default=4, ge=0, le=30)
    commercial_closure_lead_max: float = Field(default=12, ge=0, le=45)
    recreational_closure_lead_min: float = Field(default=0, ge=0, le=10)
    recreational_closure_lead_max: float = Field(default=2, ge=0, le=10)
    commercial_duration_min: float = Field(default=30, ge=5, le=180)
    commercial_duration_max: float = Field(default=60, ge=5, le=240)
    recreational_duration_min: float = Field(default=5, ge=2, le=30)
    recreational_duration_max: float = Field(default=10, ge=2, le=60)
    # Post-passage engineering allowances, separate from total closure duration.
    bridge_release_min: float = Field(default=2, ge=0.5, le=15)
    bridge_release_max: float = Field(default=5, ge=0.5, le=30)
    vessel_clearance_margin_m: float = Field(default=50, ge=0, le=300)
    event_merge_gap_minutes: float = Field(default=3, ge=0, le=15)
    queue_delay_max_minutes: float = Field(default=15, ge=0, le=60)
    route_segment_m: int = Field(default=200, ge=100, le=250)
    speed_profile: list[SpeedBand] = Field(
        default_factory=lambda: [
            SpeedBand(remaining_m=0, large_kn=3, other_kn=3),
            SpeedBand(remaining_m=1200, large_kn=5, other_kn=5),
            SpeedBand(remaining_m=2500, large_kn=7, other_kn=5),
            SpeedBand(remaining_m=3000, large_kn=7, other_kn=7),
            SpeedBand(remaining_m=5000, large_kn=10, other_kn=7),
            SpeedBand(remaining_m=10000, large_kn=12, other_kn=7),
        ]
    )
    route_min_passages: int = Field(default=5, ge=3, le=100)
    speed_min_samples: int = Field(default=8, ge=3, le=100)
    history_retention_days: int = Field(default=180, ge=7, le=1825)
    archive_enabled: bool = True
    archive_retention_days: int = Field(default=0, ge=0, le=3650)
    prediction_revision_seconds: int = Field(default=60, ge=10, le=600)
    hopa_intent_horizon_hours: int = Field(default=48, ge=3, le=168)
    arrival_uncertainty_minutes: float = Field(default=2, ge=0, le=30)
    road_crossing_minutes: float = Field(default=1, ge=0.1, le=10)
    road_queue_clearance_minutes: float = Field(default=4, ge=0, le=30)
    no_candidate_reliable_horizon_minutes: int = Field(default=45, ge=5, le=180)
    hopa_enabled: bool = True
    hopa_poll_minutes: int = Field(default=15, ge=10, le=1440)
    # The near-lake area plus all of Hamilton Harbour, in AISStream lat/lon order.
    bounding_box: list[list[float]] = Field(default_factory=lambda: [[43.13, -80.02], [43.49, -79.50]])

    @model_validator(mode="before")
    @classmethod
    def migrate_legacy_timing(cls, data):
        if not isinstance(data, dict):
            return data
        data = dict(data)
        # Preserve customized 1.0–1.2 values as distribution centres. Old defaults
        # adopt the requested new ranges; explicit new range fields always win.
        for old, default, prefix, low_scale, high_scale in (
            ("commercial_lead_minutes", 8, "commercial_closure_lead", 0.5, 1.5),
            ("commercial_duration_minutes", 40, "commercial_duration", 0.75, 1.5),
            ("recreational_duration_minutes", 10, "recreational_duration", 0.5, 1),
        ):
            if (
                old in data
                and data[old] != default
                and prefix + "_min" not in data
                and prefix + "_max" not in data
            ):
                data[prefix + "_min"] = float(data[old]) * low_scale
                data[prefix + "_max"] = float(data[old]) * high_scale
        return data

    @model_validator(mode="after")
    def validate_geometry_and_dates(self):
        thresholds = [x.remaining_m for x in self.speed_profile]
        if not thresholds or thresholds[0] != 0 or thresholds != sorted(set(thresholds)):
            raise ValueError("Speed profile must start at zero and have increasing distance bands")
        for prefix in (
            "bridge_release",
            "commercial_closure_lead",
            "recreational_closure_lead",
            "commercial_duration",
            "recreational_duration",
        ):
            if getattr(self, prefix + "_min") > getattr(self, prefix + "_max"):
                raise ValueError(prefix + " minimum exceeds maximum")
        for text in (self.fallback_start, self.fallback_end):
            datetime.strptime("2001-" + text, "%Y-%m-%d")
        if self.fallback_start <= self.fallback_end:
            raise ValueError("Fallback season must cross New Year (e.g. March to January)")
        if self.clearance_safety_margin_m >= self.lowered_clearance_m:
            raise ValueError("Clearance margin must be smaller than lowered clearance")
        b = self.bounding_box
        if len(b) != 2 or any(len(p) != 2 for p in b):
            raise ValueError("Bounding box must contain two [latitude, longitude] corners")
        if not (-90 <= b[0][0] < b[1][0] <= 90 and -180 <= b[0][1] < b[1][1] <= 180):
            raise ValueError("Bounding box corners must be southwest, northeast")
        return self


class Profile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    air_draft_m: float | None = Field(default=None, ge=0.1, le=100)
    requires_lift: bool | None = None
    source: str = Field(min_length=3, max_length=1000)
    verified_on: date
    valid_until: date
    notes: str = Field(default="", max_length=2000)

    @model_validator(mode="after")
    def validate_profile(self):
        if self.valid_until < self.verified_on:
            raise ValueError("Profile expiry precedes verification")
        if self.air_draft_m is None and self.requires_lift is None:
            raise ValueError("Provide a verified air draft or lift requirement")
        if self.requires_lift is False and self.air_draft_m is not None and self.air_draft_m >= 5:
            raise ValueError("No-lift override conflicts with a height at or above nominal clearance")
        return self


def season_state(settings: Settings, now: datetime) -> dict:
    local = now.astimezone(TORONTO)
    day = local.date()
    intervals = sorted(settings.season_intervals, key=lambda x: x.start)
    # Explicit intervals apply to their navigation year (March through next February).
    nav_year = day.year if day.month >= 3 else day.year - 1
    explicit = [x for x in intervals if x.start.year == nav_year]
    review = settings.schedule_reviewed_on
    basis = "configured_navigation_season" if explicit else "conservative_collection_guard"
    active = any(x.start <= day <= x.end for x in explicit)
    end = max((x.end for x in explicit), default=None)
    if not explicit:
        start = date.fromisoformat(f"{nav_year}-{settings.fallback_start}")
        end = date.fromisoformat(f"{nav_year + 1}-{settings.fallback_end}")
        active = start <= day <= end
    upcoming = [x.start for x in intervals if x.start > day]
    fallback_next = date.fromisoformat(f"{day.year}-{settings.fallback_start}")
    if fallback_next <= day:
        fallback_next = fallback_next.replace(year=day.year + 1)
    # A configured next season takes precedence over that year's fallback.
    next_day = min(upcoming) if upcoming else fallback_next
    if settings.season_mode != "auto":
        active = settings.season_mode == "active"
        basis = "manual_override"
    return {
        "active": active,
        "mode": settings.season_mode,
        "basis": basis,
        "timezone": "America/Toronto",
        "active_through": str(end) if active and settings.season_mode == "auto" else None,
        "next_resume_at": iso(datetime.combine(next_day, time.min, TORONTO))
        if not active and settings.season_mode == "auto"
        else None,
        "schedule_reviewed_on": str(review) if review else None,
        "needs_schedule_review": review is None or (day - review).days > 300,
        "collection_only": True,
        "note": "AIS and HOPA collection sleep off-season; the API and wake-up scheduler remain running. This is not a confirmed bridge closure calendar.",
    }


def atomic_json(path: Path, value: dict):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n")
    temporary.replace(path)


class ConfigStore:
    def __init__(self, data_dir: Path):
        self.path = data_dir / "settings.json"
        self.settings = Settings()
        self.error: str | None = None
        self._mtime = None
        if not self.path.exists():
            atomic_json(self.path, self.settings.model_dump(mode="json"))
        self.reload()

    def reload(self):
        try:
            mtime = self.path.stat().st_mtime_ns
            if mtime == self._mtime:
                return
            parsed = Settings.model_validate_json(self.path.read_text())
            self.settings = parsed
            self._mtime = mtime
            self.error = None
        except (OSError, ValueError):
            self.error = "Invalid or unreadable settings.json; last valid settings remain active"

    def replace(self, value: Settings):
        atomic_json(self.path, value.model_dump(mode="json"))
        self.reload()


def read_secret(name: str) -> str:
    filename = os.environ.get(name + "_FILE")
    if filename:
        try:
            return Path(filename).read_text().strip()
        except OSError:
            return ""
    return os.environ.get(name, "").strip()
