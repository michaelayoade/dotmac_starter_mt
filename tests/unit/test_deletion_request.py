"""A customer asks for their account to be deleted (J8): nothing is erased and
nothing is closed by the request."""

import tomllib
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest
from dotmac_customers import deletion
from dotmac_customers.contracts import AccountStatus
from dotmac_kernel.audit_record import _steps_by_action
from dotmac_kernel.lists import ActionRefused

_T, _ID = UUID(int=1), UUID(int=2)


@pytest.fixture(autouse=True)
def _as_in_a_command():
    """The steps run inside their own command, which holds the table open."""
    with _steps_by_action([deletion.DeletionRequest.__table__]):
        yield


def _ctx(row, account=None, *, may=True):
    rows = {deletion.DeletionRequest: row, deletion.CustomerAccount: account}
    db = SimpleNamespace(get=lambda model, *a, **k: rows[model], flush=lambda: None)
    return SimpleNamespace(
        db=db, tenant_id=_T, actor_id=str(_ID), can=lambda _r: may, now=None
    )


def _row(status="asked"):
    return SimpleNamespace(id=_ID, tenant_id=_T, status=status, customer_id=_ID)


def _account(status):
    return SimpleNamespace(tenant_id=_T, status=status, party_id=None)


def test_it_is_not_answered_as_closed_while_the_account_is_open() -> None:
    row, account = _row(), _account(AccountStatus.ACTIVE)
    with pytest.raises(ActionRefused):
        deletion._closed(_ctx(row, account), _ID, key=None)
    assert row.status == "asked" and account.status == AccountStatus.ACTIVE


def test_a_closed_account_answers_it() -> None:
    row = _row()
    deletion._closed(_ctx(row, _account(AccountStatus.CLOSED)), _ID, key=None)
    assert row.status == "closed"


def test_without_the_right_nobody_answers() -> None:
    with pytest.raises(ActionRefused):
        deletion._refuse(_ctx(_row(), may=False), _ID, key=None)


def test_an_answered_one_is_not_withdrawn() -> None:
    with pytest.raises(ActionRefused):
        deletion._withdraw(_ctx(_row("refused")), _ID, key=None)


def test_only_the_accounts_own_sign_in_sees_it() -> None:
    [shown] = deletion.DeletionRequest.__kind__.shown
    assert shown.needs == ""


def test_customer_care_receives_and_answers_and_the_administrator_reads() -> None:
    pack = Path(__file__).resolve().parents[2] / (
        "packages/dotmac-staff-workspace/src/dotmac_staff_workspace/packs/standard.toml"
    )
    roles = {r["slug"]: r["rights"] for r in tomllib.loads(pack.read_text())["role"]}
    both = {deletion.READ, deletion.CHANGE}
    for care in ("agent", "supervisor"):
        assert both <= set(roles[care])
    assert both & set(roles["admin"]) == {deletion.READ}
