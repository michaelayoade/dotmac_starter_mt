"""A record made before a need was declared goes on: corrected in another field,
switched off and ended. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from uuid import UUID

import pytest
from dotmac_kernel import needs, settings_resolver
from dotmac_kernel.doctype import kinds_by_table
from dotmac_kernel.doctype_resource import Resource, save
from dotmac_kernel.testing import samples
from dotmac_kernel.testing.kind_conformance import World

from tests.scenarios.journey import kind
from tests.scenarios.people import Cast


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _every_right() -> frozenset[str]:
    rights: set[str] = set()
    for declared, _ in kinds_by_table().values():
        rights |= {declared.read, declared.change}
        rights |= {action.right for action in declared.record_actions}
    return frozenset(rights - {""})


def _old(ctx: Any, item: Resource, lacking: dict[str, Any]) -> UUID:
    """A record that lacks what is needed now, as one made before it was."""
    made = UUID(samples.make_record(ctx, item))
    row = ctx.db.get(item.model, made)
    for name, value in lacking.items():
        setattr(row, name, value)
    ctx.db.flush()
    return made


def _save(ctx: Any, item: Resource, record_id: UUID, given: dict[str, str]) -> None:
    read = item.kind.declared.spec.version.read
    save(
        ctx,
        item,
        str(record_id),
        given,
        {},
        read(ctx, str(record_id)),
        key=f"old:{record_id}:{'-'.join(given)}",
    )


@pytest.mark.parametrize(
    ("code", "lacking", "other", "off"),
    [
        (
            "position",
            {"is_department_head": True, "department_id": None},
            {"name": "Renamed"},
            {"is_active": ""},
        ),
        ("pay_rate", {"method": "percent", "percent": None}, {"is_tax": "1"}, {}),
        (
            "pay_relief",
            {"method": "higher", "amount": None, "percent": None},
            {"name": "Renamed"},
            {},
        ),
        (
            "saved_steps",
            {
                "answer_id": None,
                "labels": "",
                "priority": None,
                "team": "",
                "closing": None,
            },
            {"name": "Renamed"},
            {"active": ""},
        ),
        (
            "device_access",
            {"device_type": "acs", "remote_ref": None},
            {"address": "192.0.2.10"},
            {},
        ),
        (
            "dependant",
            {"emergency_contact": True, "phone": None},
            {"name": "Renamed"},
            {},
        ),
    ],
)
def test_an_old_record_is_still_corrected_and_switched_off(
    cast: Cast,
    code: str,
    lacking: dict[str, Any],
    other: dict[str, str],
    off: dict[str, str],
) -> None:
    item = kind(code)
    with cast.staff("admin", _every_right()) as ctx:
        made = _old(ctx, item, lacking)
        _save(ctx, item, made, other)  # no refusal: nothing it is about changed
        if off:
            _save(ctx, item, made, off)


def test_an_old_order_without_a_supplier_is_closed_and_cancelled(
    cast: Cast, monkeypatch: pytest.MonkeyPatch
) -> None:
    item = kind("purchase_order")
    kept = settings_resolver.resolve

    def refusing(db: Any, spec: Any, **more: Any) -> Any:
        if getattr(spec, "key", "") == "order_needs_approved_supplier":
            return "refuse"
        return kept(db, spec, **more)

    with cast.staff("admin", _every_right()) as ctx:
        made = _old(ctx, item, {"supplier_party_id": None})
        row = ctx.db.get(item.model, made)
        monkeypatch.setattr(settings_resolver, "resolve", refusing)
        for step in ("close", "cancel"):
            assert not needs.missing(ctx, item.model, row, step)
        assert needs.missing(ctx, item.model, row, "approve", shown=True)
