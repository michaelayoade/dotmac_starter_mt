"""A row that names whose a record is: each declaration that would show too much
is refused at start."""

from __future__ import annotations

from collections.abc import Iterator
from enum import StrEnum

import pytest
from dotmac_kernel import doctype
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    KindError,
    NamedBy,
    Record,
    choice,
    kind,
    link,
    named_by,
    none,
    shown_to,
    text,
)
from dotmac_kernel.web_surfaces import CUSTOMER
from sqlalchemy.orm import Mapped


@pytest.fixture(autouse=True)
def _forget_probes() -> Iterator[None]:
    before = {cls for _, cls in doctype._KINDS.values()}
    yield
    for cls in [c for _, c in doctype._KINDS.values() if c not in before]:
        doctype.forget(cls)


class Asked(StrEnum):
    ASKED = "asked"
    WITHDRAWN = "withdrawn"


def _kind(code: str, **changed: object):
    said: dict = {
        "read": f"{code}.read",
        "change": f"{code}.change",
        "lifecycle": none("a probe"),
        "sees": EVERYONE_WITH_THE_RIGHT,
    }
    said.update(changed)
    return kind(code, code.title(), **said)


def _probes() -> tuple[type, type]:
    class Account(Record):
        __tablename__ = "probe_accounts"
        __kind__ = _kind(
            "probe_account",
            shown=(shown_to(CUSTOMER, fields=("name",), account="id"),),
        )
        name: Mapped[str] = text("Name", 40)

    class Request(Record):
        __tablename__ = "probe_requests"
        __kind__ = _kind("probe_request")
        name: Mapped[str] = text("Name", 40)

    class Asking(Record):
        __tablename__ = "probe_askings"
        __kind__ = _kind("probe_asking", title="note")
        note: Mapped[str] = text("Note", 40)
        request_id = link("probe_request", "Request")
        account_id = link("probe_account", "Account")
        status: Mapped[Asked] = choice("Status", Asked)

    return Request, Asking


def _checked(word: NamedBy, request: type) -> None:
    doctype._check_row({}, word, request.__table__, "probe_request", "probe")


def _word(**changed: object) -> NamedBy:
    said: dict = {
        "account": "account_id",
        "record": "request_id",
        "while_": {"status": ("asked",)},
    }
    said.update(changed)
    return named_by("kernel.probe_asking", **said)


def test_a_sound_row_is_accepted() -> None:
    request, _ = _probes()
    _checked(_word(), request)


def test_a_row_that_never_ends_is_refused() -> None:
    with pytest.raises(KindError, match="ends"):
        _word(while_=None)


@pytest.mark.parametrize(
    "changed",
    [
        {"account": "request_id"},  # a link to no account
        {"account": "note"},  # no link at all
        {"record": "account_id"},  # a link to another kind
        {"while_": {"note": ("x",)}},  # not a choice: nothing ends it
        {"while_": {"status": ("asked", "withdrawn")}},  # every value holds
        {"while_": {"status": ("gone",)}},  # no such value
    ],
)
def test_a_planted_fault_stops_the_start(changed: dict) -> None:
    request, _ = _probes()
    with pytest.raises(KindError):
        _checked(_word(**changed), request)


@pytest.mark.parametrize("given", [{"changes": ("name",)}, {"actions": ("go",)}])
def test_where_rows_name_the_record_the_audience_only_sees_it(given: dict) -> None:
    _probes()
    with pytest.raises(KindError, match="only sees"):

        class Shared(Record):
            __tablename__ = "probe_shared"
            __kind__ = _kind(
                "probe_shared",
                shown=(shown_to(CUSTOMER, fields=("name",), through=_word(), **given),),
            )
            name: Mapped[str] = text("Name", 40)
