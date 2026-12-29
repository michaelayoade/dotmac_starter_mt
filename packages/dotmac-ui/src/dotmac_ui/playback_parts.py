"""One day of one thing's movement (``map_playback``): the port and the sums.

A host implements :class:`DayTrackSource` over whatever holds its positions;
this module knows nothing about where they come from or what moved. A fix is
``(at, lat, lng)``, or ``(at, lat, lng, until)`` when the source keeps one row
for a position repeated from ``at`` to ``until``.

A **gap** is a silence longer than ``gap_minutes`` after which the position is
farther away than ``radius_metres``: the line breaks there and nothing is
assumed in between. A **stop** is at least ``stop_minutes`` within
``radius_metres``. A **trip** is the movement between stops and gaps.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import date, datetime
from math import asin, cos, radians, sin, sqrt
from typing import Final, Protocol

from dotmac_ui.components import MAP_PLAYBACK

__all__ = [
    "MAP_PLAYBACK",
    "PLAYBACK_WORD_IDS",
    "DayTrackSource",
    "check_words",
    "day_track",
]

PLAYBACK_WORD_IDS: Final[tuple[str, ...]] = (
    "unit",
    "day",
    "show",
    "play",
    "pause",
    "time",
    "no_data",
    "no_background",
    "file_missing",
    "stopped",
    "moving",
    "trips",
    "stops",
    "gaps",
    "from_",
    "to",
    "distance",
    "duration",
    "kilometres",  # holds "{count}"
    "minutes",  # holds "{count}"
    "empty",
)


class DayTrackSource(Protocol):
    """The host's port, already limited to what the viewer may see."""

    def units(self) -> Sequence[tuple[str, str]]:
        """``(id, label)`` of everything whose day can be opened."""

    def fixes(self, unit_id: str, day: date) -> Iterable[Sequence[object]]:
        """The fixes of that day, in any order."""


def check_words(words: Mapping[str, str]) -> Mapping[str, str]:
    """Every word id must be declared and non-empty."""
    missing = [w for w in PLAYBACK_WORD_IDS if not str(words.get(w, "")).strip()]
    if missing:
        raise ValueError("undeclared playback words: " + ", ".join(missing))
    return words


def _metres(a: Sequence[float], b: Sequence[float]) -> float:
    lat1, lng1, lat2, lng2 = map(radians, (a[1], a[2], b[1], b[2]))
    h = (
        sin((lat2 - lat1) / 2) ** 2
        + cos(lat1) * cos(lat2) * sin((lng2 - lng1) / 2) ** 2
    )
    return 2 * 6_371_000 * asin(min(1.0, sqrt(h)))


def _clean(fixes: Iterable[Sequence[object]]) -> list[tuple[int, float, float, int]]:
    """Usable fixes in time order, as whole seconds: at, lat, lng, until."""
    found = []
    for fix in fixes:
        at, lat, lng = fix[0], fix[1], fix[2]
        if not isinstance(at, datetime) or at.tzinfo is None:
            continue
        if not all(
            isinstance(v, int | float) and not isinstance(v, bool) for v in (lat, lng)
        ):
            continue
        if not (-90 <= lat <= 90 and -180 <= lng <= 180):  # type: ignore[operator]
            continue
        start = int(at.timestamp())
        until = fix[3] if len(fix) > 3 else None
        end = start
        if isinstance(until, datetime) and until.tzinfo is not None:
            end = max(start, int(until.timestamp()))
        found.append((start, round(float(lat), 6), round(float(lng), 6), end))  # type: ignore[arg-type]
    return sorted(found)


def day_track(
    fixes: Iterable[Sequence[object]],
    *,
    format_time: Callable[[int], str],
    stop_minutes: int = 5,
    gap_minutes: int = 10,
    radius_metres: int = 50,
) -> dict[str, object]:
    """Positions, line parts, stops, trips and gaps of one day.

    ``format_time`` turns seconds since 1970 into the text the reader sees.
    """
    rows = _clean(fixes)
    count = len(rows)
    broken = [
        rows[i + 1][0] - rows[i][3] > gap_minutes * 60
        and _metres(rows[i], rows[i + 1]) > radius_metres
        for i in range(count - 1)
    ]

    stops = []
    i = 0
    while i < count:
        j = i
        while (
            j + 1 < count
            and not broken[j]
            and _metres(rows[i], rows[j + 1]) <= radius_metres
        ):
            j += 1
        if rows[j][3] - rows[i][0] >= stop_minutes * 60:
            stops.append((i, j))
            i = j + 1
        else:
            i += 1

    parts = []
    start = 0
    for index in range(count):
        if index == count - 1 or broken[index]:
            parts.append([start, index])
            start = index + 1

    # A trip runs from where one stop or gap ends to where the next begins.
    trips = []
    for first, last in parts:
        begin = first
        inside = [s for s in stops if first <= s[0] <= last]
        for stop_first, stop_last in [*inside, (last, last)]:
            if stop_first > begin:
                length = sum(
                    _metres(rows[k], rows[k + 1]) for k in range(begin, stop_first)
                )
                if length > radius_metres:
                    trips.append(
                        {
                            "i": begin,
                            "from": format_time(rows[begin][3]),
                            "to": format_time(rows[stop_first][0]),
                            "km": round(length / 1000, 1),
                        }
                    )
            begin = max(begin, stop_last)

    return {
        "positions": [
            [at, lat, lng] if until == at else [at, lat, lng, until]
            for at, lat, lng, until in rows
        ],
        "parts": parts,
        "stops": [
            {
                "i": a,
                "lat": rows[a][1],
                "lng": rows[a][2],
                "from": format_time(rows[a][0]),
                "to": format_time(rows[b][3]),
                "minutes": (rows[b][3] - rows[a][0]) // 60,
                "since": rows[a][0],
                "until": rows[b][3],
            }
            for a, b in stops
        ],
        "trips": trips,
        "gaps": [
            {
                "i": k,
                "from": format_time(rows[k][3]),
                "to": format_time(rows[k + 1][0]),
                "minutes": (rows[k + 1][0] - rows[k][3]) // 60,
            }
            for k in range(count - 1)
            if broken[k]
        ],
    }
