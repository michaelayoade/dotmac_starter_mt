from __future__ import annotations

import pytest
from acs_support import FakeAcs
from dotmac_connector_genieacs import GenieAcsPlugin


@pytest.fixture
def acs() -> FakeAcs:
    return FakeAcs()


@pytest.fixture
def plugin(acs: FakeAcs) -> GenieAcsPlugin:
    return GenieAcsPlugin(transport=acs.transport())
