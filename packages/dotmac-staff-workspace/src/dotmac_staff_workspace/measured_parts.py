"""Draws a ``Measured`` part: one figure for each measure it names, with its number
of cases and its period, linking to the lines behind it.

Every figure is read with the person's own rights; one they may not have is
absent. What wasn't measured stays empty, never zero; an average or a share of
too few cases shows only their number.
"""

from __future__ import annotations

import logging
import re
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Final
from urllib.parse import urlencode

from dotmac_kernel.contributions import installed_datasets
from dotmac_kernel.datasets import STAFF, Viewer
from dotmac_kernel.display import company_zone
from dotmac_kernel.measures import (
    FEW_CASES_SETTING,
    Measure,
    MeasureRefused,
    may_read,
    may_read_team,
    measures,
    period_of,
    read,
    read_team,
)
from dotmac_kernel.page_types import Measured
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import resolve_value
from dotmac_kernel.waiting import my_team
from dotmac_kernel.web_surfaces import LocalizedText, qualified_route_name
from dotmac_kernel.wording import load_words
from starlette.routing import NoMatchFound

from dotmac_staff_workspace.home_figures import amount_text, figure_guard
from dotmac_staff_workspace.list_routes import open_list
from dotmac_staff_workspace.list_words import WordBook

_log = logging.getLogger(__name__)


def _word(key: str, text: str) -> LocalizedText:
    return LocalizedText(f"staff_workspace.measured.{key}", text)


_CASES: Final = _word("cases", "Cases")
_FEW: Final = _word("few", "Too few to say something")
_UNAVAILABLE: Final = _word("unavailable", "Unavailable")
_UNITS: Final = {
    "hours": _word("hours", "hours"),
    "minutes": _word("minutes", "minutes"),
    "days": _word("days", "days"),
}
_AS_OF: Final = _word("as_of", "As of")
_SINCE: Final = _word("since_yesterday", "since the day before")
WORDS: Final = (_CASES, _FEW, _UNAVAILABLE, _AS_OF, _SINCE, *_UNITS.values())


def _plain(number: Decimal) -> str:
    return f"{number.quantize(Decimal('0.1')).normalize():,f}"


def _text(measure: Measure, value: Decimal, currency: str, say: Any) -> str:
    if measure.unit == "money":
        return amount_text(currency, value)
    if measure.unit == "share":
        return f"{_plain(value * 100)}%"
    unit = _UNITS.get(measure.unit)
    return f"{_plain(value)} {say(unit)}" if unit else _plain(value)


def _signed(number: Any) -> str:
    return f"+{number}" if number > 0 else str(number)


def _changed(measure: Measure, now: Any, then: Any, say: Any) -> str:
    """How much and how many more (or fewer) than the day before, each currency
    by itself."""
    old = {one.currency: one.figure or 0 for one in then.amounts}
    new = {one.currency: one.figure or 0 for one in now.amounts}
    parts = []
    for currency in sorted({*old, *new}):
        more = Decimal(new.get(currency, 0)) - Decimal(old.get(currency, 0))
        sign = "-" if more < 0 else "+"
        parts.append(f"{sign}{_text(measure, abs(more), currency, say)}")
    parts.append(f"{say(_CASES)} {_signed(now.number - then.number)}")
    return ", ".join(parts)


def export_link(request: Any, viewer: Viewer, code: str, day: date) -> str:
    """The address of the report page of the data ``code`` as of ``day``, where
    Reporting is here and this person may export it; else empty."""
    data = next((d for d in installed_datasets() if d.code == code), None)
    right = None if data is None else data.export_permission
    if right is None or not viewer.holds(right):
        return ""
    facet = getattr(getattr(request.state, "surface_context", None), "facet", "")
    name = qualified_route_name(facet, "reporting", "staff", "report")
    try:
        path = request.url_for(name).path
    except NoMatchFound:
        return ""
    on = day.isoformat()
    return f"{path}?{urlencode({'ref': f'data:{code}', 'from': on, 'to': on})}"


def _age_order(part: Any) -> tuple[int, str, str]:
    """``31-60`` before ``90+``, whatever the bands are."""
    start = re.match(r"\d+", part.value)
    return (int(start.group()) if start else 0, part.value, part.currency)


