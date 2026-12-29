"""The pages that make and change plans and subscriptions.

Each is the module's own command: a plan version is published, a sale records
the contract and its first terms. The kernel draws the forms and asks the
rights."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_kernel.action_preview import confirm_worked
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.choice_says import ChoiceSays
from dotmac_kernel.commands import Key
from dotmac_kernel.contributions import (
    installed_datasets,
    partner,
    read_data,
)
from dotmac_kernel.dataset_query import computed
from dotmac_kernel.display import company_currency, company_day, settings_display
from dotmac_kernel.doctype_resource import resource
from dotmac_kernel.exceptions import DomainError, ForbiddenError
from dotmac_kernel.list_action import ActionForbidden
from dotmac_kernel.lists import (
    ActionField,
    ActionRefused,
    FieldErrors,
    ListContext,
    SaidRefusal,
    Worked,
)
from dotmac_kernel.models import Party
from dotmac_kernel.money import currency, listed_currencies
from dotmac_kernel.record_kind import action
from dotmac_kernel.settings_resolver import resolve_value
from dotmac_kernel.viewer_rights import rights_where_installed
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import func, or_, select

from dotmac_subscriptions.actions import (
    _registry,
    _take_over_allowed,
    _timer,
    billing_here,
    open_of,
    take_over,
    take_over_rows,
)
from dotmac_subscriptions.bill_on import (
    ALREADY_BILLED,
    CHOOSE,
    NOTHING_WAITS,
    bill_on,
    bill_on_preview,
)
from dotmac_subscriptions.cadence import (
    BillingCadence,
    CadenceAlignment,
    CollectionTiming,
    EndOfMonthRule,
    IntervalUnit,
    ProrationPolicy,
    RateBasis,
    period_containing,
)
from dotmac_subscriptions.charges import (
    BOUNCE_DEALT_EVENT,
    SALE_SOURCE,
    STOP_UNREACHED_EVENT,
    UNPAID_PERIOD_EVENT,
    VOIDED_UNANSWERED,
    _asked,
    _row_key,
    answer_unpaid,
    count_rule_for,
    counting_start,
    final_charges,
    line_state,
    newest_of_its_line,
    one_time_in,
    one_time_paid,
    read_charge,
    something_waits,
    unpaid_asked_again,
    unpaid_once,
)
from dotmac_subscriptions.commands import (
    ContractLineInput,
    OfferPriceInput,
    OfferPricingMode,
    PublishOfferVersionCommand,
    RecordSubscriptionContractVersionCommand,
    WithdrawOfferVersionCommand,
)
from dotmac_subscriptions.contract_end import contract_last_day
from dotmac_subscriptions.definitions import (
    BILL_ON_RIGHT,
    CANCEL,
    KEEP_ON_RIGHT,
    PLAN_PRICE,
    PLAN_WRITE,
    PRICE_APPLY_RUNNING,
    SAY_CHARGED_RIGHT,
    SUSPEND,
    TAKE_OVER_RIGHT,
    WRITE,
)
from dotmac_subscriptions.errors import SubscriptionError
from dotmac_subscriptions.handover import (
    REFUSALS as HANDOVER_REFUSALS,
)
from dotmac_subscriptions.handover import (
    hand_over,
    handover_preview,
    turn_first,
)
from dotmac_subscriptions.kept_on import never_stopped_for_money
from dotmac_subscriptions.models import (
    EndReason,
    Offer,
    OfferVersion,
    OfferVersionPrice,
    PlanFamily,
    PlanOnlyFor,
    PlanRegion,
    PriceChange,
    SubscriptionContract,
    SubscriptionContractLine,
    SubscriptionContractVersion,
    SubscriptionLineCharge,
)
from dotmac_subscriptions.money import (
    account_closed,
    accounts_of,
    charged_here,
    charging_from,
    made_here,
    prepaid_period_differs,
    stops_unheard,
)
from dotmac_subscriptions.next_hold import check_soon
from dotmac_subscriptions.open_to import (
    name_only_for,
    open_to_everybody,
    reseller_options,
)
from dotmac_subscriptions.price_changes import (
    PLANNED,
    Terms,
    moves,
    save,
    withdraw,
    withdraw_plan,
)
from dotmac_subscriptions.rows import (
    NOTHING_MORE_EVENT,
    ONE_TIME_EVENT,
    nothing_to_say,
    paid_ahead_row,
    said_row,
)
from dotmac_subscriptions.service import (
    _cadence_from,
    _stored_utc,
    line_input,
    publish_offer_version,
    record_contract_version,
    withdraw_offer_version,
)
from dotmac_subscriptions.settings import END_NOTICE_DAYS, END_NOTICE_ENFORCED
from dotmac_subscriptions.sold_in import Standing, refusal, standing
from dotmac_subscriptions.speeds import (
    gives_no_speed,
    lacks_speeds,
    needs_speeds,
)
from dotmac_subscriptions.statuses import (
    ENDED,
    CoverageCheck,
    PriceSource,
    SoldTo,
)
from dotmac_subscriptions.values import ExactAmount

CHARGE_MODEL = "subscriptions.recurring"
PLAN_SOURCE = "subscriptions.plan"
_PRICE_KEY = "per_period"


def _word(key: str, default: str) -> LocalizedText:
    return LocalizedText(f"subscriptions.{key}", default)


_REFUSED = _word("refused", "This can't be saved with these values")
_NOT_ALLOWED = _word("not_allowed", "This is not possible now")
_PLAN_PRICE = _word("agreed.plan_price", "This plan is sold at its own price only")
_SWITCHED_OFF = _word(
    "take_over.off", "Moving a service to another customer is switched off"
)
_NEXT_PERIOD_ONLY = _word(
    "agreed.next_period",
    "Billed ahead: begin with a period that is not invoiced yet",
)
_NEEDS_SPEEDS = _word("plan.speeds", "A plan of this kind says both its speeds")
_ONE_OF = _word("discount.one_of", "Give a percentage or an amount, one of them")
_TOO_MANY = _word("add_on.most", "The service has as many of these as it can")
_COMMITTED = _word(
    "plan.committed",
    "Say both committed speeds or neither, none above the plan's speed",
)
_OTHER_PERIOD = _word(
    "agreed.other_period", "The account pays ahead for another length of time"
)
_ADD_ON_ONE_TIME = _word("add_on.one_time", "An add-on has no one-time price")
_STILL_WAITING = _word(
    "account.waiting", "A charge of this service still waits for money"
)
_NONE_WAITING = _word("change.none_waiting", "No unpaid upgrade is waiting")
_NO_VAT = _word("vat.none", "No VAT")
_VAT_NOT_SEEN = _word("vat.not_seen", "You may not see the VAT categories")
_CATEGORIES: Final = "tax.category_code"
#: A setup table, read whole: a category has a line for each tax and each change.
_EVERY_LINE: Final = 100_000
_REFUSALS = (
    _ADD_ON_ONE_TIME,
    _STILL_WAITING,
    _OTHER_PERIOD,
    _NONE_WAITING,
    _REFUSED,
    _NOT_ALLOWED,
    _PLAN_PRICE,
    _SWITCHED_OFF,
    _NEEDS_SPEEDS,
    _COMMITTED,
    _ONE_OF,
    _TOO_MANY,
    _NEXT_PERIOD_ONLY,
)


def _ask(name: str, label: str, kind: str = "text", **more: Any) -> ActionField:
    return ActionField(name, _word(f"ask.{name}", label), kind, **more)


def _choices(*pairs: tuple[str, str]) -> tuple[tuple[str, LocalizedText], ...]:
    return tuple(
        (value, _word(f"choice.{value.replace(':', '_')}", word))
        for value, word in pairs
    )


_AMOUNT = _ask("amount", "Price", "number", required=True, value_type="decimal")


def _currencies(ctx: ListContext) -> tuple[tuple[str, str], ...]:
    """The listed currencies, the company's own first."""
    own = company_currency(ctx.db, ctx.tenant_id)
    codes = [unit.code for unit in listed_currencies()]
    if own in codes:
        codes.remove(own)
        codes.insert(0, own)
    return tuple((code, code) for code in codes)


def _chosen_currency(ctx: ListContext, values: Mapping[str, Any]) -> str:
    chosen = str(values.get("currency") or "") or company_currency(
        ctx.db, ctx.tenant_id
    )
    if not chosen:
        raise FieldErrors({"currency": _REFUSED})
    return chosen


def _vat_categories(ctx: ListContext) -> tuple[tuple[str, str], ...]:
    """The categories charging knows (``tax.category_code``), each once from
    the day it first carries a tax, and "exempt", which carries none."""
    none = ("exempt", _NO_VAT.default)
    if all(data.code != _CATEGORIES for data in installed_datasets()):
        return (none,)  # no tax here
    if not ctx.can(f"{_CATEGORIES}.read"):
        # a box nobody can fill: offered "No VAT" alone, it would be chosen
        return (("", _VAT_NOT_SEEN.default),)
    rows = read_data(ctx, _CATEGORIES, ("category", "starts_on"), limit=_EVERY_LINE)
    today = company_day(ctx.db, ctx.tenant_id, ctx.now)
    begun = dict.fromkeys(
        str(row["category"]) for row in rows if row["starts_on"] <= today
    )
    begun.pop(none[0], None)
    return (*((word, word) for word in begun), none)


# Left empty, the company's own currency.
_CURRENCY = _ask("currency", "Currency", "select", options=_currencies, from_file=True)
_SOLD_AS = _ask(
    "price_is",
    "Price is",
    "select",
    required=True,
    options=_choices(
        ("catalog_price", "The plan's price"),
        ("contract_price", "Agreed with each customer"),
    ),
)
# Asked once a plan has been on sale before.
_PRICE_WHO = _ask(
    "price_who",
    "Who gets this price",
    "select",
    options=_choices(
        ("new", "New sales only"),
        ("running", "Also running customers"),
    ),
)
_ON_SALE_FROM = _ask(
    "on_sale_from", "On sale from", "date", required=True, value_type="date"
)


