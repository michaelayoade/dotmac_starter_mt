"""Staff see their own records without a right, only for the named kinds."""

import inspect
import uuid
from types import SimpleNamespace
from typing import Any

import pytest
import sqlalchemy as sa
from dotmac_kernel import doctype, doctype_resource
from dotmac_kernel.dataset_query import own_ids, owner_kind
from dotmac_kernel.datasets import OWN
from dotmac_kernel.exceptions import ForbiddenError
from dotmac_kernel.signed_in import SignedInPerson
from dotmac_kernel.web_surfaces import STAFF
from dotmac_portal import web


def test_shown_to_staff_is_their_own_audience() -> None:
    assert doctype.shown_to(STAFF, fields=("what",), account="who").audience == OWN


def test_a_kind_not_named_is_refused() -> None:
    """Planted: a module showing everybody's contracts to their subjects."""
    said = doctype.shown_to(STAFF, fields=("what",), account="who")
    with pytest.raises(doctype.KindError):
        doctype._check_own("employment_contract", "people.contract.read", (said,))


@pytest.mark.parametrize("named", sorted(doctype.OWN_KINDS))
def test_each_named_kind_is_accepted_by_its_own_column(named: str) -> None:
    """Planted: another column, as "asked_party_id" would show a manager what
    others asked."""
    module, code = named.split(".")
    read = f"{module}.{code}.read"
    account = doctype.OWN_KINDS[named]
    said = doctype.shown_to(STAFF, fields=("what",), account=account)
    doctype._check_own(code, read, (said,))
    wrong = doctype.shown_to(STAFF, fields=("what",), account="asked_party_id")
    with pytest.raises(doctype.KindError):
        doctype._check_own(code, read, (wrong,))


def test_a_cash_advance_is_only_submitted_by_its_person() -> None:
    said = doctype.shown_to(
        STAFF, fields=("what",), account="person_party_id", actions=("cancel",)
    )
    with pytest.raises(doctype.KindError):
        doctype._check_own("cash_advance", "expenses.advances.read", (said,))


def test_own_pages_are_refused_while_viewing_as_another() -> None:
    """Planted: a colleague's pay, seen "on their behalf"."""
    person = SignedInPerson(
        id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        display_name="A Person",
        email=None,
        audience=STAFF,
        permissions=frozenset(),
        read_only=True,
        on_behalf_of=uuid.uuid4(),
    )
    with pytest.raises(ForbiddenError):
        web._own_asker(None, person, None, SimpleNamespace(id=person.tenant_id))


def _kind(named: str) -> Any:
    module, code = named.split(".")
    return SimpleNamespace(code=code, read=f"{module}.{code}.read", shown=())


def test_a_named_list_gives_names_to_its_audience_only() -> None:
    """Planted: a list nobody named, and an outside audience."""
    assert doctype.named_to(_kind("people.leave_type")) == {OWN}
    assert doctype.named_to(_kind("people.employee")) == frozenset()
    assert set(doctype.NAME_LISTS) == {
        "expenses.expense_category",
        "people.leave_type",
    }
    assert all(given == {OWN} for given in doctype.NAME_LISTS.values())


def _column(name: str, *, party: bool) -> Any:
    metadata = sa.MetaData()
    sa.Table("parties", metadata, sa.Column("id", sa.Uuid, primary_key=True))
    keys = [sa.ForeignKey("parties.id")] if party else []
    column = sa.Column(name, sa.Uuid, *keys)
    sa.Table("claims", metadata, column)
    return column


def test_a_new_record_needs_a_column_the_sign_in_can_fill() -> None:
    """Planted: a bare id that is no party's, which failed at "new"."""
    said = SimpleNamespace(audience=OWN, creates=("what",), account="who")
    kind = _kind("expenses.cash_advance")
    doctype_resource._check_owner(kind, said, _column("who", party=True))
    with pytest.raises(ValueError, match="can't say whose"):
        doctype_resource._check_owner(kind, said, _column("who", party=False))


def test_a_column_that_holds_the_person_as_text_is_compared_as_text() -> None:
    person = uuid.uuid4()
    assert own_ids(sa.Column("employee_ref", sa.String(240)), person) == [str(person)]


