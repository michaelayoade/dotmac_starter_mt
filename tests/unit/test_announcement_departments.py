"""Announcements to departments, told, taken down. Written new, not run."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.notice_road import Withdrawn
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_learning import announcement_records, announcements, departments
from sqlalchemy import literal, select


class _Db:
    """The announcement asked for, and the departments it names."""

    def __init__(self, ann=None, named=()) -> None:
        self.ann, self.named, self.added = ann, list(named), []

    def scalars(self, query):
        if "announcement_departments" in str(query):
            return list(self.named)
        return SimpleNamespace(first=lambda: self.ann)

    def get(self, model, key, **_: object):
        return self.ann

    def add(self, row) -> None:
        self.added.append(row)

    def flush(self) -> None:
        pass


def _ann(cohort=None, withdrawn=None, author=None):
    return SimpleNamespace(
        id=uuid4(),
        tenant_id=uuid4(),
        cohort_id=cohort,
        author_person_id=author or uuid4(),
        title="t",
        body_md="m",
        body_html="<p>m</p>",
        withdrawn_at=withdrawn,
        created_at=None,
        updated_at=None,
    )


def _add(db, ann, department, told) -> None:
    announcements.add_department(
        db,
        tenant_id=ann.tenant_id,
        announcement_id=ann.id,
        department_id=department,
        fanout=lambda db, fact, people: told.extend(people),
    )


def test_one_more_department_is_told(monkeypatch) -> None:
    person, told = uuid4(), []
    monkeypatch.setattr(departments, "members", lambda *a: (person,))
    ann = _ann()
    db = _Db(ann, named=[uuid4()])
    _add(db, ann, uuid4(), told)
    assert told == [person]
    assert len(db.added) == 1


@pytest.mark.parametrize("why", ["everybody", "taken down", "named already"])
def test_a_department_is_not_added(why: str) -> None:
    department, told = uuid4(), []
    ann = _ann(withdrawn=object() if why == "taken down" else None)
    db = _Db(ann, named=[department] if why == "named already" else [])
    with pytest.raises(ConflictError):
        _add(db, ann, department, told)
    assert not told and not db.added


def test_without_a_keeper_of_departments_there_is_nothing_to_choose(
    monkeypatch,
) -> None:
    monkeypatch.setattr(departments, "_keepers", lambda: ())
    assert departments.choices(None, uuid4()) == []
    assert departments.members(None, uuid4(), (uuid4(),)) == ()


def _taking_down(monkeypatch, supers=()) -> tuple[list, list, list]:
    taken: list = []
    back: list = []
    written: list = []
    monkeypatch.setattr(
        announcement_records.announcements, "delete", lambda db, c: taken.append(c)
    )
    monkeypatch.setattr(
        announcement_records,
        "is_super_administrator",
        lambda db, tenant, person: person in supers,
    )
    monkeypatch.setattr(
        announcement_records,
        "withdraw_notices",
        lambda db, tenant, codes, key, *, reason: (
            back.append((codes, key, reason)) or Withdrawn(2, ("one",))
        ),
    )
    monkeypatch.setattr(
        announcement_records,
        "write_audit_event",
        lambda db, **said: written.append(said),
    )
    return taken, back, written


def test_only_who_posted_it_takes_it_down(monkeypatch) -> None:
    taken, back, written = _taking_down(monkeypatch)
    author = uuid4()
    ann = _ann(author=author)
    ctx = SimpleNamespace(db=_Db(ann), tenant_id=ann.tenant_id, actor_id=str(uuid4()))
    with pytest.raises(ConflictError):
        announcement_records._take_down(ctx, str(ann.id), {})
    assert not taken
    ctx.actor_id = str(author)
    announcement_records._take_down(ctx, str(ann.id), {})
    assert [c.announcement_id for c in taken] == [ann.id]
    assert back == [
        (("learning.announcement",), f"learning.announcement:{ann.id}", "taken down")
    ]
    assert written[0]["details"] == {
        "messages_withdrawn": 2,
        "messages_already_sent": 1,
    }


def test_a_super_administrator_takes_it_down_too(monkeypatch) -> None:
    other, ann = uuid4(), _ann()
    taken, _, _ = _taking_down(monkeypatch, supers=(other,))
    ctx = SimpleNamespace(db=_Db(ann), tenant_id=ann.tenant_id, actor_id=str(other))
    announcement_records._take_down(ctx, str(ann.id), {})
    assert taken


def test_one_occurrence_for_all_its_readers(monkeypatch) -> None:
    said: list = []
    monkeypatch.setattr(
        announcement_records,
        "raise_notice",
        stand_in(
            announcement_records.raise_notice,
            lambda db, tenant, code, **kw: said.append(kw),
        ),
    )
    ann, readers = _ann(), (uuid4(), uuid4())
    announcement_records._told(None, ann, readers)
    assert [(s["key"], s["audiences"]) for s in said] == [
        (f"learning.announcement:{ann.id}", {"person": list(readers)})
    ]


def test_the_message_has_a_text_for_each_of_its_channels() -> None:
    assert {t.channel for t in announcement_records.TEXTS} == set(
        announcement_records.NOTICE.channels
    )


def test_a_list_shows_only_what_is_for_the_reader(monkeypatch) -> None:
    mine = uuid4()
    asked: list = []

    class _Keeper:
        def theirs(self, person):
            asked.append(person)
            return select(literal(mine))

    monkeypatch.setattr(departments, "_keepers", lambda: (_Keeper(),))
    person = uuid4()
    shown = str(announcements.seen_by(person))
    assert asked == [person]
    for part in ("withdrawn_at", "announcement_departments", "enrollments"):
        assert part in shown
    own = str(announcement_records._own(SimpleNamespace(person_id=person)))
    assert "author_person_id" in own
