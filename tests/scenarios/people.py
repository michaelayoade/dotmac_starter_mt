"""The people of a walk. Staff are ONE person, signed in for each step with only
the rights that step names: a second person is never compulsory. A step named
"second ..." or "agent ...", or a name asked for by `person` first, is somebody
else.

A command is asked against what the person was given here, the same as the kit
asks it (`_rights_as_given`). A context that names no rights, with a person
signed in, is asked of the database, as live (`_asked_as_live`).

Typed rights bring what a right opens, as a role's do, and every person here is
signed in on an installation with an app key.

Somebody `hired` is different: they have a real grant of Staff and of one role
of the standard pack, and nothing more, so what asks the database who may
(approvals, the line) finds them.

The first administrator has an address and the password link the server command
prints at an installation, so that a walk may sign them in by the pages.
"""

from __future__ import annotations

import argparse
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import dotmac_kernel.settings_crypto as sc
from dotmac_accounting.models import JournalLine
from dotmac_durable_timers.jobs import OUTCOME_OK, record_run
from dotmac_kernel import commands, role_pack, role_rights
from dotmac_kernel.audit_record import (
    as_signed_in,
    job_run,
    running_job,
    set_audit_actor,
    signed_in_person,
)
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.dataset_query import DatasetQuery
from dotmac_kernel.datasets import OWN, Viewer
from dotmac_kernel.doctype import kind_of
from dotmac_kernel.jobs import resolve_job_handler
from dotmac_kernel.lists import PORTAL_OPEN, SUPPLIERS_SEE, ListContext
from dotmac_kernel.models import Party, PartyRoleGrant, PortalAccess, Role, Tenant
from dotmac_kernel.permissions import STAFF_ROLE, active_permissions
from dotmac_kernel.portal_auth import PORTAL_AUDIENCES, open_rights
from dotmac_kernel.record_actions import offers
from dotmac_kernel.setting_domains import SettingDomain
from dotmac_kernel.settings_resolver import SettingSpec, upsert_by_key
from dotmac_kernel.signed_in import SignedInPerson
from dotmac_kernel.testing.commands import planted, tenant_session
from dotmac_kernel.testing.kind_conformance import World, _rights_as_given
from dotmac_procurement.models import SupplierContract, SupplierContractStatus
from dotmac_staff_workspace.packs import standard_pack
from dotmac_staff_workspace.signin import server_commands
from dotmac_work_orders.settings import CONTRACTORS_SEE
from sqlalchemy import create_engine, func, select

from tests import every_kind_votes
from tests.scenarios.browser import database_of, runtime_of
from tests.scenarios.journey import kind
from tests.test_every_kind import _JOBS
from tests.test_integration_organisation_pg import _activate, _key

#: Who the pack is applied by, and who an installation starts with.
FIRST_ADMINISTRATOR = "first administrator"

#: Step names that are a different person from the one who does everything else.
_APART = ("second ", "agent ")

#: The live question, taken before anything stands in for it.
_LIVE = commands._permitted


@contextmanager
def _asked_as_live() -> Iterator[None]:
    """A context that names rights is answered as the kit answers it. One that
    names none, with a person signed in, is asked of the database, as live: what
    a module runs for a person on its own road carries no rights (billing run
    from money flows). A job keeps the kit's answer and is never a person."""
    with _rights_as_given():
        named = commands._permitted

        def permitted(ctx: ListContext, command: Any, actor_type: str) -> bool:
            if (
                actor_type == "user"
                and not ctx.permissions
                and running_job() is None
                and signed_in_person(ctx.db) is not None
            ):
                return _LIVE(ctx, command, actor_type)
            return named(ctx, command, actor_type)

        with planted(commands, "_permitted", permitted):
            yield


class _JobRun(SimpleNamespace):
    """What a runner hands a job about one run. A handler reads ``JobOutcome``
    from the module its runner's context class is in."""

    __module__ = "dotmac_kernel.jobs"


