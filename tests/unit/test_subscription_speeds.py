"""A plan of a kind that carries speeds is not sold without them."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from dotmac_kernel.lists import ActionRefused
from dotmac_subscriptions import pages, speeds


def _say(monkeypatch, *, kind: str | None, **values: object) -> SimpleNamespace:
    monkeypatch.setattr(speeds, "resolve_value", lambda *a, **k: "internet")
    version = SimpleNamespace(down_kbps=None, up_kbps=None)
    db = SimpleNamespace(
        get=lambda *a: SimpleNamespace(service_kind=kind),
        scalars=lambda *a: SimpleNamespace(one=lambda: version),
    )
    ctx = SimpleNamespace(db=db, tenant_id=uuid.uuid4())
    plan = SimpleNamespace(id=uuid.uuid4(), family_id=uuid.uuid4())
    pages._say_speeds(ctx, plan, values)
    return version


@pytest.mark.parametrize(
    "values",
    [{}, {"down_kbps": 10_000}, {"up_kbps": 5_000}, {"down_kbps": -1, "up_kbps": 1}],
)
def test_an_internet_plan_needs_both_speeds(monkeypatch, values) -> None:
    with pytest.raises(ActionRefused):
        _say(monkeypatch, kind="internet", **values)


def test_the_speeds_are_kept_on_the_version(monkeypatch) -> None:
    version = _say(monkeypatch, kind="internet", down_kbps=10_000, up_kbps=5_000)
    assert (version.down_kbps, version.up_kbps) == (10_000, 5_000)


def test_a_plan_of_another_kind_needs_none(monkeypatch) -> None:
    assert _say(monkeypatch, kind="hosting").down_kbps is None


@pytest.mark.parametrize(
    "least",
    [
        {"committed_down_kbps": 1_000},
        {"committed_down_kbps": 20_000, "committed_up_kbps": 1_000},
        {"committed_down_kbps": 0, "committed_up_kbps": 1_000},
    ],
)
def test_committed_speeds_come_in_pairs_under_the_speed(monkeypatch, least) -> None:
    with pytest.raises(ActionRefused):
        _say(monkeypatch, kind="internet", down_kbps=10_000, up_kbps=5_000, **least)


def test_a_dedicated_plan_keeps_its_committed_speeds(monkeypatch) -> None:
    version = _say(
        monkeypatch,
        kind="internet",
        down_kbps=10_000,
        up_kbps=5_000,
        committed_down_kbps=10_000,
        committed_up_kbps=5_000,
    )
    assert version.committed_down_kbps == 10_000
