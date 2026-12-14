"""The GUI's "move setup" action (SetupManager.move_setup) and how the pinned
identity it leaves behind steers later installs of the same TrackTitan id."""
import sqlite3
from pathlib import Path

import pytest
from unittest.mock import MagicMock

from domain.migrations.catalog import CATALOG
from domain.migrations.runner import run_migrations


@pytest.fixture
def lmu_base(tmp_path: Path) -> Path:
    d = tmp_path / "lmu"
    d.mkdir()
    return d


FOLDERS: dict[str, str] = {"Spa": "Spa", "Fuji": "Fuji", "Qatar": "Qatar"}


@pytest.fixture
def track_manager() -> MagicMock:
    m = MagicMock()
    m.get_track_folder_name.return_value = "Qatar"  # what TrackTitan's (wrong) track resolves to
    m.get_official_track_name.return_value = "Qatar"
    m.get_folder_for_official_name.side_effect = lambda name: FOLDERS[name]
    return m


@pytest.fixture
def car_manager() -> MagicMock:
    m = MagicMock()
    m.get_car_name.return_value = "Porsche 963"
    return m


@pytest.fixture
def sm(in_memory_db, track_manager, car_manager, lmu_base, mocker):
    mocker.patch("processing.setup_manager.CLEAN_DOWNLOAD", False)
    mocker.patch("processing.setup_manager.OVERWRITE", True)
    mocker.patch("processing.setup_manager.DELETE_PREVIOUS_VERSION", False)
    mocker.patch("processing.setup_manager.SETUP_FILE_EXTENSIONS", {".svm"})
    from processing.setup_manager import SetupManager
    return SetupManager(
        database=in_memory_db, track_manager=track_manager, car_manager=car_manager,
        lmu_setups_base_path=lmu_base, overwrite=True, already_installed=set(),
    )


@pytest.fixture
def installed(sm, sample_setup, lmu_base, tmp_path, mocker):
    """A HYMO setup installed under Qatar with two files."""
    dl = tmp_path / "downloads"
    dl.mkdir()
    mocker.patch("processing.setup_manager.DOWNLOAD_PATH", dl)

    def fake_extract(archive, outdir, verbosity):
        Path(outdir).mkdir(parents=True, exist_ok=True)
        for name in ("HYMO 1.5 9X8 FUJI CQ.svm", "HYMO 1.5 9X8 FUJI CR.svm"):
            (Path(outdir) / name).write_bytes(b"x")

    mocker.patch("core.archive.patoolib.extract_archive", side_effect=fake_extract)
    zip_path = dl / "fake.zip"
    zip_path.write_bytes(b"zip")
    assert sm.install_setup(zip_path, sample_setup) is True
    assert (lmu_base / "Qatar" / "HYMO 1.5 9X8 FUJI CQ.svm").exists()
    return sample_setup


def _extracting(mocker, name: str, content: bytes) -> None:
    def fake_extract(archive, outdir, verbosity):
        Path(outdir).mkdir(parents=True, exist_ok=True)
        (Path(outdir) / name).write_bytes(content)

    mocker.patch("core.archive.patoolib.extract_archive", side_effect=fake_extract)


def test_move_relocates_files_and_rewrites_the_row(sm, installed, lmu_base):
    result = sm.move_setup(installed.id, "Fuji", "Porsche 963")

    assert result == {"ok": True, "moved": 2}
    assert (lmu_base / "Fuji" / "HYMO 1.5 9X8 FUJI CQ.svm").exists()
    assert not (lmu_base / "Qatar").exists()  # emptied folder is removed, like delete_setup
    row = sm.database.fetch_installed_setup(installed.id)
    assert (row.track, row.installation_folder, row.matched_track_id, row.track_found) == ("Fuji", "Fuji", "Fuji", True)
    assert Path(row.installation_base_path) == lmu_base


def test_move_pins_only_the_part_that_changed(sm, installed):
    sm.move_setup(installed.id, "Fuji", "Porsche 963")  # car unchanged
    assert sm.database.fetch_pins(installed.id) == ("Fuji", None)

    sm.move_setup(installed.id, "Fuji", "Porsche 992")  # now only the car changes
    assert sm.database.fetch_pins(installed.id) == ("Fuji", "Porsche 992")
    assert sm.database.fetch_installed_setup(installed.id).car == "Porsche 992"


