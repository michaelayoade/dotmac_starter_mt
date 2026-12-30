"""The map-with-list component: data shape, background setting and markup."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta

import pytest
from dotmac_ui import MAP_PLAYBACK, MAP_VIEW
from dotmac_ui.assets import asset_manifest, static_dir
from dotmac_ui.components import template_dir
from dotmac_ui.map_parts import (
    MAP_WORD_IDS,
    check_words,
    map_assets,
    map_background,
    map_features,
    map_options,
)
from dotmac_ui.playback_parts import PLAYBACK_WORD_IDS, day_track
from jinja2 import Environment, FileSystemLoader

WORDS = {name: name.replace("_", " ") for name in MAP_WORD_IDS} | {
    "points": "{count} points"
}


def _render(**arguments) -> str:
    environment = Environment(
        loader=FileSystemLoader(str(template_dir())), autoescape=True
    )
    macro = getattr(environment.get_template(MAP_VIEW.template).module, MAP_VIEW.macro)
    return str(macro(**({"map_id": "m", "label": "Sites", "words": WORDS} | arguments)))


FEATURES = map_features(
    points=[
        {"id": 1, "label": "<b>One</b>", "lat": 1.5, "lng": 2, "secret": "x"},
        {"id": 2, "label": "No place", "lat": 200, "lng": 0},
    ],
    lines=[{"id": 3, "label": "Run", "parts": [[[0, 0], [1, 1]], [[2, 2]]]}],
    areas=[{"id": 4, "label": "Zone", "ring": [[0, 0], [0, 1], [1, 1]]}],
)


def test_the_list_holds_every_item_without_script_and_escapes_it() -> None:
    html = _render(features=FEATURES)
    for key in ("points:1", "points:2", "lines:3", "areas:4"):
        assert f'data-map-key="{key}"' in html
    assert "1.50000, 2.00000" in html
    assert html.count("3 points") == 2
    assert "<b>One</b>" not in html
    assert "secret" not in html
    data = re.search(r"data-map-features='(.*?)'", html, re.S)
    assert data and "<" not in data[1]
    assert "<script" not in html
    assert json.loads(data[1])["points"][1]["lat"] is None
    # The map is hidden until the script draws it.
    assert re.search(r"data-map-surface hidden", html)
    assert "data-url" not in html


def test_choosing_a_point_is_two_labelled_fields() -> None:
    html = _render(
        features=map_features(),
        choose={
            "label": "Where",
            "lat_name": "a",
            "lng_name": "b",
            "lat": 0.0,
            "lng": None,
        },
    )
    assert re.search(r'name="a" value="0.0"', html)
    assert re.search(r'name="b" value=""', html)
    assert "data-map-empty>" in html


def test_every_emitted_class_is_in_the_contract() -> None:
    html = _render(
        features=FEATURES,
        data_url="/x",
        choose={
            "label": "w",
            "lat_name": "a",
            "lng_name": "b",
            "lat": None,
            "lng": None,
        },
    )
    used = {
        name for value in re.findall(r'class="([^"]*)"', html) for name in value.split()
    }
    assert used <= MAP_VIEW.classes


@pytest.mark.parametrize(
    ("address", "kind"),
    [
        (None, "none"),
        ("", "none"),
        ("/maps/area.pmtiles", "file"),
        ("area.pmtiles", "file"),
        ("../area.pmtiles", "none"),
        ("https://tiles.example.test/a.pmtiles", "none"),
        ("https://tiles.example.test/{z}/{x}/{y}.png", "tiles"),
        ("/tiles/{z}/{x}/{y}.png", "tiles"),
        ("//tiles.example.test/{z}/{x}/{y}.png", "none"),
        ("http://tiles.example.test/{z}/{x}/{y}.png", "none"),
        ("javascript:{z}{x}{y}", "none"),
        ("https://tiles.example.test/", "none"),
    ],
)
def test_the_background_is_only_what_the_address_safely_names(address, kind) -> None:
    background = map_background(address, "Credit")
    assert background["kind"] == kind
    if kind == "none":
        assert background == {"kind": "none", "url": "", "credit": ""}


def test_links_are_only_paths_on_the_app() -> None:
    hrefs = [
        map_features(points=[{"id": 1, "label": "a", "href": h}])["points"][0]["href"]
        for h in ("/a", "//evil.test", "javascript:x", "https://evil.test")
    ]
    assert hrefs == ["/a", "", "", ""]


def test_words_and_assets() -> None:
    check_words(WORDS)
    with pytest.raises(ValueError, match="show_map"):
        check_words({k: v for k, v in WORDS.items() if k != "show_map"})
    none = map_assets(map_background(""))
    file = map_assets(map_background("/a.pmtiles"))
    assert not any("protomaps" in path for path in none["scripts"])
    assert any("protomaps" in path for path in file["scripts"])
    published = {asset["path"] for asset in asset_manifest()["assets"]}
    for path in (*file["scripts"], *file["styles"]):
        assert path in published and (static_dir() / path).is_file()


def test_nothing_in_the_component_names_an_outside_service_or_a_vehicle() -> None:
    package = template_dir().parent
    for path in (
        template_dir() / "dotmac_ui" / "components" / "map_view.html",
        static_dir() / "dotmac-ui" / "js" / "map-view.js",
        package / "map_parts.py",
        package / "_map_css.py",
    ):
        text = path.read_text(encoding="utf-8").lower()
        for word in (
            "vehicle",
            "driver",
            "technician",
            "traccar",
            "openstreetmap",
            "http://",
            "unpkg",
            "innerhtml =",
        ):
            assert word not in text, (path.name, word)


def test_the_map_styles_name_only_tokens_that_exist() -> None:
    css = (static_dir() / "dotmac-ui" / "dotmac-ui-1.css").read_text(encoding="utf-8")
    rules = " ".join(re.findall(r"\.dmui-map(?:__[a-z-]+)?[^{}]*\{([^}]*)\}", css))
    used = set(re.findall(r"var\((-[^),]+)\)", rules))
    assert used
    assert not {name for name in used if f"{name}:" not in css}


def test_stored_settings_become_options_and_bad_ones_are_left_out() -> None:
    options = map_options(
        {
            "colour_info": "#112233",
            "colour_warning": "red;background:url(x)",
            "show_areas": False,
            "start_latitude": "9.5",
            "start_longitude": "7.25",
            "start_zoom": 12,
        }
    )
    assert options == {
        "colours": {"info": "#112233"},
        "layers": ["points", "lines"],
        "start": [9.5, 7.25, 12],
    }
    assert map_options({"start_latitude": "200", "start_longitude": "x"}) == {
        "colours": {},
        "layers": ["points", "lines", "areas"],
        "start": None,
    }


def _at(minute: float) -> datetime:
    return datetime(2026, 1, 1, tzinfo=UTC) + timedelta(minutes=minute)


def _track(fixes):
    return day_track(
        fixes, format_time=lambda s: f"m{(s - int(_at(0).timestamp())) // 60}"
    )


def test_a_gap_breaks_the_line_and_is_not_counted_as_distance() -> None:
    track = _track(
        [
            (_at(0), 0.0, 0.0),
            (_at(1), 0.0, 0.01),
            (_at(60), 0.0, 0.5),
            (_at(61), 0.0, 0.51),
        ]
    )
    assert track["parts"] == [[0, 1], [2, 3]]
    assert track["gaps"] == [{"i": 1, "from": "m1", "to": "m60", "minutes": 59}]
    assert [trip["km"] for trip in track["trips"]] == [1.1, 1.1]


def test_stops_split_trips_and_a_repeated_position_is_not_a_gap() -> None:
    fixes = [
        (_at(0), 0.0, 0.0),
        (_at(1), 0.0, 0.01),
        # Standing still, kept by the source as one row with `until`.
        (_at(2), 0.0, 0.02, _at(50)),
        (_at(51), 0.0, 0.03),
        (_at(52), 0.0, 0.04),
    ]
    track = _track(reversed(fixes))
    assert track["parts"] == [[0, 4]]
    assert track["gaps"] == []
    assert [(s["from"], s["to"], s["minutes"]) for s in track["stops"]] == [
        ("m2", "m50", 48)
    ]
    assert [(t["from"], t["to"]) for t in track["trips"]] == [
        ("m0", "m2"),
        ("m50", "m52"),
    ]


def test_unusable_fixes_are_dropped_and_an_empty_day_is_empty() -> None:
    naive = datetime(2026, 1, 1)
    track = _track([(naive, 0, 0), (_at(0), 99, 0), (_at(0), "1", 0)])
    assert track["positions"] == [] and track["parts"] == []


def test_the_playback_lists_the_day_without_script() -> None:
    environment = Environment(
        loader=FileSystemLoader(str(template_dir())), autoescape=True
    )
    macro = getattr(
        environment.get_template(MAP_PLAYBACK.template).module, MAP_PLAYBACK.macro
    )
    words = {name: name for name in PLAYBACK_WORD_IDS} | {
        "kilometres": "{count} km",
        "minutes": "{count} min",
    }
    track = _track([(_at(0), 0.0, 0.0), (_at(1), 0.0, 0.01), (_at(60), 0.0, 0.5)])
    html = str(
        macro(
            "d",
            "Day",
            words,
            [("<u>", "<b>One</b>")],
            "/day",
            "<u>",
            "2026-01-01",
            track,
        )
    )
    assert "1.1 km" in html and "59 min" in html
    assert "<b>One</b>" not in html and "<script" not in html
    used = {n for v in re.findall(r'class="([^"]*)"', html) for n in v.split()}
    assert used <= MAP_PLAYBACK.classes
    assert "empty" in str(macro("d", "Day", words, [], "/day", None, None, _track([])))
