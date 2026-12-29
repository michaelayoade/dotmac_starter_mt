"""Messages on screen, age limits, checks before sending, contacts."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
from uuid import uuid4

import pytest
from dotmac_kernel.contributions import ContributionError
from dotmac_kernel.delivery_dispatch import (
    DispatchWithdrawn,
    load_dispatch,
    load_for_sending,
)
from dotmac_kernel.exceptions import BadRequestError
from dotmac_template_studio import notice_service, service
from dotmac_template_studio.lists import LISTS
from dotmac_template_studio.mine import mark_read, messages_of, unread_count
from dotmac_template_studio.notices import NoticeType, deliverable

from tests.unit.test_template_studio_notices import (
    NOON,
    NOTICE,
    _events,
    _publish,
    _raise,
    _rows,
    person,  # noqa: F401 - fixture
)


def _publish_screen(db, tenant):
    notice_service.register_notice_contexts((NOTICE,))
    template = service.create_template(
        db,
        tenant.id,
        slug="claims-decided",
        channel="screen",
        context=NOTICE.code,
        name="Claim decided",
    )
    version = service.create_version(
        db, tenant.id, template.id, body="Claim {claim} decided", subject="Claim"
    )
    service.publish_version(
        db, tenant.id, template.id, version.version, actor_party_id=None
    )


def test_a_screen_message_needs_no_sender(db, tenant_row, person):  # noqa: F811
    _publish_screen(db, tenant_row)
    notice = replace(NOTICE, channels=("screen",))
    made = notice_service.raise_notice(
        db,
        tenant_row.id,
        notice,
        key="claim:1",
        values={"claim": "C-1"},
        audiences={"requester": [person.id]},
        now=NOON,
    )
    [row] = _rows(db)
    assert made == 1 and row.body == "Claim C-1 decided"
    assert row.dispatch_id is None and not _events(db)


def test_an_old_message_is_not_sent_but_can_be_read(db, tenant_row, person):  # noqa: F811
    _publish(db, tenant_row)
    _raise(db, tenant_row, person, now=NOON - timedelta(days=30))
    [row] = _rows(db)
    with pytest.raises(DispatchWithdrawn):
        load_for_sending(db, tenant_row.id, row.dispatch_id)
    assert (row.status, row.reason) == ("stale", "too_old")
    assert load_dispatch(db, tenant_row.id, row.dispatch_id).message.text
    with pytest.raises(notice_service.CannotSendAgain):
        notice_service.send_again(db, tenant_row.id, row.id, actor_party_id=person.id)


def test_a_waiting_message_is_not_sent_again(db, tenant_row, person):  # noqa: F811
    _publish(db, tenant_row)
    _raise(db, tenant_row, person)
    [row] = _rows(db)
    with pytest.raises(notice_service.CannotSendAgain):
        notice_service.send_again(db, tenant_row.id, row.id, actor_party_id=person.id)


def test_contacts_are_off_until_the_kind_marks_them_and_a_rule_allows(db, tenant_row):
    with pytest.raises(BadRequestError, match="audience"):
        notice_service.save_rule(
            db,
            tenant_row.id,
            NOTICE,
            replace(notice_service.default_rule(NOTICE), audiences=("contacts",)),
            channels={},
            actor_party_id=None,
        )


def test_the_staff_list_is_declared():
    assert [spec.route for spec in LISTS] == ["messages"]


def test_a_kind_that_needs_a_check_cannot_be_declared_without_one():
    with pytest.raises(ContributionError, match="check"):
        NoticeType(code="claims.due", label="Due", variables=(), must_check=True)


def test_a_made_up_address_is_not_an_address():
    assert deliverable("x@placeholder.local") is None
    assert deliverable("x@example.test") == "x@example.test"


def test_nobody_reads_another_persons_messages(db, tenant_row, person):  # noqa: F811
    _publish_screen(db, tenant_row)
    notice_service.raise_notice(
        db,
        tenant_row.id,
        replace(NOTICE, channels=("screen",)),
        key="claim:9",
        values={"claim": "C-9"},
        audiences={"requester": [person.id]},
    )
    assert messages_of(db, tenant_row.id, uuid4()) == []
    mark_read(db, tenant_row.id, uuid4())
    assert unread_count(db, tenant_row.id, person.id) == 1


def test_a_warning_says_the_day_of_the_stop(db, tenant_row):
    warning = replace(NOTICE, warns_of_stop=True)
    with pytest.raises(ValueError, match="day"):
        notice_service.raise_notice(
            db, tenant_row.id, warning, key="w:1", values={"claim": "C"}
        )
    notice_service.raise_notice(
        db,
        tenant_row.id,
        warning,
        key="w:1",
        values={"claim": "C"},
        stops_on=date(2026, 12, 31),
        now=NOON,
    )
    [row] = _rows(db)
    assert row.stops_on == date(2026, 12, 31) and row.for_customer
