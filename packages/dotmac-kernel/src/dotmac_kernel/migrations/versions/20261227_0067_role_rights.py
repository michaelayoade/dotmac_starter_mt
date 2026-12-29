"""This role has this right.

Who holds a staff role today (any role but an outsider's own-name one) is given
the stored role Staff too. Nobody is given it for having a sign-in alone.

One new table, the company's own rows under forced row security, and one copy:
every role that exists takes the rights the composed code declares for its name,
so nobody gains or loses anything. From here on the rows count and the code only
says what a NEW role starts with. The Super administrator is given to nobody by
this step; a role already named like it stops the step, because its holders
would take every right.

The copy needs the app's composition: the migration environment puts
``catalogue_of_assembly(assembly)`` into ``config.attributes
["dotmac_permissions"]``. Without it the step refuses where roles exist.

Revision ID: 0067_role_rights
Revises: 0065_address_codes
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.permissions import (
    STAFF_ROLE,
    STAFF_ROLE_NAME,
    SUPER_ROLE,
    active_permissions,
)

from alembic import context, op

revision = "0067_role_rights"
down_revision = "0065_address_codes"
branch_labels = None
depends_on = None


def _refuse_if(condition: str, said: str) -> None:
    """In SQL, so that the offline script refuses too. Constants only."""
    op.execute(
        f"DO $$ BEGIN IF EXISTS (SELECT 1 FROM public.roles WHERE {condition}) "  # noqa: S608
        f"THEN RAISE EXCEPTION '{said}'; END IF; END $$"
    )


def _catalogue():
    config = context.config
    found = config.attributes.get("dotmac_permissions") if config else None
    return found if found is not None else active_permissions()


def _copy() -> None:
    catalogue = _catalogue()
    pairs = sorted(
        (slug, code)
        for slug in catalogue.declared_role_slugs()
        for code in catalogue.start_codes(slug)
    )
    if not pairs:
        _refuse_if(
            "true",
            "0067: roles exist and no permission catalogue is given; "
            "nothing was copied",
        )
        return
    given = sa.values(
        sa.column("slug", sa.String), sa.column("code", sa.String), name="given"
    ).data(pairs)
    roles = sa.table(
        "roles",
        sa.column("id", sa.Uuid),
        sa.column("tenant_id", sa.Uuid),
        sa.column("slug", sa.String),
        schema="public",
    )
    rights = sa.table(
        "role_rights",
        sa.column("id", sa.Uuid),
        sa.column("tenant_id", sa.Uuid),
        sa.column("role_id", sa.Uuid),
        sa.column("code", sa.String),
        schema="public",
    )
    op.execute(
        rights.insert().from_select(
            ["id", "tenant_id", "role_id", "code"],
            sa.select(
                sa.func.gen_random_uuid(), roles.c.tenant_id, roles.c.id, given.c.code
            ).join_from(roles, given, given.c.slug == roles.c.slug),
            include_defaults=False,
        )
    )


def _outsider_roles() -> list[str]:
    """Roles that are one outsider's right by its own name: not staff roles."""
    catalogue = _catalogue()
    return sorted(
        code for code in catalogue.codes() if catalogue.require(code).outsiders
    )


def _staff_holders(roles: sa.TableClause) -> sa.Select:
    """(tenant, person) of everybody who holds a staff role today. Somebody with
    a portal access is not decided here: an administrator looks at them."""
    grants = sa.table(
        "party_role_grants",
        sa.column("tenant_id", sa.Uuid),
        sa.column("party_id", sa.Uuid),
        sa.column("role_id", sa.Uuid),
        schema="public",
    )
    parties = sa.table(
        "parties",
        sa.column("id", sa.Uuid),
        sa.column("tenant_id", sa.Uuid),
        sa.column("party_type", sa.String),
        schema="public",
    )
    portals = sa.table(
        "portal_accesses",
        sa.column("tenant_id", sa.Uuid),
        sa.column("party_id", sa.Uuid),
        schema="public",
    )
    held = (
        sa.select(grants.c.tenant_id, grants.c.party_id)
        .join_from(grants, roles, roles.c.id == grants.c.role_id)
        .join(parties, parties.c.id == grants.c.party_id)
        .where(
            sa.cast(parties.c.party_type, sa.String) == "person",
            ~sa.exists().where(
                portals.c.tenant_id == grants.c.tenant_id,
                portals.c.party_id == grants.c.party_id,
            ),
        )
        .distinct()
    )
    outsiders = _outsider_roles()
    if outsiders:
        held = held.where(roles.c.slug.not_in(outsiders))
    return held


