"""PostgreSQL: a credit after a recount needs a person's press, shows what it
comes to first, and the press gives the credit note in the same save. Use is
counted lower, as a recount does; no credit row is written by hand. Written new,
not run.
"""

from __future__ import annotations

import contextvars
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_DOWN, Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from dotmac_billing import CreditInvoice, VoidDocument
from dotmac_kernel.action_preview import PreviewAsked, asking
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.list_action import run_action
from dotmac_kernel.lists import ActionRefused, RecordChanged
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_money_flows import charging_switch
from dotmac_money_flows.charging import charge_state
from dotmac_services.models import ServiceInstance
from dotmac_usage_rating import settings
from dotmac_usage_rating.contracts import CreateRatingRule
from dotmac_usage_rating.credits import key_of
from dotmac_usage_rating.models import (
    AllowanceOrigin,
    RatedUsageObligation,
    UsageAllowance,
    UsageCredit,
)
from dotmac_usage_rating.periods import bind_use
from dotmac_usage_rating.service import create_rating_rule
from sqlalchemy import create_engine, select, text

from tests.scenarios.invoiced import invoiced
from tests.scenarios.journey import Held, carry_out, kind
from tests.scenarios.people import Cast
from tests.scenarios.roles import CHARGE, of
from tests.scenarios.selling import billing, money
from tests.scenarios.service_of import make_service
from tests.test_subscription_handover_use_walk import _GB, _Used

_APPROVE = frozenset(
    {
        "usage_rating.credit.approve",
        "usage_rating.credit.read",
        "usage_rating.allowance.read",
    }
)
_HAND = frozenset(
    {"billing.invoice.read", "billing.invoice.credit", "billing.invoice.void"}
)
_LAST = (datetime.now(UTC).date().replace(day=1) - timedelta(days=1)).replace(day=1)


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()
    bind_use(None)


def _used(
    cast: Cast, monkeypatch: pytest.MonkeyPatch, contract: str
) -> tuple[Held, _Used, UUID]:
    """Last month: 13 GB counted, 10 included, 100.05 a gigabyte, and the run."""
    held = Held()
    key = f"recount:{held.run}"
    invoiced(cast, held, key, contract, service=True)
    service = make_service(cast, held, key)
    monkeypatch.setattr(
        charging_switch,
        "charging_from",
        stand_in(charging_switch.charging_from, lambda *a: date(2000, 1, 1)),
    )
    allowance = uuid4()
    with cast.staff("rating", of(CHARGE) | {"usage_rating.price.write"}) as ctx:
        for spec, value in (
            (settings.CHARGE_USAGE, True),
            (settings.CHARGE_FROM, _LAST.isoformat()),
            (settings.GRACE_DAYS, 0),
        ):
            upsert_by_key(ctx.db, spec.domain, spec.key, value, tenant_id=ctx.tenant_id)
        rule = create_rating_rule(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            command=CreateRatingRule(
                f"c-{held.run[:8]}",
                "data",
                "GB",
                Decimal("100.05"),
                "NGN",
                datetime.now(UTC) - timedelta(days=90),
            ),
        )
        ctx.db.add(
            UsageAllowance(
                id=allowance,
                tenant_id=ctx.tenant_id,
                service_id=service,
                customer_id=ctx.db.get(ServiceInstance, service).customer_id,
                included_bytes=10 * _GB,
                rule_id=rule.id,
                effective_from=_LAST,
                origin=AllowanceOrigin.service,
                price_per_gigabyte=Decimal("100.05"),
                currency="NGN",
            )
        )
    used = _Used(service)
    bind_use(used)
    cast.run_job("usage_rating", "rate_usage")
    return held, used, allowance


def _page(cast: Cast, allowance: UUID, seal: str, key: str) -> Any:
    """The button of "Credit the difference": the page's preview where the seal
    is not the current one, else the press (None)."""
    spec = kind("usage_allowance").kind.declared.spec
    try:
        with asking(seal), cast.staff("desk", _APPROVE) as ctx:
            version = spec.version
            seen = (
                None
                if version is None or version.read is None
                else version.read(ctx, str(allowance))
            )
            run_action(
                ctx,
                spec,
                "settle_difference",
                str(allowance),
                {},
                seen,
                key=key,
            )
    except PreviewAsked as asked:
        return asked
    return None


