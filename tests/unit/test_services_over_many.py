"""Staff's hold, its release and ending are offered over many services, each
previewed, confirmed and recorded by itself."""

import pytest
from dotmac_services.definitions import CONTROL
from dotmac_services.manifest import module


def _actions() -> dict:
    (kind,) = (r for r in module.lists if r.code == "services.service")
    return {a.code: a for a in kind.actions}


@pytest.mark.parametrize("code", ["hold", "release_hold", "end"])
def test_it_is_offered_over_many_with_a_preview(code: str) -> None:
    action = _actions()[code]
    assert action.bulk == "each" and action.confirm is not None and action.works_out


def test_the_right_stays_that_of_the_single_action() -> None:
    assert _actions()["hold"].permission == CONTROL


def test_what_asks_something_of_each_service_stays_single() -> None:
    assert not _actions()["installed"].bulk and not _actions()["move"].bulk
