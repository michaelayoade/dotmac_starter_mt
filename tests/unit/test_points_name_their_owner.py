"""D-875: a module that answers another's point names that module, or an
application with both refuses to start.

Not run: testing is off."""

from __future__ import annotations

import pytest
from dotmac_billing.manifest import module as billing
from dotmac_money_flows.with_accounts import module_with_accounts


@pytest.mark.parametrize(
    "manifest", [billing, module_with_accounts], ids=lambda m: m.code
)
def test_every_answered_point_names_its_owner(manifest) -> None:
    named = {
        manifest.code,
        *manifest.dependencies,
        *manifest.tenant_dependencies,
        *manifest.works_with,
        *manifest.joins,
    }
    owners = {one.point.partition(".")[0] for one in manifest.contributions}
    assert owners <= named
