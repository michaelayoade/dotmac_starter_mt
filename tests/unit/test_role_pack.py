"""A role pack: shown first, adds only, gives nothing that waits or is held by
nobody, and is refused when anything changed since it was shown."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from dotmac_kernel import role_pack
from dotmac_kernel.audit_actions import AuditActionRegistry, install_audit_actions
from dotmac_kernel.models import (
    Party,
    PartyRoleGrant,
    PartyType,
    Role,
    RoleRight,
    Tenant,
)
from dotmac_kernel.permissions import (
    PermissionCatalogue,
    PermissionSpec,
    install_permissions,
)
from dotmac_kernel.role_rights import RoleRightsRefusal, codes_of_roles
from dotmac_staff_workspace.manifest import module as workspace
from sqlalchemy import select
from sqlalchemy.orm import Session

PACK = """
code = "t"
version = 1
pairs = [["books.entry.make", "books.entry.approve"]]
by_level = ["books.entry.read"]

[waiting]
"books.salary.read" = "clerk"

[[role]]
slug = "clerk"
name = "Clerk"
areas = { kernel = ["see"] }
rights = ["books.entry.make"]
without = ["access_admin.roles.manage", "access_admin.grants.manage"]

[[role]]
slug = "head"
name = "Head"
rights = ["books.entry.approve"]
"""


def _catalogue() -> PermissionCatalogue:
    return PermissionCatalogue.from_manifests(
        [],
        kernel=(
            PermissionSpec("access_admin.roles.manage"),
            PermissionSpec("access_admin.grants.manage"),
            PermissionSpec("books.entry.read"),
            PermissionSpec("books.entry.make"),
            PermissionSpec("books.entry.approve"),
            PermissionSpec("books.salary.read"),
            PermissionSpec("books.secret.show", held_by_nobody=True),
        ),
    )


@pytest.fixture()
def admin(db: Session, tenant_row: Tenant) -> Party:
    install_audit_actions(AuditActionRegistry.from_manifests([workspace]))
    install_permissions(_catalogue())
    party = Party(
        tenant_id=tenant_row.id,
        party_type=PartyType.person,
        display_name="Admin",
        email="admin@example.com",
    )
    role = Role(tenant_id=tenant_row.id, slug="admin", name="Admin")
    db.add_all([party, role])
    db.flush()
    db.add(PartyRoleGrant(tenant_id=tenant_row.id, party_id=party.id, role_id=role.id))
    db.flush()
    return party


def _rights(db: Session, tenant: Tenant, slug: str) -> frozenset[str]:
    return codes_of_roles(db, tenant.id, [slug])


def test_it_shows_what_it_then_does(
    db: Session, tenant_row: Tenant, admin: Party
) -> None:
    pack = role_pack.read_pack(PACK)

    shown = role_pack.preview(db, tenant_row.id, pack)

    clerk, head = shown.roles
    assert clerk.new and head.new
    assert clerk.gains == ("books.entry.make", "books.entry.read")
    assert shown.waiting == (("books.salary.read", ("clerk",)),)
    assert shown.unplaced == (
        "access_admin.grants.manage",
        "access_admin.roles.manage",
    )
    assert db.scalar(select(Role).where(Role.slug == "clerk")) is None

    role_pack.apply(
        db,
        tenant_id=tenant_row.id,
        actor_party_id=admin.id,
        pack=pack,
        seal=shown.seal,
    )

    assert _rights(db, tenant_row, "clerk") == set(clerk.gains)
    assert _rights(db, tenant_row, "head") == {"books.entry.approve"}


def test_it_never_takes_unless_named_and_warns_of_a_pair(
    db: Session, tenant_row: Tenant, admin: Party
) -> None:
    pack = role_pack.read_pack(PACK)
    role = Role(tenant_id=tenant_row.id, slug="clerk", name="Ours")
    db.add(role)
    db.flush()
    db.add(
        RoleRight(tenant_id=tenant_row.id, role_id=role.id, code="books.entry.approve")
    )
    db.flush()

    clerk = role_pack.preview(db, tenant_row.id, pack).roles[0]

    assert clerk.loses == () and clerk.kept == ("books.entry.approve",)
    assert clerk.warnings == (("books.entry.make", "books.entry.approve"),)
    named = role_pack.preview(
        db, tenant_row.id, pack, take={"clerk": ["books.entry.approve"]}
    ).roles[0]
    assert named.loses == ("books.entry.approve",) and named.warnings == ()


def test_a_waiting_right_is_given_only_when_chosen(
    db: Session, tenant_row: Tenant, admin: Party
) -> None:
    pack = role_pack.read_pack(PACK)

    chosen = role_pack.preview(db, tenant_row.id, pack, accept=["books.salary.read"])

    assert "books.salary.read" in chosen.roles[0].gains
    assert chosen.waiting == ()


def test_a_change_since_it_was_shown_refuses(
    db: Session, tenant_row: Tenant, admin: Party
) -> None:
    pack = role_pack.read_pack(PACK)
    shown = role_pack.preview(db, tenant_row.id, pack)
    db.add(Role(tenant_id=tenant_row.id, slug="head", name="Made meanwhile"))
    db.flush()

    with pytest.raises(RoleRightsRefusal):
        role_pack.apply(
            db,
            tenant_id=tenant_row.id,
            actor_party_id=admin.id,
            pack=pack,
            seal=shown.seal,
        )
    assert db.scalar(select(Role).where(Role.slug == "clerk")) is None


def test_only_who_administers_applies(
    db: Session, tenant_row: Tenant, admin: Party
) -> None:
    pack = role_pack.read_pack(PACK)
    seal = role_pack.preview(db, tenant_row.id, pack).seal
    other = Party(
        tenant_id=tenant_row.id,
        party_type=PartyType.person,
        display_name="Other",
        email="other@example.com",
    )
    db.add(other)
    db.flush()

    with pytest.raises(RoleRightsRefusal):
        role_pack.apply(
            db,
            tenant_id=tenant_row.id,
            actor_party_id=other.id,
            pack=pack,
            seal=seal,
        )


@pytest.mark.parametrize(
    "wrong",
    [
        'rights = ["books.salary.read"]',
        'withot = ["books.entry.make"]',
    ],
)
def test_a_pack_that_does_not_fit_is_refused(admin: Party, wrong: str) -> None:
    text = PACK + f'\n[[role]]\nslug = "x"\nname = "X"\n{wrong}\n'

    with pytest.raises(role_pack.RolePackError):
        role_pack.place(role_pack.read_pack(text))


def test_a_word_the_app_has_not_is_listed_not_given(admin: Party) -> None:
    text = (
        PACK
        + """
