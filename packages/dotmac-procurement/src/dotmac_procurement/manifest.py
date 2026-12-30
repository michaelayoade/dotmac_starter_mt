"""Installable declaration for the tenant procurement decision owner."""

from typing import Any

from dotmac_kernel.contributions import (
    Absence,
    Ask,
    Contribution,
    ExtensionPoint,
    LetsSee,
    Partner,
)
from dotmac_kernel.dataset_query import computed
from dotmac_kernel.doctype_resource import module_manifest, resource
from dotmac_kernel.jobs import JobSpec
from dotmac_kernel.lists import SUPPLIERS_SEE, FilterSpec
from dotmac_kernel.modules import LinkRef, ModulePlane, MoneyTable
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.portal_auth import shown_only_when
from dotmac_kernel.prerequisites import (
    MODULE_DATABASE_ROLES_V1,
    TENANT_SCOPE_CATALOG_V1,
)
from dotmac_kernel.record_actions import names_of
from dotmac_kernel.records import RecordButton, RelationSpec
from dotmac_kernel.report_declarations import REPORTS_POINT
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsGroup,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.viewer_rights import rights_where_installed
from dotmac_kernel.web_surfaces import INSTALLER, LocalizedText
from dotmac_kernel.wording import audit_words
from dotmac_party import CONTACT_ENDED_POINT, NAMES_POINT, Named

from dotmac_procurement import (
    capitalise,
    order_reports,
    order_share,
    unbilled,
    vendor_let_in,
)
from dotmac_procurement.costs import AcceptedWork
from dotmac_procurement.dues_point import CONTRACT_DUES, ContractDues
from dotmac_procurement.grounds import DOCUMENT_GROUND
from dotmac_procurement.models import (
    SCHEMA,
    TABLES,
    BidLine,
    BidSubmission,
    GoodsReceipt,
    GoodsReceiptLine,
    MaterialRelease,
    PurchaseOrder,
    PurchaseOrderChange,
    PurchaseOrderChangeLine,
    PurchaseOrderLine,
    PurchaseRequisition,
    PurchaseRequisitionLine,
    SourcingEvent,
    SourcingEventLine,
    SourcingInvitation,
    SupplierApproval,
    SupplierApprovalCategory,
    SupplierApprovalProof,
    SupplierContract,
    SupplierContractStatus,
    SupplierReturn,
    SupplierReturnLine,
    SupplierStop,
    VendorPerson,
)
from dotmac_procurement.month import MONTH_ITEMS, MONTH_UNBILLED
from dotmac_procurement.old_orders import (
    BEFORE_ASKS,
    FILE_NOTES,
    OLD_NUMBER_TAKEN,
    ORDER_TAKEN_BACK,
    check_old_number,
    open_rest,
)
from dotmac_procurement.portal_let_in import OutsideInstallers
from dotmac_procurement.return_followup import AFTER_RETURN
from dotmac_procurement.sections import (
    COMPARISON,
    SENT,
    STAKE,
    change_barred,
    change_why,
    invitation_barred,
    invitation_why,
    order_barred,
    order_why,
    quote_barred,
    quote_why,
    request_barred,
    request_why,
    requisition_barred,
    requisition_why,
    unsealed,
)
from dotmac_procurement.settings import (
    AREA,
    SPECS,
    SUPPLIER_SPECS,
)
from dotmac_procurement.store_buying import StoreBuying
from dotmac_procurement.supplier_rules import StoppedSupplier
from dotmac_procurement.vendor_people import MembersOn

#: Checks on whoever saves the page: changed with the settings area's own right.
_GUARDED = frozenset(
    [
        "ended_proof_ends_approval",
        "order_needs_approved_supplier",
        "order_over_contract_value",
    ]
)

#: The acts a setting checks (`SettingsField.checks`); ``()``: a working choice.
_SETTING_CHECKS: dict[str, tuple[tuple[str, ...], ...]] = {
    "ended_proof_ends_approval": (("procurement.purchase_order.approve",),),
    "order_needs_approved_supplier": (("procurement.purchase_order.approve",),),
    "order_over_contract_value": (("procurement.purchase_order.approve",),),
    "over_receipt_percent": (("procurement.goods_receipt.accept",),),
    "quote_over_estimate_percent": (("procurement.vendor_quote.choose",),),
    "quotes_sealed_until_closing": (("procurement.vendor_quote.read",),),
    "return_needs_approval": (("procurement.supplier_return.send",),),
    "supplier_proof_kinds": (),
    "supplier_approval_reminder_days": (),
    "supplier_contract_reminder_days": (),
    "order_file_received_before": (),
    "asset_lines": (),
    "low_stock_order_percent": (),
}

