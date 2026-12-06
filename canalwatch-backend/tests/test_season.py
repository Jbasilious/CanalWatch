from datetime import datetime

import pytest

from canalwatch.config import ConfigStore, Settings, TORONTO, season_state


@pytest.mark.parametrize(
    "day,active",
    [
        ("2026-01-01", True),
        ("2026-01-15", True),
        ("2026-01-16", False),
        ("2026-03-14", False),
        ("2026-03-15", True),
        ("2026-12-31", True),
    ],
)
def test_cross_year_guard(day, active):
    state = season_state(Settings(), datetime.fromisoformat(day).replace(tzinfo=TORONTO))
    assert state["active"] is active
    assert state["basis"] == "conservative_collection_guard"


def test_explicit_annual_season_and_future_fallback():
    s = Settings(
        season_intervals=[
            {"start": "2026-03-22", "end": "2027-01-10", "source": "Operator calendar supplied by user"}
        ]
    )
    assert not season_state(s, datetime(2026, 3, 21, tzinfo=TORONTO))["active"]
    assert season_state(s, datetime(2026, 3, 22, tzinfo=TORONTO))["active"]
    assert not season_state(s, datetime(2027, 1, 11, tzinfo=TORONTO))["active"]
    assert season_state(s, datetime(2027, 4, 1, tzinfo=TORONTO))["active"]


def test_wake_time_obeys_toronto_dst():
    state = season_state(Settings(), datetime(2026, 2, 1, tzinfo=TORONTO))
    assert state["next_resume_at"].startswith("2026-03-15T04:00")


def test_force_active_or_inactive():
    now = datetime(2026, 2, 1, tzinfo=TORONTO)
    assert season_state(Settings(season_mode="active"), now)["active"]
    assert season_state(Settings(season_mode="inactive"), now)["next_resume_at"] is None


def test_invalid_edit_keeps_last_valid_config(tmp_path):
    store = ConfigStore(tmp_path)
    store.replace(Settings(season_mode="inactive"))
    store.path.write_text('{"season_mode": "invalid"}')
    store.reload()
    assert store.settings.season_mode == "inactive"
    assert store.error is not None
