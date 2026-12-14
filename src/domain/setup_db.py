from dataclasses import dataclass
import json
import logging
from pathlib import Path
import sqlite3
import time
from core.config import DB_PATH
from domain import migrations
from domain.setup import Setup

log = logging.getLogger("TrackTitanDownloader")

@dataclass
class InstalledSetup:
    setup_id: str
    track: str
    car: str
    install_date: int
    setup_last_update: int
    hotlap_link: str
    api_data: dict
    file_names: list[str]
    track_found: bool
    installation_base_path: str | None
    installation_folder: str | None
    matched_track_id: str | None
    sha256: str | None
    setup_type: str
    # Official names chosen through the GUI's "move setup" action; None = follow
    # the normal mapping. They survive re-installs of the same setup id.
    pinned_track: str | None = None
    pinned_car: str | None = None

    @staticmethod
    def from_row(row: tuple) -> "InstalledSetup":
        return InstalledSetup(
            setup_id=row[0],
            track=row[1],
            car=row[2],
            install_date=row[3],
            setup_last_update=row[4],
            hotlap_link=row[5],
            api_data=json.loads(row[6]) if row[6] else {},
            file_names=json.loads(row[7]) if row[7] else [],
            track_found=bool(row[8]),
            installation_base_path=row[9],
            installation_folder=row[10],
            matched_track_id=row[11],
            sha256=row[12],
            setup_type=row[13],
            pinned_track=row[14],
            pinned_car=row[15],
        )
    
