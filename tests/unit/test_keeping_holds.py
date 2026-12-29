"""What a legal hold covers, the one question of every removal by time, and the
refusals of releasing a paper. The tables' rules (PostgreSQL) and the
files cleanup are not covered here."""

from __future__ import annotations

from contextlib import contextmanager, nullcontext
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_document_rendering import keeping_link, past_time
from dotmac_kernel import contributions, keeping_times
from dotmac_kernel.contributions import ContributionRegistry, install_contributions
from dotmac_kernel.doctype_resource import loaded_resources
from dotmac_kernel.lists import ActionRefused, SaidRefusal
from dotmac_kernel.models import Party, PartyType, UserCredential
from dotmac_kernel.permissions import (
    PermissionCatalogue,
    active_permissions,
    install_permissions,
)
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_party import manifest as party_manifest
from dotmac_records import bin as recycle
from dotmac_records import holds, service
from dotmac_records import manifest as records_manifest
from dotmac_records.models import LegalHoldCase, LegalHoldTarget
from dotmac_staff_workspace.list_runtime import make_context, permission_codes

PERSON, OTHER = uuid4(), uuid4()

#: what installing contributions sets in the platform (as test_core_links)
_HELD = (
    "_active",
    "_datasets",
    "_grounds",
    "_followers",
    "_links",
    "_held_handlers",
)


def _covers(target, *, about=None, series=None, record_id=None):
    return service._covers(
        target,
        about=about,
        series=series,
        series_version=None,
        record_id=record_id,
    )


def test_a_hold_on_a_person_stops_theirs_and_what_cannot_be_told() -> None:
    target = LegalHoldTarget(cohort_snapshot={"about": [str(PERSON)]})

    assert _covers(target, about=frozenset({PERSON})) is True
    assert _covers(target, about=frozenset({OTHER})) is None
    assert _covers(target) is False


def test_a_hold_on_a_series_or_a_record_stops_only_that() -> None:
    series = LegalHoldTarget(series_code="keeping:a.b", series_version=1)
    record_id = uuid4()
    record = LegalHoldTarget(record_id=record_id)

    assert _covers(series, series="keeping:a.b") is True
    assert _covers(series, series="keeping:c.d") is None
    assert _covers(series) is None
    assert _covers(record, record_id=record_id) is True
    assert _covers(record, record_id=uuid4()) is None


def test_a_hold_on_everything_or_a_cohort_nobody_can_read_stops_all() -> None:
    for snapshot in ({"about": service.EVERYTHING}, {"filter": "old"}):
        target = LegalHoldTarget(cohort_snapshot=snapshot)
        assert _covers(target, about=frozenset({OTHER})) is False


def test_the_hold_that_names_the_thing_is_the_answer(monkeypatch) -> None:
    monkeypatch.setattr(keeping_times, "_HOLDS", [])
    assert keeping_times.removal_held(None, uuid4()) is False
    for held in (keeping_times.Held("H-1", False), keeping_times.Held("H-2", True)):
        keeping_times.register_hold(lambda db, tenant_id, held=held, **_: held)

    assert keeping_times.hold_over(None, uuid4()).name == "H-2"
    assert keeping_times.removal_held(None, uuid4()) is True


def _press(monkeypatch, *, hold=None, ready=True, listed=True, refuses=False):
    row = SimpleNamespace(id=uuid4(), number="N1")
    done = []

    def release(*args, **kwargs):
        if refuses:
            raise ValueError("held")
        done.append(args)

    monkeypatch.setattr(
        past_time,
        "disposal",
        lambda: SimpleNamespace(ready=lambda db, t: ready, release=release),
    )
    monkeypatch.setattr(
        past_time,
        "past_time",
        lambda ctx, only=None: [(row, 12, hold, None)] if listed else [],
    )
    monkeypatch.setattr(past_time, "write_audit_event", lambda *a, **k: None)
    ctx = SimpleNamespace(
        db=SimpleNamespace(begin_nested=nullcontext),
        tenant_id=uuid4(),
        actor_id=str(uuid4()),
        now=datetime.now(UTC),
    )
    return lambda: past_time._release(ctx, str(row.id), {}), done


