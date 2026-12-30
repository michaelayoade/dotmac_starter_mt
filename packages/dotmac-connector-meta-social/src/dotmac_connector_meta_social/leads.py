"""Leads of a page's forms, read and put into the one shape every platform's lead
forms arrive in (``leads.receive.v1``). Reads only; nothing goes back to Meta.

The list is ``leads``. A lead carries a person's answers: no error here holds
anything Meta said, only a code.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Final

import httpx
from dotmac_integration.reads import (
    LEADS_CAPABILITY,
    LEADS_LIST,
    ReadRefused,
    asked,
    cursor_invalid,
    lead_event,
    refused,
    text,
    unusable,
)
from dotmac_integration.spi import InboundEvent, JobPollResult

LEADS_CAPABILITY_ID: Final = LEADS_CAPABILITY
DEFAULT_DAYS_BACK: Final = 7
_PAGE: Final = 100
#: More pages than this between two reads: nothing is moved on past them.
_MOST_PAGES: Final = 50
_DAY: Final = 86_400
#: Failures of the whole connection, not of one form.
_PASSING: Final = frozenset({"not_reached", "throttled"})
_FIELDS: Final = (
    "id,created_time,ad_id,campaign_id,form_id,field_data,custom_disclaimer_responses"
)


def _when(value: object) -> datetime:
    try:
        return datetime.strptime(text(value), "%Y-%m-%dT%H:%M:%S%z")
    except ValueError:
        raise unusable("lead_without_time") from None


def lead_of(item: Mapping[str, Any], form_name: str) -> dict[str, object]:
    """One Meta lead in the shared shape."""
    at = _when(item.get("created_time")).isoformat()
    answers = []
    given: dict[str, str] = {}
    for row in item.get("field_data") or ():
        name = text(row.get("name"))
        values = [text(one) for one in row.get("values") or () if text(one)]
        if not name:
            continue
        answers.append({"field": name, "label": "", "values": values})
        given[name] = " ".join(values)
    full = given.get("full_name") or " ".join(
        part for part in (given.get("first_name"), given.get("last_name")) if part
    )
    return {
        "platform": "meta",
        "lead_id": text(item.get("id")),
        "form_id": text(item.get("form_id")),
        "form_name": form_name,
        "campaign_id": text(item.get("campaign_id")),
        "advert_id": text(item.get("ad_id")),
        "submitted_at": at,
        # Meta's testing tool fills answers with "<test lead: ...>". Its pages
        # don't promise it (unconfirmed): an answer typed by hand is not marked.
        "test": any(
            value.startswith("<test lead:")
            for row in answers
            for value in row["values"]
        ),
        "person": {
            "name": full,
            "email": given.get("email", ""),
            "phone": given.get("phone_number", ""),
        },
        "answers": answers,
        # Meta keeps the words on the form, not on the lead: without them
        # nobody takes this as a yes.
        "consents": [
            {
                "key": text(row.get("checkbox_key")),
                "text": "",
                "given": row.get("is_checked") in (True, "true", "1"),
                "at": at,
            }
            for row in item.get("custom_disclaimer_responses") or ()
        ],
    }


def _all(client: httpx.Client, path: str, params: Mapping[str, str]) -> list[Any]:
    found: list[Any] = []
    wanted = dict(params)
    for _ in range(_MOST_PAGES):
        body = asked(client, "GET", path, params=wanted)
        rows = body.get("data")
        if not isinstance(rows, list):
            raise unusable("answer_unusable")
        found += rows
        paging = body.get("paging") or {}
        after = text((paging.get("cursors") or {}).get("after"))
        # The next page is asked by its mark: Meta's own link holds the token.
        if not paging.get("next") or not after:
            return found
        wanted = {**params, "after": after}
    raise unusable("too_many_pages")


@dataclass(frozen=True, slots=True)
class MetaLeadReads:
    """``plugin.poll_handler_for``: the list of new leads of one page."""

    host: str
    #: ``config, secrets -> (api version, page id, token, timeout)``
    opened: Any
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
        if job_key != LEADS_LIST:
            raise refused("unknown_list")
        version, page, token, timeout = self.opened(config, secrets)
        started = int(datetime.now(UTC).timestamp())
        try:
            held = json.loads(cursor) if cursor else {}
            since = int(held.get("since") or 0)
            behind = {str(k): int(v) for k, v in (held.get("behind") or {}).items()}
        except (ValueError, TypeError, KeyError, AttributeError):
            raise cursor_invalid() from None
        if not since:
            days = config.get("lead_days_back", DEFAULT_DAYS_BACK)
            since = started - int(days) * _DAY  # type: ignore[call-overload]
        events: list[InboundEvent] = []
        unread: dict[str, int] = {}
        aside: list[str] = []
        failure: ReadRefused | None = None
        read = 0
        with httpx.Client(
            base_url=f"https://{self.host}/{version}",
            timeout=timeout,
            transport=self.transport,
            follow_redirects=False,
            headers={"authorization": f"Bearer {token}"},
        ) as client:
            forms: Sequence[Any] = _all(
                client,
                f"/{page}/leadgen_forms",
                {"fields": "id,name", "limit": str(_PAGE)},
            )
            for form in forms:
                form_id = text(form.get("id"))
                if not form_id.isdigit():
                    continue
                after = behind.get(form_id, since)
                newer = json.dumps(
                    [
                        {
                            "field": "time_created",
                            "operator": "GREATER_THAN",
                            "value": after,
                        }
                    ]
                )
                try:
                    rows = _all(
                        client,
                        f"/{form_id}/leads",
                        {"fields": _FIELDS, "filtering": newer, "limit": str(_PAGE)},
                    )
                except ReadRefused as failed:
                    # one refused form never stops the others, and keeps its mark
                    if failed.code in _PASSING:
                        raise
                    unread[form_id], failure = after, failed
                    continue
                read += 1
                for item in rows:
                    try:
                        lead = lead_of(
                            {"form_id": form_id, **item}, text(form.get("name"))
                        )
                        events.append(lead_event(lead))
                    except ReadRefused:
                        # one odd lead is put aside and named; the rest go on
                        aside.append(f"lead_{text(item.get('id'))}_unread")
        if failure is not None and not read:
            raise failure
        # The last day is read again each time, so a lead that shows late is
        # still taken in; a double is known by its id.
        mark = {"since": started - _DAY, "behind": unread}
        return JobPollResult(
            tuple(events),
            json.dumps(mark),
            unread=(*(f"form_{form}_unread" for form in sorted(unread)), *aside),
        )
