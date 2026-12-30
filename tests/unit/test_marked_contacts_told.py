"""A contact marked for tickets and visits is told (D-621)."""

from types import SimpleNamespace
from uuid import UUID

from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_services import notices as services
from dotmac_template_studio import notice_service
from dotmac_template_studio.notices import CONTACTS, NoticeType
from dotmac_ticketing.screens import notices as ticketing
from dotmac_work_orders import notices as visits


def test_ticket_visit_and_service_messages_name_the_mark() -> None:
    for notice in (
        ticketing.OPENED,
        ticketing.ANSWERED,
        visits.MOVED,
        visits.FINISHED,
        visits.CHOOSE,
        visits.BOOKED,
        services.BACK,
        services.ENDED,
    ):
        assert notice.contact_mark == "tickets_visits"


def test_by_default_only_a_marked_kind_reaches_contacts() -> None:
    marked = NoticeType(code="claims.a", label="A", variables=(), contact_mark="x")
    plain = NoticeType(code="claims.b", label="B", variables=())
    assert CONTACTS in notice_service.default_rule(marked).audiences
    assert CONTACTS not in notice_service.default_rule(plain).audiences


def test_contacts_of_the_named_customers_are_added(monkeypatch) -> None:
    contact, customer = UUID(int=1), UUID(int=2)
    monkeypatch.setattr(
        notice_service,
        "people_contacts",
        stand_in(notice_service.people_contacts, lambda *a: {contact}),
    )
    monkeypatch.setattr(notice_service, "contact_source", lambda _t: None)
    marked = NoticeType(code="claims.a", label="A", variables=(), contact_mark="x")
    rule = notice_service.default_rule(marked)
    found = notice_service._contacts(None, contact, marked, rule, None, [customer])
    assert found == {contact}


def test_money_warnings_go_to_the_bill_contacts_only() -> None:
    assert services.OFF.contact_mark == services.STOPS_ON.contact_mark == "money"
    assert "why" not in services.OFF_CONTACT.variables


def test_a_record_with_its_own_contacts_never_asks_by_the_person(monkeypatch) -> None:
    ours, theirs = UUID(int=1), UUID(int=2)
    monkeypatch.setattr(
        notice_service,
        "people_contacts",
        stand_in(notice_service.people_contacts, lambda *a: {theirs}),
    )
    monkeypatch.setattr(
        notice_service,
        "contact_source",
        lambda _t: SimpleNamespace(contacts=lambda *a: [ours]),
    )
    marked = NoticeType(code="claims.a", label="A", variables=(), contact_mark="x")
    rule = notice_service.default_rule(marked)
    found = notice_service._contacts(
        None, ours, marked, rule, ("ticket", ours), [theirs]
    )
    assert found == {ours}
