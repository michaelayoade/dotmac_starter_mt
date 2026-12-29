"""What connectors share when they read a platform: one way to ask, and the
shapes a lead, an advert and a day's figures arrive in, whatever the platform.

Nothing here names a provider. No error holds anything a platform said: an
answer can carry a person's words, so only a code goes on.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Final

import httpx
from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.web_surfaces import LocalizedText

from dotmac_integration.capability_registry import (
    CapabilityContract,
    CapabilityOwner,
)
from dotmac_integration.flows import FlowSpec
from dotmac_integration.spi import ASK_PERSON, STOP, TRY_AGAIN, InboundEvent

LEADS_CAPABILITY: Final = "leads.receive.v1"
#: The digest of the leads contract, the same in every application: what a lead
#: connector claims. A change of the lead schema changes it.
LEADS_CONTRACT_DIGEST: Final = (
    "56bae6e12c78c493b2d849774f07ca2c19a6de258c4b3e0e77c93181d0f3c5d3"
)
ADVERTS_CAPABILITY: Final = "adverts.read.v1"
REVIEWS_CAPABILITY: Final = "reviews.receive.v1"
LEADS_LIST: Final = "leads"
ADVERTS_LIST: Final = "adverts"
REVIEWS_LIST: Final = "reviews"
LEAD_EVENT: Final = "lead.received.v1"
ENTITY_EVENT: Final = "advert.entity.v1"
DAY_EVENT: Final = "advert.day.v1"
REVIEW_EVENT: Final = "review.received.v1"


#: ``Partner(code, apply)``; ``apply(db, record)`` keeps one advert record of
#: either kind. Offered by whoever keeps advert figures.
ADVERTS_POINT: Final = "integration.adverts"
_SAID: Final[Mapping[str, Any]] = {"type": "string", "minLength": 1}
#: Both kinds of record. A published schema is never edited: a change is a new
#: ``.vN`` id.
ADVERTS_SCHEMA: Final[dict[str, Any]] = {
    "type": "object",
    "required": ["platform", "account", "ref", "level", "observed_at"],
    "properties": {
        key: _SAID for key in ("platform", "account", "ref", "level", "observed_at")
    },
}


def adverts_contract(application: str) -> CapabilityContract:
    """What an app that keeps advert figures declares, among its capability
    contracts."""
    return CapabilityContract(
        capability_id=ADVERTS_CAPABILITY,
        owner=CapabilityOwner(application=application, module="media_observations"),
        summary="The adverts of a platform and their daily figures",
        observation_schema=ADVERTS_SCHEMA,
        keep_rejected=True,
    )


class NoReceiver(ValueError):
    """Nobody here keeps adverts: the record waits where it can be seen."""


def _keep_advert(db: Any, record: Any) -> None:
    try:
        entries = active_contributions(ADVERTS_POINT)
    except ContributionError:
        entries = ()
    if not entries:
        raise NoReceiver("no module here keeps adverts")
    for entry in entries:
        entry.target(db, record)  # type: ignore[attr-defined]


ADVERTS_FLOW: Final = FlowSpec(
    code="adverts_read",
    label=LocalizedText("integration.flow.adverts", "Adverts and their figures"),
    connector_key="",
    capability_id=ADVERTS_CAPABILITY,
    resource=ADVERTS_LIST,
    source_application="",
    apply=_keep_advert,
    record_kinds=(),
)


class ReadRefused(RuntimeError):
    """``code`` is a stable code; ``engine_outcome`` what the engine does."""

    engine_outcome: tuple[str, str] = (TRY_AGAIN, "connector_raised")

    def __init__(self, code: str, outcome: tuple[str, str] | None = None) -> None:
        self.code = code
        if outcome is not None:
            self.engine_outcome = outcome
        super().__init__(code)


def unusable(code: str) -> ReadRefused:
    return ReadRefused(code, (ASK_PERSON, "answer_unusable"))


def refused(code: str) -> ReadRefused:
    return ReadRefused(code, (STOP, "refused"))


def cursor_invalid() -> ReadRefused:
    return ReadRefused("cursor_invalid", (ASK_PERSON, "cursor_invalid"))


def text(value: object) -> str:
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    return value.strip() if isinstance(value, str) else ""


def asked(
    client: httpx.Client,
    method: str,
    url: str,
    *,
    params: Mapping[str, Any] | None = None,
    body: Mapping[str, Any] | None = None,
    form: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """One call, answered by an object."""
    try:
        response = client.request(method, url, params=params, json=body, data=form)
    except httpx.RequestError:
        raise ReadRefused("not_reached") from None
    if response.status_code == 429:
        raise ReadRefused("throttled", (TRY_AGAIN, "throttled"))
    if response.status_code in (401, 403):
        raise ReadRefused("access_refused", (STOP, "access_refused"))
    if response.status_code >= 500:
        raise ReadRefused("platform_failed")
    if response.status_code != 200:
        raise refused("refused")
    try:
        answer = response.json()
    except ValueError:
        answer = None
    if not isinstance(answer, dict):
        raise unusable("answer_unusable")
    return answer


def lead_event(lead: Mapping[str, object]) -> InboundEvent:
    """``lead`` in the shared shape; the platform's id keeps it from being
    taken twice."""
    identity = text(lead.get("lead_id"))
    if not identity:
        raise unusable("lead_without_id")
    return InboundEvent(identity, LEAD_EVENT, dict(lead))


def advert_entity(
    *,
    platform: str,
    account: str,
    ref: str,
    level: str,
    name: str = "",
    state: str = "",
    parent_ref: str = "",
    coverage: str = "",
    observed_at: str,
) -> InboundEvent:
    """A campaign, set, advert or profile. A new record only when something
    about it changed. ``coverage`` says what of its figures is not read; a page
    shows it beside them. Empty: nothing is missing."""
    content = {
        "platform": platform,
        "account": account,
        "ref": ref,
        "level": level,
        "name": name,
        "state": state,
        "parent_ref": parent_ref,
        "coverage": coverage,
    }
    return InboundEvent(
        f"e:{level}:{ref}",
        ENTITY_EVENT,
        {**content, "observed_at": observed_at},
        restated=True,
    )


def advert_day(
    *,
    platform: str,
    account: str,
    ref: str,
    level: str,
    day: str,
    observed_at: str,
    seen: int | None = None,
    clicks: int | None = None,
    spend: str = "",
    currency: str = "",
    timezone: str = "",
    other: Mapping[str, int] | None = None,
) -> InboundEvent:
    """One day's figures. A figure the platform didn't give stays ``None``. A
    restated day is a new record beside the old one."""
    content = {
        "platform": platform,
        "account": account,
        "ref": ref,
        "level": level,
        "day": day,
        "timezone": timezone,
        "seen": seen,
        "clicks": clicks,
        "spend": spend,
        "currency": currency,
        "other": dict(other or {}),
    }
    return InboundEvent(
        f"d:{level}:{ref}:{day}",
        DAY_EVENT,
        {**content, "observed_at": observed_at},
        restated=True,
    )


def require_some(rows: Sequence[Mapping[str, Any]], keys: Sequence[str]) -> None:
    """A reply whose rows hold none of the figures asked for is not one we
    understand: it must not pass as days without figures."""
    if rows and not any(key in row for row in rows for key in keys):
        raise unusable("figures_missing")


def number(value: object) -> int | None:
    try:
        return int(str(value))
    except ValueError:
        return None


def by_name(names: Sequence[str]) -> str:
    return " ".join(name for name in names if name)


__all__ = [
    "ADVERTS_CAPABILITY",
    "ADVERTS_FLOW",
    "ADVERTS_POINT",
    "ADVERTS_SCHEMA",
    "ADVERTS_LIST",
    "DAY_EVENT",
    "ENTITY_EVENT",
    "LEADS_CAPABILITY",
    "LEADS_LIST",
    "LEAD_EVENT",
    "REVIEWS_CAPABILITY",
    "REVIEWS_LIST",
    "REVIEW_EVENT",
    "NoReceiver",
    "ReadRefused",
    "advert_day",
    "advert_entity",
    "adverts_contract",
    "asked",
    "by_name",
    "cursor_invalid",
    "lead_event",
    "number",
    "refused",
    "require_some",
    "text",
    "unusable",
]
