"""What Meta's adverts did, day by day, with the campaign, set and advert they
belong to. Reads only: no advert or budget is ever changed, and nothing about
customers goes back.

Asked at advert level (``/act_<account>/insights``), so the names come with the
figures. The last days are read again each time, because Meta restates them.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Final

import httpx
from dotmac_integration.reads import (
    ADVERTS_CAPABILITY,
    ADVERTS_LIST,
    advert_day,
    advert_entity,
    asked,
    number,
    refused,
    require_some,
    text,
    unusable,
)
from dotmac_integration.spi import InboundEvent, JobPollResult

ADVERTS_CAPABILITY_ID: Final = ADVERTS_CAPABILITY
DEFAULT_DAYS_BACK: Final = 7
_MOST_PAGES: Final = 50
_FIELDS: Final = (
    "ad_id,ad_name,adset_id,adset_name,campaign_id,campaign_name,"
    "impressions,clicks,spend,account_currency,date_start"
)


@dataclass(frozen=True, slots=True)
class MetaAdvertReads:
    host: str
    #: ``config, secrets -> (api version, ad account, token, timeout)``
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
        if job_key != ADVERTS_LIST:
            raise refused("unknown_list")
        version, account, token, timeout = self.opened(config, secrets)
        now = datetime.now(UTC)
        days = int(str(config.get("advert_days_back", DEFAULT_DAYS_BACK)))
        wanted: dict[str, str] = {
            "level": "ad",
            "time_increment": "1",
            "time_range": json.dumps(
                {
                    "since": (now - timedelta(days=days)).date().isoformat(),
                    "until": now.date().isoformat(),
                }
            ),
            "fields": _FIELDS,
            "limit": "200",
        }
        rows: list[Mapping[str, Any]] = []
        with httpx.Client(
            base_url=f"https://{self.host}/{version}",
            timeout=timeout,
            transport=self.transport,
            follow_redirects=False,
            headers={"authorization": f"Bearer {token}"},
        ) as client:
            params = dict(wanted)
            for _ in range(_MOST_PAGES):
                body = asked(client, "GET", f"/act_{account}/insights", params=params)
                found = body.get("data")
                if not isinstance(found, list):
                    raise unusable("answer_unusable")
                rows += found
                paging = body.get("paging") or {}
                after = text((paging.get("cursors") or {}).get("after"))
                if not paging.get("next") or not after:
                    break
                params = {**wanted, "after": after}
            else:
                raise unusable("too_many_pages")
        return JobPollResult(
            _events(rows, account, now.isoformat()),
            json.dumps({"read": now.date().isoformat()}),
            False,
        )


def _events(
    rows: list[Mapping[str, Any]], account: str, now: str
) -> tuple[InboundEvent, ...]:
    require_some(rows, ("impressions", "clicks", "spend"))
    found: dict[str, InboundEvent] = {}
    for row in rows:
        chain = (
            ("campaign", text(row.get("campaign_id")), row.get("campaign_name")),
            ("set", text(row.get("adset_id")), row.get("adset_name")),
            ("advert", text(row.get("ad_id")), row.get("ad_name")),
        )
        parent = ""
        for level, ref, name in chain:
            if not ref:
                continue
            one = advert_entity(
                platform="meta",
                account=account,
                ref=ref,
                level=level,
                name=text(name),
                parent_ref=parent,
                observed_at=now,
            )
            found[one.provider_event_id] = one
            parent = ref
        ad, day = text(row.get("ad_id")), text(row.get("date_start"))
        if not (ad and day) or (row.get("spend") and not row.get("account_currency")):
            raise unusable("figure_incomplete")
        one = advert_day(
            platform="meta",
            account=account,
            ref=ad,
            level="advert",
            day=day,
            observed_at=now,
            seen=number(row.get("impressions")),
            clicks=number(row.get("clicks")),
            spend=text(row.get("spend")),
            currency=text(row.get("account_currency")),
        )
        found[one.provider_event_id] = one
    return tuple(found.values())