def _published_prices(ctx: ListContext) -> tuple[tuple[str, str], ...]:
    rows = ctx.db.execute(
        select(OfferVersionPrice, OfferVersion, Offer)
        .join(OfferVersion, OfferVersion.id == OfferVersionPrice.offer_version_id)
        .join(Offer, Offer.id == OfferVersion.offer_id)
        .where(
            OfferVersionPrice.tenant_id == ctx.tenant_id,
            OfferVersion.tenant_id == ctx.tenant_id,
            OfferVersion.state == "published",
            Offer.is_add_on.is_(False),
        )
        .order_by(Offer.name, OfferVersion.version)
    ).all()
    return tuple(
        (
            str(price.id),
            f"{plan.name} v{version.version}: {price.amount.normalize():f} "
            f"{price.currency}",
        )
        for price, version, plan in rows
    )


def _midnight(ctx: ListContext, day: date) -> datetime:
    zone = settings_display(ctx.db, ctx.tenant_id).timezone
    return datetime.combine(day, time(), zone).astimezone(UTC)


def _money(amount: Any, code: str) -> ExactAmount:
    unit = currency(code.upper())
    return ExactAmount(Decimal(str(amount)), unit.code, unit.minor_units)


def _publish(
    ctx: ListContext,
    plan_id: UUID,
    code: str,
    name: str,
    number: int,
    values: Mapping[str, Any],
) -> None:
    publish_offer_version(
        ctx.db,
        PublishOfferVersionCommand(
            scope=TenantScope(ctx.tenant_id),
            offer_id=plan_id,
            offer_code=code,
            offer_name=name,
            charge_model_code=CHARGE_MODEL,
            pricing_mode=OfferPricingMode(str(values["price_is"])),
            version=number,
            prices=(
                OfferPriceInput(
                    price_key=_PRICE_KEY,
                    charge_model_code=CHARGE_MODEL,
                    unit_price=_money(values["amount"], _chosen_currency(ctx, values)),
                    quantity=Decimal(1),
                ),
            ),
            effective_from=_midnight(ctx, values["on_sale_from"]),
            effective_until=None,
            source_code=PLAN_SOURCE,
            source_id=uuid4(),
            source_version=1,
            command_id=uuid4(),
        ),
        registry=_registry(),
    )


def _say_speeds(ctx: ListContext, plan: Offer, values: Mapping[str, Any]) -> None:
    """The speeds of the version just published; a plan of a listed kind is
    not sold without them."""
    needed = needs_speeds(ctx.db, ctx.tenant_id, plan)
    down, up = (
        int(values[name]) if values.get(name) else None
        for name in ("down_kbps", "up_kbps")
    )
    if (needed and (down is None or up is None)) or any(
        speed is not None and speed < 1 for speed in (down, up)
    ):
        raise ActionRefused(_NEEDS_SPEEDS)
    least_down, least_up = (
        int(values[name]) if values.get(name) else None
        for name in ("committed_down_kbps", "committed_up_kbps")
    )
    if (least_down is None) != (least_up is None) or (
        least_down is not None
        and (
            down is None
            or up is None
            or not 1 <= least_down <= down
            or not 1 <= (least_up or 0) <= up
        )
    ):
        raise ActionRefused(_COMMITTED)
    version = ctx.db.scalars(
        select(OfferVersion)
        .where(
            OfferVersion.tenant_id == ctx.tenant_id, OfferVersion.offer_id == plan.id
        )
        .order_by(OfferVersion.version.desc())
        .limit(1)
    ).one()
    version.down_kbps, version.up_kbps = down, up
    version.committed_down_kbps, version.committed_up_kbps = least_down, least_up


def _say_one_time(
    ctx: ListContext, *, plan_id: UUID, values: Mapping[str, Any]
) -> None:
    """The one-time price of the version just published, and its VAT category;
    empty: none, and the service's category."""
    said = values.get("setup_price")
    category = str(values.get("own_tax_category") or "").strip()[:40]
    amount = Decimal(0) if said in (None, "") else Decimal(str(said))
    if amount < 0:
        raise ActionRefused(_REFUSED)
    plan = ctx.db.get(Offer, plan_id)
    if amount and plan is not None and plan.is_add_on:
        raise ActionRefused(_ADD_ON_ONE_TIME)
    version = ctx.db.scalars(
        select(OfferVersion)
        .where(
            OfferVersion.tenant_id == ctx.tenant_id, OfferVersion.offer_id == plan_id
        )
        .order_by(OfferVersion.version.desc())
        .limit(1)
    ).one()
    version.setup_price = amount or None
    version.tax_category = category or None