_COMMANDS = (
    *names_of("procurement", PurchaseRequisition),
    *names_of("procurement", PurchaseOrder),
    *names_of("procurement", GoodsReceipt),
    *names_of("procurement", PurchaseOrderChange),
    *names_of("procurement", SupplierReturn),
    *names_of("procurement", SourcingEvent),
    *names_of("procurement", SourcingInvitation),
    *names_of("procurement", BidSubmission),
    *names_of("procurement", VendorPerson),
    *names_of("procurement", MaterialRelease),
    *names_of("procurement", SupplierApproval),
    *names_of("procurement", SupplierContract),
)


#: Written by commands of this module, in the order they are locked.
_ROAD = {
    "purchase_requisitions": "money",
    "purchase_requisition_lines": "money",
    "sourcing_events": "money",
    "sourcing_event_lines": "money",
    "sourcing_invitations": "money",
    "bid_submissions": "money",
    "bid_lines": "money",
    "bid_evaluations": "money",
    "vendor_people": "money",
    "material_releases": "log",
    "supplier_approvals": "log",
    "supplier_approval_proofs": "log",
    "supplier_approval_categories": "log",
    "supplier_contracts": "money",
    "purchase_orders": "money",
    "purchase_order_lines": "money",
    "purchase_order_changes": "money",
    "goods_receipts": "quantity",
    "supplier_returns": "quantity",
    "receipt_observations": "log",
    "procurement_evidence": "log",
}
#: A command writes these beside the records themselves; nothing forbids the
#: rest of the module's writers yet.
_WRITERS = ("forms", "services")


#: Tables without an amount that no command writes.
_NO_AMOUNT = {
    "order_shares": "what another application may read of an order; no amount",
    "their_orders": "a purchase another application sent; no amount",
}


def _table(name: str) -> MoneyTable:
    if name in _NO_AMOUNT:
        return MoneyTable(name, "reference", reason=_NO_AMOUNT[name], kind="reference")
    if name in _ROAD:
        return MoneyTable(name, "open", writers=_WRITERS, kind=_ROAD[name])
    return MoneyTable(
        name, "reference", reason="no command writes it", kind="reference"
    )


def _words(name: str, text: str) -> LocalizedText:
    return LocalizedText(f"procurement.{name}", text)


_SETTINGS_WORDS = (
    _words("page_receiving", "Receiving goods"),
    _words("section_receiving", "Receiving"),
    _words("group_purchasing", "Purchasing"),
    *(_words(f"field_{AREA}_{s.key}", s.label or s.key) for s in SPECS),
    _words("page_suppliers", "Suppliers"),
    _words("section_suppliers", "Suppliers"),
    *(_words(f"field_{AREA}_{s.key}", s.label or s.key) for s, _ in SUPPLIER_SPECS),
)
_PERMISSION = "procurement.goods_receipt.change"
_SUPPLIERS = "procurement.supplier_approval.approve"

_SEALED = "procurement.vendor_quote.read_sealed"
_PEOPLE = "procurement.vendor_person.change"


def _still_out(*asked: Any) -> Any:
    # reads the models, which import this file
    from dotmac_procurement.dues import still_out_column

    return still_out_column(*asked)


def _given(code: str, description: str) -> PermissionSpec:
    return PermissionSpec(
        code=code, description=description, default_roles=(code,), sensitive=True
    )


def _budget(name: str) -> Any:
    # the answers read the models and ports, which import this file
    def answer(*asked: Any) -> Any:
        from dotmac_procurement import budget

        return getattr(budget, name)(*asked)

    return answer


_BY_SUPPLIER = FilterSpec(
    "supplier", _words("filter_supplier", "Supplier"), record="party"
)


def _suppliers(name: str) -> Any:
    def answer(*asked: Any) -> Any:
        from dotmac_procurement import suppliers

        return getattr(suppliers, name)(*asked)

    return answer


