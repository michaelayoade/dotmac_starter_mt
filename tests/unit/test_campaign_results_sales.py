"""A lead counts once, for the campaign of its first contact."""

from uuid import uuid4

from dotmac_sales.campaign_results import counted_for


def test_first_contact_counts_and_a_setting_takes_the_last() -> None:
    lead, first, second = uuid4(), uuid4(), uuid4()
    contacts = [(lead, first), (lead, second)]
    assert counted_for(contacts, last=False) == {lead: first}
    assert counted_for(contacts, last=True) == {lead: second}


def test_an_unknown_first_contact_is_not_given_to_a_later_campaign() -> None:
    lead, later = uuid4(), uuid4()
    assert counted_for([(lead, None), (lead, later)], last=False) == {lead: None}