def _new_plan(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    if not ctx.can(PLAN_PRICE):
        raise ActionForbidden("new_plan")
    try:
        _publish(
            ctx,
            record_id,
            str(values["code"]),
            str(values["name"]),
            1,
            values,
        )
    except (SubscriptionError, DomainError, ValueError, ArithmeticError):
        raise ActionRefused(_REFUSED) from None
    plan = ctx.db.get(Offer, record_id)
    assert plan is not None
    plan.description = values.get("description")
    notice = values.get("notice_days")
    plan.notice_days = None if notice in (None, "") else int(notice)
    plan.unused_comes_back = bool(values.get("unused_comes_back", True))
    family = values.get("family_id")
    plan.family_id = None if not family else UUID(str(family))
    plan.sold_to = SoldTo(str(values.get("sold_to") or SoldTo.any.value))
    plan.coverage_check = CoverageCheck(
        str(values.get("coverage_check") or CoverageCheck.company_rule.value)
    )
    plan.downgrade_gives_back = bool(values.get("downgrade_gives_back", False))
    plan.never_stopped = bool(values.get("never_stopped", False))
    plan.is_add_on = bool(values.get("is_add_on", False))
    most = values.get("add_on_most")
    plan.add_on_most = None if most in (None, "") else int(most)
    ctx.db.flush()
    _say_speeds(ctx, plan, values)
    _say_one_time(ctx, plan_id=record_id, values=values)
    ctx.db.flush()
    return record_id


def _put_on_sale(ctx: ListContext, plan_id: UUID, values: Mapping[str, Any]) -> None:
    plan = ctx.db.scalars(
        select(Offer)
        .where(Offer.tenant_id == ctx.tenant_id, Offer.id == plan_id)
        .with_for_update()
    ).one_or_none()
    if plan is None:
        raise ActionRefused(_NOT_ALLOWED)
    highest = ctx.db.scalar(
        select(func.max(OfferVersion.version)).where(
            OfferVersion.tenant_id == ctx.tenant_id,
            OfferVersion.offer_id == plan_id,
        )
    )
    who = str(values.get("price_who") or "")
    if highest and who not in ("new", "running"):
        raise FieldErrors({"price_who": _REFUSED})
    terms, found = None, []
    if who == "running":
        if not ctx.can(PRICE_APPLY_RUNNING):
            raise ActionForbidden("put_on_sale")
        # a price agreed with each customer is nobody else's to change
        if str(values["price_is"]) == "catalog_price":
            terms = _terms(ctx, values)
            found = moves(ctx.db, ctx.tenant_id, plan, terms, ctx.now, lock=True)
    confirm_worked()
    try:
        _publish(ctx, plan_id, plan.code, plan.name, (highest or 0) + 1, values)
    except (SubscriptionError, DomainError, ValueError, ArithmeticError):
        raise ActionRefused(_REFUSED) from None
    _say_speeds(ctx, plan, values)
    _say_one_time(ctx, plan_id=plan_id, values=values)
    plan.status = "published"
    ctx.db.flush()
    if terms is not None:
        version = ctx.db.scalars(
            select(OfferVersion)
            .where(
                OfferVersion.tenant_id == ctx.tenant_id,
                OfferVersion.offer_id == plan_id,
            )
            .order_by(OfferVersion.version.desc())
            .limit(1)
        ).one()
        save(ctx.db, ctx.tenant_id, plan, version, found, terms)


def _only_for_customer(
    ctx: ListContext, plan_id: UUID, values: Mapping[str, Any]
) -> None:
    name_only_for(ctx, plan_id, customer_id=UUID(str(values["customer"])))


def _only_for_reseller(
    ctx: ListContext, plan_id: UUID, values: Mapping[str, Any]
) -> None:
    named = dict(reseller_options(ctx))
    chosen = str(values["reseller"])
    if chosen not in named:
        raise ActionRefused(_REFUSED)
    name_only_for(ctx, plan_id, reseller_id=UUID(chosen), reseller=named[chosen])


def _terms(ctx: ListContext, values: Mapping[str, Any]) -> Terms:
    money = _money(values["amount"], _chosen_currency(ctx, values))
    speeds = tuple(
        int(values[name]) if values.get(name) else None
        for name in ("down_kbps", "up_kbps", "committed_down_kbps", "committed_up_kbps")
    )
    said = values["on_sale_from"]
    return Terms(
        amount=money.amount,
        currency=money.currency,
        scale=money.scale,
        speeds=speeds,
        tax_category=str(values.get("own_tax_category") or "").strip()[:40],
        on_sale_from=said if isinstance(said, date) else date.fromisoformat(str(said)),
    )


def _price_preview(ctx: ListContext, plan_id: str, values: Mapping[str, Any]) -> Worked:
    """Who the new price would reach, and why anybody stays. Reads only."""
    plan = ctx.db.get(Offer, UUID(plan_id))
    wanted = str(values.get("price_who") or "") == "running"
    if (
        not wanted
        or not ctx.can(PRICE_APPLY_RUNNING)  # names running services
        or plan is None
        or plan.tenant_id != ctx.tenant_id
        or str(values.get("price_is")) != "catalog_price"
        or not all(values.get(name) for name in ("amount", "on_sale_from"))
    ):
        return Worked()
    terms = _terms(ctx, values)
    rows = tuple(
        (
            move.contract.service_number or move.contract.description or "",
            f"{move.line.unit_price.normalize():f}",
            "" if move.why else f"{terms.amount.normalize():f}",
            "" if move.why else f"{move.from_day:%d %B %Y}",
            move.why,
        )
        for move in moves(ctx.db, ctx.tenant_id, plan, terms, ctx.now)
    )
    return Worked(
        columns=("Service", "Price now", "New price", "From", "Stays because"),
        rows=rows,
    )


def _take_back_price(
    ctx: ListContext, plan_id: UUID, values: Mapping[str, Any]
) -> None:
    withdraw_plan(ctx.db, ctx.tenant_id, plan_id)


def _change_row(ctx: ListContext, record_id: UUID | str) -> PriceChange:
    row = ctx.db.scalar(
        select(PriceChange)
        .where(
            PriceChange.tenant_id == ctx.tenant_id,
            PriceChange.id == UUID(str(record_id)),
        )
        .with_for_update()
    )
    if row is None or row.state != PLANNED:
        raise ActionRefused(_NOT_ALLOWED)
    return row


def _told(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> None:
    row = _change_row(ctx, record_id)
    said = values["day"]
    on = said if isinstance(said, date) else date.fromisoformat(str(said))
    if not company_day(ctx.db, ctx.tenant_id, row.created_at) <= on:
        raise FieldErrors({"day": _REFUSED})
    if on > company_day(ctx.db, ctx.tenant_id, ctx.now):
        raise FieldErrors({"day": _REFUSED})
    row.told_on, row.told_how = on, str(values["how"]).strip()[:200]
    ctx.db.flush()


def _take_back_row(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> None:
    withdraw(ctx.db, _change_row(ctx, record_id), "taken back")
    ctx.db.flush()


def _waiting_change(row: Mapping[str, Any]) -> bool:
    return row.get("state") == PLANNED


def _open_to_everybody(
    ctx: ListContext, plan_id: UUID, values: Mapping[str, Any]
) -> None:
    open_to_everybody(ctx, plan_id)


def _stop_selling(
    ctx: ListContext, version_id: UUID, values: Mapping[str, Any]
) -> None:
    try:
        withdraw_offer_version(
            ctx.db,
            WithdrawOfferVersionCommand(
                scope=TenantScope(ctx.tenant_id),
                offer_version_id=version_id,
                reason=str(values["why"]),
                command_id=uuid4(),
                withdrawn_at=ctx.now,
            ),
        )
    except SubscriptionError:
        raise ActionRefused(_NOT_ALLOWED) from None


def _cadence(every: str, billed: str, zone: str) -> BillingCadence:
    unit, count = every.split(":")
    return BillingCadence(
        rate_basis=RateBasis.fixed_per_service_period,
        rate_unit=IntervalUnit(unit),
        rate_quantity=Decimal(1),
        service_interval_unit=IntervalUnit(unit),
        service_interval_count=int(count),
        invoice_interval_unit=IntervalUnit(unit),
        invoice_interval_count=int(count),
        collection_timing=CollectionTiming(billed),
        alignment=CadenceAlignment.contract_anniversary,
        timezone_name=zone,
        end_of_month_rule=EndOfMonthRule.clamp_to_month_end,
        proration_policy=ProrationPolicy.actual_calendar_days,
    )


def _new_subscription(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> UUID:
    """The service record under the id its number was given to, then the
    contract's first terms. It waits until activated or first invoiced."""
    db = ctx.db
    found = db.execute(
        select(OfferVersionPrice, OfferVersion, Offer)
        .join(OfferVersion, OfferVersion.id == OfferVersionPrice.offer_version_id)
        .join(Offer, Offer.id == OfferVersion.offer_id)
        .where(
            OfferVersionPrice.tenant_id == ctx.tenant_id,
            OfferVersionPrice.id == UUID(str(values["price"])),
        )
    ).one_or_none()
    if found is None:
        raise FieldErrors({"price": _REFUSED})
    price, version, plan = found
    if plan.is_add_on:
        raise FieldErrors({"price": _REFUSED})
    if lacks_speeds(db, ctx.tenant_id, plan, version):
        raise FieldErrors({"price": _NEEDS_SPEEDS})
    if not values.get("customer_id"):
        raise FieldErrors({"customer_id": _REFUSED})
    agreed = values.get("agreed_amount")
    if agreed is not None and version.pricing_mode == "catalog_price":
        raise FieldErrors({"agreed_amount": _PLAN_PRICE})
    if agreed is not None and not ctx.can(PLAN_PRICE):
        raise ActionForbidden("new_subscription")
    customer = UUID(str(values["customer_id"]))
    if said := refusal(db, ctx.tenant_id, plan.id, record_id, customer):
        raise FieldErrors({"price": _word("not_sold_there", said)})
    # Their one account in this currency; with none or several it is picked
    # afterwards.
    held = [
        account
        for account, code in accounts_of(db, ctx.tenant_id, customer)
        if code == price.currency
    ]
    usable = open_of(db, ctx.tenant_id, held)
    if usable is None:
        raise SaidRefusal(_CLOSED_ACCOUNT)
    held = usable
    billing_account = held[0] if len(held) == 1 else None
    zone = settings_display(db, ctx.tenant_id).timezone.key
    every = _cadence(str(values["invoice_every"]), str(values["billed"]), zone)
    if (
        billing_account is not None
        and not plan.never_stopped
        and _other_length(ctx, billing_account, every)
    ):
        raise FieldErrors({"invoice_every": _OTHER_PERIOD})
    db.add(
        SubscriptionContract(
            id=record_id,
            tenant_id=ctx.tenant_id,
            source_code=SALE_SOURCE,
            source_id=record_id,
            **made_here(),
            service_number=values["service_number"],
            customer_id=customer,
            billing_account_id=billing_account,
            description=values.get("description"),
            connection_kind=values.get("connection_kind"),
            setup_price=version.setup_price,
            notice_days=(
                plan.notice_days
                if plan.notice_days is not None
                else int(
                    str(
                        resolve_value(
                            db,
                            END_NOTICE_DAYS.domain,
                            END_NOTICE_DAYS.key,
                            tenant_id=ctx.tenant_id,
                        )
                    )
                )
            ),
        )
    )
    db.flush()
    catalogue = price.amount
    try:
        record_contract_version(
            db,
            RecordSubscriptionContractVersionCommand(
                scope=TenantScope(ctx.tenant_id),
                contract_id=record_id,
                source_code=SALE_SOURCE,
                source_id=record_id,
                source_version=1,
                starts_at=_midnight(ctx, values["starts_on"]),
                ends_at=None,
                currency=price.currency,
                cadence=_cadence(
                    str(values["invoice_every"]), str(values["billed"]), zone
                ),
                lines=(
                    ContractLineInput(
                        contract_line_key=None,
                        charge_model_code=price.charge_model_code,
                        source_code=SALE_SOURCE,
                        source_id=record_id,
                        source_version=1,
                        description=plan.name,
                        product_link_ref=str(plan.id),
                        quantity=Decimal(1),
                        unit_price=_money(
                            catalogue if agreed is None else agreed, price.currency
                        ),
                        offer_version_id=version.id,
                        offer_version=version.version,
                        price_key=(
                            price.price_key
                            if version.pricing_mode == "catalog_price"
                            else None
                        ),
                        price_source=(
                            PriceSource.plan_version
                            if agreed is None
                            else PriceSource.agreed
                        ),
                        tax_category=str(values["tax_category"]).strip(),
                        price_includes_tax=bool(values.get("price_includes_tax")),
                    ),
                ),
                actor=ctx.actor_id,
                reason="sale",
                recorded_at=ctx.now,
                command_id=uuid4(),
                correlation_id=uuid4(),
                idempotency_key=f"sale:{record_id}",
            ),
            registry=_registry(),
            timer=_timer(),
        )
    except (SubscriptionError, DomainError, ValueError, ArithmeticError):
        raise ActionRefused(_REFUSED) from None
    record = db.get(SubscriptionContract, record_id)
    assert record is not None
    record.count_rule = count_rule_for(db, ctx.tenant_id, record_id)
    db.flush()
    return record_id


def _stop_rule(ctx: ListContext, contract_id: UUID, values: Mapping[str, Any]) -> None:
    """This one service's own answer to "is it stopped for money"."""
    contract = ctx.db.scalars(
        select(SubscriptionContract)
        .where(
            SubscriptionContract.tenant_id == ctx.tenant_id,
            SubscriptionContract.id == contract_id,
        )
        .with_for_update()
    ).one_or_none()
    reason = str(values.get("why") or "").strip()
    wanted = str(values.get("rule") or "")
    if contract is None or not reason or wanted not in ("plan", "never", "usual"):
        raise ActionRefused(_NOT_ALLOWED)
    contract.never_stopped = None if wanted == "plan" else wanted == "never"
    contract.never_stopped_reason = reason[:255]
    ctx.db.flush()


def _from_an_unbilled_period(
    ctx: ListContext, current: Any, line: Any, day: date
) -> datetime:
    """When new terms may begin. Billed ahead of use, only with a period that
    has not been invoiced: a change inside one would charge days twice."""
    starts = _midnight(ctx, day)
    history = _asked(ctx.db, ctx.tenant_id, line.contract_line_key)
    if current.collection_timing != CollectionTiming.advance.value or (
        history
        and history[-1].period_index is None
        and (
            not said_row(history[-1])
            or paid_ahead_row(
                ctx.db,
                ctx.tenant_id,
                ctx.db.get(SubscriptionContract, current.contract_id),
                history[-1],
            )
        )
    ):
        return starts
    contract = ctx.db.get(SubscriptionContract, current.contract_id)
    _, period = period_containing(
        cadence=_cadence_from(current),
        contract_start=counting_start(contract, current),
        moment=starts + timedelta(days=1, seconds=-1),
    )
    billed = history[-1].ends_at if history else None
    if company_day(ctx.db, ctx.tenant_id, period.starts_at) != day or (
        billed is not None and period.starts_at < _stored_utc(billed)
    ):
        raise ActionRefused(_NEXT_PERIOD_ONLY)
    return period.starts_at


def _new_terms(
    ctx: ListContext,
    contract_id: UUID,
    day: date,
    why: str,
    act: str,
    change: Callable[
        [SubscriptionContractVersion, SubscriptionContractLine, Sequence[Any]],
        Sequence[ContractLineInput],
    ],
) -> None:
    """The same terms from ``day`` on, with what ``change`` makes of their
    lines. ``day`` is the first of a period of the service that is not invoiced
    yet, so no day is charged under both."""
    db = ctx.db
    current = db.scalars(
        select(SubscriptionContractVersion)
        .where(
            SubscriptionContractVersion.tenant_id == ctx.tenant_id,
            SubscriptionContractVersion.contract_id == contract_id,
            SubscriptionContractVersion.state == "effective",
        )
        .with_for_update()
    ).one_or_none()
    if current is None:
        raise ActionRefused(_NOT_ALLOWED)
    lines = db.scalars(
        select(SubscriptionContractLine)
        .where(
            SubscriptionContractLine.tenant_id == ctx.tenant_id,
            SubscriptionContractLine.contract_version_id == current.id,
        )
        .order_by(SubscriptionContractLine.contract_line_key)
    ).all()
    own = [line for line in lines if not line.add_on]
    # Which of several prices is meant has no question yet.
    if len(own) != 1:
        raise ActionRefused(_NOT_ALLOWED)
    wanted = tuple(change(current, own[0], lines))
    starts = _from_an_unbilled_period(ctx, current, own[0], day)
    ends = current.declared_ends_at
    try:
        record_contract_version(
            db,
            RecordSubscriptionContractVersionCommand(
                scope=TenantScope(ctx.tenant_id),
                contract_id=contract_id,
                source_code=current.source_code,
                source_id=current.source_id,
                source_version=current.source_version + 1,
                starts_at=starts,
                ends_at=None if ends is None else _stored_utc(ends),
                currency=current.currency,
                cadence=_cadence_from(current),
                lines=wanted,
                actor=ctx.actor_id,
                reason=why,
                recorded_at=ctx.now,
                command_id=uuid4(),
                correlation_id=uuid4(),
                idempotency_key=f"{act}:{contract_id}:{ctx.key}",
            ),
            registry=_registry(),
            timer=_timer(),
        )
    except (SubscriptionError, DomainError, ValueError, ArithmeticError):
        raise ActionRefused(_REFUSED) from None
    check_soon(db, ctx.tenant_id, contract_id)


def _others(
    lines: Sequence[Any], line: Any, changed: ContractLineInput
) -> tuple[ContractLineInput, ...]:
    """Every line as it is, ``line`` as ``changed``."""
    return tuple(changed if held is line else line_input(held) for held in lines)


def _agree_price(
    ctx: ListContext, contract_id: UUID, values: Mapping[str, Any]
) -> None:
    """New terms from a date with a price agreed with the customer; the database
    and the service refuse it for a plan sold at its own price."""

    def change(current: Any, line: Any, lines: Sequence[Any]) -> Any:
        sold = ctx.db.get(OfferVersion, line.offer_version_id)
        if sold is None or sold.pricing_mode == "catalog_price":
            raise ActionRefused(_PLAN_PRICE)
        agreed = line_input(
            line,
            unit_price=_money(values["amount"], line.currency),
            price_key=None,
            price_source=PriceSource.agreed,
            # an agreed price is the price: the discount before it ends
            discount_amount=Decimal(0),
            discount_periods=None,
            discount_until=None,
            discount_percent=None,
        )
        return _others(lines, line, agreed)

    _new_terms(
        ctx, contract_id, values["from_day"], str(values["why"]), "price", change
    )


def _give_discount(
    ctx: ListContext, contract_id: UUID, values: Mapping[str, Any]
) -> None:
    """A percentage or an amount off each period from a day, until a last day
    or always. The price itself stays."""
    percent, amount = values.get("percent"), values.get("discount_amount")
    until = values.get("until") or None
    if (percent in (None, "")) == (amount in (None, "")):
        raise ActionRefused(_ONE_OF)
    if until is not None and until < values["from_day"]:
        raise ActionRefused(_REFUSED)

    def change(current: Any, line: Any, lines: Sequence[Any]) -> Any:
        gross = line.unit_price * line.quantity
        if percent not in (None, ""):
            share = Decimal(str(percent))
            if not 0 < share <= 100:
                raise ActionRefused(_REFUSED)
            cent = Decimal(1).scaleb(-line.scale)
            off = (gross * share / 100).quantize(cent, ROUND_HALF_UP)
        else:
            off = Decimal(str(amount))
        if not 0 < off <= gross:
            raise ActionRefused(_REFUSED)
        given = line_input(
            line,
            discount_amount=off,
            discount_percent=(None if percent in (None, "") else Decimal(str(percent))),
            discount_periods=None,
            discount_until=until,
        )
        return _others(lines, line, given)

    _new_terms(
        ctx, contract_id, values["from_day"], str(values["why"]), "discount", change
    )


def _end_discount(
    ctx: ListContext, contract_id: UUID, values: Mapping[str, Any]
) -> None:
    def change(current: Any, line: Any, lines: Sequence[Any]) -> Any:
        if not line.discount_amount:
            raise ActionRefused(_NOT_ALLOWED)
        ended = line_input(
            line,
            discount_amount=Decimal(0),
            discount_periods=None,
            discount_until=None,
            discount_percent=None,
        )
        return _others(lines, line, ended)

    _new_terms(
        ctx, contract_id, values["from_day"], str(values["why"]), "discount", change
    )


def _family_of(ctx: ListContext, offer_version_id: UUID) -> UUID | None:
    return ctx.db.scalar(
        select(Offer.family_id)
        .join(OfferVersion, OfferVersion.offer_id == Offer.id)
        .where(Offer.tenant_id == ctx.tenant_id, OfferVersion.id == offer_version_id)
    )


def _terms_lines(ctx: ListContext, contract_id: UUID) -> Sequence[Any]:
    return ctx.db.scalars(
        select(SubscriptionContractLine)
        .join(
            SubscriptionContractVersion,
            SubscriptionContractVersion.id
            == SubscriptionContractLine.contract_version_id,
        )
        .where(
            SubscriptionContractVersion.tenant_id == ctx.tenant_id,
            SubscriptionContractVersion.contract_id == contract_id,
            SubscriptionContractVersion.state == "effective",
        )
    ).all()


def _add_on_prices(ctx: ListContext, contract_id: str) -> list[tuple[str, str]]:
    """The add-ons this service can take: of its plan's family, its currency."""
    lines = _terms_lines(ctx, UUID(contract_id))
    own = next((line for line in lines if not line.add_on), None)
    family = None if own is None else _family_of(ctx, own.offer_version_id)
    if own is None or family is None:
        return []
    rows = ctx.db.execute(
        select(OfferVersionPrice, OfferVersion, Offer)
        .join(OfferVersion, OfferVersion.id == OfferVersionPrice.offer_version_id)
        .join(Offer, Offer.id == OfferVersion.offer_id)
        .where(
            OfferVersionPrice.tenant_id == ctx.tenant_id,
            OfferVersionPrice.currency == own.currency,
            OfferVersion.state == "published",
            Offer.is_add_on.is_(True),
            Offer.family_id == family,
        )
        .order_by(Offer.name, OfferVersion.version)
    ).all()
    held = ctx.db.get(OfferVersion, own.offer_version_id)
    return [
        (
            str(price.id),
            f"{plan.name} v{version.version}: {price.amount.normalize():f} "
            f"{price.currency}"
            + (
                " (no more speed than the plan gives)"
                if held is not None and gives_no_speed(version, held)
                else ""
            ),
        )
        for price, version, plan in rows
    ]


def _held_add_ons(ctx: ListContext, contract_id: str) -> list[tuple[str, str]]:
    return [
        (
            str(line.contract_line_key),
            f"{line.description} x {line.quantity.normalize():f}",
        )
        for line in _terms_lines(ctx, UUID(contract_id))
        if line.add_on
    ]


def _add_add_on(ctx: ListContext, contract_id: UUID, values: Mapping[str, Any]) -> None:
    """Something on top of the service, from a day, at its own price; billed
    with the service's rhythm and VAT."""
    chosen = str(values["add_on"])
    if chosen not in dict(_add_on_prices(ctx, str(contract_id))):
        raise ActionRefused(_NOT_ALLOWED)
    price, version, plan = ctx.db.execute(
        select(OfferVersionPrice, OfferVersion, Offer)
        .join(OfferVersion, OfferVersion.id == OfferVersionPrice.offer_version_id)
        .join(Offer, Offer.id == OfferVersion.offer_id)
        .where(
            OfferVersionPrice.tenant_id == ctx.tenant_id,
            OfferVersionPrice.id == UUID(chosen),
        )
    ).one()
    quantity = Decimal(str(values.get("quantity") or 1))
    if quantity < 1 or quantity != int(quantity):
        raise ActionRefused(_REFUSED)

    def change(current: Any, line: Any, lines: Sequence[Any]) -> Any:
        held = sum(
            (
                other.quantity
                for other in lines
                if other.add_on and other.product_link_ref == str(plan.id)
            ),
            Decimal(0),
        )
        if held + quantity > (plan.add_on_most or 1):
            raise ActionRefused(_TOO_MANY)
        added = ContractLineInput(
            contract_line_key=None,
            charge_model_code=price.charge_model_code,
            source_code=line.source_code,
            source_id=uuid4(),
            source_version=1,
            description=plan.name[:255],
            product_link_ref=str(plan.id),
            quantity=quantity,
            unit_price=ExactAmount(price.amount, price.currency, price.scale),
            offer_version_id=version.id,
            offer_version=version.version,
            price_key=(
                price.price_key if version.pricing_mode == "catalog_price" else None
            ),
            price_source=PriceSource.plan_version,
            tax_category=version.tax_category or line.tax_category,
            price_includes_tax=line.price_includes_tax,
            add_on=True,
        )
        return (*(line_input(other) for other in lines), added)

    _new_terms(
        ctx, contract_id, values["from_day"], str(values["why"]), "add_on", change
    )


def _end_add_on(ctx: ListContext, contract_id: UUID, values: Mapping[str, Any]) -> None:
    chosen = str(values["add_on_held"])

    def change(current: Any, line: Any, lines: Sequence[Any]) -> Any:
        kept = [
            other
            for other in lines
            if not (other.add_on and str(other.contract_line_key) == chosen)
        ]
        if len(kept) == len(lines):
            raise ActionRefused(_NOT_ALLOWED)
        return tuple(line_input(other) for other in kept)

    _new_terms(
        ctx, contract_id, values["from_day"], str(values["why"]), "add_on_end", change
    )


def _one_time_choices(ctx: ListContext, contract_id: str) -> list[tuple[str, str]]:
    """What can become of the paid one-time price, with its amount."""
    contract = ctx.db.get(SubscriptionContract, UUID(contract_id))
    if (
        contract is None
        or contract.tenant_id != ctx.tenant_id
        or not one_time_paid(ctx.db, ctx.tenant_id, contract)
    ):
        return []
    held = one_time_in(ctx.db, ctx.tenant_id, contract)
    amount = f"{sum((part[2] for part in held), Decimal(0)):,.2f} before tax"
    return [
        ("give_back", f"Give back {amount} to the account as unused money"),
        ("keep", f"Keep {amount}: what it paid for was delivered"),
    ]


def _say_one_time_back(
    ctx: ListContext, contract_id: UUID, values: Mapping[str, Any]
) -> None:
    """Staff say what becomes of it; the unused-days run gives it back."""
    contract = ctx.db.scalar(
        select(SubscriptionContract)
        .where(
            SubscriptionContract.tenant_id == ctx.tenant_id,
            SubscriptionContract.id == contract_id,
        )
        .with_for_update()
    )
    chosen = str(values["what"])
    if (
        contract is None
        # what was given back stays given back
        or contract.setup_back is True
        or chosen not in dict(_one_time_choices(ctx, str(contract_id)))
    ):
        raise ActionRefused(_NOT_ALLOWED)
    contract.setup_back = chosen == "give_back"
    write_audit_event(
        ctx.db,
        tenant_id=ctx.tenant_id,
        actor_type="user",
        actor_id=str(ctx.actor_id),
        action=ONE_TIME_EVENT,
        entity_type="subscription",
        entity_id=str(contract_id),
        details={"one_time": chosen, "why": str(values.get("why") or "")},
    )
    ctx.db.flush()


def _has_ended(record: Mapping[str, Any]) -> bool:
    held = record.get("status")
    return str(getattr(held, "value", held)) in ENDED


def _nothing_more_works(
    ctx: ListContext, record_id: str, values: Mapping[str, Any]
) -> Worked:
    """What is left of an ended service, before nothing more is billed."""
    contract = ctx.db.get(SubscriptionContract, UUID(record_id))
    if (
        contract is None
        or contract.tenant_id != ctx.tenant_id
        or contract.billing_account_id is None
    ):
        return Worked()
    left: list[tuple[str, str]] = []
    charges = final_charges(
        ctx,
        contract.billing_account_id,
        saving=False,
        skipped=left,
        only=contract.id,
        named_apart=True,
    )

    def line(charge: Any, starts: datetime | None, ends: datetime | None) -> tuple:
        what = charge.description
        if starts is not None and ends is not None:
            first = company_day(ctx.db, ctx.tenant_id, starts)
            last = company_day(ctx.db, ctx.tenant_id, ends)
            what = f"{what}, {first} to {last}"
        return (what, f"{charge.price.currency.code} {charge.price.amount:,.2f}")

    rows = [line(charge, charge.starts_at, charge.ends_at) for charge in charges]
    found = {charge.key for charge in charges}
    # each period voided to be billed again, whatever its age (D-1937)
    for row in ctx.db.scalars(
        select(SubscriptionLineCharge)
        .where(
            SubscriptionLineCharge.tenant_id == ctx.tenant_id,
            SubscriptionLineCharge.contract_id == contract.id,
            SubscriptionLineCharge.ask_again.is_(True),
        )
        .order_by(SubscriptionLineCharge.due_at, SubscriptionLineCharge.number)
    ).all():
        charge = read_charge(ctx.db, ctx.tenant_id, _row_key(row))
        if charge is None:
            what = "A period to be billed again"
            if row.starts_at is not None and row.ends_at is not None:
                first = company_day(ctx.db, ctx.tenant_id, row.starts_at)
                last = company_day(ctx.db, ctx.tenant_id, row.ends_at)
                what = f"{what}, {first} to {last}"
            rows.append((what, "no amount can be read"))
        elif charge.key not in found:
            rows.append(
                line(
                    charge,
                    charge.starts_at or row.starts_at,
                    charge.ends_at or row.ends_at,
                )
            )
    rows += left
    return Worked(("", "Left unbilled"), tuple(rows))


def _say_nothing_more(
    ctx: ListContext, contract_id: UUID, values: Mapping[str, Any]
) -> None:
    """The rest of an ended service is left unbilled, by a person's word. What
    should be billed after all goes on an invoice by hand (D-1903)."""
    contract = ctx.db.scalar(
        select(SubscriptionContract)
        .where(
            SubscriptionContract.tenant_id == ctx.tenant_id,
            SubscriptionContract.id == contract_id,
        )
        .with_for_update()
    )
    why = str(values.get("why") or "").strip()
    if (
        contract is None
        or str(contract.status) not in ENDED
        or contract.nothing_more_at is not None
        or not why
    ):
        raise ActionRefused(_NOT_ALLOWED)
    confirm_worked()
    contract.nothing_more_at = ctx.now
    contract.nothing_more_by = UUID(ctx.actor_id)
    contract.nothing_more_why = why[:400]
    contract.end_owed = False
    contract.setup_let_go = True  # the one-time price too
    write_audit_event(
        ctx.db,
        tenant_id=ctx.tenant_id,
        actor_type="user",
        actor_id=str(ctx.actor_id),
        action=NOTHING_MORE_EVENT,
        entity_type="subscription",
        entity_id=str(contract_id),
        details={"why": why},
    )
    ctx.db.flush()


def _bounce_waits(contract: Any) -> bool:
    return contract.bounce_waits_since is not None


def _unpaid_choices(ctx: ListContext, contract_id: str) -> list[tuple[str, str]]:
    service = UUID(contract_id)
    if not (
        unpaid_asked_again(ctx.db, ctx.tenant_id, service)
        or unpaid_once(ctx.db, ctx.tenant_id, service)
    ):
        return []
    return [
        ("keep", "Keep asking for it: later money pays it"),
        ("stop", "Stop asking once ended: later money does not pay it"),
    ]


def _say_unpaid_period(
    ctx: ListContext, contract_id: UUID, values: Mapping[str, Any]
) -> None:
    contract = ctx.db.scalar(
        select(SubscriptionContract)
        .where(
            SubscriptionContract.tenant_id == ctx.tenant_id,
            SubscriptionContract.id == contract_id,
        )
        .with_for_update()
    )
    chosen = str(values["unpaid"])
    if contract is None or chosen not in dict(_unpaid_choices(ctx, str(contract_id))):
        raise ActionRefused(_NOT_ALLOWED)
    answer_unpaid(ctx.db, ctx.tenant_id, contract_id, chosen == "keep")
    if unpaid_once(ctx.db, ctx.tenant_id, contract_id):
        contract.once_stop = chosen == "stop"
    write_audit_event(
        ctx.db,
        tenant_id=ctx.tenant_id,
        actor_type="user",
        actor_id=str(ctx.actor_id),
        action=UNPAID_PERIOD_EVENT,
        entity_type="subscription",
        entity_id=str(contract_id),
        details={"unpaid_period": chosen, "why": str(values.get("why") or "")},
    )


def _dealt_choices(ctx: ListContext, contract_id: str) -> list[tuple[str, str]]:
    contract = ctx.db.get(SubscriptionContract, UUID(contract_id))
    if contract is None or contract.tenant_id != ctx.tenant_id:
        return []
    said = contract.bounce_words or "Money went back and its part is not known"
    return [
        (
            "dealt",
            f"{said}. Dealt with: I billed what is owed or let it go. Nothing "
            "more is asked by itself, and a service not yet installed no longer "
            "waits for this money.",
        ),
        ("leave", "Leave it on the list: nothing changes"),
    ]


def _say_bounce_dealt(
    ctx: ListContext, contract_id: UUID, values: Mapping[str, Any]
) -> None:
    contract = ctx.db.scalar(
        select(SubscriptionContract)
        .where(
            SubscriptionContract.tenant_id == ctx.tenant_id,
            SubscriptionContract.id == contract_id,
        )
        .with_for_update()
    )
    chosen = str(values["decision"])
    if (
        contract is None
        or contract.bounce_waits_since is None
        or chosen not in ("dealt", "leave")
    ):
        raise ActionRefused(_NOT_ALLOWED)
    if chosen == "leave":
        return
    contract.bounce_waits_since = None
    write_audit_event(
        ctx.db,
        tenant_id=ctx.tenant_id,
        actor_type="user",
        actor_id=str(ctx.actor_id),
        action=BOUNCE_DEALT_EVENT,
        entity_type="subscription",
        entity_id=str(contract_id),
        details={"why": str(values.get("why") or "")},
    )


def _unreached_rows(ctx: ListContext, contract_id: UUID) -> list[Any]:
    """Stops that wait because the customer was never reached: after money went
    back, or after the notice of an unpaid period."""
    newest = select(SubscriptionLineCharge).where(
        SubscriptionLineCharge.tenant_id == ctx.tenant_id,
        SubscriptionLineCharge.contract_id == contract_id,
        newest_of_its_line(),
    )
    found = list(
        ctx.db.scalars(
            newest.where(
                SubscriptionLineCharge.bounce_asked_at.is_not(None),
                SubscriptionLineCharge.bounce_told_at.is_(None),
                or_(
                    SubscriptionLineCharge.bounce_decided_at.is_(None),
                    SubscriptionLineCharge.bounce_decided_at
                    < SubscriptionLineCharge.bounce_asked_at,
                ),
            ).with_for_update()
        )
    )
    since = stops_unheard(ctx.db, ctx.tenant_id).get(str(contract_id))
    if since is not None:
        for row in ctx.db.scalars(
            newest.where(
                SubscriptionLineCharge.bounce_asked_at.is_(None),
                or_(
                    SubscriptionLineCharge.bounce_decided_at.is_(None),
                    SubscriptionLineCharge.bounce_decided_at < since,
                ),
            ).with_for_update()
        ):
            state = line_state(ctx.db, ctx.tenant_id, row)
            if state is not None and state.state == "waiting":
                found.append(row)
    return found


def _say_stop_unreached(
    ctx: ListContext, contract_id: UUID, values: Mapping[str, Any]
) -> None:
    rows = _unreached_rows(ctx, contract_id)
    if not rows:
        raise ActionRefused(_NOT_ALLOWED)
    for row in rows:
        row.bounce_decided_at = ctx.now
    write_audit_event(
        ctx.db,
        tenant_id=ctx.tenant_id,
        actor_type="user",
        actor_id=str(ctx.actor_id),
        action=STOP_UNREACHED_EVENT,
        entity_type="subscription",
        entity_id=str(contract_id),
        details={"why": str(values.get("why") or "")},
    )


def _own_accounts(ctx: ListContext, contract_id: str) -> list[tuple[str, str]]:
    """The accounts of the contract's customer, as ``(id, label)``."""
    contract = ctx.db.get(SubscriptionContract, UUID(contract_id))
    if (
        contract is None
        or contract.tenant_id != ctx.tenant_id
        or contract.customer_id is None
    ):
        return []
    kept_on = never_stopped_for_money(ctx.db, ctx.tenant_id, contract.id)
    return [
        (
            str(account),
            f"{code} {str(account)[:8]}"
            f"{'' if kept_on else _stopped_word(ctx, account)}",
        )
        for account, code in accounts_of(ctx.db, ctx.tenant_id, contract.customer_id)
    ]


#: Who stops an account for what it owes says so here, where that is composed.
STOPPED_ACCOUNTS_POINT: str = "subscriptions.stopped_accounts"


def _stopped_word(ctx: ListContext, account_id: UUID) -> str:
    """Said beside the account, before anything is moved to it."""
    found = partner(STOPPED_ACCOUNTS_POINT)
    if found is None or not found.stopped(ctx.db, ctx.tenant_id, account_id):
        return ""
    return " - this account is stopped: the service will be off"


def _customer_stopped(ctx: ListContext, customer_id: UUID) -> LocalizedText | None:
    """Said when the customer of a new subscription is chosen: the sale takes
    their account by itself, so nothing else would say it."""
    found = partner(STOPPED_ACCOUNTS_POINT)
    if found is None:
        return None
    held = [one for one, _ in accounts_of(ctx.db, ctx.tenant_id, customer_id)]
    if not any(
        found.stopped(ctx.db, ctx.tenant_id, one)
        for one in open_of(ctx.db, ctx.tenant_id, held) or ()
    ):
        return None
    return _word(
        "says.customer_stopped",
        "An account of this customer is stopped for non-payment: a service "
        "charged to it starts switched off",
    )


CUSTOMER_STOPPED: Final = ChoiceSays(
    "subscriptions.customer_stopped",
    "customers.customer",
    "billing.account.read",
    _customer_stopped,
    on=("subscriptions.subscription",),
)


class _OfRecord:
    """The box's choices: what ``found`` says for the record drawn."""

    def __init__(
        self,
        found: Callable[[ListContext, str], list[tuple[str, str]]],
        record_id: str = "",
    ) -> None:
        self._found = found
        self._record = record_id

    def __call__(self, ctx: ListContext) -> list[tuple[str, str]]:
        return self._found(ctx, self._record) if self._record else []

    def named(self, ctx: ListContext, values: Sequence[str]) -> list[tuple[str, str]]:
        return [item for item in self(ctx) if item[0] in values]

    def find(self, ctx: ListContext, words: str) -> list[tuple[str, str]]:
        return [item for item in self(ctx) if words.lower() in item[1].lower()]

    def more(self, ctx: ListContext) -> bool:
        return False

    def for_record(self, ctx: ListContext, record_id: str) -> _OfRecord:
        return _OfRecord(self._found, record_id)


def _other_length(ctx: ListContext, account_id: UUID, cadence: Any) -> bool:
    return prepaid_period_differs(
        ctx.db,
        ctx.tenant_id,
        account_id,
        cadence.invoice_interval_unit.value,
        cadence.invoice_interval_count,
        ctx.now,
    )


def _take_back(ctx: ListContext, contract_id: UUID, values: Mapping[str, Any]) -> None:
    # composed when asked: plan_change reads this module
    from dotmac_subscriptions.plan_change import take_back, waiting_upgrade

    if not waiting_upgrade(ctx.db, ctx.tenant_id, contract_id):
        raise ActionRefused(_NONE_WAITING)
    try:
        take_back(
            ctx.db,
            ctx.tenant_id,
            contract_id,
            actor=ctx.actor_id,
            why=str(values["why"]),
        )
    except DomainError:
        raise ActionRefused(_NOT_ALLOWED) from None


_CLOSED_ACCOUNT: Final = "The billing account is closed: reopen it."


def _set_billing_account(
    ctx: ListContext, contract_id: UUID, values: Mapping[str, Any]
) -> None:
    contract = ctx.db.get(SubscriptionContract, contract_id, with_for_update=True)
    if contract is None or contract.tenant_id != ctx.tenant_id:
        raise ActionRefused(_NOT_ALLOWED)
    chosen = str(values["billing_account"])
    if chosen not in {item[0] for item in _own_accounts(ctx, str(contract_id))}:
        raise FieldErrors({"billing_account": _REFUSED})
    if account_closed(ctx.db, ctx.tenant_id, UUID(chosen)):
        raise SaidRefusal(_CLOSED_ACCOUNT)
    current = ctx.db.scalar(
        select(SubscriptionContractVersion).where(
            SubscriptionContractVersion.tenant_id == ctx.tenant_id,
            SubscriptionContractVersion.contract_id == contract_id,
            SubscriptionContractVersion.state == "effective",
        )
    )
    if (
        current is not None
        and not never_stopped_for_money(ctx.db, ctx.tenant_id, contract_id)
        and _other_length(ctx, UUID(chosen), _cadence_from(current))
    ):
        raise ActionRefused(_OTHER_PERIOD)
    from dotmac_subscriptions.plan_change import waiting_upgrade

    if contract.billing_account_id != UUID(chosen) and (
        something_waits(ctx.db, ctx.tenant_id, contract_id)
        or waiting_upgrade(ctx.db, ctx.tenant_id, contract_id)
    ):
        raise ActionRefused(_STILL_WAITING)
    contract.billing_account_id = UUID(chosen)
    contract.not_charged = nothing_to_say(contract)
    ctx.db.flush()
    check_soon(ctx.db, ctx.tenant_id, contract_id)


def _somebody_charges(ctx: ListContext) -> bool:
    return charged_here()


def _line_choices(ctx: ListContext, contract_id: str) -> list[tuple[str, str]]:
    found: dict[UUID, str] = {}
    for line in _terms_lines(ctx, UUID(contract_id)):
        found[line.contract_line_key] = line.description
    return [(str(key), name) for key, name in found.items()]


def _take_over_preview(
    ctx: ListContext, record_id: str, values: Mapping[str, Any]
) -> Worked:
    chosen = str(values.get("new_customer") or "")
    rows = list(take_over_rows(ctx, UUID(record_id), UUID(chosen) if chosen else None))
    if billing_here():
        rows.append(("Before Activate", "Choose their billing account"))
    return Worked(columns=("What", "Then"), rows=tuple(rows)) if rows else Worked()


def _take_over(ctx: ListContext, contract_id: UUID, values: Mapping[str, Any]) -> None:
    if not _take_over_allowed(ctx):
        raise ActionRefused(_SWITCHED_OFF)
    confirm_worked()
    try:
        take_over(
            ctx,
            contract_id,
            UUID(str(values["new_customer"])),
            reason=str(values["why"]),
            key=Key("form", ctx.key),
            values=values,
        )
    except ForbiddenError:
        raise ActionForbidden("take_over") from None
    except (DomainError, SubscriptionError):
        raise ActionRefused(_NOT_ALLOWED) from None


def _never_ran_maybe(record: Mapping[str, Any]) -> bool:
    held = record.get("status")
    return str(getattr(held, "value", held)) in ("waiting", *ENDED)


def _maybe_left(record: Mapping[str, Any]) -> bool:
    """An ended service can still wait; the command looks."""
    held = record.get("status")
    return str(getattr(held, "value", held)) != "archived"


def _running(record: Mapping[str, Any]) -> bool:
    held = record.get("status")
    return str(getattr(held, "value", held)) not in ENDED


def _on_sale(record: Mapping[str, Any]) -> bool:
    return record.get("state") == "published"


_WHY = _ask("why", "Reason", "textarea", required=True)
_FROM = _ask("from_day", "From", "date", required=True, value_type="date")
_DOWN = _ask("down_kbps", "Download, kbit/s", "number", value_type="integer")
_UP = _ask("up_kbps", "Upload, kbit/s", "number", value_type="integer")
_LEAST_DOWN = _ask(
    "committed_down_kbps",
    "Committed download, kbit/s",
    "number",
    value_type="integer",
)
_LEAST_UP = _ask(
    "committed_up_kbps", "Committed upload, kbit/s", "number", value_type="integer"
)


_ONE_TIME = _ask(
    "setup_price", "One-time price, empty for none", "number", value_type="decimal"
)
_VAT = _ask("own_tax_category", "VAT category, empty for the service's")

PLAN = resource(
    Offer,
    create=_new_plan,
    ask=(
        _SOLD_AS,
        _AMOUNT,
        _CURRENCY,
        _ON_SALE_FROM,
        _DOWN,
        _UP,
        _LEAST_DOWN,
        _LEAST_UP,
        _ONE_TIME,
        _VAT,
    ),
    refusals=_REFUSALS,
    actions=(
        action(
            "put_on_sale",
            _word("put_on_sale", "Put on sale"),
            (PLAN_WRITE, PLAN_PRICE),
            _put_on_sale,
            ask=(
                _SOLD_AS,
                _AMOUNT,
                _CURRENCY,
                _ON_SALE_FROM,
                _DOWN,
                _UP,
                _LEAST_DOWN,
                _LEAST_UP,
                _ONE_TIME,
                _VAT,
                _PRICE_WHO,
            ),
            refusals=_REFUSALS,
            works_out=_price_preview,
        ),
        action(
            "open_to_everybody",
            _word("open_to_everybody", "Open to everybody"),
            PLAN_WRITE,
            _open_to_everybody,
            confirm=_word(
                "open_to_everybody.confirm",
                "The list of who this plan is only for is removed.",
            ),
            refusals=_REFUSALS,
        ),
        action(
            "take_back_price",
            _word("take_back_price", "Take back the waiting price change"),
            PRICE_APPLY_RUNNING,
            _take_back_price,
            confirm=_word(
                "take_back_price.confirm",
                "No running service of this plan gets the waiting new price.",
            ),
            refusals=_REFUSALS,
        ),
        action(
            "only_for_customer",
            _word("only_for_customer", "Only for a customer"),
            PLAN_WRITE,
            _only_for_customer,
            ask=(
                _ask(
                    "customer", "Customer", "record", required=True, record="customer"
                ),
            ),
            refusals=_REFUSALS,
        ),
        action(
            "only_for_reseller",
            _word("only_for_reseller", "Only for a reseller"),
            PLAN_WRITE,
            _only_for_reseller,
            ask=(
                _ask(
                    "reseller",
                    "Reseller",
                    "select",
                    required=True,
                    options=reseller_options,
                ),
            ),
            refusals=_REFUSALS,
        ),
    ),
)
PRICE_CHANGE = resource(
    PriceChange,
    changes=False,
    actions=(
        action(
            "told",
            _word("price_told", "Record that they were told"),
            PRICE_APPLY_RUNNING,
            _told,
            ask=(
                _ask("day", "Told on", "date", required=True, value_type="date"),
                _ask("how", "How", "text", required=True, max_length=200),
            ),
            applies_to=_waiting_change,
            unavailable=_NOT_ALLOWED,
            refusals=_REFUSALS,
        ),
        action(
            "take_back",
            _word("price_take_back", "Take back"),
            PRICE_APPLY_RUNNING,
            _take_back_row,
            applies_to=_waiting_change,
            unavailable=_NOT_ALLOWED,
            confirm=_word(
                "price_take_back.confirm", "The new price does not come for these."
            ),
            bulk=True,
            refusals=_REFUSALS,
        ),
    ),
)
PLAN_VERSION = resource(
    OfferVersion,
    actions=(
        action(
            "stop_selling",
            _word("stop_selling", "Stop selling"),
            PLAN_WRITE,
            _stop_selling,
            ask=(_WHY,),
            applies_to=_on_sale,
            unavailable=_NOT_ALLOWED,
            refusals=_REFUSALS,
        ),
    ),
)
PRICE = resource(OfferVersionPrice)


def _voided_note(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[UUID, str]:
    """What was said of each voided period: billed again, or not, and by whom."""
    rows = db.execute(
        select(SubscriptionLineCharge, Party.display_name)
        .outerjoin(Party, Party.id == SubscriptionLineCharge.void_by)
        .where(
            SubscriptionLineCharge.tenant_id == scope.tenant_id,
            SubscriptionLineCharge.contract_id.in_(ids),
            SubscriptionLineCharge.void_again.is_not(None),
        )
        .order_by(SubscriptionLineCharge.void_at)
    )
    off = charging_from(db, scope.tenant_id) is None
    said: dict[UUID, list[str]] = {}
    for row, name in rows:
        day = company_day(db, scope.tenant_id, row.starts_at)
        if not row.void_again:
            what = "not billed"
        elif not row.ask_again:
            state = line_state(db, scope.tenant_id, row)
            number = getattr(state, "invoice_number", None)
            what = f"billed again on {number}" if number else "billed again"
        elif off:
            what = "waits to be billed again, charging is off"
        else:
            what = "waits to be billed again"
        said.setdefault(row.contract_id, []).append(
            f"{day:%d %B %Y}: {what}, by {name or 'the system'} because {row.void_why}"
        )
    for row in _credited(db, scope.tenant_id, ids):
        day = company_day(db, scope.tenant_id, row.starts_at or row.due_at)
        if row.credit_why == VOIDED_UNANSWERED:
            line = f"{day:%d %B %Y}: {VOIDED_UNANSWERED}"
        else:
            line = f"{day:%d %B %Y}: credited in full by {_named(db, row.credit_by)}"
            if row.credit_why:
                line += f" because {row.credit_why}"
        if row.credit_left:
            line += f"; {CHOOSE}"
        said.setdefault(row.contract_id, []).append(line)
    return {key: "; ".join(lines) for key, lines in said.items()}


def _credited(db: Any, tenant_id: UUID, ids: Any) -> list[SubscriptionLineCharge]:
    return list(
        db.scalars(
            select(SubscriptionLineCharge)
            .where(
                SubscriptionLineCharge.tenant_id == tenant_id,
                SubscriptionLineCharge.contract_id.in_(ids),
                SubscriptionLineCharge.credit_at.is_not(None),
            )
            .order_by(SubscriptionLineCharge.credit_at)
        )
    )


def _named(db: Any, actor_ref: str | None) -> str:
    """A person's name where billing kept a person, else what it kept."""
    try:
        person = db.get(Party, UUID(actor_ref or ""))
    except ValueError:
        return actor_ref or "the system"
    return "the system" if person is None else person.display_name


def _planned_note(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[UUID, str]:
    """An end a customer asked whose planned day is another one: taking a notice
    back leaves that day."""
    rows = db.scalars(
        select(SubscriptionContract).where(
            SubscriptionContract.tenant_id == scope.tenant_id,
            SubscriptionContract.id.in_(ids),
            SubscriptionContract.planned_step == "end",
            SubscriptionContract.end_asked_on.is_not(None),
            SubscriptionContract.planned_on != SubscriptionContract.end_asked_on,
        )
    )
    return {
        row.id: f"Ends {row.planned_on:%d %B %Y}; "
        f"the day asked for was {row.end_asked_on:%d %B %Y}"
        for row in rows
    }


def _sold_in_note(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[UUID, str]:
    """What staff are warned of: a running service whose plan names regions,
    where the customer's isn't one of them or isn't known."""
    rows = db.execute(
        select(
            SubscriptionContract.id,
            SubscriptionContract.customer_id,
            SubscriptionContractLine.product_link_ref,
        )
        .join(
            SubscriptionContractVersion,
            SubscriptionContractVersion.contract_id == SubscriptionContract.id,
        )
        .join(
            SubscriptionContractLine,
            SubscriptionContractLine.contract_version_id
            == SubscriptionContractVersion.id,
        )
        .where(
            SubscriptionContract.tenant_id == scope.tenant_id,
            SubscriptionContract.id.in_(ids),
            SubscriptionContractVersion.state == "effective",
            SubscriptionContractLine.add_on.is_(False),
        )
    )
    said = {
        Standing.unknown: "Customer's region not known",
        Standing.outside: "Plan not sold in the customer's region",
    }
    found: dict[UUID, str] = {}
    for contract_id, customer_id, plan in rows:
        where = standing(db, scope.tenant_id, UUID(plan), contract_id, customer_id)
        if where in said:
            found[contract_id] = said[where]
    return found


def _earliest_end(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[UUID, str]:
    """The first last day a customer can ask for, read before they ask."""
    held = resolve_value(
        db,
        END_NOTICE_ENFORCED.domain,
        END_NOTICE_ENFORCED.key,
        tenant_id=scope.tenant_id,
    )
    today = company_day(db, scope.tenant_id, datetime.now(UTC))
    rows = db.scalars(
        select(SubscriptionContract).where(
            SubscriptionContract.tenant_id == scope.tenant_id,
            SubscriptionContract.id.in_(ids),
            SubscriptionContract.ended_on.is_(None),
            SubscriptionContract.planned_on.is_(None),
        )
    )
    usual = int(
        str(
            resolve_value(
                db,
                END_NOTICE_DAYS.domain,
                END_NOTICE_DAYS.key,
                tenant_id=scope.tenant_id,
            )
        )
    )

    def first(row: Any) -> date:
        if not held:
            return today
        signed = contract_last_day(db, scope.tenant_id, row.id, today)
        if signed is not None:
            return max(signed, today)
        days = usual if row.notice_days is None else row.notice_days
        return today + timedelta(days=days)

    return {row.id: f"{first(row):%d %B %Y}" for row in rows}


SUBSCRIPTION = resource(
    SubscriptionContract,
    create=_new_subscription,
    computed=(
        computed("earliest_end", "Earliest last day", _earliest_end),
        computed("sold_in_note", "Region", _sold_in_note),
        computed("voided_note", "Voided and credited periods", _voided_note),
        computed("planned_note", "Planned end", _planned_note),
    ),
    ask=(
        _ask(
            "price",
            "Plan and price",
            "select",
            required=True,
            options=_published_prices,
        ),
        _ask(
            "invoice_every",
            "Invoice every",
            "select",
            required=True,
            options=_choices(
                ("month:1", "Month"),
                ("month:3", "Quarter"),
                ("year:1", "Year"),
                ("week:1", "Week"),
                ("day:1", "Day"),
            ),
        ),
        _ask(
            "billed",
            "Billed",
            "select",
            required=True,
            options=_choices(("advance", "Ahead"), ("arrears", "After use")),
        ),
        _ask("starts_on", "Starts", "date", required=True, value_type="date"),
        _ask("agreed_amount", "Agreed price", "number", value_type="decimal"),
        _ask(
            "tax_category",
            "VAT category",
            "select",
            required=True,
            options=_vat_categories,
        ),
        _ask("price_includes_tax", "Price includes VAT", "checkbox"),
    ),
    refusals=_REFUSALS,
    asks_rights=lambda: (
        SAY_CHARGED_RIGHT,
        *rights_where_installed(f"{_CATEGORIES}.read")(),
    ),
    actions=(
        action(
            "stop_rule",
            _word("stop_rule", "Stop for money"),
            KEEP_ON_RIGHT,
            _stop_rule,
            ask=(
                _ask(
                    "rule",
                    "When money is due",
                    "select",
                    required=True,
                    options=_choices(
                        ("plan", "As the plan says"),
                        ("never", "Never stop it by itself"),
                        ("usual", "Stop it like others"),
                    ),
                ),
                _WHY,
            ),
            applies_to=_running,
            unavailable=_NOT_ALLOWED,
            refusals=_REFUSALS,
        ),
        action(
            "agree_price",
            _word("agree_price", "Agree another price"),
            (WRITE, PLAN_PRICE),
            _agree_price,
            ask=(
                _AMOUNT,
                _FROM,
                _WHY,
            ),
            applies_to=_running,
            unavailable=_NOT_ALLOWED,
            refusals=_REFUSALS,
        ),
        action(
            "one_time_back",
            _word("one_time_back", "One-time price"),
            (CANCEL, PLAN_PRICE),
            _say_one_time_back,
            ask=(
                _ask(
                    "what",
                    "What happens to it",
                    "select",
                    required=True,
                    options=_OfRecord(_one_time_choices),
                ),
                _WHY,
            ),
            applies_to=_never_ran_maybe,
            unavailable=_NOT_ALLOWED,
            refusals=_REFUSALS,
        ),
        action(
            "unpaid_period",
            _word("unpaid_period", "Unpaid period"),
            (CANCEL,),
            _say_unpaid_period,
            ask=(
                _ask(
                    "unpaid",
                    "Something billed again is not paid",
                    "select",
                    required=True,
                    options=_OfRecord(_unpaid_choices),
                ),
                _WHY,
            ),
            applies_to=_maybe_left,
            unavailable=_NOT_ALLOWED,
            refusals=_REFUSALS,
        ),
        action(
            "nothing_more",
            _word("nothing_more", "Nothing more is billed"),
            "money_flows.waiting.stop",  # the right that stops a charge
            _say_nothing_more,
            needs_module="money_flows",
            ask=(_WHY,),
            applies_to=_has_ended,
            unavailable=_NOT_ALLOWED,
            refusals=_REFUSALS,
            works_out=_nothing_more_works,
            confirm=_word(
                "nothing_more_confirm",
                "What is left of this service is never billed by itself. "
                "This can't be undone.",
            ),
        ),
        action(
            "bounce_dealt",
            _word("bounce_dealt", "Bounced money dealt with"),
            (BILL_ON_RIGHT,),
            _say_bounce_dealt,
            ask=(
                _ask(
                    "decision",
                    "What happens",
                    "select",
                    required=True,
                    options=_OfRecord(_dealt_choices),
                ),
                _WHY,
            ),
            applies_to=_bounce_waits,
            unavailable=_NOT_ALLOWED,
            refusals=_REFUSALS,
        ),
        action(
            "stop_unreached",
            _word("stop_unreached", "Stop though not reached"),
            (SUSPEND,),  # it stops a service: the right that does so by hand
            _say_stop_unreached,
            ask=(_WHY,),
            applies_to=_maybe_left,
            unavailable=_NOT_ALLOWED,
            refusals=_REFUSALS,
        ),
        action(
            "give_discount",
            _word("give_discount", "Give a discount"),
            (WRITE, PLAN_PRICE),
            _give_discount,
            ask=(
                _ask("percent", "Percent off", "number", value_type="decimal"),
                _ask(
                    "discount_amount",
                    "Or amount off each period",
                    "number",
                    value_type="decimal",
                ),
                _FROM,
                _ask("until", "Last day, empty for always", "date", value_type="date"),
                _WHY,
            ),
            applies_to=_running,
            unavailable=_NOT_ALLOWED,
            refusals=_REFUSALS,
        ),
        action(
            "end_discount",
            _word("end_discount", "End the discount"),
            (WRITE, PLAN_PRICE),
            _end_discount,
            ask=(_FROM, _WHY),
            applies_to=_running,
            unavailable=_NOT_ALLOWED,
            refusals=_REFUSALS,
        ),
        action(
            "add_add_on",
            _word("add_add_on", "Add an add-on"),
            (WRITE, PLAN_PRICE),
            _add_add_on,
            ask=(
                _ask(
                    "add_on",
                    "Add-on",
                    "select",
                    required=True,
                    options=_OfRecord(_add_on_prices),
                ),
                _ask("quantity", "How many", "number", value_type="integer"),
                _FROM,
                _WHY,
            ),
            applies_to=_running,
            unavailable=_NOT_ALLOWED,
            refusals=_REFUSALS,
        ),
        action(
            "end_add_on",
            _word("end_add_on", "End an add-on"),
            (WRITE, PLAN_PRICE),
            _end_add_on,
            ask=(
                _ask(
                    "add_on_held",
                    "Add-on",
                    "select",
                    required=True,
                    options=_OfRecord(_held_add_ons),
                ),
                _FROM,
                _WHY,
            ),
            applies_to=_running,
            unavailable=_NOT_ALLOWED,
            refusals=_REFUSALS,
        ),
        action(
            "take_back_change",
            _word("take_back_change", "Take back the waiting upgrade"),
            WRITE,
            _take_back,
            ask=(_WHY,),
            applies_to=_running,
            unavailable=_NOT_ALLOWED,
            refusals=_REFUSALS,
        ),
        action(
            "set_billing_account",
            _word("set_billing_account", "Set billing account"),
            WRITE,
            _set_billing_account,
            ask=(
                _ask(
                    "billing_account",
                    "Billing account",
                    "select",
                    required=True,
                    options=_OfRecord(_own_accounts),
                ),
            ),
            applies_to=_running,
            unavailable=_NOT_ALLOWED,
            refusals=_REFUSALS,
        ),
        action(
            "bill_on",
            _word("bill_on", "Bill on from a day"),
            (WRITE, BILL_ON_RIGHT),
            bill_on,
            ask=(_FROM, _WHY),
            applies_to=_maybe_left,
            unavailable=_NOT_ALLOWED,
            refusals=(NOTHING_WAITS, ALREADY_BILLED),
            works_out=bill_on_preview,
        ),
        action(
            "charged_by",
            _word("charged_by", "Who charges it"),
            SAY_CHARGED_RIGHT,
            hand_over,
            when=_somebody_charges,
            ask=(
                _ask(
                    "answer",
                    "Who charged it",
                    "select",
                    required=True,
                    options=_choices(
                        ("last_day", "Charged elsewhere up to a day; here after"),
                        ("nothing", "Nothing was charged elsewhere"),
                        ("elsewhere", "It is charged elsewhere from now on"),
                    ),
                ),
                _ask(
                    "last_day",
                    "Last day charged elsewhere, pauses given there counted",
                    "date",
                    value_type="date",
                ),
                _ask(
                    "periods_used",
                    "Discount periods charged elsewhere",
                    "number",
                    value_type="integer",
                ),
                _ask(
                    "line",
                    "Only this line, to correct one said already",
                    "select",
                    options=_OfRecord(_line_choices),
                ),
                _ask(
                    "one_time",
                    "One-time price",
                    "select",
                    # "elsewhere" has another meaning above: a word of its own
                    options=(
                        ("elsewhere", _word("one_time.elsewhere", "Charged elsewhere")),
                        *_choices(("here", "Ask it here once")),
                    ),
                ),
                _ask(
                    "usage_day",
                    "Last day of extra use charged elsewhere, if another",
                    "date",
                    value_type="date",
                ),
                _ask(
                    "pause_included",
                    "Is the running pause in that day already",
                    "select",
                    options=_choices(("yes", "Yes"), ("no", "No")),
                ),
                _ask(
                    "gap",
                    "Days nobody charged",
                    "select",
                    options=_choices(("ask", "Ask them")),
                ),
                _ask(
                    "use_gap",
                    "This month's extra use, where it isn't read here",
                    "select",
                    options=_choices(("nobody", "Nobody charges it")),
                ),
                _ask("reference", "Their reference, if there is one"),
                _WHY,
            ),
            bulk="each",
            confirm=_word(
                "charged_by_confirm",
                "Who charges it changes. Days said to be charged elsewhere are "
                "never billed here; no customer is told.",
            ),
            unavailable=_NOT_ALLOWED,
            refusals=HANDOVER_REFUSALS,
            works_out=handover_preview,
            first=turn_first,
        ),
        action(
            "take_over",
            _word("take_over", "Take over by another customer"),
            TAKE_OVER_RIGHT,
            _take_over,
            when=_take_over_allowed,
            ask=(
                _ask(
                    "new_customer",
                    "New customer",
                    "record",
                    required=True,
                    record="customer",
                ),
                _ask(
                    "address_from",
                    "Installation address",
                    "select",
                    options=_choices(
                        ("address_new", "A new one at the same place"),
                        ("address_theirs", "One of theirs, at the same place"),
                    ),
                    default="address_new",
                ),
                _ask(
                    "their_address",
                    "Which of theirs",
                    "record",
                    record="customers.address",
                ),
                _WHY,
            ),
            applies_to=_running,
            unavailable=_NOT_ALLOWED,
            refusals=_REFUSALS,
            works_out=_take_over_preview,
        ),
    ),
)
PLAN_FAMILY = resource(PlanFamily)
END_REASON = resource(EndReason)
PLAN_REGION = resource(PlanRegion, changes=False, always_off=True)
PLAN_ONLY_FOR = resource(PlanOnlyFor, changes=False, always_off=True)
RESOURCES = (
    END_REASON,
    PLAN_FAMILY,
    PLAN_REGION,
    PLAN_ONLY_FOR,
    PRICE_CHANGE,
    PLAN,
    PLAN_VERSION,
    PRICE,
    SUBSCRIPTION,
)