_ROLES = sa.table(
    "roles",
    sa.column("id", sa.Uuid),
    sa.column("tenant_id", sa.Uuid),
    sa.column("slug", sa.String),
    sa.column("name", sa.String),
    schema="public",
)


def _make_staff_roles() -> None:
    """Before the copy, so that the new role takes its starting rights."""
    holders = _staff_holders(_ROLES).subquery()
    tenants = (
        sa.select(holders.c.tenant_id)
        .distinct()
        .where(
            ~sa.exists().where(
                _ROLES.c.tenant_id == holders.c.tenant_id,
                _ROLES.c.slug == STAFF_ROLE,
            )
        )
    ).subquery()
    op.execute(
        _ROLES.insert().from_select(
            ["id", "tenant_id", "slug", "name"],
            sa.select(
                sa.func.gen_random_uuid(),
                tenants.c.tenant_id,
                sa.literal(STAFF_ROLE),
                sa.literal(STAFF_ROLE_NAME),
            ),
            include_defaults=False,
        )
    )


def _give_staff() -> None:
    holders = _staff_holders(_ROLES).subquery()
    staff = _ROLES.alias("staff_role")
    grants = sa.table(
        "party_role_grants",
        sa.column("id", sa.Uuid),
        sa.column("tenant_id", sa.Uuid),
        sa.column("party_id", sa.Uuid),
        sa.column("role_id", sa.Uuid),
        schema="public",
    )
    op.execute(
        grants.insert().from_select(
            ["id", "tenant_id", "party_id", "role_id"],
            sa.select(
                sa.func.gen_random_uuid(),
                holders.c.tenant_id,
                holders.c.party_id,
                staff.c.id,
            )
            .join_from(
                holders,
                staff,
                (staff.c.tenant_id == holders.c.tenant_id)
                & (staff.c.slug == STAFF_ROLE),
            )
            .where(
                ~sa.exists().where(
                    grants.c.tenant_id == holders.c.tenant_id,
                    grants.c.party_id == holders.c.party_id,
                    grants.c.role_id == staff.c.id,
                )
            ),
            include_defaults=False,
        )
    )


def upgrade() -> None:
    _refuse_if(
        f"slug = '{SUPER_ROLE}'",
        "0067: a role is already named super_administrator; rename it first",
    )
    op.create_table(
        "role_rights",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        *(
            sa.Column(
                name,
                sa.DateTime(timezone=True),
                server_default=sa.text("now()"),
                nullable=False,
            )
            for name in ("created_at", "updated_at")
        ),
        sa.Column("role_id", sa.Uuid(), nullable=False),
        sa.Column("code", sa.String(200), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_role_rights_tenant_id_id"),
        sa.UniqueConstraint("tenant_id", "role_id", "code", name="uq_role_rights_code"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "role_id"],
            ["roles.tenant_id", "roles.id"],
            ondelete="CASCADE",
            name="fk_role_rights_tenant_role",
        ),
    )
    op.create_index("ix_role_rights_tenant_code", "role_rights", ["tenant_id", "code"])
    _make_staff_roles()
    _copy()
    _give_staff()
    op.execute("ALTER TABLE public.role_rights ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE public.role_rights FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY role_rights_tenant_isolation ON public.role_rights "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute("GRANT SELECT, INSERT, DELETE ON public.role_rights TO app_user")
    # A new company's first role is made by the platform login.
    op.execute("GRANT SELECT, INSERT ON public.role_rights TO platform_api")


def downgrade() -> None:
    # The older code reads the declarations alone: rights added or taken on
    # screen would come back or vanish. Refused while the rows differ from none.
    op.execute(
        "DO $$ BEGIN IF EXISTS (SELECT 1 FROM public.party_role_grants g "  # noqa: S608
        "JOIN public.roles r ON r.id = g.role_id "
        f"WHERE r.slug = '{SUPER_ROLE}') OR EXISTS (SELECT 1 FROM "
        "public.audit_events WHERE action IN ('access.role_right_given', "
        "'access.role_right_taken')) THEN RAISE EXCEPTION "
        "'0067: rights were changed here; going back would widen or lose them'; "
        "END IF; END $$"
    )
    op.drop_table("role_rights")