def test_move_aborts_untouched_when_a_target_file_already_exists(sm, installed, lmu_base):
    (lmu_base / "Fuji").mkdir()
    (lmu_base / "Fuji" / "HYMO 1.5 9X8 FUJI CR.svm").write_bytes(b"other")

    result = sm.move_setup(installed.id, "Fuji", "Porsche 963")

    assert result == {"ok": False, "error": "conflict", "files": ["HYMO 1.5 9X8 FUJI CR.svm"]}
    assert (lmu_base / "Qatar" / "HYMO 1.5 9X8 FUJI CQ.svm").exists()
    assert (lmu_base / "Fuji" / "HYMO 1.5 9X8 FUJI CR.svm").read_bytes() == b"other"
    assert sm.database.fetch_installed_setup(installed.id).track == "Qatar"
    assert sm.database.fetch_pins(installed.id) == (None, None)


def test_move_restores_files_when_a_move_fails_midway(sm, installed, lmu_base, mocker):
    import shutil
    real_move = shutil.move
    calls: list[int] = []

    def flaky(src, dst):
        calls.append(1)
        if len(calls) == 2:
            raise OSError("disk full")
        return real_move(src, dst)

    mocker.patch("processing.setup_manager.shutil.move", side_effect=flaky)

    result = sm.move_setup(installed.id, "Fuji", "Porsche 963")

    assert result["ok"] is False and result["error"] == "io"
    assert sorted(p.name for p in (lmu_base / "Qatar").iterdir()) == ["HYMO 1.5 9X8 FUJI CQ.svm", "HYMO 1.5 9X8 FUJI CR.svm"]
    assert sm.database.fetch_installed_setup(installed.id).installation_folder == "Qatar"


def test_move_rejects_unknown_id_and_non_hymo(sm, installed):
    assert sm.move_setup("nope", "Fuji", "Porsche 963") == {"ok": False, "error": "not_found"}
    row = sm.database.fetch_installed_setup(installed.id)
    row.setup_type = "GO"
    sm.database.update_installed_setup(row)
    assert sm.move_setup(installed.id, "Fuji", "Porsche 963") == {"ok": False, "error": "unsupported_type"}


def test_update_of_a_moved_setup_reinstalls_into_the_pinned_folder(sm, installed, lmu_base, tmp_path, mocker):
    """The whole point: TrackTitan still says Qatar, but the next version of the same
    id must land in Fuji and leave no copy behind in Qatar."""
    sm.move_setup(installed.id, "Fuji", "Porsche 992")
    mocker.patch("processing.setup_manager.DELETE_PREVIOUS_VERSION", True)

    def fake_extract(archive, outdir, verbosity):
        Path(outdir).mkdir(parents=True, exist_ok=True)
        (Path(outdir) / "HYMO 1.6 9X8 FUJI CQ.svm").write_bytes(b"v2")

    mocker.patch("core.archive.patoolib.extract_archive", side_effect=fake_extract)
    installed.data["lastUpdatedAt"] += 1
    zip_path = tmp_path / "downloads" / "v2.zip"
    zip_path.write_bytes(b"zip")

    assert sm.install_setup(zip_path, installed) is True

    assert (lmu_base / "Fuji" / "HYMO 1.6 9X8 FUJI CQ.svm").exists()
    assert not (lmu_base / "Fuji" / "HYMO 1.5 9X8 FUJI CQ.svm").exists()  # old version cleaned up
    assert not (lmu_base / "Qatar").exists()
    row = sm.database.fetch_installed_setup(installed.id)
    assert (row.track, row.car, row.installation_folder) == ("Fuji", "Porsche 992", "Fuji")
    assert sm.database.fetch_pins(installed.id) == ("Fuji", "Porsche 992")  # upsert kept the pins


def test_migration_adds_pin_columns_to_a_pre_existing_database():
    conn = sqlite3.connect(":memory:")
    baseline = [m for m in CATALOG if m.version == "2.0.0"]
    run_migrations(conn, migrations=baseline, target_version="2.0.0")
    assert "pinned_track" not in {r[1] for r in conn.execute("PRAGMA table_info(installed_setups)")}

    run_migrations(conn, migrations=CATALOG, target_version="2.1.0")
    run_migrations(conn, migrations=CATALOG, target_version="2.1.0")  # idempotent

    assert {"pinned_track", "pinned_car"} <= {r[1] for r in conn.execute("PRAGMA table_info(installed_setups)")}


def test_moving_back_to_the_original_identity_leaves_no_rule(sm, installed, lmu_base):
    sm.move_setup(installed.id, "Fuji", "Porsche 992")
    assert sm.database.fetch_pins(installed.id) == ("Fuji", "Porsche 992")

    # original identity per the mocks: track "Qatar", car "Porsche 963"
    result = sm.move_setup(installed.id, "Qatar", "Porsche 963")

    assert result["ok"] is True
    assert sm.database.fetch_pins(installed.id) == (None, None)
    assert (lmu_base / "Qatar" / "HYMO 1.5 9X8 FUJI CQ.svm").exists()


