"""Presses nobody of daily work had, and the role that now has each (D-1773 to
D-1780). Written with the code; not run."""

from __future__ import annotations

import pytest
from dotmac_staff_workspace.packs import standard_pack
from dotmac_workflow_runtime.manifest import module as workflow_runtime

_GIVEN = {
    "network_manager": (
        "ipam.routed_block.change",
        "network_control.device_firmware.change",
        "network_control.device_preset.change",
        "network_control.olt_profile.change",
        "network_topology.network_path.change",
        "usage.usage_accepted_month.read",
    ),
    "commercial_manager": (
        "content.content_plan.change",
        "referrals.code.change",
        "referrals.programme.change",
    ),
    "head_of_finance": (
        "payables.supplier_refund.reverse",
        "procurement.supplier_return.approve",
        "tax.customer_treatment.change",
        "tax.position.change",
    ),
    "hr_manager": ("learning.track.change",),
    "supervisor": (
        "communications.suppression.change",
        "communications.suppression.read",
    ),
    "staff": ("template_studio.notices.preferences",),
    "field_technician": ("forms.questionnaires.fill",),
    "admin": (
        "compliance_reporting.settings.read",
        "reporting.settings.read",
    ),
}


@pytest.mark.parametrize("slug", sorted(_GIVEN))
def test_the_role_holds_the_press_it_lacked(slug: str) -> None:
    pack = standard_pack()
    role = next(r for r in pack.roles if r.slug == slug)

    assert set(_GIVEN[slug]) <= set(role.rights)
    assert not set(_GIVEN[slug]) & (set(pack.waiting) | set(role.without))


def test_a_return_is_made_and_approved_by_different_roles() -> None:
    roles = {r.slug: set(r.rights) for r in standard_pack().roles}

    assert "procurement.supplier_return.approve" not in roles["purchasing"]


def test_who_manages_automations_opens_their_list() -> None:
    said = {p.code: p for p in workflow_runtime.permissions}

    opens = said["workflow_runtime.automations.manage"].opens
    assert opens == ("workflow_runtime.automations.read",)
