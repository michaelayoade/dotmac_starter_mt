"""Flutterwave API v4 charge-list reconciliation."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Final

import httpx
from dotmac_integration.spi import PAGE_SIZE_CONFIG_KEY, InboundEvent

SANDBOX_HOST: Final = "developersandbox-api.flutterwave.com"
LIVE_HOST: Final = "f4bexperience.flutterwave.com"
IDENTITY_HOST: Final = "idp.flutterwave.com"
TOKEN_PATH: Final = "/realms/flutterwave/protocol/openid-connect/token"
#: How far before a round's beginning the next round asks again.
AGAIN: Final = timedelta(days=3)


class FlutterwavePollError(RuntimeError):
    """API v4 reconciliation could not produce a trustworthy complete page."""


def _timestamp(value: object, *, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise FlutterwavePollError(f"{label} is invalid")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise FlutterwavePollError(f"{label} is invalid") from None
    if parsed.tzinfo is None:
        raise FlutterwavePollError(f"{label} has no timezone")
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
    except (ValueError, TypeError, KeyError, FlutterwavePollError):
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
class FlutterwavePollHandler:
    translate: object = field(repr=False)
    transport: httpx.BaseTransport | None = field(default=None, repr=False)
    timeout_seconds: float = 30.0
    now: Callable[[], datetime] = field(default=lambda: datetime.now(UTC), repr=False)

    def _token(
        self,
        client: httpx.Client,
        client_id: str,
        client_secret: str,
    ) -> str:
        try:
            response = client.post(
                f"https://{IDENTITY_HOST}{TOKEN_PATH}",
                data={
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "grant_type": "client_credentials",
                },
            )
        except httpx.RequestError:
            raise FlutterwavePollError("provider_request_failed") from None
        if response.status_code >= 400:
            raise FlutterwavePollError("authentication_rejected")
        try:
            body = response.json()
        except ValueError:
            raise FlutterwavePollError("token response is not JSON") from None
        token = body.get("access_token") if isinstance(body, Mapping) else None
        if not isinstance(token, str) or not token:
            raise FlutterwavePollError("token response is invalid")
        return token

    def poll(
        self,
        cursor: str | None,
        *,
        config: dict[str, object],
        secrets: dict[str, str],
    ) -> tuple[tuple[InboundEvent, ...], str | None]:
        environment = config.get("environment")
        start = config.get("reconcile_from") or ""
        page_size = config.get("page_size", 20)
        if environment not in {"sandbox", "live"}:
            raise FlutterwavePollError("environment is required for polling")
        if not isinstance(start, str):
            raise FlutterwavePollError("reconcile_from is invalid")
        if start:
            _timestamp(start, label="reconcile_from")
        if (
            not isinstance(page_size, int)
            or isinstance(page_size, bool)
            or not 10 <= page_size <= 50
        ):
            raise FlutterwavePollError("page_size is invalid")
        # the list's own "Records per run", within the provider's limits
        asked = config.get(PAGE_SIZE_CONFIG_KEY)
        if type(asked) is int:
            page_size = min(max(asked, 10), 50)
        client_id = secrets.get("api_client_id")
        client_secret = secrets.get("api_client_secret")
        if not client_id or not client_secret:
            raise FlutterwavePollError("required material is unavailable")
        place = _place(cursor, start, self.now())
        host = LIVE_HOST if environment == "live" else SANDBOX_HOST
        try:
            with httpx.Client(
                transport=self.transport,
                timeout=self.timeout_seconds,
                follow_redirects=False,
            ) as client:
                token = self._token(client, client_id, client_secret)
                response = client.get(
                    f"https://{host}/charges",
                    params={
                        "page": place.page,
                        "size": page_size,
                        "from": place.from_,
                    },
                    headers={"authorization": f"Bearer {token}"},
                )
        except httpx.RequestError:
            raise FlutterwavePollError("provider_request_failed") from None
        if response.status_code >= 400:
            raise FlutterwavePollError(
                "authentication_rejected"
                if response.status_code in {401, 403}
                else "rate_limited"
                if response.status_code == 429
                else "provider_request_failed"
            )
        try:
            body = json.loads(response.content, parse_float=Decimal)
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise FlutterwavePollError("provider response is not JSON") from None
        if not isinstance(body, Mapping):
            raise FlutterwavePollError("provider response is not an object")
        data = body.get("data")
        meta = body.get("meta", {})
        if not isinstance(data, list) or not isinstance(meta, Mapping):
            raise FlutterwavePollError("provider response page is invalid")
        translate = self.translate
        events: list[InboundEvent] = []
        for item in data:
            if not isinstance(item, Mapping):
                raise FlutterwavePollError("provider charge is not an object")
            event = translate(item)  # type: ignore[operator]
            event.payload["arrival_mode"] = "poll"
            event.payload["confirmation_evidence"] = "provider_api"
            events.append(event)
        total_pages = meta.get("total_pages", place.page)
        if not isinstance(total_pages, int) or isinstance(total_pages, bool):
            raise FlutterwavePollError("provider page count is invalid")
        following = _next_place(place, total_pages)
        return tuple(events), json.dumps(
            {
                "page": following.page,
                "from": following.from_,
                "began": following.began,
                "start": following.start,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
