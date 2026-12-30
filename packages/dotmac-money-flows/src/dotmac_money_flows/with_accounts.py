"""Money flows where billing accounts are records of their own, linked to
customers: "Waiting for money" is a list, on the account's page and in the
customer's portal, in the same words and with its total.

For an application that composes billing and customers; it uses
``module_with_accounts`` in place of ``module``.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Final

from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Use,
    action,
    amount,
    choice,
    currency,
    day,
    existing,
    kind,
    lets_go,
    moment,
    reference,
    removed_only,
    shown_to,
    steps,
    text,
)
from dotmac_kernel.doctype_resource import module_manifest, resource
from dotmac_kernel.jobs import TaskSpec
from dotmac_kernel.lists import FilterSpec, figure
from dotmac_kernel.modules import ModuleManifest, MoneyTable, OpenWork
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.record_actions import Step, actions_of, carried_by
from dotmac_kernel.records import RecordButton, RelationSpec
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.web_surfaces import CUSTOMER, LocalizedText
from dotmac_kernel.wording import audit_words

from dotmac_money_flows import (
    arrangement_portal,
    arrangement_records,
    arrangement_screens,
    bank_money,
    pay_back,
    stop_asking,
)
from dotmac_money_flows.manifest import DECLARED, RESOURCES, module
from dotmac_money_flows.waiting_money import MoneyWaiting, WaitingState

#: A right of its own: the data takes its name from it.
READ: Final = "money_flows.waiting_for_money.read"
#: Stop asking for a waiting charge.
CHANGE: Final = "money_flows.waiting_for_money.change"
_SHOWN = Use.LIST | Use.PAGE | Use.FILE
_SAID = ("description", "from_day", "to_day", "amount", "currency", "since")


def _word(key: str, english: str) -> LocalizedText:
    return LocalizedText(f"money_flows.waiting_for_money.{key}", english)


existing(
    MoneyWaiting,
    kind(
        "money_waiting",
        "Charge waiting for money",
        plural="Waiting for money",
        no_own_fields="money on its way",
        read=READ,
        change=CHANGE,
        lifecycle=steps(
            "status",
            start="waiting",
            actions=(
                lets_go(
                    action(
                        "stop_asking",
                        "Stop asking",
                        right=CHANGE,
                        from_states=("waiting",),
                        to="stopping",
                        reason=True,
                        undone_by=(
                            "can't be undone, because the pending charge is withdrawn; "
                            "nothing was owed"
                        ),
                        warns=(
                            "Nothing more is asked for these days. Nothing was owed. "
                            "Money set aside for it becomes unused money on the "
                            "account again. Asking for them again is an ordinary "
                            "new invoice."
                        ),
                    )
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="description",
        shown=(
            shown_to(
                CUSTOMER,
                fields=_SAID,
                account="customer_id",
                area="money",
                own_only="whether somebody who helps sees it is not decided",
            ),
        ),
        ends=removed_only("once its charge no longer waits"),
    ),
    status=choice("Status", WaitingState, uses=Use.PAGE),
    billing_account_id=reference(
        "Billing account",
        why="Billing's account; money-flows holds no key into billing.",
        uses=_SHOWN | Use.FILTER,
    ),
    description=text("What", 255, uses=_SHOWN | Use.SEARCH),
    from_day=day("From", uses=_SHOWN),
    to_day=day("To", uses=_SHOWN),
    amount=amount("Amount", currency="currency", uses=_SHOWN),
    currency=currency("Currency", uses=_SHOWN),
    since=moment("Waiting since", uses=_SHOWN | Use.SORT),
)

WAITING_FOR_MONEY = resource(
    MoneyWaiting,
    changes=False,
    filter_words=(
        FilterSpec(
            "billing_account_id",
            _word("filter.account", "Billing account"),
            common=False,
            record="billing_account",
        ),
    ),
    cards=(figure(label=_word("total", "Total waiting for money"), total="amount"),),
)

_declared = dict(DECLARED)
_declared["tasks"] = (
    *DECLARED.get("tasks", ()),
    TaskSpec(
        code="stop_asking",
        handler="dotmac_money_flows.stop_asking:stop_asking",
        args_model=stop_asking.StopArgs,
        safe_to_repeat=True,  # only a pending charge is withdrawn
        permissions=(
            "billing.funding.release",
            "billing.goodwill.release_set_aside",
        ),
        description="Stop asking for one waiting charge.",
    ),
)
_declared["permissions"] = (
    *DECLARED["permissions"],
    PermissionSpec(READ, "See what waits for money.", default_roles=("admin",)),
    PermissionSpec(
        CHANGE, "Change what waits for money.", default_roles=("admin",), opens=(READ,)
    ),
)
_declared["relations"] = (
    *DECLARED.get("relations", ()),
    RelationSpec(
        key="waiting_for_money",
        label=_word("of_account", "Waiting for money"),
        of="billing_account",
        list_code=WAITING_FOR_MONEY.kind.declared.spec.code,
        filter="billing_account_id",
        columns=("from_day", "to_day", "amount", "since"),
    ),
    RelationSpec(
        key="credit_pay_backs",
        label=_word("pay_backs_of_account", "Credit to pay back"),
        of="billing_account",
        list_code=pay_back.PAY_BACKS.kind.declared.spec.code,
        filter="billing_account_id",
        columns=("amount", "asked_at", "sent_on", "cancelled_at"),
    ),
)

# Paying credit back: the requests, their settings and what they tell others.
_SETTINGS_RIGHT: Final = "money_flows.pay_back.settings"
_declared["asks"] = (
    *DECLARED["asks"],
    "billing.pay_back.ask",
    "billing.pay_back.paid",
    "billing.pay_back.returned",
    "billing.pay_back.cancel",
)
_declared["permissions"] = (
    *_declared["permissions"],
    PermissionSpec(
        _SETTINGS_RIGHT,
        "Change how credit is paid back.",
        held_by_nobody=True,
    ),
    # held by nobody until given
    PermissionSpec(
        pay_back.READ,
        "See requests to pay credit back.",
        held_by_nobody=True,
    ),
    PermissionSpec(
        pay_back.CHANGE,
        "Change requests to pay credit back.",
        held_by_nobody=True,
    ),
)
pay_back.offer_settings()
_declared["settings_pages"] = (
    *DECLARED.get("settings_pages", ()),
    SettingsPageSpec(
        code="money_flows.pay_back",
        title=_word("pay_back.title", "Paying credit back"),
        group="billing",
        fields=pay_back.SETTINGS_FIELDS,
        sections=(
            SettingsSection("pay_back", _word("pay_back.section", "Paying back")),
        ),
        read=_SETTINGS_RIGHT,
        manage=_SETTINGS_RIGHT,
    ),
)
_declared["contributions"] = (*DECLARED["contributions"], *pay_back.CONTRIBUTED)

# A bank line given to a customer (`bank_money`), where banking is composed too.
# A customer's request is linked to their account (billing's customers are
# composed wherever this variant is).
_declared["dependencies"] = (*DECLARED["dependencies"], "customers")
_declared["tables"] = (*DECLARED["tables"], *bank_money.TABLES)
_declared["still_open"] = (
    *DECLARED["still_open"],
    OpenWork(
        "bank_receipts",
        "status = 'draft'",
        "money at the bank not matched; ended by matching it",
    ),
)
# they hold money: stated here, or the framework takes them for plain records
_declared["money_tables"] = (
    *DECLARED["money_tables"],
    *(
        MoneyTable(name, "open", writers=("dotmac_money_flows",), kind="money")
        for name in bank_money.TABLES
    ),
)
_declared["lock_order"] = (*DECLARED["lock_order"], *bank_money.TABLES)
_ASK_WORDS = {
    f"money_flows.arrangement_ask.{code}": f"{said}: Arrangement request"
    for code, said in (
        ("agree", "Agree"),
        ("refuse", "Refuse"),
        ("withdraw", "Withdraw"),
    )
}
_pressed = (bank_money.MATCH, bank_money.UNDO, *_ASK_WORDS)
_declared["words"] = (*_declared.get("words", ()), *audit_words(_ASK_WORDS))
_declared["commands"] = (*DECLARED.get("commands", ()), *_pressed)
_declared["audit_actions"] = (*DECLARED.get("audit_actions", ()), *_pressed)
_declared["asks"] = (
    *_declared["asks"],
    "billing.payment.bounce",
    "banking.observation.record",
    "banking.observation.withdraw",
    "banking.match.accept",
    "banking.bank_match.undo",
)
_declared["permissions"] = (
    *_declared["permissions"],
    PermissionSpec(
        bank_money.READ,
        "See money from the bank given to customers.",
        default_roles=("admin",),
    ),
    PermissionSpec(
        bank_money.CHANGE,
        "Give a bank line to a customer and undo it.",
        default_roles=("admin",),
        opens=(bank_money.READ,),
    ),
)
_declared["relations"] = (
    *_declared["relations"],
    RelationSpec(
        key="customer_money",
        label=_word("customer_money_given", "Given to customers"),
        of="bank_statement_line",
        list_code=bank_money.RECEIPTS.kind.declared.spec.code,
        filter="statement_line_id",
    ),
)
_declared["record_buttons"] = (
    *DECLARED.get("record_buttons", ()),
    RecordButton(
        key="customer_money",
        label=_word("customer_money", "Give to a customer"),
        of="bank_statement_line",
        list_code=bank_money.RECEIPTS.kind.declared.spec.code,
        action="create",
        filter="statement_line_id",
        when=bank_money.line_is_open,
    ),
)

# Customers ask for and see payment arrangements in their portal.
_declared["tables"] = (*_declared["tables"], *arrangement_records.TABLES)
# A request has steps that commands run: stated, or the framework takes it for a
# plain record that no command may write.
_declared["money_tables"] = (
    *_declared["money_tables"],
    MoneyTable(
        "arrangement_asks", "open", writers=("dotmac_money_flows",), kind="money"
    ),
)
_declared["lock_order"] = (*_declared["lock_order"], "arrangement_asks")
_declared["permissions"] = (
    *_declared["permissions"],
    PermissionSpec(
        arrangement_records.DECIDE,
        "Agree or refuse a customer's request for a payment arrangement.",
        default_roles=("admin",),
    ),
    PermissionSpec(
        arrangement_screens.READ,
        "See customers' requests for payment arrangements.",
        default_roles=("admin",),
    ),
    PermissionSpec(
        arrangement_screens.SEEN_READ,
        "See payment arrangements as customers see them.",
        default_roles=("admin",),
    ),
)
#: The acts each of these settings checks (`SettingsField.checks`); ``()``: a
#: working choice. A key not named here has not been judged, and is reported.
_SETTING_CHECKS: dict[str, tuple[tuple[str, ...], ...]] = {
    "arrangement_portal": (),
    "arrangement_portal_max_parts": (),
    "arrangement_portal_part_days": (),
    "arrangement_portal_first_days": (),
}

arrangement_records.offer_settings()
_declared["settings_pages"] = (
    *_declared["settings_pages"],
    SettingsPageSpec(
        code="money_flows.arrangement_portal",
        title=_word("arrangement_portal.title", "Arrangements in the portal"),
        group="billing",
        fields=tuple(
            SettingsField(
                "money_flows",
                spec.key,
                "switch" if spec.key == arrangement_records.PORTAL.key else "number",
                section="arrangement_portal",
                checks=_SETTING_CHECKS.get(spec.key),
            )
            for spec in arrangement_records.SPECS
        ),
        sections=(
            SettingsSection(
                "arrangement_portal",
                _word("arrangement_portal.section", "What customers may ask"),
            ),
        ),
        read=_SETTINGS_RIGHT,
        manage=_SETTINGS_RIGHT,
    ),
)

module_with_accounts: ModuleManifest = module_manifest(
    *RESOURCES,
    WAITING_FOR_MONEY,
    pay_back.PAY_BACKS,
    bank_money.RECEIPTS,
    bank_money.RECEIPT_PARTS,
    arrangement_screens.ASKS,
    arrangement_screens.SEEN,
    **_declared,
)

actions_of(arrangement_records.ArrangementAsk, module=module_with_accounts, steps={})
for _name, _run, _audiences in (
    ("agree", arrangement_portal.agree, ()),
    ("refuse", arrangement_portal.refuse, ()),
    ("withdraw", arrangement_portal.withdraw, (CUSTOMER,)),
):
    carried_by(
        arrangement_records.ArrangementAsk,
        _name,
        _run,
        inside=True,
        moves_value=False,
        audiences=_audiences,
    )

actions_of(bank_money.BankReceipt, module=module_with_accounts, steps=bank_money.STEPS)
carried_by(
    bank_money.BankReceipt, "match", bank_money.match, inside=True, moves_value=True
)
carried_by(
    bank_money.BankReceipt, "undo", bank_money.undo, inside=True, moves_value=True
)

actions_of(
    MoneyWaiting,
    module=module_with_accounts,
    steps={"stop_asking": Step(rule=stop_asking.press)},
)


def with_accounts_over(composed: ModuleManifest) -> ModuleManifest:
    """``module_with_accounts`` with what ``composed``, a variant of ``module``
    such as ``module_with_chasing``, adds to it."""

    def both(name: str) -> tuple[Any, ...]:
        plain = getattr(module, name)
        added = (x for x in getattr(composed, name) if x not in plain)
        return (*getattr(module_with_accounts, name), *added)

    return replace(
        module_with_accounts,
        dependencies=both("dependencies"),
        works_with=tuple(
            code for code in both("works_with") if code not in both("dependencies")
        ),
        permissions=both("permissions"),
        settings_pages=both("settings_pages"),
        contributions=both("contributions"),
        jobs=both("jobs"),
        tasks=both("tasks"),
        link_purposes=both("link_purposes"),
        settings_exempt=tuple(
            entry
            for entry in module_with_accounts.settings_exempt
            if entry in composed.settings_exempt
        ),
    )


__all__ = ["WAITING_FOR_MONEY", "module_with_accounts", "with_accounts_over"]
