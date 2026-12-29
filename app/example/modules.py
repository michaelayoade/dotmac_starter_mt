"""The modules the example company loads beside the reference assembly's own,
and the ones it cannot load."""

from __future__ import annotations

from typing import Any, Final
from uuid import UUID

# accounting that can take in another application's daily totals
import dotmac_staff_workspace
from dotmac_accounting.totals_flow import module_with_totals as accounting
from dotmac_ai_operations.manifest import module as ai_operations
from dotmac_analytics.manifest import module as analytics
from dotmac_application_directory.screens import module as application_directory
from dotmac_approvals.reminders import module_with_reminders as approvals
from dotmac_assets.reminders import module_with_reminders as assets
from dotmac_assets.tracking import module as assets_tracking
from dotmac_banking.statement_feed import module_connected as banking

# billing with accounts on the customer's page, invoices on a page and their PDFs
from dotmac_billing.papers import module_with_papers as billing
from dotmac_campaigns.manifest import module as campaigns
from dotmac_collections.chasing_screens import module_with_chasing as collections
from dotmac_commercial_agreements.screens import module as commercial_agreements
from dotmac_compliance_reporting.sending import (
    module_that_sends as compliance_reporting,
)
from dotmac_config_layers.manifest import module as config_layers
from dotmac_content.manifest import module as content
from dotmac_customers.manifest import module as customers
from dotmac_delivery_resend.manifest import module as delivery_resend
from dotmac_document_rendering.manifest import module as document_rendering
from dotmac_expenses.bank_pay import module_paid_by_bank
from dotmac_expenses.claim_feed import with_claims_paid_elsewhere
from dotmac_expenses.claim_files import with_received_claims
from dotmac_expenses.paid_notices import with_paid_notices
from dotmac_expenses.statement_import import with_card_statement_import
from dotmac_expenses.tax_link import with_tax_register
from dotmac_fiber_plant.manifest import module as fiber_plant
from dotmac_forms.manifest import module as forms
from dotmac_fulfillment.manifest import module as fulfillment
from dotmac_fx_policy.manifest import module as fx_policy
from dotmac_imports.manifest import module as imports

# the inbox with its website chat messages
from dotmac_inbox.integrator import with_channels
from dotmac_inbox.webchat.door import with_web_chat
from dotmac_inbox.webchat.notices import module_with_web_chat_mail
from dotmac_inbox_operations.screens.manifest import module as inbox_operations
from dotmac_integration.screens import module as integration
from dotmac_inventory.notices import module_with_notices as inventory
from dotmac_inventory.sold import bind_seller
from dotmac_inventory.store_request_feed import with_requests_to_another_store
from dotmac_inventory.store_request_taken_feed import with_requests_of_another_store
from dotmac_ipam.manifest import module as ipam
from dotmac_learning.manifest import module as learning
from dotmac_media_observations.manifest import module as media_observations

# money flows with payments through the providers the integrator connects,
# tells collections what is owed, on its way and arranged, and lists what
# waits for money on the billing account
from dotmac_money_flows.chasing_partner import module_with_chasing
from dotmac_money_flows.with_accounts import with_accounts_over
from dotmac_network_access.manifest import module as network_access
from dotmac_network_assurance.manifest import module as network_assurance
from dotmac_network_control.manifest import module as network_control
from dotmac_network_inventory.manifest import module as network_inventory
from dotmac_network_observability.manifest import module as network_observability
from dotmac_network_topology.manifest import module as network_topology
from dotmac_numbering.manifest import module as numbering
from dotmac_operational_escalations.manifest import module as operational_escalations
from dotmac_party.manifest import module as party
from dotmac_payables.contractor_feed import (
    with_contractor_answers,
    with_contractor_work,
)
from dotmac_payables.invoice_feed import with_contractor_invoice_answers
from dotmac_payables.invoice_files import with_contractor_invoices
from dotmac_payables.notices import module_with_notices as _payables
from dotmac_payables.supplier_feed import with_suppliers