def resources(
    *, order_actions: tuple[Any, ...] = (), order_computed: tuple[Any, ...] = ()
) -> tuple[Any, ...]:
    """Purchasing's records. A composition that does more with an order (sending
    it, say) gives that here."""
    return (
        resource(
            PurchaseRequisition,
            barred=requisition_barred,
            barred_why=requisition_why,
            lines=(resource(PurchaseRequisitionLine),),
            filter_words=(
                FilterSpec(
                    "material_request_id",
                    _words("filter_material", "Material request"),
                    common=False,
                    record="material_request",
                ),
                FilterSpec(
                    "stock_level_id",
                    _words("filter_level", "Low stock"),
                    common=False,
                    record="stock_level",
                ),
            ),
            computed=(computed("budget", "Budget", _budget("request_column")),),
        ),
        resource(
            PurchaseOrder,
            lines=(resource(PurchaseOrderLine, file_asks=BEFORE_ASKS),),
            whole_file=open_rest,
            file_notes=FILE_NOTES,
            taken_back=ORDER_TAKEN_BACK,
            check=check_old_number,
            refusals=(OLD_NUMBER_TAKEN,),
            barred=order_barred,
            barred_why=order_why,
            filter_words=(
                FilterSpec(
                    "source_requisition_id",
                    _words("filter_request", "Purchase request"),
                    common=False,
                    record="purchase_request",
                ),
                FilterSpec(
                    "contract_id",
                    _words("filter_contract", "Contract"),
                    common=False,
                    record="supplier_contract",
                ),
            ),
            actions=order_actions,
            computed=(
                computed("budget", "Budget", _budget("order_column")),
                computed(
                    "supplier_approval",
                    "Supplier approval",
                    _suppliers("order_approval_column"),
                    permission="procurement.purchase_order.read",
                ),
                *order_computed,
            ),
        ),
        resource(
            GoodsReceipt,
            asks_rights=rights_where_installed("assets.asset.cost"),
            lines=(resource(GoodsReceiptLine),),
            filter_words=(
                FilterSpec(
                    "purchase_order",
                    _words("filter_order", "Purchase order"),
                    common=False,
                    record="purchase_order",
                ),
            ),
        ),
        resource(
            PurchaseOrderChange,
            lines=(resource(PurchaseOrderChangeLine),),
            barred=change_barred,
            barred_why=change_why,
        ),
        resource(
            SupplierReturn,
            asks_rights=rights_where_installed("assets.asset.cost"),
            lines=(resource(SupplierReturnLine),),
            sections=(AFTER_RETURN,),
        ),
        resource(SupplierStop),
        resource(
            SupplierApproval,
            filter_words=(_BY_SUPPLIER,),
            lines=(
                resource(SupplierApprovalCategory),
                resource(SupplierApprovalProof),
            ),
            computed=(computed("proofs", "Proofs", _suppliers("proofs_column")),),
        ),
        resource(
            SupplierContract,
            filter_words=(
                _BY_SUPPLIER,
                FilterSpec(
                    "quote_request",
                    _words("filter_quote_request", "Quote request"),
                    common=False,
                    record="quote_request",
                ),
            ),
            computed=(
                computed("run_out", "Time", _suppliers("run_out_column")),
                computed("still_out", "Has to come back", _still_out),
                # order totals: for who may read orders
                computed(
                    "ordered",
                    "Ordered",
                    _suppliers("ordered_column"),
                    permission="procurement.purchase_order.read",
                ),
                computed(
                    "open_orders",
                    "Open orders",
                    _suppliers("open_orders_column"),
                    permission="procurement.purchase_order.read",
                ),
            ),
        ),
        resource(
            SourcingEvent,
            lines=(resource(SourcingEventLine),),
            filter_words=(
                FilterSpec(
                    "source_requisition_id",
                    _words("filter_request", "Purchase request"),
                    common=False,
                    record="purchase_request",
                ),
            ),
            sections=(COMPARISON, SENT),
            barred=request_barred,
            barred_why=request_why,
        ),
        resource(
            SourcingInvitation,
            barred=invitation_barred,
            barred_why=invitation_why,
        ),
        resource(
            BidSubmission,
            lines=(resource(BidLine),),
            sees_all=_SEALED,
            own=unsealed,
            barred=quote_barred,
            barred_why=quote_why,
        ),
        resource(VendorPerson, actions=(vendor_let_in.INVITE, vendor_let_in.TAKE_BACK)),
        # no column is asked, so no form makes one: the order's action does
        resource(MaterialRelease, changes=False),
    )


