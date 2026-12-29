"""A Google Business profile: its numbers by day and its reviews. Read only.

Google gives no person here to sell to: calls, visits and messages are counts
(the chat ended in July 2024). A number is never made into a lead. A person who
follows the profile's link arrives with the campaign's code on the web address.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any, Final

import httpx
from dotmac_integration.reads import (
    ADVERTS_CAPABILITY,
    ADVERTS_LIST,
    REVIEW_EVENT,
    REVIEWS_CAPABILITY,
    REVIEWS_LIST,
    advert_day,
    advert_entity,
    asked,
    cursor_invalid,
    number,
    refused,
    text,
    unusable,
)
from dotmac_integration.spi import (
    ACCOUNT,
    CapabilityDeclaration,
    Channel,
    ConnectorManifest,
    ConnectorMode,
    Diagnostic,
    EgressDeclaration,
    FleetTargetDeclaration,
    InboundEvent,
    JobPollResult,
    Leads,
    PollHandler,
    SpiRange,
)

from dotmac_connector_google.auth import REFRESH_TOKEN, SIGN_IN, TOKEN_HOST, signed_in

NUMBERS_HOST: Final = "businessprofileperformance.googleapis.com"
REVIEWS_HOST: Final = "mybusiness.googleapis.com"
DEFAULT_DAYS_BACK: Final = 7
DEFAULT_REVIEW_DAYS: Final = 30
_MOST_PAGES: Final = 50
_SEEN: Final = tuple(
    f"BUSINESS_IMPRESSIONS_{where}"
    for where in (
        "DESKTOP_MAPS",
        "DESKTOP_SEARCH",
        "MOBILE_MAPS",
        "MOBILE_SEARCH",
    )
)
_CLICKS: Final = "WEBSITE_CLICKS"
_OTHER: Final = {
    "CALL_CLICKS": "calls",
    "BUSINESS_DIRECTION_REQUESTS": "directions",
    "MESSAGING_CLICKS": "message_clicks",
    "BUSINESS_BOOKINGS": "bookings",
}
_STARS: Final = {"ONE": 1, "TWO": 2, "THREE": 3, "FOUR": 4, "FIVE": 5}
_CONFIG: Final[dict[str, object]] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "account_id": {"type": "string", "pattern": r"^[0-9]{1,32}$"},
        "location_id": {"type": "string", "pattern": r"^[0-9]{1,32}$"},
        "timeout_seconds": {"type": "number", "minimum": 1, "maximum": 60},
        "advert_days_back": {"type": "integer", "minimum": 1, "maximum": 90},
        "review_days_back": {"type": "integer", "minimum": 1, "maximum": 365},
    },
}

BUSINESS_MANIFEST: Final = ConnectorManifest(
    connector_key="google_business",
    version="0.1.0a1",
    spi_range=SpiRange.parse(">=1.8,<2.0"),
    capabilities=(
        CapabilityDeclaration(
            ADVERTS_CAPABILITY,
            {**_CONFIG, "required": ["location_id"]},
            modes=frozenset({ConnectorMode.POLL}),
        ),
        CapabilityDeclaration(
            REVIEWS_CAPABILITY,
            {**_CONFIG, "required": ["account_id", "location_id"]},
            modes=frozenset({ConnectorMode.POLL}),
        ),
    ),
    secret_bindings=SIGN_IN,
    egress=EgressDeclaration(hosts=(NUMBERS_HOST, REVIEWS_HOST, TOKEN_HOST)),
    fleet_targets=FleetTargetDeclaration(),
)


def _days(body: Mapping[str, Any]) -> dict[str, dict[str, int]]:
    """``day -> metric -> count``. Google documents that a value of nothing is
    left out; a metric it sends no days for stays unknown."""
    found: dict[str, dict[str, int]] = {}
    series_list = body.get("multiDailyMetricTimeSeries")
    if not isinstance(series_list, list):
        raise unusable("answer_unusable")
    for group in series_list:
        for series in group.get("dailyMetricTimeSeries") or ():
            metric = text(series.get("dailyMetric"))
            for row in (series.get("timeSeries") or {}).get("datedValues") or ():
                said = row.get("date") or {}
                try:
                    day = date(said["year"], said["month"], said["day"]).isoformat()
                except (KeyError, TypeError, ValueError):
                    raise unusable("figure_without_day") from None
                held = found.setdefault(day, {})
                held[metric] = held.get(metric, 0) + (number(row.get("value")) or 0)
    return found


@dataclass(frozen=True, slots=True)
class GoogleBusinessReads:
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
        if job_key not in (ADVERTS_LIST, REVIEWS_LIST):
            raise refused("unknown_list")
        location = text(config.get("location_id"))
        if not location.isdigit():
            raise refused("read_configuration_invalid")
        with httpx.Client(
            timeout=float(str(config.get("timeout_seconds") or 30)),
            transport=self.transport,
            follow_redirects=False,
        ) as client:
            client.headers.update(signed_in(client, secrets))
            if job_key == ADVERTS_LIST:
                return self._numbers(client, location, config)
            return self._reviews(client, location, cursor, config)

    def _numbers(
        self, client: httpx.Client, location: str, config: Mapping[str, object]
    ) -> JobPollResult:
        now = datetime.now(UTC)
        days = int(str(config.get("advert_days_back", DEFAULT_DAYS_BACK)))
        start, end = (now - timedelta(days=days)).date(), now.date()
        params: list[tuple[str, str]] = [
            ("dailyMetrics", name) for name in (*_SEEN, _CLICKS, *_OTHER)
        ]
        for word, value in (("start_date", start), ("end_date", end)):
            params += [
                (f"dailyRange.{word}.year", str(value.year)),
                (f"dailyRange.{word}.month", str(value.month)),
                (f"dailyRange.{word}.day", str(value.day)),
            ]
        body = asked(
            client,
            "GET",
            f"https://{NUMBERS_HOST}/v1/locations/{location}"
            ":fetchMultiDailyMetricsTimeSeries",
            params=params,  # type: ignore[arg-type]
        )
        observed = now.isoformat()
        events = [
            advert_entity(
                platform="google_business",
                account=location,
                ref=location,
                level="profile",
                name="Google Business profile",
                observed_at=observed,
            )
        ]
        for day, held in sorted(_days(body).items()):
            seen = [held[name] for name in _SEEN if name in held]
            events.append(
                advert_day(
                    platform="google_business",
                    account=location,
                    ref=location,
                    level="profile",
                    day=day,
                    observed_at=observed,
                    seen=sum(seen) if seen else None,
                    clicks=held.get(_CLICKS),
                    other={
                        said: held[name]
                        for name, said in _OTHER.items()
                        if name in held
                    },
                )
            )
        return JobPollResult(tuple(events), json.dumps({"read": end.isoformat()}))

    def _reviews(
        self,
        client: httpx.Client,
        location: str,
        cursor: str | None,
        config: Mapping[str, object],
    ) -> JobPollResult:
        account = text(config.get("account_id"))
        if not account.isdigit():
            raise refused("read_configuration_invalid")
        try:
            since = str(json.loads(cursor)["since"]) if cursor else ""
        except (ValueError, TypeError, KeyError):
            raise cursor_invalid() from None
        if not since:
            days = int(str(config.get("review_days_back", DEFAULT_REVIEW_DAYS)))
            since = f"{datetime.now(UTC) - timedelta(days=days):%Y-%m-%dT%H:%M:%SZ}"
        url = (
            f"https://{REVIEWS_HOST}/v4/accounts/{account}/locations/{location}/reviews"
        )
        newest = since
        events: list[InboundEvent] = []
        aside: list[str] = []
        params = {"pageSize": "50", "orderBy": "updateTime desc"}
        for _ in range(_MOST_PAGES):
            body = asked(client, "GET", url, params=params)
            rows = body.get("reviews") or []
            # none at all is said by saying nothing; anything else is not read
            unknown = set(body) - {"averageRating", "totalReviewCount", "reviews"}
            if "reviews" not in body and (body.get("totalReviewCount") or unknown):
                raise unusable("answer_unusable")
            if not isinstance(rows, list):
                raise unusable("answer_unusable")
            older = False
            for row in rows:
                identity, changed = (
                    text(row.get("reviewId")),
                    text(row.get("updateTime")),
                )
                # one odd review is put aside and named; the rest go on
                if not identity or not changed:
                    aside.append("review_without_id_unread")
                    continue
                if changed < since:
                    older = True
                    continue
                if text(row.get("starRating")) not in _STARS:
                    aside.append(f"review_{identity}_unread")
                    continue
                newest = max(newest, changed)
                events.append(
                    InboundEvent(
                        f"{identity}:{changed}",
                        REVIEW_EVENT,
                        {
                            "platform": "google_business",
                            "account": location,
                            "review_id": identity,
                            "stars": _STARS[text(row.get("starRating"))],
                            "text": text(row.get("comment")),
                            "author": text(
                                (row.get("reviewer") or {}).get("displayName")
                            ),
                            "created_at": text(row.get("createTime")),
                            "updated_at": changed,
                            "replied": bool(row.get("reviewReply")),
                        },
                    )
                )
            token = text(body.get("nextPageToken"))
            if older or not token:
                break
            params = {**params, "pageToken": token}
        else:
            raise unusable("too_many_pages")
        return JobPollResult(
            tuple(events), json.dumps({"since": newest}), unread=tuple(aside)
        )


@dataclass(frozen=True, slots=True)
class GoogleBusiness:
    manifest: ConnectorManifest = BUSINESS_MANIFEST
    historical_manifests: tuple[ConnectorManifest, ...] = ()
    modes: frozenset[ConnectorMode] = frozenset({ConnectorMode.POLL})
    channels: tuple[Channel, ...] = (
        Channel(
            "google_business_profile",
            "Google Business profile",
            ACCOUNT,
            sends=False,
            leads=Leads(person=False, reference="place"),
        ),
    )

    @property
    def lead_channels(self) -> Mapping[str, str]:
        return {"google_business_profile": ADVERTS_CAPABILITY}

    def poll_handler_for(self, capability_id: str) -> PollHandler:
        self.manifest.require_declares(capability_id)
        return GoogleBusinessReads()

    def validate_connection(
        self, *, config: dict[str, object], secrets: dict[str, object]
    ) -> tuple[Diagnostic, ...]:
        if not secrets.get(REFRESH_TOKEN):
            return (Diagnostic(ok=False, code="required_material_unavailable"),)
        return ()


BUSINESS: Final = GoogleBusiness()
