"""A salary run is made from its list, and a correction from the payslip it
corrects. Whoever got no payslip is kept on the run."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from typing import Any
from uuid import UUID

from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ActionField, ListContext
from dotmac_kernel.money import registered_currency
from dotmac_kernel.web_surfaces import LocalizedText as T

from dotmac_payroll import pay, service
from dotmac_payroll.models import PayrollRun
from dotmac_payroll.records import Payslip

_REFUSALS = (
    service.PayrollNotFound,
    service.PayrollConflict,
    service.PayrollRuleViolation,
)


def _ask(name: str, label: str, kind: str = "text", **how: Any) -> ActionField:
    return ActionField(
        name, T(f"payroll.field.{name}", label), kind, required=True, **how
    )


_DAYS = (
    _ask("run_name", "Run", max_length=160),
    _ask("first_day_paid", "From", "date"),
    _ask("last_day_paid", "Until", "date"),
)
ASK = (*_DAYS, _ask("pay_currency", "Currency", max_length=3))
CORRECT_ASK = (*_DAYS, _ask("why", "Reason", "textarea"))


def _words(ctx: ListContext, values: Mapping[str, Any]) -> dict[str, Any]:
    try:
        first = date.fromisoformat(str(values["first_day_paid"]))
        last = date.fromisoformat(str(values["last_day_paid"]))
    except ValueError:
        raise ConflictError("Say the days.", code="blocked") from None
    return {
        "tenant_id": ctx.tenant_id,
        "actor": UUID(ctx.actor_id),
        "run_ref": str(values["run_name"]).strip(),
        "period_start": first,
        "period_end": last,
    }


def make(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    currency = registered_currency(str(values["pay_currency"]).strip().upper())
    if currency is None:
        raise ConflictError("Enter a currency code.", code="blocked")
    try:
        made = pay.propose_run(ctx.db, currency=currency, **_words(ctx, values))
    except _REFUSALS as exc:
        raise ConflictError(str(exc), code="blocked") from exc
    return made.run_id


def correct(ctx: ListContext, slip_id: UUID | str, values: Mapping[str, Any]) -> None:
    """A run for one person, in the corrected payslip's currency."""
    slip = ctx.db.get(Payslip, UUID(str(slip_id)))
    run = (
        None
        if slip is None or slip.tenant_id != ctx.tenant_id
        else ctx.db.get(PayrollRun, slip.run_id)
    )
    if slip is None or run is None:
        raise ConflictError("The payslip is not there.", code="blocked")
    currency = registered_currency(run.currency_code)
    if currency is None:
        raise ConflictError("Its currency is not known.", code="blocked")
    try:
        made = pay.propose_correction(
            ctx.db,
            payslip_id=slip.id,
            reason=str(values["why"]),
            currency=currency,
            **_words(ctx, values),
        )
    except _REFUSALS as exc:
        raise ConflictError(str(exc), code="blocked") from exc
    if not made.made:
        # Nothing to show a run for: say why instead of leaving an empty one.
        raise ConflictError(" ".join(why for _, why in made.refused), code="blocked")
