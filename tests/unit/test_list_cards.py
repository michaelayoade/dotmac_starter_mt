"""Summary cards of a declared list, and the reserved word ``views=``."""

# ruff: noqa: E501
from __future__ import annotations

import uuid
from decimal import Decimal
from types import SimpleNamespace

import pytest
from dotmac_kernel import list_of as list_of_module
from dotmac_kernel.config import settings
from dotmac_kernel.dataset_query import asc, equals, field, query_dataset, search
from dotmac_kernel.datasets import STAFF, ColumnType
from dotmac_kernel.list_of import list_of
from dotmac_kernel.lists import ListSpecError, figure
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

ORG, ME = uuid.UUID(int=1), uuid.UUID(int=9)


class _Base(DeclarativeBase):
    pass


class Payee(_Base):
    __tablename__ = "card_payees"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID]
    owner_id: Mapped[uuid.UUID]
    name: Mapped[str]
    status: Mapped[str]
    matches: Mapped[int]
    owed: Mapped[Decimal | None]
    currency: Mapped[str]
    hidden_total: Mapped[int]


def _f(name, *type_, **options):
    return field(
        name, getattr(Payee, name), name, *type_, label_id=f"c.{name}", **options
    )


DATA = query_dataset(
    code="c.payees",
    label="Payees",
    permission="c.read",
    model=Payee,
    organisation=Payee.tenant_id,
    key="id",
    sees_all="c.all",
    own=lambda viewer: Payee.owner_id == viewer.person_id,
    order=(asc("name"),),
    currencies={"owed": "currency"},
    fields=(
        _f("id"),
        _f("name"),
        _f("status"),
        _f("matches", ColumnType.INTEGER),
        _f("owed", ColumnType.MONEY, permission="c.money", private=False),
        _f("currency"),
        _f("hidden_total", ColumnType.INTEGER, private=True),
    ),
    filters=(search("search", "name"), equals("status"), equals("owed")),
)
TOTAL = figure(label=T("c.total", "Total Matches"), total="matches")
ACTIVE = figure(label=T("c.active", "Active"), filters={"status": "active"})
OWED = figure(label=T("c.owed", "Owed"), total="owed")


def _list(cards=(TOTAL, ACTIVE, OWED), **more):
    asked = {
        "title": T("c.title", "Payees"),
        "route": "payees",
        "columns": ("name", "status", "matches"),
        "filters": (),
        "tabs": ("status",),
        "cards": cards,
        "unindexed_rows": 100,
        **more,
    }
    if asked["tabs"]:
        asked["tabs"] = ()
        asked["filters"] = ("status",)
    return list_of(DATA, **asked)


@pytest.fixture(autouse=True)
def installed(monkeypatch):
    monkeypatch.setattr(settings, "session_hash_secret", "a-secret-of-this-file")
    monkeypatch.setattr(list_of_module, "dataset_for", lambda ctx, code: DATA)


@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    _Base.metadata.create_all(engine)
    with Session(engine) as session:
        for name, status, matches, owed, currency, owner, organisation in (
            ("Ada", "active", 3, "10.50", "NGN", ME, ORG),
            ("Ben", "active", 4, "2.00", "USD", uuid.uuid4(), ORG),
            ("Cyn", "closed", 5, "1.25", "NGN", uuid.uuid4(), ORG),
            ("Dee", "active", 6, None, "NGN", uuid.uuid4(), ORG),
            ("Eve", "active", 100, "100", "NGN", ME, uuid.uuid4()),
        ):
            session.add(
                Payee(
                    tenant_id=organisation,
                    owner_id=owner,
                    name=name,
                    status=status,
                    matches=matches,
                    owed=None if owed is None else Decimal(owed),
                    currency=currency,
                    hidden_total=1,
                )
            )
        session.commit()
        yield session


def _read(db, card, *holds, filters=None, words=None):
    rights = {"c.read", *holds}
    ctx = SimpleNamespace(
        db=db,
        tenant_id=ORG,
        actor_id=str(ME),
        can=rights.__contains__,
        audience=STAFF,
    )
    query = SimpleNamespace(filters=filters or {}, search=words)
    return _list().spec.reader.figure(ctx, query, card)


