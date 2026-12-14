"""Rebuild tests/resources/installed_mapping_snapshot.json from the real installed-setups DB.

Run it by hand, only after changing the track/car mapping ON PURPOSE and checking the
result in the app:

    python tests/resources/regenerate_installed_snapshot.py

It reads data.db read-only and stores names only (TrackTitan track/car as sent, plus the
official track folder / car they were installed as) - no ids, tokens or paths."""
import json
import re
import sqlite3
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from core.utils import get_data_dir  # noqa: E402

OUT = Path(__file__).with_name("installed_mapping_snapshot.json")


def main() -> None:
    db = Path(get_data_dir()) / "data.db"
    conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    tracks: dict[str, set[str]] = defaultdict(set)
    cars: dict[tuple[str, bool], dict] = defaultdict(lambda: {"official": set(), "context": None})
    for car, folder, api in conn.execute("SELECT car, installation_folder, api_data FROM installed_setups"):
        data = json.loads(api)
        combo = data["setupCombos"][0]
        track_name: str = combo["track"]["name"]
        car_name: str = (combo.get("car") or {}).get("name") or data["title"]
        context = f'{track_name} {data["title"]}'
        tracks[track_name].add(folder)
        entry = cars[(car_name, bool(re.search(r"\belms\b", context, re.I)))]
        entry["official"].add(car)
        entry["context"] = entry["context"] or context

    ambiguous = {k: v for k, v in tracks.items() if len(v) > 1}
    ambiguous |= {k[0]: v["official"] for k, v in cars.items() if len(v["official"]) > 1}
    if ambiguous:
        sys.exit(f"Refusing to write: the same TrackTitan name landed in several places: {ambiguous}")

    OUT.write_text(json.dumps({
        "_comment": "Names only: what a real install produced for each TrackTitan track/car. Replayed against "
                    "config/mapping.json by tests/unit/test_installed_snapshot.py. Rebuild with "
                    "tests/resources/regenerate_installed_snapshot.py after an intentional mapping change.",
        "tracks": {k: next(iter(v)) for k, v in sorted(tracks.items())},
        "cars": [
            {"name": k[0], "context": v["context"], "official": next(iter(v["official"]))}
            for k, v in sorted(cars.items(), key=lambda kv: kv[0])
        ],
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{len(tracks)} tracks, {len(cars)} car/context pairs -> {OUT}")


if __name__ == "__main__":
    main()
