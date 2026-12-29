"""The figures and staff numbers of another application, received: the flows this
app composes, and which connections of them are current."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from typing import Any, Final
from uuid import UUID

from dotmac_compliance_reporting import headcount
from dotmac_compliance_reporting.other_figures import SOURCES_POINT, take
from dotmac_integration.flows import FLOW_POINT, FlowSpec
from dotmac_integration.local import read_connections
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.web_surfaces import LocalizedText

FIGURES: Final = FlowSpec(
    code="other_figures",
    label=LocalizedText("compliance_reporting.flow.figures", "Figures for returns"),
    connector_key="app_feed",
    capability_id="app.feed.changes.v1",
    resource="figures",
    source_application="",
    apply=take,
    record_kinds=(),
)


STAFF_NUMBERS: Final = FlowSpec(
    code="other_headcount",
    label=LocalizedText("compliance_reporting.flow.headcount", "Staff numbers"),
    connector_key="app_feed",
    capability_id="app.feed.changes.v1",
    resource=headcount.RESOURCE,
    source_application="",
    apply=headcount.take,
    record_kinds=(),
)


class _Sources:
    def __init__(self, flow: FlowSpec) -> None:
        self.flow = flow

    def current(self, db: Any, tenant_id: UUID, since: datetime) -> set[UUID]:
        return read_connections(db, tenant_id, self.flow.code, since)


def with_other_figures(base: Any) -> Any:
    """``base`` is the compliance module as the application composes it."""
    return replace(
        base,
        dependencies=(*base.dependencies, "integration"),
        works_with=tuple(m for m in base.works_with if m != "integration"),
        contributions=(
            *base.contributions,
            Contribution(FLOW_POINT, FIGURES),
            Contribution(
                SOURCES_POINT, Partner("app.other_figures", _Sources(FIGURES))
            ),
            Contribution(FLOW_POINT, STAFF_NUMBERS),
            Contribution(
                headcount.SOURCES_POINT,
                Partner("app.other_headcount", _Sources(STAFF_NUMBERS)),
            ),
        ),
    )
