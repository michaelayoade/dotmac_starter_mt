"""The two flows of contractors' visits between applications, for an application
that composes them. Both off until a person turns them on.

``with_contractor_work(module)``: this application pays; it receives the lines.
``with_contractor_answers(module)``: this application has the visits; it
receives the answers, and only then can supplier money leave from the other.

This file is the link of both to the integrator: nothing else in the visit
flows knows it.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Final
from uuid import UUID

from dotmac_integration import connections, local, source_marks
from dotmac_integration.copying import restore_state
from dotmac_integration.flows import FLOW_POINT, FlowSpec
from dotmac_integration.mapping import RecordLink
from dotmac_integration.planes import installations
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.modules import LinkRef, ModuleManifest
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import select

from dotmac_payables import contractor_answers, contractor_work, received
from dotmac_payables.contractor_port import Integrator, install_integrator


def _reading_from(db: Any, tenant_id: UUID, application: str) -> list[UUID]:
    return list(connections.reading_from(db, tenant_id, application))


def _matched_to(
    db: Any, tenant_id: UUID, theirs: list[UUID], kind: str, other_id: str
) -> set[str]:
    return set(
        db.scalars(
            select(RecordLink.own_id).where(
                RecordLink.tenant_id == tenant_id,
                RecordLink.installation_id.in_(theirs),
                RecordLink.kind == kind,
                RecordLink.other_id == other_id,
                RecordLink.ended_at.is_(None),
            )
        )
    )


def _any_matched(db: Any, tenant_id: UUID, theirs: list[UUID], kind: str) -> bool:
    return (
        db.scalar(
            select(RecordLink.id)
            .where(
                RecordLink.tenant_id == tenant_id,
                RecordLink.installation_id.in_(theirs),
                RecordLink.kind == kind,
                RecordLink.ended_at.is_(None),
            )
            .limit(1)
        )
        is not None
    )


def _restore_state(db: Any, tenant_id: UUID) -> tuple[str, bool]:
    return restore_state(db, tenant_id)


def _source_mark(db: Any, tenant_id: UUID, application: str) -> Any:
    return source_marks.of(db, tenant_id, application)


INTEGRATOR: Final = Integrator(
    _reading_from, _matched_to, _any_matched, _restore_state, _source_mark
)
install_integrator(INTEGRATOR)


def answering(db: Any, tenant_id: UUID) -> set[str]:
    """The applications whose answers have been read here: the flow is on and a
    read of the list has succeeded."""
    flow = contractor_answers.FLOW
    found = set()
    for connection_id in local.connections_of(db, tenant_id, flow):
        installation = db.get(installations(tenant_id), connection_id)
        if installation is None:
            continue
        read = connections.lists_of(db, installation).get(flow)
        if read is None or read.last_success_at is None:
            continue
        revision = connections.current_revision(db, installation)
        config = {} if revision is None else revision.config_json or {}
        if name := config.get("source_application"):
            found.add(str(name))
    return found


class Answers:
    """``payables.contractor_answers``, composed with the flow."""

    def applications(self, db: Any, tenant_id: UUID) -> set[str]:
        return answering(db, tenant_id)


def _flow(code: str, said: str, apply: Any) -> FlowSpec:
    return FlowSpec(
        code=code,
        label=LocalizedText(f"payables.flow.{code}", said),
        connector_key="app_feed",
        capability_id="app.feed.changes.v1",
        resource=code,
        source_application="",
        apply=apply,
        record_kinds=(),
        one_connection=True,
    )


WORK: Final = _flow("contractor_work", "Contractors' visits to pay", received.take)
ANSWERS: Final = _flow(
    contractor_answers.FLOW,
    "What finance did with contractors' visits",
    contractor_answers.take_answer,
)


def _composed(base: Any, link: str) -> Any:
    return replace(
        base,
        links=(
            *base.links,
            LinkRef(
                f"dotmac_payables.contractor_feed:{link}", ("payables", "integration")
            ),
        ),
    )


def with_contractor_work(base: Any) -> Any:
    """``base`` is the payables module as the application composes it."""
    return _composed(base, "work_link")


def with_contractor_answers(base: Any) -> Any:
    return _composed(base, "answers_link")


work_link: Final = ModuleManifest(
    code="payables_contractor_work",
    version="0.1.0",
    joins=("payables", "integration"),
    effects=("none",),
    contributions=(Contribution(FLOW_POINT, WORK),),
)

answers_link: Final = ModuleManifest(
    code="payables_contractor_answers",
    version="0.1.0",
    joins=("payables", "integration"),
    effects=("none",),
    contributions=(
        Contribution(FLOW_POINT, ANSWERS),
        Contribution(
            contractor_work.ANSWERS_POINT,
            Partner("payables", Answers()),
        ),
    ),
)

__all__ = [
    "ANSWERS",
    "INTEGRATOR",
    "WORK",
    "Answers",
    "answering",
    "answers_link",
    "with_contractor_answers",
    "with_contractor_work",
    "work_link",
]
