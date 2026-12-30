"""The change form of a record kind, on PostgreSQL through the shared routes:
what is offered, what is saved, what is refused. Needs ``TEST_DATABASE_URL``."""

from __future__ import annotations

import dataclasses
import html
import re
import secrets
import sys
import uuid
from datetime import date
from decimal import Decimal

import pytest
from dotmac_kernel import list_of, record_kind
from dotmac_kernel.config import settings
from dotmac_kernel.lists import (
    LISTS_DOMAIN,
    ActionField,
    ActionRefused,
    FieldError,
    FieldErrors,
)
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.record_kind import action, form
from dotmac_kernel.settings_resolver import (
    SettingSpec,
    SettingValueType,
    register_specs,
)
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_kernel.web_surfaces import WebPage
from fastapi import APIRouter
from sqlalchemy import select, text, update
from sqlalchemy.schema import CreateTable

from tests import test_staff_workspace_lists_pg as staff
from tests.record_kind_examples import (
    ACCOUNTS,
    BILLING,
    PRICE,
    WRITE,
    Account,
    Payee,
    account_data,
    payee_data,
    payee_kind,
)
from tests.test_customers_isolation import migrated_customers  # noqa: F401
from tests.test_staff_workspace_lists_pg import TOKEN, env  # noqa: F401

SAVED: list[dict[str, object]] = []
RETURNED: dict[str, object] = {}
ARCHIVED: list[tuple[object, dict[str, object]]] = []
SAID: list[object] = []
#: What the questions open with, and what the command gets back for them.
OPENED = {"why": "first", "fee": None, "notify": False, "as_of": date(2026, 1, 1)}
ANSWERS = dict(OPENED)
ASKED = dict(OPENED)
TAKEN = T("probe.taken", "That name is taken")


REFUSE = None


def _change(ctx, record_id, values):
    assert isinstance(record_id, uuid.UUID)
    if REFUSE is not None:
        REFUSE()
    SAVED.append(dict(values))
    if values.get("name") == "taken":
        raise FieldErrors({"name": FieldError(TAKEN, {})}, {})
    if values.get("name") == "refused":
        raise ActionRefused(TAKEN)
    asked = tuple(OPENED)
    columns = {k: v for k, v in values.items() if k not in asked}
    SAID.append(values.get("why"))
    if columns:
        ctx.db.execute(update(Payee).where(Payee.id == record_id).values(**columns))
    return RETURNED.get("change")


DATA = payee_data()
ACCOUNT_DATA = account_data()
BY_CODE = {DATA.code: DATA, ACCOUNT_DATA.code: ACCOUNT_DATA}
CHANGE_FORM = form(
    WRITE,
    _change,
    ask=(
        ActionField("why", T("probe.why", "Why")),
        ActionField(
            "fee",
            T("probe.fee", "Fee"),
            kind="number",
            value_type="decimal",
            decimals=2,
        ),
        ActionField("notify", T("probe.notify", "Notify"), kind="checkbox"),
        ActionField(
            "as_of",
            T("probe.as_of", "As of"),
            kind="date",
            value_type="date",
            required=True,
        ),
    ),
    now=lambda ctx, record_id: dict(ASKED),
    refusals=(TAKEN,),
)
TYPE_START = SettingSpec(
    domain=LISTS_DOMAIN,
    key="probe_payee_type",
    value_type=SettingValueType("string"),
    default="STAFF",
    label="New payee type",
)
register_specs([TYPE_START])


def _create(ctx, values):
    SAVED.append(dict(values))
    if values["name"] == "taken":
        raise FieldErrors({"name": FieldError(TAKEN, {})}, {})
    row = Payee(id=uuid.uuid4(), tenant_id=ctx.tenant_id, **values)
    ctx.db.add(row)
    ctx.db.flush()
    return RETURNED.get("create", row.id)


CREATE_FORM = form(WRITE, _create, refusals=(TAKEN,), start={"payee_type": TYPE_START})


def _archive(ctx, record_id, values):
    ARCHIVED.append((record_id, dict(values)))


ARCHIVE = action(
    "archive",
    T("probe.archive", "Archive"),
    WRITE,
    _archive,
    ask=(
        ActionField(
            "until",
            T("probe.until", "Until"),
            kind="date",
            value_type="date",
            required=True,
        ),
        ActionField("tell", T("probe.tell", "Tell them"), kind="checkbox"),
    ),
)