def test_clear_assignment_deletes_the_rule_and_moves_the_setup_back(sm, installed, lmu_base):
    sm.move_setup(installed.id, "Fuji", "Porsche 992")

    result = sm.clear_assignment(installed.id)

    assert result == {"ok": True, "moved": 2}
    assert sm.database.fetch_pins(installed.id) == (None, None)
    row = sm.database.fetch_installed_setup(installed.id)
    assert (row.track, row.car, row.installation_folder) == ("Qatar", "Porsche 963", "Qatar")
    assert (lmu_base / "Qatar" / "HYMO 1.5 9X8 FUJI CR.svm").exists()
    assert not (lmu_base / "Fuji").exists()


def test_clear_assignment_keeps_the_car_when_only_the_track_was_re_assigned(sm, installed):
    sm.move_setup(installed.id, "Fuji", "Porsche 963")  # car untouched
    sm.clear_assignment(installed.id)
    assert sm.database.fetch_installed_setup(installed.id).car == "Porsche 963"


def test_clear_assignment_refuses_when_the_original_no_longer_resolves(sm, installed, lmu_base, track_manager):
    sm.move_setup(installed.id, "Fuji", "Porsche 963")
    track_manager.get_official_track_name.return_value = None
    track_manager.get_track_folder_name.return_value = None

    assert sm.clear_assignment(installed.id) == {"ok": False, "error": "unresolvable"}
    assert sm.database.fetch_pins(installed.id) == ("Fuji", None)
    assert (lmu_base / "Fuji" / "HYMO 1.5 9X8 FUJI CQ.svm").exists()


def test_clear_assignment_without_a_rule_is_a_noop(sm, installed):
    assert sm.clear_assignment(installed.id) == {"ok": True, "moved": 0}


def test_publisher_reassignment_from_package_metadata_steers_the_install(sm, sample_setup, lmu_base, tmp_path, mocker):
    """Slave side: the package says Fuji, the API says Qatar -> installed under Fuji,
    and nothing is stored as a local rule (it follows the publisher)."""
    dl = tmp_path / "downloads"
    dl.mkdir()
    mocker.patch("processing.setup_manager.DOWNLOAD_PATH", dl)
    _extracting(mocker, "HYMO 1.5 X.svm", b"x")
    sample_setup.data["hymoOverride"] = {"track": "Fuji", "car": "Porsche 992"}
    zip_path = dl / "p.zip"
    zip_path.write_bytes(b"zip")

    assert sm.install_setup(zip_path, sample_setup) is True

    row = sm.database.fetch_installed_setup(sample_setup.id)
    assert (row.track, row.car, row.installation_folder) == ("Fuji", "Porsche 992", "Fuji")
    assert sm.database.fetch_pins(sample_setup.id) == (None, None)


def test_local_rule_beats_the_publishers_reassignment(sm, installed, lmu_base, tmp_path, mocker):
    sm.move_setup(installed.id, "Spa", "Porsche 963")  # local: Spa
    installed.data["hymoOverride"] = {"track": "Fuji"}  # publisher: Fuji
    _extracting(mocker, "HYMO 1.6 X.svm", b"x")
    zip_path = tmp_path / "downloads" / "p2.zip"
    zip_path.write_bytes(b"zip")

    sm.install_setup(zip_path, installed)

    assert sm.database.fetch_installed_setup(installed.id).installation_folder == "Spa"


def test_update_leaves_nothing_behind_in_the_old_folder_when_the_assignment_changed(sm, installed, lmu_base, tmp_path, mocker):
    """Publisher un-pins (or the user re-assigns) between two versions: the previous
    version's files must not linger in the folder the setup used to live in."""
    mocker.patch("processing.setup_manager.DELETE_PREVIOUS_VERSION", True)
    _extracting(mocker, "HYMO 1.6 9X8 FUJI CQ.svm", b"v2")
    installed.data["hymoOverride"] = {"track": "Fuji"}
    zip_path = tmp_path / "downloads" / "p3.zip"
    zip_path.write_bytes(b"zip")

    sm.install_setup(zip_path, installed)

    assert not (lmu_base / "Qatar").exists()
    assert (lmu_base / "Fuji" / "HYMO 1.6 9X8 FUJI CQ.svm").exists()
