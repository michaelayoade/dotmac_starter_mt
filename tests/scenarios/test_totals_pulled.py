"""Sub's totals are read over the wire: a connection with a read key, the daily
totals list switched on, one read brings an invoice total and a credit note, the
next continues from the cursor, and a total for a month that has been locked
since is booked in the next open one. The other app is a stand-in on this
computer, so plain HTTP is a developer's setting, switched on inside the walk.

Nothing else is stood in: in particular the contract of the capability that
reads the list is the application's own. The control figure is made by billing's
own hand from the same totals and read from its published list; only the minute
that list holds a fresh row back is left out. Written new, not run.
"""

from __future__ import annotations

import json
import socket
import threading
from calendar import monthrange
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import pytest
from dotmac_accounting import control_figures, total_vat
from dotmac_accounting.models import (
    ControlFigureReceived,
    FiscalPeriod,
    JournalEntry,
)
from dotmac_billing import control_figure
from dotmac_billing.models import ControlFigureMade, DailyTotalMade
from dotmac_connector_app_feed import CAPABILITY
from dotmac_connector_app_feed.client import KEY_BINDING
from dotmac_connector_app_feed.plugin import AppFeedPlugin
from dotmac_durable_timers import worker
from dotmac_durable_timers.models import SCHEMA as TIMERS_SCHEMA
from dotmac_integration import (
    ConnectorRegistry,
    NetworkTarget,
    add_binding,
    create_draft,
    enable,
    ensure_polling_checkpoint,
    flows,
    put_config_revision,
    put_connector_secret,
    set_binding_enabled,
    tasks,
)
from dotmac_integration.app_feed import (
    FEED_FORMAT,
    FORMAT_HEADER,
    KEY_HEADER,
    RESOURCE_HEADER,
    RESTORE_HEADER,
    SOURCE_HEADER,
)
from dotmac_kernel import resource_api
from dotmac_kernel import settings_crypto as sc
from dotmac_kernel.config import settings
from dotmac_kernel.idempotency import fingerprint_of
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.commands import planted, tenant_session
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from tests.scenarios.books import closing_day, open_books
from tests.scenarios.journey import Held, carry_out
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import SETUP
from tests.test_integration_organisation_pg import _activate, _key

_LIST = "daily_totals"
_READ_KEY = "made-up-read-" + "key"


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    key = _key("ak-totals")  # a made-up app key, to seal the read key
    sc.install_app_keys([key])
    _activate(database["super"], key.key_id)
    yield made
    sc.clear_app_keys()
    made.close()


class _Sub:
    """The other application: its totals in pages, one page for each cursor."""

    def __init__(self) -> None:
        self.pages: dict[str, list[dict]] = {}
        self.asked: list[tuple[str, str]] = []  # (cursor, read key sent)
        self.mark = ""  # its restore mark; said only where it has one

    def publish(self, after: str, contents: list[dict]) -> None:
        self.pages[after] = contents

    def page(self, after: str) -> dict:
        contents = self.pages.get(after, [])
        now = datetime.now(UTC)
        items = [
            {
                "id": content["document"][1],
                "version": 1,
                "deleted": False,
                "updated_at": (now + timedelta(microseconds=at)).isoformat(),
                "record": content,
            }
            for at, content in enumerate(contents)
        ]
        here = f"after-{contents[-1]['number']}" if items else after or None
        return {
            "items": items,
            "next_cursor": here,
            "has_more": False,
            "horizon": now.isoformat(),
            "fence": "complete",
        }


@contextmanager
def _serving(sub: _Sub) -> Iterator[tuple[str, int]]:
    class _Answers(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            after = parse_qs(urlsplit(self.path).query).get("after", [""])[0]
            sub.asked.append((after, self.headers.get(KEY_HEADER, "")))
            body = json.dumps(sub.page(after)).encode()
            self.send_response(200)
            for name, value in (
                (FORMAT_HEADER, FEED_FORMAT),
                (SOURCE_HEADER, "made_up_sub"),
                (RESOURCE_HEADER, _LIST),
                ("Content-Type", "application/json"),
                ("Content-Length", str(len(body))),
                *([(RESTORE_HEADER, sub.mark)] if sub.mark else []),
            ):
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args: object) -> None:
            return None

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Answers)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[:2]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(10)


