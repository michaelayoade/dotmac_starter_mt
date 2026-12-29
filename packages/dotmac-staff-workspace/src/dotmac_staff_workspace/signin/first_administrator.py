"""The first administrator of a new installation, made once, on the server.

    python -m dotmac_staff_workspace.signin.first_administrator <organisation> \\
        --organisation-name <name> --email <address> \\
        --first-name <name> --last-name <name> \\
        --assembly <package.module:attr> [--apply]

That first account is also the Super administrator. `--assembly` names the app's
composition, so that the administrator role starts with its rights and the
history says which application made it (`SOURCE_APPLICATION` goes before its
name, as in the web start). A composition that this database was not upgraded
with is refused.

Refused as soon as any organisation has an administrator. No password is made:
it prints the one-time password link the sign-in already has, and the command
that makes the enrolment code for the second step. That code is bound to the
password, so it is made after one is chosen. A link that ran out is replaced
with `server_commands ... password-link`. Without `--apply` nothing is changed.
"""

from __future__ import annotations

import argparse
import shlex
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from uuid import UUID, uuid4

from dotmac_kernel import one_time_links
from dotmac_kernel.audit import write_platform_audit_event
from dotmac_kernel.identity import normalize_email, person_display_name
from dotmac_kernel.identity_admin import NewPersonValues, create_person
from dotmac_kernel.models import (
    PartyRoleGrant,
    Role,
    Tenant,
)
from dotmac_kernel.permissions import SUPER_ROLE
from dotmac_kernel.role_rights import give_staff, super_role
from dotmac_kernel.session_runtime import resolve_database_runtime
from dotmac_kernel.source_applications import HostApplicationNotInstalledError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_staff_workspace.signin.server_commands import (
    Refused,
    load_composition,
    not_together,
    prepare,
)

ACTION = "staff_workspace.first_administrator.created"
_ADMIN = "admin"


def _enter(db: Session, tenant_id: UUID) -> None:
    """Row security: what follows in this transaction is the organisation's."""
    if db.get_bind().dialect.name == "postgresql":
        db.execute(select(func.set_config("app.current_tenant", str(tenant_id), True)))


def _has_administrator(db: Session) -> bool:
    for tenant_id in db.scalars(select(Tenant.id)).all():
        _enter(db, tenant_id)
        if db.scalar(
            select(PartyRoleGrant.id)
            .join(Role, Role.id == PartyRoleGrant.role_id)
            .where(Role.tenant_id == tenant_id, Role.slug.in_((_ADMIN, SUPER_ROLE)))
            .limit(1)
        ):
            return True
    return False


def make(db: Session, args: argparse.Namespace) -> str:
    """In the caller's platform transaction; returns what to print."""
    if db.get_bind().dialect.name == "postgresql":
        # Two at once: the second waits, then sees the first one's.
        db.execute(select(func.pg_advisory_xact_lock(func.hashtext(ACTION))))
    if _has_administrator(db):
        raise Refused("there is an administrator already")
    email = normalize_email(args.email.strip())
    if "@" not in email:
        raise Refused("that is not an email address")
    tenant = db.scalar(select(Tenant).where(Tenant.slug == args.organisation))
    if tenant is None and db.scalar(select(func.count()).select_from(Tenant)):
        raise Refused("this installation already has another organisation")
    if not args.apply:
        return "dry run: the organisation and its administrator would be made"
    if tenant is None:
        tenant = Tenant(slug=args.organisation, name=args.organisation_name)
        db.add(tenant)
        db.flush()
    _enter(db, tenant.id)
    now = datetime.now(UTC)
    person = create_person(
        db,
        values=NewPersonValues(
            id=uuid4(),
            tenant_id=tenant.id,
            email=email,
            display_name=person_display_name(args.first_name, args.last_name),
            first_name=args.first_name,
            last_name=args.last_name,
            is_active=True,
            custom_fields={},
            created_at=now,
            updated_at=now,
        ),
    )
    role = db.scalar(
        select(Role).where(Role.tenant_id == tenant.id, Role.slug == _ADMIN)
    )
    if role is None:
        role = Role(tenant_id=tenant.id, slug=_ADMIN, name="Admin")
        db.add(role)
        db.flush()
    for held in (role, super_role(db, tenant.id)):
        db.add(PartyRoleGrant(tenant_id=tenant.id, party_id=person.id, role_id=held.id))
    db.flush()
    give_staff(db, tenant_id=tenant.id, party_id=person.id, road="first_account")
    link = one_time_links.issue(
        db,
        tenant_id=tenant.id,
        party_id=person.id,
        purpose=one_time_links.PASSWORD_RESET,
    )
    write_platform_audit_event(
        db,
        actor_admin_id=None,
        action=ACTION,
        entity_type="party",
        entity_id=str(person.id),
        details={
            "organisation": tenant.slug,
            "by": "server_command",
            "super_administrator": True,
        },
    )
    # A code is bound to the password, so it is made once there is one.
    then = shlex.join(
        [
            "python",
            "-m",
            "dotmac_staff_workspace.signin.server_commands",
            tenant.slug,
            "enrolment-code",
            "--email",
            email,
            "--apply",
            "--assembly",
            args.assembly,
        ]
    )
    # Behind the `#`: it is never part of an address a server or proxy logs.
    return (
        f"add to the sign-in page's address: ?choose=1#{link}\n"
        "once the password is chosen, this makes the code for the second step, "
        "run in the same place as this command:\n"
        f"{then}"
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="first administrator")
    parser.add_argument("organisation")
    parser.add_argument("--organisation-name", required=True)
    parser.add_argument("--email", required=True)
    parser.add_argument("--first-name", required=True)
    parser.add_argument("--last-name", required=True)
    parser.add_argument("--assembly", required=True, help="package.module:attr")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    from dotmac_staff_workspace.manifest import module

    try:
        try:
            assembly = load_composition(args.assembly)
        except (Refused, ImportError, AttributeError):
            raise
        except Exception as error:
            raise Refused(
                f"the composition can't be loaded: {type(error).__name__}"
            ) from None
        if module.code not in {getattr(m, "code", None) for m in assembly.modules}:
            raise Refused("this application has no staff sign-in")
        name = prepare(assembly)
        runtime = resolve_database_runtime()
        if why := not_together(runtime.engine, assembly):
            raise Refused(
                f"this composition and this database don't belong together: {why}"
            )
        with runtime.platform_session() as db:
            message = make(db, args)
    except (
        Refused,
        HostApplicationNotInstalledError,
        ImportError,
        AttributeError,
    ) as refused:
        print(f"refused: {refused}", file=sys.stderr)
        return 2
    print(f"application: {name}")
    print(message)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
