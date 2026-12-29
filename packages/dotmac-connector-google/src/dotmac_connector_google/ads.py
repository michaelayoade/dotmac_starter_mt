"""Google Ads: lead form leads that Google sends, and advert figures by day.

A lead is proved by the key set on the form (``google_key``). Google sends no
consent with it, and does not send a refused one again, so a lead that can't be
taken in is accepted here and waits in the app.

Figures are read per campaign and per advert in an ad group. Performance Max
campaigns hold no adverts of that kind: only their campaign figures are read,
and their record says so.
"""

from __future__ import annotations

import hmac
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, ClassVar, Final

import httpx
from dotmac_integration.reads import (
    ADVERTS_CAPABILITY,
    ADVERTS_LIST,
    LEADS_CAPABILITY,
    LEADS_CONTRACT_DIGEST,
    advert_day,
    advert_entity,
    asked,
    by_name,
    lead_event,
    number,
    refused,
    require_some,
    text,
    unusable,
)
from dotmac_integration.spi import (
    ACCOUNT,
    Acknowledgement,
    CapabilityDeclaration,
    Channel,
    ConnectorManifest,
    ConnectorMode,
    Diagnostic,
    EgressDeclaration,
    FleetTargetDeclaration,
    InboundEvent,
    IngressHandler,
    IngressRequest,
    JobPollResult,
    Leads,
    PollHandler,
    SecretBindingDeclaration,
    SpiRange,
)

from dotmac_connector_google.auth import SIGN_IN, TOKEN_HOST, signed_in

HOST: Final = "googleads.googleapis.com"
GOOGLE_KEY: Final = "google_key"
DEFAULT_DAYS_BACK: Final = 7
_MOST_PAGES: Final = 50
_QUERY: Final = (
    "SELECT segments.date, campaign.id, campaign.name, ad_group.id, "
    "ad_group.name, ad_group_ad.ad.id, ad_group_ad.ad.name, "
    "metrics.impressions, metrics.clicks, metrics.cost_micros, "
    "customer.currency_code, customer.time_zone FROM ad_group_ad "
    "WHERE segments.date BETWEEN '{since}' AND '{until}'"
)
#: Every campaign's own days, so that those without adverts of that kind are
#: counted too.
_CAMPAIGN_QUERY: Final = (
    "SELECT segments.date, campaign.id, campaign.name, "
    "campaign.advertising_channel_type, metrics.impressions, metrics.clicks, "
    "metrics.cost_micros, customer.currency_code, customer.time_zone "
    "FROM campaign WHERE segments.date BETWEEN '{since}' AND '{until}'"
)
_NO_ADVERTS: Final = "PERFORMANCE_MAX"
_CONFIG: Final[dict[str, object]] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "customer_id": {"type": "string", "pattern": r"^[0-9]{6,12}$"},
        "login_customer_id": {"type": "string", "pattern": r"^[0-9]{6,12}$"},
        "api_version": {"type": "string", "pattern": r"^v[0-9]{1,3}$"},
        "timeout_seconds": {"type": "number", "minimum": 1, "maximum": 60},
        "advert_days_back": {"type": "integer", "minimum": 1, "maximum": 90},
    },
}

ADS_MANIFEST: Final = ConnectorManifest(
    connector_key="google_ads",
    version="0.1.0a1",
    spi_range=SpiRange.parse(">=1.8,<2.0"),
    capabilities=(
        CapabilityDeclaration(
            LEADS_CAPABILITY,
            _CONFIG,
            modes=frozenset({ConnectorMode.INGRESS}),
            claims_contract_digest=LEADS_CONTRACT_DIGEST,
        ),
        CapabilityDeclaration(
            ADVERTS_CAPABILITY,
            {**_CONFIG, "required": ["customer_id", "api_version"]},
            modes=frozenset({ConnectorMode.POLL}),
        ),
    ),
    secret_bindings=(
        SecretBindingDeclaration(
            name=GOOGLE_KEY,
            required=False,
            description="The key set on the lead form, which Google sends back.",
        ),
        *SIGN_IN,
    ),
    egress=EgressDeclaration(hosts=(HOST, TOKEN_HOST)),
    fleet_targets=FleetTargetDeclaration(),
)


