"""A hidden value another audience gives: never read back, and only theirs."""

from __future__ import annotations

from dataclasses import dataclass

import pytest
from dotmac_kernel.contributions import (
    Absence,
    Check,
    Contribution,
    ContributionRegistry,
    ExtensionPoint,
)
from dotmac_kernel.doctype import KindError, shown_to
from dotmac_kernel.modules import ModuleManifest


def test_a_hidden_value_is_never_also_a_shown_field() -> None:
    with pytest.raises(KindError):
        shown_to("customer", fields=("name", "key"), account="owner", secrets=("key",))


def test_a_hidden_value_is_declared_beside_the_fields() -> None:
    said = shown_to("customer", fields=("name",), account="owner", secrets=("key",))
    assert said.secrets == ("key",)
    assert said.changes == ()


@dataclass(frozen=True)
class _Owner:
    manifest: ModuleManifest


def _manifests(*, works_with: tuple[str, ...]) -> list[ModuleManifest]:
    owner = ModuleManifest(
        code="sender",
        version="1",
        extension_points=(
            ExtensionPoint("sender.may_send", Check, absent=Absence.STILL_ASKED),
        ),
    )
    helper = ModuleManifest(
        code="holder",
        version="1",
        works_with=works_with,
        contributions=(
            Contribution("sender.may_send", Check("holder", lambda **_: "")),
        ),
    )
    return [owner, helper]


def test_a_works_with_module_may_contribute() -> None:
    registry = ContributionRegistry(_manifests(works_with=("sender",)))
    assert len(registry.entries("sender.may_send")) == 1


def test_it_loads_without_the_module_it_adds_to() -> None:
    helper = _manifests(works_with=("sender",))[1]
    ContributionRegistry([helper])
