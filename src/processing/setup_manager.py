import logging
from pathlib import Path
from typing import Optional
import shutil
from core.archive import find_files_recursive, unzip_recursive
from core.config import CLEAN_DOWNLOAD, DOWNLOAD_PATH, OVERWRITE, SETUP_FILE_EXTENSIONS, LMU_SETUPS_BASE_PATH, DELETE_PREVIOUS_VERSION
from domain.setup import Setup
from domain.go_setup import compare_versions, filter_latest_go_version, version_key
from processing.car_manager import CarManager
from processing.track_manager import TrackManager
from core.utils import get_path
from domain.setup_db import InstalledSetup, SetupDb

log = logging.getLogger("TrackTitanDownloader")

class SetupManager:
    def __init__(
        self,
        database: SetupDb,
        track_manager: TrackManager,
        car_manager: CarManager,
        lmu_setups_base_path: Optional[Path] = None,
        already_installed : Optional[set[str]] = None,
        overwrite: Optional[bool] = None
    ):
        # Config-backed defaults are resolved here rather than as default arguments,
        # which would freeze them at import time and ignore any later override.
        self.database = database
        self.track_manager = track_manager
        self.car_manager = car_manager
        self.lmu_setups_base_path = get_path(lmu_setups_base_path if lmu_setups_base_path is not None else LMU_SETUPS_BASE_PATH)
        self.overwrite = overwrite if overwrite is not None else OVERWRITE
        self.already_installed = already_installed if already_installed is not None else set()
        # Auto-create the configured LMU folder up front (mirrors what
        # core/config.py already does for MOCK_LMU's sandbox path): a fresh LMU
        # install, or a user-edited path that doesn't exist yet, must not fail
        # install_setup() with a path error later on.
        self.lmu_setups_base_path.mkdir(parents=True, exist_ok=True)


    def install_setup(
        self,
        downloaded_path: str | Path,
        setup: Setup,
        extensions: Optional[set[str]] = None,
        setup_type: str = "HYMO",
        sha256: Optional[str] = None,
    ) -> bool:
        """Returns False when nothing was installed: either the setup's car or
        track doesn't resolve against mapping.json + the manual_mapping fallback
        (an unmatched setup is ignored outright, not installed under a
        placeholder "-HYMO"/"-GO" name), or the archive held no file with a
        recognized extension. Returns True only when at least one setup file
        actually landed in the LMU folder. The car/track check here is the
        authoritative, last-resort one: callers upstream (run_full,
        MasterManager, SlaveManager) also pre-check for efficiency (so an
        unmatched setup is never even downloaded when its identity is known
        ahead of time), but this is what guarantees the invariant regardless.
        run_full/SlaveManager ignore the return value; install_manual_setup_locally
        relies on it to surface a failed manual upload instead of reporting success."""
        # A setup the user re-assigned through the GUI ("move setup") keeps that
        # identity on every later update: the pins live on the DB row, so the
        # re-download below lands next to the files it replaces instead of
        # re-creating them under whatever TrackTitan still calls the track.
        # A pin recorded by the publisher (package metadata, see
        # Setup.share_override) applies when this machine has none of its own:
        # the user's local choice always wins.
        local_track, local_car = self.database.fetch_pins(setup.id)
        shared_track, shared_car = setup.share_override
        pinned_track: Optional[str] = local_track or shared_track
        pinned_car: Optional[str] = local_car or shared_car
        setup_installation_dir: Optional[Path] = (
            self.lmu_setups_base_path / self.track_manager.get_folder_for_official_name(pinned_track)
            if pinned_track else self._calculate_setup_installation_dir(setup.track)
        )
        car_name: Optional[str] = pinned_car or self.car_manager.get_car_name(setup.car, f"{setup.track} {setup.title}")
        if setup_installation_dir is None or car_name is None:
            log.warning(f"Setup not matched, skipping: {setup.track} - {setup.car}")
            if CLEAN_DOWNLOAD:
                Path(downloaded_path).unlink(missing_ok=True)
            return False

        track_folder_name = setup_installation_dir.name
        setup.safe_track = pinned_track or self.track_manager.get_official_track_name(setup.track) or track_folder_name
        setup.safe_car = car_name

        extraction_path = Path(DOWNLOAD_PATH / setup.id)
        if extraction_path.exists(): shutil.rmtree(extraction_path) #To clean previous interrupted elaborations and prevent duplicate file name in extraction
        self._unzip_recursive(downloaded_path, extraction_path)
        extracted_files: list[Path] = self._copy_file_to_lmu(
            extraction_path, setup_installation_dir, extensions, latest_only=True,
        )
        installed: bool = len(extracted_files) > 0
        if not installed: log.warning(f"Setup not installed! Not deleting download for manual installation: {setup.id} - {setup.track} - {setup.car}")
        else:
            if DELETE_PREVIOUS_VERSION:
                self._cleanup_old_folder(setup.id, setup_installation_dir)
                self._cleanup_old(self.database.fetch_setup_files(setup.id),setup_installation_dir, extracted_files)
                extracted_files = self._retire_superseded_versions(setup, setup_type, setup_installation_dir, extracted_files)
            self.database.add_installed_setup(
                setup, extracted_files, True, setup_installation_dir, track_folder_name,
                setup_type=setup_type, sha256=sha256,
            )
        self._cleanup_temp(downloaded_path,extraction_path,installed)
        return installed

    def _unzip_recursive(self, zip_path: str | Path, dest_dir: str | Path) -> None:
        unzip_recursive(zip_path, dest_dir)

    def _find_files_recursive(self, base_dir: str | Path, extensions: set[str]) -> list[Path]:
        return find_files_recursive(base_dir, extensions)

    def _calculate_setup_installation_dir(self, track: str) -> Optional[Path]:
        track_folder_name = self.track_manager.get_track_folder_name(track)
        return (self.lmu_setups_base_path / track_folder_name) if track_folder_name else None


    def _copy_file_to_lmu(self, extraction_path: str | Path, setup_installation_dir: Path, extensions: Optional[set[str]] = None, latest_only: bool = False) -> list[Path]:
        extraction_path = get_path(extraction_path)
        exts = extensions if extensions is not None else SETUP_FILE_EXTENSIONS
        files : list[Path] = self._find_files_recursive(extraction_path, exts)
        if latest_only:
            # GO/HYMO archives may bundle several versions; install (and record in
            # the DB) only the highest one. The uploaded Dropbox zip stays untouched.
            files = filter_latest_go_version(files)

        setup_installation_dir.mkdir(parents=True, exist_ok=True) 

        for file in files:
            file_path = get_path(file)

            dest_file_path = setup_installation_dir / file_path.name
            if dest_file_path.exists() and not self.overwrite:
                log.warning(f"Setup already exists and overwrite is disabled: {dest_file_path}")
            else:
                shutil.copy2(file_path, dest_file_path)
                log.info(f"Copied setup to LMU: {dest_file_path}")

        return files

    def _cleanup_temp(self, downloaded_path: str | Path, extraction_path:str | Path, installed: bool) -> None:
        downloaded_path = Path(downloaded_path)
        extraction_path = Path(extraction_path)

        if extraction_path.exists(): 
            shutil.rmtree(extraction_path)
            log.debug(f"Deleted: {extraction_path}")

        if CLEAN_DOWNLOAD and installed and downloaded_path.exists(): 
            downloaded_path.unlink()
            log.debug(f"Deleted: {downloaded_path}")
        log.info("Cleanup completed")

    def _cleanup_old(self,old_setups: list[str],setup_installation_dir: Path, extracted_files: list[Path]) -> None:
        #Important! Must not delete if extracted_files has same name as old_setups
        extracted_names = [x.name for x in extracted_files]
        to_be_deleted = [x for x in old_setups if x not in extracted_names]

        for old_setup in to_be_deleted:
            old_setup_path = setup_installation_dir / old_setup
            if old_setup_path.exists():
                old_setup_path.unlink()
                log.info(f"Deleted previous setup: {old_setup_path}")

    def _cleanup_old_folder(self, setup_id: str, new_dir: Path) -> None:
        """The same setup id can change folder between two versions (a publisher's
        or the user's re-assignment appeared or went away): _cleanup_old only looks
        in the new folder, so drop what the previous version left in the old one."""
        previous = self.database.fetch_installed_setup(setup_id)
        if previous is None or not previous.installation_base_path or not previous.installation_folder:
            return
        old_dir = Path(previous.installation_base_path) / previous.installation_folder
        if old_dir == new_dir:
            return
        for name in previous.file_names:
            (old_dir / name).unlink(missing_ok=True)
        if old_dir.exists() and not any(old_dir.iterdir()):
            try:
                old_dir.rmdir()
            except OSError as e:
                log.warning(f"Could not delete empty installation directory {old_dir}: {e}")
        log.info(f"Removed previous version of {setup_id} from {old_dir}")

    def _retire_superseded_versions(
        self, setup: Setup, setup_type: str, setup_installation_dir: Path, new_files: list[Path],
    ) -> list[Path]:
        """Same car/track/layout can be republished under a NEW TrackTitan id
        (e.g. v1.2.4 then v1.4.3), so _cleanup_old (same id only) never sees the
        old copy. Match files across ids in the same LMU folder by their
        version-less name: the lower version is deleted from disk and from its
        DB row (the row goes too once empty). If a HIGHER version is already
        installed, the file just copied is discarded instead and dropped from
        the returned list. Different layouts have different keys and are kept."""
        rows = self.database.fetch_other_setups_in_folder(
            setup.id, str(setup_installation_dir.parent), setup_installation_dir.name, setup_type,
        )
        kept: list[Path] = []
        for new_file in new_files:
            new_key = version_key(new_file.name)
            superseded = False
            if new_key is not None:
                for row in rows:
                    for old_name in list(row.file_names):
                        old_key = version_key(old_name)
                        if old_key is None or old_key[0] != new_key[0] or old_name == new_file.name:
                            continue
                        order = compare_versions(old_key[1], new_key[1])
                        if order < 0:
                            (setup_installation_dir / old_name).unlink(missing_ok=True)
                            row.file_names.remove(old_name)
                            log.info(f"Deleted superseded setup: {setup_installation_dir / old_name}")
                        elif order > 0:
                            superseded = True
            if superseded:
                (setup_installation_dir / new_file.name).unlink(missing_ok=True)
                log.info(f"Newer version already installed, discarded: {new_file.name}")
            else:
                kept.append(new_file)
        for row in rows:
            if not row.file_names:
                self.database.delete_installed_setup(row.setup_id)
            else:
                self.database.update_installed_setup(row)
        return kept

    def original_identity(self, installed: InstalledSetup) -> tuple[Optional[str], Optional[str]]:
        """(official track, official car) this setup resolves to with no local pin:
        the publisher's re-assignment when its package carried one, else the usual
        mapping of TrackTitan's own track/car. None for a part that does not
        resolve (or when the stored API data is unusable)."""
        try:
            setup = Setup(installed.api_data)
            api_track, api_car, title = setup.track, setup.car, setup.title
        except (KeyError, IndexError, TypeError):
            return None, None
        shared_track, shared_car = setup.share_override
        track = shared_track or self.track_manager.get_official_track_name(api_track) \
            or self.track_manager.get_track_folder_name(api_track)
        car = shared_car or self.car_manager.get_car_name(api_car, f"{api_track} {title}")
        return track, car

    def move_setup(self, setup_id: str, track_name: str, car_name: str) -> dict[str, object]:
        """Re-assign one installed HYMO setup to another official track/car: moves
        its files to that track's LMU folder and rewrites the DB row, recording a
        local rule (pinned_track/pinned_car) for whatever differs from the setup's
        original identity, so a later update of the same id installs back into the
        new place. Choosing the original identity again simply leaves no rule.

        Returns {"ok": True, "moved": n} or {"ok": False, "error": code, ...}."""
        setup = self.database.fetch_installed_setup(setup_id)
        if setup is None:
            return {"ok": False, "error": "not_found"}
        if setup.setup_type != "HYMO":
            return {"ok": False, "error": "unsupported_type"}
        original_track, original_car = self.original_identity(setup)
        return self._reassign(
            setup, track_name, car_name,
            pinned_track=track_name if track_name != original_track else None,
            pinned_car=car_name if car_name != original_car else None,
        )

    def clear_assignment(self, setup_id: str) -> dict[str, object]:
        """Delete a setup's local re-assignment rule and put the setup back where
        its original identity says (see original_identity)."""
        setup = self.database.fetch_installed_setup(setup_id)
        if setup is None:
            return {"ok": False, "error": "not_found"}
        if not setup.pinned_track and not setup.pinned_car:
            return {"ok": True, "moved": 0}
        original_track, original_car = self.original_identity(setup)
        track_name: Optional[str] = original_track if setup.pinned_track else setup.track
        car_name: Optional[str] = original_car if setup.pinned_car else setup.car
        if track_name is None or car_name is None:
            return {"ok": False, "error": "unresolvable"}
        return self._reassign(setup, track_name, car_name, pinned_track=None, pinned_car=None)

    def _reassign(
        self, setup: InstalledSetup, track_name: str, car_name: str,
        pinned_track: Optional[str], pinned_car: Optional[str],
    ) -> dict[str, object]:
        """Move the files to `track_name`'s folder (all or nothing, see below) and
        persist identity + rule on the row. A target file that already exists
        aborts untouched (error "conflict", with "files"); a failure half-way
        through puts the moved files back (error "io")."""
        new_dir: Path = self.lmu_setups_base_path / self.track_manager.get_folder_for_official_name(track_name)
        old_dir: Optional[Path] = (
            Path(setup.installation_base_path) / setup.installation_folder
            if setup.installation_base_path and setup.installation_folder else None
        )

        moved: list[Path] = []
        if old_dir is not None and old_dir != new_dir:
            present: list[str] = [n for n in setup.file_names if (old_dir / n).exists()]
            conflicts: list[str] = [n for n in present if (new_dir / n).exists()]
            if conflicts:
                return {"ok": False, "error": "conflict", "files": conflicts}
            new_dir.mkdir(parents=True, exist_ok=True)
            try:
                for name in present:
                    shutil.move(str(old_dir / name), str(new_dir / name))
                    moved.append(Path(name))
            except OSError as e:
                log.error(f"Move of {setup.setup_id} failed, restoring: {e}")
                for name in moved:
                    shutil.move(str(new_dir / name), str(old_dir / name))
                return {"ok": False, "error": "io", "detail": str(e)}
            if old_dir.exists() and not any(old_dir.iterdir()):
                try:
                    old_dir.rmdir()
                except OSError as e:
                    log.warning(f"Could not delete empty installation directory {old_dir}: {e}")

        setup.pinned_track = pinned_track
        setup.pinned_car = pinned_car
        setup.track = track_name
        setup.car = car_name
        setup.track_found = True
        setup.installation_base_path = str(new_dir.parent)
        setup.installation_folder = new_dir.name
        setup.matched_track_id = new_dir.name
        self.database.update_installed_setup(setup)
        log.info(f"Re-assigned setup {setup.setup_id} to {track_name} / {car_name} ({len(moved)} file(s))")
        return {"ok": True, "moved": len(moved)}

    def delete_setup(self, setup_id: str) -> bool:
        setup = self.database.fetch_installed_setup(setup_id)
        if setup is None:
            return False

        if setup.installation_base_path and setup.installation_folder:
            install_dir = Path(setup.installation_base_path) / setup.installation_folder
            for file_name in setup.file_names:
                file_path = install_dir / file_name
                try:
                    file_path.unlink()
                    log.info(f"Deleted setup file: {file_path}")
                except FileNotFoundError:
                    log.warning(f"Setup file already missing on disk, skipping: {file_path}")
            if install_dir.exists() and not any(install_dir.iterdir()):
                try:
                    install_dir.rmdir()
                    log.info(f"Deleted empty installation directory: {install_dir}")
                except OSError as e:
                    log.warning(f"Could not delete empty installation directory {install_dir}: {e}")

        self.database.delete_installed_setup(setup_id)
        log.info(f"Removed installed setup from database: {setup_id}")
        return True