"""The audit's column declaration."""

from __future__ import annotations

import pytest
from dotmac_kernel.audit_columns import (
    AuditColumnsError,
    audited,
    declaration_of,
    is_private,
    looks_sensitive,
    undeclared_columns,
)
from sqlalchemy import JSON, Column, Enum, Integer, MetaData, String, Table, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import TypeDecorator


class _Base(DeclarativeBase):
    pass


@audited(
    record=False,
    private=("nickname",),
    harmless=("token_expires_at", "summary"),
)
class _Declared(_Base):
    __tablename__ = "declared_things"

    id: Mapped[int] = mapped_column(primary_key=True)
    nickname: Mapped[str] = mapped_column(String(40))
    token_expires_at: Mapped[str] = mapped_column(String(40))
    summary: Mapped[str] = mapped_column(Text)
    account_number: Mapped[str] = mapped_column(String(20))
    description: Mapped[str] = mapped_column(String(120))
    detail: Mapped[str] = mapped_column(String(2000))
    extra: Mapped[dict] = mapped_column(JSON)
    title: Mapped[str] = mapped_column(String(200))
    state: Mapped[str] = mapped_column(Enum("open", "shut", name="s"))
    idempotency_key: Mapped[str] = mapped_column(String(80))


def test_private_by_declaration_name_and_free_text() -> None:
    columns = _Declared.__table__.columns
    private = {column.name for column in columns if is_private(column)}
    assert private == {
        "nickname",
        "account_number",
        "description",
        "detail",
        "extra",
    }


@pytest.mark.parametrize(
    "name",
    [
        "account_number",
        "bank_account_no",
        "api_key",
        "private_key_pem",
        "password_hash",
        "reset_token",
        "client_secret",
        "nin",
        "passport_no",
        "date_of_birth",
        "tax_id",
    ],
)
def test_sensitive_names(name: str) -> None:
    assert looks_sensitive(name)


@pytest.mark.parametrize(
    "name",
    ["account_id", "idempotency_key", "secretary", "spinner", "key", "company"],
)
def test_ordinary_names(name: str) -> None:
    assert not looks_sensitive(name)


def test_only_an_undecided_sensitive_name_is_reported() -> None:
    assert undeclared_columns(_Base.metadata) == ["declared_things.account_number"]


def test_a_declaration_can_be_without_recording() -> None:
    declared = declaration_of(_Declared.__table__)  # type: ignore[arg-type]
    assert declared is not None and not declared.record


@pytest.mark.parametrize(
    "arguments",
    [
        {"private": ("missing",)},
        {"private": ("id",), "harmless": ("id",)},
        {"private": "id"},
    ],
)
def test_a_wrong_declaration_is_refused(arguments: dict) -> None:
    with pytest.raises(AuditColumnsError):
        audited(**arguments)(_Declared)


def test_recording_refuses_an_undecided_column() -> None:
    with pytest.raises(AuditColumnsError, match="account_number"):
        audited()(_Declared)


def test_a_position_is_private_whatever_is_declared() -> None:
    class _Here(_Base):
        __tablename__ = "places_here"

        id: Mapped[int] = mapped_column(primary_key=True)
        latitude: Mapped[str] = mapped_column(String(20))

    audited(record=False, harmless=("latitude",))(_Here)
    assert is_private(_Here.__table__.columns["latitude"])


def test_a_private_key_refuses_recording() -> None:
    class Local(DeclarativeBase):
        pass

    class Keyed(Local):
        __tablename__ = "keyed_by_secret"

        access_token: Mapped[str] = mapped_column(String(40), primary_key=True)

    with pytest.raises(AuditColumnsError, match="names it"):
        audited(private=("access_token",))(Keyed)
    audited(record=False, private=("access_token",))(Keyed)


def test_one_declaration_per_model_and_a_subclass_adds_to_its_parents() -> None:
    class Local(DeclarativeBase):
        pass

    class Person(Local):
        __tablename__ = "declared_twice"

        id: Mapped[int] = mapped_column(primary_key=True)
        kind: Mapped[str] = mapped_column(String(10))
        nick: Mapped[str] = mapped_column(String(40))
        shoe: Mapped[str] = mapped_column(String(40))

        __mapper_args__ = {"polymorphic_on": "kind", "polymorphic_identity": "p"}  # noqa: RUF012

    class Member(Person):
        __mapper_args__ = {"polymorphic_identity": "m"}  # noqa: RUF012

    audited(record=False, private=("nick",))(Person)
    audited(record=False, private=("nick",))(Person)  # the same words: nothing new
    with pytest.raises(AuditColumnsError, match="already declared"):
        audited(record=False)(Person)
    audited(record=False, private=("shoe",), harmless=("nick",))(Member)
    declared = declaration_of(Person.__table__)
    assert declared is not None
    assert declared.private == {"nick", "shoe"} and declared.harmless == set()


class _Scrambled(TypeDecorator):
    impl = String(40)
    cache_ok = True


class _EncryptedString(_Scrambled):
    cache_ok = True


def test_custom_and_encrypting_types_are_private() -> None:
    metadata = MetaData()
    table = Table(
        "typed",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("login", _Scrambled()),
        Column("handle", _EncryptedString()),
    )

    class Holder:
        __table__ = table

    assert is_private(table.c.login) and is_private(table.c.handle)
    audited(record=False, harmless=("login", "handle"))(Holder)
    assert not is_private(table.c.login)
    assert is_private(table.c.handle)


@pytest.mark.parametrize(
    "name",
    [
        "passcode",
        "wpa_key",
        "pppoe_pass",
        "totp_seed",
        "snmp_community",
        "bank_account",
        "nuban",
        "bank_verification_number",
        "salary",
        "net_pay",
    ],
)
def test_credential_bank_and_pay_names_need_a_decision(name: str) -> None:
    assert looks_sensitive(name)
    assert not looks_sensitive("bank_account_id")
    assert not looks_sensitive("salary_structure_id")


def test_gps_and_location_values_are_never_written() -> None:
    metadata = MetaData()
    table = Table(
        "placed",
        metadata,
        Column("gps", String(40)),
        Column("billing_location", String(40)),
        Column("location_id", Integer),
    )
    assert is_private(table.c.gps) and is_private(table.c.billing_location)
    assert not is_private(table.c.location_id)
