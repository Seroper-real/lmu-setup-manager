"""Regression net for mapping changes: replays real installs against config/mapping.json.

tests/resources/installed_mapping_snapshot.json holds, for every TrackTitan track and car
name seen in a real install (names only), where it ended up: the LMU track folder and the
official car name. If a mapping edit would send any of them somewhere else, this fails and
names the offender - so a new matcher that is too greedy (a short alias matching
"International", say) is caught before it reaches users.

When a move is INTENDED, check it in the app and rebuild the snapshot with
tests/resources/regenerate_installed_snapshot.py."""
import json
from pathlib import Path

import pytest

SNAPSHOT: dict = json.loads(
    (Path(__file__).resolve().parents[1] / "resources" / "installed_mapping_snapshot.json").read_text(encoding="utf-8")
)


@pytest.fixture
def managers(mocker):
    """The shipped mapping.json only: no remote mirror, no per-user manual mappings."""
    mocker.patch("processing.track_manager.REMOTE_MAPPINGS_ENABLED", False)
    mocker.patch("processing.car_manager.REMOTE_MAPPINGS_ENABLED", False)
    from processing.car_manager import CarManager
    from processing.track_manager import TrackManager
    return TrackManager(), CarManager()


def test_snapshot_is_not_empty():
    assert len(SNAPSHOT["tracks"]) >= 20 and len(SNAPSHOT["cars"]) >= 30


@pytest.mark.parametrize("track_name, folder", sorted(SNAPSHOT["tracks"].items()))
def test_every_installed_track_still_lands_in_the_same_folder(managers, track_name, folder):
    track_manager, _ = managers
    assert track_manager.get_track_folder_name(track_name) == folder


@pytest.mark.parametrize(
    "entry", SNAPSHOT["cars"], ids=[f'{c["name"]} | {c["official"]}' for c in SNAPSHOT["cars"]]
)
def test_every_installed_car_still_resolves_to_the_same_official_name(managers, entry):
    _, car_manager = managers
    assert car_manager.get_car_name(entry["name"], entry["context"]) == entry["official"]


def test_every_track_and_car_in_the_snapshot_is_covered_by_a_known_catalog_entry(managers):
    """The folders/cars the snapshot expects must still exist in mapping.json at all
    (a renamed lmu_folder or car would otherwise only fail one parametrized case at a time)."""
    track_manager, car_manager = managers
    folders = {t["lmu_folder"] for t in track_manager._track_entries}
    cars = {c["name"] for c in car_manager._car_entries}
    assert set(SNAPSHOT["tracks"].values()) <= folders
    assert {c["official"] for c in SNAPSHOT["cars"]} <= cars
