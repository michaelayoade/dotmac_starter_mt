"""Compulsory fields against a database: who is named, a switched-off module, a
record already short of lines, and the one list. Written new, not run.

No kind declares a need yet, so each case lays one on the purchase request for
its own run.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import pytest
import sqlalchemy as sa
from dotmac_kernel import module_choice, needs, record_actions, still_missing
from dotmac_kernel.commands import Key
from dotmac_kernel.datasets import Viewer
from dotmac_kernel.doctype_resource import Resource, own_version, save
from dotmac_kernel.lists import FieldErrors, SaidRefusal
from dotmac_kernel.models import Role, RoleRight
from dotmac_kernel.needs import Must, must
from dotmac_kernel.testing import samples
from dotmac_kernel.testing.kind_conformance import World
from dotmac_records import company_needs
from dotmac_records.models import CompanyNeed

from tests.scenarios.journey import kind
from tests.scenarios.people import Cast
from tests.scenarios.roles import REQUESTER


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.fixture
def request_kind() -> Iterator[Resource]:
    item = kind("purchase_request")
    declared = item.model.__kind__
    kept = declared.must
    yield item
    object.__setattr__(declared, "must", kept)


def _lay(item: Resource, *added: Must) -> None:
    declared = item.model.__kind__
    object.__setattr__(declared, "must", (*declared.must, *added))


def test_who_can_fill_is_the_roles_that_hold_the_right_now(
    cast: Cast, request_kind: Resource
) -> None:
    right = request_kind.model.__kind__.change
    with cast.staff("requester", REQUESTER) as ctx:
        role = Role(tenant_id=ctx.tenant_id, slug="zz-filler", name="Made-up fillers")
        ctx.db.add(role)
        ctx.db.flush()
        given = RoleRight(tenant_id=ctx.tenant_id, role_id=role.id, code=right)
        ctx.db.add(given)
        ctx.db.flush()
        assert "Made-up fillers" in needs._who(ctx, right)
        ctx.db.delete(given)
        ctx.db.flush()
        assert "Made-up fillers" not in needs._who(ctx, right)


def test_a_switched_off_modules_need_blocks_nobody(
    cast: Cast, request_kind: Resource, monkeypatch: pytest.MonkeyPatch
) -> None:
    line = request_kind.lines[0]
    with cast.staff("requester", REQUESTER) as ctx:
        made = UUID(samples.make_record(ctx, request_kind))
        head = ctx.db.get(request_kind.model, made)
        head.justification = ""
        ctx.db.flush()
        parent = line.model.__table__.c[line.model.__kind__.parent]
        row = ctx.db.scalars(sa.select(line.model).where(parent == made)).first()
        _lay(request_kind, must("justification", at="zz.pressed"))
        assert needs.missing_elsewhere(ctx, line.model, row, "zz.pressed")
        monkeypatch.setattr(module_choice, "switched_off", lambda _schema: True)
        assert not needs.missing_elsewhere(ctx, line.model, row, "zz.pressed")


def test_a_record_already_short_can_exchange_a_line(
    cast: Cast, request_kind: Resource, monkeypatch: pytest.MonkeyPatch
) -> None:
    line = request_kind.lines[0]
    code = line.model.__kind__.code
    parent = line.model.__table__.c[line.model.__kind__.parent]
    # held while its lines are still open, so that a removal is counted
    monkeypatch.setattr(needs, "held_in", lambda _life, _need: frozenset({"draft"}))
    with cast.staff("requester", REQUESTER) as ctx:
        made = samples.make_record(ctx, request_kind, lines=1)
        _lay(request_kind, must(f"lines:{code}", at="submit", least=2))
        read = request_kind.kind.declared.spec.version.read

        def only_line() -> dict[str, str]:
            row = ctx.db.scalars(
                sa.select(line.model).where(parent == UUID(made))
            ).one()
            return {"id": str(row.id), "version": own_version(row), "remove": "1"}

        new = samples.line_values(ctx, line, request_kind)
        save(
            ctx,
            request_kind,
            made,
            {},
            {code: [only_line(), new]},
            read(ctx, made),
            key="zz:exchange",
        )
        with pytest.raises(SaidRefusal):
            save(
                ctx,
                request_kind,
                made,
                {},
                {code: [only_line()]},
                read(ctx, made),
                key="zz:remove",
            )


def test_the_list_and_the_kinds_filter_name_what_a_record_lacks(
    cast: Cast, request_kind: Resource
) -> None:
    with cast.staff("requester", REQUESTER) as ctx:
        made = UUID(samples.make_record(ctx, request_kind))
        head = ctx.db.get(request_kind.model, made)
        head.justification = ""
        ctx.db.flush()
        company_needs.add(
            ctx.db,
            tenant_id=ctx.tenant_id,
            actor_id=ctx.actor_id,
            holds=ctx.can,
            record_type="purchase_request",
            names="justification",
        )
        found, cut = still_missing.lacks(ctx, ctx.can)
        assert [(one.record_id, one.step) for one in found] == [(made, "")]
        assert cut == []
        assert still_missing.lacks(ctx, lambda _right: False) == ([], [])
        viewer = Viewer(UUID(ctx.actor_id), ctx.can, ctx.audience, db=ctx.db)
        _lay(request_kind, must("justification"))
        assert made in still_missing.lacking_ids(request_kind.model, viewer)


def test_a_company_need_without_a_box_rests_and_records_can_still_be_made(
    cast: Cast, request_kind: Resource
) -> None:
    """A later version took the box off the form for a new record."""
    model = request_kind.model
    boxes = company_needs.fillable(model, "")
    assert boxes is not None
    gone = sorted(set(company_needs.fields_of(model)) - boxes)[0]
    with cast.staff("requester", REQUESTER) as ctx:
        row = CompanyNeed(
            tenant_id=ctx.tenant_id,
            record_type="purchase_request",
            names=gone,
            at_step="",
            when_field="",
            when_test="",
            when_value="",
            least=1,
            active=True,
        )
        ctx.db.add(row)
        ctx.db.flush()
        assert not company_needs.fits(row)
        assert "purchase_request" not in company_needs.read(ctx.db, ctx.tenant_id)
        assert samples.make_record(ctx, request_kind)


def test_a_step_that_went_on_stays_listed_until_the_field_is_filled(
    cast: Cast, request_kind: Resource
) -> None:
    """The record has left the step's status, and is still listed."""
    with cast.staff("requester", REQUESTER) as ctx:
        made = UUID(samples.make_record(ctx, request_kind))
        head = ctx.db.get(request_kind.model, made)
        head.justification = ""
        life = request_kind.model.__kind__.lifecycle
        step = life.actions[0]
        setattr(head, life.column, step.to)
        ctx.db.flush()
        _lay(request_kind, must("justification", at=step.code))
        note = (
            "purchase_request",
            made,
            needs.WENT_ON + step.code,
        )
        needs.save_notes(ctx.db, ctx.tenant_id, {note})
        ctx.db.flush()
        found, _ = still_missing.lacks(ctx, ctx.can)
        assert step.label in [one.step for one in found if one.record_id == made]
        head.justification = "Made-up reason."
        ctx.db.flush()
        found, _ = still_missing.lacks(ctx, ctx.can)
        assert made not in [one.record_id for one in found]