def _notes(database: dict[str, str], tenant: UUID) -> list[Any]:
    engine = create_engine(database["super"])
    with engine.connect() as connection:
        found = connection.execute(
            text(
                "SELECT n.id, n.grand_total, n.tax_total,"
                " i.grand_total AS of_total,"
                " i.tax_total AS of_tax FROM mod_billing.documents n"
                " JOIN mod_billing.documents i ON i.id = n.credits_document_id"
                " WHERE n.tenant_id = :t AND n.document_kind = 'credit_note'"
                " ORDER BY n.created_at"
            ),
            {"t": tenant},
        ).all()
    engine.dispose()
    return list(found)


def _documents(database: dict[str, str], tenant: UUID) -> list[Any]:
    engine = create_engine(database["super"])
    with engine.connect() as connection:
        found = connection.execute(
            text(
                "SELECT id, grand_total FROM mod_billing.documents"
                " WHERE tenant_id = :t ORDER BY id"
            ),
            {"t": tenant},
        ).all()
    engine.dispose()
    return list(found)


def _amount(cell: str) -> Decimal:
    currency, amount = cell.split()
    assert currency == "NGN"
    return Decimal(amount)


def _invoice_of(cast: Cast) -> UUID:
    """The one invoice of extra use."""
    with cast.staff("office", frozenset()) as ctx:
        (row,) = ctx.db.scalars(
            select(RatedUsageObligation).where(
                RatedUsageObligation.tenant_id == ctx.tenant_id
            )
        ).all()
        answer = charge_state(ctx.db, ctx.tenant_id, key_of(row.id))
        assert answer is not None and answer.invoice_id is not None
        return answer.invoice_id


def _by_hand(cast: Cast, name: str, value: Any, key: str) -> UUID:
    with cast.staff("finance", _HAND) as ctx:
        return billing(ctx, name, value, key)


