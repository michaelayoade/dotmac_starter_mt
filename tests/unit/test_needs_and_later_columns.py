"""What run R0 found on 29 December: a step names a table its module has, makes a
rule once, and waits for the step that makes what it points at; a need holds
while its owner adds a column.
"""

from __future__ import annotations

import importlib
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest import mock

import dotmac_billing
import dotmac_brand_profiles
import dotmac_expenses.models
import dotmac_fiber_plant.models
import dotmac_network_control.models
import dotmac_ticketing
import pytest
import sqlalchemy as sa
from dotmac_customers.prerequisites import CUSTOMER_CATALOG_V1, verify_customer_catalog
from dotmac_kernel.migrations import verify
from dotmac_kernel.migrations.verify import PrerequisiteNotSatisfiedError
from dotmac_kernel.models import Base
from dotmac_kernel.planes import (
    ModulePlane,
    ModulePlaneSelection,
    install_module_plane_selections,
    installed_module_plane_selections,
)
from dotmac_kernel.prerequisites import (
    OUTBOX_RELAY_V1,
    install_prerequisite_bindings,
    installed_bindings,
)

from alembic.script import ScriptDirectory
from app.migration_bindings import ASSEMBLY_PREREQUISITE_BINDINGS

#: No step of these makes a table with another name than its models have, and
#: none renames one.
LINEAGES = (dotmac_expenses, dotmac_fiber_plant, dotmac_network_control)


def _steps(package: Any) -> Iterator[Any]:
    folder = Path(package.__file__).parent / "migrations/versions"
    for file in sorted(folder.glob("*_0*.py")):
        yield importlib.import_module(
            f"{package.__name__}.migrations.versions.{file.stem}"
        )


def _calls(package: Any, name: str) -> Iterator[tuple[str, Any]]:
    """Each call of ``op.<name>`` the upgrades of a module make."""
    for step in _steps(package):
        with (
            mock.patch.object(step, "op") as op,
            # what a step borrows of another module has the real one
            mock.patch.multiple(
                "alembic.op", create=True, execute=mock.DEFAULT, get_bind=mock.DEFAULT
            ),
            mock.patch.object(step, "require_prerequisites", create=True),
        ):
            step.upgrade()
        for call in getattr(op, name).call_args_list:
            yield step.revision, call


@pytest.mark.parametrize("package", LINEAGES, ids=lambda p: p.__name__)
def test_a_column_is_added_to_a_table_of_the_module(package: Any) -> None:
    """D-2578, D-2579: a table named as nobody makes it."""
    ours = set(Base.metadata.tables)
    made = {call.args[0] for _, call in _calls(package, "create_table")}
    strange = {
        (step, call.args[0])
        for step, call in _calls(package, "add_column")
        if call.args[0] not in made
        and f"{call.kwargs['schema']}.{call.args[0]}" not in ours
    }
    assert not strange


@pytest.mark.parametrize("package", LINEAGES, ids=lambda p: p.__name__)
def test_a_key_is_made_once(package: Any) -> None:
    """D-2577: the key a step had made was made again by the next one."""
    names = [
        (call.args[1], call.args[0])
        for _, call in _calls(package, "create_foreign_key")
    ]
    assert len(names) == len(set(names))


#: Module, its code, and the steps that change tables of a plane.
BY_PLANE = (
    (dotmac_brand_profiles, "brand_profiles", ("bp_0004_tax_number",)),
    (
        dotmac_billing,
        "billing",
        (
            "bi_0028_payment_days",
            "bi_0029_another_payment",
            "bi_0030_credited_line",
            "bi_0032_credit_ticket",
            "bi_0033_payment_payer",
        ),
    ),
    (
        dotmac_ticketing,
        "ticketing",
        (
            "tk_0019_about",
            "tk_0020_customer_text",
            "tk_0021_requester_priority",
            "tk_0022_unanswered_since",
            "tk_0024_portal_reports",
            "tk_0025_regulator_facts",
            "tk_0027_category_hours",
        ),
    ),
)


def _changed(package: Any, step_name: str, way: str) -> set[str]:
    """The tables a step changes, up or down, with the planes installed now."""
    step = importlib.import_module(
        f"{package.__name__}.migrations.versions.{step_name}"
    )
    with (
        mock.patch.object(step, "op") as op,
        mock.patch.object(step, "require_prerequisites", create=True),
    ):
        getattr(step, way)()
    first = [
        *op.add_column.call_args_list,
        *op.drop_column.call_args_list,
        *op.create_table.call_args_list,
        *op.drop_table.call_args_list,
    ]
    return {call.args[0] for call in first} | {
        call.args[1] for call in op.create_check_constraint.call_args_list
    }


@pytest.mark.parametrize("way", ["upgrade", "downgrade"])
@pytest.mark.parametrize(
    ("package", "code", "step"),
    [(package, code, step) for package, code, steps in BY_PLANE for step in steps],
    ids=lambda value: value if isinstance(value, str) else "",
)
def test_a_step_changes_the_tables_of_the_planes_that_are_there(
    package: Any, code: str, step: str, way: str
) -> None:
    """D-2587, D-2588, D-2592: the other plane's tables were never made."""
    before = installed_module_plane_selections()
    seen: dict[ModulePlane | None, set[str]] = {}
    try:
        for plane in (None, ModulePlane.TENANT, ModulePlane.PLATFORM):
            planes = tuple(ModulePlane) if plane is None else (plane,)
            install_module_plane_selections((ModulePlaneSelection(code, planes),))
            seen[plane] = _changed(package, step, way)
    finally:
        install_module_plane_selections(before)
    platform = {name for name in seen[None] if name.startswith("platform_")}
    assert seen[None] - platform
    assert seen[ModulePlane.TENANT] == seen[None] - platform
    assert seen[ModulePlane.PLATFORM] == platform