def block(
    request: Any,
    db: Any,
    tenant: Any,
    party: Any,
    part: Measured,
    holds: Any,
) -> dict[str, Any] | None:
    book = WordBook(request.app.state.wording_registry, db, tenant.id, load_words)

    def say(word: LocalizedText) -> str:
        return book.text(word, "staff_workspace")

    viewer = Viewer(party.id, holds, STAFF, db=db)
    mine = part.whose == "mine"
    chosen = [
        m
        for m in measures()
        if (not part.measure or m.code == part.measure)
        and (
            may_read_team(m, viewer)
            if part.whose == "team"
            # a backlog is nobody's own: among one's figures for who may read it
            else may_read(m, viewer, own=mine and not (m.standing and not m.person))
        )
    ]
    if not chosen:
        return None
    zone = company_zone(db, tenant.id)
    typed = "..".join(request.query_params.get(name, "") for name in ("from", "to"))
    first, last = period_of(typed, datetime.now(zone).date(), part.span)
    domain, key = FEW_CASES_SETTING
    few = int(str(resolve_value(db, SettingDomain(domain), key, tenant_id=tenant.id)))
    opened = open_list(request, db, tenant, party, part.list_code)
    team = None
    if part.whose == "team":
        team = None if opened is None else my_team(opened.ctx)
        chosen = [
            m
            for m in chosen
            if team is not None
            and (team.led if m.person else m.team and team.led_teams)
        ]
        if not chosen:
            return None
    period = f"{first.isoformat()} - {last.isoformat()}"
    figures: list[dict[str, str]] = []
    for measure in chosen:
        href = ""
        if opened is not None:
            named = {
                "measure": measure.code,
                "whose": part.whose,
                "day": f"{first.isoformat()}..{last.isoformat()}",
            }
            href = f"{opened.page_path}?{urlencode(named)}"
        card = {"label": measure.label, "value": "", "cases": "", "href": href}
        before = None
        try:
            with figure_guard(db):
                asked = (db, tenant.id, viewer, measure.code)
                days = {"first": first, "last": last, "zone": zone}
                if team is None:
                    who = party.id if mine and measure.person else None
                    split = measure.split_by[0] if measure.standing else ""
                    found = read(*asked, **days, person_id=who, split=split)
                    if measure.standing:
                        day = last - timedelta(1)
                        before = read(
                            *asked, first=day, last=day, zone=zone, person_id=who
                        )
                else:
                    assert opened is not None
                    found = read_team(opened.ctx, viewer, measure.code, **days)
        except MeasureRefused as refused:
            words = str(refused)
            if refused.export and opened is not None:  # the list, to export
                link = export_link(request, viewer, refused.export, last)
                if link:
                    card["href"], words = link, f"{words}: export it"
                else:
                    card["href"] = ""
            figures.append({**card, "value": words, "period": period})
            continue
        except Exception:  # isolated: one figure never stops the others
            _log.warning("measure %s unavailable", measure.code, exc_info=True)
            figures.append({**card, "value": say(_UNAVAILABLE), "period": period})
            continue
        card["cases"] = f"{say(_CASES)}: {found.number}"
        exact = measure.operation in ("count", "sum")
        if not exact and 0 < found.number < few:
            card["value"] = say(_FEW)
        elif found.value is not None:
            card["value"] = _text(measure, found.value, found.currency, say)
        else:  # several currencies, never added together; or nothing measured
            card["value"] = ", ".join(
                _text(measure, one.figure, one.currency, say)
                for one in found.amounts
                if one.figure is not None
            )
        if before is None:
            figures.append({**card, "period": period})
            continue
        stands = f"{say(_AS_OF)} {last.isoformat()}"
        changed = _changed(measure, found, before, say)
        figures.append(
            {**card, "period": f"{stands}; {say(_SINCE)}: {changed}"},
        )
        figures += [
            {
                "label": f"{measure.label}: {part_.value}",
                "value": ""
                if part_.figure is None
                else _text(measure, part_.figure, part_.currency, say),
                "cases": f"{say(_CASES)}: {part_.number}",
                "href": href,
                "period": stands,
            }
            for part_ in sorted(found.parts, key=_age_order)
        ]
    return {"figures": figures, "from": first.isoformat(), "to": last.isoformat()}
