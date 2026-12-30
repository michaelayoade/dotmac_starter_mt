"""What was retired comes back, a scrapped device is offered no more, nothing is
newly linked to a retired record, and retiring an activity finishes who had
done everything else. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from dotmac_ai_operations.manifest import module as assistant
from dotmac_ai_operations.models import AIPolicy
from dotmac_documents.manifest import module as documents
from dotmac_documents.models import DocumentLibrary
from dotmac_kernel.chosen import chosen_by_person
from dotmac_kernel.exceptions import BadRequestError
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.testing.kind_conformance import World
from dotmac_learning.models import CourseCompletion
from dotmac_learning.references import (
    ActivityWrite,
    CourseWrite,
    create_activity,
    create_course,
)
from dotmac_learning.result_contracts import GradedResult, LabResultCommand
from dotmac_learning.results import record_lab_result
from dotmac_pon_access.contracts import AdmitOnt, RegisterOlt, RegisterPonPort
from dotmac_pon_access.models import Olt, Ont, PonPort
from dotmac_pon_access.service import admit_ont, register_olt, register_pon_port
from sqlalchemy import select

from tests.scenarios.journey import Held, act
from tests.scenarios.people import Cast

NETWORK_RECORDS = frozenset(
    f"pon_access.{kind}.{right}"
    for kind in ("olt", "pon_port", "customer_device")
    for right in ("read", "change")
)
ACTIVITIES = frozenset({"learning.activity.read", "learning.activity.change"})


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _network(ctx: ListContext, held: Held) -> None:
    code = f"olt-{held.run[:8]}"
    olt = register_olt(
        ctx.db,
        tenant_id=ctx.tenant_id,
        command=RegisterOlt(code, code, f"mgmt:{code}", "huawei", ("ont.register",)),
    )
    port = register_pon_port(
        ctx.db,
        tenant_id=ctx.tenant_id,
        command=RegisterPonPort(olt.id, 1, 1, "0/1/1", 32),
    )
    serial = f"SN{held.run[:10]}".upper()
    ont = admit_ont(
        ctx.db,
        tenant_id=ctx.tenant_id,
        command=AdmitOnt(serial, "huawei", port.id, f"seen:{serial}", ctx.now),
    )
    held.ids |= {"olt": str(olt.id), "port": str(port.id), "device": str(ont.id)}


def _press(
    cast: Cast,
    rights: frozenset[str],
    held: Held,
    name: str,
    code: str,
    action: str,
    **values: str,
) -> None:
    with cast.staff("keeper", rights) as ctx:
        act(
            ctx,
            held,
            f"walk:{held.run}:{uuid4()}",
            name,
            code,
            action,
            values=values or None,
        )


def test_network_records_end_and_come_back(cast: Cast) -> None:
    held = Held()
    with cast.staff("keeper", NETWORK_RECORDS) as ctx:
        _network(ctx, held)
    today = datetime.now(UTC).date().isoformat()

    def press(name: str, code: str, action: str, **values: str) -> None:
        _press(cast, NETWORK_RECORDS, held, name, code, action, **values)

    press("device", "customer_device", "scrap", why="Burnt. Made up.")
    press("port", "pon_port", "retire", on=today)
    # its port is retired
    with pytest.raises(ActionRefused, match=r"pon_access\.refused\.port_retired"):
        press("device", "customer_device", "unscrap")
    press("olt", "olt", "retire", on=today)
    # its OLT is retired
    with pytest.raises(ActionRefused, match=r"pon_access\.refused\.olt_retired"):
        press("port", "pon_port", "bring_back")
    press("olt", "olt", "bring_back")
    press("port", "pon_port", "bring_back")
    press("device", "customer_device", "unscrap")
    with cast.staff("keeper", NETWORK_RECORDS) as ctx:
        olt = ctx.db.get(Olt, UUID(held.ids["olt"]))
        port = ctx.db.get(PonPort, UUID(held.ids["port"]))
        device = ctx.db.get(Ont, UUID(held.ids["device"]))
        assert (olt.state, olt.retired_on) == ("active", None)
        assert port.retired_on is None
        assert device.state == "admitted"


def test_a_device_not_received_back_is_lost_not_scrapped(cast: Cast) -> None:
    held = Held()
    with cast.staff("keeper", NETWORK_RECORDS) as ctx:
        _network(ctx, held)
        # its service ended while the customer still has it
        ctx.db.get(Ont, UUID(held.ids["device"])).service_ended_at = ctx.now

    def press(action: str, **values: str) -> None:
        _press(
            cast,
            NETWORK_RECORDS,
            held,
            "device",
            "customer_device",
            action,
            **values,
        )

    with pytest.raises(ActionRefused, match=r"pon_access\.refused\.not_back"):
        press("scrap", why="Made up.")
    press("lose", why="The customer moved away. Made up.")
    press("unscrap")
    with cast.staff("keeper", NETWORK_RECORDS) as ctx:
        row = ctx.db.get(Ont, UUID(held.ids["device"]))
        assert row.state == "admitted"
        assert row.service_ended_at, "it is still to come back"


def test_a_retired_record_handed_in_is_not_newly_linked(cast: Cast) -> None:
    held = Held()
    with cast.staff("keeper", NETWORK_RECORDS) as ctx:
        _network(ctx, held)
    today = datetime.now(UTC).date().isoformat()
    for name, code in (("device", "customer_device"),):
        _press(cast, NETWORK_RECORDS, held, name, code, "scrap", why="Made up.")
    for name, code in (("port", "pon_port"), ("olt", "olt")):
        _press(cast, NETWORK_RECORDS, held, name, code, "retire", on=today)
    olt_id = UUID(held.ids["olt"])

    def port(ctx: ListContext, number: int) -> PonPort:
        return PonPort(
            tenant_id=ctx.tenant_id,
            olt_id=olt_id,
            slot=1,
            port=number,
            label=f"0/1/{number}",
            capacity=32,
            created_at=ctx.now,
        )

    with cast.staff("keeper", NETWORK_RECORDS) as ctx:
        with (
            pytest.raises(BadRequestError),
            ctx.db.begin_nested(),
            chosen_by_person(ctx, {"olt": str(olt_id)}),
        ):
            ctx.db.add(port(ctx, 2))
        # carried from another record, not handed in: left alone
        with chosen_by_person(ctx, {"other": str(uuid4())}):
            ctx.db.add(port(ctx, 3))


def test_libraries_and_assistant_policies_have_no_list() -> None:
    """Nothing in an app makes one (D-1099, D-1103): no empty list is shown,
    and the records stay described."""
    for module, record in ((documents, DocumentLibrary), (assistant, AIPolicy)):
        assert not module.lists, module.name
        assert record.__kind__ is not None


def test_retiring_an_activity_finishes_who_did_the_rest(cast: Cast) -> None:
    held = Held()
    learner = cast.person("second learner")
    course, done, left = uuid4(), uuid4(), uuid4()
    with cast.staff("keeper", ACTIVITIES) as ctx:
        create_course(
            ctx.db,
            CourseWrite(
                id=course,
                tenant_id=ctx.tenant_id,
                slug=f"c-{held.run[:8]}",
                title="Made up",
                discipline="safety",
                source_ref="walk",
                status="published",
                listed=False,
            ),
        )
        for activity, title in ((done, "Done"), (left, "Left")):
            create_activity(
                ctx.db,
                ActivityWrite(
                    id=activity,
                    tenant_id=ctx.tenant_id,
                    course_id=course,
                    title=title,
                    type="lab",
                    pass_threshold=0.5,
                    assessment_mode="graded",
                    grading="auto",
                    weight=1.0,
                ),
            )
        record_lab_result(
            ctx.db,
            LabResultCommand(
                tenant_id=ctx.tenant_id,
                person_id=learner,
                activity_id=done,
                instance_id=uuid4(),
                seed={},
                grading=GradedResult(score=1, max_score=1, fraction=1, passed=True),
            ),
        )
    held.ids["activity"] = str(left)

    def status() -> str:
        with cast.staff("keeper", ACTIVITIES) as ctx:
            return ctx.db.scalars(
                select(CourseCompletion.status).where(
                    CourseCompletion.tenant_id == ctx.tenant_id,
                    CourseCompletion.person_id == learner,
                    CourseCompletion.course_id == course,
                )
            ).one()

    assert status() == "in_progress"
    _press(cast, ACTIVITIES, held, "activity", "learning_activity", "retire")
    assert status() == "completed", "nothing left to do, and not completed"