class Cast:
    def __init__(self, world: World, database: dict[str, str]) -> None:
        self.organisation = world.organisation
        self._super = database["super"]
        self.admin = create_engine(database["super"])
        self.engine = create_engine(database["app"])
        self.runtime = runtime_of(self.engine)
        self._people = every_kind_votes.People(self.admin, self.engine)
        self._ids: dict[str, UUID] = {}
        self._roles: dict[str, str] = {}
        self._pack_applied = False
        self._portals_opened: set[str] = set()
        self._app_key: sc.AppKey | None = None
        #: The moment the staff's presses are made at; None: now.
        self.now: datetime | None = None
        #: The first administrator's address and the password link the server
        #: command printed.
        self.first_address = ""
        self.first_link = ""
        #: person -> their authenticator's key, and the time step of the last
        #: code of it that was used.
        self.seconds: dict[UUID, tuple[str, int]] = {}

    def close(self) -> None:
        self.runtime.platform_engine.dispose()
        self.admin.dispose()
        self.engine.dispose()

    def person(self, name: str) -> UUID:
        if name not in self._ids:
            self._ids[name] = self._people.new(self.organisation)
        return self._ids[name]

    def hired(self, name: str, role: str) -> UUID:
        """A person of the company with Staff and this one role of the pack."""
        if name in self._roles:
            assert self._roles[name] == role, f"{name} already has another role"
            return self._ids[name]
        self._apply_pack()
        person = self.person(name)
        with self._people.context(self.organisation, person, frozenset()) as ctx:
            role_rights.give_staff(
                ctx.db, tenant_id=ctx.tenant_id, party_id=person, road="walk"
            )
            if role != STAFF_ROLE:
                _give(ctx.db, ctx.tenant_id, person, role)
        self._roles[name] = role
        return person

    @contextmanager
    def app_key(self) -> Iterator[None]:
        """The installation's app key, which every installation has. One that
        is there already is used and left; otherwise the walk's one key, the
        same each time, so that what it sealed opens again, and cleared."""
        present = sc._app_keys
        if any(key.active for key in present):
            own = self._app_key
            if own is None or any(key.key_id == own.key_id for key in present):
                yield
                return
            # theirs stays the active one; the walk's opens what it sealed
            sc.install_app_keys([*present, replace(own, active=False)])
            try:
                yield
            finally:
                sc.install_app_keys(present)
            return
        if self._app_key is None:
            self._app_key = _key("ak-walk")
        sc.install_app_keys([self._app_key])
        try:
            _activate(self._super, self._app_key.key_id)
            yield
        finally:
            sc.clear_app_keys()

    def server_command(self, command: str, email: str) -> str:
        """The staff sign-in's own command, as whoever runs the server types it
        with ``--apply``: what it printed."""
        args = argparse.Namespace(command=command, email=email, apply=True)
        with tenant_session(self.engine, self.organisation) as db:
            tenant = db.get(Tenant, self.organisation)
            return server_commands.run(db, tenant, args)

    @contextmanager
    def acting_first(self) -> Iterator[ListContext]:
        """Signed in as the first administrator, with what that gives."""
        self._apply_pack()
        person = self._ids[FIRST_ADMINISTRATOR]
        with tenant_session(self.engine, self.organisation) as db:
            rights = role_rights.held_codes(db, self.organisation, person)
        with self.staff(FIRST_ADMINISTRATOR, rights) as ctx:
            yield ctx

    def known(self, name: str, person: UUID, role: str = STAFF_ROLE) -> None:
        """Sign in under ``name`` as a person a page of the product made and
        invited: they hold what the invitation gave, and with ``role`` that one
        role of the pack, given as `hired` gives it."""
        assert name not in self._ids, f"{name} is somebody else already"
        assert person not in self._ids.values(), "they are signed in under another name"
        self._ids[name] = person
        self._roles[name] = role
        if role != STAFF_ROLE:
            self._apply_pack()
            with self._people.context(self.organisation, person, frozenset()) as ctx:
                _give(ctx.db, ctx.tenant_id, person, role)

    @contextmanager
    def acting(self, name: str, role: str) -> Iterator[ListContext]:
        """Signed in as somebody hired, with what their roles give."""
        person = self.hired(name, role)
        with tenant_session(self.engine, self.organisation) as db:
            rights = role_rights.held_codes(db, self.organisation, person)
        with self.staff(name, rights) as ctx:
            yield ctx

    def _apply_pack(self) -> None:
        """By the company's first administrator, shown first, as a person does."""
        if self._pack_applied:
            return
        first = self.person(FIRST_ADMINISTRATOR)
        with self._people.context(self.organisation, first, frozenset()) as ctx:
            top = role_rights.super_role(ctx.db, ctx.tenant_id)
            _grant(ctx.db, ctx.tenant_id, first, top)
            self.first_address = reached_at(ctx, first)
        printed = self.server_command("password-link", self.first_address)
        self.first_link = printed.split("#", 1)[1]
        with self._people.context(self.organisation, first, frozenset()) as ctx:
            pack = standard_pack()
            shown = role_pack.preview(ctx.db, ctx.tenant_id, pack)
            role_pack.apply(
                ctx.db,
                tenant_id=ctx.tenant_id,
                actor_party_id=first,
                pack=pack,
                seal=shown.seal,
            )
        self._pack_applied = True

    @contextmanager
    def staff(self, name: str, rights: frozenset[str]) -> Iterator[ListContext]:
        apart = name in self._ids or name.startswith(_APART)
        person = self.person(name if apart else "the one person")
        catalogue = active_permissions()
        # the line of role_rights.codes_of_roles: nobody holds a right without
        # what it opens
        rights = rights | {
            code
            for code in catalogue.codes()
            if not rights.isdisjoint(catalogue.openers(code))
        }
        with (
            self.app_key(),
            database_of(self.runtime),
            _asked_as_live(),
            self._people.context(self.organisation, person, rights) as given,
        ):
            # a context can't be changed once it is made: this is another one
            ctx = replace(
                given, actor=SimpleNamespace(id=person), now=self.now or given.now
            )
            # signed in as the web's guard leaves them: what asks the person's
            # own grant finds them, and reads that grant from the database
            as_signed_in(ctx.db, ctx.db.get(Party, person))
            yield ctx

    @contextmanager
    def outside(
        self,
        audience: str,
        party_id: UUID,
        email: str | None = None,
        *,
        shut: bool = False,
    ) -> Iterator[ListContext]:
        """Somebody signed in to their own portal, with what that sign-in gives:
        a right that is switched off isn't among them.

        Every portal starts shut, so the first time an administrator opens it on
        its settings page. A walk about a shut portal says ``shut=True``."""
        assert audience in (*PORTAL_AUDIENCES, OWN), f"no portal {audience!r}"
        if not shut:
            self._open_portal(audience)
        with (
            self.app_key(),
            database_of(self.runtime),
            _asked_as_live(),
            tenant_session(self.engine, self.organisation) as db,
        ):
            person = SignedInPerson(
                id=party_id,
                tenant_id=self.organisation,
                display_name="Made-up person",
                email=email,
                audience=audience,
                permissions=open_rights(db, self.organisation, audience),
            )
            set_audit_actor(
                db,
                actor_type="user",
                actor_id=str(party_id),
                tenant_id=self.organisation,
            )
            as_signed_in(db, person)
            yield ListContext(
                db,
                self.organisation,
                person,
                str(party_id),
                datetime.now(UTC),
                person.permissions,
                audience=audience,
            )

    def _open_portal(self, audience: str) -> None:
        """Once; a walk that shuts it afterwards keeps it shut."""
        if audience not in PORTAL_OPEN or audience in self._portals_opened:
            return
        # that module takes the cast from here
        from tests.scenarios.portal_open import switches

        switches(self, PORTAL_OPEN[audience], True)
        self._portals_opened.add(audience)

    def contractor(self, name: str) -> UUID:
        """A person working alone under a running contract, with a contractor
        sign-in, and contractors' visits switched on."""
        person = self.person(name)
        today = datetime.now(UTC).date()
        with tenant_session(self.engine, self.organisation) as db:
            db.add(
                SupplierContract(
                    tenant_id=self.organisation,
                    number=f"SC-{person.hex[:8]}",
                    supplier=person,
                    title="Made-up contract",
                    starts_on=today,
                    ends_on=today + timedelta(days=30),
                    status=SupplierContractStatus.ACTIVE,
                )
            )
            db.add(
                PortalAccess(
                    tenant_id=self.organisation,
                    party_id=person,
                    audience="installer",
                    email=f"contractor-{person.hex}@example.test",
                )
            )
            upsert_by_key(
                db,
                SettingDomain("work_orders"),
                CONTRACTORS_SEE.key,
                True,
                tenant_id=self.organisation,
            )
        return person

    def switch_on(self, spec: SettingSpec[bool]) -> None:
        with tenant_session(self.engine, self.organisation) as db:
            upsert_by_key(db, spec.domain, spec.key, True, tenant_id=self.organisation)

    def suppliers_see(self) -> None:
        """Suppliers see quotes, orders and bills: switched on."""
        self.switch_on(SUPPLIERS_SEE)

    def run_job(
        self,
        module: str,
        code: str,
        jobs: tuple[Any, ...] | None = None,
        *,
        at: datetime | None = None,
        later: timedelta = timedelta(),
    ) -> object:
        """A day job as its runner starts it: itself, with what it declares. A
        link's own ``jobs`` are named: a link is listed in no application.
        ``at``: the time it starts, where not now; ``later``: that long after."""
        declared = jobs or _JOBS[module]
        job = next((j for j in declared if j.code == code), None)
        assert job is not None, (
            f"{module} has no job {code!r}; it declares "
            f"{sorted(j.code for j in declared)}"
        )
        name = f"{module}.{code}"
        now = (at or datetime.now(UTC)) + later
        sessions = SimpleNamespace(
            transaction=lambda: tenant_session(self.engine, self.organisation)
        )
        context = _JobRun(
            tenant_id=self.organisation,
            module_code=module,
            job_code=code,
            generation=1,
            timer_id=uuid.uuid4(),
            idempotency_key=f"walk:{uuid.uuid4().hex}",
            attempt=1,
            scheduled_for=now,
            started_at=now,
        )
        scope = TenantScope(self.organisation)
        handler = resolve_job_handler(job)
        with job_run(name):
            if job.mode == "own_session":
                outcome = handler(sessions, scope, context)
            else:
                # the others are handed one transaction, kept when they return
                with sessions.transaction() as db:
                    outcome = handler(db, scope, context)
        # a run that ended is written down, as the runner writes it
        with sessions.transaction() as db:
            record_run(
                db,
                tenant_id=self.organisation,
                entry=SimpleNamespace(module_code=module, spec=job),
                now=now,
                generation=context.generation,
                outcome=OUTCOME_OK,
                detail=getattr(outcome, "detail", None),
            )
        return outcome


