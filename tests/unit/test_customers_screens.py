"""Customer lists, counts, search, Quick View and detail on in-memory SQLite.

Tenancy here is by explicit scope (SQLite has no RLS); the PostgreSQL file
``tests/test_customers_screens_pg.py`` proves the same under RLS.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import dotmac_customers
import pytest
from dotmac_customers import commands, models, records, screens, service
from dotmac_customers.commands import allowed_status_targets
from dotmac_customers.contracts import (
    PARTY_SYSTEM,
    AccountStatus,
    ContactView,
    CreateCustomerAccount,
    InvalidQuery,
    LinkPartyReference,
    NotFound,
    PartyReferenceRole,
    SetCustomerProfile,
)
from dotmac_customers.models import TENANT_TABLES, CustomerAccount
from dotmac_customers.ports import (
    CustomerPorts,
    current_ports,
    install_customer_ports,
    reset_customer_ports,
)
from dotmac_customers.presentation import (
    CUSTOMER_KIND_SPEC,
    LIST_DEFINITION,
    status_view,
)
from dotmac_customers.standard import STANDARD_PORTS
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.models import Tenant
from dotmac_ui.entities import EntityKindSpec, EntityTable
from dotmac_ui.previews import PreviewViewer
from dotmac_ui.relations import Relation
from dotmac_ui.values import StateKind, StateValue
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

TENANT_A = uuid.uuid4()
TENANT_B = uuid.uuid4()
SCOPE_A = TenantScope(TENANT_A)
SCOPE_B = TenantScope(TENANT_B)
HOLDER = PartyReferenceRole.ACCOUNT_HOLDER
PKG = Path(dotmac_customers.__file__).parent
EPOCH = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.fixture
def db() -> Iterator[Session]:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_customers": None}},
    )
    Tenant.__table__.create(engine)
    for table_name in TENANT_TABLES:
        models.metadata_table(table_name).create(engine)
    with Session(engine) as session:
        session.add_all(
            [
                Tenant(id=TENANT_A, slug="alpha", name="Alpha"),
                Tenant(id=TENANT_B, slug="bravo", name="Bravo"),
            ]
        )
        session.flush()
        yield session
    engine.dispose()


class FakeContacts:
    def __init__(self) -> None:
        self.phones: dict[str, str] = {}
        self.silent: set[str] = set()  # parties the source cannot answer for
        self.fail = False
        self.calls: list[str] = []

    def for_parties(self, db, scope, party_ids):
        self.calls.append("for_parties")
        if self.fail:
            raise RuntimeError("contact source down")
        return {
            pid: [ContactView("phone", self.phones[pid])] if pid in self.phones else []
            for pid in party_ids
            if pid not in self.silent
        }

    def find_party_ids(self, db, scope, text, limit):
        self.calls.append("find")
        if self.fail:
            raise RuntimeError("contact source down")
        return [pid for pid, number in self.phones.items() if text in number][:limit]

    def add(self, db, scope, party_id, phone, actor):
        self.phones[party_id] = phone


@pytest.fixture
def contacts() -> FakeContacts:
    return FakeContacts()


@pytest.fixture
def ports() -> Iterator[list]:
    """Installed ports; ``holder[0]`` is the relations function to swap."""
    reset_customer_ports()
    counter = iter(range(1, 10_000))
    relation_fn = [
        lambda db, scope, account_id, viewer: (
            Relation("tickets", "Tickets", StateValue.present(2), "/admin/tickets"),
        )
    ]
    install_customer_ports(
        CustomerPorts(
            entities=EntityTable(
                [
                    CUSTOMER_KIND_SPEC,
                    EntityKindSpec("ticket", "/admin/tickets/{id}", "tickets.read"),
                ]
            ),
            next_number=lambda db, scope, key: f"C-{next(counter):05d}",
            relations=lambda db, scope, aid, viewer: relation_fn[0](
                db, scope, aid, viewer
            ),
        )
    )
    yield relation_fn
    reset_customer_ports()


def _with_contacts(contacts: FakeContacts) -> None:
    ports = current_ports()
    reset_customer_ports()
    install_customer_ports(
        CustomerPorts(ports.entities, ports.next_number, ports.relations, contacts)
    )


def _make(
    db: Session,
    scope: TenantScope,
    number: str,
    name: str,
    *,
    status: AccountStatus = AccountStatus.ACTIVE,
    segment: str | None = None,
    notes: str | None = None,
    party: str | None = None,
    age_days: int = 0,
) -> CustomerAccount:
    # made active, then moved: an account is never born suspended or closed
    account = service.create_account(
        db,
        scope=scope,
        command=CreateCustomerAccount(number, name, AccountStatus.ACTIVE),
    )
    if status is not AccountStatus.ACTIVE:
        service.transition_account(
            db, scope=scope, account_id=account.id, target=status
        )
    account.created_at = EPOCH + timedelta(days=age_days)
    if segment or notes:
        service.set_profile(
            db,
            scope=scope,
            command=SetCustomerProfile(account.id, segment, notes),
        )
    if party:
        service.link_party_reference(
            db,
            scope=scope,
            command=LinkPartyReference(account.id, PARTY_SYSTEM, party, HOLDER),
        )
    db.flush()
    return account


def _query(**kwargs):
    filters = {k: kwargs.pop(k) for k in ("status", "segment") if k in kwargs}
    return LIST_DEFINITION.build_query(
        search=kwargs.pop("search", None), filters=filters, **kwargs
    )


def _all_pages(db, scope, **kwargs):
    seen: list = []
    page = 1
    while True:
        query = _query(page=page, per_page=10, **kwargs)
        rows = service.list_customers(db, scope=scope, query=query)
        total = service.count_customers(db, scope=scope, query=query)
        seen.extend(rows)
        if len(seen) >= total or not rows:
            return seen, total
        page += 1


# ── the list and its count ─────────────────────────────────────────────────


def test_count_equals_the_list_across_pages_and_never_crosses_tenants(db, ports):
    for i in range(23):
        _make(db, SCOPE_A, f"A-{i:03d}", f"Customer {i}", age_days=i)
    for i in range(7):
        _make(db, SCOPE_B, f"B-{i:03d}", f"Other {i}")
    rows, total = _all_pages(db, SCOPE_A)
    assert total == 23 == len(rows) == len({r.id for r in rows})
    assert all(r.account_number.startswith("A-") for r in rows)
    other, other_total = _all_pages(db, SCOPE_B)
    assert other_total == 7 == len(other)
    assert not {r.id for r in rows} & {r.id for r in other}


@pytest.mark.parametrize(
    "filters",
    [
        {"status": "active"},
        {"status": "suspended"},
        {"segment": "gold"},
        {"status": "active", "segment": "GOLD"},
        {"search": "Ada"},
        {"search": "003", "status": "active"},
    ],
)
def test_every_filter_count_equals_its_list(db, ports, filters):
    for i in range(14):
        _make(
            db,
            SCOPE_A,
            f"A-{i:03d}",
            "Ada Lovelace" if i % 5 == 0 else f"Person {i}",
            status=AccountStatus.SUSPENDED if i % 3 == 0 else AccountStatus.ACTIVE,
            segment="gold" if i % 2 else None,
        )
    _make(db, SCOPE_B, "A-003", "Ada Lovelace", segment="gold")
    rows, total = _all_pages(db, SCOPE_A, **filters)
    assert total == len(rows)
    for key, value in filters.items():
        if key == "status":
            assert {r.status.value for r in rows} <= {value}
        if key == "segment":
            assert {r.segment for r in rows} <= {value.upper()}


def test_an_unknown_status_or_sort_is_refused_not_ignored(db, ports):
    with pytest.raises(InvalidQuery):
        service.count_customers(db, scope=SCOPE_A, query=_query(status="BOGUS"))
    with pytest.raises(ValueError):
        _query(sort_by="balance")
    with pytest.raises(ValueError):
        LIST_DEFINITION.query_from_params([("region", "north")])


def test_equal_sort_keys_page_by_id_without_repeats(db, ports):
    for i in range(12):
        _make(db, SCOPE_A, f"A-{i:03d}", "Same Name")
    for direction in ("asc", "desc"):
        seen, total = _all_pages(db, SCOPE_A, sort_by="name", sort_dir=direction)
        assert total == 12 and len({r.id for r in seen}) == 12
        ids = [r.id for r in seen]
        assert ids == sorted(ids, reverse=direction == "desc")


def test_default_order_is_newest_first(db, ports):
    _make(db, SCOPE_A, "A-1", "Old", age_days=1)
    _make(db, SCOPE_A, "A-2", "New", age_days=9)
    rows = service.list_customers(db, scope=SCOPE_A, query=_query())
    assert [r.account_number for r in rows] == ["A-2", "A-1"]


def test_search_treats_wildcards_as_text(db, ports):
    _make(db, SCOPE_A, "A-1", "Plain Name")
    _make(db, SCOPE_A, "A-2", "100% Fibre")
    _make(db, SCOPE_A, "A-3", "Under_score")
    for term, expected in (("100%", 1), ("%", 1), ("_", 1), ("Plain", 1)):
        query = _query(search=term)
        assert service.count_customers(db, scope=SCOPE_A, query=query) == expected
        assert len(service.list_customers(db, scope=SCOPE_A, query=query)) == expected


def test_search_by_contact_widens_list_and_count_alike(db, ports, contacts):
    _with_contacts(contacts)
    a = _make(db, SCOPE_A, "A-1", "Nobody Special", party="p-1")
    _make(db, SCOPE_A, "A-2", "Someone Else", party="p-2")
    _make(db, SCOPE_B, "B-1", "Foreign", party="p-3")
    contacts.phones = {"p-1": "+2348000000001", "p-3": "+2348000000001"}
    page = screens.customer_page(
        db, scope=SCOPE_A, query=_query(search="8000000001"), holds=lambda c: True
    )
    assert [line.row.id for line in page.lines] == [a.id]
    assert page.meta.total_items == 1  # tenant B's match is never counted


def test_customers_by_id_leaves_out_another_tenants_customer(db, ports):
    mine = _make(db, SCOPE_A, "A-1", "Mine")
    theirs = _make(db, SCOPE_B, "B-1", "Theirs")
    found = service.customers_by_id(db, scope=SCOPE_A, ids=[mine.id, theirs.id])
    assert set(found) == {mine.id}
    assert service.customers_by_id(db, scope=SCOPE_A, ids=[]) == {}


def test_segments_are_the_tenants_own(db, ports):
    _make(db, SCOPE_A, "A-1", "x", segment="gold")
    _make(db, SCOPE_A, "A-2", "y", segment="silver")
    _make(db, SCOPE_B, "B-1", "z", segment="platinum")
    assert service.list_segments(db, scope=SCOPE_A) == ("GOLD", "SILVER")


def test_the_list_declares_no_free_text_location_filter():
    assert set(LIST_DEFINITION.filterable_keys) == {"status", "segment"}
    assert set(LIST_DEFINITION.sortable_keys) == {
        "name",
        "account_number",
        "created_at",
    }


# ── what is shown when something is not known ──────────────────────────────


def test_phone_states_are_never_blank_or_zero(db, ports, contacts):
    _make(db, SCOPE_A, "A-1", "Has phone", party="p-1", age_days=4)
    _make(db, SCOPE_A, "A-2", "No contact row", party="p-2", age_days=3)
    _make(db, SCOPE_A, "A-3", "Not linked", age_days=2)
    _make(db, SCOPE_A, "A-4", "Source silent", party="p-4", age_days=1)
    contacts.phones = {"p-1": "+2348000000001"}
    contacts.silent = {"p-4"}
    _with_contacts(contacts)
    page = screens.customer_page(
        db, scope=SCOPE_A, query=_query(), holds=lambda c: True
    )
    phones = {line.row.account_number: line.phone for line in page.lines}
    assert phones["A-1"].is_present and phones["A-1"].value == "+2348000000001"
    assert phones["A-2"].kind is StateKind.not_applicable  # port answered: none held
    assert phones["A-3"].kind is StateKind.unknown  # no person to ask about
    assert phones["A-4"].kind is StateKind.unknown  # the source did not answer
    contacts.fail = True
    page = screens.customer_page(
        db, scope=SCOPE_A, query=_query(), holds=lambda c: True
    )
    assert {line.phone.kind for line in page.lines} == {StateKind.unavailable}
    # The failed read did not poison the session.
    assert service.count_customers(db, scope=SCOPE_A, query=_query()) == 4


def test_without_a_contact_source_no_phone_is_drawn_at_all(db, ports):
    _make(db, SCOPE_A, "A-1", "x", party="p-1")
    page = screens.customer_page(
        db, scope=SCOPE_A, query=_query(), holds=lambda c: True
    )
    assert page.lines[0].phone is None


def test_an_empty_segment_is_a_state_not_blank_text(db, ports):
    _make(db, SCOPE_A, "A-1", "x")
    page = screens.customer_page(
        db, scope=SCOPE_A, query=_query(), holds=lambda c: True
    )
    assert page.lines[0].segment.kind is StateKind.not_applicable


def test_the_list_total_is_present_even_when_zero(db, ports):
    page = screens.customer_page(
        db, scope=SCOPE_A, query=_query(), holds=lambda c: True
    )
    assert page.total.is_present and page.total.value == 0 and page.lines == ()


def test_a_link_exists_only_for_a_viewer_who_may_open_it(db, ports):
    _make(db, SCOPE_A, "A-1", "Ada")
    allowed = screens.customer_page(
        db, scope=SCOPE_A, query=_query(), holds=lambda c: True
    )
    denied = screens.customer_page(
        db, scope=SCOPE_A, query=_query(), holds=lambda c: False
    )
    assert allowed.lines[0].link.href.startswith("/admin/customers/")
    assert allowed.lines[0].link.peek.startswith("customer:")
    assert denied.lines[0].link.href is None and denied.lines[0].link.peek is None


# ── detail ─────────────────────────────────────────────────────────────────


def _viewer(*codes: str) -> PreviewViewer:
    held = set(codes)
    return PreviewViewer("viewer", lambda code: code in held)


def test_detail_of_another_tenants_customer_is_not_found(db, ports):
    theirs = _make(db, SCOPE_B, "B-1", "Theirs")
    with pytest.raises(NotFound):
        screens.customer_detail(
            db, scope=SCOPE_A, account_id=theirs.id, viewer=_viewer("customers.read")
        )


def test_a_failed_relation_read_is_unavailable_never_zero(db, ports):
    account = _make(db, SCOPE_A, "A-1", "Ada")

    def broken(db, scope, account_id, viewer):
        raise RuntimeError("tickets down")

    ports[0] = broken
    detail = screens.customer_detail(
        db, scope=SCOPE_A, account_id=account.id, viewer=_viewer("customers.read")
    )
    (relation,) = detail.relations
    assert relation.count.kind is StateKind.unavailable
    assert detail.display_name == "Ada"  # the page still draws


def test_detail_offers_only_moves_the_account_may_make(db, ports):
    account = _make(db, SCOPE_A, "A-1", "Ada", status=AccountStatus.SUSPENDED)
    detail = screens.customer_detail(
        db, scope=SCOPE_A, account_id=account.id, viewer=_viewer("customers.read")
    )
    assert {value for value, _ in detail.next_statuses} == {"active", "closed"}
    assert allowed_status_targets(AccountStatus.CLOSED) == (
        AccountStatus.NEW,
        AccountStatus.ACTIVE,
    )
    assert allowed_status_targets(AccountStatus.NEW) == (
        AccountStatus.ACTIVE,
        AccountStatus.CLOSED,
    )


# ── Quick View ─────────────────────────────────────────────────────────────


def test_quick_view_has_status_number_phone_and_no_balance_or_notes(
    db, ports, contacts
):
    account = _make(
        db, SCOPE_A, "A-1", "Ada", segment="gold", notes="owes a call back", party="p-1"
    )
    contacts.phones = {"p-1": "+2348000000001"}
    _with_contacts(contacts)
    preview = screens.load_customer_preview(
        db,
        str(account.id),
        _viewer("customers.read", "party.contact_point.read"),
        scope=SCOPE_A,
    )
    assert preview.status.label == "Active"
    labels = {fact.label: fact.value for fact in preview.facts}
    assert labels["Account number"].value == "A-1"
    assert labels["Phone"].value == "+2348000000001"
    assert len(preview.facts) <= 8
    rendered = repr(preview).lower()
    assert "owes a call back" not in rendered
    assert not {"balance", "invoice", "amount"} & {label.lower() for label in labels}
    assert [r.key for r in preview.relations] == ["tickets"]


def test_quick_view_answers_none_for_everything_that_must_look_alike(db, ports):
    mine = _make(db, SCOPE_A, "A-1", "Ada")
    theirs = _make(db, SCOPE_B, "B-1", "Theirs")
    viewer = _viewer("customers.read")
    assert screens.load_customer_preview(db, str(mine.id), viewer, scope=SCOPE_A)
    for record_id in (
        str(uuid.uuid4()),  # missing
        "not-a-uuid",  # malformed
        str(theirs.id),  # another tenant's
        "",
    ):
        assert (
            screens.load_customer_preview(db, record_id, viewer, scope=SCOPE_A) is None
        )
    assert (
        screens.load_customer_preview(db, str(mine.id), _viewer(), scope=SCOPE_A)
        is None  # forbidden answers the same
    )


def test_a_session_without_a_tenant_fails_closed(db, ports):
    mine = _make(db, SCOPE_A, "A-1", "Ada")
    with pytest.raises(dotmac_customers.ScopeUnavailable):
        screens.load_customer_preview(db, str(mine.id), _viewer("customers.read"))


# ── search ─────────────────────────────────────────────────────────────────


def test_search_orders_exact_number_then_prefix_then_name(db, ports):
    _make(db, SCOPE_A, "Z-9", "Holds a-1 in the name")
    _make(db, SCOPE_A, "A-10", "Prefix match")
    _make(db, SCOPE_A, "A-1", "Exact match")
    _make(db, SCOPE_A, "Q-5", "Unrelated")
    hits = screens.search_customers(
        db, "a-1", 5, _viewer("customers.read"), scope=SCOPE_A
    )
    assert [h.link.label for h in hits] == [
        "Exact match",
        "Prefix match",
        "Holds a-1 in the name",
    ]
    assert hits[0].detail.startswith("A-1")
    assert all(h.link.kind == "customer" for h in hits)


def test_search_is_limited_tenant_scoped_and_permission_gated(db, ports):
    for i in range(9):
        _make(db, SCOPE_A, f"A-{i}", f"Ada {i}")
    _make(db, SCOPE_B, "B-1", "Ada Foreign")
    viewer = _viewer("customers.read")
    hits = screens.search_customers(db, "Ada", 5, viewer, scope=SCOPE_A)
    assert len(hits) == 5 and all("Foreign" not in h.link.label for h in hits)
    assert screens.search_customers(db, "Ada", 5, _viewer(), scope=SCOPE_A) == ()
    assert (
        screens.search_customers(db, "A", 5, viewer, scope=SCOPE_A) == ()
    )  # too short


def test_search_by_phone_uses_the_contact_source(db, ports, contacts):
    a = _make(db, SCOPE_A, "A-1", "Quiet Person", party="p-1")
    contacts.phones = {"p-1": "+2348000000001"}
    _with_contacts(contacts)
    hits = screens.search_customers(
        db,
        "8000000001",
        5,
        _viewer("customers.read", "party.contact_point.read"),
        scope=SCOPE_A,
    )
    assert [h.link.id for h in hits] == [str(a.id)]
    contacts.fail = True
    assert (
        screens.search_customers(
            db,
            "8000000001",
            5,
            _viewer("customers.read", "party.contact_point.read"),
            scope=SCOPE_A,
        )
        == ()
    )


# ── the shapes ─────────────────────────────────────────────────────────────


def test_every_status_has_a_distinct_label_and_a_known_tone():
    views = {status: status_view(status) for status in AccountStatus}
    assert len({v.label for v in views.values()}) == 4
    assert views[AccountStatus.ACTIVE].tone == "positive"


def test_ports_are_standard_until_installed_and_installed_once(db):
    reset_customer_ports()
    assert current_ports() is STANDARD_PORTS
    table = EntityTable([CUSTOMER_KIND_SPEC])
    ports = CustomerPorts(table, lambda *a: "N", lambda *a: ())
    install_customer_ports(ports)
    install_customer_ports(ports)  # same value again is harmless
    with pytest.raises(RuntimeError):
        install_customer_ports(CustomerPorts(table, lambda *a: "N", lambda *a: ()))
    reset_customer_ports()
    with pytest.raises(ValueError):
        install_customer_ports(
            CustomerPorts(
                EntityTable([EntityKindSpec("ticket", "/t/{id}", "tickets.read")]),
                lambda *a: "N",
                lambda *a: (),
            )
        )
    reset_customer_ports()


# ── the screens' own rules ─────────────────────────────────────────────────

TEMPLATES = sorted((PKG / "templates").rglob("*.html"))


def test_templates_have_no_inline_script_style_or_handlers():
    assert TEMPLATES
    for path in TEMPLATES:
        text = path.read_text(encoding="utf-8").lower()
        assert "<script" not in text, path.name
        assert "style=" not in text, path.name
        assert not re.search(r"\son[a-z]+\s*=", text), path.name
        assert "javascript:" not in text, path.name


def test_screens_draw_no_billing_figure_and_no_free_text_location():
    sources = [p.read_text(encoding="utf-8").lower() for p in TEMPLATES]
    sources += [
        (PKG / name).read_text(encoding="utf-8").lower()
        for name in ("web.py", "screens.py", "presentation.py")
    ]
    for text in sources:
        for word in ("balance", "invoice", "arrears", "currency", "price"):
            assert word not in text, word
        for word in ("region", "location", "address", "postcode"):
            assert word not in text, word


# ── readable labels and the tenant's date ──────────────────────────────────


def test_one_segment_label_is_used_by_list_record_and_preview(db, ports):
    from dotmac_customers.presentation import segment_label

    assert segment_label("ENTERPRISE") == "Enterprise"
    assert segment_label("SME") == "SME" and segment_label("sme") == "SME"
    assert segment_label("BUSINESS") == "Business"
    assert segment_label("MID_MARKET") == "MID MARKET"  # unlisted: never re-cased
    assert segment_label(None) is None and segment_label("  ") is None
    account = _make(db, SCOPE_A, "A-1", "Ada", segment="enterprise")
    page = screens.customer_page(
        db, scope=SCOPE_A, query=_query(), holds=lambda c: True
    )
    assert page.lines[0].segment.value == "Enterprise"
    assert page.lines[0].row.segment == "ENTERPRISE"  # stored value is untouched
    viewer = _viewer("customers.read")
    detail = screens.customer_detail(
        db, scope=SCOPE_A, account_id=account.id, viewer=viewer
    )
    assert detail.segment.value == "Enterprise" and detail.segment_raw == "ENTERPRISE"
    preview = screens.load_customer_preview(db, str(account.id), viewer, scope=SCOPE_A)
    facts = {f.label: f for f in preview.facts}
    assert facts["Segment"].value.value == "Enterprise"


def test_the_preview_date_is_in_the_tenants_zone_and_format(db, ports, monkeypatch):
    stored = {"timezone": "Africa/Lagos", "date_format": "%d/%m/%Y"}
    monkeypatch.setattr(
        screens,
        "resolve_value",
        lambda db, domain, key, *, tenant_id: stored[key],
    )
    account = _make(db, SCOPE_A, "A-1", "Ada")
    account.created_at = datetime(2026, 1, 1, 23, 30, tzinfo=UTC)  # 00:30 next day
    db.flush()
    preview = screens.load_customer_preview(
        db, str(account.id), _viewer("customers.read"), scope=SCOPE_A
    )
    created = {f.label: f for f in preview.facts}["Created"]
    assert created.value.value == "02/01/2026"
    assert created.format == "text"  # already formatted; never a raw datetime


def test_the_list_declares_its_nouns_for_count_and_search():
    from dotmac_customers.presentation import LIST_DEFINITION as D

    assert D.count_label(60) == "60 customers" and D.count_label(1) == "1 customer"
    assert D.search_label() == "Search customers"


def test_an_opening_line_written_before_still_shows_the_number() -> None:
    old = {"account_number": "C-00007", "status": "prospect"}
    assert records._text(commands.AUDIT_OPEN, old) == "C-00007"