@pytest.mark.parametrize(
    ("step", "maker"),
    [
        ("se_0002_services_and_causes", "cu_0005_party_contacts_addresses"),
        ("sch_0002_requests_price", "cu_0005_party_contacts_addresses"),
        ("bk_0005_numbers_and_left_overs", "0042_app_key_check"),
        ("no_0007_reading_removal", "0002_settings_table"),
        ("pj_0003_definitions", "0003_party_identity"),
    ],
)
def test_a_step_waits_for_the_step_that_makes_what_it_uses(
    step: str, maker: str
) -> None:
    """D-2576, D-2589, D-2590, D-2591: a need that was not said."""
    from tests.reference_app.__main__ import _config

    before = installed_bindings(), installed_module_plane_selections()
    try:
        config = _config()
        install_prerequisite_bindings(ASSEMBLY_PREREQUISITE_BINDINGS)
        install_module_plane_selections(config.attributes["module_plane_selections"])
        script = ScriptDirectory.from_config(config)
        earlier = {s.revision for s in script.iterate_revisions(step, "base")}
        assert maker in earlier
    finally:
        install_prerequisite_bindings(before[0])
        install_module_plane_selections(before[1])


class _Tables:
    """An inspector over tables written here."""

    def __init__(self, **tables: Any) -> None:
        self.tables = tables

    def has_table(self, name: str, schema: str) -> bool:
        return name in self.tables

    def get_columns(self, name: str, schema: str) -> list[dict[str, Any]]:
        return self.tables[name]

    def get_unique_constraints(self, name: str, schema: str) -> list[dict[str, Any]]:
        return self.tables[name]


def test_the_customers_promise_holds_the_addresses(monkeypatch: Any) -> None:
    bind: Any = mock.Mock()
    bind.dialect.name = "postgresql"
    key = [{"column_names": ["tenant_id", "id"]}]
    whole = _Tables(customer_accounts=key, customer_addresses=key)
    monkeypatch.setattr(sa, "inspect", lambda _: whole)
    verify_customer_catalog(bind)
    for table in ("customer_accounts", "customer_addresses"):
        for held in (None, []):
            tables = {**whole.tables, table: held}
            if held is None:
                del tables[table]
            part = _Tables(**tables)
            monkeypatch.setattr(sa, "inspect", lambda _, part=part: part)
            with pytest.raises(RuntimeError, match=table):
                verify_customer_catalog(bind)
    assert "customer_addresses" in CUSTOMER_CATALOG_V1.summary


# ── D-2580: a later column of the owner ────────────────────────────────────


def _typed(kind: Any, length: int | None, zone: bool | None) -> Any:
    if length:
        return kind(length)
    return kind() if zone is None else kind(timezone=zone)


def _relay(**changed: Any) -> list[dict[str, Any]]:
    """The relay's table as the promise says it, one column changed or more."""
    columns = {
        name: {
            "name": name,
            "type": _typed(kind, length, zone),
            "nullable": nullable,
            "default": "now()" if default else None,
        }
        for name, (
            kind,
            nullable,
            length,
            zone,
            default,
        ) in verify._TENANT_RELAY_COLUMNS.items()
    }
    for name, column in changed.items():
        if column is None:
            del columns[name]
        else:
            columns[name] = {"name": name, **columns.get(name, {}), **column}
    return list(columns.values())


def _judge(monkeypatch: Any, columns: list[dict[str, Any]]) -> None:
    before = installed_bindings()
    install_prerequisite_bindings(ASSEMBLY_PREREQUISITE_BINDINGS)
    try:
        monkeypatch.setattr(sa, "inspect", lambda _: _Tables(outbox_events=columns))
        verify._assert_columns(
            mock.Mock(),
            OUTBOX_RELAY_V1.name,
            "outbox_events",
            verify._TENANT_RELAY_COLUMNS,
        )
    finally:
        install_prerequisite_bindings(before)


_YES_NO: dict[str, Any] = {"type": sa.Boolean(), "nullable": False, "default": None}


@pytest.mark.parametrize(
    "column",
    [
        {**_YES_NO, "default": "false"},  # 0079's from_a_file
        {**_YES_NO, "nullable": True},
        {**_YES_NO, "identity": {"always": True}},
        {**_YES_NO, "computed": {"sqltext": "attempts > 0"}},
    ],
    ids=["filled", "may-be-empty", "numbered", "worked-out"],
)
def test_a_later_column_leaves_the_need_whole(monkeypatch: Any, column: Any) -> None:
    _judge(monkeypatch, _relay())
    _judge(monkeypatch, _relay(from_a_file=column))


@pytest.mark.parametrize(
    ("changed", "said"),
    [
        ({"from_a_file": _YES_NO}, r"unexpected=\['from_a_file'\]"),
        ({"leased_by": None}, r"missing=\['leased_by'\]"),
        ({"status": {"type": sa.Boolean()}}, "status is BOOLEAN"),
        ({"status": {"nullable": True}}, "status nullable=True"),
        ({"status": {"type": sa.String(9)}}, "status length=9"),
        ({"leased_at": {"type": sa.DateTime()}}, "leased_at timezone=False"),
        ({"attempts": {"default": None}}, "attempts has no server default"),
    ],
    ids=["nobody-fills-it", "gone", "type", "empty", "length", "zone", "default"],
)
def test_what_the_need_promises_stays_exact(
    monkeypatch: Any, changed: Any, said: str
) -> None:
    with pytest.raises(PrerequisiteNotSatisfiedError, match=said):
        _judge(monkeypatch, _relay(**changed))
