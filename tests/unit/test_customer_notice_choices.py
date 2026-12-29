"""A customer chooses which notices to get (D-1391): the kinds their own page
offers, and that a choice made there touches nothing else."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

from dotmac_payroll import pay
from dotmac_template_studio import NoticeType, mine
from dotmac_template_studio import notice_service as notices_svc
from dotmac_template_studio.models import NoticeMessage
from dotmac_template_studio.notices import installed_channels, told_to_customers

from tests.unit.test_template_studio_editor import _party

_VISIT = NoticeType(
    code="claims.visit_moved",
    label="Visit moved",
    variables=(),
    audiences=("customer",),
)
_OFFER = NoticeType(
    code="claims.offer",
    label="Offer",
    variables=(),
    audiences=("person",),
    category="marketing",
)
_STAFF = NoticeType(
    code="claims.waits", label="Claim waits", variables=(), audiences=("staff",)
)
_MUST = NoticeType(
    code="claims.invoice",
    label="Invoice",
    variables=(),
    audiences=("customer",),
    may_opt_out=False,
)
_ALL = (_VISIT, _OFFER, _STAFF, _MUST)


def test_which_kinds_a_customer_is_told():
    assert [told_to_customers(n) for n in _ALL] == [True, True, False, True]


def test_the_customers_page_offers_their_kinds_that_may_be_switched_off(db, tenant_row):
    me = _party(db, tenant_row, "customer@example.test")
    kinds = {n.code: n for n in _ALL}
    channels = installed_channels()
    offered = notices_svc.preference_rows(
        db, tenant_row.id, me.id, kinds, channels, customer=True
    )
    assert {row["code"] for row in offered} == {"claims.visit_moved", "claims.offer"}
    staff = notices_svc.preference_rows(db, tenant_row.id, me.id, kinds, channels)
    assert "claims.waits" in {row["code"] for row in staff}


def test_a_warning_of_a_stop_cannot_be_switched_off(db, tenant_row):
    warning = replace(_VISIT, warns_of_stop=True)
    assert not notices_svc.get_rule(db, tenant_row.id, warning).may_opt_out


def test_the_message_a_take_back_of_pay_waits_for_cannot_be_switched_off():
    assert not pay.TAKE_BACK_NOTICE.may_opt_out


def test_no_administrator_lifts_what_must_arrive(db, tenant_row):
    rule = notices_svc.Rule(
        enabled=True,
        channels={"email": _MUST.default_template_slug},
        audiences=("customer",),
        roles=(),
        may_opt_out=True,
    )
    notices_svc.save_rule(
        db, tenant_row.id, _MUST, rule, channels={"email": None}, actor_party_id=None
    )
    assert not notices_svc.get_rule(db, tenant_row.id, _MUST).may_opt_out


def test_a_portal_shows_no_message_somebody_got_at_work(db, tenant_row, monkeypatch):
    me = _party(db, tenant_row, "left@example.test")
    monkeypatch.setattr(mine, "installed_notices", lambda: {n.code: n for n in _ALL})
    for code in (_VISIT.code, _STAFF.code):
        db.add(
            NoticeMessage(
                tenant_id=tenant_row.id,
                notice_code=code,
                dedupe_key=code,
                party_id=me.id,
                for_customer=True,
                channel="screen",
                status="sent",
                visible_at=datetime(2026, 1, 1, tzinfo=UTC),
                needs_check=False,
                sent_again=0,
            )
        )
    db.flush()
    seen = mine.messages_of(db, tenant_row.id, me.id, customer=True)
    assert [m.notice_code for m in seen] == [_VISIT.code]
    mine.mark_read(db, tenant_row.id, me.id, customer=True)
    assert mine.unread_count(db, tenant_row.id, me.id, customer=True) == 0
    assert mine.unread_count(db, tenant_row.id, me.id) == 1