class GooglePayloadInvalid(ValueError):
    """What Google sent is not a lead."""


def _body(raw: bytes) -> Mapping[str, Any]:
    try:
        value = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise GooglePayloadInvalid("lead body is not JSON") from None
    if not isinstance(value, dict):
        raise GooglePayloadInvalid("lead body is not an object")
    return value


def lead_of(body: Mapping[str, Any]) -> dict[str, object]:
    """One Google lead in the shared shape. The key is left out."""
    answers, given = [], {}
    for row in body.get("user_column_data") or ():
        kind, said = text(row.get("column_id")), text(row.get("string_value"))
        if not kind:
            continue
        answers.append(
            {"field": kind, "label": text(row.get("column_name")), "values": [said]}
        )
        given[kind] = said
    return {
        "platform": "google_ads",
        "lead_id": text(body.get("lead_id")),
        "form_id": text(body.get("form_id")),
        "form_name": "",
        "campaign_id": text(body.get("campaign_id")),
        "advert_id": text(body.get("creative_id")),
        "submitted_at": text(body.get("lead_submit_time")),
        "test": body.get("is_test") is True,
        "person": {
            "name": given.get("FULL_NAME")
            or by_name([given.get("FIRST_NAME", ""), given.get("LAST_NAME", "")]),
            "email": given.get("EMAIL") or given.get("WORK_EMAIL", ""),
            "phone": given.get("PHONE_NUMBER")
            or given.get("PHONE_NUMBER_VERIFIED")
            or given.get("WORK_PHONE", ""),
        },
        "answers": answers,
        "consents": [],
    }


class GoogleLeadCalls:
    def challenge(
        self,
        request: IngressRequest,
        *,
        config: dict[str, object],
        secrets: dict[str, str],
    ) -> Acknowledgement | None:
        return None

    def verify(
        self,
        request: IngressRequest,
        *,
        config: dict[str, object],
        secrets: dict[str, str],
    ) -> bool:
        key = secrets.get(GOOGLE_KEY)
        if not key:
            return False
        try:
            said = _body(request.raw_body).get("google_key")
        except GooglePayloadInvalid:
            return False
        return isinstance(said, str) and hmac.compare_digest(
            said.encode(), key.encode()
        )

    def normalize(
        self, request: IngressRequest, *, config: dict[str, object]
    ) -> tuple[tuple[InboundEvent, ...], Acknowledgement | None]:
        event = lead_event(lead_of(_body(request.raw_body)))
        return (event,), Acknowledgement(body=b"{}", media_type="application/json")


def _money(micros: object) -> str:
    try:
        return str(Decimal(str(micros)) / 1_000_000)
    except InvalidOperation:
        return ""


def _events(
    rows: list[Mapping[str, Any]], account: str, now: str
) -> tuple[InboundEvent, ...]:
    """A row with an advert is that advert's day; one without, its campaign's."""
    found: dict[str, InboundEvent] = {}
    for row in rows:
        advert = (row.get("adGroupAd") or {}).get("ad") or {}
        group, campaign = row.get("adGroup") or {}, row.get("campaign") or {}
        customer = row.get("customer") or {}
        chain = [("campaign", campaign)]
        if "adGroupAd" in row:
            chain += [("set", group), ("advert", advert)]
        parent = ""
        for level, held in chain:
            if not (ref := text(held.get("id"))):
                raise unusable("row_without_id")
            kind = held.get("advertisingChannelType")
            if level != "campaign" or "adGroupAd" not in row:
                one = advert_entity(
                    platform="google_ads",
                    account=account,
                    ref=ref,
                    level=level,
                    name=text(held.get("name")),
                    parent_ref=parent,
                    coverage="No figures per advert" if kind == _NO_ADVERTS else "",
                    observed_at=now,
                )
                found[one.provider_event_id] = one
            parent = ref
        level, held = chain[-1]
        day = text((row.get("segments") or {}).get("date"))
        currency = text(customer.get("currencyCode"))
        if not day or not currency:
            raise unusable("figure_incomplete")
        metrics = row.get("metrics") or {}
        one = advert_day(
            platform="google_ads",
            account=account,
            ref=text(held.get("id")),
            level=level,
            day=day,
            timezone=text(customer.get("timeZone")),
            observed_at=now,
            seen=number(metrics.get("impressions")),
            clicks=number(metrics.get("clicks")),
            spend=_money(metrics.get("costMicros")),
            currency=currency,
        )
        found[one.provider_event_id] = one
    return tuple(found.values())


