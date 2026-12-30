"""The way in for whoever runs the server, so that no update, lost phone or lost
mail leaves a company without an administrator.

    python -m dotmac_staff_workspace.signin.server_commands <organisation> \\
        enrolment-code | password-link | reset-second-step | lift-holds \\
        --email <address> [--apply]
    python -m dotmac_staff_workspace.signin.server_commands <organisation> \\
        role-rule --role <slug> --rule required|off|default [--apply]
    python -m dotmac_staff_workspace.signin.server_commands <organisation> \\
        name-super-administrator --email <address> --why <reason> [--apply]

`name-super-administrator` names the FIRST one of a company that already runs
(at installation or going live). Refused once somebody active holds it: after
that only a Super administrator gives or takes it, on the person's page.

`--assembly` names the app's composition: the history says which application this
is by its name, unless `SOURCE_APPLICATION` is set, as in the web start. With
neither, the command is refused. It also lets `reset-second-step` tell the
addresses confirmed under My devices. A composition that doesn't belong to this
database is warned about here (`first_administrator` refuses it): these commands
are the way back in.

Without `--apply` nothing is changed. The trust boundary is the server itself
(the database address in the environment), as for the operator command. A code
or link is printed once, to this terminal, and stored only as a hash. Every
change is audited as made by the server command.
"""

from __future__ import annotations

import argparse
import importlib
import sys
from collections.abc import Sequence
from typing import Any
from uuid import UUID

from dotmac_kernel import (
    access_holds,
    app_keys,
    one_time_links,
    second_factor,
    sessions,
)
from dotmac_kernel.app_factory import prepare_command
from dotmac_kernel.assembly import ProductAssemblySpec
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.identity import normalize_email
from dotmac_kernel.models import (
    AccessHold,
    Party,
    PartyRoleGrant,
    PartyType,
    SecondFactor,
    UserCredential,
)
from dotmac_kernel.modules import ModuleRegistry, ModuleRegistryError
from dotmac_kernel.removal import composition_refusal
from dotmac_kernel.role_rights import lock_access, super_administrators, super_role
from dotmac_kernel.session_runtime import resolve_database_runtime
from dotmac_kernel.source_applications import HostApplicationNotInstalledError
from sqlalchemy import func, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

_ACTOR = "server_command"
_PERSONAL = (
    "enrolment-code",
    "password-link",
    "reset-second-step",
    "lift-holds",
    "name-super-administrator",
)


class Refused(RuntimeError):
    """Nothing was changed."""


def _person(db: Session, tenant_id: UUID, email: str) -> UUID:
    found = db.scalar(
        select(Party.id).where(
            Party.tenant_id == tenant_id,
            Party.party_type == PartyType.person,
            Party.is_active.is_(True),
            func.lower(Party.email) == normalize_email(email),
        )
    )
    if found is None:
        raise Refused("no active person has that address")
    return found


def _audit(
    db: Session,
    tenant_id: UUID,
    action: str,
    entity: str,
    entity_id: str,
    details: dict[str, object] | None = None,
) -> None:
    write_audit_event(
        db,
        tenant_id=tenant_id,
        actor_type="service",
        actor_id=_ACTOR,
        action=action,
        entity_type=entity,
        entity_id=entity_id,
        details=details,
    )


def _name_super_administrator(
    db: Session, tenant_id: UUID, party_id: UUID, args: argparse.Namespace
) -> str:
    why = (args.why or "").strip()[:400]
    if not why:
        raise Refused("name-super-administrator needs --why")
    lock_access(db, tenant_id)
    if super_administrators(db, tenant_id):
        raise Refused(
            "there is a Super administrator already: only one of them names another"
        )
    signs_in = db.scalar(
        select(UserCredential.id).where(
            UserCredential.tenant_id == tenant_id, UserCredential.party_id == party_id
        )
    )
    if signs_in is None:
        raise Refused("this person has no staff sign-in")
    if not args.apply:
        return "dry run: this person would be the first Super administrator"
    role = super_role(db, tenant_id)
    held = db.scalar(
        select(PartyRoleGrant.id).where(
            PartyRoleGrant.tenant_id == tenant_id,
            PartyRoleGrant.party_id == party_id,
            PartyRoleGrant.role_id == role.id,
        )
    )
    if held is None:
        db.add(PartyRoleGrant(tenant_id=tenant_id, party_id=party_id, role_id=role.id))
        db.flush()
    write_audit_event(
        db,
        tenant_id=tenant_id,
        actor_type="service",
        actor_id=_ACTOR,
        action="access.super_administrator_named",
        entity_type="party",
        entity_id=str(party_id),
        details={"reason": why},
    )
    return "this person is now Super administrator"


def load_composition(target: str) -> ProductAssemblySpec:
    """The app's composition by its ``package.module:attr``."""
    path, _, name = target.partition(":")
    found = getattr(importlib.import_module(path), name or "assembly")
    if not isinstance(found, ProductAssemblySpec):
        raise Refused("--assembly does not name an application's composition")
    return found


def load_assembly(target: str | None) -> ProductAssemblySpec | None:
    """`load_composition`: its modules bind where a person's addresses are and
    which connections send. None when not named or it can't be loaded."""
    if not target:
        return None
    try:
        return load_composition(target)
    except Exception as error:  # the reset is the way back in: it goes on
        print(f"assembly not loaded: {type(error).__name__}", file=sys.stderr)
        return None


def prepare(assembly: ProductAssemblySpec | None) -> str:
    """`prepare_command`; a composition that doesn't hold together is refused in
    words. Its modules' own words are shown, of any other error only the kind."""
    try:
        return prepare_command(assembly)
    except HostApplicationNotInstalledError:
        raise
    except Exception as error:
        said = type(error).__name__
        if isinstance(error, ModuleRegistryError | RuntimeError):
            said = f"{said}: {error}"
        raise Refused(f"this composition does not hold together: {said}") from None


