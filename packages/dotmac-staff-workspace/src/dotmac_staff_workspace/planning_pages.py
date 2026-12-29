"""Draws a declared ``Planning`` page.

The records come through their own list, so what a person may see of them holds
here too. Planning and moving are the record's own actions: the page links to
their pages and saves nothing itself.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any
from urllib.parse import urlencode
from uuid import UUID
from zoneinfo import ZoneInfo

from dotmac_kernel.display import company_day, load_display
from dotmac_kernel.page_types import Planning
from dotmac_kernel.templating import render
from dotmac_kernel.web_deps import safe_next_url
from fastapi import Request
from fastapi.responses import Response

from dotmac_staff_workspace.list_routes import open_list
from dotmac_staff_workspace.page_common import asking, private
from dotmac_staff_workspace.web import not_available

#: The most records one read takes; past it the page says not all is shown.
LIMIT = 500


def _person(value: object) -> UUID | None:
    try:
        return UUID(str(value)) if value else None
    except ValueError:
        return None


def grid(
    cards: Iterable[tuple[UUID | None, date, Mapping[str, Any]]],
    people: Sequence[tuple[UUID, str, str]],
    away: Collection[tuple[UUID, date]],
    days: Sequence[date],
    by_team: bool,
    words: Mapping[str, str],
) -> list[dict[str, Any]]:
    """The rows of the table: the unassigned first, then each person or team in
    name order. Everybody who can be sent has a row, also with nothing in it."""
    names = {person: name for person, name, _team in people}
    teams: dict[UUID, list[str]] = {}
    for person, _name, team in people:
        teams.setdefault(person, []).append(team or words["planning_no_team"])

    def keys(person: UUID) -> list[tuple[str, str]]:
        if not by_team:
            return [(str(person), names.get(person, words["unknown"]))]
        return [(t, t) for t in teams.get(person, [words["planning_no_team"]])]

    rows: dict[str, dict[str, Any]] = {}

    def row(key: str, name: str) -> dict[str, Any]:
        return rows.setdefault(
            key,
            {"name": name, "cells": [{"cards": [], "away": []} for _ in days]},
        )

    unassigned = row("", words["planning_unassigned"])
    for person in names:
        for key, name in keys(person):
            cells = row(key, name)["cells"]
            for index, day in enumerate(days):
                if (person, day) in away:
                    cells[index]["away"].append(
                        f"{names[person]}: {words['planning_away']}"
                        if by_team
                        else words["planning_away"]
                    )
    for owner, day, card in cards:
        if day not in days:
            continue
        index = days.index(day)
        if owner is None:
            unassigned["cells"][index]["cards"].append(card)
            continue
        said = dict(card, person=names.get(owner, words["unknown"]) if by_team else "")
        for key, name in keys(owner):
            row(key, name)["cells"][index]["cards"].append(said)
    for found in rows.values():
        for cell in found["cells"]:
            cell["cards"].sort(key=lambda c: c["at"])
    rest = sorted(
        (found for key, found in rows.items() if key), key=lambda r: r["name"].lower()
    )
    return [unassigned, *rest]


def on_cards(
    people: Sequence[tuple[UUID, str, str]],
    cards: Iterable[tuple[UUID | None, date, Mapping[str, Any]]],
) -> list[tuple[UUID, str, str]]:
    """Those who get a row: who is on a card this reader sees, nobody else. A
    name or an empty row would otherwise tell of work they can't see."""
    seen = {owner for owner, _day, _card in cards}
    return [person for person in people if person[0] in seen]


def stretches(away: Collection[tuple[UUID, date]]) -> list[tuple[UUID, date, date]]:
    """Single days put together: ``(person, first, last)`` of each run."""
    found: list[tuple[UUID, date, date]] = []
    for person, day in sorted(away, key=lambda one: (str(one[0]), one[1])):
        if found and found[-1][0] == person and day - found[-1][2] == timedelta(1):
            found[-1] = (person, found[-1][1], day)
        else:
            found.append((person, day, day))
    return found


