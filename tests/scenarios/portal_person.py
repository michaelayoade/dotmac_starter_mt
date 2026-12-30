"""A customer in their portal, for walks: the start page as the portal works it
out, and a person given the run of two customers' accounts.

Only the address of a page is stood in; rights, switches, ownership and reading
are the portal's own.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from io import BytesIO
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

from dotmac_customers.contacts import add_contact
from dotmac_customers.models import CustomerAccount, PortalRole
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import active_contributions
from dotmac_kernel.doctype_resource import shown_resources
from dotmac_kernel.lists import ListContext
from dotmac_kernel.own_pages import OWN_PAGE_POINT
from dotmac_kernel.testing import samples
from dotmac_kernel.testing.commands import planted
from dotmac_party.directory import NewPerson, Reach
from dotmac_portal import web
from starlette.datastructures import UploadFile
from starlette.requests import Request

from app.example.main import app


@contextmanager
def asker_of(ctx: ListContext, *also: str) -> Iterator[Any]:
    """The portal's own view of the person of ``ctx``, as its pages get it.
    ``also`` names a module switched on that shows no list, such as files."""
    modules = frozenset(
        each.code.split(".")[0]
        for each in (
            *shown_resources(ctx.audience),
            *active_contributions(OWN_PAGE_POINT),
        )
    ) | frozenset(also)
    request = Request(
        {
            "type": "http",
            "method": "GET",
            "scheme": "https",
            "server": ("walk.invalid", 443),
            "path": "/",
            "root_path": "",
            "query_string": b"",
            "headers": [],
            "app": app,
            "router": app.router,
            "state": {
                "surface_context": SimpleNamespace(
                    enabled_modules=modules, facet="customer_portal"
                )
            },
        }
    )
    asker = web._Asker(request, ctx, ctx.actor, ctx.audience)

    def address(_self: Any, name: str, **params: object) -> str:
        return f"/{name}/" + "/".join(str(v) for v in params.values())

    with planted(web._Asker, "url", address):
        yield asker


def start_page(ctx: ListContext) -> dict[str, Any]:
    """What the start page is given for the person of ``ctx``."""
    with asker_of(ctx) as asker:
        return web._start(asker)


def _road(ctx: ListContext, name: str) -> Any:
    """The route of the portal of ``ctx``'s audience."""
    return next(r for r in web.router_for(ctx.audience).routes if r.name == name)


def own_page(ctx: ListContext, code: str) -> str:
    """A page of their own that is no record, as it is written."""
    with asker_of(ctx) as asker:
        made = _road(ctx, "own").endpoint(code=code, page=1, who=asker)
    return bytes(made.body).decode()


def own_save(ctx: ListContext, code: str, ticked: frozenset[str]) -> str:
    """The press of "Save" on such a page, with what stays ticked."""
    with asker_of(ctx) as asker:
        made = _road(ctx, "own_save").endpoint(code=code, ticked=ticked, who=asker)
    return bytes(made.body).decode()


def page_of(ctx: ListContext, code: str, record_id: UUID) -> str:
    """A record's own page, as it is written."""
    with asker_of(ctx) as asker:
        made = _road(ctx, "record").endpoint(code=code, record_id=record_id, who=asker)
    return bytes(made.body).decode()


def _fits(
    ctx: ListContext,
    code: str,
    action: str,
    form: dict[str, str],
    file: str | None = None,
) -> None:
    """The names of the form are those the portal's page sends for this button:
    a field as ``set_<name>``. Another name is dropped by the page unread."""
    item = samples.resource_named(code)
    steps = () if item is None else item.model.__kind__.record_actions
    step = next((s for s in steps if s.code == action), None)
    offers = () if item is None else web._said(item, ctx.audience).actions
    if item is None or step is None or action not in offers:
        return  # no such button: the page's own refusal answers
    offered, needed = samples.record_action_boxes(item.model, action)
    asked = set(web._asked_of(step))
    files = set(web._files_asked(step))

    def boxes(names: set[str]) -> set[str]:
        out = {f"set_{n}" for n in names & asked - files}
        return out | (names & {"reason"})

    sent = dict(form)
    wanted = boxes(needed)
    if file is not None:
        sent[f"set_{file}"] = "the file"
    samples.pressed(
        f"{code}.{action} in the {ctx.audience} portal",
        offered=boxes(offered) | {f"set_{n}" for n in files} | {"shown", "_seal"},
        needed=wanted | {f"set_{n}" for n in files & needed},
        given=sent,
    )