@pytest.mark.parametrize(
    "found",
    [{"listed": False}, {"ready": False}, {"refuses": True}],
    ids=["held since the page", "purging off", "a refused removal"],
)
def test_nothing_is_released(monkeypatch, found) -> None:
    press, done = _press(monkeypatch, **found)

    with pytest.raises(ActionRefused):
        press()
    assert done == []


def test_the_refusal_names_the_hold_in_the_way(monkeypatch) -> None:
    press, done = _press(monkeypatch, hold="H-1")

    with pytest.raises(SaidRefusal) as refused:
        press()
    assert "H-1" in refused.value.word.default
    assert done == []


@pytest.mark.parametrize(
    "named, taken_over",
    [(("contracts",), False), ((), True)],
    ids=["another module names the file", "taken over from an old system"],
)
def test_a_file_something_else_keeps(monkeypatch, named, taken_over) -> None:
    monkeypatch.setattr(keeping_link, "list_holds", lambda *a, **k: [])
    monkeypatch.setattr(keeping_link, "active_link", lambda *a, **k: None)
    monkeypatch.setattr(
        keeping_link,
        "referencing_tables",
        lambda *a, **k: ("issued_documents", *named),
    )
    monkeypatch.setattr(
        keeping_link,
        "get_file",
        lambda *a, **k: SimpleNamespace(
            taken_over_at=datetime.now(UTC) if taken_over else None
        ),
    )
    row = SimpleNamespace(id=uuid4(), file_id=uuid4())

    assert keeping_link._Records().held(None, uuid4(), [row]) == {row.id}


def test_no_time_can_be_set_for_papers_yet(monkeypatch) -> None:
    written = []
    monkeypatch.setattr(keeping_times, "write_owned", lambda *a, **k: written.append(a))
    set_time = past_time.TIMES_LIST.actions[0].command
    ctx = SimpleNamespace(db=None, tenant_id=uuid4(), actor_id=str(uuid4()))

    with pytest.raises(ActionRefused):
        set_time(ctx, "keep_letters_months", {"months": 12, "why": "x"})
    assert written == []


def test_a_hold_follows_merges_on_both_sides() -> None:
    first, second, last = uuid4(), uuid4(), uuid4()
    kept = {first: second, second: last}

    def same(one):
        while one in kept:
            one = kept[one]
        return one

    for held, asked in ((first, last), (last, first), (first, second)):
        target = LegalHoldTarget(cohort_snapshot={"about": [str(held)]})
        said = service._covers(
            target,
            about=frozenset({asked}),
            series=None,
            series_version=None,
            record_id=None,
            same=same,
        )
        assert said is True


def _page_context(db, tenant_id, holds_right):
    """The context the holds' own page builds: the rights its list looks up."""
    item = next(one for one in loaded_resources() if one.model is LegalHoldCase)
    asker = SimpleNamespace(id=uuid4())
    codes = permission_codes(item.kind.declared.spec)
    return make_context(db, tenant_id, asker, holds_right, codes)


@pytest.fixture
def with_party():
    """Records and party composed, and the platform's own state put back after."""
    held = {name: getattr(contributions, name) for name in _HELD}
    held["_held_handlers"] = dict(held["_held_handlers"])
    modules = [party_manifest.module, records_manifest.module]
    install_contributions(ContributionRegistry(modules))
    install_permissions(PermissionCatalogue.from_manifests(modules))
    yield
    for name, value in held.items():
        setattr(contributions, name, value)


def _person(db, tenant_id, name, *, active=True):
    row = Party(
        tenant_id=tenant_id,
        party_type=PartyType.person,
        display_name=name,
        is_active=active,
    )
    db.add(row)
    db.flush()
    return row.id