def _total(number: int, day: date, debit: str, credit: str, amount: str) -> dict:
    keys = [["revenue_class", "services"]]

    def line(role: str, side: str) -> list:
        said = keys if role == "revenue" else []
        money = (amount, "0") if side == "debit" else ("0", amount)
        return [f"role:{role}", *money, [], said]

    return {
        "number": number,
        "owner": "billing",
        "document": ["daily_total", str(uuid4())],
        "members": [f"one-{number}"],
        "day": day.isoformat(),
        "currency": "NGN",
        "lines": [line(debit, "debit"), line(credit, "credit")],
    }


def _published_figure(cast: Cast, totals: list[dict], number: int = 1) -> dict:
    """The control figure of that number after these totals, one made each night,
    as another application reads it.
    Made where the sender keeps its own, and not kept: here one database is both."""
    apart = cast.engine.execution_options(isolation_level="REPEATABLE READ")
    with Session(apart) as db:
        db.execute(
            text("SELECT set_config('app.current_tenant', :t, true)"),
            {"t": str(cast.organisation)},
        )
        now = datetime.now(UTC)
        for total in totals:
            db.add(
                DailyTotalMade(
                    tenant_id=cast.organisation,
                    number=total["number"],
                    day=date.fromisoformat(total["day"]),
                    currency=total["currency"],
                    content=total,
                    checksum=fingerprint_of(total),
                    made_at=now,
                )
            )
        db.flush()
        high = control_figure.highest_totals(db, cast.organisation)
        # the figure of today is made tomorrow
        for night in range(1, number + 1):
            assert control_figure.make_control_figure(
                db, cast.organisation, now + timedelta(days=night), [], high
            )
        row = db.scalars(
            select(ControlFigureMade).where(
                ControlFigureMade.tenant_id == cast.organisation,
                ControlFigureMade.number == number,
            )
        ).one()
        record = dict(control_figure.DECLARATION.serialize(row))
        page = SimpleNamespace(as_dict=lambda: {"items": [{"record": record}]})
        path = resource_api.feed_path(control_figure.RESOURCE)
        (route,) = (r for r in control_figure.router.routes if r.path == path)
        with (
            planted(resource_api, "changes_page", lambda *a, **k: page),
            planted(resource_api, "_FEED_MARK", [lambda db, principal: ("", False)]),
        ):
            answer = route.endpoint(db=db, principal=None)
        db.rollback()
    return json.loads(answer.body)["items"][0]["record"]


@pytest.mark.journey("E11")
def test_the_totals_are_read_over_the_wire(cast: Cast) -> None:
    with (
        planted(settings, "environment", "development"),  # plain HTTP to here
        _serving(sub := _Sub()) as where,
    ):
        _walk(cast, sub, where)