def bars(
    items: Sequence[Mapping[str, Any]],
    after: Mapping[str, Sequence[str]],
    first: date,
    last: date,
) -> list[dict[str, Any]]:
    """One line per record, by start: where its bar lies in the days shown (in
    percent), and what it depends on. A predecessor that isn't on the page is
    said without its name. ``early`` marks a start before one of them ends."""
    by_id = {str(item["id"]): item for item in items}
    days = (last - first).days + 1
    said = []
    for item in sorted(items, key=lambda i: (i["start"], i["title"])):
        end = max(item["end"] or item["start"], item["start"])
        begins = max((item["start"] - first).days, 0)
        ends = min((end - first).days + 1, days)
        needs = [str(one) for one in after.get(str(item["id"]), ())]
        said.append(
            {
                **item,
                "left": round(100 * begins / days, 2),
                "width": round(100 * max(ends - begins, 0) / days, 2),
                "after": [by_id[n]["title"] for n in needs if n in by_id],
                "unseen_after": any(n not in by_id for n in needs),
                "early": any(
                    n in by_id
                    and item["start"] < (by_id[n]["end"] or by_id[n]["start"])
                    for n in needs
                ),
            }
        )
    return said


def _day_of(value: object, zone: ZoneInfo) -> date | None:
    if isinstance(value, datetime):
        return value.astimezone(zone).date()
    return value if isinstance(value, date) else None


def covered(
    record: Mapping[str, Any], page: Planning, zone: ZoneInfo, days: Sequence[date]
) -> list[date]:
    """The days shown that a record lies on. One with a time lies on the day it
    starts; one of whole days lies on each day up to its end."""
    value = record.get(page.start)
    start = _day_of(value, zone)
    if start is None:
        return []
    whole = not isinstance(value, datetime)
    end = _day_of(record.get(page.end), zone) if page.end and whole else None
    last = max(end or start, start)
    return [day for day in days if start <= day <= last]


def _ids(opened: Any, filters: Mapping[str, str]) -> list[str]:
    query = opened.strict_query(list(filters.items()))
    return list(opened.spec.reader.ids(opened.ctx, query, limit=LIMIT + 1))


def _records(opened: Any, ids: Sequence[str]) -> Mapping[str, Mapping[str, Any]]:
    return opened.spec.reader.records(opened.ctx, ids) if ids else {}


def _card(
    opened: Any,
    page: Planning,
    record_id: str,
    record: Mapping[str, Any],
    here: str,
    zone: ZoneInfo,
) -> dict[str, Any]:
    said = [
        str(record[name]) for name in page.shown if record.get(name) not in (None, "")
    ]
    start = record.get(page.start)
    at = start.astimezone(zone) if isinstance(start, datetime) else None
    timed = at is not None
    if at is None and isinstance(start, date):  # a whole day, with no time
        at = datetime(start.year, start.month, start.day, tzinfo=zone)
    links = []
    for action in opened.spec.actions:
        if action.code not in page.actions or not opened.holds(action.permission):
            continue
        if action.when is not None and not action.when(opened.ctx):
            continue
        if not action.applies(record):
            continue
        version = record.get("version")
        if action.fields and not action.confirm:
            url = opened.links.form(action.code, record_id, version, next=here)
        else:
            url = opened.links.confirm(action.code, record_id, version)
            url += f"{'&' if '?' in url else '?'}{urlencode({'next': here})}"
        links.append({"label": opened.label(action.label), "url": url})
    return {
        "title": said[0] if said else record_id,
        "detail": said[1:],
        "href": safe_next_url(record.get("href"), default=""),
        "at": at or datetime.min.replace(tzinfo=UTC),
        "time": at.strftime("%H:%M") if at and timed else "",
        "dated": at is not None,
        "person": "",
        "actions": links,
    }


