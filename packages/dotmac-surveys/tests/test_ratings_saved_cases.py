"""Saved cases: made-up rows shaped like today's support-CSAT cases.

``data/rating_cases.json`` holds the rows and the figures worked out separately
with plain arithmetic. The rows go in through ``import_rating`` and every read
must give the same figures, month by month.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_surveys import (
    ImportRating,
    InvitationStatus,
    RatingFacts,
    RatingFilter,
    RatingPage,
    RatingSubject,
    SaveRatingSettings,
    SurveyConflict,
    import_rating,
    rating_by,
    rating_for,
    rating_rows,
    rating_summary,
    rating_trend,
    save_rating_settings,
)
from sqlalchemy.orm import Session

CASES = json.loads((Path(__file__).parent / "data" / "rating_cases.json").read_text())
Q = Decimal("0.0001")


def _when(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


@pytest.fixture
def loaded(db: Session, scope: TenantScope) -> TenantScope:
    save_rating_settings(
        db,
        scope=scope,
        command=SaveRatingSettings(
            **{**CASES["settings"], "subjects": tuple(CASES["settings"]["subjects"])}
        ),
    )
    teams, people = CASES["teams"], CASES["people"]
    for row in CASES["requests"]:
        team, person = teams[row["team"]], people[row["person"]]
        import_rating(
            db,
            scope=scope,
            command=ImportRating(
                subject=RatingSubject(row["source"], row["subject_id"]),
                cycle_key=row["cycle_key"],
                state=InvitationStatus(row["state"]),
                asked_at=_when(row["asked_at"]),  # type: ignore[arg-type]
                finished_at=_when(row["finished_at"]),
                facts=RatingFacts(
                    customer_ref=row["customer_ref"],
                    customer_label=row["customer_label"],
                    team_id=uuid.UUID(team["id"]),
                    team_label=team["label"],
                    rated_kind=row["rated_kind"],
                    rated_id=person["id"],
                    rated_label=person["label"],
                    asked_via=row["channel"],
                ),
                invitation_id=uuid.UUID(row["invitation_id"]),
                response_id=uuid.UUID(row["response_id"])
                if row["response_id"]
                else None,
                rating=row["rating"],
                answered_at=_when(row["answered_at"]),
            ),
        )
    return scope


def _q(value: Decimal | None) -> str | None:
    return None if value is None else str(value.quantize(Q))


def _same(figures, expected: dict[str, object]) -> None:  # type: ignore[no-untyped-def]
    assert figures.asked == expected["asked"]
    assert figures.answered == expected["answered"]
    assert figures.positive == expected["positive"]
    assert _q(figures.average) == expected["average"]
    assert _q(figures.positive_percent) == expected["positive_percent"]
    assert _q(figures.response_rate) == expected["response_rate"]


def test_summary_equals_the_saved_figures(db: Session, loaded: TenantScope) -> None:
    expected = CASES["expect"]["summary"]
    summary = rating_summary(db, scope=loaded, filter=RatingFilter())
    _same(summary, expected)
    assert summary.withdrawn == expected["withdrawn"]
    assert {str(k): v for k, v in summary.counts.items()} == expected["counts"]


SUB = json.loads((Path(__file__).parent / "data" / "sub_months.json").read_text())


def test_months_equal_what_todays_sub_code_gives(
    db: Session, loaded: TenantScope
) -> None:
    """``data/sub_months.json`` was made by running today's Sub report code
    (``support_csat.report_summary`` and ``report_trend``) over the same made-up
    rows (``data/generate_sub_months.py.txt``). Sub's table has two sources and
    no withdrawn state, so the comparison is over ticket and conversation rows."""
    buckets = rating_by(
        db,
        scope=loaded,
        group="month",
        filter=RatingFilter(subject_types=("ticket", "conversation")),
    )
    assert [b.key for b in buckets] == sorted(SUB["months"])
    for bucket in buckets:
        sub = SUB["months"][bucket.key]
        assert bucket.asked == sub["asked"]
        assert bucket.answered == sub["answered"]
        assert bucket.positive == sub["positive"]
        assert bucket.average == pytest.approx(
            Decimal(sub["average"]), abs=Decimal("0.0001")
        )
        assert bucket.positive_percent == pytest.approx(
            Decimal(sub["positive_percent"]), abs=Decimal("0.0001")
        )
        assert bucket.response_rate == pytest.approx(
            Decimal(sub["response_rate"]), abs=Decimal("0.0001")
        )
    days = rating_trend(
        db,
        scope=loaded,
        filter=RatingFilter(subject_types=("ticket", "conversation")),
        period="day",
    )
    assert [(d.period, d.asked, d.answered, d.positive) for d in days] == [
        (d["period"], d["asked"], d["answered"], d["positive"]) for d in SUB["days"]
    ]


def test_months_equal_saved_sub_months(db: Session, loaded: TenantScope) -> None:
    expected = CASES["expect"]["by_month"]
    buckets = rating_by(db, scope=loaded, group="month", filter=RatingFilter())
    assert [b.key for b in buckets] == sorted(expected)
    for bucket in buckets:
        _same(bucket, expected[bucket.key])
    trend = rating_trend(db, scope=loaded, filter=RatingFilter(), period="month")
    assert [p.period for p in trend] == sorted(expected)
    for point in trend:
        assert point.asked == expected[point.period]["asked"]
        assert point.answered == expected[point.period]["answered"]
        assert _q(point.average) == expected[point.period]["average"]


@pytest.mark.parametrize(
    ("group", "name"),
    [
        ("source", "by_source"),
        ("team", "by_team"),
        ("rated", "by_rated"),
        ("asked_via", "by_asked_via"),
    ],
)
def test_every_grouping_equals_the_saved_figures(
    db: Session, loaded: TenantScope, group: str, name: str
) -> None:
    expected = CASES["expect"][name]
    buckets = rating_by(db, scope=loaded, group=group, filter=RatingFilter())  # type: ignore[arg-type]
    assert {b.key for b in buckets} == set(expected)
    for bucket in buckets:
        _same(bucket, expected[bucket.key])


def test_the_zone_decides_the_month(db: Session, loaded: TenantScope) -> None:
    """Sub sets no zone and reads the server's (UTC by default): UTC is the
    default here and equals the saved Sub months. One row finished at 23:30 UTC
    on 31 January is February in a UTC+1 zone."""
    assert CASES["time_zone"]["zone"] == "UTC"
    utc = rating_by(db, scope=loaded, group="month", filter=RatingFilter())
    assert [b.key for b in utc] == sorted(CASES["expect"]["by_month"])
    zone = CASES["time_zone"]["other_zone_checked"]
    expected = CASES["expect"]["by_month_lagos"]
    local = rating_by(db, scope=loaded, group="month", filter=RatingFilter(), tz=zone)
    assert {b.key: b.asked for b in local} == {
        k: v["asked"] for k, v in expected.items()
    }
    assert expected != CASES["expect"]["by_month"]
    points = rating_trend(
        db, scope=loaded, filter=RatingFilter(), period="month", tz=zone
    )
    assert {p.period: p.answered for p in points} == {
        k: v["answered"] for k, v in expected.items()
    }
    with pytest.raises(ValueError, match="unknown time zone"):
        rating_by(
            db, scope=loaded, group="month", filter=RatingFilter(), tz="Not/AZone"
        )


def test_one_ticket_rated_through_two_old_sources_counts_once(
    db: Session, scope: TenantScope
) -> None:
    """The ticket rating is the one request for the close; the survey answer is
    refused as a second one; the visit rating is its own subject."""
    mixed = CASES["mixed_sources"]
    save_rating_settings(
        db,
        scope=scope,
        command=SaveRatingSettings(
            enabled=True, subjects=tuple(CASES["settings"]["subjects"])
        ),
    )
    finished = _when(mixed["finished_at"])
    answered = _when(mixed["answered_at"])

    def command(row: dict) -> ImportRating:  # type: ignore[type-arg]
        return ImportRating(
            subject=RatingSubject(row["source"], row["subject_id"]),
            cycle_key=row["cycle_key"],
            state=InvitationStatus.COMPLETED,
            asked_at=finished,  # type: ignore[arg-type]
            finished_at=finished,
            facts=RatingFacts(customer_ref="cust-5000"),
            rating=row["rating"],
            answered_at=answered,
        )

    for row in mixed["legacy"]:
        if row["counts"]:
            import_rating(db, scope=scope, command=command(row))
        else:
            with pytest.raises(SurveyConflict):
                import_rating(db, scope=scope, command=command(row))
    expect = mixed["expect"]
    summary = rating_summary(db, scope=scope, filter=RatingFilter())
    assert (summary.asked, summary.answered) == (expect["asked"], expect["answered"])
    for bucket in rating_by(db, scope=scope, group="source", filter=RatingFilter()):
        want = expect["by_source"][bucket.key]
        assert (bucket.answered, _q(bucket.average)) == (
            want["answered"],
            want["average"],
        )
    ticket = rating_for(db, scope=scope, subject=RatingSubject("ticket", "T-5000"))
    assert ticket is not None and ticket.rating == expect["ticket_rating"]


def test_labels_are_the_names_asked_with(db: Session, loaded: TenantScope) -> None:
    labels = {
        b.key: b.label
        for b in rating_by(db, scope=loaded, group="team", filter=RatingFilter())
    }
    for team in CASES["teams"].values():
        assert labels[team["id"]] == team["label"]


def test_a_period_and_a_source_narrow_the_summary(
    db: Session, loaded: TenantScope
) -> None:
    february = RatingFilter(
        finished_from=datetime.fromisoformat("2026-02-01T00:00:00+00:00"),
        finished_to=datetime.fromisoformat("2026-03-01T00:00:00+00:00"),
    )
    _same(
        rating_summary(db, scope=loaded, filter=february),
        CASES["expect"]["february_only"],
    )
    _same(
        rating_summary(
            db, scope=loaded, filter=RatingFilter(subject_types=("ticket",))
        ),
        CASES["expect"]["tickets_only"],
    )


def test_the_list_pages_and_counts(db: Session, loaded: TenantScope) -> None:
    everything = rating_rows(
        db, scope=loaded, filter=RatingFilter(), page=RatingPage(limit=4)
    )
    assert everything.total == len(CASES["requests"]) and len(everything.rows) == 4
    answered_first = [r.answered_at for r in everything.rows]
    assert answered_first == sorted(answered_first, reverse=True)  # newest answer first
    fives = rating_rows(
        db, scope=loaded, filter=RatingFilter(rating=5), page=RatingPage()
    )
    assert {r.rating for r in fives.rows} == {5} and fives.total == CASES["expect"][
        "summary"
    ]["counts"]["5"]
    last = rating_rows(
        db, scope=loaded, filter=RatingFilter(), page=RatingPage(limit=100, offset=100)
    )
    assert last.rows == () and last.total == len(CASES["requests"])
