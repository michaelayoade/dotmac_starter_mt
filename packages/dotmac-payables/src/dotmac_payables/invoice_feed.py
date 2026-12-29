"""The two flows of contractors' own invoices between applications, for an
application that composes them. Both off until a person turns them on.

The paying side, which also takes the files, is in ``invoice_files``.
``with_contractor_invoice_answers(module)``: this application has the work and
enters the invoices; it receives what finance did with each.

This file is the link to the integrator: nothing else in the invoice flows
knows it.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Final

from dotmac_integration.flows import FLOW_POINT, FlowSpec
from dotmac_kernel.contributions import Contribution
from dotmac_kernel.modules import LinkRef, ModuleManifest
from dotmac_kernel.web_surfaces import LocalizedText

from dotmac_payables import contractor_feed, contractor_invoice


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


ANSWERS: Final = _flow(
    contractor_invoice.ANSWERS_FLOW,
    "What finance did with contractors' invoices",
    contractor_invoice.take_answer,
)


def _composed(base: Any, link: str, *also: str) -> Any:
    return replace(
        base,
        links=(
            *base.links,
            LinkRef(
                f"dotmac_payables.invoice_feed:{link}",
                ("payables", "integration", *also),
            ),
        ),
    )


def with_contractor_invoice_answers(base: Any) -> Any:
    return _composed(base, "answers_link")


answers_link: Final = ModuleManifest(
    code="payables_contractor_invoice_answers",
    version="0.1.0",
    joins=("payables", "integration"),
    effects=("none",),
    contributions=(Contribution(FLOW_POINT, ANSWERS),),
)

#: The integrator the matches and restore marks are asked of.
INTEGRATOR: Final = contractor_feed.INTEGRATOR

__all__ = [
    "ANSWERS",
    "answers_link",
    "with_contractor_invoice_answers",
]