def test_offering_a_visit_without_a_customer_is_refused(cast: Cast) -> None:
    """The real road: the step's own command, not a look at the definition."""
    item = kind("visit")
    declared = item.model.__kind__
    rights = frozenset({declared.read, declared.change})
    with cast.staff("planner", rights) as ctx:
        made = UUID(samples.make_record(ctx, item))
        visit = ctx.db.get(item.model, made)
        visit.customer_id = None
        ctx.db.flush()
        with pytest.raises(needs.Incomplete) as refused:
            record_actions.carry_out(
                ctx, item.model, "offer", made, key=Key("form", "zz:offer")
            )
        assert [one.names for one in refused.value.missing] == [("customer_id",)]


def test_one_need_is_held_the_same_when_made_changed_and_at_its_step(
    cast: Cast, request_kind: Resource
) -> None:
    declared = request_kind.model.__kind__
    step = declared.lifecycle.actions[0]
    with cast.staff("requester", REQUESTER) as ctx:
        made = UUID(samples.make_record(ctx, request_kind))
        read = request_kind.kind.declared.spec.version.read
        _lay(request_kind, must("justification"), must("justification", at=step.code))
        with pytest.raises(FieldErrors):  # made
            samples.make_record(ctx, request_kind, given={"justification": " "})
        with pytest.raises(FieldErrors):  # changed
            save(
                ctx,
                request_kind,
                str(made),
                {"justification": " "},
                {},
                read(ctx, str(made)),
                key="zz:emptied",
            )
        head = ctx.db.get(request_kind.model, made)
        head.justification = ""
        ctx.db.flush()
        with pytest.raises(needs.Incomplete):  # at its step
            record_actions.carry_out(
                ctx, request_kind.model, step.code, made, key=Key("form", "zz:step")
            )
