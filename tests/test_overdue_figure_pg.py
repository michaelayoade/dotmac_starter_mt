"""What is overdue on real invoices, and which of the lines behind it a person
may open (PostgreSQL)."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

from dotmac_billing import overdue
from dotmac_billing.account_terms import record_account_terms, record_default_terms
from dotmac_billing.papers import module_with_papers
from dotmac_kernel.contributions import ContributionRegistry, install_contributions
from dotmac_kernel.datasets import STAFF, DatasetQuery, Viewer
from dotmac_kernel.lists import ListContext
from dotmac_reporting import measure_lines

from tests import test_billing_isolation as b
from tests.test_billing_account_terms_postgres import _default, _terms
from tests.test_billing_open_receivable_documents import (
    _account,
    _allocate,
    _invoice,
    _routing,
    scratch,  # noqa: F401
)

# the invoices are made at b.NOW and fall due on 16 September 2026
DUE = date(2026, 9, 16)


def _rows(session, scope, day):
    reader = overdue.DATASETS[0].reader
    viewer = Viewer(uuid4(), lambda right: True, STAFF)
    query = DatasetQuery(
        viewer, ("id", "open", "age", "postpaid"), {}, None, 100, day, day, zone=UTC
    )
    found = reader.page(session, scope, query).rows
    assert reader.count(session, scope, query) == len(found)
    return {row["id"]: row for row in found}


def test_overdue_as_it_stood_each_day(scratch):  # noqa: F811
    scope, url = _routing(scratch, "tenant")
    with b._session(url, scope) as session:
        account = _account(session, scope)
        whole, part, paid = (_invoice(session, scope, account) for _ in range(3))
        _allocate(session, scope, account, part, "50.00")
        _allocate(session, scope, account, paid, "120.00")

        assert _rows(session, scope, DUE) == {}  # due today is not late
        late = _rows(session, scope, date(2026, 9, 17))
        assert {key: row["open"] for key, row in late.items()} == {
            str(whole.id): Decimal("120"),
            str(part.id): Decimal("70"),
        }
        assert {row["age"] for row in late.values()} == {"1-30"}
        # no terms were recorded: never called postpaid
        assert {row["postpaid"] for row in late.values()} == {"not known"}
        older = _rows(session, scope, date(2026, 12, 31))
        assert {row["age"] for row in older.values()} == {"90+"}


def test_behind_it_only_invoices_the_person_may_open(scratch):  # noqa: F811
    scope, url = _routing(scratch, "tenant")
    install_contributions(ContributionRegistry([module_with_papers]))
    try:
        with b._session(url, scope) as session:
            invoice = _invoice(session, scope, _account(session, scope))
            line = SimpleNamespace(
                record_kind="billing_invoice", record=str(invoice.id)
            )
            person = uuid4()
            for rights, opened in (({"billing.invoice.read"}, 1), (set(), 0)):
                ctx = ListContext(
                    db=session,
                    tenant_id=scope.tenant_id,
                    actor=None,
                    actor_id=str(person),
                    now=datetime.now(UTC),
                    permissions=frozenset(rights),
                    audience=STAFF,
                )
                viewer = Viewer(person, rights.__contains__, STAFF, db=session)
                found = measure_lines._openable(ctx, viewer, [line])
                assert len(found) == opened
    finally:
        install_contributions(ContributionRegistry([]))


def test_an_invoice_older_than_any_terms_takes_the_first(scratch):  # noqa: F811
    """As one taken over from an older system: a prepaid customer's is never
    overdue; with the company's first terms another's is."""
    scope, url = _routing(scratch, "tenant")
    later = datetime.now(UTC).replace(microsecond=0) + timedelta(days=1)
    with b._session(url, scope) as session:
        record_default_terms(session, command=_default(scope, later))
        prepaid, postpaid = (_account(session, scope) for _ in range(2))
        record_account_terms(
            session,
            command=_terms(scope, prepaid.id, later, contract_type="prepaid"),
        )
        _invoice(session, scope, prepaid)
        owed = _invoice(session, scope, postpaid)
        found = _rows(session, scope, date(2026, 9, 17))
        assert {key: row["postpaid"] for key, row in found.items()} == {
            str(owed.id): "yes"
        }