def _connected(cast: Cast, registry: ConnectorRegistry, run: str) -> tuple[UUID, UUID]:
    """The connection, as its page saves it, and the list switched on."""

    def session():  # type: ignore[no-untyped-def]
        return tenant_session(cast.engine, cast.organisation)

    with session() as db:
        connection = create_draft(
            db,
            registry=registry,
            connector_key="app_feed",
            name=f"sub {run[:8]}",
            tenant_id=cast.organisation,
        )
        targets = (NetworkTarget("127.0.0.0/8", "tcp", 443, 443),)
        put_connector_secret(
            db, connection, "read-key", _READ_KEY, network_targets=targets
        )
        binding = add_binding(
            db, connection, registry=registry, capability_id=CAPABILITY
        )
        put_config_revision(
            db,
            connection,
            registry=registry,
            config={
                "address": "127.0.0.1",
                "port": 443,
                "source_application": "made_up_sub",
            },
            secret_refs={KEY_BINDING: "read-key"},
            network_targets=targets,
        )
        enable(db, connection, registry=registry, secrets={KEY_BINDING: _READ_KEY})
        set_binding_enabled(db, connection, binding, registry=registry, enabled=True)
        checkpoint = ensure_polling_checkpoint(
            db,
            capability_binding_id=binding.id,
            job_key=_LIST,
            registry=registry,
            tenant_id=cast.organisation,
        ).checkpoint.id
        connection_id = connection.id
    with cast.acting("administrator", "admin") as ctx:
        flows.set_flow_settings(
            ctx.db,
            tenant_id=ctx.tenant_id,
            connection_id=connection_id,
            flow_code=_LIST,
            given={
                "enabled": True,
                "interval_seconds": 0,
                "batch_limit": 50,
                "max_retry_wait_seconds": 900,
                "max_lag_minutes": 15,
            },
            actor_party_id=UUID(ctx.actor_id),
        )

    return connection_id, checkpoint


def _walk(cast: Cast, sub: _Sub, where: tuple[str, int]) -> None:
    held = Held()
    key = f"walk:{held.run}"
    today = datetime.now(UTC).date()
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")

    def connect(address: tuple[str, int], timeout: float) -> socket.socket:
        return socket.create_connection(where, timeout)

    registry = ConnectorRegistry((AppFeedPlugin(connect=connect),))

    def session():  # type: ignore[no-untyped-def]
        return tenant_session(cast.engine, cast.organisation)

    connection, checkpoint = _connected(cast, registry, held.run)

    class _Sessions:
        transaction = staticmethod(session)

    def read() -> None:
        with planted(tasks, "connector_registry", lambda: registry):
            said = tasks.poll(
                _Sessions(),
                tasks.PollArgs(checkpoint_id=checkpoint),
                SimpleNamespace(tenant_id=cast.organisation),
            )
        assert (said["outcome"], said["set_aside"]) == ("read", 0), said
        _book_queued(cast)

    def booked(name: str) -> Decimal:
        with cast.acting("accounts", "accountant") as ctx:
            return balance(ctx, held.ids[f"account:{name}"])

    # an invoice total and a credit note, in one page
    sub.publish(
        "",
        [
            _total(1, today, "receivable", "revenue", "200.00"),
            _total(2, today, "revenue", "receivable", "20.00"),
        ],
    )
    read()
    assert booked("receivable") == Decimal("180.00")
    assert booked("revenue") == Decimal("-180.00")

    # the month before is closed and locked; its total arrives afterwards
    late = closing_day()
    with cast.acting("controller", "head_of_finance") as ctx:
        month = ctx.db.scalars(
            select(FiscalPeriod.id).where(
                FiscalPeriod.tenant_id == ctx.tenant_id,
                FiscalPeriod.start_date <= late,
                FiscalPeriod.end_date >= late,
            )
        ).one()
        # the sender says nothing more is to come up to the end of that month
        body = _published_figure(cast, sub.pages[""])
        assert body["high"] == {"NGN": 2} and body["day"] == today.isoformat()
        assert "vat_from" in body, "this application has Tax: the day is said"
        control_figures.receive(
            ctx.db,
            SimpleNamespace(
                tenant_id=cast.organisation,
                installation_id=connection,
                payload={"record": body, "source_application": "made_up_sub"},
            ),
        )
        carry_out(ctx, FiscalPeriod, "close", UUID(str(month)), key=f"{key}:close")
    with cast.acting("controller", "head_of_finance") as ctx:
        carry_out(ctx, FiscalPeriod, "lock", UUID(str(month)), key=f"{key}:lock")
    sub.publish("after-2", [_total(3, late, "receivable", "revenue", "100.00")])
    read()
    assert booked("receivable") == Decimal("280.00")
    with cast.acting("accounts", "accountant") as ctx:
        posted = ctx.db.scalars(
            select(JournalEntry.posting_date).where(
                JournalEntry.tenant_id == ctx.tenant_id,
                JournalEntry.source_document_kind == "daily_total",
                JournalEntry.entry_date == late,
            )
        ).one()
    last = late.replace(day=monthrange(late.year, late.month)[1])
    assert posted > last, f"booked inside the locked month: {posted}"

    # the next read asks from where the last ended, with the key, and takes
    # nothing twice; the connection's page says when it last read
    read()
    assert [after for after, _ in sub.asked] == ["", "after-2", "after-3"]
    assert {sent for _, sent in sub.asked} == {_READ_KEY}
    assert booked("receivable") == Decimal("280.00")
    _the_day_is_changed_there(cast, sub.pages[""], connection)
    with session() as db:
        last_read = db.execute(
            text(
                "SELECT last_success_at FROM mod_intg.tenant_polling_checkpoints"
                " WHERE id = :c"
            ),
            {"c": checkpoint},
        ).scalar()
    assert last_read is not None


