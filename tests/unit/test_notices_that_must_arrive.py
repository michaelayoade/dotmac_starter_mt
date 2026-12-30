"""Messages that carry a consequence: nobody can choose not to get them."""

from __future__ import annotations

from dataclasses import replace

from dotmac_payroll import pay
from dotmac_subscriptions.end_notices import END_PLANNED
from dotmac_subscriptions.stop_warnings import DISCOUNT_ENDS
from dotmac_template_studio import NoticeType
from dotmac_template_studio import notice_service as notices_svc

_VISIT = NoticeType(
    code="made.visit",
    label="A visit is planned",
    variables=("number",),
    audiences=("customer",),
    channels=("email",),
    sample={"number": "1"},
)


def test_a_warning_of_a_stop_cannot_be_switched_off(db, tenant_row):
    warning = replace(_VISIT, warns_of_stop=True)
    assert not notices_svc.get_rule(db, tenant_row.id, warning).may_opt_out


def test_the_message_a_take_back_of_pay_waits_for_cannot_be_switched_off():
    assert not pay.TAKE_BACK_NOTICE.may_opt_out


def test_a_higher_price_and_a_planned_end_are_always_told():
    assert not DISCOUNT_ENDS.may_opt_out
    assert not END_PLANNED.may_opt_out
