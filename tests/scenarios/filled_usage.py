"""A filled installation from the version before one counting connection, for
the upgrade cases (the 201st's section 1).

The company, its services, logins, prices and invoice are made with today's code
and the pages, at heads: drafting a login writes a column that isn't there at the
old steps. The three branches are then taken down to the old steps, what is
gone is asserted, and every session, report and day is written as SQL text with
the old columns only, as the version before kept it. Days are fixed in the past
and the jobs are told the time. Written new, not run.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, tzinfo
from typing import Any
from uuid import UUID

import pytest
from alembic.config import Config
from dotmac_kernel.display import settings_display
from dotmac_kernel.testing.commands import tenant_session
from dotmac_kernel.testing.kind_conformance import World
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_money_flows import charging_switch
from dotmac_network_access.contracts import RecordAccounting
from dotmac_network_access.service import record_accounting
from dotmac_usage_rating import jobs as rating_jobs
from sqlalchemy import create_engine, make_url, text

from alembic import command
from tests.past_the_orm import write_past_the_orm
from tests.scenarios.internet_service import (
    another_service,
    internet_service,
    login_of,
)
from tests.scenarios.invoiced import HEAD
from tests.scenarios.journey import Held, make
from tests.scenarios.people import Cast
from tests.test_durable_timers_isolation import _url_for
from tests.test_every_kind import _CONFIG

G = 1_000_000_000

#: (table_schema, table_name, column_name) each step after the old ones adds.
_ADDED = {
    "nac_0009": (
        ("mod_netaccess", "sessions", "use_state"),
        ("mod_netaccess", "accounting_observations", "kept_at"),
        ("mod_netaccess", "counting_connections", "nas_ref"),
    ),
    "nac_0010": (
        ("mod_netaccess", "accounting_observations", "withheld"),
        ("mod_netaccess", "access_logins", "created_at"),
    ),
    "us_0006": (
        ("mod_usage", "usage_days", "unclear_bytes"),
        ("mod_usage", "usage_session_reports", "withheld"),
        ("mod_usage", "usage_feed_places", "read_to"),
    ),
    "ur_0009": (("mod_usage_rate", "usage_months", "settled_as"),),
}


@dataclass(frozen=True)
class Old:
    """The three steps a case starts from."""

    netaccess: str
    usage: str = "us_0005_session_start"
    rating: str = "ur_0008_top_up_lapsed"

    @property
    def steps(self) -> tuple[str, str, str]:
        return (self.netaccess, self.usage, self.rating)

    def added(self) -> list[tuple[str, str, str]]:
        later = ["nac_0010", "us_0006", "ur_0009"]
        if self.netaccess.startswith("nac_0008"):
            later.append("nac_0009")
        return [column for step in later for column in _ADDED[step]]


FROM_0008 = Old("nac_0008_reports_of_no_session")
FROM_0009 = Old("nac_0009_one_counting_connection")


# -- the company -------------------------------------------------------------


@dataclass
class Company:
    cast: Cast
    held: Held
    #: added to the counters, so that the two companies never show one figure
    extra: int
    services: dict[str, UUID] = field(default_factory=dict)
    logins: dict[str, str] = field(default_factory=dict)

    @property
    def organisation(self) -> UUID:
        return self.cast.organisation


def cast_of(world: World, database: dict[str, str], organisation: UUID) -> Cast:
    return Cast(replace(world, organisation=organisation), database)


def third_organisation(database: dict[str, str]) -> UUID:
    """One more, with nothing in it at all."""
    organisation = uuid.uuid4()
    superuser(
        database,
        "INSERT INTO tenants (id, name, slug, is_active)"
        " VALUES (:id, :slug, :slug, true)",
        {"id": organisation, "slug": f"none-{organisation.hex[:12]}"},
    )
    return organisation


def _no_tax(cast: Cast, held: Held, key: str) -> None:
    """``internet_service`` sells with the category "none" and nobody maps it,
    so no invoice would be made: a zero rate, so that net stays the total."""
    code = held.ids[f"code:{key}:tax"]
    with cast.acting(*HEAD) as ctx:
        today = ctx.now.date().isoformat()
        make(
            ctx,
            held,
            f"{key}:rate",
            f"rate:{key}",
            "tax_rule",
            given={
                "tax_code_id": code,
                "version": "1",
                "effective_from": today,
                "effective_to": "",
                "priority": "1",
                "fact_kind": "sale",
                "recognition_basis_code": "invoice",
                "transaction_side": "output",
                "calculation_method": "percentage",
                "rate": "0",
                "fixed_amount": "",
                "inclusive": "false",
                "recoverable_rate": "0",
                "party_category": "",
                "supply_category": "",
                "place_code": "",
                "treatment_code": "zero_rated",
                "calculation_sequence": "100",
                "calculation_base_code": "source_amount",
            },
        )
        make(
            ctx,
            held,
            f"{key}:category",
            f"category:{key}",
            "tax_category_code",
            given={"category": "none", "starts_on": today, "tax_code_id": code},
        )


def made_company(cast: Cast, extra: int, names: tuple[str, ...]) -> Company:
    """A company whose account pays after use, with one service a name."""
    held = Held()
    held.ids["contract_type"] = "postpaid"
    key = f"filled:{held.run}"
    company = Company(cast, held, extra)
    first = internet_service(cast, held, key)
    company.services[names[0]] = first
    _no_tax(cast, held, key)
    with cast.staff("office", frozenset()) as ctx:
        company.logins[names[0]] = login_of(ctx, first).username
    for name in names[1:]:
        made = another_service(cast, held, f"{key}:{name}")
        company.services[name] = made
        with cast.staff("office", frozenset()) as ctx:
            company.logins[name] = login_of(ctx, made).username
    return company


def terms_from(database: dict[str, str], organisation: UUID, day: datetime) -> None:
    """The account's terms held since ``day``: the months asked about are past.
    Kept versions refuse a change, so the rule is set aside for this fixture."""
    engine = create_engine(database["super"])
    with engine.begin() as connection:
        connection.execute(text("SET LOCAL session_replication_role = 'replica'"))
        for table in (
            "billing_account_terms_versions",
            "billing_terms_defaults_versions",
        ):
            write_past_the_orm(
                connection,
                text(
                    f"UPDATE mod_billing.{table} SET effective_from = :day"  # noqa: S608
                    " WHERE tenant_id = :t"
                ),
                {"day": day, "t": organisation},
            )
    engine.dispose()


# -- time --------------------------------------------------------------------


def zone_of(cast: Cast) -> tzinfo:
    with cast.staff("office", frozenset()) as ctx:
        return settings_display(ctx.db, ctx.tenant_id).timezone


@contextmanager
def clock(moment: datetime) -> Iterator[None]:
    """The jobs and the collector's keeping say it is ``moment``."""

    class _Is(type):
        def __instancecheck__(cls, value: object) -> bool:
            return isinstance(value, datetime)

    class _At(datetime, metaclass=_Is):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> datetime:
            return moment.astimezone(tz)

    with pytest.MonkeyPatch.context() as patch:
        for module in (
            "dotmac_network_access.service",
            "dotmac_usage.jobs",
            "dotmac_usage_rating.jobs",
        ):
            patch.setattr(f"{module}.datetime", _At)
        yield


