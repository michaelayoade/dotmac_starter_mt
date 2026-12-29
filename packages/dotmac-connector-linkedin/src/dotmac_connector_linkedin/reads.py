"""LinkedIn read by schedule: the answers of lead forms, and what campaigns did
day by day. Reads only; nothing goes back to LinkedIn.

A lead names its form by number and its questions by number, so the form is read
too: it says what each question is and the words of each consent. Figures are
read per campaign (not per advert), in UTC, as LinkedIn counts them.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any, Final

import httpx
from dotmac_integration.reads import (
    ADVERTS_LIST,
    LEADS_LIST,
    ReadRefused,
    advert_day,
    advert_entity,
    asked,
    by_name,
    cursor_invalid,
    lead_event,
    number,
    refused,
    require_some,
    text,
    unusable,
)
from dotmac_integration.spi import InboundEvent, JobPollResult

HOST: Final = "api.linkedin.com"
ACCESS_TOKEN: Final = "access_token"  # nosec B105
DEFAULT_DAYS_BACK: Final = 7
_PAGE: Final = 100
_MOST_PAGES: Final = 50
_EMAILS: Final = ("EMAIL", "WORK_EMAIL")
_PHONES: Final = ("PHONE_NUMBER", "WORK_PHONE_NUMBER")


_DAY_AGAIN: Final = 86_400
#: Failures of the whole connection, not of one form.
_PASSING: Final = frozenset({"not_reached", "throttled"})


def _tail(urn: object) -> str:
    """The number at the end of ``urn:li:thing:123``."""
    return text(urn).rstrip(")").split(":")[-1].split(",")[0]


def _words(value: object) -> str:
    localized = (value or {}).get("localized") if isinstance(value, Mapping) else None
    return next((text(one) for one in (localized or {}).values()), "")


def _form_of(urn: object) -> str:
    """``urn:li:versionedLeadGenForm:(urn:li:leadGenForm:3162,1)``."""
    said = text(urn)
    mark = "leadGenForm:"
    return said.split(mark, 1)[1].split(",")[0].rstrip(")") if mark in said else ""


def lead_of(item: Mapping[str, Any], form: Mapping[str, Any]) -> dict[str, object]:
    """One form response in the shared shape."""
    try:
        at = datetime.fromtimestamp(int(item["submittedAt"]) / 1000, UTC).isoformat()
    except (KeyError, TypeError, ValueError, OverflowError):
        raise unusable("lead_without_time") from None
    content = form.get("content") or {}
    questions = {text(q.get("questionId")): q for q in content.get("questions") or ()}
    answers: list[dict[str, object]] = []
    given: dict[str, str] = {}
    response = item.get("formResponse")
    if not isinstance(response, Mapping):
        raise unusable("lead_without_answers")
    for row in response.get("answers") or ():
        question = questions.get(text(row.get("questionId"))) or {}
        details = row.get("answerDetails") or {}
        if not ("textQuestionAnswer" in details or "multipleChoiceAnswer" in details):
            raise unusable("answer_of_unknown_kind")
        said = text((details.get("textQuestionAnswer") or {}).get("answer"))
        chosen = (details.get("multipleChoiceAnswer") or {}).get("options") or ()
        values = [said] if said else [text(option) for option in chosen]
        name = text(question.get("name")) or text(row.get("questionId"))
        answers.append(
            {
                "field": name,
                "label": _words(question.get("question")),
                "values": values,
            }
        )
        if kind := text(question.get("predefinedField")):
            given[kind] = " ".join(values)
    words = {
        text(one.get("id")): _words(one.get("consent"))
        for one in (content.get("legalInfo") or {}).get("consents") or ()
    }
    meta = (item.get("leadMetadata") or {}).get("sponsoredLeadMetadata") or {}
    creative = (item.get("associatedEntity") or {}).get("associatedCreative")
    return {
        "platform": "linkedin",
        "lead_id": text(item.get("id")),
        "form_id": _form_of(item.get("versionedLeadGenFormUrn")),
        "form_name": text(form.get("name")),
        "campaign_id": _tail(meta.get("campaign")),
        "advert_id": _tail(creative),
        "submitted_at": at,
        "test": item.get("testLead") is True,
        "person": {
            "name": by_name([given.get("FIRST_NAME", ""), given.get("LAST_NAME", "")]),
            "email": next((given[k] for k in _EMAILS if given.get(k)), ""),
            "phone": next((given[k] for k in _PHONES if given.get(k)), ""),
        },
        "answers": answers,
        "consents": [
            {
                "key": text(row.get("consentId")),
                "text": words.get(text(row.get("consentId")), ""),
                "given": row.get("accepted") is True,
                "at": at,
            }
            for row in response.get("consentResponses") or ()
        ],
    }


def _stretch(held: object) -> tuple[int, int]:
    """A form's unread stretch: ``from``, or ``[from, to]``; 0 is up to now."""
    if isinstance(held, list):
        return int(held[0]), int(held[1])
    return int(str(held)), 0


