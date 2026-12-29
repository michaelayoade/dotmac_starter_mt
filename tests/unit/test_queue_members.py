"""A queue that names members is claimed from by them; one that names nobody by
everybody with the right."""

from __future__ import annotations

from uuid import uuid4

import sqlalchemy as sa
from dotmac_inbox_operations.contracts import MemberKind
from dotmac_inbox_operations.screens import members


class _Db:
    def __init__(self, rows, person_active=True, grant=None) -> None:
        self.rows = rows
        self.found = [uuid4() if person_active else None, grant]

    def execute(self, statement: sa.Select):
        return iter(self.rows)

    def scalar(self, statement: sa.Select):
        return self.found.pop(0)


def test_a_queue_that_names_nobody_is_open() -> None:
    assert members.open_to(_Db([]), uuid4(), uuid4(), uuid4())


def test_a_named_queue_is_open_to_its_members_only() -> None:
    person = uuid4()
    rows = [(MemberKind.PERSON, person)]
    assert members.open_to(_Db(rows), uuid4(), uuid4(), person)
    assert not members.open_to(_Db(rows), uuid4(), uuid4(), uuid4())


def test_a_role_lets_its_holders_in_and_nobody_else() -> None:
    rows = [(MemberKind.ROLE, uuid4())]
    assert members.open_to(_Db(rows, grant=uuid4()), uuid4(), uuid4(), uuid4())
    assert not members.open_to(_Db(rows), uuid4(), uuid4(), uuid4())


def test_a_department_without_people_lets_nobody_in() -> None:
    members.install_department_port(None)
    rows = [(MemberKind.DEPARTMENT, uuid4())]
    assert not members.open_to(_Db(rows), uuid4(), uuid4(), uuid4())