def test_a_voided_note_opens_the_difference_again(
    cast: Cast, database: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    held, used, allowance = _used(cast, monkeypatch, "postpaid")
    used.counted[_LAST] = 12 * _GB
    for round_ in ("first", "again"):
        key = f"{held.run}:{round_}"
        shown = _page(cast, allowance, "", key).preview
        assert _page(cast, allowance, shown.seal, key) is None
        note = _notes(database, cast.organisation)[-1]
        assert _amount(shown.worked.rows[0][7]) == note.tax_total
        if round_ == "first":
            _by_hand(
                cast,
                "billing.invoice.void",
                VoidDocument(
                    document_id=note.id,
                    actor_ref="finance",
                    occurred_at=datetime.now(UTC),
                    source_ref=f"{key}:void",
                ),
                f"{key}:void",
            )
    first, again = _notes(database, cast.organisation)
    assert first.grand_total == again.grand_total


def test_a_hand_note_between_is_shown_before_the_press(
    cast: Cast, database: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    held, used, allowance = _used(cast, monkeypatch, "postpaid")
    used.counted[_LAST] = 12 * _GB
    shown = _page(cast, allowance, "", f"{held.run}:a").preview
    _by_hand(
        cast,
        "billing.invoice.credit",
        CreditInvoice(
            invoice_id=_invoice_of(cast),
            total=money("50.00"),
            occurred_at=datetime.now(UTC),
            source_ref=f"{held.run}:by-hand",
            reason="goodwill",
            actor_ref="finance",
        ),
        f"{held.run}:by-hand",
    )
    assert _page(cast, allowance, shown.seal, f"{held.run}:a").differs
    assert len(_notes(database, cast.organisation)) == 1


def test_three_recounts_leave_nothing(
    cast: Cast, database: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    held, used, allowance = _used(cast, monkeypatch, "postpaid")
    for press, counted in enumerate((12, 11, 10)):
        used.counted[_LAST] = counted * _GB
        key = f"{held.run}:{press}"
        shown = _page(cast, allowance, "", key).preview
        (row,) = shown.worked.rows
        assert len(_notes(database, cast.organisation)) == press  # no press
        assert _page(cast, allowance, shown.seal, key) is None
        note = _notes(database, cast.organisation)[press]  # in the same save
        assert _amount(row[6]) == note.grand_total - note.tax_total
        assert _amount(row[7]) == note.tax_total
    notes = _notes(database, cast.organisation)
    total, tax = notes[0].of_total, notes[0].of_tax
    third = (total / 3).quantize(Decimal("0.01"), rounding=ROUND_DOWN)
    assert [note.grand_total for note in notes[:2]] == [third, third]
    assert sum(note.grand_total for note in notes) == total
    assert sum(note.tax_total for note in notes) == tax


def test_the_page_is_read_again_when_the_count_moved(
    cast: Cast, database: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    held, used, allowance = _used(cast, monkeypatch, "postpaid")
    used.counted[_LAST] = 12 * _GB
    shown = _page(cast, allowance, "", f"{held.run}:a").preview
    used.counted[_LAST] = 11 * _GB
    assert _page(cast, allowance, shown.seal, f"{held.run}:a").differs
    assert _notes(database, cast.organisation) == []


def test_use_never_invoiced_gives_no_credit_note_and_no_debt(
    cast: Cast, database: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A prepaid account: its extra use is never asked for."""
    held, used, allowance = _used(cast, monkeypatch, "prepaid")
    before = _documents(database, cast.organisation)
    used.counted[_LAST] = 11 * _GB
    with pytest.raises(ActionRefused):
        with cast.staff("desk", _APPROVE) as ctx:
            carry_out(
                ctx,
                UsageAllowance,
                "settle_difference",
                allowance,
                key=f"{held.run}:never",
            )
    assert _documents(database, cast.organisation) == before


def test_two_people_at_once_give_one_credit_once(
    cast: Cast, database: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    held, used, allowance = _used(cast, monkeypatch, "postpaid")
    used.counted[_LAST] = 12 * _GB
    # two people, not two sign-ins of one
    assert cast.person("desk") != cast.person("other")

    def press(ctx: Any, key: str) -> None:
        carry_out(ctx, UsageAllowance, "settle_difference", allowance, key=key)

    # both signed in from here, one thread only for the second press: the two
    # are entered and left in order, so no stand-in is left behind
    with ThreadPoolExecutor(1) as pool:
        with cast.staff("other", _APPROVE) as second:
            with cast.staff("desk", _APPROVE) as first:
                press(first, f"{held.run}:one")
                waiting = pool.submit(
                    contextvars.copy_context().run,
                    lambda: press(second, f"{held.run}:other"),
                )
                time.sleep(1)
                assert not waiting.done(), "the second press did not wait"
            with pytest.raises((ActionRefused, RecordChanged, PreviewAsked)):
                waiting.result(timeout=30)
    assert len(_notes(database, cast.organisation)) == 1
    with cast.staff("office", frozenset()) as ctx:
        assert len(ctx.db.scalars(select(UsageCredit)).all()) == 1


def test_two_allowances_of_one_service_pressed_at_once(
    cast: Cast, database: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    held, used, allowance = _used(cast, monkeypatch, "postpaid")
    later = uuid4()
    with cast.staff("rating", frozenset()) as ctx:
        kept = ctx.db.get(UsageAllowance, allowance)
        ctx.db.add(
            UsageAllowance(
                id=later,
                tenant_id=ctx.tenant_id,
                service_id=kept.service_id,
                customer_id=kept.customer_id,
                included_bytes=kept.included_bytes,
                rule_id=kept.rule_id,
                effective_from=datetime.now(UTC).date().replace(day=1),
                origin=AllowanceOrigin.service,
                price_per_gigabyte=kept.price_per_gigabyte,
                currency=kept.currency,
            )
        )
    used.counted[_LAST] = 12 * _GB
    assert cast.person("desk") != cast.person("other")

    def press(ctx: Any, which: UUID, key: str) -> None:
        carry_out(ctx, UsageAllowance, "settle_difference", which, key=key)

    with ThreadPoolExecutor(1) as pool:
        with cast.staff("other", _APPROVE) as second:
            with cast.staff("desk", _APPROVE) as first:
                press(first, allowance, f"{held.run}:one")
                waiting = pool.submit(
                    contextvars.copy_context().run,
                    lambda: press(second, later, f"{held.run}:other"),
                )
                time.sleep(1)
                assert not waiting.done(), "the second press did not wait"
            with pytest.raises((ActionRefused, RecordChanged, PreviewAsked)):
                waiting.result(timeout=30)
    assert len(_notes(database, cast.organisation)) == 1
