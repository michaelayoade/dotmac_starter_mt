"""The bank file's rules: each payment taken once, names checked, a whole file
or none. Made-up data only."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet
from dotmac_banking import bankfile, filelines
from dotmac_banking.manifest import module
from dotmac_banking.models import TENANT_MODELS, BankFileLine, PaymentClaim
from dotmac_integration import checks
from dotmac_kernel import settings_crypto
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.datasets import DatasetQuery
from dotmac_kernel.exceptions import BadRequestError, ConflictError
from dotmac_kernel.list_export import ExportRefused
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Base, Tenant
from dotmac_kernel.record_secrets import put_secret
from dotmac_kernel.web_surfaces import STAFF
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

_NOW = datetime(2026, 12, 1, tzinfo=UTC)
_KIND = "made_up.payment"


@pytest.fixture(autouse=True)
def app_key(monkeypatch) -> None:
    monkeypatch.setenv(settings_crypto.KEY_ENV_VAR, Fernet.generate_key().decode())


@pytest.fixture
def db():
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_banking": None}},
    )
    Base.metadata.create_all(
        engine,
        tables=[Tenant.__table__, *(model.__table__ for model in TENANT_MODELS)],
    )
    with Session(engine) as session:
        yield session
    engine.dispose()


def _ctx(db) -> ListContext:
    tenant = Tenant(slug=f"t-{uuid4().hex[:8]}", name="T")
    db.add(tenant)
    db.flush()
    return ListContext(
        db=db,
        tenant_id=tenant.id,
        actor=None,
        actor_id=str(uuid4()),
        now=_NOW,
        permissions=frozenset(),
        audience=STAFF,
    )


def _standing(ctx, source_id):
    return bankfile.payment_standing(ctx.db, ctx.tenant_id, _KIND, source_id)


def test_paid_by_hand_once_until_taken_back(db) -> None:
    ctx, source_id = _ctx(db), uuid4()
    bankfile.claim_by_hand(ctx, _KIND, source_id, "cash")
    assert _standing(ctx, source_id) == "paid by hand"
    with pytest.raises(ConflictError):
        bankfile.claim_by_hand(ctx, _KIND, source_id, "again")
    with pytest.raises(BadRequestError):
        bankfile.release_by_hand(ctx, _KIND, source_id, " ")
    bankfile.release_by_hand(ctx, _KIND, source_id, "noted by mistake")
    assert _standing(ctx, source_id) is None
    bankfile.claim_by_hand(ctx, _KIND, source_id, "cash")


def _line(ctx, file_id, number: int, status: str = "waiting") -> BankFileLine:
    line = BankFileLine(
        id=uuid4(),
        tenant_id=ctx.tenant_id,
        file_id=file_id,
        line_number=number,
        source_kind=_KIND,
        source_id=uuid4(),
        payee_ref="supplier:1",
        payee_name="Example Payee",
        bank_code="000",
        amount=Decimal("10"),
        currency_code="NGN",
        reference=f"PAY-{number}",
        status=status,
    )
    put_secret(line, "account_secret_sealed", "0000000000")
    ctx.db.add(line)
    ctx.db.flush()
    return line


def test_a_payment_in_a_file_is_not_paid_by_hand(db) -> None:
    ctx = _ctx(db)
    line = _line(ctx, uuid4(), 1)
    db.add(
        PaymentClaim(
            tenant_id=ctx.tenant_id,
            source_kind=_KIND,
            source_id=line.source_id,
            way="file",
            file_line_id=line.id,
            reference="r",
            claimed_by_id=uuid4(),
            claimed_at=_NOW,
        )
    )
    db.flush()
    assert _standing(ctx, line.source_id) == "in a file"
    with pytest.raises(ConflictError):
        bankfile.claim_by_hand(ctx, _KIND, line.source_id, "cash")
    with pytest.raises(ConflictError):
        bankfile.release_by_hand(ctx, _KIND, line.source_id, "no")
    line.status = "paid"
    db.flush()
    assert _standing(ctx, line.source_id) == "paid"
    bankfile.release_by_hand(ctx, _KIND, line.source_id, "the bank sent it back")
    assert _standing(ctx, line.source_id) is None
    assert db.scalars(select(PaymentClaim)).one().released_at is not None


@pytest.mark.parametrize(
    ("status", "confirmed", "needed", "refused"),
    [
        (None, False, True, True),
        (None, False, False, False),
        (checks.FITS, False, True, False),
        (checks.DIFFERS, False, False, True),
        (checks.DIFFERS, True, True, False),
        (checks.NOT_FOUND, False, False, True),
        (checks.WAITING, False, True, True),
        (checks.NOT_CHECKED, False, True, True),
    ],
)
def test_which_names_may_be_paid(status, confirmed, needed, refused) -> None:
    check = (
        None
        if status is None
        else SimpleNamespace(status=status, confirmed_at=_NOW if confirmed else None)
    )
    assert bool(bankfile.name_refusal(check, needed=needed)) is refused


def _read(ctx, *lines):
    taking = filelines.TAKING.set(lines[0].file_id if lines else None)
    try:
        return _ask(ctx, *lines)
    finally:
        filelines.TAKING.reset(taking)


def _ask(ctx, *lines):
    query = DatasetQuery(
        None, ("account_number",), {}, None, 50, ids=tuple(str(x.id) for x in lines)
    )
    return filelines.BANK_FILE_LINES.reader.page(
        ctx.db, TenantScope(ctx.tenant_id), query
    )


def test_a_file_is_taken_whole_and_only_while_waiting(db) -> None:
    ctx, file_id = _ctx(db), uuid4()
    first, second = _line(ctx, file_id, 1), _line(ctx, file_id, 2)
    other = _line(ctx, uuid4(), 1)
    assert [r["account_number"] for r in _read(ctx, first, second).rows] == [
        "0000000000",
        "0000000000",
    ]
    for chosen in ((), (first,), (first, second, other)):
        with pytest.raises(ExportRefused):
            _read(ctx, *chosen)
    second.status = "not_paid"
    db.flush()
    with pytest.raises(ExportRefused):
        _read(ctx, first, second)
    assert len(_read(ctx, first).rows) == 1
    with pytest.raises(ExportRefused):  # only the file's own road reads numbers
        _ask(ctx, first)


def test_unknown_is_not_exported_and_is_still_taken(db) -> None:
    ctx, file_id = _ctx(db), uuid4()
    first = _line(ctx, file_id, 1)
    unsure = _line(ctx, file_id, 2, "unknown")
    db.add(
        PaymentClaim(
            tenant_id=ctx.tenant_id,
            source_kind=_KIND,
            source_id=unsure.source_id,
            way="file",
            file_line_id=unsure.id,
            reference="r",
            claimed_by_id=uuid4(),
            claimed_at=_NOW,
        )
    )
    db.flush()
    assert len(_read(ctx, first).rows) == 1
    with pytest.raises(ExportRefused):
        _read(ctx, first, unsure)
    with pytest.raises(ConflictError):
        bankfile.claim_by_hand(ctx, _KIND, unsure.source_id, "again")


def test_what_each_line_may_become() -> None:
    assert bankfile.LINE_UNKNOWN.move.from_states == ("waiting",)
    for command in (bankfile.LINE_PAID, bankfile.LINE_NOT_PAID):
        assert command.move.from_states == ("waiting", "unknown")
    assert bankfile.LEAVE_OUT_LINE.move.from_states == ("waiting",)
    assert PaymentClaim in bankfile.LEAVE_OUT_LINE.writes
    assert PaymentClaim not in bankfile.LINE_UNKNOWN.writes


def test_the_rights_of_the_bank_file() -> None:
    declared = {item.code for item in module.permissions}
    assert bankfile.MAKE_FILE.permission == "banking.bank_file.make"
    assert bankfile.LINE_PAID.permission == "banking.bank_file.confirm"
    assert bankfile.LINE_NOT_PAID.permission == "banking.bank_file.release"
    assert {
        bankfile.MAKE_FILE.permission,
        bankfile.LINE_PAID.permission,
        bankfile.LINE_NOT_PAID.permission,
    } <= declared
    assert filelines.BANK_FILE_LINES.export_permission == "banking.bank_file.make"
