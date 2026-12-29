"""The limit of a page anybody may open: shared, and refused when uncounted."""

from types import SimpleNamespace

import pytest
from dotmac_kernel.middleware.rate_limit import (
    AccountAttemptUnavailable,
    MemoryStore,
    install_public_counter,
    public_page_over_limit,
)


def _request(address: str = "192.0.2.1"):
    return SimpleNamespace(
        state=SimpleNamespace(tenant=None),
        client=SimpleNamespace(host=address),
        headers={},
        scope={"client": (address, 1)},
        app=SimpleNamespace(state=SimpleNamespace()),
    )


@pytest.fixture(autouse=True)
def _own_counter():
    yield
    install_public_counter(None)


def test_an_address_and_a_form_each_have_a_limit() -> None:
    install_public_counter(MemoryStore())
    limits = (("a:{address}", 1, 60), ("all", 2, 60))

    assert not public_page_over_limit(_request(), "form", limits)
    assert public_page_over_limit(_request(), "form", limits)
    assert public_page_over_limit(_request("192.0.2.2"), "form", limits)


def test_what_cannot_be_counted_is_refused() -> None:
    class Broken(MemoryStore):
        def hit(self, *args, **kwargs):
            raise OSError("down")

    install_public_counter(Broken())
    with pytest.raises(AccountAttemptUnavailable):
        public_page_over_limit(_request(), "form", (("all", 1, 60),))