def _search(client: httpx.Client, url: str, query: str) -> list[Mapping[str, Any]]:
    rows: list[Mapping[str, Any]] = []
    body: dict[str, Any] = {"query": query}
    for _ in range(_MOST_PAGES):
        answer = asked(client, "POST", url, body=body)
        # an answer with no rows still names the fields it was asked for
        if "results" not in answer and "fieldMask" not in answer:
            raise unusable("answer_unusable")
        found = answer.get("results") or []
        if not isinstance(found, list):
            raise unusable("answer_unusable")
        rows += found
        if not (token := text(answer.get("nextPageToken"))):
            require_some(
                [row.get("metrics") or {} for row in rows],
                ("impressions", "clicks", "costMicros"),
            )
            return rows
        body = {"query": query, "pageToken": token}
    raise unusable("too_many_pages")


@dataclass(frozen=True, slots=True)
class GoogleAdvertReads:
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
        account = text(config.get("customer_id"))
        version = text(config.get("api_version"))
        if not account.isdigit() or not version:
            raise refused("read_configuration_invalid")
        now = datetime.now(UTC)
        days = int(str(config.get("advert_days_back", DEFAULT_DAYS_BACK)))
        span = {
            "since": (now - timedelta(days=days)).date().isoformat(),
            "until": now.date().isoformat(),
        }
        with httpx.Client(
            timeout=float(str(config.get("timeout_seconds") or 30)),
            transport=self.transport,
            follow_redirects=False,
        ) as client:
            headers = signed_in(client, secrets)
            if manager := text(config.get("login_customer_id")):
                headers["login-customer-id"] = manager
            client.headers.update(headers)
            url = f"https://{HOST}/{version}/customers/{account}/googleAds:search"
            campaigns = _search(client, url, _CAMPAIGN_QUERY.format(**span))
            adverts = _search(client, url, _QUERY.format(**span))
        return JobPollResult(
            _events([*campaigns, *adverts], account, now.isoformat()),
            json.dumps({"read": now.date().isoformat()}),
        )


@dataclass(frozen=True, slots=True)
class GoogleAds:
    #: Not settled by Google's pages; the connection's page says so. Try the
    #: form with Google's test lead: a wrong key shows on the connection.
    unconfirmed: ClassVar[tuple[str, ...]] = (
        "advert figures query",
        "campaign figures query",
    )
    manifest: ConnectorManifest = ADS_MANIFEST
    historical_manifests: tuple[ConnectorManifest, ...] = ()
    modes: frozenset[ConnectorMode] = frozenset(
        {ConnectorMode.INGRESS, ConnectorMode.POLL}
    )
    channels: tuple[Channel, ...] = (
        Channel(
            "google_lead_forms",
            "Google lead forms",
            ACCOUNT,
            sends=False,
            leads=Leads(
                person=True, fields=("name", "email", "phone"), reference="advert"
            ),
        ),
    )

    @property
    def lead_channels(self) -> Mapping[str, str]:
        return {"google_lead_forms": LEADS_CAPABILITY}

    def ingress_handler_for(self, capability_id: str) -> IngressHandler:
        self.manifest.require_declares(capability_id)
        if capability_id != LEADS_CAPABILITY:
            raise ValueError(f"{capability_id!r} is not an ingress capability")
        return GoogleLeadCalls()

    def poll_handler_for(self, capability_id: str) -> PollHandler:
        self.manifest.require_declares(capability_id)
        if capability_id != ADVERTS_CAPABILITY:
            raise ValueError(f"{capability_id!r} is not a polling capability")
        return GoogleAdvertReads()

    def validate_connection(
        self, *, config: dict[str, object], secrets: dict[str, object]
    ) -> tuple[Diagnostic, ...]:
        if not (secrets.get(GOOGLE_KEY) or secrets.get("refresh_token")):
            return (Diagnostic(ok=False, code="required_material_unavailable"),)
        return ()


ADS: Final = GoogleAds()
