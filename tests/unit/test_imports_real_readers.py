"""D-1246: naming a record already there and judging what an import made, on a
real record and its real list. Only the rights question is stood in."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
import sqlalchemy as sa
from dotmac_banking.manifest import module as banking
from dotmac_banking.models import Payee
from dotmac_imports import recognition
from dotmac_imports.definitions import kind_of_resource
from dotmac_kernel import doctype_resource
from dotmac_kernel.contributions import ContributionRegistry, install_contributions
from dotmac_kernel.doctype_resource import Resource, loaded_resources
from dotmac_kernel.models import Party, PartyType, Tenant
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.testing.harness import create_test_engine, isolated_session
from dotmac_kernel.testing.stand_ins import stand_in


@pytest.fixture
def payees() -> Resource:
    owner = ModuleManifest(
        code="banking", version="1", datasets=banking.datasets, core=False
    )
    install_contributions(ContributionRegistry([owner]))
    return next(r for r in loaded_resources() if r.code == "banking.payee")


@pytest.fixture
def held() -> Iterator[SimpleNamespace]:
    """One company, one person, one payee."""
    tables = [Tenant.__table__, Party.__table__, Payee.__table__]
    engine = create_test_engine(tables=tables)
    tenant, person, payee = uuid4(), uuid4(), uuid4()
    with isolated_session(engine) as db:
        db.execute(
            sa.insert(Tenant.__table__).values(id=tenant, slug="one", name="One")
        )
        db.execute(
            sa.insert(Party.__table__).values(
                id=person,
                tenant_id=tenant,
                party_type=PartyType.person,
                display_name="Ada",
            )
        )
        db.execute(
            sa.insert(Payee.__table__).values(
                id=payee, tenant_id=tenant, name="Made Up Supplies"
            )
        )
        context = SimpleNamespace(db=db, tenant_id=tenant, actor_id=person)
        yield SimpleNamespace(context=context, payee=payee)
    engine.dispose()


def _rights(monkeypatch: pytest.MonkeyPatch, held: bool) -> None:
    monkeypatch.setattr(
        doctype_resource,
        "authorized_codes",
        stand_in(
            doctype_resource.authorized_codes,
            lambda *a, codes, **k: frozenset(codes) if held else frozenset(),
        ),
    )


def _naming(resource: Resource) -> recognition.Recognition:
    return recognition.Recognition(
        resource=resource,
        data=resource.data,
        key=(("name", "name"),),
        look=(),
        loose=frozenset(),
        optional=True,
        changes=False,
        said="Name",
    )


def test_the_resources_reader_is_the_one_with_records(payees: Resource) -> None:
    assert callable(payees.reader.records)
    assert not hasattr(payees.data.reader, "records")


def test_a_record_already_there_is_named_by_its_title(
    payees: Resource, held: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    _rights(monkeypatch, True)
    assert _naming(payees)._name(held.context, held.payee) == "Made Up Supplies"
    assert _naming(payees)._name(held.context, uuid4()) == "a record already there"


def test_somebody_without_the_right_is_not_told_its_name(
    payees: Resource, held: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    _rights(monkeypatch, False)
    assert _naming(payees)._name(held.context, held.payee) == "a record already there"


def test_judging_what_an_import_made_asks_the_list(
    payees: Resource, held: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    _rights(monkeypatch, True)
    taking = kind_of_resource(payees, payees.data).take_back
    assert taking is not None
    gone = uuid4()
    (judged,) = taking.judge(held.context, {"ids": [str(gone)]}, datetime.now(UTC))
    assert judged.record_id == gone
    assert "you may not see it" in judged.why