@contextmanager
def charging() -> Iterator[None]:
    """The switch planted on, as the handover walk plants it: it is shut in code
    and no switch record stands behind it."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(
            charging_switch,
            "charging_from",
            stand_in(
                charging_switch.charging_from,
                lambda *a: datetime(2000, 1, 1).date(),
            ),
        )
        patch.setattr(
            rating_jobs,
            "still_charging",
            stand_in(rating_jobs.still_charging, lambda *a: None),
        )
        yield


def report(
    nas: str,
    number: str,
    login: str,
    via: str,
    began: datetime,
    at: datetime,
    octets: int,
    kind: str = "interim",
) -> RecordAccounting:
    """One report as the collector keeps it today."""
    return RecordAccounting(
        login,
        nas,
        number,
        kind,
        octets,
        0,
        max(0, int((at - began).total_seconds())),
        f"radacct:{nas}-{number}-{via}",
        at,
        f"{nas}-{number}-{via}-{kind}-{octets}-{at.isoformat()}",
        connection_ref=via,
        started_at=began,
        stopped_at=at if kind == "stop" else None,
    )


def saved(cast: Cast, *reports: RecordAccounting) -> None:
    """Kept in one save on a connection of its own, as ``app_user``: for a
    second thread, which must plant no stand-ins of ``cast.staff``."""
    with tenant_session(cast.engine, cast.organisation) as db:
        for each in reports:
            record_accounting(db, tenant_id=cast.organisation, command=each)


def say(
    cast: Cast,
    nas: str,
    number: str,
    login: str,
    via: str,
    began: datetime,
    at: datetime,
    octets: int,
    kind: str = "interim",
) -> None:
    with cast.staff("collector", frozenset()) as ctx:
        record_accounting(
            ctx.db,
            tenant_id=ctx.tenant_id,
            command=report(nas, number, login, via, began, at, octets, kind),
        )


# -- the rows of the version before ------------------------------------------


def superuser(database: dict[str, str], statement: str, given: dict[str, Any]) -> None:
    engine = create_engine(database["super"])
    with engine.begin() as connection:
        write_past_the_orm(connection, text(statement), given)
    engine.dispose()


def _insert(database: dict[str, str], table: str, values: dict[str, Any]) -> None:
    columns = ", ".join(values)
    given = ", ".join(f":{name}" for name in values)
    superuser(
        database,
        f"INSERT INTO {table} ({columns}) VALUES ({given})",  # noqa: S608
        values,
    )


def old_session(
    database: dict[str, str],
    organisation: UUID,
    nas: str,
    number: str,
    login: str,
    via: str | None,
    began: datetime,
    heard: datetime,
    octets: int,
    *,
    closed: str | None = None,
    **more: Any,
) -> UUID:
    """``closed``: why, ``accounting-stop`` or ``ended-without-stop``."""
    session = uuid.uuid4()
    _insert(
        database,
        "mod_netaccess.sessions",
        {
            "id": session,
            "tenant_id": organisation,
            "subject_ref": login,
            "nas_ref": nas,
            "session_ref": number,
            "connection_ref": via,
            "state": "closed" if closed else "active",
            "started_at": began,
            "last_seen_at": heard,
            "closed_at": heard if closed else None,
            "closed_reason_code": closed,
            "input_octets": octets,
            "output_octets": 0,
            **more,
        },
    )
    return session


def old_report(
    database: dict[str, str],
    organisation: UUID,
    session: UUID,
    nas: str,
    number: str,
    login: str,
    via: str | None,
    began: datetime,
    at: datetime,
    octets: int,
    *,
    kind: str = "interim",
    **more: Any,
) -> None:
    """A kept observation; every report has one, counted or not."""
    _insert(
        database,
        "mod_netaccess.accounting_observations",
        {
            "id": uuid.uuid4(),
            "tenant_id": organisation,
            "subject_ref": login,
            "nas_ref": nas,
            "session_ref": number,
            "event_kind": kind,
            "input_octets": octets,
            "output_octets": 0,
            "connection_ref": via,
            "session_id": session,
            "session_seconds": int((at - began).total_seconds()),
            "source_ref": f"radacct:{uuid.uuid4().hex}",
            "observed_at": at,
            "fingerprint": uuid.uuid4().hex,
            **more,
        },
    )


def old_use(
    company: Company,
    database: dict[str, str],
    service: UUID,
    source: str,
    name: str,
    began: datetime,
    at: datetime,
    total: int,
    used: int,
    zone: tzinfo,
) -> None:
    """One counted report as usage kept it, its day and the service's meter."""
    organisation = company.organisation
    day = at.astimezone(zone).date()
    ((customer,),) = rows(
        database,
        "SELECT customer_id FROM mod_services.service_instances WHERE id = :s",
        s=service,
    )
    _insert(
        database,
        "mod_usage.usage_session_reports",
        {
            "id": uuid.uuid4(),
            "tenant_id": organisation,
            "source": source,
            "session_ref": name,
            "service_id": service,
            "holder_service_id": service,
            "began_service_id": service,
            "reported_at": at,
            "started_at": began,
            "in_total": total,
            "out_total": 0,
            "used_in": used,
            "used_out": 0,
            "day": day,
            "carried": False,
        },
    )
    superuser(
        database,
        "INSERT INTO mod_usage.usage_days AS d (id, tenant_id, service_id,"
        " customer_id, day, in_bytes, out_bytes, correction_bytes, total_bytes)"
        " VALUES (gen_random_uuid(), :t, :s, :c, :d, :u, 0, 0, :u)"
        " ON CONFLICT (tenant_id, service_id, day) DO UPDATE SET"
        " in_bytes = d.in_bytes + :u, total_bytes = d.total_bytes + :u",
        {"t": organisation, "s": service, "c": customer, "d": day, "u": used},
    )
    superuser(
        database,
        "INSERT INTO mod_usage.usage_meters AS m (id, tenant_id, service_id,"
        " customer_id, last_report_at) VALUES (gen_random_uuid(), :t, :s, :c, :a)"
        " ON CONFLICT (tenant_id, service_id) DO UPDATE SET"
        " last_report_at = greatest(m.last_report_at, :a)",
        {"t": organisation, "s": service, "c": customer, "a": at},
    )


