"""The company's default terms, on a list of their own.

The terms are dated versions, never changed: the list shows them and "Set
default terms" records the next one through billing's own command. It holds from
now on. Every term an account does not say for itself comes from the newest.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta
from typing import Any
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import Key, run_command
from dotmac_kernel.dataset_query import computed
from dotmac_kernel.doctype_resource import resource
from dotmac_kernel.lists import ActionField, ActionRefused, ListContext
from dotmac_kernel.record_kind import action
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import select

from dotmac_billing import models
from dotmac_billing.account_terms import RecordDefaultTermsV1
from dotmac_billing.errors import BillingError
from dotmac_billing.money_commands import BillingPorts, billing_commands

_RIGHT = "billing.terms.record_default"


def _word(code: str, english: str) -> LocalizedText:
    return LocalizedText(f"billing.default_terms.{code}", english)


_NOT_SAVED = _word("not_saved", "These terms could not be saved.")


def _set(ctx: ListContext, values: Mapping[str, Any]) -> UUID:
    # A question may not carry a field's name, so each is named for what it asks.
    # Terms never start before they are recorded: the moment is taken as they
    # are written (``from_now``), never before a wait.
    days = values.get("days_to_pay")
    command = RecordDefaultTermsV1(
        scope=TenantScope(ctx.tenant_id),
        effective_from=ctx.now,
        from_now=True,
        contract_type=values["customers_pay"],
        period=values["billed_each"],
        postpaid_billing_timing=values["invoiced_at"],
        postpaid_grace=timedelta(days=int(values["days_of_grace"])),
        payment_days=None if days is None else int(days),
        actor_ref=str(ctx.actor_id),
        reason=str(values["why"]),
    )
    try:
        made = run_command(
            ctx,
            billing_commands(BillingPorts())[_RIGHT],
            command,
            Key("form", ctx.key),
        )
    except BillingError:
        raise ActionRefused(_NOT_SAVED) from None
    return made.record_id


def _grace(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    model = models.BillingTermsDefaultsVersion
    rows = db.execute(
        select(model.id, model.postpaid_grace).where(
            model.tenant_id == scope.tenant_id, model.id.in_(ids)
        )
    )
    return {row_id: str(grace.days) for row_id, grace in rows}


def _options(*pairs: tuple[str, str]) -> tuple[tuple[str, LocalizedText], ...]:
    return tuple((value, _word(value, said)) for value, said in pairs)


DEFAULT_TERMS = resource(
    models.BillingTermsDefaultsVersion,
    changes=False,
    computed=(computed("grace_days", "Days of grace", _grace),),
    actions=(
        action(
            "set",
            _word("set", "Set default terms"),
            _RIGHT,
            _set,
            on="list",
            refusals=(_NOT_SAVED,),
            ask=(
                ActionField(
                    "customers_pay",
                    _word("contract_type", "Customers pay"),
                    "select",
                    required=True,
                    default="prepaid",
                    options=_options(
                        ("prepaid", "Before use (prepaid)"),
                        ("postpaid", "After use (postpaid)"),
                    ),
                ),
                ActionField(
                    "billed_each",
                    _word("period", "Period"),
                    "select",
                    required=True,
                    default="monthly",
                    options=_options(
                        ("daily", "Daily"),
                        ("monthly", "Monthly"),
                        ("quarterly", "Quarterly"),
                        ("annually", "Yearly"),
                    ),
                ),
                ActionField(
                    "invoiced_at",
                    _word("timing", "Pay after use: invoiced"),
                    "select",
                    required=True,
                    default="period_start",
                    options=_options(
                        ("period_start", "At the start of the period"),
                        ("period_end", "At the end of the period"),
                    ),
                ),
                ActionField(
                    "days_of_grace",
                    _word("grace", "Pay after use: days of grace"),
                    "number",
                    required=True,
                    default="0",
                    value_type="integer",
                    min_value=0,
                    max_value=365,
                ),
                ActionField(
                    "days_to_pay",
                    _word("payment_days", "Days to pay an invoice (empty: setting)"),
                    "number",
                    value_type="integer",
                    min_value=0,
                    max_value=365,
                ),
                ActionField(
                    "why",
                    _word("reason", "Why"),
                    required=True,
                    default="Set up",
                    max_length=255,
                ),
            ),
        ),
    ),
)
