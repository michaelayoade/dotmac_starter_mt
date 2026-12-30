"""Record type declarations. Hiding is proven on PostgreSQL, in
``tests/test_records_bin_pg.py``: SQLite has no row policies."""

from __future__ import annotations

import ast
import inspect
import uuid

import pytest
from dotmac_kernel import recycle_bin
from dotmac_kernel.contributions import (
    Contribution,
    ContributionRegistry,
    ExtensionPoint,
    install_contributions,
)
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.recycle_bin import (
    BinMarked,
    RecordTypeError,
    RecordTypeSpec,
    RestoreConflict,
    check_record_types,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Contact(BinMarked, Base):
    __tablename__ = "rbk_contacts"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column()


class Unowned(BinMarked, Base):
    __tablename__ = "rbk_unowned"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)


class Plain(Base):
    __tablename__ = "rbk_plain"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column()


class _Handler:
    def find(self): ...
    def preview(self): ...
    def export(self): ...
    def delete(self): ...
    def restore(self): ...
    def remove(self): ...
    def parts(self): ...


HANDLER = _Handler()
HALF = object()


def _spec(**changes: object) -> RecordTypeSpec:
    values: dict = {
        "code": "crm.contact",
        "label": "Contact",
        "handler": f"{__name__}:HANDLER",
        "models": (f"{__name__}:Contact",),
    }
    return RecordTypeSpec(**{**values, **changes})


def _install(spec: RecordTypeSpec) -> None:
    point = ExtensionPoint(
        "bin.record_type", RecordTypeSpec, on_install=check_record_types
    )
    install_contributions(
        ContributionRegistry(
            [
                ModuleManifest(code="bin", version="0", extension_points=(point,)),
                ModuleManifest(
                    code="crm",
                    version="0",
                    dependencies=("bin",),
                    contributions=(Contribution("bin.record_type", spec),),
                ),
            ]
        )
    )


def test_a_sound_record_type_starts() -> None:
    _install(_spec())


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"handler": f"{__name__}:HALF"}, "handler has no"),
        ({"handler": f"{__name__}:NOTHING"}, "cannot load"),
        ({"models": (f"{__name__}:Plain",)}, "no deletion marks"),
        ({"models": (f"{__name__}:Unowned",)}, "needs id and tenant_id"),
    ],
)
def test_a_record_type_that_cannot_be_kept_safely_stops_the_start(
    changes: dict, message: str
) -> None:
    with pytest.raises(RecordTypeError, match=message):
        _install(_spec(**changes))


@pytest.mark.parametrize(
    "changes",
    [
        {"code": "Contact"},
        {"label": " "},
        {"models": ()},
        {"handler": "no-colon"},
        {"default_days": -1},
        {"default_days": True},
    ],
)
def test_a_malformed_declaration_is_refused(changes: dict) -> None:
    with pytest.raises(RecordTypeError):
        _spec(**changes)


def test_a_restore_refusal_can_say_why() -> None:
    assert "its parent is in the bin" in str(
        RestoreConflict(reason="its parent is in the bin")
    )


def test_the_recycle_bin_owns_no_kernel_table() -> None:
    """Premise of its OUT_OF_SCOPE classification: it imports no kernel model."""
    imported = [
        name
        for node in ast.walk(ast.parse(inspect.getsource(recycle_bin)))
        if isinstance(node, ast.ImportFrom | ast.Import)
        for name in (
            [node.module or ""]
            if isinstance(node, ast.ImportFrom)
            else [alias.name for alias in node.names]
        )
    ]
    assert not [name for name in imported if "models" in name]