def get(request: Request, page: Planning, db: Any, tenant: Any, party: Any) -> Response:
    who = asking(request, db, tenant, party, page)
    if who is None:
        return not_available()
    opened = open_list(request, db, tenant, party, page.list_code)
    # without the list, only a page that shows colleagues' days has anything
    if opened is None and page.others is None:
        return not_available()
    shown = load_display(db, tenant.id)
    zone = shown.timezone
    today = company_day(db, tenant.id, datetime.now(UTC))
    asked = request.query_params
    over_time = bool(page.end) and asked.get("view") == "bars"
    spans = (31, 91) if over_time else (7, 1)
    span = next((n for n in spans if asked.get("days") == str(n)), spans[0])
    by_team = asked.get("by") == "team"
    try:
        first = date.fromisoformat(asked.get("from") or "")
        days = [first + timedelta(days=n) for n in range(span)]
    except (ValueError, OverflowError):
        first = today
        days = [first + timedelta(days=n) for n in range(span)]

    narrowed = {name: asked[name] for name in page.narrows if asked.get(name)}

    def address(**changes: object) -> str:
        params = {
            **narrowed,
            "from": first.isoformat(),
            "days": str(span),
            "by": "team" if by_team else "person",
            **({"view": "bars"} if over_time else {}),
            **{key: str(value) for key, value in changes.items()},
        }
        return f"{who.path}?{urlencode(params)}"

    here = address()
    gone: set[str] = set()
    span_of = f"{first.isoformat()}..{days[-1].isoformat()}"
    dated: list[str] = []
    waiting: list[str] = []
    records: Mapping[str, Mapping[str, Any]] = {}
    more = False
    if opened is not None:
        try:
            for filters in page.left_out:
                gone.update(_ids(opened, {**narrowed, **filters}))
                # asked for these days too: a long past of them can't crowd them out
                asked_for = {**narrowed, **filters, page.start: span_of}
                gone.update(_ids(opened, asked_for))
            dated = _ids(opened, {**narrowed, page.start: span_of})
            if page.end:  # also what began before and still runs
                running = {
                    **narrowed,
                    page.start: f"..{days[-1].isoformat()}",
                    page.end: f"{first.isoformat()}..",
                }
                dated = list(dict.fromkeys([*_ids(opened, running), *dated]))
            waiting = [
                i
                for filters in page.waiting
                for i in _ids(opened, {**narrowed, **filters})
            ]
        except ValueError:  # an address that names no such thing shows nothing wider
            return not_available()
        more = len(dated) > LIMIT or len(waiting) > LIMIT
        dated = [i for i in dated[:LIMIT] if i not in gone]
        waiting = [i for i in waiting[:LIMIT] if i not in gone]
        records = _records(opened, [*dated, *(i for i in waiting if i not in dated)])

    cards: list[tuple[UUID | None, date, Mapping[str, Any]]] = []
    for record_id in dated:
        record = records.get(record_id)
        if record is None:
            continue
        card = _card(opened, page, record_id, record, here, zone)
        if card["dated"]:
            owner = _person(record.get(page.who))
            cards += [(owner, day, card) for day in covered(record, page, zone, days)]
    pool = [
        _card(opened, page, i, records[i], here, zone)
        for i in waiting
        if i in records and not records[i].get(page.start)
    ]
    others: Collection[tuple[UUID, date]] = ()
    if page.others is not None:
        found = page.others(db, tenant.id, days[0], days[-1])
        # a day whose card is already shown says nothing twice
        others = set(found) - {(owner, day) for owner, day, _card in cards}
    if over_time:
        return _bars_page(
            request,
            page,
            db,
            tenant,
            who,
            shown,
            records,
            dated,
            first,
            days,
            address,
            more,
            others,
        )
    people = on_cards(
        page.people(db, tenant.id),
        [*cards, *((person, day, {}) for person, day in others)],
    )
    away: Collection[tuple[UUID, date]] = others
    if page.away is not None and people:
        ids = list(dict.fromkeys(person for person, _n, _t in people))
        away = {*others, *page.away(db, tenant.id, ids, days[0], days[-1])}
    heading = "planning_team" if by_team else "planning_person"
    columns = [{"key": "who", "label": who.words[heading], "priority": 1}]
    columns += [
        {"key": day.isoformat(), "label": _day(day, shown.date_format), "priority": 1}
        for day in days
    ]

    def step(n: int) -> str:
        try:
            return address(**{"from": (first + timedelta(days=n)).isoformat()})
        except OverflowError:
            return here

    choices: list[tuple[str, str, bool]] = [
        (who.words["planning_earlier"], step(-span), False),
        (who.words["planning_today"], address(**{"from": today.isoformat()}), False),
        (who.words["planning_later"], step(span), False),
        (who.words["planning_day"], address(days=1), span == 1),
        (who.words["planning_week"], address(days=7), span == 7),
        (who.words["planning_person"], address(by="person"), not by_team),
        (who.words["planning_team"], address(by="team"), by_team),
    ]
    if page.end:
        choices.append(
            (who.words["planning_bars"], address(view="bars", days=31), False)
        )
    return private(
        render(
            request,
            "staff_workspace/planning.html",
            {
                "title": who.label(page.title),
                "columns": columns,
                "rows": grid(cards, people, away, days, by_team, who.words),
                "waiting": pool,
                "choices": choices,
                "more": more,
                "words": who.words,
            },
        )
    )


