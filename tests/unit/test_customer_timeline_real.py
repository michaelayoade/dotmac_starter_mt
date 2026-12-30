"""D-1246: the timeline on the example app's own modules and records. Nothing
stands in for a record or its list; the cases beside this one replace
``_kinds`` and so could not see which reader it took."""

from __future__ import annotations

import pytest
from dotmac_customers import timeline
from dotmac_inbox.screens.manifest import module as inbox_screens
from dotmac_kernel.contributions import active_contributions, install_contributions
from dotmac_kernel.modules import ModuleRegistry

from tests.reference_app.composition import full_assembly

SOURCES = {
    "billing.invoices",
    "billing.money_back",
    "billing.payments",
    "billing.voided",
    "inbox.conversations",
    "projects.projects",
    "sales.orders",
    "sales.quotes",
    "services.states",
    "ticketing.tickets",
    "work_orders.visits",
}


@pytest.fixture
def sources() -> tuple[timeline.Source, ...]:
    # the inbox with its pages, which say its records and its line on a customer
    modules = [m for m in full_assembly().modules if m.code != "inbox"]
    registry = ModuleRegistry([*modules, inbox_screens])
    install_contributions(registry.contributions, set())
    return tuple(e.target for e in active_contributions(timeline.TIMELINE_POINT))


def test_every_source_has_its_record_and_a_list_that_answers_for_it(
    sources: tuple[timeline.Source, ...],
) -> None:
    assert {source.code for source in sources} == SOURCES
    kinds = timeline._kinds()
    for source in sources:
        read, reader = kinds[source.kind]
        assert read.endswith(".read")
        assert callable(reader.records), source.code


def test_each_line_can_link_because_its_record_has_a_page(
    sources: tuple[timeline.Source, ...],
) -> None:
    """The record page takes every record kind's read right for its links."""
    said = {
        spec.kind for module in full_assembly().modules for spec in module.records
    } | {spec.kind for spec in inbox_screens.records}
    assert {source.kind for source in sources} <= said
