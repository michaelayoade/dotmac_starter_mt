"""The four words a module says its relationships with. Not yet run."""

from __future__ import annotations

import pytest
from dotmac_kernel.contributions import ContributionError, EventHandlerSpec
from dotmac_kernel.doctype import KindError, action, reference
from dotmac_kernel.modules import ModuleManifest, ModuleRegistryError


def test_a_reference_says_why_it_is_no_link() -> None:
    with pytest.raises(KindError):
        reference("Old number", why=" ")


def test_a_handler_is_a_function_or_a_task_never_both() -> None:
    with pytest.raises(ContributionError):
        EventHandlerSpec("a.b.v1", "m.one")
    with pytest.raises(ContributionError):
        EventHandlerSpec("a.b.v1", "m.one", handler="x:y", task="m:t")
    assert EventHandlerSpec("a.b.v1", "m.one", task="m:t").handler == ""


def test_works_with_is_not_also_required() -> None:
    with pytest.raises(ModuleRegistryError, match="works_with"):
        ModuleManifest(
            code="m", version="1", dependencies=("party",), works_with=("party",)
        )


def test_an_action_asks_only_of_modules_it_reaches() -> None:
    with pytest.raises(ModuleRegistryError, match="asks"):
        ModuleManifest(code="m", version="1", asks=("billing.invoice.settle",))


def test_an_asked_command_is_named_in_full() -> None:
    with pytest.raises(KindError):
        action("pay", "Pay", right="m.pay", from_states=("open",), asks=("settle",))