#: A contractor is chosen by name (a project's box): the supplier of a running
#: contract, and nothing of them but the name. Run out or not begun: not offered.
SUPPLIER_NAMES = Named(
    code="procurement.suppliers",
    schema=SCHEMA,
    table="supplier_contracts",
    party_column="supplier",
    state_column="status",
    ended=tuple(
        status.value
        for status in SupplierContractStatus
        if status is not SupplierContractStatus.ACTIVE
    ),
    first_day_column="starts_on",
    last_day_column="ends_on",
    read_right="procurement.supplier_contract.read",
)

DECLARED: dict[str, Any] = {
    "permissions": (
        PermissionSpec(
            code=order_share.READ_SCOPE,
            description="Read the list of purchase orders another application reads.",
            default_roles=("admin",),
        ),
        # a vendor's own step; no staff role takes it
        _given(
            "procurement.quote_invitation.start_quote",
            "Prepare a quote as the vendor's person.",
        ),
        # nobody holds either until an administrator gives it
        _given(_SEALED, "See quotes while their request still keeps them closed."),
        _given(_PEOPLE, "Say who belongs to which vendor, and end it."),
        _given(
            "procurement.vendor_person.sign_in",
            "Give a vendor's person a sign-in to the supplier portal.",
        ),
        _given(
            "procurement.purchase_order.ask_release",
            "Ask for material as the vendor's person.",
        ),
        _given(
            "procurement.purchase_order.hand_in_invoice",
            "Hand in an invoice as the vendor's person.",
        ),
        _given(
            "procurement.purchase_order.ask_advance",
            "Ask an advance as the vendor's person.",
        ),
    ),
    "code": "procurement",
    "version": "0.1.0a1",
    "core": False,
    "short_code": "procurement",
    "migration_prefix": "pc",
    "migration_branch": "procurement",
    "tables": TABLES,
    "lock_order": tuple(_ROAD),
    "record_buttons": tuple(
        RecordButton(
            key=key,
            label=_words(key, label),
            of=of,
            list_code=list_code,
            action="create",
            filter=field,
        )
        for key, label, of, list_code, field in (
            (
                "buy_low",
                "Buy",
                "stock_level",
                "procurement.purchase_request",
                "stock_level_id",
            ),
            (
                "make_order",
                "Make an order",
                "purchase_request",
                "procurement.purchase_order",
                "source_requisition_id",
            ),
            (
                "ask_quotes",
                "Ask for quotes",
                "purchase_request",
                "procurement.quote_request",
                "source_requisition_id",
            ),
            (
                "receive",
                "Receive",
                "purchase_order",
                "procurement.goods_receipt",
                "purchase_order",
            ),
        )
    ),
    "relations": tuple(
        RelationSpec(
            key=key,
            label=_words(key, label),
            of=of,
            list_code=list_code,
            filter=field,
        )
        for key, label, of, list_code, field in (
            (
                "requests_of_level",
                "Purchase requests",
                "stock_level",
                "procurement.purchase_request",
                "stock_level_id",
            ),
            (
                "bought_for",
                "Purchase requests",
                "material_request",
                "procurement.purchase_request",
                "material_request_id",
            ),
            (
                "orders_of_request",
                "Purchase orders",
                "purchase_request",
                "procurement.purchase_order",
                "source_requisition_id",
            ),
            (
                "quotes_of_request",
                "Quote requests",
                "purchase_request",
                "procurement.quote_request",
                "source_requisition_id",
            ),
            (
                "receipts_of_order",
                "Goods receipts",
                "purchase_order",
                "procurement.goods_receipt",
                "purchase_order",
            ),
            (
                "supplier_approvals",
                "Supplier approvals",
                "party",
                "procurement.supplier_approval",
                "supplier",
            ),
            (
                "supplier_contracts",
                "Supplier contracts",
                "party",
                "procurement.supplier_contract",
                "supplier",
            ),
            (
                "contracts_of_quote_request",
                "Supplier contracts",
                "quote_request",
                "procurement.supplier_contract",
                "quote_request",
            ),
            (
                "orders_of_contract",
                "Purchase orders",
                "supplier_contract",
                "procurement.purchase_order",
                "contract_id",
            ),
        )
    ),
    "money_tables": tuple(_table(name) for name in TABLES),
    "api_routers": (order_share.router,),
    "jobs": (
        JobSpec(
            code="order_share",
            handler="dotmac_procurement.order_share:job",
            plane=ModulePlane.TENANT,
            interval_seconds=900,
            description="Keep the purchase order list other applications read.",
        ),
    ),
    "platform_tables": (),
    # what lets a delivery and a return move their own goods
    "command_grounds": (DOCUMENT_GROUND,),
    "requires": (TENANT_SCOPE_CATALOG_V1.name, MODULE_DATABASE_ROLES_V1.name),
    "links": (
        LinkRef(
            "dotmac_procurement.approvals_link:module", ("procurement", "approvals")
        ),
        LinkRef(
            "dotmac_procurement.order_told_link:module", ("procurement", "integration")
        ),
    ),
    # the supplier is a person or company of the party directory
    "dependencies": ("party",),
    # stock: receipts and returns move it where it is installed
    "works_with": (
        "accounting",
        "assets",
        "inventory",
        "payables",
        "projects",
        "reporting",
        # a contractor who may be planned a visit
        "work_orders",
    ),
    "contributions": (
        Contribution("projects.costs", Partner("procurement", AcceptedWork())),
        # a draft request for what another application asked the store to buy
        Contribution(
            "inventory.purchase_drafts",
            Partner("procurement", StoreBuying()),
            lets_see=LetsSee(
                (
                    "procurement.purchase_request.requisition_number",
                    "procurement.purchase_request.status",
                    "procurement.purchase_order.expected_delivery_date",
                    "procurement.purchase_order_line.quantity_received",
                ),
                "The store answers the application that asked with where the "
                "buying stands.",
                kept=True,
            ),
        ),
        Contribution(
            "projects.contractor_bar", Partner("procurement", StoppedSupplier())
        ),
        Contribution(
            "work_orders.outside_installers",
            Partner("procurement", OutsideInstallers()),
            # names only, and three short reasons: no contract, number, amount
            # or address
            lets_see=LetsSee(
                (
                    "procurement.vendor_person.person_id",
                    "procurement.vendor_person.supplier_id",
                    "procurement.supplier_contract.supplier",
                ),
                "Whoever plans a visit sees which contractor may do it, and of "
                "which supplier.",
            ),
        ),
        Contribution("accounting.month_open_items", MONTH_ITEMS),
        Contribution("payables.supplier_members", Partner("procurement", MembersOn())),
        Contribution(CONTACT_ENDED_POINT, vendor_let_in.CONTACT_ENDED),
        Contribution(NAMES_POINT, SUPPLIER_NAMES),
        *(
            Contribution(REPORTS_POINT, r)
            for r in (*order_reports.REPORTS, *unbilled.REPORTS)
        ),
    ),
    "datasets": (*order_reports.DATASETS, unbilled.DATASET),
    "extension_points": (
        ExtensionPoint(
            CONTRACT_DUES,
            ContractDues,
            asks=(Ask("owing", when="page"),),
            names={"permission": "right"},
        ),
        ExtensionPoint(
            capitalise.POINT,
            Partner,
            asks=(
                Ask("made", when="save"),
                Ask("serials", when="save"),
                Ask("why_not", when="save"),
                Ask("make", when="save", writes=True),
                Ask("withdraw", when="save", writes=True),
            ),
        ),
        ExtensionPoint(
            unbilled.POINT,
            Partner,
            absent=Absence.LEFT_OUT,
            asks=(
                Ask("orders", when="save"),
                Ask("billed", when="save"),
                Ask("suppliers_of", when="save"),
                Ask("accounts_of", when="save"),
                Ask("price_left", when="save"),
                Ask("account", when="save"),
                Ask("causes", when="save"),
                Ask("entries", when="save"),
                Ask("same_type", when="save"),
                Ask("exchange_account", when="save"),
            ),
            shown_by="procurement.received_not_billed",
        ),
    ),
    "commands": _COMMANDS,
    "audit_actions": (*_COMMANDS, "procurement.vendor_person.let_in"),
    "setting_domains": (AREA,),
    "settings_pages": (
        SettingsPageSpec(
            code="procurement.receiving",
            title=_words("page_receiving", "Receiving goods"),
            group="purchasing",
            order=10,
            fields=(
                *(
                    SettingsField(
                        AREA,
                        s.key,
                        "switch" if s.value_type == "boolean" else "number",
                        section="receiving",
                        guards=s.key
                        in ("over_receipt_percent", "quotes_sealed_until_closing"),
                        checks=_SETTING_CHECKS.get(s.key),
                    )
                    for s in SPECS
                ),
                SettingsField(
                    AREA,
                    MONTH_UNBILLED.key,
                    "choice",
                    section="receiving",
                    checks=(("procurement.goods_receipt.make_bill",),),
                    guards=True,
                ),
                SettingsField(
                    "lists",
                    SUPPLIERS_SEE.key,
                    "switch",
                    section="receiving",
                    checks=(),
                ),
            ),
            sections=(
                SettingsSection("receiving", _words("section_receiving", "Receiving")),
            ),
            search=("goods", "receipt", "purchase"),
            read=_PERMISSION,
            manage=_PERMISSION,
        ),
        SettingsPageSpec(
            code="procurement.suppliers",
            title=_words("page_suppliers", "Suppliers"),
            group="purchasing",
            order=20,
            fields=tuple(
                SettingsField(
                    AREA,
                    spec.key,
                    widget,
                    section="suppliers",
                    checks=_SETTING_CHECKS.get(spec.key),
                    guards=spec.key in _GUARDED,
                )
                for spec, widget in SUPPLIER_SPECS
            ),
            sections=(
                SettingsSection("suppliers", _words("section_suppliers", "Suppliers")),
            ),
            search=("supplier", "approval", "contract"),
            # the rule at ordering is set by who approves suppliers
            read=_SUPPLIERS,
            manage=_SUPPLIERS,
        ),
    ),
    "settings_groups": (
        SettingsGroup("purchasing", _words("group_purchasing", "Purchasing"), order=60),
    ),
    "words": (
        *_SETTINGS_WORDS,
        STAKE,
        *audit_words(
            {
                "procurement.vendor_person.let_in": "Vendor's person let in",
                "procurement.purchase_request.submit": "Request submitted",
                "procurement.purchase_request.authorize_budget": "Budget authorised",
                "procurement.purchase_request.approve": "Request approved",
                "procurement.purchase_request.send_back": "Request sent back",
                "procurement.purchase_request.reject": "Request rejected",
                "procurement.purchase_request.cancel": "Request cancelled",
                "procurement.purchase_request.source": "Request being sourced",
                "procurement.purchase_request.reopen": "Request open again",
                "procurement.purchase_order.submit": "Order submitted",
                "procurement.purchase_order.approve": "Order approved",
                "procurement.purchase_order.send_back": "Order sent back",
                "procurement.purchase_order.cancel": "Order cancelled",
                "procurement.purchase_order.close": "Order closed",
                "procurement.purchase_order.make_bill": "Bill made from order",
                "procurement.goods_receipt.make_bill": "Bill made from receipt",
                "procurement.goods_receipt.accept": "Goods accepted",
                "procurement.goods_receipt.cancel": "Goods receipt cancelled",
                "procurement.goods_receipt.reverse": "Goods receipt reversed",
                "procurement.purchase_order_change.submit": "Change order submitted",
                "procurement.purchase_order_change.approve": "Change order approved",
                "procurement.purchase_order_change.refuse": "Change order refused",
                "procurement.supplier_return.approve": "Return approved",
                "procurement.supplier_return.send": "Goods sent back",
                "procurement.supplier_return.cancel": "Return cancelled",
                "procurement.supplier_return.reverse": "Return reversed",
                "procurement.supplier_approval.approve": "Supplier approved",
                "procurement.supplier_approval.refuse": "Supplier approval refused",
                "procurement.supplier_approval.withdraw": "Approval withdrawn",
                "procurement.supplier_approval.add_proof": "Proof added",
                "procurement.supplier_contract.activate": "Contract activated",
                "procurement.supplier_contract.complete": "Contract completed",
                "procurement.supplier_contract.end_early": "Contract ended early",
            }
        ),
    ),
}

# what a supplier's person reads here, only where the company says so
shown_only_when("procurement", INSTALLER, SUPPLIERS_SEE)

module = module_manifest(*resources(), **DECLARED)

__all__ = ["DECLARED", "module", "resources"]