def test_an_own_link_is_only_to_names_the_person_may_see() -> None:
    """Planted: leave that could not be asked for, and a link to a full list."""
    said = SimpleNamespace(link="ticket", label="Ticket")
    given = SimpleNamespace(audience=OWN, creates=("ticket_id",), changes=())
    kind = SimpleNamespace(code="made", shown=(given,))
    with pytest.raises(ValueError, match="may not see"):
        doctype_resource._own_link(kind, "ticket_id", said)


def test_a_record_of_another_module_is_named_only_from_ones_own(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Planted: a claim that names a colleague's project."""
    mine, theirs = uuid.uuid4(), uuid.uuid4()

    def names(db: Any, tenant_id: Any, person_id: Any, ids: Any = ()) -> list[Any]:
        return [(str(mine), "Mine")]

    monkeypatch.setattr(doctype_resource, "own_choice", lambda of: names)
    ctx = SimpleNamespace(
        db=None, tenant_id=None, audience=OWN, actor_id=str(uuid.uuid4())
    )
    said = SimpleNamespace(of="made.project", kept="project_name", label="Project")
    given = SimpleNamespace(audience=OWN, creates=("project_id",), changes=())
    kind = SimpleNamespace(code="line", shown=(given,))
    asked, _ = doctype_resource._own_reference(kind, "project_id", said)
    assert doctype_resource._check_field(ctx, asked, str(theirs), None)[1]
    assert doctype_resource._check_field(ctx, asked, str(mine), None)[1] is None


def test_only_staff_on_their_own_record_add_files() -> None:
    assert doctype.shown_to(STAFF, fields=("what",), account="who", attaches=True)
    with pytest.raises(doctype.KindError):
        doctype.shown_to("customer", fields=("what",), account="who", attaches=True)


def test_only_staff_do_what_starts_from_no_record() -> None:
    assert doctype.shown_to(STAFF, fields=("what",), account="who", does=("check_in",))
    with pytest.raises(doctype.KindError):
        doctype.shown_to("customer", fields=("what",), account="who", does=("in",))


def test_private_words_are_in_no_staff_data() -> None:
    """Planted: a leave reason an exporter or a list would hand to HR readers."""
    with pytest.raises(doctype.KindError):
        doctype.shown_to(STAFF, fields=("reason",), account="who", private=("reason",))
    with pytest.raises(doctype.KindError):
        doctype.shown_to("customer", fields=("x",), account="who", private=("reason",))


@pytest.mark.parametrize("given", [("91", "0", "1"), ("nan", "0", "1"), ("1", "", "")])
def test_what_is_no_place_is_refused(given: tuple[str, str, str]) -> None:
    with pytest.raises(doctype_resource.ActionRefused):
        doctype_resource._place(given)
    assert doctype_resource._place(("", "", "")) is None


def test_a_link_to_another_modules_kind_says_whose_a_record_is() -> None:
    said: Any = SimpleNamespace(link="", outside=SimpleNamespace(kind="customer"))
    assert owner_kind(said) == "customer"
    assert owner_kind(SimpleNamespace(link="vendor", outside=None)) == "vendor"
    assert owner_kind(None) == ""
    assert owner_kind(SimpleNamespace(link=None, outside=None)) == ""


def test_a_file_action_is_taken_on_ones_own_record_page() -> None:
    source = inspect.getsource(web)
    assert "with taking() as files:" in source
    assert "item.own_record(asker.ctx, record_id)" in source


def test_an_outsider_picks_only_from_records_shown_to_them() -> None:
    source = inspect.getsource(doctype_resource._own_link)
    assert "_Picked(_linked_data(code, held)" in source
    assert "outsiders and givers <=" in source


def test_a_second_accounts_record_is_not_put_on_the_first() -> None:
    assert "_same_account(ctx, item, account, values)" in inspect.getsource(
        doctype_resource.typed_own
    )


def test_a_line_takes_files_while_its_record_takes_lines() -> None:
    source = inspect.getsource(doctype_resource.own_files_open)
    assert "_open_parent(ctx, item, getattr(row, kind.parent), lock=lock)" in source
    assert "_release_own_files(ctx, line, line_id)" in inspect.getsource(
        doctype_resource.remove_own
    )
