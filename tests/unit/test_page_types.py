"""Declared dashboard, report and step pages: rights, money, all or nothing.

Made-up data only. Written with the code and not yet run.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from dotmac_kernel import page_drafts
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.dataset_query import QueryRefused, asc, field, query_dataset
from dotmac_kernel.dataset_totals import report_totals
from dotmac_kernel.datasets import STAFF, ColumnType, DatasetQuery, Use, Viewer
from dotmac_kernel.lists import ActionField
from dotmac_kernel.models import PageDraft
from dotmac_kernel.page_types import (
    Card,
    Dashboard,
    PageSpecError,
    Report,
    Step,
    Steps,
    StepsRefused,
)
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_staff_workspace import reports, steps
from dotmac_staff_workspace.home_figures import (
    FigureHidden,
    amount_text,
    build_levels,
)
from sqlalchemy import Numeric, String, Uuid, create_engine, event
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column


def _text(key: str) -> LocalizedText:
    return LocalizedText(f"t.{key}", key)


def _steps(finish) -> Steps:
    return Steps(
        code="probe.new",
        title=_text("new"),
        address="/probe/new",
        read="probe.write",
        steps=(
            Step(
                "one",
                _text("one"),
                (ActionField("name", _text("name"), required=True),),
            ),
            Step("two", _text("two"), (ActionField("note", _text("note")),)),
        ),
        finish=finish,
    )


def test_a_page_names_its_right_and_its_address() -> None:
    card = Card("a", _text("a"), "probe.list")
    for address, read in (("probe", "probe.read"), ("/probe/{id}", "x"), ("/p", "")):
        with pytest.raises(PageSpecError):
            Dashboard(
                code="probe.d",
                title=_text("d"),
                address=address,
                read=read,
                parts=(card,),
            )
    with pytest.raises(PageSpecError):
        Report(
            code="probe.r",
            title=_text("r"),
            address="/r",
            read="x",
            data="probe.data",
            columns=("name",),
            totals=("size",),
        )


def test_amounts_are_exact_and_name_their_currency() -> None:
    assert amount_text("XTS", Decimal("1234.5")) == "XTS 1,234.50"
    assert amount_text("XTS", Decimal("0.125000")) == "XTS 0.125"
    assert amount_text("", 7) == "7"


class _Base(DeclarativeBase):
    pass


class _Bill(_Base):
    __tablename__ = "probe_bills"
    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(Uuid())
    unit: Mapped[str] = mapped_column(String(3))
    total: Mapped[Decimal] = mapped_column(Numeric(12, 2))


def _bills():
    shown = Use.LIST | Use.FILE
    return query_dataset(
        code="probe.bills",
        label="Bills",
        permission="probe.read",
        model=_Bill,
        organisation=_Bill.tenant_id,
        key="id",
        every_reader_sees_all=True,
        fields=(
            field("id", _Bill.id, "Id"),
            field("unit", _Bill.unit, "Currency", uses=shown),
            field("total", _Bill.total, "Total", type=ColumnType.MONEY, uses=shown),
        ),
        order=(asc("id"),),
        currencies={"total": "unit"},
    )


def test_the_database_counts_and_adds_up_every_record_per_currency() -> None:
    engine = create_engine("sqlite://")
    _Base.metadata.create_all(engine)
    mine, theirs, data = uuid4(), uuid4(), _bills()
    with Session(engine) as session:
        rows = [(mine, "XTS", "1.50")] * 3000 + [
            (mine, "XXX", "2"),
            (theirs, "XTS", "9"),
        ]
        session.add_all(
            _Bill(id=i, tenant_id=t, unit=u, total=Decimal(v))
            for i, (t, u, v) in enumerate(rows, 1)
        )
        session.flush()
        asked = DatasetQuery(
            Viewer(uuid4(), lambda right: True, STAFF),
            ("id",),
            {},
            None,
            1,
            road=Use.LIST,
        )
        (line,) = report_totals(
            session, TenantScope(mine), data, asked, totals=("total",)
        )
        assert line.count == 3001
        assert line.sums == {
            ("total", "XTS"): Decimal("4500"),
            ("total", "XXX"): Decimal("2"),
        }
        nobody = DatasetQuery(
            Viewer(uuid4(), lambda right: False, STAFF),
            ("id",),
            {},
            None,
            1,
            road=Use.LIST,
        )
        with pytest.raises(QueryRefused):
            report_totals(session, TenantScope(mine), data, nobody, totals=("total",))


def test_an_amount_in_a_step_names_its_currency_and_no_secret_is_drafted() -> None:
    amount = ActionField("amount", _text("amount"), value_type="money")
    unit = ActionField("unit", _text("unit"))
    secret = ActionField("api_key", _text("api_key"))
    other = ActionField("note", _text("note"))
    for first, second, currencies in (
        ((amount, unit), (other,), {}),
        ((secret,), (other,), {}),
    ):
        with pytest.raises(PageSpecError):
            Steps(
                code="probe.s",
                title=_text("s"),
                address="/s",
                read="probe.write",
                steps=(
                    Step("one", _text("one"), first, currencies),
                    Step("two", _text("two"), second),
                ),
                finish=lambda ctx, values: None,
            )
    step = Step("one", _text("one"), (amount, unit), {"amount": "unit"})
    assert steps.step_errors(None, step, {"amount": "10.50"}) == {"unit": "required"}
    assert steps.step_errors(None, step, {"amount": "ten", "unit": "XTS"}) == {
        "amount": "invalid"
    }


def test_a_filter_or_date_that_cannot_be_used_is_refused() -> None:
    data = SimpleNamespace(dated=True, filter_refusal=lambda name, value: "")
    opened = SimpleNamespace(filters=("state",), data=data)
    for params in (
        {"f.secret": "1"},
        {"from": "soon"},
        {"from": "2026-02-01", "to": "2026-01-01"},
    ):
        with pytest.raises(reports._Refused):
            reports._asked(opened, params)
    assert reports._asked(opened, {"f.state": "a", "from": "2026-01-01"}) == (
        {"state": "a"},
        date(2026, 1, 1),
        None,
    )


def test_a_hidden_figure_is_left_out_not_shown_as_zero() -> None:
    from dotmac_kernel.lists import FigureSpec

    figure = FigureSpec("f", _text("f"), "l", "p", "work")
    registry = SimpleNamespace(
        figures=lambda: (figure,), get=lambda code: SimpleNamespace(read="p")
    )

    def read(_):
        raise FigureHidden("f")

    assert (
        build_levels(
            registry,
            lambda code: True,
            read=read,
            label=lambda t: t.default,
            address=lambda f: "",
            retry=lambda f: "",
        )
        == ()
    )


# -- the steps page: all of it or nothing ------------------------------------


@pytest.fixture
def db():
    engine = create_engine("sqlite://")

    # pysqlite needs this for a savepoint to mean one.
    @event.listens_for(engine, "connect")
    def _connect(connection, _):
        connection.isolation_level = None

    @event.listens_for(engine, "begin")
    def _begin(connection):
        connection.exec_driver_sql("BEGIN")

    PageDraft.__table__.create(engine)
    with Session(engine) as session:
        yield session


@pytest.fixture
def quiet(monkeypatch):
    """Rights and drawing are not what these check."""
    who = SimpleNamespace(
        holds=lambda c: True,
        words={"refused": "r"},
        label=lambda t: t.default,
        path="/p",
    )
    monkeypatch.setattr(steps, "asking", lambda *a: who)
    monkeypatch.setattr(steps, "_context", lambda *a: SimpleNamespace())
    monkeypatch.setattr(steps, "keep_days", lambda *a: 30)
    monkeypatch.setattr(steps, "_draw", lambda *a, **k: k.get("status", 200))


def _send(db, page, tenant, party, **form):
    return steps.post(None, page, db, tenant, party, form)


def test_finish_saves_once_and_a_refusal_keeps_the_draft(db, quiet) -> None:
    tenant, party = SimpleNamespace(id=uuid4()), SimpleNamespace(id=uuid4())
    saved: list[dict] = []

    def refuse(ctx, values):
        raise StepsRefused(_text("no"))

    failing = _steps(refuse)
    _send(db, failing, tenant, party, step="one", name="Made Up")
    assert _send(db, failing, tenant, party, step="two", note="n") == 422
    kept = page_drafts.load(db, tenant.id, party.id, "probe.new")
    assert kept is not None and kept.answers == {"name": "Made Up"}

    page = _steps(lambda ctx, values: saved.append(dict(values)))
    _send(db, page, tenant, party, step="two", note="n")
    _send(db, page, tenant, party, step="two", note="n")  # sent twice
    assert saved == [{"name": "Made Up", "note": "n"}]
    assert page_drafts.load(db, tenant.id, party.id, "probe.new") is None


def test_a_draft_is_the_persons_own_and_no_step_is_skipped(db, quiet) -> None:
    tenant, first, second = (SimpleNamespace(id=uuid4()) for _ in range(3))
    saved: list[dict] = []
    page = _steps(lambda ctx, values: saved.append(dict(values)))
    _send(db, page, tenant, first, step="one", name="Made Up")
    _send(db, page, tenant, second, step="two", note="n")
    assert saved == []
    assert page_drafts.load(db, tenant.id, second.id, "probe.new") is None
