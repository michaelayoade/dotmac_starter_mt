"""An app refuses to start where a module answers a point of a module it
doesn't name, and both are installed."""

from __future__ import annotations

import pytest
from dotmac_billing.account_pages import module as account_pages
from dotmac_billing.papers import module_with_papers


@pytest.mark.parametrize("manifest", [account_pages, module_with_papers])
def test_every_answered_point_has_its_module_named(manifest) -> None:
    named = {
        manifest.code,
        *manifest.dependencies,
        *manifest.tenant_dependencies,
        *manifest.works_with,
        *manifest.joins,
    }
    answered = {given.point.partition(".")[0] for given in manifest.contributions}
    assert answered <= named, answered - named