# payments with its records on screen
from dotmac_payments.desk import module_with_desk as payments
from dotmac_payroll.bank import module as payroll_bank
from dotmac_payroll.documents import module as payroll_documents
from dotmac_payroll.manifest import module as payroll
from dotmac_payroll.payroll_days import module as payroll_people
from dotmac_payroll.payroll_final_papers import module as payroll_final_papers
from dotmac_payroll.payslip_mail import module as people_payslip_mail
from dotmac_people.approval_managers import module as people_managers
from dotmac_people.final_letters import module as people_final_letters
from dotmac_people.letters import module as people_letters
from dotmac_people.manifest import module as people
from dotmac_people.party_people import module as people_party
from dotmac_people.people_leaver import module as staff_people
from dotmac_performance.manifest import module as performance
from dotmac_pon_access.manifest import module as pon_access
from dotmac_positioning.manifest import module as positioning
from dotmac_procurement.papers import module as procurement
from dotmac_procurement.their_orders_composed import with_their_purchasing
from dotmac_projects.checklists import module as people_lists
from dotmac_projects.files import module as project_files
from dotmac_projects.notices import module_with_notices as projects
from dotmac_projects.project_composed import with_projects
from dotmac_publishing.manifest import module as publishing
from dotmac_qualification.manifest import module as qualification
from dotmac_referrals.manifest import module as referrals
from dotmac_remote_access.manifest import module as remote_access
from dotmac_reporting.sending import module_that_sends as reporting
from dotmac_reseller_management.manifest import module as reseller_management
from dotmac_response_obligations.manifest import module as response_obligations
from dotmac_sales.full import module as sales
from dotmac_sales.models import Lead, SalesOrder
from dotmac_service_access_policy.manifest import module as service_access_policy
from dotmac_service_changes.charged import module_with_fee
from dotmac_service_changes.notices import with_notices as changes_with_notices
from dotmac_services.manifest import module_with_starting
from dotmac_services.notices import with_notices as services_with_notices
from dotmac_staff_workspace.staff_feed.composed import with_staff
from dotmac_subscriptions.public_sheet import module as subscriptions_plan_sheet
from dotmac_subscriptions.with_notices import module_with_notices as subscriptions
from dotmac_support_flows.manifest import module as support_flows
from dotmac_surveys.screens.manifest import module as surveys
from dotmac_tax.manifest import module as tax
from dotmac_usage.manifest import module as usage
from dotmac_usage_rating.manifest import module as usage_rating
from dotmac_web_analytics.manifest import module as web_analytics
from dotmac_work_orders.notices import module_with_notices as work_orders
from dotmac_work_orders.their_work_composed import with_their_work
from dotmac_workflow_runtime.with_notices import (
    module_with_notices as workflow_runtime,
)
from dotmac_workforce.manifest import module as workforce

from app.example.figures_flow import with_other_figures
from app.example.stock_flow import with_other_stock

money_flows = with_accounts_over(module_with_chasing)

expenses = with_received_claims(
    with_claims_paid_elsewhere(
        with_card_statement_import(
            with_tax_register(with_paid_notices(module_paid_by_bank))
        )
    )
)

service_changes = changes_with_notices(module_with_fee)
services = services_with_notices(module_with_starting)
# another application's staff; closing on it is off until switched on. A name
# of its own: the set list makes each module again from the name that holds it
staff_workspace_fed = with_staff(dotmac_staff_workspace.module)


def _seller(db: Any, tenant_id: UUID, order_id: UUID) -> UUID | None:
    """Who sold an order: the owner of its lead."""
    order = db.get(SalesOrder, order_id)
    if order is None or order.tenant_id != tenant_id:
        return None
    lead = db.get(Lead, order.lead_id)
    return None if lead is None else lead.owner_id


bind_seller(_seller)

MODULES: Final = (
    accounting,
    ai_operations,
    analytics,
    application_directory,
    approvals,
    assets,
    banking,
    billing,
    campaigns,
    collections,
    commercial_agreements,
    with_other_figures(compliance_reporting),
    config_layers,
    content,
    customers,
    delivery_resend,
    document_rendering,
    expenses,
    fiber_plant,
    forms,
    fulfillment,
    fx_policy,
    imports,
    with_channels(with_web_chat(module_with_web_chat_mail)),
    inbox_operations,
    integration,
    with_requests_to_another_store(
        with_requests_of_another_store(with_other_stock(inventory))
    ),
    ipam,
    learning,
    media_observations,
    money_flows,
    network_access,
    network_assurance,
    network_control,
    network_inventory,
    network_observability,
    network_topology,
    numbering,
    operational_escalations,
    party,
    with_contractor_invoices(
        with_contractor_invoice_answers(
            with_contractor_answers(with_contractor_work(with_suppliers(_payables)))
        )
    ),
    payments,
    payroll,
    payroll_documents,
    payroll_bank,
    payroll_people,
    people_letters,
    people_final_letters,
    people_party,
    people_payslip_mail,
    payroll_final_papers,
    people,
    performance,
    people_lists,
    people_managers,
    pon_access,
    positioning,
    # vehicles' positions, read through the integrator's tracking connection
    assets_tracking,
    with_their_purchasing(procurement),
    with_projects(projects),
    project_files,
    publishing,
    qualification,
    referrals,
    remote_access,
    reporting,
    reseller_management,
    response_obligations,
    sales,
    service_access_policy,
    service_changes,
    services,
    staff_people,
    subscriptions,
    subscriptions_plan_sheet,
    support_flows,
    surveys,
    tax,
    usage,
    usage_rating,
    web_analytics,
    with_their_work(work_orders),
    workflow_runtime,
    workforce,
)

#: Planes of the modules that offer a choice: organisations only.
TENANT_ONLY: Final[tuple[str, ...]] = (
    "approvals",
    "billing",
    "collections",
    "subscriptions",
)

_VENDOR = (
    "vendor-only: the import contract 'The assembly must not install vendor-only "
    "modules' refuses it in `app`"
)

#: Left over, out of every app (owner, 28 December): the packages, their tables
#: and their upgrade steps stay.
_RETIRED = "retired: left over, composed by no app; tables and upgrade steps kept"

#: Module code to why it is not here.
NOT_LOADED: Final[dict[str, str]] = {
    "deployment_control": _VENDOR,
    "documents": _RETIRED,
    "entitlement_allocation": _VENDOR,
    "licensing": _VENDOR,
    "platform_health": _VENDOR,
    "release_catalog": _VENDOR,
    "service_orders": _RETIRED,
    "sites": _RETIRED,
    "support_access": _VENDOR,
}

__all__ = ["MODULES", "NOT_LOADED", "TENANT_ONLY"]
