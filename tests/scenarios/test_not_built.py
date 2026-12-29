"""Journeys with no road to play in this version yet, each with its owners.

Each ends Missing so it cannot pass over nothing. Where a module has functions
but no page or right, one person per role cannot be played, and it is said.
"""

from __future__ import annotations

import pytest

from tests.scenarios.journey import Missing, gap

_WALKS = {
    "J25 what no walk plays": (
        gap(
            "network control",
            "settings written to an OLT and read back: not built, no recording of "
            "a real OLT's answers (WRITERS is empty); changing and removing there "
            "not built",
        ),
    ),
    "J48 what no walk plays": (
        gap(
            "positioning",
            "the customer sees no technician location: dotmac-positioning declares no "
            "customer view",
        ),
        gap(
            "surveys",
            "nothing asks the customer to rate the technician when a visit is "
            "completed",
        ),
    ),
    "J12 AI front desk": (
        gap("stage 5", "no AI answers a customer: the AI framework is not built"),
    ),
    "J41 autopay and saved cards": (
        gap(
            "payments",
            "no saved card or permission to charge is kept for a customer, and no"
            " payment is taken on a due day",
        ),
    ),
    "J2 a technician's visit": (
        gap(
            "work-orders",
            "a visit does not start by itself when the technician comes near "
            "the address: no distance setting",
        ),
    ),
    "J30 the network map": (
        gap(
            "fiber plant",
            "a technician correcting a map point from the field is not walked",
        ),
    ),
    "J42 a reseller pays": (
        gap(
            "billing",
            "one payment for a reseller's customers can't be made: paying for "
            "others refuses its switch (dotmac_customers/pays_for.py:65)",
        ),
    ),
    "J50 a site survey": (
        gap(
            "qualification",
            "no page for a field check's case, evidence and decision "
            "(dotmac_qualification/models.py keeps them, definitions.py shows none)",
        ),
        gap(
            "work-orders",
            "the survey visit that finds out is not walked",
        ),
    ),
    "J52 the dispatcher's day": (
        gap(
            "work-orders",
            "giving visits by rules and availability is not walked "
            "(dotmac_work_orders/planning.py)",
        ),
        gap(
            "positioning",
            "no team map and no playback of movements: dotmac-positioning has no page",
        ),
        gap(
            "surveys",
            "the technician's ratings are not shown to the dispatcher or manager",
        ),
    ),
    "J58 customer notices": (
        gap(
            "messaging",
            "push to a phone: dotmac-connector-fcm sends, but no app registers a "
            "phone yet (the phone app is later)",
        ),
    ),
    "J73 records and lists": (
        gap(
            "services",
            "no list of kinds of connection is kept: the kind is a word typed on the "
            "sale",
        ),
    ),
    "P3 posts: calendar, approval, publishing": (
        gap("content", "approval before ready and the calendar page: not walked"),
        gap("publishing", "walked with a stand-in connection, not by the page"),
        gap("af57", "no channel connector publishes a post"),
    ),
    "P4 advert and post figures, spend": (
        gap("af57", "no connector reads the figures of a post"),
    ),
    "P5 website visits and news sign-up": (
        gap("marketing", "no website visit is taken in"),
        gap("marketing", "no news sign-up with its consent"),
    ),
    "P9 birthday and service anniversary messages": (
        gap("people (8e4)", "the staff ones, as in ERP"),
    ),
}


@pytest.mark.parametrize(
    "walk",
    [
        pytest.param(
            "J25 what no walk plays",
            marks=pytest.mark.journey("J25"),
        ),
        pytest.param(
            "J48 what no walk plays",
            marks=pytest.mark.journey("J48"),
        ),
        pytest.param(
            "J12 AI front desk",
            marks=pytest.mark.journey("J12"),
        ),
        pytest.param(
            "J41 autopay and saved cards",
            marks=pytest.mark.journey("J41"),
        ),
        pytest.param(
            "J2 a technician's visit",
            marks=pytest.mark.journey("J2"),
        ),
        pytest.param(
            "J30 the network map",
            marks=pytest.mark.journey("J30"),
        ),
        pytest.param(
            "J42 a reseller pays",
            marks=pytest.mark.journey("J42"),
        ),
        pytest.param(
            "J50 a site survey",
            marks=pytest.mark.journey("J50"),
        ),
        pytest.param(
            "J52 the dispatcher's day",
            marks=pytest.mark.journey("J52"),
        ),
        pytest.param(
            "J58 customer notices",
            marks=pytest.mark.journey("J58"),
        ),
        pytest.param(
            "J73 records and lists",
            marks=pytest.mark.journey("J73"),
        ),
        pytest.param(
            "P3 posts: calendar, approval, publishing",
            marks=pytest.mark.journey("P3", part=True),
        ),
        pytest.param(
            "P4 advert and post figures, spend",
            marks=pytest.mark.journey("P4", part=True),
        ),
        pytest.param(
            "P5 website visits and news sign-up",
            marks=pytest.mark.journey("P5", part=True),
        ),
        pytest.param(
            "P9 birthday and service anniversary messages",
            marks=pytest.mark.journey("P9", part=True),
        ),
    ],
)
def test_not_built(walk: str) -> None:
    raise Missing(f"{walk}:\n" + "\n".join(_WALKS[walk]))
