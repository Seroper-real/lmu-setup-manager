"""Guards the shipped config/mapping.json against real-world input.

The track matchers are plain regex searches over TrackTitan's track name, checked
first-match-wins in file order, so a short alias is easy to get wrong: "int" also
matches "International", "lms" also matches "ELMS". Those cases are pinned here with
the real names TrackTitan sends, plus the short codes found in setup file names."""
import json
import unicodedata
from pathlib import Path

import pytest

from processing.catalog_loader import compile_patterns

MAPPING: dict = json.loads((Path(__file__).resolve().parents[2] / "config" / "mapping.json").read_text(encoding="utf-8"))
TRACK_PATTERNS = compile_patterns(MAPPING["tracks"], pattern_key="matcher", name_key="name")
CAR_PATTERNS = compile_patterns(MAPPING["cars"], pattern_key="matcher", name_key="name")
FOLDER_OF: dict[str, str] = {t["name"]: t["lmu_folder"] for t in MAPPING["tracks"]}


def _track_folder(text: str) -> str | None:
    normalized = unicodedata.normalize("NFC", text).strip()
    for pattern, name in TRACK_PATTERNS:
        if pattern.search(normalized):
            return FOLDER_OF[name]
    return None


def _car(text: str) -> str | None:
    for pattern, name in CAR_PATTERNS:
        if pattern.search(text):
            return name
    return None


def test_every_matcher_is_a_valid_regex_without_stray_control_characters():
    # A single backslash in the JSON ("\b") silently becomes a backspace character.
    for entry in MAPPING["tracks"] + MAPPING["cars"]:
        for matcher in entry["matcher"]:
            assert "\x08" not in matcher, (entry["name"], matcher)


@pytest.mark.parametrize("track_name, folder", [
    ("Circuit de Barcelona", "Circuit De Barcelona"),
    ("Bahrain International Circuit", "Bahrain"),
    ("Monza", "Monza"),
    ("Daytona International Speedway Road Course", "Daytonarc"),
    ("Lusail International Circuit", "Qatar"),
    ("Lusail Short Circuit", "Qatar"),
    ("Sebring International Raceway", "Sebring"),
    ("Silverstone Grand Prix Circuit - ELMS", "Silverstone"),
    ("Silverstone - National", "Silverstone"),
    ("Spa-Francorchamps", "Spa"),
    ("Paul Ricard - ELMS", "Paulricard"),
    ("Paul Ricard - 1a-v2", "Paulricard"),
    ("Le Mans La Sarthe", "Lemans"),
    ("Autodromo Enzo e Dino Ferrari", None),  # TrackTitan calls it "Imola"; the long name is not an alias
    ("Imola", "Imola"),
    ("COTA National Circuit", "Circuit Of The Americas"),
    ("Fuji International Speedway", "Fuji"),
    ("Portimao", "Portimao"),
    ("Weathertech Raceway Laguna Seca", "Lagunaseca"),
    ("Grand Prix of Long Beach", "Longbeach"),
    ("Autódromo José Carlos Pace (Interlagos)", "Interlagos"),
    ("Michelin Raceway Road Atlanta - Full", "Road Atlanta"),
    ("Watkins Glen - International", "Watkins Glen International"),
    ("Indianapolis - Road Course", "Indianapolis Road Course"),
])
def test_tracktitan_track_names_resolve_to_their_lmu_folder(track_name, folder):
    assert _track_folder(track_name) == folder


def test_indianapolis_is_not_captured_by_road_atlanta():
    """"Road Course" contains "road", and Road Atlanta is listed first."""
    assert _track_folder("Indianapolis - Road Course") == "Indianapolis Road Course"
    assert _track_folder("Road Atlanta") == "Road Atlanta"
    assert _track_folder("Michelin Raceway Road Atlanta - Full") == "Road Atlanta"


@pytest.mark.parametrize("code, folder", [
    ("BAH", "Bahrain"), ("BAR", "Circuit De Barcelona"), ("COTA", "Circuit Of The Americas"),
    ("DAY", "Daytonarc"), ("FUJ", "Fuji"), ("FUJI", "Fuji"), ("IMO", "Imola"), ("INT", "Interlagos"),
    ("LAG", "Lagunaseca"), ("LB", "Longbeach"), ("LM", "Lemans"), ("LMS", "Lemans"), ("MON", "Monza"),
    ("POR", "Portimao"), ("PR", "Paulricard"), ("PR1A-V2", "Paulricard"), ("PR1AV2", "Paulricard"),
    ("QAT", "Qatar"), ("QAT_s", "Qatar"), ("SEB", "Sebring"), ("SIL", "Silverstone"),
    ("SIL_nat", "Silverstone"), ("SPA", "Spa"), ("RATL", "Road Atlanta"), ("INDY", "Indianapolis Road Course"),
])
def test_track_codes_used_in_setup_file_names_resolve(code, folder):
    assert _track_folder(code) == folder


@pytest.mark.parametrize("car_name, official", [
    ("Porsche 911 GT3 R LMGT3", "Porsche 992"),
    ("Chevrolet Camaro ZL1", "Chevrolet Camaro ZL1"),
    ("Oreca 07 Gibson 2024 (ELMS)", "Oreca 07 (ELMS)"),
])
def test_car_names_reported_as_unrecognized_now_match(car_name, official):
    assert _car(car_name) == official
