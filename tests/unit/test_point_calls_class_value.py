"""A class a partner names is a value: it is handed out as it is."""

from __future__ import annotations

from types import SimpleNamespace

from dotmac_kernel.contributions import Ask, ExtensionPoint, Partner
from dotmac_kernel.point_calls import wrapped


def test_a_model_is_not_listed_as_a_call() -> None:
    point = ExtensionPoint("module.point", Partner, asks=(Ask("rows", when="page"),))
    model = type("Model", (), {})
    given = wrapped(point, Partner("giver", SimpleNamespace(model=model)))
    assert given.target.model is model