def counted_session(
    company: Company,
    database: dict[str, str],
    zone: tzinfo,
    case: str,
    nas: str,
    number: str,
    began: datetime,
    heard: datetime,
    octets: int,
    *,
    via: str | None = "one",
    **more: Any,
) -> UUID:
    """A session as the version before held it and usage had counted it: a
    report of nothing at its start, then ``octets`` at ``heard``."""
    login = company.logins[case]
    organisation = company.organisation
    session = old_session(
        database, organisation, nas, number, login, via, began, heard, octets, **more
    )
    name = f"{number}#{session.hex}" if via else number
    for at, total, used in ((began, 0, 0), (heard, octets, octets)):
        old_report(
            database, organisation, session, nas, number, login, via, began, at, total
        )
        old_use(
            company, database, company.services[case], nas, name,
            began, at, total, used, zone,
        )  # fmt: skip
    return session


# -- down to the old steps, and up again -------------------------------------


@contextmanager
def migrating(database: dict[str, str]) -> Iterator[Config]:
    name = str(make_url(database["super"]).database)
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv(
            "MIGRATION_DATABASE_URL",
            _url_for(database["super"], name, user="app_admin"),
        )
        yield Config(str(_CONFIG))


def there(database: dict[str, str], columns: list[tuple[str, str, str]]) -> set[Any]:
    found = set()
    for schema, table, column in columns:
        if rows(
            database,
            "SELECT 1 FROM information_schema.columns WHERE table_schema = :s"
            " AND table_name = :n AND column_name = :c",
            s=schema,
            n=table,
            c=column,
        ):
            found.add((schema, table, column))
    return found


