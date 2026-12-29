"""What customers owe, on a migrated PostgreSQL, with figures by hand.

Made-up data. One postpaid invoice of 154.26 with 100.00 of unused money on it
is owed 54.26; a second customer has 40.00 that is on no invoice. The books say
54.26 receivable: no difference. Written, not run (no tests until phase 13).
"""

from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

from dotmac_billing import report_datasets
from dotmac_billing.by_hand import issue_by_hand
from dotmac_billing.service import accept_settlement, create_billing_account
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.datasets import DatasetQuery

from tests import test_billing_isolation as billing
from tests.test_billing_by_hand import _LINES, _account, _draft, _line, scratch

__all__ = ["scratch"]

D = Decimal


def _rows(session, scope, dataset):
    later = billing.NOW + timedelta(days=1)
    query = DatasetQuery(
        viewer=None,  # type: ignore[arg-type]
        columns=(),
        filters={},
        after=None,
        limit=50,
        moment=later,
    )
    return dataset.reader.page(session, scope, query).rows


def test_owed_and_unused_stand_apart_and_agree_with_the_books(scratch):
    admin_url, tenant_url, _ = scratch
    tenant, _other = billing._create_tenants(admin_url)
    scope = TenantScope(tenant)
    with billing._session(tenant_url, scope) as session:
        first = _account(session, scope, contract="postpaid", money="100.00")
        lines = [_line(first.id, scope, net, vat) for net, vat in _LINES]
        issue_by_hand(
            session,
            scope=scope,
            value=_draft(first.id, lines),
            numbering=billing.NUMBERING,
        )
        second = create_billing_account(
            session,
            scope=scope,
            external_account_ref=str(uuid4()),
            currency="NGN",
            minor_units=2,
        )
        accept_settlement(
            session,
            scope=scope,
            command=billing._settlement_command(
                second.id, scope=scope, source_key=str(uuid4()), amount="40.00"
            ),
            accepted_confirmation_evidence=frozenset({"provider_settled"}),
        )
        session.flush()
        owed = _rows(session, scope, report_datasets.OPEN_ITEMS)
        assert sum((row["open"] for row in owed), D(0)) == D("54.26")
        assert sum((row["unused"] for row in owed), D(0)) == D("40.00")
        [check] = _rows(session, scope, report_datasets.RECEIVABLE_CHECK)
        assert (check["unpaid"], check["books"]) == (D("54.26"), D("54.26"))
        assert (check["difference"], check["accounts"]) == (D(0), 0)
