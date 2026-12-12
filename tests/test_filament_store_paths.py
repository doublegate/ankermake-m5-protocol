"""Filament store edge paths on a real SQLite file (T-06.4-01)."""

import sqlite3

import pytest

from web.service.filament import FilamentStore


@pytest.fixture
def store(tmp_path):
    return FilamentStore(str(tmp_path / "filaments.db"))


def test_missing_profiles_are_reported_not_raised(store):
    assert store.get(99999) is None
    assert store.update(99999, {"name": "x"}) is None
    assert store.delete(99999) is False
    assert store.duplicate(99999) is None


def test_an_update_without_known_fields_returns_the_profile_unchanged(store):
    profile = store.create({"name": "PLA Basic", "material": "PLA"})

    assert store.update(profile["id"], {"unknown": 1}) == profile


@pytest.mark.parametrize("version", [(3, 34, 1), sqlite3.sqlite_version_info])
def test_create_update_and_duplicate_work_with_and_without_returning(store, monkeypatch, version):
    # SQLite before 3.35 has no RETURNING; the store then reads the row back itself.
    monkeypatch.setattr(sqlite3, "sqlite_version_info", version)

    created = store.create({"name": "PETG", "material": "PETG", "nozzle_temp_first_layer": "240"})
    updated = store.update(created["id"], {"name": "PETG HF", "bed_temp_first_layer": 80})
    copy = store.duplicate(created["id"])

    assert created["nozzle_temp_first_layer"] == 240
    assert (updated["name"], updated["bed_temp_first_layer"]) == ("PETG HF", 80)
    assert copy["name"] == "PETG HF (copy)"
    assert copy["id"] != created["id"]
    assert store.get(created["id"]) == updated
