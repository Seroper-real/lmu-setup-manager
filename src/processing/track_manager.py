import re
import unicodedata
import logging
from typing import Optional
from core.config import REMOTE_MAPPINGS_ENABLED, REMOTE_MAPPINGS_TIMEOUT, REMOTE_MAPPINGS_URL
from core.utils import get_path
from core import settings_db
from processing.catalog_loader import compile_patterns, load_catalog_with_fallback

log = logging.getLogger("TrackTitanDownloader")

class TrackManager:
    """Two-layer track matcher: config/mapping.json's "tracks" section
    (dev-maintained, pushed to the repo/remote mirror without a release)
    first, then settings.db's manual_mapping "Correggi"/unmatched-setup
    customizations (type="track"). A None result means the setup is skipped
    entirely by callers (see SetupManager.install_setup, MasterManager,
    SlaveManager) rather than falling back to a placeholder name.

    `name` (the official, app-wide track identity) and `lmu_folder` (the
    physical LMU installation folder) are resolved independently from the
    same matcher patterns - they coincide for every entry in mapping.json
    today, but are conceptually distinct fields (see get_official_track_name
    vs get_track_folder_name). GUI dropdowns (get_known_track_names) only
    ever expose `name`, never `lmu_folder` - a manual_mapping row created
    from one of those dropdowns is keyed by that `name` too, so
    get_track_folder_name translates it back to the real folder via
    _folder_for_known_name when it happens to name an existing mapping.json
    entry.
    """

    def __init__(self) -> None:
        self.mapping_json_path = get_path("config/mapping.json")
        self.file_track_name_patterns: list[tuple[re.Pattern[str], str]] = []
        self.file_track_folder_patterns: list[tuple[re.Pattern[str], str]] = []
        self.custom_track_patterns: list[tuple[re.Pattern[str], str]] = []
        self._track_entries: list[dict] = []
        self.refresh()

    def _normalize_track(self, track: str) -> str:
        return unicodedata.normalize("NFC", track).strip()

    def build_track_patterns(self) -> None:
        def _process(data: dict) -> tuple[list[tuple[re.Pattern[str], str]], list[tuple[re.Pattern[str], str]], list[dict]]:
            entries = data.get("tracks", [])
            name_patterns = compile_patterns(entries, pattern_key="matcher", name_key="name")
            folder_patterns = compile_patterns(entries, pattern_key="matcher", name_key="lmu_folder")
            return name_patterns, folder_patterns, entries

        self.file_track_name_patterns, self.file_track_folder_patterns, self._track_entries = load_catalog_with_fallback(
            self.mapping_json_path, REMOTE_MAPPINGS_ENABLED, REMOTE_MAPPINGS_URL, REMOTE_MAPPINGS_TIMEOUT, "mapping", _process,
        )
        # Each manual_mapping row's matcher is a single "|"-joined regex string;
        # wrapping it in a one-element list lets compile_patterns() compile it
        # as-is (a "|"-joined pattern matches identically to trying each
        # alternative separately).
        custom_entries = [{"name": m["name"], "matcher": [m["matcher"]]} for m in settings_db.get_manual_mappings("track")]
        self.custom_track_patterns = compile_patterns(custom_entries, pattern_key="matcher", name_key="name")

    def _folder_for_known_name(self, name: str) -> str:
        # A custom_track_patterns match yields whatever the GUI's track
        # dropdown offered when the mapping was created - which, per
        # get_known_track_names(), is an official `name` (e.g. "Daytona
        # Race"), not necessarily the physical `lmu_folder` ("Daytonarc")
        # those two happen to differ for. If `name` matches an existing
        # mapping.json entry, install into that entry's real folder instead
        # of a wrong new one literally named after the official name; a
        # genuinely custom identity (no distinct name/folder split) passes
        # through unchanged.
        for entry in self._track_entries:
            if entry["name"] == name:
                return entry["lmu_folder"]
        return name

    def get_folder_for_official_name(self, name: str) -> str:
        """Physical LMU folder for an official track `name` as offered by
        get_known_track_names() (public wrapper of _folder_for_known_name)."""
        return self._folder_for_known_name(name)

    def get_track_folder_name(self, track: Optional[str]) -> str | None:
        # Physical LMU folder identity (lmu_folder) - used to compute the
        # installation path. First-match-wins: file-derived patterns first,
        # then per-user DB customizations, then None (callers fall back to
        # the -HYMO suffix).
        # Some TrackTitan catalog entries omit the track entirely (e.g.
        # certain e-sports/event setups) - Setup.track surfaces that as None
        # rather than raising, so this must treat it as "no match" instead of
        # crashing on unicodedata.normalize(None).
        if not track:
            return None
        normalized = self._normalize_track(track)
        for pattern, lmu_folder in self.file_track_folder_patterns:
            if pattern.search(normalized):
                return lmu_folder
        for pattern, name in self.custom_track_patterns:
            if pattern.search(normalized):
                return self._folder_for_known_name(name)
        return None

    def get_official_track_name(self, track: Optional[str]) -> str | None:
        # Official, app-wide track identity (name) - used to officialize
        # installed_setups.track. Same precedence as get_track_folder_name.
        if not track:
            return None
        normalized = self._normalize_track(track)
        for pattern, name in self.file_track_name_patterns:
            if pattern.search(normalized):
                return name
        for pattern, name in self.custom_track_patterns:
            # A custom_track_patterns match already carries the official
            # `name` the GUI's track dropdown offered (see
            # get_known_track_names) - unlike get_track_folder_name, no
            # translation to a physical folder is needed here.
            if pattern.search(normalized):
                return name
        return None

    def get_known_track_names(self) -> list[str]:
        # Sorted, de-duplicated `name` values, for the GUI's track dropdowns
        # (Upload tab + the "Correggi" unmatched-setup dialog) - the app-wide
        # official identity, not the physical lmu_folder (see the class
        # docstring: they coincide today but are conceptually distinct).
        file_names = {t["name"] for t in self._track_entries}
        custom_names = {m["name"] for m in settings_db.get_manual_mappings("track")}
        return sorted(file_names | custom_names)

    def add_or_update_mapping(self, track: str, name: str) -> None:
        # `name` is whatever the GUI's track dropdown offered (see
        # get_known_track_names) - an official `name`, not necessarily the
        # physical `lmu_folder`. get_track_folder_name's custom-pattern branch
        # (via _folder_for_known_name) translates it back to the real folder
        # at lookup time, so this can persist `name` as-is.
        settings_db.upsert_manual_mapping("track", name, track)
        # Also register a self-matching pattern for the name itself, so
        # picking it back out of get_known_track_names() (e.g. the Upload
        # tab's Track dropdown) resolves to this same existing mapping
        # instead of creating a new "<name> - HYMO" one. Skipped when it's
        # already identical to `track`'s own pattern (nothing to add) or when
        # `name` already resolves on its own (a known mapping.json track,
        # most commonly) - otherwise this would pollute that track's matcher
        # with its own name as a spurious extra alternative (e.g. mapping
        # "Nordschleife" onto the existing "Monza" would leave "Monza"'s
        # matcher as "Nordschleife|Monza" instead of just "Nordschleife").
        if track != name and self.get_track_folder_name(name) is None:
            settings_db.upsert_manual_mapping("track", name, name)

    def refresh(self) -> None:
        # Rebuild from the now-updated file/DB. A plain attribute reassignment: safe
        # under the GIL, no lock needed.
        self.build_track_patterns()