def not_together(engine: Engine, assembly: ProductAssemblySpec) -> str:
    """Why this composition and this database don't belong together, or that it
    can't be read; empty when they do. By the application's own login, as the
    start check: the platform's may not read which modules are here."""
    if engine.dialect.name != "postgresql":
        return ""
    try:
        with engine.begin() as connection:
            return composition_refusal(
                connection, ModuleRegistry(assembly.modules).startup_order()
            )
    except Exception as error:  # the database's own text is not repeated
        return f"the modules of the database cannot be read ({type(error).__name__})"


def _load_keys(db: Session) -> bool:
    """The web start's keys: an address taken off lately is kept sealed, and is
    told of the reset too. The reset is the way back in, so it goes on without
    them, whatever is wrong with them, and says why."""
    try:
        with db.begin_nested():
            if app_keys.start_check("web", db):
                return True
        said = "this application has no app key"
    except app_keys.AppKeyError as error:  # names files and ids, never a key
        said = str(error)
    except Exception as error:  # may hold what was read
        said = type(error).__name__
    print(f"addresses taken off lately are not told: {said}", file=sys.stderr)
    return False


def run(
    db: Session,
    tenant: Any,
    args: argparse.Namespace,
    *,
    addresses_known: bool = False,
    old_addresses: bool = False,
) -> str:
    """One command in the organisation's own session; returns what to print.
    ``old_addresses``: the keys that open addresses taken off lately are here."""
    tid = tenant.id
    if args.command == "role-rule":
        if not args.role or not args.rule:
            raise Refused("role-rule needs --role and --rule")
        if not args.apply:
            return "dry run: the rule would be changed"
        second_factor.set_role_rule(
            db,
            tenant_id=tid,
            role_slug=args.role,
            rule=None if args.rule == "default" else args.rule,
        )
        _audit(db, tid, "second_step.rule_changed", "role", args.role)
        return f"the second step for role {args.role}: {args.rule}"
    if not args.email:
        raise Refused(f"{args.command} needs --email")
    pid = _person(db, tid, args.email)
    if args.command == "name-super-administrator":
        return _name_super_administrator(db, tid, pid, args)
    if not args.apply:
        return f"dry run: {args.command} would apply to this person"
    if args.command == "enrolment-code":
        code = second_factor.issue_ticket(
            db,
            tenant_id=tid,
            party_id=pid,
            kind=second_factor.Ticket.ENROLMENT_CODE,
        )
        _audit(db, tid, "second_step.code_issued", "second_factor", str(pid))
        return f"enrolment code (once, short-lived): {code}"
    if args.command == "password-link":
        link = one_time_links.issue(
            db, tenant_id=tid, party_id=pid, purpose=one_time_links.PASSWORD_RESET
        )
        return f"add to the sign-in page's address: ?choose=1#{link}"
    if args.command == "reset-second-step":
        # Only a second step that was in use is told of.
        told = old_addresses and (
            db.scalar(
                select(SecondFactor.id).where(
                    SecondFactor.tenant_id == tid,
                    SecondFactor.party_id == pid,
                    SecondFactor.confirmed_at.is_not(None),
                )
            )
            is not None
        )
        second_factor.reset(db, tenant_id=tid, party_id=pid)
        sessions.end_sessions(
            db, tenant_id=tid, party_id=pid, reason="second_step_reset"
        )
        _audit(
            db,
            tid,
            "second_step.reset",
            "second_factor",
            str(pid),
            {"old_addresses_told": told},
        )
        said = (
            "the second step is reset and the person is signed out\n"
            f"old addresses told: {'yes' if told else 'no'}"
        )
        if addresses_known:
            return said
        return f"{said}\nAddresses confirmed under My devices were not told."
    lifted = 0
    for hold_id in db.scalars(
        select(AccessHold.id).where(
            AccessHold.tenant_id == tid,
            AccessHold.party_id == pid,
            AccessHold.lifted_at.is_(None),
        )
    ).all():
        lifted += access_holds.lift(
            db, tenant_id=tid, hold_id=hold_id, actor_party_id=None
        )
    return f"holds lifted: {lifted}"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="staff sign-in server commands")
    parser.add_argument("organisation")
    parser.add_argument("command", choices=(*_PERSONAL, "role-rule"))
    parser.add_argument("--email")
    parser.add_argument("--role")
    parser.add_argument("--why")
    parser.add_argument("--rule", choices=("required", "off", "default"))
    parser.add_argument("--assembly")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    assembly = load_assembly(args.assembly)  # before the session
    try:
        try:
            name = prepare(assembly)
        except Refused as refused:
            raise Refused(
                f"{refused}. Without --assembly, and with SOURCE_APPLICATION set, "
                "this command still works"
            ) from None
        runtime = resolve_database_runtime()
        if assembly is not None and (why := not_together(runtime.engine, assembly)):
            print(
                "warning: this composition and this database don't belong "
                f"together: {why}",
                file=sys.stderr,
            )
        with runtime.tenant_session_by_slug(args.organisation) as (db, tenant):
            resets = args.command == "reset-second-step" and args.apply
            message = run(
                db,
                tenant,
                args,
                addresses_known=assembly is not None,
                old_addresses=resets and _load_keys(db),
            )
    except (Refused, HostApplicationNotInstalledError) as refused:
        print(f"refused: {refused}", file=sys.stderr)
        return 2
    print(f"application: {name}")
    print(message)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