def reached_at(ctx: ListContext, person: UUID) -> str:
    """What a hire is told to find this person by: their e-mail, made up for
    one who has none. The page of a new staff record picks nobody from a list."""
    party = ctx.db.get(Party, person)
    assert party is not None, "nobody to hire"
    if not party.email:
        party.email = f"{person.hex}@example.com"
        ctx.db.flush()
    return party.email


def _give(db: Any, tenant_id: UUID, person: UUID, role: str) -> None:
    found = db.scalar(
        select(Role).where(Role.tenant_id == tenant_id, Role.slug == role)
    )
    assert found is not None, f"the pack has no role {role}"
    _grant(db, tenant_id, person, found)


def _grant(db, tenant_id: UUID, person: UUID, role: Role) -> None:  # type: ignore[no-untyped-def]
    db.add(PartyRoleGrant(tenant_id=tenant_id, party_id=person, role_id=role.id))
    db.flush()


def seen(ctx: ListContext, code: str, record_id: object) -> dict[str, Any] | None:
    """The record as this person's page reads it; None where they don't see it.

    Staff are answered by the list's reader. That one asks the staff's right, so
    somebody outside is read the way their portal reads."""
    item, key = kind(code), str(record_id)
    if ctx.audience == "staff":
        return item.reader.records(ctx, [key]).get(key)
    viewer = Viewer(UUID(ctx.actor_id), ctx.can, ctx.audience, db=ctx.db)
    reader = item.data.reader
    # or "they don't see it" could pass only because a right is missing
    assert reader.may_read(viewer), f"{ctx.audience} may not read {code} at all"
    said = next(s for s in item.model.__kind__.shown if s.audience == ctx.audience)
    query = DatasetQuery(viewer, ("id", *said.fields), {}, None, 1, ids=(key,))
    rows = reader.page(ctx.db, TenantScope(ctx.tenant_id), query).rows
    return rows[0] if rows else None