def _read_form(
    client: httpx.Client,
    form: str,
    forms: dict[str, Mapping[str, Any]],
    unread: set[str],
) -> None:
    try:
        forms[form] = asked(client, "GET", f"/leadForms/{form}")
    except ReadRefused as failed:
        if failed.code in _PASSING:
            raise
        unread.add(form)


def _elements(body: Mapping[str, Any]) -> list[Any]:
    found = body.get("elements")
    if not isinstance(found, list):
        raise unusable("answer_unusable")
    return found


@dataclass(frozen=True, slots=True)
class _Opened:
    account: str
    version: str
    token: str
    timeout: float


def _opened(config: Mapping[str, object], secrets: Mapping[str, str]) -> _Opened:
    account, version = (
        text(config.get("ad_account_id")),
        text(config.get("api_version")),
    )
    token = secrets.get(ACCESS_TOKEN) or ""
    if not account.isdigit() or not (len(version) == 6 and version.isdigit()):
        raise refused("read_configuration_invalid")
    if not token:
        raise refused("access_material_unavailable")
    timeout = float(str(config.get("timeout_seconds") or 30))
    return _Opened(account, version, token, timeout)


def _day(value: date) -> str:
    return f"(year:{value.year},month:{value.month},day:{value.day})"


@dataclass(frozen=True, slots=True)
class LinkedInReads:
    transport: httpx.BaseTransport | None = field(default=None, repr=False)

    def poll(
        self,
        cursor: str | None,
        *,
        config: dict[str, object],
        secrets: dict[str, str],
    ) -> tuple[tuple[InboundEvent, ...], str | None]:
        raise refused("job_key_required")

    def poll_job(
        self,
        job_key: str,
        cursor: str | None,
        *,
        config: dict[str, object],
        secrets: dict[str, str],
    ) -> JobPollResult:
        if job_key not in (LEADS_LIST, ADVERTS_LIST):
            raise refused("unknown_list")
        held = _opened(config, secrets)
        with httpx.Client(
            base_url=f"https://{HOST}/rest",
            timeout=held.timeout,
            transport=self.transport,
            follow_redirects=False,
            headers={
                "authorization": f"Bearer {held.token}",
                "linkedin-version": held.version,
                "x-restli-protocol-version": "2.0.0",
            },
        ) as client:
            if job_key == LEADS_LIST:
                return self._leads(client, held, cursor, config)
            return self._adverts(client, held, config)

    def _leads(
        self,
        client: httpx.Client,
        held: _Opened,
        cursor: str | None,
        config: Mapping[str, object],
    ) -> JobPollResult:
        now = datetime.now(UTC)
        try:
            held_mark = json.loads(cursor) if cursor else {}
            since = int(held_mark["since"]) if cursor else 0
            behind = {
                str(k): _stretch(v) for k, v in (held_mark.get("forms") or {}).items()
            }
        except (ValueError, TypeError, KeyError, AttributeError):
            raise cursor_invalid() from None
        if not since:
            days = int(str(config.get("lead_days_back", DEFAULT_DAYS_BACK)))
            since = int((now - timedelta(days=days)).timestamp() * 1000)
        until = int(now.timestamp() * 1000)
        forms: dict[str, Mapping[str, Any]] = {}
        unread: set[str] = set()
        aside: list[str] = []
        events = self._responses(client, held, since, until, forms, unread, aside)
        # A form that was refused is asked by itself from its own mark, so that
        # it never holds the others back.
        kept: dict[str, list[int]] = {}
        for form, (mark, end) in sorted(behind.items()):
            if form not in forms and form not in unread:
                _read_form(client, form, forms, unread)
            if form in unread:
                continue
            try:
                events += self._responses(
                    client,
                    held,
                    mark,
                    end or since,
                    forms,
                    unread,
                    aside,
                    only=form,
                )
            except ReadRefused as failed:
                if failed.code in _PASSING:
                    raise
                aside.append(f"form_{form}_older_leads_unread")
                # its end is kept too: the stretch never grows
                kept[form] = [mark, end or since]
        # The last day is read again each time, so a lead that shows late is
        # still taken in; a double is known by its id.
        still: dict[str, Any] = dict(kept)
        # a refused form is behind from its mark up to now: no end
        for form in unread:
            still[form] = behind.get(form, (since, 0))[0]
        return JobPollResult(
            tuple(events),
            json.dumps({"since": until - _DAY_AGAIN * 1000, "forms": still}),
            unread=(*(f"form_{form}_unread" for form in sorted(unread)), *aside),
        )

    def _responses(
        self,
        client: httpx.Client,
        held: _Opened,
        since: int,
        until: int,
        forms: dict[str, Mapping[str, Any]],
        unread: set[str],
        aside: list[str],
        *,
        only: str = "",
    ) -> list[InboundEvent]:
        owner = f"urn%3Ali%3AsponsoredAccount%3A{held.account}"
        query = (
            f"q=owner&owner=(sponsoredAccount:{owner})"
            "&leadType=(leadType:SPONSORED)&limitedToTestLeads=false"
            f"&submittedAtTimeRange=(start:{since},end:{until})&count={_PAGE}"
        )
        events: list[InboundEvent] = []
        for page in range(_MOST_PAGES):
            found = _elements(
                asked(client, "GET", f"/leadFormResponses?{query}&start={page * _PAGE}")
            )
            for item in found:
                form = _form_of(item.get("versionedLeadGenFormUrn"))
                if only and form != only:
                    continue
                if form.isdigit() and form not in forms and form not in unread:
                    _read_form(client, form, forms, unread)
                # one refused form never stops the others
                if form in unread:
                    continue
                try:
                    events.append(lead_event(lead_of(item, forms.get(form, {}))))
                except ReadRefused:
                    # one odd lead is put aside and named; the rest go on
                    aside.append(f"lead_{_tail(item.get('id'))}_unread")
            if len(found) < _PAGE:
                return events
        raise unusable("too_many_pages")

    def _adverts(
        self, client: httpx.Client, held: _Opened, config: Mapping[str, object]
    ) -> JobPollResult:
        now = datetime.now(UTC)
        days = int(str(config.get("advert_days_back", DEFAULT_DAYS_BACK)))
        account = f"urn%3Ali%3AsponsoredAccount%3A{held.account}"
        currency = text(
            asked(client, "GET", f"/adAccounts/{held.account}").get("currency")
        )
        if not currency:
            raise unusable("account_without_currency")
        events: list[InboundEvent] = []
        states = "ACTIVE,PAUSED,ARCHIVED,COMPLETED,CANCELED"
        listed = (
            f"/adAccounts/{held.account}/adCampaigns?q=search"
            f"&search=(status:(values:List({states})))&pageSize={_PAGE}"
        )
        url = listed
        for _ in range(_MOST_PAGES):
            body = asked(client, "GET", url)
            for row in _elements(body):
                if ref := text(row.get("id")):
                    events.append(
                        advert_entity(
                            platform="linkedin",
                            account=held.account,
                            ref=ref,
                            level="campaign",
                            name=text(row.get("name")),
                            state=text(row.get("status")),
                            coverage="Per campaign only",
                            observed_at=now.isoformat(),
                        )
                    )
            token = text((body.get("metadata") or {}).get("nextPageToken"))
            if not token:
                break
            url = f"{listed}&pageToken={token}"
        else:
            raise unusable("too_many_pages")
        start = (now - timedelta(days=days)).date()
        figures = asked(
            client,
            "GET",
            "/adAnalytics?q=analytics&pivot=CAMPAIGN&timeGranularity=DAILY"
            f"&dateRange=(start:{_day(start)},end:{_day(now.date())})"
            f"&accounts=List({account})"
            "&fields=dateRange,pivotValues,impressions,clicks,costInLocalCurrency",
        )
        rows = _elements(figures)
        require_some(rows, ("impressions", "clicks", "costInLocalCurrency"))
        for row in rows:
            ref = _tail(next(iter(row.get("pivotValues") or ()), ""))
            if not ref:
                raise unusable("figure_without_campaign")
            said = (row.get("dateRange") or {}).get("start") or {}
            try:
                day = date(said["year"], said["month"], said["day"]).isoformat()
            except (KeyError, TypeError, ValueError):
                raise unusable("figure_without_day") from None
            events.append(
                advert_day(
                    platform="linkedin",
                    account=held.account,
                    ref=ref,
                    level="campaign",
                    day=day,
                    timezone="UTC",
                    observed_at=now.isoformat(),
                    seen=number(row.get("impressions")),
                    clicks=number(row.get("clicks")),
                    spend=text(row.get("costInLocalCurrency")),
                    currency=currency,
                )
            )
        return JobPollResult(
            tuple(events), json.dumps({"read": now.date().isoformat()})
        )