def press(
    ctx: ListContext,
    code: str,
    record_id: UUID,
    action: str,
    *,
    token: str = "",
    **form: str,
) -> Any:
    """The press of a button on a record's page. ``token``: the page's own, for
    the same page sent twice."""
    _fits(ctx, code, action, form)
    with asker_of(ctx) as asker:
        return _road(ctx, "act").endpoint(
            code=code,
            record_id=record_id,
            action=action,
            sent=({**form, "token": token or uuid4().hex}, []),
            who=asker,
        )


def send(ctx: ListContext, code: str, **form: str) -> Any:
    """The form of a new record, sent from its list page."""
    with asker_of(ctx) as asker:
        return _road(ctx, "send").endpoint(
            code=code,
            parent=None,
            sent=({**form, "token": uuid4().hex}, []),
            who=asker,
        )


def press_with_file(
    ctx: ListContext,
    code: str,
    record_id: UUID,
    action: str,
    asked: str,
    content: bytes,
    *,
    token: str = "",
    **form: str,
) -> Any:
    """The press of a button that asks for a file: the file is sent with the
    form, as a browser sends it, and stored by the portal's own road."""
    _fits(ctx, code, action, form, file=asked)
    upload = UploadFile(BytesIO(content), filename=f"{asked}.pdf")
    with asker_of(ctx) as asker:
        return _road(ctx, "act").endpoint(
            code=code,
            record_id=record_id,
            action=action,
            sent=({**form, "token": token or uuid4().hex}, [(asked, upload)]),
            who=asker,
        )


def answer_with_file(
    ctx: ListContext, code: str, record_id: UUID, text: str, content: bytes
) -> Any:
    """What they write under a record of theirs, with one file."""
    upload = UploadFile(BytesIO(content), filename="seen.pdf")
    with asker_of(ctx) as asker:
        return _road(ctx, "reply").endpoint(
            code=code,
            record_id=record_id,
            sent=({"text": text, "token": uuid4().hex}, [upload]),
            who=asker,
        )


def take_paper(
    ctx: ListContext, code: str, record_id: UUID, paper: str, **form: str
) -> Any:
    """The press of a paper's button on a record's page."""
    page = next(r for r in web.router_for("customer").routes if r.name == "paper")
    with asker_of(ctx) as asker:
        return page.endpoint(
            code=code, record_id=record_id, paper=paper, form=form, who=asker
        )


def attach(ctx: ListContext, code: str, record_id: UUID, content: bytes) -> Any:
    """A file added on a record's page, by the portal's own road."""
    with asker_of(ctx, "files") as asker:
        return _road(ctx, "attach").endpoint(
            code=code,
            record_id=record_id,
            content=content,
            who=asker,
            on="",
            rec=None,
        )


def open_file(ctx: ListContext, code: str, record_id: UUID, file_id: UUID) -> Any:
    """A file of a record opened from its page, by the portal's own road."""
    with asker_of(ctx, "files") as asker:
        return _road(ctx, "record_file").endpoint(
            code=code, record_id=record_id, file_id=file_id, who=asker
        )


def person_of_two(ctx: ListContext, accounts: tuple[UUID, UUID]) -> UUID:
    """A new person, a contact of both customers, given money and requests on
    each. Returns their party."""
    person: UUID | NewPerson = NewPerson(
        "Made-up",
        "Payer",
        reach=(Reach("email", f"two-{uuid4().hex[:8]}@example.com"),),
        confirmed_new=True,
    )
    for account_id in accounts:
        assert ctx.db.get(CustomerAccount, account_id) is not None
        contact = add_contact(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            can=ctx.can,
            actor=UUID(ctx.actor_id),
            account_id=account_id,
            person=person,
        )
        person = contact.party_id
        for need in ("money", "requests"):
            ctx.db.add(
                PortalRole(
                    id=uuid4(),
                    tenant_id=ctx.tenant_id,
                    account_id=account_id,
                    person_party_id=person,
                    role=need,
                    status="active",
                )
            )
        ctx.db.flush()
    assert isinstance(person, UUID)
    return person


def give_value(
    ctx: ListContext, code: str, record_id: UUID, field: str, value: str, again: str
) -> Any:
    """The press of "Save" on a hidden value of their own record, agreed."""
    with asker_of(ctx) as asker:
        return _road(ctx, "secret").endpoint(
            code=code,
            record_id=record_id,
            field=field,
            form={"value": value, "again": again, "agreed": "yes"},
            who=asker,
        )