def pressable(ctx: ListContext, code: str, record_id: object) -> set[str]:
    """What this person could press on the record now.

    A step of its lifecycle: offered with nothing against it (``offers`` lists a
    step also when it cannot be done, saying why). A list's action: the row
    draws its button for them. A button whose command alone refuses is drawn
    whatever the state, so "not twice" is shown by pressing it."""
    item, key = kind(code), str(record_id)
    steps: set[str] = set()
    found: set[str] = set()
    if kind_of(item.model.__table__).record_actions:  # type: ignore[union-attr]
        for offer in offers(ctx, item.model, UUID(key)):
            steps.add(offer.code)
            if offer.why_not is None:
                found.add(offer.code)
    if ctx.audience == "staff":
        row = item.reader.records(ctx, [key]).get(key)
        if row is not None:
            found |= {
                action.code
                for action in item.kind.declared.spec.actions
                if action.row
                and action.code not in steps
                and ctx.can(action.permission)
                and (action.when is None or action.when(ctx))
                and action.applies(row)
            }
    return found


def sees(ctx: ListContext, code: str, record_id: object) -> None:
    """The person finds the record where their own page reads that kind."""
    found = seen(ctx, code, record_id)
    assert found is not None, f"{ctx.audience} does not see the {code}"


def balance(ctx: ListContext, account_id: str) -> Decimal:
    """What stands on one ledger account, debit less credit."""
    return Decimal(
        ctx.db.scalar(
            select(
                func.coalesce(
                    func.sum(
                        JournalLine.debit_functional - JournalLine.credit_functional
                    ),
                    0,
                )
            ).where(
                JournalLine.tenant_id == ctx.tenant_id,
                JournalLine.account_id == UUID(account_id),
            )
        )
    )