[[role]]
slug = "x"
name = "X"
rights = ["books.entry.gone"]
areas = { nowhere = ["see"] }
"""
    )

    assert role_pack.place(role_pack.read_pack(text)).unknown == (
        "books.entry.gone",
        "nowhere",
    )


def _placed(specs: tuple[PermissionSpec, ...], role: role_pack.PackRole):
    catalogue = PermissionCatalogue.from_manifests([], kernel=specs)
    return role_pack.place(role_pack.RolePack("t", 1, (role,)), catalogue)


def test_a_pack_role_is_never_named_like_a_right(admin: Party) -> None:
    named = role_pack.PackRole("books.secret.show", "X")
    with pytest.raises(role_pack.RolePackError):
        role_pack.place(role_pack.RolePack("t", 1, (named,)))


def test_without_that_another_right_undoes_is_refused() -> None:
    specs = (
        PermissionSpec("a.x.read"),
        PermissionSpec("a.x.change", opens=("a.x.read",)),
    )
    role = role_pack.PackRole("x", "X", rights=("a.x.change",), without=("a.x.read",))
    with pytest.raises(role_pack.RolePackError):
        _placed(specs, role)


def test_the_older_way_of_nobody_and_a_sensitive_right_by_level() -> None:
    old = PermissionSpec("a.x.export", default_roles=("a.x.export",))
    by_name = _placed((old,), role_pack.PackRole("x", "X", rights=("a.x.export",)))
    assert by_name.roles["x"] == {"a.x.export"}
    secret = PermissionSpec("a.y.read", sensitive=True)
    by_level = _placed(
        (old, secret),
        role_pack.PackRole("x", "X", areas={"kernel": ("see", "out")}),
    )
    assert by_level.roles["x"] == frozenset()
    assert by_level.unplaced == ("a.y.read",)


def test_a_right_held_by_nobody_is_given_only_as_a_chosen_proposal(
    db: Session, tenant_row: Tenant, admin: Party
) -> None:
    pack = role_pack.read_pack(
        PACK.replace(
            '"books.salary.read" = "clerk"',
            '"books.secret.show" = ["clerk", "head"]',
        )
    )

    plain = role_pack.preview(db, tenant_row.id, pack)
    chosen = role_pack.preview(db, tenant_row.id, pack, accept=["books.secret.show"])

    assert all("books.secret.show" not in role.gains for role in plain.roles)
    assert all("books.secret.show" in role.gains for role in chosen.roles)


def test_a_right_that_starts_with_no_role_is_given_by_name_or_named() -> None:
    secret = PermissionSpec("a.x.pay", held_by_nobody=True)
    other = PermissionSpec("a.y.read")
    catalogue = PermissionCatalogue.from_manifests([], kernel=(secret, other))
    plain = role_pack.PackRole("x", "X", rights=("a.y.read",))
    named = role_pack.PackRole("x", "X", rights=("a.x.pay", "a.y.read"))

    said = role_pack.findings(role_pack.RolePack("t", 1, (plain,)), catalogue)
    left = role_pack.RolePack("t", 1, (plain,), nobody=("a.x.pay",))

    assert [line.split(":")[0] for line in said] == ["a.x.pay"]
    assert role_pack.findings(left, catalogue) == ()
    placed = _placed((secret, other), named)
    assert placed.roles["x"] == {"a.x.pay", "a.y.read"}


def test_the_load_check_says_what_is_unplaced_and_what_is_opened_quietly() -> None:
    specs = (
        PermissionSpec("a.x.change", opens=("a.x.show",)),
        PermissionSpec("a.x.show", sensitive=True),
        PermissionSpec("a.y.read"),
    )
    catalogue = PermissionCatalogue.from_manifests([], kernel=specs)
    role = role_pack.PackRole("x", "X", rights=("a.x.change",))

    found = role_pack.findings(role_pack.RolePack("t", 1, (role,)), catalogue)

    assert [line.split(":")[0] for line in found] == ["a.y.read", "x"]


def test_a_right_named_nowhere_goes_to_nobody_and_holds_the_pack_back(
    db: Session, tenant_row: Tenant, admin: Party
) -> None:
    pack = role_pack.read_pack(PACK.replace('by_level = ["books.entry.read"]\n', ""))

    shown = role_pack.preview(db, tenant_row.id, pack)

    assert shown.unnamed == ("books.entry.read",)
    assert all("books.entry.read" not in role.gains for role in shown.roles)
    with pytest.raises(RoleRightsRefusal, match="no decision by name"):
        role_pack.apply(
            db,
            tenant_id=tenant_row.id,
            actor_party_id=admin.id,
            pack=pack,
            seal=shown.seal,
        )


def test_an_opened_right_named_nowhere_is_listed_by_the_load_check() -> None:
    specs = (
        PermissionSpec("a.x.change", opens=("a.x.read",)),
        PermissionSpec("a.x.read"),
    )
    catalogue = PermissionCatalogue.from_manifests([], kernel=specs)
    role = role_pack.PackRole("x", "X", rights=("a.x.change",))

    found = role_pack.findings(role_pack.RolePack("t", 1, (role,)), catalogue)

    assert [line.split(":")[0] for line in found] == ["a.x.read"]


def test_a_right_named_nowhere_may_be_left_with_nobody(
    db: Session, tenant_row: Tenant, admin: Party
) -> None:
    pack = role_pack.read_pack(PACK.replace('by_level = ["books.entry.read"]\n', ""))
    leave = ["books.entry.read"]

    shown = role_pack.preview(db, tenant_row.id, pack, leave=leave)
    assert (shown.unnamed, shown.left) == ((), ("books.entry.read",))
    role_pack.apply(
        db,
        tenant_id=tenant_row.id,
        actor_party_id=admin.id,
        pack=pack,
        seal=shown.seal,
        leave=leave,
    )
    assert "books.entry.read" not in _rights(db, tenant_row, "clerk")


def test_a_right_the_pack_takes_back_is_shown_and_left_until_ticked(
    db: Session, tenant_row: Tenant, admin: Party
) -> None:
    first = role_pack.read_pack(PACK)
    seal = role_pack.preview(db, tenant_row.id, first).seal
    role_pack.apply(
        db, tenant_id=tenant_row.id, actor_party_id=admin.id, pack=first, seal=seal
    )
    newer = role_pack.read_pack(
        PACK.replace(
            'rights = ["books.entry.make"]\nwithout = [',
            'without = ["books.entry.make", ',
        )
    )

    shown = role_pack.preview(db, tenant_row.id, newer)

    clerk = next(role for role in shown.roles if role.slug == "clerk")
    assert clerk.unwanted == ("books.entry.make",)
    assert clerk.take == ()


def test_an_action_nobody_can_press_is_listed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dotmac_kernel import doctype_resource

    both = SimpleNamespace(code="let_in", permission=("a.x.change", "a.y.change"))
    spec = SimpleNamespace(code="x", actions=(both,))
    resource = SimpleNamespace(
        kind=SimpleNamespace(declared=SimpleNamespace(spec=spec))
    )
    monkeypatch.setattr(doctype_resource, "all_resources", lambda: (resource,))
    catalogue = PermissionCatalogue.from_manifests(
        [], kernel=(PermissionSpec("a.x.change"), PermissionSpec("a.y.change"))
    )
    split = (
        role_pack.PackRole("x", "X", rights=("a.x.change",)),
        role_pack.PackRole("y", "Y", rights=("a.y.change",)),
    )

    found = role_pack.findings(role_pack.RolePack("t", 1, split), catalogue)

    assert [line.split(":")[0] for line in found] == ["Nobody can press x.let_in"]


def test_a_pack_that_does_not_fit_hides_no_other_finding() -> None:
    secret = PermissionSpec("a.x.pay", held_by_nobody=True)
    other = PermissionSpec("a.y.read")
    catalogue = PermissionCatalogue.from_manifests([], kernel=(secret, other))
    role = role_pack.PackRole("x", "X", rights=("a.y.read",))
    pack = role_pack.RolePack("t", 1, (role,), waiting={"a.y.read": ("x",)})

    found = role_pack.findings(pack, catalogue)

    assert [line.split(":")[0] for line in found] == ["x", "a.x.pay"]
    with pytest.raises(role_pack.RolePackError, match="waits and is not given"):
        role_pack.place(pack, catalogue)