def _bars_page(
    request: Request,
    page: Planning,
    db: Any,
    tenant: Any,
    who: Any,
    shown: Any,
    records: Mapping[str, Mapping[str, Any]],
    dated: Sequence[str],
    first: date,
    days: Sequence[date],
    address: Any,
    more: bool,
    others: Collection[tuple[UUID, date]],
) -> Response:
    """Bars over time, one line per record; on a phone it reads as a list."""
    zone = shown.timezone
    names = {str(k): name for k, name, _team in page.people(db, tenant.id)}
    items = []
    for record_id in dated:
        record = records.get(record_id)
        start = None if record is None else _day_of(record.get(page.start), zone)
        if record is None or start is None:
            continue
        title = next(
            (str(record[n]) for n in page.shown if record.get(n) not in (None, "")),
            record_id,
        )
        owner = _person(record.get(page.who))
        part = record.get(page.done) if page.done else None
        items.append(
            {
                "id": record_id,
                "title": title,
                "href": safe_next_url(record.get("href"), default=""),
                "person": names.get(str(owner), "") if owner else "",
                "start": start,
                "end": _day_of(record.get(page.end), zone),
                "done": None if part is None else max(0, min(100, int(part))),
            }
        )
    after: Mapping[str, Sequence[str]] = {}
    if page.after is not None and items:
        found = page.after(db, tenant.id, [UUID(str(i["id"])) for i in items])
        after = {str(k): [str(x) for x in v] for k, v in found.items()}
    # colleagues' days: a name and the days, no record and no link
    for person, begins, ends in stretches(others):
        if str(person) in names:
            items.append(
                {
                    "id": f"away:{person}:{begins.isoformat()}",
                    "title": f"{names[str(person)]}: {who.words['planning_away']}",
                    "href": "",
                    "person": "",
                    "start": begins,
                    "end": ends,
                    "done": None,
                }
            )
    lines = bars(items, after, days[0], days[-1])
    for line in lines:
        line["from_word"] = line["start"].strftime(shown.date_format)
        end = line["end"]
        line["to_word"] = end.strftime(shown.date_format) if end else ""
    step = len(days)
    choices = [
        (
            who.words["planning_earlier"],
            address(**{"from": _moved(first, -step)}),
            False,
        ),
        (who.words["planning_later"], address(**{"from": _moved(first, step)}), False),
        (who.words["planning_month"], address(days=31), step == 31),
        (who.words["planning_quarter"], address(days=91), step == 91),
        (who.words["planning_week"], address(view="people", days=7), False),
    ]
    return private(
        render(
            request,
            "staff_workspace/planning_bars.html",
            {
                "title": who.label(page.title),
                "lines": lines,
                "range": f"{_day(days[0], shown.date_format)} - "
                f"{_day(days[-1], shown.date_format)}",
                "choices": choices,
                "more": more,
                "words": who.words,
            },
        )
    )


def _moved(day: date, days: int) -> str:
    try:
        return (day + timedelta(days=days)).isoformat()
    except OverflowError:
        return day.isoformat()


def _day(day: date, pattern: str) -> str:
    return f"{day.strftime('%a')} {day.strftime(pattern)}"


def post(
    request: Request, page: Planning, db: Any, tenant: Any, party: Any, form: Any
) -> Response:
    """A planning page saves nothing."""
    return not_available()


__all__: list[str] = ["LIMIT", "get", "grid", "post"]