class SetupDb:
    def __init__(self):
        # WAL + a real busy_timeout so a manual upload's own SetupDb() doesn't
        # error out with "database is locked" (or stack default 5s waits per
        # statement) when it overlaps a still-running - or not-yet-GC'd - sync
        # connection on the daemon worker thread. WAL lets a reader and a writer
        # proceed at once; busy_timeout makes a genuine writer/writer clash wait
        # once instead of raising. The `timeout` arg is the same wait applied to
        # acquiring the connection-level lock.
        self.conn = sqlite3.connect(DB_PATH, timeout=30)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA busy_timeout=5000")
        self.create_tables()


    def create_tables(self):
        # Schema creation/upgrades live in domain.migrations, versioned against
        # domain.migrations.SCHEMA_TARGET_VERSION and tracked in the DB's own
        # schema_version table - see that package for the migration history.
        migrations.run_migrations(self.conn)


    def is_installed_last_version(self, setup_id: str, last_updated: int) -> bool:
        cursor = self.conn.execute("SELECT 1 FROM installed_setups WHERE setup_id = ? and setup_last_update >= ?", (setup_id, last_updated))
        try:
            return cursor.fetchone() is not None
        finally:
            cursor.close

    def is_setup_installed_last_version(self, setup: Setup) -> bool:
        return self.is_installed_last_version(setup.id, setup.last_updated)


    def add_installed_setup(
        self,
        setup: Setup,
        file_names: list[Path],
        track_found: bool,
        installation_dir: Path,
        matched_track_id: str | None = None,
        setup_type: str = "HYMO",
        sha256: str | None = None,
    ) -> None:
        with self.conn:
            query = """
                    INSERT INTO installed_setups (setup_id, track, car, install_date, setup_last_update, hotlap_link, api_data, file_names, track_found, installation_base_path, installation_folder, matched_track_id, sha256, setup_type)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(setup_id) DO UPDATE SET
                        track = excluded.track,
                        car = excluded.car,
                        install_date = excluded.install_date,
                        setup_last_update = excluded.setup_last_update,
                        hotlap_link = excluded.hotlap_link,
                        api_data = excluded.api_data,
                        file_names = excluded.file_names,
                        track_found = excluded.track_found,
                        installation_base_path = excluded.installation_base_path,
                        installation_folder = excluded.installation_folder,
                        matched_track_id = excluded.matched_track_id,
                        sha256 = excluded.sha256,
                        setup_type = excluded.setup_type
                    """
            self.conn.execute(query, (
                setup.id, setup.safe_track, setup.safe_car, int(time.time()*1000), setup.last_updated,
                setup.hotlap_link, json.dumps(setup.data), json.dumps([file.name for file in file_names]),
                int(track_found), str(installation_dir.parent), installation_dir.name, matched_track_id,
                sha256, setup_type
            ))

    def update_installed_setup(self, setup: InstalledSetup) -> None:
        # setup.track/.car are already resolved/official by the time a row
        # reaches this path (set once by add_installed_setup via
        # Setup.safe_track/safe_car) - persisted as-is, never re-sanitized:
        # re-running sanitize_identity here would silently mangle an official
        # name containing a hyphen (e.g. "Cadillac V-Series.R").
        with self.conn:
            query = """
                    UPDATE installed_setups SET
                        track = ?,
                        car = ?,
                        install_date = ?,
                        setup_last_update = ?,
                        hotlap_link = ?,
                        api_data = ?,
                        file_names = ?,
                        track_found = ?,
                        installation_base_path = ?,
                        installation_folder = ?,
                        matched_track_id = ?,
                        sha256 = ?,
                        setup_type = ?,
                        pinned_track = ?,
                        pinned_car = ?
                    WHERE setup_id = ?
                    """
            self.conn.execute(query, (
                setup.track, setup.car, setup.install_date, setup.setup_last_update,
                setup.hotlap_link, json.dumps(setup.api_data), json.dumps(setup.file_names),
                int(setup.track_found), setup.installation_base_path, setup.installation_folder,
                setup.matched_track_id, setup.sha256, setup.setup_type,
                setup.pinned_track, setup.pinned_car, setup.setup_id
            ))

    def fetch_pins(self, setup_id: str) -> tuple[str | None, str | None]:
        """(pinned_track, pinned_car) for `setup_id`, or (None, None) when the
        row is absent or never moved. add_installed_setup's upsert deliberately
        leaves these two columns alone, so they outlive a re-install."""
        row = self.conn.execute(
            "SELECT pinned_track, pinned_car FROM installed_setups WHERE setup_id = ?", (setup_id,),
        ).fetchone()
        return (row[0], row[1]) if row else (None, None)

    def fetch_setup_files(self,setup_id: str) -> list[str]:
        cursor = self.conn.cursor()
        query = "SELECT file_names FROM installed_setups WHERE setup_id = ?"
        try:
            cursor.execute(query,(setup_id,))
            row = cursor.fetchone()
            if row and row[0]:
                return json.loads(row[0])
            return []
        except Exception as e:
            log.error(f"Error fetching files for {setup_id}: {e}")
            return []
        finally:
            cursor.close()


    def fetch_all_installed_setups(self) -> list[InstalledSetup]:
        cursor = self.conn.cursor()
        try:
            cursor.execute("SELECT * FROM installed_setups ORDER BY track, car")
            return [InstalledSetup.from_row(row) for row in cursor.fetchall()]
        except Exception as e:
            log.error(f"Error fetching installed setups: {e}")
            return []
        finally:
            cursor.close()

    def fetch_installed_setup(self, setup_id: str) -> InstalledSetup | None:
        cursor = self.conn.cursor()
        try:
            cursor.execute("SELECT * FROM installed_setups WHERE setup_id = ?", (setup_id,))
            row = cursor.fetchone()
            return InstalledSetup.from_row(row) if row else None
        except Exception as e:
            log.error(f"Error fetching installed setup {setup_id}: {e}")
            return None
        finally:
            cursor.close()

    def fetch_installed_go_setup(self, car: str, track: str) -> InstalledSetup | None:
        """Look up a GO Setups archive's previously-installed row by its stable
        <Car>/<Track> folder identity, regardless of the zip's current filename
        or content hash. Scoped to setup_type = 'GO': a TrackTitan (HYMO) row
        can legitimately share the same car+track, and must never be matched
        here - reusing its real TrackTitan id as a GO setup_id would corrupt
        it. Relies on there being at most one live GO row per car+track,
        guaranteed because every write for that folder goes through the same
        looked-up setup_id via ON CONFLICT above."""
        return self.fetch_installed_setup_by_identity(car, track, "GO")

    def fetch_installed_setup_by_identity(self, car: str, track: str, setup_type: str) -> InstalledSetup | None:
        """Look up a previously-installed row by its car+track+type identity,
        regardless of setup_id - used to detect a manual re-upload of the same
        logical setup (see processing.manual_upload), where there is no stable
        TrackTitan id to key a plain lookup off of. Scoped by setup_type so a
        HYMO and a GO row sharing the same car+track are never confused with
        each other. Relies on there being at most one live row per
        car+track+type, guaranteed as long as every write for that identity
        reuses the same looked-up setup_id via ON CONFLICT (see
        add_installed_setup)."""
        cursor = self.conn.cursor()
        try:
            cursor.execute(
                "SELECT * FROM installed_setups WHERE car = ? AND track = ? AND setup_type = ?",
                (car, track, setup_type),
            )
            row = cursor.fetchone()
            return InstalledSetup.from_row(row) if row else None
        except Exception as e:
            log.error(f"Error fetching installed {setup_type} setup for {car}/{track}: {e}")
            return None
        finally:
            cursor.close()

    def fetch_other_setups_in_folder(
        self, setup_id: str, installation_base_path: str, installation_folder: str, setup_type: str,
    ) -> list[InstalledSetup]:
        """Rows other than `setup_id` installed into the same LMU folder with the
        same setup_type - used to retire superseded versions of a setup whose
        TrackTitan id changed (a new id for the same car/track/layout)."""
        cursor = self.conn.cursor()
        try:
            cursor.execute(
                "SELECT * FROM installed_setups WHERE setup_id != ? AND installation_base_path = ? "
                "AND installation_folder = ? AND setup_type = ?",
                (setup_id, installation_base_path, installation_folder, setup_type),
            )
            return [InstalledSetup.from_row(row) for row in cursor.fetchall()]
        except Exception as e:
            log.error(f"Error fetching setups in {installation_folder}: {e}")
            return []
        finally:
            cursor.close()

    def delete_installed_setup(self, setup_id: str) -> None:
        with self.conn:
            self.conn.execute("DELETE FROM installed_setups WHERE setup_id = ?", (setup_id,))