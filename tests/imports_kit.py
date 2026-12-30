"""A made-up import kind, its people, and a way to compose them in a test."""

from __future__ import annotations

import tempfile
import uuid
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from dotmac_files import LocalDiskStorageProvider
from dotmac_files.manifest import module as files_module
from dotmac_imports import (
    SEE_ALL_PERMISSION,
    FieldSet,
    FieldSpec,
    ImportCaller,
    ImportIssue,
    ImportKind,
    ImportRecord,
    KindContext,
    module,
)
from dotmac_imports.host import ImportHost
from dotmac_kernel import contributions, permissions
from dotmac_kernel.contributions import (
    Contribution,
    ContributionRegistry,
    install_contributions,
)
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.permissions import (
    PermissionCatalogue,
    PermissionSpec,
    install_permissions,
)
from dotmac_kernel.settings_resolver import _REGISTRY
from dotmac_kernel.signed_in import SignedInPerson

RIGHT = "widgets.records.import"
PRICE_RIGHT = "widgets.records.import_amount"


def fields(price_right: str | None = None) -> FieldSet:
    return FieldSet(
        (
            FieldSpec(
                "reference",
                label="Reference",
                required=True,
                aliases=frozenset({"Ref No"}),
            ),
            FieldSpec(
                "amount",
                label="Amount",
                required=True,
                aliases=frozenset({"Amount Paid"}),
                write_permission=price_right,
            ),
            FieldSpec("note", label="Note"),
        )
    )


def amount_check(context: KindContext, record: ImportRecord) -> Sequence[ImportIssue]:
    """Refuses a row with a non-numeric amount, as a domain would."""
    issues: list[ImportIssue] = []
    for number, row in zip(record.row_numbers, record.rows, strict=True):
        if not row.get("reference"):
            issues.append(
                ImportIssue("reference_required", "reference is required", row=number)
            )
        if not row.get("amount", "").isdigit():
            issues.append(
                ImportIssue(
                    "invalid_amount",
                    "amount is not a number",
                    field="amount",
                    row=number,
                )
            )
    return issues


def by_reference(record: ImportRecord) -> str | None:
    return record.first.get("reference") or None


def never_there(context: KindContext, record: ImportRecord) -> bool:
    return False


def echo(context: KindContext, record: ImportRecord) -> Mapping[str, object]:
    return {"reference": record.first["reference"]}


def make_kind(code: str = "widgets.receipts", **changes: Any) -> ImportKind:
    declared: dict[str, Any] = {
        "code": code,
        "name": "Receipts",
        "permission": RIGHT,
        "fields": fields(),
        "check": amount_check,
        "write": echo,
        "identity": by_reference,
        "exists": never_there,
        "good_rows_permitted": True,
    }
    declared.update(changes)
    return ImportKind(**declared)


#: The application's connection, for tests that drive the engine alone.
HOST = ImportHost(
    storage=LocalDiskStorageProvider(Path(tempfile.gettempdir()) / "unused-imports"),
    start=lambda db, tenant_id, run_id: None,
)


def forget_file_settings() -> None:
    """The imports file use registers its settings for the whole process; a later
    app without imports would find them on no page."""
    for added in [k for k in _REGISTRY if k[1].startswith("imports.source.")]:
        del _REGISTRY[added]


@contextmanager
def composed(*kinds: ImportKind) -> Iterator[None]:
    """Install the kinds the way an application composes them, then restore."""
    owner = ModuleManifest(
        code="widgets",
        version="0",
        core=False,
        dependencies=("imports", "files"),
        permissions=(
            PermissionSpec(RIGHT, "Import widgets", default_roles=("admin",)),
            PermissionSpec(PRICE_RIGHT, "Import amounts", default_roles=("admin",)),
        ),
        contributions=(
            *(Contribution("imports.kinds", kind) for kind in kinds),
            Contribution("imports.host", HOST),
        ),
    )
    before = (contributions._active, contributions._datasets)
    catalogue = permissions.active_permissions()
    install_contributions(ContributionRegistry((files_module, module, owner)))
    install_permissions(
        PermissionCatalogue.from_manifests((files_module, module, owner))
    )
    try:
        yield
    finally:
        contributions._active, contributions._datasets = before
        install_permissions(catalogue)
        forget_file_settings()


class People:
    """The application's records of who holds what, read afresh each time."""

    def __init__(self, tenant_id: uuid.UUID) -> None:
        self.tenant_id = tenant_id
        self.rights: dict[uuid.UUID, set[str]] = {}
        #: As whom a person asks, where not as staff.
        self.audiences: dict[uuid.UUID, str | None] = {}

    def add(self, *rights: str) -> ImportCaller:
        person = uuid.uuid4()
        self.rights[person] = set(rights)
        return self.caller(person)

    def caller(self, person_id: uuid.UUID) -> ImportCaller:
        return ImportCaller(self.tenant_id, person_id, self.resolve)

    def resolve(
        self, db: object, tenant_id: uuid.UUID, person_id: uuid.UUID
    ) -> SignedInPerson | None:
        if tenant_id != self.tenant_id or person_id not in self.rights:
            return None
        return SignedInPerson(
            id=person_id,
            tenant_id=tenant_id,
            display_name="Somebody",
            email=None,
            audience=self.audiences.get(person_id, "staff"),
            permissions=frozenset(self.rights[person_id]),
        )


__all__ = [
    "PRICE_RIGHT",
    "RIGHT",
    "SEE_ALL_PERMISSION",
    "People",
    "amount_check",
    "by_reference",
    "composed",
    "echo",
    "fields",
    "make_kind",
    "never_there",
]