def take_down(database: dict[str, str], old: Old) -> None:
    with migrating(database) as config:
        for step in old.steps:
            command.downgrade(config, step)
    assert there(database, old.added()) == set(), "a later step still stands"


def bring_up(database: dict[str, str]) -> None:
    with migrating(database) as config:
        command.upgrade(config, "heads")


# -- what is in the database, read past row security -------------------------


def rows(database: dict[str, str], query: str, **given: object) -> list[Any]:
    engine = create_engine(database["super"])
    try:
        with engine.connect() as connection:
            return list(connection.execute(text(query), given).all())
    finally:
        engine.dispose()


def closed_figures(
    database: dict[str, str], organisation: UUID, first_of_month: object
) -> dict[str, dict[str, Any]]:
    """What stood for the months before ``first_of_month``, by row id."""
    given = {"t": organisation, "m": first_of_month}
    found: dict[str, dict[str, Any]] = {}
    for name, query in (
        (
            "days",
            "SELECT to_jsonb(d) - 'unclear_bytes' - 'unclear_why'"
            " FROM mod_usage.usage_days d WHERE tenant_id = :t AND day < :m",
        ),
        (
            "corrections",
            "SELECT to_jsonb(c) FROM mod_usage.usage_day_corrections c"
            " WHERE tenant_id = :t",
        ),
        (
            "obligations",
            "SELECT to_jsonb(o) FROM mod_usage_rate.rated_usage_obligations o"
            " WHERE tenant_id = :t",
        ),
        (
            "credits",
            "SELECT to_jsonb(c) - 'state' - 'updated_at'"
            " FROM mod_usage_rate.usage_credits c WHERE tenant_id = :t",
        ),
        (
            "invoices",
            "SELECT to_jsonb(d) FROM mod_billing.documents d WHERE tenant_id = :t",
        ),
    ):
        found[name] = {row[0]["id"]: row[0] for row in rows(database, query, **given)}
    months = {}
    for (month,) in rows(
        database,
        "SELECT to_jsonb(u) FROM mod_usage_rate.usage_months u"
        " WHERE tenant_id = :t AND period_start < :m",
        **given,
    ):
        mark = month.get("settled_as")
        if mark is None and not month["detail"]:
            mark = month["state"] if month["state"] in ("charged", "nothing") else None
        months[month["id"]] = (mark, month["amount"])
    found["months"] = months
    return found