def _the_day_is_changed_there(cast: Cast, totals: list[dict], connection: UUID) -> None:
    """The day VAT is handed over is changed at the sender after its first figure:
    the next one is taken and says it, and the books stop a filing until both say
    the same (D-2477)."""
    today = datetime.now(UTC).date()
    day = date(today.year + 1, 1, 1).isoformat()  # begins a period of any length

    def set_to(value: str) -> None:
        with cast.staff("setup", SETUP) as ctx:
            upsert_by_key(
                ctx.db,
                SettingDomain("tax"),
                "returns_filed_from",
                value,
                tenant_id=ctx.tenant_id,
            )

    def stopped() -> str:
        with tenant_session(cast.engine, cast.organisation) as db:
            return total_vat._filing_stops(db, cast.organisation, today, today)

    assert "hands VAT over from" not in stopped()
    set_to(day)
    second = _published_figure(cast, totals, number=2)
    set_to("")  # one database is both: here nothing was changed
    assert (second["number"], second["vat_from"]) == (2, day)
    for _ in range(2):  # the same figure again is nothing
        with tenant_session(cast.engine, cast.organisation) as db:
            control_figures.receive(
                db,
                SimpleNamespace(
                    tenant_id=cast.organisation,
                    installation_id=connection,
                    payload={"record": second, "source_application": "made_up_sub"},
                ),
            )
    with tenant_session(cast.engine, cast.organisation) as db:
        kept = db.scalars(
            select(ControlFigureReceived.content)
            .where(ControlFigureReceived.tenant_id == cast.organisation)
            .order_by(ControlFigureReceived.number)
        ).all()
    assert [one["vat_from"] for one in kept] == ["", day]
    assert stopped() == (
        f"the sending application hands VAT over from {day}, here it is no day: "
        "set the same day in both"
    )


def _book_queued(cast: Cast) -> None:
    """What the task runner does with the totals one read queued."""

    class _Runtime:
        def tenant_session(self, tenant_id: UUID):  # type: ignore[no-untyped-def]
            return tenant_session(cast.engine, tenant_id)

    while True:
        token = uuid4()
        with tenant_session(cast.engine, cast.organisation) as db:
            found = db.execute(
                text(
                    f"UPDATE {TIMERS_SCHEMA}.task_runs SET status = 'running',"  # noqa: S608
                    " run_token = :token, wake_event_id = NULL,"
                    " lease_until = now() + interval '90 seconds'"
                    f" WHERE id = (SELECT id FROM {TIMERS_SCHEMA}.task_runs"
                    " WHERE dedupe_key LIKE 'accounting.total:%' AND status NOT IN"
                    " ('succeeded', 'failed', 'running') LIMIT 1)"
                    " RETURNING id, args"
                ),
                {"token": token},
            ).first()
        if found is None:
            return
        outcome = worker.execute(
            _Runtime(),
            None,
            tenant_id=cast.organisation,
            run_id=found.id,
            token=token,
            attempt=1,
            kind="task",
            task="accounting:book_daily_total",
            args=dict(found.args),
        )
        assert outcome["outcome"] == "succeeded", outcome
