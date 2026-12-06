from datetime import timedelta

from canalwatch.ais import decode
from canalwatch.config import iso
from canalwatch.storage import Store
from conftest import NOW, message


def ingest(db, settings, along, at=NOW, **kw):
    return db.ingest(decode(message(at=at, along=along, **kw), at), settings)


def test_crossing_dedup_persistence_and_initial_sighting(tmp_path, settings):
    path = tmp_path / "data.sqlite"
    db = Store(path)
    ingest(db, settings, 500)
    assert db.events() == []
    db.close()
    db = Store(path)
    ingest(db, settings, -500, NOW + timedelta(minutes=3))
    assert len(db.events()) == 1
    assert db.events()[0]["kind"] == "arrival"
    assert db.events()[0]["berth_arrival"] is False
    assert not ingest(db, settings, -500, NOW + timedelta(minutes=3))
    ingest(db, settings, -700, NOW + timedelta(minutes=4))
    assert len(db.events()) == 1
    ingest(db, settings, 500, NOW + timedelta(minutes=7))
    assert db.events()[0]["kind"] == "departure"
    db.close()


def test_long_gap_not_invented_arrival(tmp_path, settings):
    db = Store(tmp_path / "data.sqlite")
    ingest(db, settings, 500)
    ingest(db, settings, -500, NOW + timedelta(hours=1))
    assert db.events() == []
    db.close()


def test_teleport_and_out_of_order_rejected(tmp_path, settings):
    db = Store(tmp_path / "data.sqlite")
    assert ingest(db, settings, 500)
    assert not ingest(db, settings, 15000, NOW + timedelta(seconds=1))
    assert not ingest(db, settings, 600, NOW - timedelta(seconds=1))
    assert len(db.track("316001234", iso(NOW - timedelta(hours=1)))) == 1
    db.close()


def test_subsecond_times_sort_correctly(tmp_path, settings):
    db = Store(tmp_path / "data.sqlite")
    assert ingest(db, settings, 500)
    assert ingest(db, settings, 499, NOW + timedelta(milliseconds=100))
    assert db.vessels(NOW + timedelta(seconds=1))[0]["position"]["at"] == iso(
        NOW + timedelta(milliseconds=100)
    )
    db.close()


def test_retention_keeps_static_data_and_profiles(tmp_path, settings):
    db = Store(tmp_path / "data.sqlite")
    ingest(db, settings, 500)
    db.profile("316001234", {"source": "test"})
    db.prune(NOW + timedelta(days=9), settings)
    assert db.track("316001234", iso(NOW)) == []
    assert db.db.execute("SELECT count(*) FROM profiles").fetchone()[0] == 1
    db.close()