def _move(ctx, record_id, values):
    ARCHIVED.append((record_id, dict(values)))


MOVE = action(
    "move",
    T("probe.move", "Move"),
    WRITE,
    _move,
    ask=(
        ActionField("to", T("probe.to", "To"), kind="record", record="probe.accounts"),
    ),
)
KIND = payee_kind(DATA, create=CREATE_FORM, change=CHANGE_FORM, actions=(ARCHIVE, MOVE))


@pytest.fixture
def payees(request, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(settings, "session_hash_secret", secrets.token_urlsafe(48))
    router = APIRouter()
    KIND.list_slot(router)
    surface = staff.PROBE.web_surfaces[0]
    probe = dataclasses.replace(
        staff.PROBE,
        web_surfaces=(
            dataclasses.replace(
                surface,
                routers=(*surface.routers, router),
                pages=(
                    *surface.pages,
                    WebPage(KIND.declared.spec.route, T("probe.payees", "Payees")),
                ),
            ),
        ),
        permissions=[
            *staff.PROBE.permissions,
            PermissionSpec(
                WRITE, "Change payees", default_roles=("supervisor", "admin")
            ),
            PermissionSpec(PRICE, "Change limits", default_roles=("admin",)),
            PermissionSpec(BILLING, "See ranks", default_roles=("admin",)),
            PermissionSpec(ACCOUNTS, "See accounts", default_roles=("admin",)),
        ],
        column_catalogues=(*staff.PROBE.column_catalogues, KIND.declared.catalogue),
        lists=(*staff.PROBE.lists, KIND.declared.spec),
        datasets=(DATA, ACCOUNT_DATA),
    )
    monkeypatch.setattr(staff, "PROBE", probe)
    monkeypatch.setattr(staff, "MODULES", [probe, staff.ws_manifest.module])
    for module in (list_of, record_kind):
        monkeypatch.setattr(module, "dataset_for", lambda ctx, code: BY_CODE[code])
    monkeypatch.setattr(list_of, "installed_datasets", lambda: tuple(BY_CODE.values()))
    environment = request.getfixturevalue("env")
    admin = environment.admin
    admin.execute(CreateTable(Account.__table__))
    admin.execute(text("GRANT SELECT ON probe_account TO app_user"))
    admin.execute(CreateTable(Payee.__table__))
    admin.execute(text("GRANT SELECT, INSERT, UPDATE ON probe_payee TO app_user"))
    row = Payee(
        id=uuid.uuid4(),
        tenant_id=environment.tenants["a"],
        name="Acme",
        payee_type="VENDOR",
        notes="line one\nline two",
        is_active=True,
        credit_limit=Decimal("500.00"),
        since=date(2026, 1, 2),
        rank=3,
        extra=None,
    )
    admin.add(row)
    admin.commit()
    environment.payee = str(row.id)
    environment.accounts = {}
    for name, tenant, active in (
        ("Cash", "a", True),
        ("Bank", "a", True),
        ("Closed", "a", False),
        ("Foreign", "b", True),
    ):
        account = Account(
            id=uuid.uuid4(),
            tenant_id=environment.tenants[tenant],
            name=name,
            is_active=active,
        )
        admin.add(account)
        environment.accounts[name] = str(account.id)
    admin.commit()
    SAVED.clear()
    SAID.clear()
    ASKED.clear()
    ASKED.update(OPENED)
    RETURNED.clear()
    try:
        yield environment
    finally:
        admin.rollback()
        admin.execute(text("DROP TABLE probe_payee"))
        admin.execute(text("DROP TABLE probe_account"))
        admin.commit()


def _stored(environment):
    environment.admin.rollback()
    row = environment.admin.execute(
        select(Payee).where(Payee.id == uuid.UUID(environment.payee))
    ).scalar_one()
    environment.admin.refresh(row)
    found = {c.name: getattr(row, c.name) for c in Payee.__table__.columns}
    environment.admin.rollback()
    return found


def _open(environment, who="supervisor"):
    client = environment.client(who)
    page = client.get(f"/lists/probe.payees/form/change/{environment.payee}")
    return client, page


def _posts(page) -> str:
    return html.unescape(
        re.search(r'<form[^>]*action="([^"]*/form/[^"]+)"', page.text).group(1)
    )


def _drawn(page) -> dict[str, str]:
    """What the form would send if the person changed nothing."""
    body = page.text
    sent: dict[str, str] = {}
    for tag in re.findall(r"<input [^>]*>", body):
        name = re.search(r'name="([^"]+)"', tag)
        # a box naming another form is not sent with this one
        if not name or name[1] == "csrf_token" or ' form="' in tag:
            continue
        if 'type="hidden"' in tag:
            continue
        value = re.search(r'value="([^"]*)"', tag)
        if 'type="checkbox"' in tag and " checked" not in tag:
            continue
        typed = html.unescape(value[1]) if value else ""
        sent[name[1]] = typed.replace("\r", "").replace("\n", "")
    for name, inner in re.findall(
        r'<textarea [^>]*name="([^"]+)"[^>]*>(.*?)</textarea>', body, re.S
    ):
        lines = html.unescape(inner).replace("\r\n", "\n").replace("\r", "\n")
        sent[name] = lines.removeprefix("\n")
    for name, inner in re.findall(
        r'<select [^>]*name="([^"]+)"[^>]*>(.*?)</select>', body, re.S
    ):
        chosen = re.search(r'<option value="([^"]*)" selected', inner)
        sent[name] = html.unescape(chosen[1]) if chosen else ""
    return sent


def _send(client, page, **changed):
    carried = {
        name: html.unescape(value)
        for name, value in re.findall(
            r'<input type="hidden" name="(was\.[^"]+)" value="([^"]*)"', page.text
        )
    }
    data = {**carried, **_drawn(page), "csrf_token": TOKEN.search(page.text).group(1)}
    for name, value in changed.items():
        if value is None:
            data.pop(name, None)
        else:
            data[name] = value
    return client.post(_posts(page), data=data, follow_redirects=False)


def test_the_form_holds_only_what_the_person_may_change(payees) -> None:
    _, page = _open(payees)
    assert page.status_code == 200
    assert sorted(_drawn(page)) == [
        "as_of",
        "fee",
        "is_active",
        "name",
        "notes",
        "payee_type",
        "since",
        "why",
    ]
    _, everything = _open(payees, "admin")
    assert {"credit_limit", "rank"} <= set(_drawn(everything))
    _, refused = _open(payees, "agent")
    assert refused.status_code == 404


def _lines(environment) -> int:
    environment.admin.rollback()
    found = environment.admin.execute(
        text("SELECT count(*) FROM audit_events WHERE action = 'list.action'")
    ).scalar_one()
    environment.admin.rollback()
    return int(found)


#: Stored as an import or an older screen might have left it.
_UNTIDY = (
    "UPDATE probe_payee SET name = '  Acme  ', notes = :notes, "
    "credit_limit = -5 WHERE id::text = :i"
)


@pytest.mark.parametrize("notes", ["\n  first\r\nsecond \r\n", ""])
def test_saving_unchanged_changes_nothing(payees, notes) -> None:
    payees.sql(_UNTIDY, notes=notes, i=payees.payee)
    before = _stored(payees)
    client, page = _open(payees, "admin")
    sent = _send(client, page)
    assert sent.status_code == 200 and "Nothing changed" in sent.text
    assert SAVED == [] and _stored(payees) == before
    assert _lines(payees) == 0


def test_only_what_changed_is_passed_on_and_the_rest_is_left_alone(payees) -> None:
    # a required field stored empty and a number under its least block nothing
    payees.sql(_UNTIDY, notes=" kept ", i=payees.payee)
    payees.sql("UPDATE probe_payee SET name = '' WHERE id::text = :i", i=payees.payee)
    before = _stored(payees)
    client, page = _open(payees, "admin")
    assert not re.search(r'<input [^>]*name="name"[^>]* required', page.text)
    sent = _send(client, page, since="2026-05-06")
    assert sent.status_code == 303
    assert SAVED == [{"since": date(2026, 5, 6), **ANSWERS}]
    assert _stored(payees) == {**before, "since": date(2026, 5, 6)}
    assert _lines(payees) == 1
    # the same form again is the same save, not "nothing changed"
    assert _send(client, page, since="2026-05-06").status_code == 303


def test_emptied_is_emptied_and_typed_values_arrive(payees) -> None:
    client, page = _open(payees)
    sent = _send(
        client,
        page,
        name="  Beta  ",
        notes="",
        since="",
        is_active=None,  # an unticked box sends nothing
        payee_type="STAFF",
    )
    assert sent.status_code == 303
    assert SAVED == [
        {
            "name": "Beta",
            "payee_type": "STAFF",
            "notes": None,
            "is_active": False,
            "since": None,
            **ANSWERS,
        }
    ]
    stored = _stored(payees)
    assert (stored["notes"], stored["since"], stored["is_active"]) == (
        None,
        None,
        False,
    )
    assert (stored["credit_limit"], stored["rank"]) == (Decimal("500.00"), 3)


def test_a_field_that_was_not_offered_refuses_the_whole_save(payees) -> None:
    before = _stored(payees)
    for name, value in (("credit_limit", "1"), ("rank", "1"), ("tenant_id", "x")):
        client, page = _open(payees)
        sent = _send(client, page, name="Other", **{name: value})
        assert sent.status_code not in (200, 303), name
    client, page = _open(payees)
    assert _send(client, page, notes=None).status_code not in (200, 303)
    assert SAVED == [] and _stored(payees) == before


@pytest.mark.parametrize(
    ("name", "typed", "said"),
    [
        ("name", "", "This is required"),
        ("name", "x" * 41, "40"),
        ("since", "2026-02-30", "data-field-error"),
        ("credit_limit", "ten", "data-field-error"),
        ("credit_limit", "1.234", "data-field-error"),
        ("credit_limit", "-1", "data-field-error"),
        ("rank", "99999999999", "data-field-error"),
        ("payee_type", "OTHER", "data-field-error"),
    ],
)
def test_a_wrong_value_is_told_at_the_field_and_kept(payees, name, typed, said) -> None:
    before = _stored(payees)
    client, page = _open(payees, "admin")
    sent = _send(client, page, **{name: typed, "notes": "kept typing"})
    assert sent.status_code == 400
    assert f'id="f-{name}-error"' in sent.text
    if said != "data-field-error":
        assert said in sent.text
    assert "kept typing" in sent.text
    if name != "payee_type":
        assert f'value="{typed}"' in sent.text
    assert SAVED == [] and _stored(payees) == before


def test_the_owners_words_are_shown_and_what_was_typed_is_kept(payees) -> None:
    before = _stored(payees)
    client, page = _open(payees)
    sent = _send(client, page, name="taken", notes="kept typing")
    assert sent.status_code == 400 and "That name is taken" in sent.text
    assert 'id="f-name-error"' in sent.text and "kept typing" in sent.text
    client, page = _open(payees)
    refused = _send(client, page, name="refused")
    assert "That name is taken" in refused.text
    assert _stored(payees) == before


def test_the_second_of_two_people_is_shown_the_colleagues_change(payees) -> None:
    client, page = _open(payees)
    payees.sql(
        "UPDATE probe_payee SET name = 'Colleague' WHERE id::text = :i",
        i=payees.payee,
    )
    sent = _send(client, page, notes="my words")
    assert sent.status_code == 409
    assert re.search(r'data-now="name">[^<]*Colleague', sent.text)
    assert "my words" in sent.text and SAVED == []


def test_a_change_the_person_may_not_make_is_no_change_to_them(payees) -> None:
    client, page = _open(payees)
    payees.sql(
        "UPDATE probe_payee SET credit_limit = 9 WHERE id::text = :i", i=payees.payee
    )
    assert _send(client, page, name="Other").status_code == 303


def test_a_colleague_changing_an_asked_value_is_told_too(payees) -> None:
    client, page = _open(payees)
    ASKED["why"] = "changed by a colleague"
    sent = _send(client, page, why="mine")
    assert sent.status_code == 409 and "changed by a colleague" in sent.text
    assert SAVED == []


def test_a_stored_choice_that_is_no_longer_listed_is_kept(payees) -> None:
    payees.sql(
        "UPDATE probe_payee SET payee_type = 'OLD' WHERE id::text = :i",
        i=payees.payee,
    )
    client, page = _open(payees)
    assert "payee_type" not in _drawn(page)
    assert _send(client, page, name="Renamed").status_code == 303
    assert _stored(payees)["payee_type"] == "OLD"


def test_another_organisations_record_and_a_made_up_one_answer_the_same(
    payees,
) -> None:
    client = payees.client("supervisor_b")
    answers = {
        client.get(f"/lists/probe.payees/form/change/{record}").status_code
        for record in (payees.payee, str(uuid.uuid4()), "nonsense")
    }
    assert answers == {404}


def _new(environment, who="supervisor"):
    client = environment.client(who)
    return client, client.get("/lists/probe.payees/form/create")


def _names(environment) -> list[str]:
    environment.admin.rollback()
    found = environment.admin.execute(select(Payee.name)).scalars().all()
    environment.admin.rollback()
    return sorted(found)


def test_the_new_form_offers_by_right_and_opens_with_defaults(payees) -> None:
    _, page = _new(payees)
    assert page.status_code == 200
    drawn = _drawn(page)
    # a box whose column starts yes is ticked; the type comes from the setting
    assert drawn == {
        "name": "",
        "payee_type": "STAFF",
        "notes": "",
        "is_active": "true",
        "since": "",
    }
    assert "New Payee" in page.text
    _, everything = _new(payees, "admin")
    assert {"credit_limit", "rank"} <= set(_drawn(everything))


def test_a_new_record_gets_typed_values_and_blank_is_nothing(payees) -> None:
    client, page = _new(payees)
    sent = _send(client, page, name="Bo", since="2026-03-04", is_active=None)
    assert sent.status_code == 303
    assert SAVED == [
        {
            "name": "Bo",
            "payee_type": "STAFF",
            "notes": None,
            "is_active": False,
            "since": date(2026, 3, 4),
        }
    ]
    assert _names(payees) == ["Acme", "Bo"]


def test_two_clicks_make_one_record(payees) -> None:
    client, page = _new(payees)
    assert _send(client, page, name="Bo").status_code == 303
    assert _send(client, page, name="Bo").status_code == 303
    assert len(SAVED) == 1 and _names(payees) == ["Acme", "Bo"]


def test_a_refusal_at_a_field_is_told_and_the_next_try_saves(payees) -> None:
    client, page = _new(payees)
    refused = _send(client, page, name="taken", notes="typed")
    assert refused.status_code == 400 and TAKEN.default in refused.text
    assert _drawn(refused)["notes"] == "typed"
    assert _send(client, refused, name="Bo").status_code == 303
    assert _names(payees) == ["Acme", "Bo"]


def test_a_missing_required_value_is_told_and_nothing_is_made(payees) -> None:
    client, page = _new(payees)
    refused = _send(client, page, name="")
    assert refused.status_code == 400 and "This is required" in refused.text
    assert SAVED == [] and _names(payees) == ["Acme"]


def test_a_new_record_cannot_be_given_a_field_not_offered(payees) -> None:
    client, page = _new(payees)
    refused = _send(client, page, name="Bo", credit_limit="5")
    assert refused.status_code != 303
    assert SAVED == [] and _names(payees) == ["Acme"]


def test_nobody_without_the_right_is_offered_or_runs_the_new_form(payees) -> None:
    _, page = _new(payees)
    client = payees.client("agent")
    assert client.get("/lists/probe.payees/form/create").status_code == 404
    data = {**_drawn(page), "name": "Bo"}
    data["csrf_token"] = TOKEN.search(page.text).group(1)
    sent = client.post(_posts(page), data=data, follow_redirects=False)
    assert sent.status_code in (403, 404)
    assert SAVED == [] and _names(payees) == ["Acme"]


_PRIVATE = "s3cret-margin-41"


@pytest.mark.parametrize(
    "raised",
    [
        ActionRefused(T("probe.other", _PRIVATE)),
        ActionRefused(T("probe.taken", _PRIVATE)),  # a declared id, other words
        FieldErrors({"name": T("probe.other", _PRIVATE)}),
        FieldErrors({"name": FieldError(TAKEN, {"who": _PRIVATE})}),
    ],
)
def test_words_the_form_did_not_declare_never_reach_the_page(
    payees, monkeypatch, raised
) -> None:
    def refuse(*args):
        raise raised

    monkeypatch.setattr(sys.modules[__name__], "REFUSE", refuse)
    before = _stored(payees)
    client, page = _open(payees)
    sent = _send(client, page, name="Other")
    assert sent.status_code == 500 and _PRIVATE not in sent.text
    assert "Reference" in sent.text and _drawn(sent)["name"] == "Other"
    assert _stored(payees) == before and _lines(payees) == 0


def test_the_record_is_read_once_to_open_and_once_to_save(payees, monkeypatch) -> None:
    reads: list[object] = []
    stored = record_kind._ChangeForm._stored

    def counted(self, ctx, record_id, names):
        reads.append(record_id)
        return stored(self, ctx, record_id, names)

    monkeypatch.setattr(record_kind._ChangeForm, "_stored", counted)
    client, page = _open(payees)
    assert len(reads) == 1
    reads.clear()
    assert _send(client, page, name="Other").status_code == 303
    # once before the lock (which form this is), once under it
    assert len(reads) == 2


def test_every_question_arrives_typed_touched_or_not(payees) -> None:
    client, page = _open(payees)
    assert _send(client, page, fee="12.5", notify="true").status_code == 303
    assert SAVED == [{**ANSWERS, "fee": Decimal("12.5"), "notify": True}]


def test_a_required_question_left_empty_is_refused(payees) -> None:
    client, page = _open(payees)
    sent = _send(client, page, name="Other", as_of="")
    assert sent.status_code == 400 and 'id="f-as_of-error"' in sent.text
    assert SAVED == []


def test_now_answers_every_question(payees) -> None:
    del ASKED["fee"]
    _, page = _open(payees)
    assert page.status_code >= 400


@pytest.mark.parametrize("returned", ["saved!", True, 0])
def test_a_change_returns_nothing(payees, returned) -> None:
    RETURNED["change"] = returned
    before = _stored(payees)
    client, page = _open(payees)
    assert _send(client, page, name="Other").status_code == 500
    assert _stored(payees) == before and _lines(payees) == 0


@pytest.mark.parametrize("returned", [None, True, "saved!", str(uuid.uuid4())])
def test_a_create_returns_an_id_of_the_keys_type(payees, returned) -> None:
    RETURNED["create"] = returned
    client, page = _new(payees)
    assert _send(client, page, name="Bo").status_code == 500
    assert _names(payees) == ["Acme"] and _lines(payees) == 0


def test_a_cleared_field_with_a_default_stays_empty(payees) -> None:
    client, page = _new(payees, "admin")
    assert _drawn(page)["credit_limit"] == "500"
    assert _send(client, page, name="Bo", credit_limit="").status_code == 303
    assert SAVED[0]["credit_limit"] is None


def test_another_action_gets_the_same_shape(payees) -> None:
    ARCHIVED.clear()
    client = payees.client("supervisor")
    page = client.get(f"/lists/probe.payees/form/archive/{payees.payee}")
    assert page.status_code == 200
    sent = _send(client, page, until="2026-02-03")
    assert sent.status_code == 303
    assert ARCHIVED == [
        (uuid.UUID(payees.payee), {"until": date(2026, 2, 3), "tell": False})
    ]


def test_now_answers_questions_and_never_a_field(payees) -> None:
    ASKED["name"] = "FROM NOW"
    _, page = _open(payees)
    assert page.status_code >= 400 and "FROM NOW" not in page.text


def _options(page, name: str) -> list[str]:
    inner = re.search(
        rf'<select [^>]*name="{name}"[^>]*>(.*?)</select>', page.text, re.S
    )[1]
    return [html.unescape(o) for o in re.findall(r"<option [^>]*>([^<]*)<", inner)]


def _holds(environment, account: str) -> None:
    environment.sql(
        "UPDATE probe_payee SET account_id = :a WHERE id::text = :i",
        a=environment.accounts[account],
        i=environment.payee,
    )


def test_a_link_offers_what_may_be_picked_and_what_it_holds(payees) -> None:
    _, page = _open(payees, "admin")
    assert _options(page, "account_id") == ["", "Bank", "Cash"]
    _holds(payees, "Closed")
    client, page = _open(payees, "admin")
    assert _options(page, "account_id") == ["", "Bank", "Cash", "Closed"]
    assert _drawn(page)["account_id"] == payees.accounts["Closed"]
    # untouched, it stays; the rest is saved
    assert _send(client, page, name="Other").status_code == 303
    assert "account_id" not in SAVED[0]
    assert str(_stored(payees)["account_id"]) == payees.accounts["Closed"]


def test_a_picked_link_arrives_as_the_key(payees) -> None:
    client, page = _open(payees, "admin")
    sent = _send(client, page, account_id=payees.accounts["Cash"])
    assert sent.status_code == 303
    assert SAVED[0]["account_id"] == uuid.UUID(payees.accounts["Cash"])


@pytest.mark.parametrize("picked", ["Closed", "Foreign", "made up", "nonsense"])
def test_a_link_put_in_by_hand_is_refused_at_the_field(payees, picked) -> None:
    value = payees.accounts.get(picked) or (
        str(uuid.uuid4()) if picked == "made up" else picked
    )
    before = _stored(payees)
    for opened in (_open, _new):
        client, page = opened(payees, "admin")
        sent = _send(client, page, name="Other", account_id=value)
        assert sent.status_code == 400, opened.__name__
        assert 'id="f-account_id-error"' in sent.text
    assert SAVED == [] and _stored(payees) == before
    assert _names(payees) == ["Acme"]


def test_a_link_this_person_may_not_read_is_only_said_to_be_set(payees) -> None:
    _, page = _open(payees)
    assert "Account: Set" not in page.text
    _holds(payees, "Cash")
    client, page = _open(payees)
    assert "account_id" not in _drawn(page) and "Account: Set" in page.text
    assert "Cash" not in page.text and payees.accounts["Cash"] not in page.text
    by_hand = _send(client, page, account_id=payees.accounts["Bank"])
    assert by_hand.status_code not in (200, 303) and SAVED == []
    assert _send(client, page, name="Other").status_code == 303
    assert str(_stored(payees)["account_id"]) == payees.accounts["Cash"]


def test_a_new_record_is_linked_by_who_may_see_the_link(payees) -> None:
    client, page = _new(payees, "admin")
    assert _options(page, "account_id") == ["", "Bank", "Cash"]
    sent = _send(client, page, name="Bo", account_id=payees.accounts["Bank"])
    assert sent.status_code == 303
    assert SAVED[0]["account_id"] == uuid.UUID(payees.accounts["Bank"])
    _, plain = _new(payees)
    assert "account_id" not in _drawn(plain)


def test_a_question_picks_a_record_the_same_way(payees) -> None:
    ARCHIVED.clear()
    client = payees.client("admin")
    address = f"/lists/probe.payees/form/move/{payees.payee}"
    page = client.get(address)
    assert _options(page, "to") == ["", "Bank", "Cash"]
    assert _send(client, page, to=payees.accounts["Foreign"]).status_code == 400
    assert _send(client, page, to=payees.accounts["Cash"]).status_code == 303
    assert ARCHIVED == [
        (uuid.UUID(payees.payee), {"to": uuid.UUID(payees.accounts["Cash"])})
    ]
    ARCHIVED.clear()
    client = payees.client("supervisor")
    page = client.get(address)
    assert "to" not in _drawn(page)
    assert _send(client, page).status_code == 303
    assert ARCHIVED == [(uuid.UUID(payees.payee), {"to": None})]


def test_the_search_of_a_link_answers_only_what_may_be_picked(payees) -> None:
    address = "/lists/probe.payees/choices/account_id"
    change = f"{address}?action=change&record={payees.payee}"
    admin = payees.client("admin")
    found = admin.get(f"{change}&q=a")
    assert found.status_code == 200
    assert re.findall(r">([^<]*)</option>", found.text) == ["", "Bank", "Cash"]
    # what the box holds stays chosen while the person searches
    held = admin.get(f"{change}&q=Cas&account_id={payees.accounts['Bank']}")
    assert re.findall(r">([^<]*)</option>", held.text) == ["", "Bank", "Cash"]
    assert f'value="{payees.accounts["Bank"]}" selected' in held.text
    new = admin.get(f"{address}?action=create&q=Ca")
    assert re.findall(r">([^<]*)</option>", new.text) == ["", "Cash"]
    assert admin.get(f"{change}&q=%00Ca").status_code == 200
    for who, asked in (
        ("supervisor", change),
        ("agent", f"{address}?action=create"),
        ("supervisor_b", change),
        ("admin", f"{address}?action=change&record={uuid.uuid4()}"),
        ("admin", address),
    ):
        assert payees.client(who).get(asked).status_code == 404, (who, asked)


def test_past_the_first_choices_a_link_is_searched_for(payees, monkeypatch) -> None:
    monkeypatch.setattr(list_of, "MOST_IDS", 1)
    _holds(payees, "Closed")
    client, page = _open(payees, "admin")
    assert _options(page, "account_id") == ["", "Bank", "Closed"]
    url = html.unescape(
        re.search(r'hx-get="([^"]*/choices/account_id[^"]*)"', page.text)[1]
    )
    found = client.get(f"{url}&q=Cash")
    assert re.findall(r">([^<]*)</option>", found.text) == ["", "Cash"]
    sent = _send(client, page, account_id=payees.accounts["Cash"])
    print("DBG", sent.status_code, sent.text[:3000], sorted(_drawn(page)))
    assert sent.status_code == 303


def test_typed_text_is_kept_after_an_error_nobody_expected(payees, monkeypatch) -> None:
    def breaks(*args):
        raise RuntimeError(_PRIVATE)

    monkeypatch.setattr(sys.modules[__name__], "REFUSE", breaks)
    before = _stored(payees)
    client, page = _open(payees)
    sent = _send(client, page, notes="a long typed note")
    assert sent.status_code == 500 and _PRIVATE not in sent.text
    assert "Reference" in sent.text and "a long typed note" in sent.text
    assert _stored(payees) == before and _lines(payees) == 0
    monkeypatch.setattr(sys.modules[__name__], "REFUSE", None)
    assert _send(client, sent).status_code == 303
    assert _stored(payees)["notes"] == "a long typed note"


def test_back_change_and_save_keeps_what_was_typed_and_can_save(payees) -> None:
    client, page = _open(payees)
    assert _send(client, page, name="First").status_code == 303
    again = _send(client, page, name="Second")
    assert again.status_code == 409 and _drawn(again)["name"] == "Second"
    assert _send(client, again).status_code == 303
    assert _stored(payees)["name"] == "Second"


def test_back_on_a_new_record_says_it_was_saved(payees) -> None:
    client, page = _new(payees)
    assert _send(client, page, name="Bo").status_code == 303
    again = _send(client, page, name="Cy")
    assert again.status_code == 409 and "Already saved" in again.text
    assert _drawn(again)["name"] == "Cy" and _names(payees) == ["Acme", "Bo"]
    assert _send(client, again).status_code == 303
    assert _names(payees) == ["Acme", "Bo", "Cy"]


def test_after_a_colleagues_change_only_touched_boxes_are_saved_again(
    payees,
) -> None:
    client, page = _open(payees)
    payees.sql(
        "UPDATE probe_payee SET name = 'Theirs', is_active = false "
        "WHERE id::text = :i",
        i=payees.payee,
    )
    told = _send(client, page, notes="mine")
    assert told.status_code == 409
    drawn = _drawn(told)
    assert (drawn["name"], drawn["notes"]) == ("Theirs", "mine")
    assert "is_active" not in drawn
    assert _send(client, told).status_code == 303
    assert SAVED == [{"notes": "mine", **ANSWERS}]
    stored = _stored(payees)
    assert (stored["name"], stored["is_active"]) == ("Theirs", False)


def test_an_error_on_a_box_that_is_not_drawn_stands_above_the_form(
    payees, monkeypatch
) -> None:
    def refuse(*args):
        raise FieldErrors({"rank": TAKEN})

    monkeypatch.setattr(sys.modules[__name__], "REFUSE", refuse)
    client, page = _open(payees)
    sent = _send(client, page, name="Other")
    assert sent.status_code == 400 and "rank" not in _drawn(sent)
    assert re.search(r'role="alert" data-problem>That name is taken<', sent.text)


def test_a_choice_no_longer_listed_is_shown_as_it_is(payees) -> None:
    payees.sql(
        "UPDATE probe_payee SET payee_type = 'OLD' WHERE id::text = :i",
        i=payees.payee,
    )
    _, page = _open(payees)
    assert "Type: OLD" in page.text


def test_a_nul_character_is_told_at_the_box(payees) -> None:
    client, page = _open(payees)
    sent = _send(client, page, name="a\x00b")
    assert sent.status_code == 400 and 'id="f-name-error"' in sent.text
    assert SAVED == []
