"""PostgreSQL: a filled installation taken through the upgrade to one counting
connection (A1 to A11, A13, A15 and A16 of the 201st's section 1). Two
companies with the same access server names and numbers and other figures, and a
third with no use at all. 100 GB included, N100 a gigabyte before VAT.

The upgrade is run once for the file, on 10 February 2026: reports are said and
counted and January rated; then February on 5 March and March on 5 April.
Written new, not run.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, tzinfo
from decimal import Decimal
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest
from dotmac_billing import get_billed_charge
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import Key
from dotmac_kernel.list_action import ActionRefused
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_money_flows.charging import ask_for_charges, charge_state
from dotmac_subscriptions.models import SubscriptionContract
from dotmac_usage_rating import settings
from dotmac_usage_rating.charges import charge_of
from dotmac_usage_rating.contracts import CreateRatingRule, RateUsage
from dotmac_usage_rating.credits import key_of
from dotmac_usage_rating.definitions import APPROVE
from dotmac_usage_rating.models import (
    AllowanceOrigin,
    CreditState,
    MonthState,
    RatedUsageObligation,
    UsageAllowance,
    UsageCredit,
    UsageMonth,
)
from dotmac_usage_rating.periods import differences
from dotmac_usage_rating.service import create_rating_rule, rate_usage
from sqlalchemy import select

from tests.scenarios.conftest import _own_company
from tests.scenarios.filled_usage import (
    FROM_0008,
    Company,
    G,
    bring_up,
    cast_of,
    charging,
    clock,
    closed_figures,
    counted_session,
    made_company,
    old_report,
    old_session,
    old_use,
    rows,
    say,
    superuser,
    take_down,
    terms_from,
    third_organisation,
    zone_of,
)
from tests.scenarios.journey import carry_out
from tests.scenarios.people import Cast
from tests.scenarios.roles import CHARGE, of

#: A service and its login by case.
_NAMES = (
    "a1", "a2", "a3", "a4a", "a4b", "a5", "a5b", "a6", "a6b", "a15",
    "a7", "a8", "a8b1", "a8b2", "a9a", "a9b", "a10", "a16n", "a16c",
)  # fmt: skip
#: Those whose January is asked about, with an allowance.
_JANUARY = ("a7", "a8", "a8b1", "a8b2", "a9a", "a9b", "a10", "a16n", "a16c")
_INVOICED = ("a8", "a8b1", "a8b2", "a16c")
_JAN = date(2026, 1, 1)
_FEB = date(2026, 2, 1)
_MAR = date(2026, 3, 1)


@dataclass
class Filled:
    database: dict[str, str]
    zone: tzinfo
    companies: list[Company]
    third: UUID
    before: dict[UUID, dict[str, dict[str, Any]]] = field(default_factory=dict)
    #: and again after the April run, which looks at January once more
    april: dict[UUID, dict[str, dict[str, Any]]] = field(default_factory=dict)
    #: the counting rows the step itself left, before any report
    stepped: list[Any] = field(default_factory=list)
    #: the same, right after January was rated and the credits given
    after: dict[UUID, dict[str, dict[str, Any]]] = field(default_factory=dict)

    def at(self, month: int, day: int, hour: int = 12, minute: int = 0) -> datetime:
        return datetime(2026, month, day, hour, minute, tzinfo=self.zone)


def _contract_of(db: Any, service_id: UUID) -> UUID:
    from dotmac_services.models import ServiceInstance

    found = db.get(ServiceInstance, service_id)
    assert found is not None and found.subscription_id is not None
    return found.subscription_id


def _obligation(db: Any, service_id: UUID) -> RatedUsageObligation:
    return db.scalars(
        select(RatedUsageObligation).where(
            RatedUsageObligation.service_reference == str(service_id)
        )
    ).one()


def _billed(ctx: Any, service_id: UUID) -> Any:
    key = key_of(_obligation(ctx.db, service_id).id)
    return get_billed_charge(
        ctx.db,
        scope=TenantScope(ctx.tenant_id),
        source_system=key.source_system,
        source_kind=key.source_kind,
        source_fact_id=key.source_fact_id,
        source_fact_version=key.source_fact_version,
    )


def _priced(filled: Filled, company: Company) -> None:
    """Prices, allowances, obligations, invoices, credits, January's months and
    the charging settings, all in tables no step changes."""
    cast, held, services = company.cast, company.held, company.services
    terms_from(filled.database, company.organisation, filled.at(1, 1) - timedelta(31))
    since = filled.at(1, 1) - timedelta(days=31)  # 1 December 2025
    with cast.staff("rating", frozenset({"usage_rating.price.write"})) as ctx:
        rule_id = create_rating_rule(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            command=CreateRatingRule(
                f"w-{held.run[:8]}", "data", "GB", Decimal("100.00"), "NGN", since
            ),
        ).id
    with cast.staff("office", frozenset()) as ctx:
        for name in (*_JANUARY, "a15"):
            ctx.db.add(
                UsageAllowance(
                    id=uuid.uuid4(),
                    tenant_id=ctx.tenant_id,
                    service_id=services[name],
                    customer_id=_holder(filled, services[name]),
                    included_bytes=100 * G,
                    rule_id=rule_id,
                    effective_from=date(2025, 12, 1),
                    origin=AllowanceOrigin.service,
                    price_per_gigabyte=Decimal("100"),
                    currency="NGN",
                )
            )
        january = filled.at(1, 15)
        for name in (*_INVOICED, "a9b", "a10"):
            rate_usage(
                ctx.db,
                scope=TenantScope(ctx.tenant_id),
                command=RateUsage(
                    f"{services[name]}:{_JAN.isoformat()}:1",
                    str(services[name]),
                    rule_id,
                    Decimal("5"),
                    january,
                    january,
                ),
            )
    with cast.staff("desk", of(CHARGE)) as ctx:
        for name in _INVOICED:
            obligation = _obligation(ctx.db, services[name])
            charge = charge_of(ctx.db, ctx.tenant_id, obligation)
            assert charge is not None, "nobody pays for the service"
            ask_for_charges(ctx, [charge], Key("job", f"filled:{held.run}:{name}"))
    with cast.staff("desk", of(CHARGE)) as ctx:
        for name in _INVOICED:
            key = key_of(_obligation(ctx.db, services[name]).id)
            answer = charge_state(ctx.db, ctx.tenant_id, key)
            assert answer is not None and answer.state == "invoiced", (name, answer)
            assert answer.invoice_id is not None
    said: dict[str, tuple[MonthState, bool, str | None, Decimal | None]] = {
        "a7": (MonthState.nothing, False, None, None),
        "a8": (MonthState.charged, False, None, None),
        "a8b1": (MonthState.charged, False, None, None),
        "a8b2": (MonthState.charged, False, None, None),
        "a9a": (MonthState.failed, True, "no_price_book", None),
        "a9b": (MonthState.charging_off, True, None, Decimal("500.00")),
        "a10": (MonthState.nothing, False, "elsewhere", None),
        "a16n": (MonthState.nothing, False, None, None),
        "a16c": (MonthState.charged, False, None, None),
    }
    with cast.staff("office", frozenset()) as ctx:
        for name, (state, uncharged, detail, amount) in said.items():
            ctx.db.add(
                UsageMonth(
                    id=uuid.uuid4(),
                    tenant_id=ctx.tenant_id,
                    service_id=services[name],
                    period_start=_JAN,
                    state=state,
                    uncharged=uncharged,
                    detail=detail,
                    amount=amount,
                    currency="NGN" if amount else None,
                )
            )
        for name, state in (
            # as an earlier version left it
            ("a8b1", "approved"),
            ("a8b2", CreditState.credited),
        ):
            obligation = _obligation(ctx.db, services[name])
            ctx.db.add(
                UsageCredit(
                    id=uuid.uuid4(),
                    tenant_id=ctx.tenant_id,
                    service_id=services[name],
                    customer_id=_holder(filled, services[name]),
                    period_start=_JAN,
                    obligation_id=obligation.id,
                    gigabytes=Decimal("2"),
                    price=Decimal("200"),
                    currency="NGN",
                    state=state,
                    raised_at=ctx.now,
                )
            )
        contract = ctx.db.get(
            SubscriptionContract, _contract_of(ctx.db, services["a10"])
        )
        contract.charged_elsewhere = True
        for spec, value in (
            (settings.CHARGE_USAGE, True),
            (settings.CHARGE_FROM, _JAN.isoformat()),
            (settings.GRACE_DAYS, 0),
        ):
            upsert_by_key(ctx.db, spec.domain, spec.key, value, tenant_id=ctx.tenant_id)


def _holder(filled: Filled, service_id: UUID) -> UUID:
    ((holder,),) = rows(
        filled.database,
        "SELECT customer_id FROM mod_services.service_instances WHERE id = :s",
        s=service_id,
    )
    return holder


def _old_rows(filled: Filled, company: Company) -> None:
    """Sessions, reports and days as the version before kept them, on
    10 February at noon; every case on servers of its own."""
    database, zone, e = filled.database, filled.zone, company.extra
    organisation, login = company.organisation, company.logins
    began, heard = filled.at(2, 10, 7), filled.at(2, 10, 10)
    hour_ago = filled.at(2, 10, 11)

    def held(case: str, nas: str, number: str, octets: int, **more: Any) -> UUID:
        said = {"began": began, "heard": heard, **more}
        start, at = said.pop("began"), said.pop("heard")
        return counted_session(
            company, database, zone, case, nas, number, start, at, octets, **said
        )

    held("a1", "nas-1", "1001", 40 * G + e, heard=hour_ago)
    held("a2", "nas-2", "1002", 40 * G + e, heard=hour_ago)
    # A3: the stop of 43 GB was kept and never counted
    a3 = held("a3", "nas-3", "1003", 40 * G + e, closed="accounting-stop")
    old_report(
        database, organisation, a3, "nas-3", "1003", login["a3"], "one",
        began, hour_ago, 43 * G, kind="stop",
    )  # fmt: skip
    superuser(
        database,
        "UPDATE mod_netaccess.sessions SET input_octets = :o, last_seen_at = :a,"
        " closed_at = :a WHERE id = :s",
        {"o": 43 * G, "a": hour_ago, "s": a3},
    )
    long_ago = filled.at(2, 10) - timedelta(days=75)
    held("a4a", "nas-4", "1004", 900 * G + e, began=long_ago)
    quiet = old_session(
        database, organisation, "nas-4", "1014", login["a4b"], "one",
        long_ago, heard, 300 * G,
    )  # fmt: skip
    old_report(
        database, organisation, quiet, "nas-4", "1014", login["a4b"], "one",
        long_ago, heard, 300 * G,
    )  # fmt: skip
    for nas in ("nas-5x", "nas-5y"):  # one session under two server names
        held("a5", nas, "1005", 40 * G + e)
    # the second name was last heard 28 hours before the first
    first_day = filled.at(2, 9, 7)
    held("a5b", "nas-6x", "1006", 40 * G + e, began=first_day)
    held("a5b", "nas-6y", "1006", 40 * G + e, began=first_day,
         heard=filled.at(2, 9, 8))  # fmt: skip
    held("a6", "nas-7", "1007", 10 * G + e, via=None)
    for number in range(5):  # open, nothing heard for two days
        old_session(
            database, organisation, "nas-8", f"108{number}", f"gone-{number}",
            "old", filled.at(2, 8, 7), filled.at(2, 8), G,
        )  # fmt: skip
    held("a6b", "nas-8", "1008", 40 * G + e, via="new")
    for via in ("one", "two"):  # MF06: one session, counted over both
        held("a15", "nas-15", "1015", 40 * G + e, via=via)
    for case, number in (("a16n", "1016"), ("a16c", "1017")):
        held(
            case, "nas-16", number, 40 * G + e,
            began=filled.at(1, 31, 18), heard=filled.at(1, 31, 23),
        )  # fmt: skip

    def january(case: str, size: int) -> None:
        old_use(
            company, database, company.services[case], "nas-jan", f"jan-{case}",
            filled.at(1, 10, 9), filled.at(1, 10), size, size, zone,
        )  # fmt: skip

    january("a7", 80 * G + e)
    for case in ("a8", "a8b1", "a8b2", "a9a", "a9b", "a10"):
        january(case, 105 * G)
    january("a16c", 65 * G - e)
    ((day,),) = rows(
        database,
        "SELECT id FROM mod_usage.usage_days WHERE service_id = :s",
        s=company.services["a7"],
    )
    superuser(
        database,
        "INSERT INTO mod_usage.usage_day_corrections (id, tenant_id, day_id,"
        " delta_bytes, reason, corrected_by, corrected_at) VALUES"
        " (gen_random_uuid(), :t, :d, :g, 'read off the equipment', 'walk', now())",
        {"t": organisation, "d": day, "g": G},
    )
    superuser(
        database,
        "UPDATE mod_usage.usage_days SET correction_bytes = :g,"
        " total_bytes = total_bytes + :g WHERE id = :d",
        {"g": G, "d": day},
    )


def _say_after(filled: Filled, company: Company) -> None:
    cast, e, login = company.cast, company.extra, company.logins
    began, noon = filled.at(2, 10, 7), filled.at(2, 10)

    def one(
        case: str,
        nas: str,
        number: str,
        octets: int,
        *,
        via: str = "one",
        start: datetime = began,
        at: datetime = noon,
        kind: str = "interim",
    ) -> None:
        say(cast, nas, number, login[case], via, start, at, octets, kind)

    long_ago = noon - timedelta(days=75)
    one("a1", "nas-1", "1001", 45 * G + e)
    one("a2", "nas-2", "1002", 45 * G + e, at=filled.at(2, 10, 11, 30), kind="stop")
    one("a4a", "nas-4", "1004", 905 * G + e, start=long_ago)
    one("a4b", "nas-4", "1014", 305 * G, start=long_ago, at=filled.at(2, 10, 11, 59))
    one("a4b", "nas-4", "1014", 310 * G, start=long_ago)
    for nas in ("nas-5x", "nas-5y"):
        one("a5", nas, "1005", 45 * G + e)
    one("a5b", "nas-6x", "1006", 45 * G + e, start=filled.at(2, 9, 7))
    one("a6", "nas-7", "1007", 30 * G + e)
    one("a6b", "nas-8", "1008", 45 * G + e, via="new")
    for via in ("one", "two"):
        one("a15", "nas-15", "1015", 45 * G + e, via=via)
    for case, number in (("a16n", "1016"), ("a16c", "1017")):
        one(
            case, "nas-16", number, 45 * G + e,
            start=filled.at(1, 31, 18), at=filled.at(1, 31, 23, 30),
        )  # fmt: skip


def _run(cast: Cast, jobs: tuple[str, ...]) -> None:
    cast.run_job("usage", "count_usage")
    for job in jobs:
        cast.run_job("usage_rating", job)


@pytest.fixture(scope="module")
def filled(database: dict[str, str]) -> Iterator[Filled]:
    worlds = _own_company(database)
    world = next(worlds)
    casts = [
        cast_of(world, database, organisation)
        for organisation in (world.organisation, world.other_organisation)
    ]
    companies = [
        made_company(cast, extra, _NAMES)
        for cast, extra in zip(casts, (0, G), strict=True)
    ]
    zone = zone_of(casts[0])
    assert isinstance(zone, ZoneInfo)
    made = Filled(database, zone, companies, third_organisation(database))
    casts.append(cast_of(world, database, made.third))
    for company in companies:
        _priced(made, company)

    take_down(database, FROM_0008)
    for company in companies:
        _old_rows(made, company)
        made.before[company.organisation] = closed_figures(
            database, company.organisation, _FEB
        )
    bring_up(database)
    made.stepped = rows(
        database, "SELECT nas_ref FROM mod_netaccess.counting_connections"
    )
    for cast in casts:
        cast.engine.dispose()  # no plan kept from before the columns came

    later = timedelta(minutes=1)  # what is said under a clock is counted after it
    with charging():
        with clock(made.at(2, 10)):
            for company in companies:
                _say_after(made, company)
        with clock(made.at(2, 10) + later):
            for company in companies:
                _run(company.cast, ())
                _run(company.cast, ("rate_usage", "rate_usage"))
            _run(casts[2], ())
        # A5b: the second name says it later; never counted again
        with clock(made.at(2, 10) + 2 * later):
            for company in companies:
                say(
                    company.cast, "nas-6y", "1006", company.logins["a5b"], "one",
                    made.at(2, 9, 7), made.at(2, 10), 45 * G + company.extra,
                )  # fmt: skip
        with clock(made.at(2, 10) + 3 * later):
            for company in companies:
                _run(company.cast, ())
        for company in companies:
            for _ in range(2):
                company.cast.run_job("usage_rating", "settle_orders")
            made.after[company.organisation] = closed_figures(
                database, company.organisation, _FEB
            )
        with clock(made.at(3, 5)):
            for company in companies:
                for at, octets in (
                    (made.at(2, 28, 23, 55), 45 * G + company.extra),
                    (made.at(3, 1, 0, 5), 47 * G + company.extra),
                ):
                    for via in ("one", "two"):
                        say(
                            company.cast, "nas-15", "1015", company.logins["a15"],
                            via, made.at(2, 10, 7), at, octets,
                        )  # fmt: skip
        with clock(made.at(3, 5) + later):
            for company in companies:
                _run(company.cast, ("rate_usage", "rate_usage"))
        with clock(made.at(4, 5)):
            for company in companies:
                for via in ("one", "two"):
                    say(
                        company.cast, "nas-15", "1015", company.logins["a15"], via,
                        made.at(2, 10, 7), made.at(3, 20), 152 * G + company.extra,
                    )  # fmt: skip
        with clock(made.at(4, 5) + later):
            for company in companies:
                _run(company.cast, ("rate_usage", "rate_usage"))
        for company in companies:
            made.april[company.organisation] = closed_figures(
                database, company.organisation, _FEB
            )
    yield made
    for cast in casts:
        cast.close()
    next(worlds, None)


def _used(
    filled: Filled,
    company: Company,
    case: str,
    month: date = _FEB,
    column: str = "total_bytes",
) -> int:
    return int(
        rows(
            filled.database,
            f"SELECT coalesce(sum({column}), 0) FROM mod_usage.usage_days"  # noqa: S608
            " WHERE service_id = :s AND day >= :f AND day < :t",
            s=company.services[case],
            f=month,
            t=(month + timedelta(days=32)).replace(day=1),
        )[0][0]
    )


def _counting(filled: Filled, company: Company, nas: str) -> list[Any]:
    return rows(
        filled.database,
        "SELECT connection_ref, chosen_by, from_at FROM"
        " mod_netaccess.counting_connections WHERE tenant_id = :t AND nas_ref = :n",
        t=company.organisation,
        n=nas,
    )


def _never(filled: Filled, company: Company, number: str) -> list[str]:
    return [
        row.nas_ref
        for row in rows(
            filled.database,
            "SELECT nas_ref FROM mod_netaccess.sessions WHERE tenant_id = :t"
            " AND session_ref = :n AND use_state = 'never'",
            t=company.organisation,
            n=number,
        )
    ]


def _month(filled: Filled, company: Company, case: str) -> Any:
    ((found,),) = rows(
        filled.database,
        "SELECT to_jsonb(u) FROM mod_usage_rate.usage_months u"
        " WHERE service_id = :s AND period_start = :p",
        s=company.services[case],
        p=_JAN,
    )
    return found


def test_a1_an_open_session_goes_on_above_what_was_counted(filled: Filled) -> None:
    for company in filled.companies:
        assert _used(filled, company, "a1") == 45 * G + company.extra
        (chosen,) = _counting(filled, company, "nas-1")
        assert (chosen.connection_ref, chosen.chosen_by) == ("one", "upgrade")
        assert chosen.from_at == filled.at(2, 10, 11)
        ((countable,),) = rows(
            filled.database,
            "SELECT countable_from FROM mod_usage.usage_feed_places"
            " WHERE tenant_id = :t",
            t=company.organisation,
        )
        assert countable == _MAR


def test_a2_a_stop_dated_before_it_was_read_is_counted(filled: Filled) -> None:
    for company in filled.companies:
        assert _used(filled, company, "a2") == 45 * G + company.extra
        states = rows(
            filled.database,
            "SELECT state FROM mod_netaccess.sessions WHERE tenant_id = :t"
            " AND nas_ref = 'nas-2'",
            t=company.organisation,
        )
        assert [row.state for row in states] == ["closed"]


def test_a3_a_stop_kept_and_never_counted_stays_uncounted(filled: Filled) -> None:
    """Known: 3 GB are lost, and the upgrade's words say to let usage count
    once right before."""
    for company in filled.companies:
        assert _used(filled, company, "a3") == 40 * G + company.extra


def test_a4_old_sessions_count_only_what_comes_after(filled: Filled) -> None:
    for company in filled.companies:
        assert _used(filled, company, "a4a") == 905 * G + company.extra
        assert _used(filled, company, "a4b") == 5 * G
        unread = rows(
            filled.database,
            "SELECT unread_since FROM mod_usage.usage_session_reports"
            " WHERE service_id = :s ORDER BY reported_at",
            s=company.services["a4b"],
        )
        assert [row.unread_since is None for row in unread] == [False, True]


def test_a5_one_session_under_two_names_counts_once_from_now(filled: Filled) -> None:
    for company in filled.companies:
        assert _used(filled, company, "a5") == 85 * G + 2 * company.extra
        assert len(_never(filled, company, "1005")) == 1


def test_a5b_a_name_not_heard_for_a_day_silences_nobody(filled: Filled) -> None:
    for company in filled.companies:
        assert _used(filled, company, "a5b") == 85 * G + 2 * company.extra
        assert _never(filled, company, "1006") == ["nas-6y"]


def test_a6_the_first_named_report_chooses(filled: Filled) -> None:
    assert "nas-7" not in [row.nas_ref for row in filled.stepped]
    for company in filled.companies:
        (chosen,) = _counting(filled, company, "nas-7")
        assert (chosen.connection_ref, chosen.chosen_by) == ("one", "first report")
        assert _used(filled, company, "a6") == 30 * G + company.extra


def test_a6b_a_connection_quiet_for_two_days_is_not_chosen(filled: Filled) -> None:
    for company in filled.companies:
        (chosen,) = _counting(filled, company, "nas-8")
        assert (chosen.connection_ref, chosen.chosen_by) == ("new", "upgrade")
        assert _used(filled, company, "a6b") == 45 * G + company.extra


def test_a15_one_session_over_two_connections_counts_once(filled: Filled) -> None:
    for company in filled.companies:
        assert _used(filled, company, "a15") == 85 * G + 2 * company.extra


def test_a13_the_first_month_charged_is_march(filled: Filled) -> None:
    for company in filled.companies:
        assert _used(filled, company, "a15", _MAR) == 105 * G
        assert _used(filled, company, "a15", _MAR, "unclear_bytes") == 2 * G
        service_id = company.services["a15"]
        found = rows(
            filled.database,
            "SELECT usage_reference, quantity, net_amount FROM"
            " mod_usage_rate.rated_usage_obligations WHERE service_reference = :s",
            s=str(service_id),
        )
        assert [tuple(row) for row in found] == [
            (f"{service_id}:{_MAR.isoformat()}:1", 5, 500)
        ]
        with company.cast.staff("desk", of(CHARGE)) as ctx:
            billed = _billed(ctx, service_id)
            assert billed is not None and billed.invoice_id is not None
            assert billed.pre_tax_amount.amount == Decimal("500.00")
            assert billed.total_amount.amount == Decimal("500.00")


def test_a7_a_month_settled_at_nothing_stays_so(filled: Filled) -> None:
    for company in filled.companies:
        month = _month(filled, company, "a7")
        assert (month["settled_as"], month["uncharged"]) == ("nothing", False)
        assert month["amount"] is None
        with company.cast.staff("office", frozenset()) as ctx:
            assert differences(ctx.db, ctx.tenant_id, company.services["a7"]) == []


def test_a8_an_invoiced_month_keeps_its_one_invoice(filled: Filled) -> None:
    for company in filled.companies:
        month = _month(filled, company, "a8")
        assert (month["settled_as"], month["uncharged"]) == ("charged", False)
        with company.cast.staff("desk", of(CHARGE)) as ctx:
            obligation = _obligation(ctx.db, company.services["a8"])
            assert (obligation.quantity, obligation.net_amount) == (5, 500)
            billed = _billed(ctx, company.services["a8"])
            assert billed.pre_tax_amount.amount == Decimal("500.00")
            assert billed.total_amount.amount == Decimal("500.00")
            assert not billed.credited_in_full
        found = rows(
            filled.database,
            "SELECT 1 FROM mod_usage_rate.usage_credits WHERE service_id = :s",
            s=company.services["a8"],
        )
        assert found == []


def test_a8b_an_approved_credit_waits_again_and_a_given_one_stays(
    filled: Filled,
) -> None:
    for company in filled.companies:
        before = filled.before[company.organisation]["invoices"]
        after = filled.after[company.organisation]["invoices"]
        assert after.keys() == before.keys()  # no run gives a credit note
        found = {
            service_id: (state, credit)
            for service_id, state, credit in rows(
                filled.database,
                "SELECT service_id, state, id FROM mod_usage_rate.usage_credits"
                " WHERE tenant_id = :t",
                t=company.organisation,
            )
        }
        assert {service: state for service, (state, _) in found.items()} == {
            company.services["a8b1"]: "waiting",
            company.services["a8b2"]: "credited",
        }
        # January is from before the new count: the person's press gives it
        credit = found[company.services["a8b1"]][1]

        def press(key: str, company: Company = company, credit: UUID = credit) -> None:
            rights = of(CHARGE) | {APPROVE, "usage_rating.credit.read"}
            with company.cast.staff("desk", rights) as ctx:
                carry_out(
                    ctx,
                    UsageCredit,
                    "approve",
                    credit,
                    key=key,
                    values={"seen": "waiting"},
                )

        press(f"a8b:{company.organisation}")
        given = rows(
            filled.database,
            "SELECT grand_total FROM mod_billing.documents"
            " WHERE tenant_id = :t AND document_kind = 'credit_note'",
            t=company.organisation,
        )
        assert [row.grand_total for row in given] == [Decimal("200")]
        with pytest.raises(ActionRefused):
            press(f"a8b:again:{company.organisation}")


def test_a9_failed_and_uncharged_months_are_never_asked(filled: Filled) -> None:
    for company in filled.companies:
        for case, amount in (("a9a", None), ("a9b", 500)):
            month = _month(filled, company, case)
            assert (month["state"], month["uncharged"], month["amount"]) == (
                "before_upgrade",
                True,
                amount,
            )
            with company.cast.staff("desk", of(CHARGE) | {APPROVE}) as ctx:
                with pytest.raises(ActionRefused):
                    carry_out(
                        ctx,
                        UsageMonth,
                        "charge_month",
                        UUID(month["id"]),
                        key=f"press:{month['id']}",
                    )
        with company.cast.staff("desk", of(CHARGE)) as ctx:
            obligation = _obligation(ctx.db, company.services["a9b"])
            asked = charge_state(ctx.db, ctx.tenant_id, key_of(obligation.id))
            assert asked is None


def test_a10_another_systems_month_is_not_listed_as_ours(filled: Filled) -> None:
    for company in filled.companies:
        month = _month(filled, company, "a10")
        assert (month["state"], month["detail"]) == ("nothing", "elsewhere")
        assert (month["uncharged"], month["amount"]) == (False, None)
        with company.cast.staff("desk", of(CHARGE)) as ctx:
            obligation = _obligation(ctx.db, company.services["a10"])
            asked = charge_state(ctx.db, ctx.tenant_id, key_of(obligation.id))
            assert asked is None


def test_a11_no_closed_figure_moved(filled: Filled) -> None:
    """In February, and again after the April run, which looks at January once
    more. A16's day, which a late report raises, is judged by itself; by April
    A13's obligation and invoice are the one new paper."""
    for company in filled.companies:
        before = filled.before[company.organisation]
        late = {str(company.services[case]) for case in ("a16n", "a16c")}
        march = str(company.services["a15"])
        with company.cast.staff("desk", of(CHARGE)) as ctx:
            a13 = str(_billed(ctx, company.services["a15"]).invoice_id)
        for when, after in (
            ("february", filled.after[company.organisation]),
            ("april", filled.april[company.organisation]),
        ):
            for name in ("days", "corrections", "obligations", "credits", "months"):
                for key, stood in before[name].items():
                    if name == "days" and stood["service_id"] in late:
                        continue
                    assert after[name][key] == stood, (when, name, key)
            added = {
                key
                for key, row in after["obligations"].items()
                if when == "april" and row["service_reference"] == march
            }
            assert after["obligations"].keys() - added == before["obligations"].keys()
            for name in ("corrections", "credits"):
                assert after[name].keys() == before[name].keys(), (when, name)
            for key, stood in before["invoices"].items():
                assert after["invoices"][key] == stood, (when, key)
            new = after["invoices"].keys() - before["invoices"].keys()
            if when == "april":
                assert a13 in new
                new -= {a13}
            assert not new, (when, new)
    countable = rows(
        filled.database,
        "SELECT countable_from FROM mod_usage.usage_feed_places WHERE tenant_id = :t",
        t=filled.third,
    )
    assert [row.countable_from for row in countable] == [None]


def test_a16_a_late_report_raises_its_day_and_no_closed_month(filled: Filled) -> None:
    for company in filled.companies:
        for case, mark in (("a16n", "nothing"), ("a16c", "charged")):
            ((late,),) = rows(
                filled.database,
                "SELECT total_bytes FROM mod_usage.usage_days"
                " WHERE service_id = :s AND day = :d",
                s=company.services[case],
                d=date(2026, 1, 31),
            )
            assert late == 45 * G + company.extra
            month = _month(filled, company, case)
            assert month["settled_as"] == mark
        with company.cast.staff("desk", of(CHARGE)) as ctx:
            obligation = _obligation(ctx.db, company.services["a16c"])
            assert (obligation.quantity, obligation.net_amount) == (5, 500)
            billed = _billed(ctx, company.services["a16c"])
            assert billed.pre_tax_amount.amount == Decimal("500.00")
            assert billed.total_amount.amount == Decimal("500.00")
        asked = rows(
            filled.database,
            "SELECT 1 FROM mod_usage_rate.rated_usage_obligations"
            " WHERE service_reference = :s",
            s=str(company.services["a16n"]),
        )
        assert asked == []
        assert _month(filled, company, "a16n")["amount"] is None
