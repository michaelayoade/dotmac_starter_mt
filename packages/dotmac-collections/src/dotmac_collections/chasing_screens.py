"""Collections with chasing on its lists: cases by age and step, and disputes.

For an application that composes it in place of ``module``; what is owed, who is
told and how arrangements are agreed come from the modules that contribute at
the points in ``chasing``. Nobody holds a right here until it is given."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import fields
from typing import Any
from uuid import UUID

from dotmac_kernel.action_preview import confirm_worked
from dotmac_kernel.contributions import (
    Absence,
    Ask,
    Contribution,
    ExtensionPoint,
    Partner,
)
from dotmac_kernel.doctype_resource import module_manifest, resource
from dotmac_kernel.jobs import JobSpec
from dotmac_kernel.lists import ActionRefused, ListContext, Worked
from dotmac_kernel.message_texts import MESSAGE_TEXTS_POINT
from dotmac_kernel.modules import LinkRef, ModuleManifest
from dotmac_kernel.notice_road import NOTICE_DECLARATIONS_POINT
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.planes import ModulePlane
from dotmac_kernel.record_actions import names_of
from dotmac_kernel.record_kind import action
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_kernel.wording import audit_words
from sqlalchemy import select

from dotmac_collections import agreeing, chasing, service
from dotmac_collections.arrangement_screens import (
    AGREE,
    AGREE_ACTION,
    ARRANGEMENTS,
    CANCEL,
    CANCELLED_EVENT,
)
from dotmac_collections.chasing_models import ChasingCase, InvoiceDispute
from dotmac_collections.chasing_notices import NOTICES
from dotmac_collections.chasing_texts import TEXTS
from dotmac_collections.manifest import module

_NOTHING_OWED = LocalizedText(
    "collections.dispute.nothing_owed", "Nothing is owed on this invoice"
)


def _raise_dispute(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> UUID | None:
    invoice_id = UUID(str(values["invoice_id"])) if values.get("invoice_id") else None
    debt = (
        None
        if invoice_id is None
        else chasing.debt_of(ctx.db, ctx.tenant_id, invoice_id, ctx.now)
    )
    if debt is None:
        raise ActionRefused(_NOTHING_OWED)
    ctx.db.add(
        InvoiceDispute(
            id=record_id,
            tenant_id=ctx.tenant_id,
            invoice_id=debt.invoice_id,
            invoice_number=debt.number,
            account_id=debt.account_id,
            grounds=str(values["grounds"]),
        )
    )
    ctx.db.flush()
    return record_id


REMIND = "collections.chasing_case.remind"

_WHY_NOT = {
    code: LocalizedText(f"collections.reminder.{code}", words)
    for code, words in (
        ("off", "Chasing is off"),
        ("nothing_owed", "Nothing on this case may be reminded"),
        ("paused", "Chasing is paused on this case"),
        ("on_hold", "The account is on hold"),
        ("payment_in_doubt", "A payment may be on its way or came back: look first"),
        ("warning_due", "The warning of a stop goes out today instead"),
        ("already_reminded", "The customer was reminded already"),
        (
            "payments_read_back",
            "Payments from before the restore are still being read back",
        ),
        ("not_sent", "Nobody can be reached"),
    )
}


def _account(ctx: ListContext, record_id: str) -> UUID:
    case = ctx.db.scalar(
        select(ChasingCase).where(
            ChasingCase.tenant_id == ctx.tenant_id,
            ChasingCase.id == UUID(str(record_id)),
            ChasingCase.closed_on.is_(None),
        )
    )
    if case is None:
        raise ActionRefused(_WHY_NOT["nothing_owed"])
    return case.account_id


def _remind_works(
    ctx: ListContext, record_id: str, values: Mapping[str, Any]
) -> Worked:
    why, found = chasing.reminder_by_hand(
        ctx.db, ctx.tenant_id, _account(ctx, record_id), ctx.now
    )
    if found is None:
        raise ActionRefused(_WHY_NOT[why])
    return Worked(
        columns=("Invoice", "Owed"),
        rows=tuple((debt.number, debt.owed) for debt in found.debts),
    )


def _remind(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> None:
    account = _account(ctx, record_id)
    chasing.open_case(ctx.db, ctx.tenant_id, account)  # locks the case
    confirm_worked()
    why = chasing.remind_now(ctx.db, ctx.tenant_id, account, ctx.now)
    if why:
        raise ActionRefused(_WHY_NOT[why])


REMIND_ACTION = action(
    "remind",
    LocalizedText("collections.reminder.send", "Send a reminder now"),
    REMIND,
    _remind,
    refusals=tuple(_WHY_NOT.values()),
    works_out=_remind_works,
    bulk="each",
    confirm=LocalizedText(
        "collections.reminder.confirm",
        "A message goes to the customer. No stop follows from it.",
    ),
)


_STEPPED = (ChasingCase, InvoiceDispute)
_NAMES = {
    name: f"{step.label}: {model.__kind__.name}"
    for model in _STEPPED
    for name, step in zip(
        names_of("collections", model),
        model.__kind__.lifecycle.actions,
        strict=True,
    )
}


def _right(code: str, text: str) -> PermissionSpec:
    # its own role: nobody holds it until an administrator gives it
    return PermissionSpec(
        code=code, description=text, default_roles=(code,), sensitive=True
    )


_RIGHTS = (
    _right("collections.chasing_case.read", "See chasing cases."),
    _right("collections.chasing_case.change", "Change chasing cases."),
    _right("collections.dispute.read", "See invoice disputes."),
    _right("collections.dispute.change", "Raise a dispute on an invoice."),
    _right("collections.arrangement.read", "See payment arrangements."),
    _right("collections.arrangement.change", "Change payment arrangements."),
    _right(AGREE, "Agree a payment arrangement from a chasing case."),
    _right(CANCEL, "Cancel a payment arrangement."),
    # the second check inside those two: nobody holds it until given
    PermissionSpec(
        code=agreeing.AGREE,
        description="Put what is owed into parts with dates.",
        held_by_nobody=True,
    ),
    PermissionSpec(
        code=agreeing.END,
        description="End agreed parts.",
        held_by_nobody=True,
    ),
)

# composed: the chasing tables are there to be read
service.read_chasing_stops()

_said = {f.name: getattr(module, f.name) for f in fields(module) if f.init}
module_with_chasing: ModuleManifest = module_manifest(
    ARRANGEMENTS,
    resource(ChasingCase, changes=False, actions=(AGREE_ACTION, REMIND_ACTION)),
    resource(
        InvoiceDispute,
        create=_raise_dispute,
        changes=False,
        refusals=(_NOTHING_OWED,),
    ),
    **{
        **_said,
        "works_with": (*module.works_with, "template_studio"),
        "links": (
            *module.links,
            LinkRef(
                "dotmac_collections.payments_link:module", ("collections", "payments")
            ),
            LinkRef(
                "dotmac_collections.billing_link:module", ("collections", "billing")
            ),
            LinkRef(
                "dotmac_collections.billing_customers_link:module",
                ("collections", "billing", "customers"),
            ),
            LinkRef(
                "dotmac_collections.billing_portal_link:module",
                ("collections", "billing", "money_flows"),
            ),
            LinkRef(
                "dotmac_collections.services_link:module", ("collections", "services")
            ),
            LinkRef(
                "dotmac_collections.subscriptions_link:module",
                ("collections", "subscriptions"),
            ),
        ),
        "extension_points": (
            *module.extension_points,
            # Guards: asked also while their giver is switched off.
            ExtensionPoint(
                chasing.UNDER_WAY_POINT,
                Partner,
                absent=Absence.STILL_ASKED,
                asks=(Ask("under_way", when="save"), Ask("slip_waits", when="save")),
            ),
            # a yes or no: no service is shown
            ExtensionPoint(
                chasing.NEVER_POINT,
                Partner,
                absent=Absence.STILL_ASKED,
                asks=(Ask("never_by_itself", when="save", shown="nothing"),),
            ),
            # nobody there: the run raises, nothing is chased
            ExtensionPoint(
                chasing.DEBTS_POINT,
                Partner,
                absent=Absence.REFUSED,
                asks=(
                    Ask("accounts", when="job", shown="asker:collections.chasing_case"),
                    Ask(
                        "of_account",
                        when="save",
                        shown="asker:collections.chasing_case",
                    ),
                    Ask("invoice", when="save", shown="asker:collections.chasing_case"),
                ),
            ),
            # nobody there: not offered or refused, and nothing marked (D-2109)
            ExtensionPoint(
                chasing.ARRANGEMENTS_POINT,
                Partner,
                absent=Absence.REFUSED,
                asks=(
                    Ask("offered", when="page"),
                    Ask("late_days", when="save"),
                    Ask("agree", when="save", writes=True),
                    Ask("end", when="save", writes=True),
                    Ask("release", when="job", writes=True),
                ),
            ),
            ExtensionPoint(
                chasing.PEOPLE_POINT,
                Partner,
                # they are told, and read in the messages sent
                asks=(
                    Ask("parties", when="save", shown="asker:template_studio.messages"),
                ),
            ),
        ),
        "contributions": (
            *module.contributions,
            *(Contribution(NOTICE_DECLARATIONS_POINT, one) for one in NOTICES),
            *(Contribution(MESSAGE_TEXTS_POINT, one) for one in TEXTS),
        ),
        "jobs": (
            *module.jobs,
            JobSpec(
                code="chase_overdue",
                # at a day or more apart every run would find that nobody looked
                max_interval_seconds=43_200,
                handler="dotmac_collections.chasing_job:chase_overdue",
                plane=ModulePlane.TENANT,
                interval_seconds=900,
                mode="own_session",
                description="Open and close chasing cases, remind, warn, ask a stop.",
            ),
        ),
        "permissions": (*module.permissions, *_RIGHTS),
        "commands": (*module.commands, *_NAMES),
        "audit_actions": (*module.audit_actions, *_NAMES, CANCELLED_EVENT),
        "words": (
            *module.words,
            *audit_words({**_NAMES, CANCELLED_EVENT: "Arrangement cancelled"}),
            LocalizedText("payment_arrangement.lifecycle.defaulted", "Not kept"),
        ),
    },
)

__all__ = ["module_with_chasing"]
