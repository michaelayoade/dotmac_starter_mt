"""Paystack transaction-list reconciliation through the engine-owned cursor."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Final

import httpx
from dotmac_integration.spi import PAGE_SIZE_CONFIG_KEY, InboundEvent, JobPollResult

API_HOST: Final = "api.paystack.co"
#: How far before a round's beginning the next round asks again.
AGAIN: Final = timedelta(days=3)


class PaystackPollError(RuntimeError):
    """Reconciliation could not produce a trustworthy complete page."""


def _timestamp(value: object, *, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise PaystackPollError(f"{label} is invalid")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise PaystackPollError(f"{label} is invalid") from None
    if parsed.tzinfo is None:
        raise PaystackPollError(f"{label} has no timezone")
    return value


def _moment(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _written(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


@dataclass(frozen=True, slots=True)
class _Place:
    page: int
    #: What the provider is asked from.
    from_: str
    #: When page 1 of this round was asked.
    began: str
    #: The "Read from" this round began with; "" where none was entered.
    start: str


def _place(cursor: str | None, start: str, now: datetime) -> _Place:
    """Where the list is. An old or unreadable place, or another date entered
    since, begins again at page 1; without a date, one hour back. A date
    taken away keeps the place."""
    began = _written(now)
    fresh = _Place(1, start or _written(now - timedelta(hours=1)), began, start)
    if cursor is None:
        return fresh
    try:
        held = json.loads(cursor)
        if set(held) != {"page", "from", "began", "start"}:
            return fresh
        page = held["page"]
        if type(page) is not int or page < 1 or (start and held["start"] != start):
            return fresh
        from_ = _timestamp(held["from"], label="cursor from")
        round_began = _timestamp(held["began"], label="cursor began")
    except (ValueError, TypeError, KeyError, PaystackPollError):
        return fresh
    return _Place(page, from_, began if page == 1 else round_began, start)


def _next_place(place: _Place, page_count: int) -> _Place:
    """The next page, or a new round from three days before this one began: a
    payment made earlier and paid later is still seen. Never before ``from``."""
    if place.page < page_count:
        return replace(place, page=place.page + 1)
    back = _moment(place.began) - AGAIN
    from_ = place.from_ if back <= _moment(place.from_) else _written(back)
    return replace(place, page=1, from_=from_)


@dataclass(frozen=True, slots=True)
class PaystackPollHandler:
    translate: object = field(repr=False)
    transport: httpx.BaseTransport | None = field(default=None, repr=False)
    timeout_seconds: float = 30.0
    now: Callable[[], datetime] = field(default=lambda: datetime.now(UTC), repr=False)

    def poll(
        self,
        cursor: str | None,
        *,
        config: dict[str, object],
        secrets: dict[str, str],
    ) -> tuple[tuple[InboundEvent, ...], str | None]:
        page = self.poll_job("transactions", cursor, config=config, secrets=secrets)
        return page.events, page.next_cursor

    def poll_job(
        self,
        job_key: str,  # one list here, whatever the polling job is called
        cursor: str | None,
        *,
        config: dict[str, object],
        secrets: dict[str, str],
    ) -> JobPollResult:
        start = config.get("reconcile_from") or ""
        page_size = config.get("page_size", 50)
        if not isinstance(start, str):
            raise PaystackPollError("reconcile_from is invalid")
        if start:
            _timestamp(start, label="reconcile_from")
        if (
            not isinstance(page_size, int)
            or isinstance(page_size, bool)
            or not 1 <= page_size <= 100
        ):
            raise PaystackPollError("page_size is invalid")
        # the list's own "Records per run", within the provider's limits
        asked = config.get(PAGE_SIZE_CONFIG_KEY)
        if type(asked) is int:
            page_size = min(max(asked, 1), 100)
        api_secret = secrets.get("api_secret_key")
        if not isinstance(api_secret, str) or not api_secret:
            raise PaystackPollError("required material is unavailable")
        place = _place(cursor, start, self.now())
        try:
            with httpx.Client(
                base_url=f"https://{API_HOST}",
                transport=self.transport,
                timeout=self.timeout_seconds,
                follow_redirects=False,
            ) as client:
                response = client.get(
                    "/transaction",
                    params={
                        "perPage": page_size,
                        "page": place.page,
                        "from": place.from_,
                    },
                    headers={"authorization": f"Bearer {api_secret}"},
                )
        except httpx.RequestError:
            raise PaystackPollError("provider_request_failed") from None
        if response.status_code >= 400:
            raise PaystackPollError(
                "authentication_rejected"
                if response.status_code in {401, 403}
                else "rate_limited"
                if response.status_code == 429
                else "provider_request_failed"
            )
        try:
            body = response.json()
        except ValueError:
            raise PaystackPollError("provider response is not JSON") from None
        if not isinstance(body, Mapping) or body.get("status") is not True:
            raise PaystackPollError("provider response status is invalid")
        data = body.get("data")
        meta = body.get("meta", {})
        if not isinstance(data, list) or not isinstance(meta, Mapping):
            raise PaystackPollError("provider response page is invalid")
        translate = self.translate
        events: list[InboundEvent] = []
        for item in data:
            if not isinstance(item, Mapping):
                raise PaystackPollError("provider transaction is not an object")
            event = translate(item)  # type: ignore[operator]
            event.payload["arrival_mode"] = "poll"
            event.payload["confirmation_evidence"] = "provider_api"
            events.append(event)
        page_count = meta.get("pageCount", place.page)
        if not isinstance(page_count, int) or isinstance(page_count, bool):
            raise PaystackPollError("provider page count is invalid")
        following = _next_place(place, page_count)
        next_cursor = json.dumps(
            {
                "page": following.page,
                "from": following.from_,
                "began": following.began,
                "start": following.start,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        return JobPollResult(tuple(events), next_cursor, following.page > 1)