def test_the_page_finds_a_leaver_with_its_own_rights(
    db, tenant_row, with_party
) -> None:
    """No running record stands behind either person (D-929)."""
    here = _person(db, tenant_row.id, "Leaver Present")
    gone = _person(db, tenant_row.id, "Leaver Switched Off", active=False)

    def super_administrator(code):
        return code in active_permissions().codes()

    ctx = _page_context(db, tenant_row.id, super_administrator)
    found, _ = holds._parties(ctx, "Leaver")
    assert {value for value, _ in found} == {f"party:{here}", f"party:{gone}"}
    assert holds._About().named(ctx, [f"party:{gone}"]) == [
        (f"party:{gone}", "Leaver Switched Off")
    ]

    without = _page_context(
        db,
        tenant_row.id,
        lambda code: code != "party.see_all" and super_administrator(code),
    )
    assert holds._parties(without, "Leaver")[0] == []
    assert holds._About().named(without, [f"party:{gone}"]) == []


def test_without_party_a_leaver_with_a_sign_in_only_is_offered(db, tenant_row) -> None:
    signed_in = _person(db, tenant_row.id, "Signed In Once", active=False)
    _person(db, tenant_row.id, "Signed In Never")
    db.add(
        UserCredential(
            tenant_id=tenant_row.id,
            party_id=signed_in,
            password_hash="x",
        )
    )
    db.flush()
    ctx = SimpleNamespace(db=db, tenant_id=tenant_row.id)

    found, _ = holds._staff(ctx, "Signed In", ())

    assert found == ((str(signed_in), "Signed In Once"),)


def test_the_page_asks_the_rights_of_what_shows_a_person(monkeypatch) -> None:
    openers = (SimpleNamespace(read_right="shop.customer.read"),)
    monkeypatch.setattr(holds, "active_contributions", lambda point: openers)
    monkeypatch.setattr(
        holds,
        "rights_where_installed",
        stand_in(holds.rights_where_installed, lambda *c: lambda: c),
    )

    assert holds.asked_rights() == (
        holds.PLACE,
        holds.LIFT,
        "party.party.read",
        "party.see_all",
        "shop.customer.read",
    )


@pytest.mark.parametrize(
    "snapshot, said",
    [
        ({"about": service.EVERYTHING}, service._STOPS_ALL),
        ({"about": [str(PERSON)]}, service._STOPS_PEOPLE),
        (None, service._STOPS_ALL),
    ],
    ids=["everything", "a person", "nothing readable"],
)
def test_a_hold_says_what_it_stops(snapshot, said) -> None:
    target = LegalHoldTarget(cohort_snapshot=snapshot)

    assert service._stops([target]) == said


def test_a_hold_naming_nothing_and_one_wholly_released_say_so() -> None:
    released = LegalHoldTarget(released_at=datetime.now(UTC))

    assert service._stops([]) == service._STOPS_ALL
    assert service._stops([released]).startswith("Nothing")


def test_a_hold_pressed_during_the_daily_removal_stops_the_rest(
    monkeypatch,
) -> None:
    """One save for each entry, and each asks the holds again (D-950)."""
    entries = [uuid4(), uuid4(), uuid4()]
    saves, gone, holds_open = [], [], []

    @contextmanager
    def transaction():
        yield None
        saves.append(len(gone))
        if gone:  # the waiting hold goes in between two entries
            holds_open.append("H-1")

    monkeypatch.setattr(recycle, "removal_limit", lambda db, **_: 100)
    monkeypatch.setattr(recycle, "_due", lambda db, tenant_id, now: entries)
    monkeypatch.setattr(recycle, "conflict_savepoint", lambda db: nullcontext())
    monkeypatch.setattr(recycle, "record_types", lambda: {"a.b": None})
    monkeypatch.setattr(
        recycle,
        "_locked",
        lambda db, t, entry_id, **_: SimpleNamespace(id=entry_id, record_type="a.b"),
    )
    monkeypatch.setattr(recycle, "_entry_held", lambda *a: bool(holds_open))
    monkeypatch.setattr(recycle, "_remove", lambda db, e, actor: gone.append(e.id))

    run = recycle.remove_due_saving_each(
        transaction, tenant_id=uuid4(), now=datetime.now(UTC)
    )

    assert (run.removed, run.held) == (1, 2)
    assert gone == entries[:1]
    assert len(saves) == 4  # the list of what is due, then one for each
