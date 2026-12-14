import sqlite3

from domain.migrations.runner import Migration


def _migration_baseline(conn: sqlite3.Connection) -> None:
    """Full installed_setups schema, created in one shot. No backward
    compatibility before this version: a pre-existing DB with an older
    column set is not migrated forward and must be deleted/recreated to
    pick up this schema."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS installed_setups (
            setup_id TEXT PRIMARY KEY,
            track TEXT,
            car TEXT,
            install_date INTEGER,
            setup_last_update INTEGER,
            hotlap_link TEXT,
            api_data TEXT,
            file_names TEXT,
            track_found INTEGER,
            installation_base_path TEXT,
            installation_folder TEXT,
            matched_track_id TEXT,
            sha256 TEXT,
            setup_type TEXT NOT NULL DEFAULT 'HYMO'
        )
    """)


def _migration_pinned_identity(conn: sqlite3.Connection) -> None:
    """Per-setup identity override set by the "move setup" GUI action. NULL =
    follow the TrackTitan/mapping.json resolution as usual. Kept in the row
    itself (not in manual_mappings, which re-maps every setup sharing a raw
    API string) so a re-download of the same setup id lands in the same place."""
    existing: set[str] = {row[1] for row in conn.execute("PRAGMA table_info(installed_setups)")}
    for column in ("pinned_track", "pinned_car"):
        if column not in existing:
            conn.execute(f"ALTER TABLE installed_setups ADD COLUMN {column} TEXT")


CATALOG: list[Migration] = [
    Migration("2.0.0", "Baseline schema (installed_setups)", _migration_baseline),
    Migration("2.1.0", "Per-setup pinned track/car (installed_setups)", _migration_pinned_identity),
]