def _plain(found):
    return None if found is None else [(c, Decimal(str(v))) for c, v in found]


def test_a_card_counts_and_sums_what_the_list_shows(db) -> None:
    assert _plain(_read(db, TOTAL, "c.all")) == [("", 18)]
    assert _plain(_read(db, ACTIVE, "c.all")) == [("", 3)]
    closed = {"status": "closed"}
    assert _plain(_read(db, TOTAL, "c.all", filters=closed)) == [("", 5)]
    assert _plain(_read(db, TOTAL, "c.all", words="Be")) == [("", 4)]
    # the card's own filter narrows what is open; it never widens it
    assert _plain(_read(db, ACTIVE, "c.all", filters=closed)) == [("", 0)]


def test_a_card_reads_only_the_persons_records(db) -> None:
    assert _plain(_read(db, TOTAL)) == [("", 3)]
    assert _plain(_read(db, ACTIVE)) == [("", 1)]


def test_amounts_stand_per_currency_and_are_never_added_together(db) -> None:
    assert _plain(_read(db, OWED, "c.all", "c.money")) == [
        ("NGN", Decimal("11.75")),
        ("USD", Decimal("2.00")),
    ]
    assert _plain(_read(db, OWED, "c.all", "c.money", words="nobody")) == [("", 0)]


def test_a_field_the_person_may_not_see_gives_no_card(db) -> None:
    assert _read(db, OWED, "c.all") is None


@pytest.mark.parametrize(
    "card",
    [
        figure(label=T("c.x", "X"), total="name"),
        figure(label=T("c.x", "X"), total="nothing"),
        figure(label=T("c.x", "X"), total="hidden_total"),
        figure(label=T("c.x", "X"), filters={"nothing": "1"}),
        figure(label=T("c.x", "X"), filters={"search": "Ada"}),
        figure("other.data", label=T("c.x", "X")),
    ],
    ids=["text", "unknown", "private", "filter", "search", "other-data"],
)
def test_a_card_that_does_not_fit_the_list_stops_the_start(card) -> None:
    with pytest.raises(ListSpecError, match="card"):
        _list(cards=(card,))


def test_money_without_a_currency_is_never_summed() -> None:
    data = query_dataset(
        code="c.bare",
        label="B",
        permission="c.read",
        model=Payee,
        organisation=Payee.tenant_id,
        key="id",
        every_reader_sees_all=True,
        order=(asc("name"),),
        fields=(_f("id"), _f("name"), _f("owed", ColumnType.MONEY)),
    )
    with pytest.raises(ListSpecError, match="currency"):
        list_of(
            data,
            title=T("c.t", "T"),
            route="b",
            columns=("name",),
            cards=(OWED,),
            unindexed_rows=9,
        )


def test_only_the_list_view_is_built() -> None:
    assert _list(views=("list",))
    for asked in (("list", "board"), ("calendar",), (), "list"):
        with pytest.raises(ListSpecError, match="view"):
            _list(views=asked)


def test_a_card_whose_filter_the_person_may_not_use_is_not_there(db) -> None:
    card = figure(label=T("c.x", "X"), filters={"owed": "1.25"})
    asked = {"cards": (card,), "filters": ("status", "owed"), "tabs": ()}
    reader = _list(**asked).spec.reader
    for rights, expected in (({"c.all"}, None), ({"c.all", "c.money"}, [("", 1)])):
        ctx = SimpleNamespace(
            db=db,
            tenant_id=ORG,
            actor_id=str(ME),
            can=({"c.read"} | rights).__contains__,
        )
        query = SimpleNamespace(filters={}, search=None)
        assert reader.figure(ctx, query, card) == expected
        # the road the page takes for a counting card
        counted = None if expected is None else expected[0][1]
        assert reader.card_counts(ctx, query, [card]) == [counted]
