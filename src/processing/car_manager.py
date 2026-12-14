import re
import unicodedata
import logging
from typing import Optional
from core.config import REMOTE_MAPPINGS_ENABLED, REMOTE_MAPPINGS_TIMEOUT, REMOTE_MAPPINGS_URL
from core.utils import get_path
from core import settings_db
from processing.catalog_loader import compile_patterns, extract_value_map, load_catalog_with_fallback

log = logging.getLogger("TrackTitanDownloader")

class CarManager:
    """Two-layer car matcher: config/mapping.json's "cars" section
    (dev-maintained, pushed to the repo/remote mirror without a release)
    first, then settings.db's manual_mapping per-user customizations
    (type="car"), same fallback layer TrackManager has always had for
    tracks. A None result means the setup is skipped entirely by callers
    (see SetupManager.install_setup, MasterManager, SlaveManager)."""

    # mapping.json's raw "class" values -> the class-logo asset name
    # (assets/class-logos/<LABEL>.png). "lmp2 (elms)" is a distinct raw value
    # from "lmp2" but shares the same P2 logo.
    _CLASS_LABELS: dict[str, str] = {
        "hypercar": "HYPERCAR",
        "lmgt3": "GT3",
        "lmgte": "GTE",
        "lmp2": "P2",
        "lmp2 (elms)": "P2",
        "lmp3": "P3",
        "nascar": "NASCAR",
    }

    # Fixed display/sort order for the "Setup installati" tab's per-track car
    # list (class first, alphabetical within a class) - independent of
    # _CLASS_LABELS' logo-asset collapsing: "lmp2" and "lmp2 (elms)" share a
    # P2 logo but sort as distinct classes.
    _CLASS_ORDER: tuple[str, ...] = ("hypercar", "lmp2 (elms)", "lmp2", "lmp3", "lmgt3", "lmgte", "nascar")

    def __init__(self) -> None:
        self.mapping_json_path = get_path("config/mapping.json")
        self.car_patterns: list[tuple[re.Pattern[str], str]] = []
        self.custom_car_patterns: list[tuple[re.Pattern[str], str]] = []
        self.car_classes: dict[str, str] = {}
        self._car_raw_classes: dict[str, str] = {}
        self._car_entries: list[dict] = []
        self.refresh()

    def _normalize_car(self, car: str) -> str:
        return unicodedata.normalize("NFC", car).strip()

    def _normalize_class(self, raw_class: str) -> Optional[str]:
        return self._CLASS_LABELS.get(raw_class.strip().lower())

    def build_car_patterns(self) -> None:
        def _process(data: dict) -> tuple[list[tuple[re.Pattern[str], str]], dict[str, str], list[dict]]:
            entries = data.get("cars", [])
            patterns = compile_patterns(entries, pattern_key="matcher", name_key="name")
            raw_classes = extract_value_map(entries, name_key="name", value_key="class")
            return patterns, raw_classes, entries

        self.car_patterns, raw_classes, self._car_entries = load_catalog_with_fallback(
            self.mapping_json_path, REMOTE_MAPPINGS_ENABLED, REMOTE_MAPPINGS_URL, REMOTE_MAPPINGS_TIMEOUT, "mapping", _process,
        )
        self.car_classes = {
            name: normalized
            for name, raw in raw_classes.items()
            if (normalized := self._normalize_class(raw)) is not None
        }
        self._car_raw_classes = {name: raw.strip().lower() for name, raw in raw_classes.items()}
        # Same "|"-joined-single-regex shape as TrackManager.custom_track_patterns.
        custom_entries = [{"name": m["name"], "matcher": [m["matcher"]]} for m in settings_db.get_manual_mappings("car")]
        self.custom_car_patterns = compile_patterns(custom_entries, pattern_key="matcher", name_key="name")

    def get_car_name(self, car: Optional[str], context: Optional[str] = None) -> str | None:
        """Resolve the official car name. `context` is extra setup text (track
        name / title): TrackTitan often marks ELMS only there (e.g. track
        "Paul Ricard - ELMS" with car plain "Oreca 07"), so when the context
        mentions ELMS and an "<name> (ELMS)" variant exists, prefer it."""
        name = self._match_car_name(car)
        if name is not None and context and re.search(r"\belms\b", context, re.IGNORECASE):
            variant = f"{name} (ELMS)"
            if variant in self._car_raw_classes:
                return variant
        return name

    def _match_car_name(self, car: Optional[str]) -> str | None:
        # Some TrackTitan catalog entries omit the car entirely (e.g. certain
        # e-sports/event setups) - Setup.car surfaces that as None rather than
        # raising, so this must treat it as "no match" instead of crashing on
        # unicodedata.normalize(None).
        if not car:
            return None
        normalized = self._normalize_car(car)
        for pattern, name in self.car_patterns:
            if pattern.search(normalized):
                return name
        for pattern, name in self.custom_car_patterns:
            if pattern.search(normalized):
                return name
        return None

    def is_car_selected(self, official_name: Optional[str]) -> bool:
        """Car-filter check against the live settings.db value (so a GUI change
        applies without a restart). all=True -> always True; otherwise the
        official name must be in the selected list. A None name is not
        selected under an active filter."""
        cfg: dict = settings_db.get_config().get("cars", {})
        if cfg.get("all", True):
            return True
        return official_name is not None and official_name in cfg.get("selected", [])

    def get_car_class(self, name: str) -> Optional[str]:
        return self.car_classes.get(name)

    def get_class_rank(self, name: str) -> int:
        """Sort rank for `name`'s class, per the fixed _CLASS_ORDER - used by
        the "Setup installati" tab to order cars by class before falling back
        to alphabetical. A car with no known raw class (e.g. a custom-mapped
        identity with no "class" entry) sorts after every known class."""
        raw = self._car_raw_classes.get(name)
        if raw in self._CLASS_ORDER:
            return self._CLASS_ORDER.index(raw)
        return len(self._CLASS_ORDER)

    def get_all_cars(self) -> list[dict[str, object]]:
        """Every car mapping.json declares, in its own order - for the Upload
        tab's car dropdown."""
        return [
            {"name": entry["name"], "carClass": self.car_classes.get(entry["name"])}
            for entry in self._car_entries
        ]

    def add_or_update_mapping(self, car: str, name: str) -> None:
        settings_db.upsert_manual_mapping("car", name, car)
        # Same self-matching safeguard TrackManager.add_or_update_mapping
        # uses: picking `name` back out of get_all_cars() (e.g. the Upload
        # tab's Car dropdown) must resolve to itself, not stay unmatched.
        # Skipped when `name` already resolves on its own (a known
        # mapping.json car, most commonly) - otherwise this would pollute
        # that car's matcher with its own name as a spurious extra
        # alternative (see TrackManager.add_or_update_mapping for the
        # "Nordschleife"/"Monza" example this mirrors).
        if car != name and self.get_car_name(name) is None:
            settings_db.upsert_manual_mapping("car", name, name)

    def refresh(self) -> None:
        self.build_car_patterns()
