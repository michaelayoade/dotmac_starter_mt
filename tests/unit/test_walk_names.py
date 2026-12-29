"""A walk or a helper that gives a name the application doesn't declare is
found, and one that gives a declared name isn't: on made-up files and made-up
declarations. Written, not run.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts import journey_register as register
from scripts.walk_names import Declared, Report, read

_SPEC = SimpleNamespace(code="order", actions=[SimpleNamespace(code="send")])


def _load(module: str, name: str) -> Any:
    made = {
        "LIST_SPEC": _SPEC,
        "Order": SimpleNamespace(__name__="Order"),
        "SettingDomain": SimpleNamespace(display="display"),
    }
    return made.get(name)


def _declared() -> Declared:
    return Declared(
        actions={"order": {"send"}},
        lines={"order": {"order_line"}},
        kinds={"order", "note"},
        pages={"order": {"withdraw"}},
        rights={"orders.read"},
        roles={"clerk"},
        settings={("display", "currency")},
        jobs={"orders.nightly"},
        tasks={"orders:push"},
        events={"orders.order.sent.v1"},
        capabilities={"bank.account.check.v1"},
        points={"orders.costs"},
        load=_load,
        of_model=lambda model: {"send"},
    )


_HEAD = """
import pytest
from dotmac_kernel import doctype
from dotmac_kernel.list_action import run_action
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing import samples
from dotmac_orders.lists import LIST_SPEC
from dotmac_orders.models import Order

from tests.scenarios.journey import act, carry_out, kind, make
from tests.scenarios.people import pressable
from tests.scenarios.portal_person import press
from tests.scenarios.queued import run_queued
"""


def _tree(root: Path, helper: str) -> Report:
    walk = (
        "import pytest\n"
        "from tests.scenarios.shared import helper\n\n"
        '@pytest.mark.journey("E1")\n'
        "def test_one(cast, held) -> None:\n"
        "    helper(cast, held)\n"
    )
    body = "".join(f"    {line}\n" for line in helper.splitlines())
    for name, text in (
        ("tests/scenarios/shared.py", f"{_HEAD}\n\ndef helper(cast, held):\n{body}"),
        ("tests/scenarios/test_walk.py", walk),
        (register.INVENTORY, json.dumps({"E1": {"title": "E1"}})),
    ):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return read(root, _declared())


_ID = "tests/scenarios/test_walk.py::test_one"

#: kind of name, a line with a declared name, the name, one that isn't there
_CASES = [
    ("record kind", 'make(ctx, held, "k", "n", "{}")', "order", "address"),
    ("record kind", 'kind("{}")', "order", "address"),
    ("record kind", 'samples.resource_of_kind("{}")', "order", "address"),
    ("record kind", 'pressable(ctx, "{}", one)', "order", "address"),
    ("declared kind", 'doctype.kind_named("{}")', "note", "address"),
    ("action", 'act(ctx, held, "k", "n", "order", "{}")', "send", "sned"),
    ("action", 'carry_out(ctx, Order, "{}", one, key="k")', "send", "sned"),
    ("action", 'run_action(ctx, LIST_SPEC, "{}", one)', "send", "sned"),
    ("action", 'run_action(ctx, spec, "{}", one)', "send", "sned"),
    ("action", 'press(ctx, "order", one, "{}")', "withdraw", "withdrew"),
    ("page", 'press(ctx, "{}", one, "withdraw")', "order", "ordre"),
    (
        "form line",
        'make(ctx, held, "k", "n", "order", lines={{"{}": []}})',
        "order_line",
        "line",
    ),
    ("right", 'cast.staff("a", frozenset({{"{}"}}))', "orders.read", "orders.raed"),
    ("right", 'ctx.can("{}")', "orders.read", "orders.raed"),
    ("standard role", 'cast.hired("a", "{}")', "clerk", "clrek"),
    ("standard role", 'cast.acting("a", "{}")', "clerk", "clrek"),
    (
        "setting",
        'upsert_by_key(ctx.db, SettingDomain("display"), "{}", "x")',
        "currency",
        "curency",
    ),
    ("job", 'cast.run_job("orders", "{}")', "nightly", "daily"),
    ("task", 'run_queued(cast, "{}", "like")', "orders:push", "orders:pull"),
    (
        "event or capability",
        'relay(cast, "{}", handler)',
        "orders.order.sent.v1",
        "orders.order.gone.v1",
    ),
    ("connection point", 'active_contributions("{}")', "orders.costs", "orders.cost"),
]


@pytest.mark.parametrize("what, line, right, wrong", _CASES)
def test_a_wrong_name_is_found_and_a_right_one_is_not(
    tmp_path: Path, what: str, line: str, right: str, wrong: str
) -> None:
    good = _tree(tmp_path / "good", line.format(right))
    assert good.findings == {}
    assert any(kind == what for _, kind, _ in good.looked) or "spec," in line
    bad = _tree(tmp_path / "bad", line.format(wrong))
    assert list(bad.findings) == [_ID]
    assert wrong in bad.findings[_ID][0]


def test_a_name_made_at_a_run_is_counted_not_passed_over(tmp_path: Path) -> None:
    report = _tree(tmp_path, "kind(held.code)")
    assert report.findings == {}
    assert [what for _, what in report.not_looked] == ["record kind"]


def test_names_from_one_loop_go_in_pairs(tmp_path: Path) -> None:
    helper = (
        'for area, key in (("display", "currency"),):\n'
        "    upsert_by_key(ctx.db, SettingDomain(area), key, 1)"
    )
    assert _tree(tmp_path, helper).findings == {}


def test_rights_put_together_in_a_local_name_are_looked_up(tmp_path: Path) -> None:
    helper = 'rights = OTHERS | {"orders.raed"}\ncast.staff("a", rights)'
    report = _tree(tmp_path, helper)
    assert report.findings == {_ID: ["no right orders.raed"]}


def test_a_name_in_a_column_of_rows_is_looked_up(tmp_path: Path) -> None:
    helper = (
        'for area, key, value in (("display", "currency", held.one),\n'
        '                         ("display", "curency", held.two)):\n'
        "    upsert_by_key(ctx.db, SettingDomain(area), key, value)"
    )
    report = _tree(tmp_path, helper)
    assert report.findings == {_ID: ["no setting display.curency"]}


def test_a_name_of_two_loops_is_counted_not_united(tmp_path: Path) -> None:
    helper = 'for one in ("order",):\n    kind(one)\nfor one in ("clerk",):\n    pass'
    report = _tree(tmp_path, helper)
    assert report.findings == {}
    assert [what for _, what in report.not_looked] == ["record kind"]


def test_a_journey_that_reaches_a_wrong_name_is_not_written(tmp_path: Path) -> None:
    report = _tree(tmp_path, 'kind("address")')
    data = register.gather(tmp_path, names=report.findings)
    one = data["journeys"][0]
    assert one.state == register.INCOMPLETE
    assert "[walks] no record kind address" in register.render_page(data)
    assert register.gather(tmp_path, names={})["journeys"][0].state == register.WRITTEN
