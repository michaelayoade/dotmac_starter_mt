"""The shipped pack reads, and holds to its own rules on paper. Against the
composed app it is the load check that places it."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from dotmac_banking.manifest import module as banking
from dotmac_kernel.datasets import ColumnType
from dotmac_kernel.doctype import kind_permissions
from dotmac_kernel.permissions import PermissionCatalogue, PermissionSpec
from dotmac_kernel.role_pack import place, with_opened
from dotmac_network_access.manifest import module as network_access
from dotmac_payables.manifest import module as payables
from dotmac_staff_workspace.access.web import _offered
from dotmac_staff_workspace.packs import standard_pack


def test_the_shipped_pack_has_staff_and_twenty_roles() -> None:
    pack = standard_pack()

    assert len(pack.roles) == 21
    assert len({role.slug for role in pack.roles}) == 21
    assert "super_administrator" not in {role.slug for role in pack.roles}


def test_nothing_that_waits_is_also_given() -> None:
    pack = standard_pack()
    given = {code for role in pack.roles for code in role.rights}

    assert not given & set(pack.waiting)


def test_showing_a_hidden_password_or_number_is_never_part_of_a_level() -> None:
    catalogue = PermissionCatalogue.from_manifests([banking, network_access, payables])

    for code in (
        "banking.account.show_number",
        "network_access.login.reveal",
        "payables.supplier_bank_account.show",
    ):
        assert catalogue.require(code).sensitive, code


def test_an_outsiders_right_starts_with_no_staff_role() -> None:
    theirs = PermissionSpec("portal_x.access", audience="customer")

    assert (
        PermissionCatalogue.from_manifests([], kernel=[theirs]).start_codes("admin")
        == frozenset()
    )


#: Right -> the roles that may hold it by a level or by name, the Auditor's
#: reading and the Administrator apart. Placed against the composed app.
_HELD_BY = {
    "customers.leaving.read": {"head_of_finance", "supervisor", "commercial_manager"},
    "customers.offline.read": {"agent", "supervisor", "commercial_manager"},
    "customers.risk.read": {
        "head_of_finance",
        "agent",
        "supervisor",
        "commercial_manager",
    },
    "billing.invoice_draft.read": {
        "receivables_clerk",
        "accountant",
        "head_of_finance",
    },
}


@pytest.mark.parametrize("code", sorted(_HELD_BY))
def test_seeing_an_area_does_not_hand_out_what_was_given_by_name(code: str) -> None:
    pack = standard_pack()
    level_takers = [role for role in pack.roles if role.slug not in _HELD_BY[code]]

    for role in level_takers:
        if role.slug in {"auditor", "admin", "staff"}:
            continue
        area = code.split(".")[0]
        if "see" in role.areas.get(area, ()):
            assert code in role.without, role.slug


def test_the_stock_cost_and_hour_cost_are_kept_from_the_field() -> None:
    roles = {role.slug: role for role in standard_pack().roles}

    assert "inventory.cost.read" in roles["field_technician"].without
    assert "inventory.cost.read" in roles["planner"].without
    assert "projects.hours_cost.read" in roles["field_technician"].without
    assert "projects.hours_cost.read" in roles["team_lead"].without
    assert "projects.hours_cost.read" in roles["planner"].without


def test_the_names_behind_nameless_feedback_go_to_nobody() -> None:
    pack = standard_pack()

    assert "performance.feedback.names" in pack.nobody
    assert not any("performance.feedback.names" in r.rights for r in pack.roles)


def test_rights_on_pay_structures_wait_for_a_person() -> None:
    pack = standard_pack()
    codes = {
        f"payroll.pay_{thing}.{what}"
        for thing in ("assignment", "component", "structure", "structure_version")
        for what in ("read", "change")
    }

    assert codes <= set(pack.waiting)
    assert ("payroll.pay_assignment.change", "payroll.run.pay") in pack.pairs


def test_what_a_level_hands_out_is_named_in_the_pack() -> None:
    pack = standard_pack()

    assert pack.by_level
    assert len(set(pack.by_level)) == len(pack.by_level)
    assert "accounting.money_finding.read" not in pack.by_level
    payroll = next(role for role in pack.roles if role.slug == "payroll")
    assert "people.payslip_link.open" in payroll.rights


def test_only_a_tick_the_page_offered_takes_a_right() -> None:
    role = SimpleNamespace(slug="planner", unwanted=("a.x.read",))
    shown = SimpleNamespace(roles=(role,))

    taken, refused = _offered(shown, ["planner:a.x.read", "admin:a.y.read"])

    assert taken == {"planner": {"a.x.read"}}
    assert refused == ["admin:a.y.read"]


def test_giving_an_account_a_customer_is_the_head_of_finance_alone() -> None:
    pack = standard_pack()
    code = "billing.account.give_customer"

    assert {r.slug for r in pack.roles if code in r.rights} == {"head_of_finance"}
    assert code not in pack.by_level


def test_staff_numbers_go_with_returns_not_with_reading_staff() -> None:
    pack = standard_pack()
    holders = {
        "compliance_reporting.headcount.read": {"accountant", "admin", "hr_manager"},
        "compliance_reporting.headcount.share": {"accountant", "admin"},
        "compliance_reporting.other_headcount.read": {"accountant", "admin"},
        "compliance_reporting.headcount.count": {"hr_manager"},
        "party.identity.count": {"hr_manager"},
    }
    for code, roles in holders.items():
        assert {r.slug for r in pack.roles if code in r.rights} == roles
        assert code not in pack.by_level
    hr = next(role for role in pack.roles if role.slug == "hr_manager")
    assert not {"party.identity.read", "party.identity.show"} & set(hr.rights)


def test_who_makes_the_bill_and_who_reviews_a_visit() -> None:
    """D-1345, D-1349."""
    pack = standard_pack()
    roles = {role.slug: role for role in pack.roles}
    for code in (
        "procurement.goods_receipt.make_bill",
        "procurement.purchase_order.make_bill",
    ):
        assert code in roles["payables_clerk"].rights, code
    assert pack.levels["work_orders.visit_review.change"] == "approve"
    assert pack.levels["work_orders.review_point.change"] == "set_up"


#: Right that a role's own daily work asks, by role (D-1399, D-1400, D-1360,
#: D-1362, D-1376): no level and no area gives them.
_OWN_WORK = {
    "payables_clerk": (
        "party.party.read",
        "tax.code.read",
        "accounting.account.read",
        "projects.project.read",
        "assets.category.read",
        "assets.vehicle.read",
        "party.identity.change",
        "payables.supplier.identity",
        "party.contact_point.change",
        "party.company_contact.change",
    ),
    "purchasing": (
        "party.party.read",
        "projects.project.read",
    ),
    "stores": (
        "party.party.read",
        "accounting.account.read",
        "projects.project.read",
        "assets.vehicle_incident.change",
        "assets.vehicle_booking.change",
        "assets.vehicle_booking.approve",
    ),
    "receivables_clerk": (
        "sales.order.read",
        "sales.order_payment.read",
        "customers.pays_for.change",
        "pon_access.customer_device.charge",
    ),
    "accountant": (
        "payables.supplier_bill.without_order",
        "accounting.account_category.change",
        "compliance_reporting.calendar.do",
    ),
    "head_of_finance": (
        "pon_access.customer_device.charge",
        "expenses.cards.read",
        "expenses.card_line.read",
        "payroll.pay_part.read",
        "banking.statement.match",
        "billing.payment.bounce",
        "inventory.stock_movement.cancel",
        "sales.quote.read",
        "sales.order.read",
        "sales.order_payment.read",
        "usage_rating.credit.read",
        "usage_rating.month.read",
        "usage_rating.allowance.read",
        "compliance_reporting.calendar.do",
        "compliance_reporting.calendar.manage",
        "billing.account.correct_holder",
    ),
    "payroll": ("people.employee.read",),
    "hr_officer": ("learning.lesson.change",),
    "hr_manager": (
        "learning.lesson.change",
        "people.job_opening.read",
        "people.job_offer.read",
        "document_rendering.letters.write",
    ),
    "team_lead": (
        "people.employee.read",
        "people.staff_department.read",
        "party.party.read",
        "performance.goal_template.read",
        "performance.result_area.read",
        "inventory.item.read",
    ),
    "agent": ("customers.identity",),
    "supervisor": (
        "customers.identity",
        "records.bin.delete",
        "customers.name_change.read",
        "customers.name_change.change",
        "operational_escalations.escalation.read",
        "operational_escalations.escalation.change",
    ),
    "sales": ("customers.identity",),
    "commercial_manager": (
        "sales.order.confirm",
        "billing.account.reopen",
        "commercial_agreements.contract_wording.change",
        "usage_rating.rated_usage.change",
        "publishing.release.read",
        "publishing.release.change",
    ),
    "planner": (
        "projects.project_offer.read",
        "projects.project_offer.change",
        "workforce.assignment_rule.change",
        "qualification.building_request.change",
        "services.service.read",
        "service_changes.change_request.read",
    ),
    "network_operator": (
        "operational_escalations.escalation.read",
        "operational_escalations.escalation.change",
        "network_assurance.incident.ask_visit",
        "work_orders.visit.read",
    ),
    "network_manager": (
        "operational_escalations.escalation.read",
        "operational_escalations.escalation.change",
        "network_assurance.incident.ask_visit",
        "work_orders.visit.read",
        "services.service.read",
    ),
    "admin": (
        "party.identity.read",
        "people.employee.read",
        "compliance_reporting.duties.read",
        "compliance_reporting.periods.read",
        "compliance_reporting.sent.read",
    ),
}


@pytest.mark.parametrize("slug", sorted(_OWN_WORK))
def test_a_role_holds_what_its_daily_work_asks(slug: str) -> None:
    role = next(role for role in standard_pack().roles if role.slug == slug)

    assert set(_OWN_WORK[slug]) <= set(role.rights)


def test_who_cannot_finish_a_press_no_longer_holds_it() -> None:
    admin = next(role for role in standard_pack().roles if role.slug == "admin")

    assert not set(admin.rights) & {
        "assets.vehicle_booking.approve",
        "assets.vehicle_booking.change",
        "assets.vehicle_incident.change",
        "billing.payment.bounce",
        "commercial_agreements.contract_wording.change",
        "customers.name_change.change",
        "customers.pays_for.change",
        "learning.lesson.change",
        "pon_access.customer_device.charge",
        "projects.project_offer.change",
        "projects.project_offer.read",
        "sales.order.confirm",
        "usage_rating.rated_usage.change",
        "workforce.assignment_rule.change",
    }


def test_a_sensitive_right_is_given_by_name_never_by_a_level() -> None:
    pack = standard_pack()
    named = {
        "customers.identity": {"admin", "agent", "supervisor", "sales"},
        "payroll.pay_part.read": {"payroll", "head_of_finance"},
        "billing.account.correct_holder": {"head_of_finance"},
        "commercial_agreements.contract_wording.change": {"commercial_manager"},
        "publishing.release.change": {"commercial_manager"},
    }
    for code, roles in named.items():
        assert code not in pack.by_level, code
        assert {r.slug for r in pack.roles if code in r.rights} == roles, code


def test_what_a_person_presses_is_no_longer_left_to_nobody() -> None:
    nobody = set(standard_pack().nobody)

    assert "publishing.release.change" not in nobody
    assert "operational_escalations.escalation.change" not in nobody


def test_one_role_carries_an_approved_building_to_a_project() -> None:
    """D-1422: the press asks both at once."""
    planner = next(role for role in standard_pack().roles if role.slug == "planner")

    # by name, and the reads and the project by the Planner's areas
    assert "qualification.building_request.change" in planner.rights
    assert "see" in planner.areas["qualification"]
    assert "do" in planner.areas["projects"]


def test_taking_the_books_out_is_the_head_of_finance_alone() -> None:
    pack = standard_pack()
    for code in (
        "accounting.journal.export",
        "billing.invoice.export",
        "billing.payment.export",
    ):
        assert {r.slug for r in pack.roles if code in r.rights} == {"head_of_finance"}
        assert code not in pack.waiting


def test_the_administrator_opens_tickets_and_does_no_work_on_them() -> None:
    admin = next(role for role in standard_pack().roles if role.slug == "admin")

    assert "ticketing.read" in admin.rights
    assert not set(admin.rights) & {
        "ticketing.read_internal",
        "ticketing.work",
        "ticketing.export",
    }


def test_a_records_own_history_is_read_by_these_roles_by_name() -> None:
    by_name = {
        role.slug
        for role in standard_pack().roles
        if "audit_history.read_record" in role.rights
    }

    # the Administrator and the Auditor have it by their whole history area
    assert by_name == {
        "agent",
        "supervisor",
        "team_lead",
        "hr_manager",
        "head_of_finance",
        "commercial_manager",
        "network_operator",
        "network_manager",
    }


def test_stock_accounts_and_count_approval_are_the_head_of_finance_s_by_name() -> None:
    roles = {role.slug: set(role.rights) for role in standard_pack().roles}
    both = {"inventory.stock_posting.change", "inventory.stock_movement.approve"}

    assert both <= roles["head_of_finance"]
    assert not both & roles["stores"]


def test_the_administrator_reads_the_staff_another_application_sends() -> None:
    roles = {role.slug: set(role.rights) for role in standard_pack().roles}

    assert "staff_workspace.staff_offer.read" in roles["admin"]


def test_the_administrator_opens_the_whole_regulators_file() -> None:
    """D-1042: the file asks the rights of every figure in it."""
    roles = {role.slug: set(role.rights) for role in standard_pack().roles}

    assert {
        "customers.leaving.read",
        "compliance_reporting.other_figure.read",
        "ticketing.read",
    } <= roles["admin"]


#: Who reads each money column of a list, file or record page, written by hand.
#: In it: every column declared as money, every plain decimal (pay is declared
#: so) and every computed column (amounts are answered as text), so quantities,
#: hours and names stand here too. No column is left out. Key: the roles where
#: the role holds the rights of the record and of the column ("staff" is
#: everybody, "" nobody). Value: "data:" and then its columns. A new column or a
#: changed right has to be placed by a person. A few columns answer less than
#: the rights say; that is written at the column. Which records a role sees
#: (its own, its team's) is not said here.
_MONEY_READ = {
    "": """
    party.identity: birth_date consent_words gender_said tax_reference
    payroll.month_figures: absent_days hours person_name present_days since_pay
        unpaid_days your_part
    people.number_change: check_result
    """,
    (
        "accountant admin agent auditor commercial_manager head_of_finance "
        "network_manager network_operator planner receivables_clerk sales "
        "supervisor"
    ): """
    customers.account: reach_email reach_phone reach_place work_only
    customers.address: change_waiting coverage map_point
    customers.contact: portal_invite
    customers.legal_acceptance: wording
    """,
    ("accountant admin agent auditor head_of_finance receivables_clerk supervisor"): """
    billing.account: held number on_account owed pay_to payment_note prepaid_balance
        terms unused
    billing.invoice: credited grand_total owing paid pay_to payment_note payments
        standing
    billing.invoice_line: quantity tax_amount total_amount unit_amount
    billing.overdue: open
    billing.payment: amount booked_bank said_reference whose
    billing.payment_for_others_line: amount amount_paid
    """,
    (
        "accountant admin auditor field_technician head_of_finance payables_clerk "
        "planner purchasing stores"
    ): """
    assets.category: residual_percent
    """,
    (
        "accountant admin auditor field_technician head_of_finance planner "
        "purchasing stores"
    ): """
    assets.asset: written_off_in_full
    assets.vehicle_fuel: litres
    inventory.holdings: days_180 days_30 days_90 free older quantity
    inventory.item: ledger_accounts
    inventory.item_category: lowest_stock reorder_at
    inventory.material_request: waiting
    inventory.material_request_line: issued quantity returned
    inventory.movements: quantity
    inventory.other_stock: quantity
    inventory.stock_balance: free quantity_on_hand quantity_reserved
    inventory.stock_demand: delivered held quantity short to_return waits
    inventory.stock_level: reorder_at
    inventory.stock_movement_line: counted_difference expected quantity
    inventory.stock_on_day: quantity
    inventory.stock_reservation: quantity_fulfilled quantity_released
        quantity_reserved
    """,
    (
        "accountant admin auditor field_technician head_of_finance planner "
        "purchasing stores team_lead"
    ): """
    inventory.item: lowest_stock reorder_at
    """,
    "accountant admin auditor head_of_finance": """
    accounting.return_figures: amount
    accounting.account_ledger: balance credit debit
    accounting.balance_sheet: amount
    accounting.budget: amount
    accounting.budget_against_actual: amount budget left
    accounting.budget_figure: amount
    accounting.by_dimension: credit debit net
    accounting.cash_book: balance credit debit
    accounting.cash_flow: amount last_year previous
    accounting.changes_in_equity: closed_over closing opening other_changes
        other_income result_of_period
    accounting.journal: exchange_rate total_credit total_credit_functional
        total_debit total_debit_functional
    accounting.journal_line: credit credit_functional debit debit_functional
    accounting.journal_refused: amount
    accounting.management_accounts: against_budget budget last_year this_month
        year_to_date
    accounting.not_booked: amount
    accounting.opening_line: credit debit
    accounting.opening_set: exchange_rate
    accounting.posted_line: cost credit debit income net original_credit
        original_debit
    accounting.profit_and_loss: amount
    accounting.revaluation_rate: rate
    accounting.statements: amount change last_year opening previous
    accounting.trial_balance: credit debit net
    accounting.trial_balance_before_closing: credit debit net
    assets.book_kind: assets_without_it figures_confirmed
    assets.book_term: first_percent residual_percent stays_amount yearly_percent
    procurement.received_not_billed: days outside quantity value
    tax.asset_years: gain_or_loss value written_off
    tax.customer_treatment: counts
    tax.filed: amount base held
    tax.liability: amount difference paid
    tax.payment: interest_amount penalty_amount tax_amount
    tax.position: holders
    tax.return: adjustment_amount payable_amount report_amount
    tax.return_box: multiplier
    tax.rule: fixed_amount rate recoverable_rate
    tax.withheld_from_us: expected withheld
    """,
    "accountant admin auditor head_of_finance payables_clerk": """
    expenses.advances: amount approved_amount rate
    expenses.claim_line: approved_amount claimed_amount tax_amount
    expenses.claim_received: total
    expenses.claim_sent: open_amount owed paid
    expenses.claims: paid_elsewhere rate total_approved_amount total_claimed_amount
    expenses.policy_rule: limit_amount
    payables.supplier_visit: approved days_waiting
    payables.supplier_visit_received: net
    """,
    (
        "accountant admin auditor head_of_finance payables_clerk planner "
        "purchasing stores team_lead"
    ): """
    procurement.purchase_request: budget total_estimated_amount
    procurement.purchase_request_line: estimated_total estimated_unit_cost quantity
    """,
    "accountant admin auditor head_of_finance payables_clerk purchasing": """
    payables.ageing: advance credit days_30 days_60 days_90 net not_due older
    payables.contractor_invoice: ahead_left billed net open_amount paid tax
        tax_billed total withheld
    payables.contractor_work: net
    payables.credit_book: net tax total
    payables.invoice_offer: net tax
    payables.payment_book: gross net withheld
    payables.purchases: net tax total
    payables.statement: amount balance
    payables.supplier: balance overdue
    payables.supplier_advance: before_tax paid refunded refunded_tax used withheld
    payables.supplier_advance_use: taken
    payables.supplier_bill: amount paid rate unused_advance
    payables.supplier_bill_line: billed tax unit_price
    payables.supplier_credit: rate
    payables.supplier_credit_line: credited tax unit_price
    payables.supplier_credit_use: taken
    payables.supplier_payment_line: pay
    payables.supplier_refund: rate refunded withheld
    """,
    (
        "accountant admin auditor head_of_finance payables_clerk purchasing "
        "receivables_clerk"
    ): """
    fx_policy.rate: rate
    """,
    ("accountant admin auditor head_of_finance payables_clerk purchasing stores"): """
    procurement.goods_receipt: rate
    procurement.goods_receipt_line: received refused
    procurement.on_order: left ordered price received value
    procurement.purchase_order: budget sent supplier_approval total_amount
    procurement.purchase_order_change_line: ordered tax unit_price
    procurement.purchase_order_line: line_amount quantity_ordered quantity_received
        tax_amount unit_price
    procurement.quote_request: estimated_amount
    procurement.quote_request_line: quantity target_unit_cost
    procurement.supplier_approval: proofs
    procurement.supplier_contract: open_orders ordered run_out still_out value
    procurement.supplier_return_line: returned
    procurement.vendor_quote: total_amount
    procurement.vendor_quote_line: line_total quantity unit_price
    """,
    ("accountant admin auditor head_of_finance payables_clerk receivables_clerk"): """
    banking.bank_file: total
    banking.bank_payment: amount
    banking.cash_observation: amount
    banking.reconciliation: cash_closing_balance cash_opening_balance difference
        statement_closing_balance
    banking.statement: closing_balance opening_balance total_credits total_debits
    banking.statement_line: amount
    banking.transfer: amount rate
    """,
    "accountant admin auditor head_of_finance purchasing stores": """
    inventory.holdings: value
    inventory.item: standard_cost
    inventory.movements: value
    inventory.serial_number: cost_when_it_went
    inventory.stock_balance: total_value
    inventory.stock_movement_line: booked_value difference remainder unit_cost value
    inventory.stock_on_day: value
    """,
    "accountant admin auditor head_of_finance receivables_clerk": """
    billing.report_day_book: net received tax total
    billing.report_lines: line_net line_tax line_total net quantity tax total
    billing.report_open_items: certificate open total unused
    billing.report_payments: amount
    billing.report_receivable_check: books certificate difference opening
        unexplained unpaid
    billing.invoice_draft_line: discount net price quantity total vat
    money_flows.bank_receipt_part: amount
    money_flows.charging: why_nothing
    money_flows.waiting: held
    money_flows.waiting_for_money: amount
    payments.reference: amount
    payments.report_confirmations: amount
    """,
    "accountant admin auditor head_of_finance stores": """
    assets.book_opening: cost written_off
    assets.disposal: proceeds selling_costs
    assets.valuation: assessed value_in_use
    assets.write_off: total
    """,
    "accountant admin payables_clerk": """
    payables.supplier_offer: tax_note
    """,
    "accountant head_of_finance": """
    payments.payout: net_amount taken_off
    payments.provider_report: amount
    """,
    "accountant head_of_finance receivables_clerk": """
    collections.payment_arrangement_part: amount
    payments.slip: declared_amount for_invoices payer slip_file
    """,
    "admin": """
    integration.record_subscription: not_told
    party.identity: check_result
    performance.feedback: score
    support_flows.breaches: hours_late
    """,
    (
        "admin agent auditor commercial_manager head_of_finance network_manager "
        "supervisor"
    ): """
    usage_rating.allowance: another_customers_use differs_from_invoiced
        left_this_month price_per_gigabyte used_this_month
    usage_rating.credit: gigabytes price
    usage_rating.month: amount
    """,
    (
        "admin agent auditor commercial_manager head_of_finance network_operator "
        "sales supervisor"
    ): """
    subscriptions.discounted_charges: discount
    subscriptions.price_change: new_price old_price
    subscriptions.service_lines: quantity
    subscriptions.subscription: earliest_end planned_note sold_in_note voided_note
    """,
    (
        "admin agent auditor commercial_manager network_manager network_operator "
        "planner supervisor"
    ): """
    services.activations: days waiting_days
    services.service: connection_said renewal_said visit_said
    """,
    (
        "admin agent auditor commercial_manager network_manager planner sales "
        "supervisor"
    ): """
    qualification.coverage_area: max_km wishes
    qualification.coverage_check: latitude longitude
    """,
    "admin agent auditor commercial_manager network_manager supervisor": """
    usage_rating.bought_data: price
    usage_rating.price: unit_price
    """,
    "admin agent auditor commercial_manager network_operator sales supervisor": """
    subscriptions.plan_price: amount
    """,
    (
        "admin agent auditor field_technician network_manager network_operator "
        "planner supervisor"
    ): """
    work_orders.finished_visits: on_day right_first travel_hours work_hours
    # "You earn" is filled only for the installer who reads
    work_orders.visit: before_it_goes customer_messages days_agreed material_used
        new_address plan_on_the_day press_arrived press_left progress time_worked
        times_sent_back travel_before who_comes you_earn
    """,
    (
        "admin agent auditor field_technician network_manager network_operator "
        "supervisor"
    ): """
    network_assurance.incident: may_belong_to visits_through_tickets
    """,
    (
        "admin agent auditor field_technician network_manager planner supervisor "
        "team_lead"
    ): """
    workforce.availability: said_by until worker_name
    workforce.member: worker_name
    workforce.skill_offer: worker_name
    workforce.team: lead_name
    workforce.worker_skill: worker_name
    """,
    "admin agent auditor field_technician planner supervisor": """
    work_orders.visit_material: quantity
    """,
    "admin agent network_manager network_operator supervisor": """
    network_control.device_access: customer_changes home_addresses
    """,
    "admin agent supervisor": """
    inbox.chat_rating: comment
    inbox.conversation: channel_state customer_name first_answer_hours holder labels
        queue_place reminder_waits reply_window solved_hours unread
    inbox.facts: hours waiting_hours
    inbox.staff_answering: minutes
    inbox_operations.routing: connection
    services.service: before_acceptance
    """,
    (
        "admin auditor commercial_manager head_of_finance receivables_clerk sales "
        "supervisor"
    ): """
    sales.order: cancelled_total discount_amount how_to_pay left_total money_state
        reseller_link signed_state subtotal tax_state tax_total to_pay total
        who_said work_state
    sales.order_payment: amount standing
    sales.sale: total
    sales.sale_line: money
    """,
    "admin auditor commercial_manager head_of_finance sales supervisor": """
    # advert_spend, cost_per_customer, cost_per_lead, won_value, invoiced and
    # received answer "Not shown" without campaigns.marketing_campaign.money
    campaigns.marketing_campaign: advert_clicks advert_seen advert_spend after_end
        cost_per_customer cost_per_lead customers enquiries invoiced leads
        leads_taken_up mailings_answered mailings_delivered mailings_sent orders
        orders_cancelled orders_waiting quotes received won_value
    referrals.referral: brought_by new_person_name reward_amount
    sales.quote: accepting account delivery discount_amount goes_to plan_check
        subtotal tax_rate tax_total total
    """,
    "admin auditor commercial_manager sales supervisor": """
    referrals.code: holder
    sales.expectation: expected value
    sales.lead: estimated_value follow_up_said looks_like maybe_same said_yes
        stage_name
    sales.lead_enquiry: code_note heard_note referral_note served
    sales.lead_step: hours
    sales.quote_line: amount quantity unit_price
    sales.sales_order_line: amount billing quantity running unit_price
    sales.won_line: money
    """,
    "admin auditor commercial_manager supervisor": """
    campaigns.campaign: messages_not_sent messages_sent messages_unknown
        messages_waiting
    reseller_management.account: may_do_now parent_name
    reseller_management.member: person_name
    reseller_management.request: latitude longitude
    surveys.survey_invitation: score
    """,
    (
        "admin auditor field_technician payables_clerk planner purchasing stores "
        "team_lead"
    ): """
    projects.project: kept_by
    """,
    "admin auditor field_technician planner team_lead": """
    projects.project: hours_used
    projects.task: done_by progress
    projects.time: hours
    """,
    "admin auditor head_of_finance stores": """
    assets.vehicle_incident: actual_repair estimated_repair other_costs payout
    """,
    "admin auditor network_manager network_operator": """
    fiber_plant.splice: loss_db
    fiber_plant.splitter_port: history
    fiber_plant.strand_trace: loss_db
    ipam.ip_range: fullness
    ipam.routed_block: service
    network_observability.measurement_hour: average highest lowest
    network_observability.reading: value
    network_topology.network_link: reported
    network_topology.network_path: through
    network_topology.reported_link: against_records
    pon_access.customer_device: cable_end
    """,
    "admin auditor planner": """
    work_orders.visit: earning_amount
    """,
    "admin auditor planner team_lead": """
    projects.project: budget_amount
    """,
    "admin commercial_manager head_of_finance": """
    campaigns.marketing_campaign: budget_amount
    """,
    "admin commercial_manager head_of_finance sales supervisor": """
    media_observations.advert: coverage linked_campaign
    """,
    "admin head_of_finance": """
    # read only while the file is taken from its own page, with its source's right
    banking.bank_file_lines: amount
    billing.terms: grace_days
    expenses.card_line: amount booked_amount
    expenses.cards: line_limit monthly_limit
    payables.settings: goes_to held_on set_by
    """,
    "admin head_of_finance hr_manager payroll": """
    payroll.pay_rate: percent
    payroll.pay_rate_band: percent up_to
    payroll.pay_relief: amount percent
    """,
    "admin hr_manager hr_officer": """
    learning.certificate: person_name
    learning.course: skill_name
    people.attendance_correction: your_part
    people.leave_movement: days
    performance.template_area: weight
    """,
    "admin hr_manager hr_officer payroll": """
    people.leave_encashment: days your_part
    """,
    "admin hr_manager hr_officer payroll team_lead": """
    people.employee: coming_up_day reports_to
    """,
    "admin hr_manager hr_officer team_lead": """
    people.leave: days your_part
    performance.appraisal: final_score manager_score self_score
    performance.appraisal_area: final_score manager_score self_mark weight
    performance.goal: achieved amber_at best green_at lowest score target weight
    performance.goal_measure: score value
    performance.goal_template: amber_at green_at target weight
    performance.result_area: weight
    performance.scorecard: change total
    performance.scorecard_row: result score target weight
    """,
    "admin network_manager network_operator": """
    fiber_plant.fibre_test: power_dbm
    network_access.access_session_refused: login
    network_control.call_in: recorded_customer recorded_device serial_said
    network_control.custody_event: by_name customer_name
    network_control.device_preset: matching not_reached
    network_control.login_move: not_yet_there waits_for
    network_control.sign_in_profile: takes_effect
    network_control.wireguard_peer: on_router
    pon_access.customer_device: hand_out
    """,
    "admin planner team_lead": """
    workforce.assignment_rule: rule_gives rule_on rule_work
    """,
    "admin supervisor": """
    party.party: merge_changed
    """,
    "commercial_manager": """
    commercial_agreements.contract: if_today wording_withdrawn
    """,
    "head_of_finance": """
    payroll.payment_list: amount
    payroll.statutory: amount
    """,
    "head_of_finance hr_manager payroll": """
    payroll.loan: left_on missed person_name principal still_owed written_off
        your_part
    payroll.pay_assignment: on_version worker_name
    payroll.pay_structure_version: structure_code
    payroll.payslip: person_name
    payroll.run: checked_by_name your_part
    """,
    "head_of_finance payroll": """
    payroll.deduction_lines: amount gross
    payroll.pay_part: amount
    """,
    "head_of_finance receivables_clerk": """
    money_flows.pay_back: amount
    """,
    "hr_manager": """
    people.discipline_case: letter_made your_part
    people.employee: born_on
    people.headcount: number
    people.hour_rate: rate
    people.staff_change: your_part
    """,
    "hr_manager payroll": """
    payroll.pay_account: name_check your_part
    """,
    "hr_officer": """
    people.rota_swap: your_part
    """,
    "payroll": """
    payroll.pay_agreement: amount person_name
    """,
    "staff": """
    expenses.categories: max_amount_per_claim max_amount_per_line receipt_threshold
    learning.announcement: author_name departments
    people.job_application: files_checked
    """,
}


def test_every_money_column_is_read_by_the_roles_written_here() -> None:
    """D-1654 to D-1656: restricted() is there, and nothing says when it was
    forgotten. From the pack and the composed definitions, against the list,
    both ways."""
    from app.example.modules import MODULES

    of_modules = {p.code for m in MODULES for p in m.permissions}
    catalogue = PermissionCatalogue.from_manifests(
        MODULES,
        kernel=tuple(p for p in kind_permissions() if p.code not in of_modules),
    )
    # the pack only adds: a role also keeps what its name starts with
    held = {
        slug: with_opened(catalogue, own | catalogue.start_codes(slug))
        for slug, own in place(standard_pack(), catalogue).roles.items()
    }
    found = {}
    for module in MODULES:
        for data in module.datasets:
            computed = getattr(data.reader, "answered", {})
            for column in data.columns:
                if not (
                    column.type in (ColumnType.MONEY, ColumnType.DECIMAL)
                    or column.name in data.currencies
                    or column.name in computed
                ):
                    continue
                need = {data.permission, column.permission or data.permission}
                if need <= held["staff"]:
                    roles = ["staff"]
                else:
                    roles = sorted(
                        slug
                        for slug, own in held.items()
                        if need <= own | held["staff"]
                    )
                found[f"{data.code}.{column.name}"] = " ".join(roles)

    written = {}
    for roles, columns in _MONEY_READ.items():
        data_code = ""
        lines = (x for x in columns.splitlines() if not x.lstrip().startswith("#"))
        for word in " ".join(lines).split():
            if word.endswith(":"):
                data_code = word[:-1]
                continue
            name = f"{data_code}.{word}"
            assert name not in written, f"{name} is written twice"
            written[name] = roles
    assert found == written
