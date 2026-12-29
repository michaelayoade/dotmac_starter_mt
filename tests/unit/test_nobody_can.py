"""`scripts/nobody_can.py` on planted declarations: a press one role can finish,
one no role can, a box that isn't compulsory, and what only a declaration may
excuse. The lists and records are stand-ins; the actions and boxes are real."""

from __future__ import annotations

import ast
from types import SimpleNamespace
from typing import Any

import pytest
from dotmac_kernel.lists import ActionField, ActionSpec
from dotmac_kernel.record_kind import _Links
from dotmac_kernel.settings_pages import SettingsField, SettingsPageSpec
from dotmac_kernel.wording import LocalizedText

from scripts import nobody_can

WORD = LocalizedText("probe.word", "Word")
READ, CHANGE, PICK = "probe.ask.read", "probe.ask.change", "probe.visit.read"


class _Lists:
    def __init__(self, *specs: Any) -> None:
        self._specs = {s.code: s for s in specs}

    def lists(self) -> tuple[Any, ...]:
        return tuple(self._specs.values())

    def owner(self, code: str) -> str:
        return code.partition(".")[0]

    def get(self, code: str) -> Any:
        return self._specs[code]


class _Records:
    def __init__(self, kinds: dict[str, Any], buttons: Any = ()) -> None:
        self._kinds, self._buttons = kinds, tuple(buttons)

    def kinds(self) -> tuple[str, ...]:
        return tuple(self._kinds)

    def list_of(self, kind: str) -> Any:
        return self._kinds[kind]

    def buttons_for(self, kind: str) -> tuple[Any, ...]:
        return tuple(("probe", b) for b in self._buttons if b.of == kind)

    def relations(self) -> tuple[Any, ...]:
        return ()


def _action(*, required: bool = True, code: str = "create") -> ActionSpec:
    box = ActionField(
        "visit", WORD, "select", required, options=_Links("probe.visit_data")
    )
    return ActionSpec(
        code, WORD, CHANGE, lambda *a: None, fields=(box,), on="list", row=False
    )


def _world(action: ActionSpec, buttons: Any = ()) -> nobody_can.World:
    asks = SimpleNamespace(code="probe.ask", read=READ, actions=(action,))
    visits = SimpleNamespace(code="probe.visit", read=PICK, actions=())
    return nobody_can.World(
        lists=_Lists(asks, visits),
        records=_Records({"ask": asks, "visit": visits}, buttons),
        datasets={
            "probe.visit_data": SimpleNamespace(
                permission=PICK, columns=(), named_by=()
            )
        },
    )


def _roles(**held: set[str]) -> nobody_can.Roles:
    return nobody_can.Roles(held={k: frozenset(v) for k, v in held.items()})


def _found(result: nobody_can.Result, code: str) -> list[nobody_can.Finding]:
    return [f for f in result.findings if f.press.code == code]


def test_one_role_that_holds_everything_finishes_it() -> None:
    result = nobody_can.judge(_world(_action()), _roles(stores={READ, CHANGE, PICK}))
    assert result.findings == []


def test_the_box_s_right_in_another_role_is_found() -> None:
    roles = _roles(stores={READ, CHANGE}, planner={PICK}, admin=set())
    found = _found(nobody_can.judge(_world(_action()), roles), "create")
    assert len(found) == 1
    assert found[0].holders[PICK] == ("planner",)
    assert not found[0].admin_can
    assert found[0].pair == ("planner", "stores")


def test_a_box_that_is_not_compulsory_asks_nothing() -> None:
    roles = _roles(stores={READ, CHANGE}, planner={PICK})
    result = nobody_can.judge(_world(_action(required=False)), roles)
    assert _found(result, "create") == []


def test_only_administrator_can_finish_what_a_working_role_is_given() -> None:
    roles = _roles(stores={READ, CHANGE}, admin={READ, CHANGE, PICK})
    found = _found(nobody_can.judge(_world(_action()), roles), "create")
    assert [f.admin_can for f in found] == [True]


def test_a_press_no_working_role_is_given_is_administrator_s_own() -> None:
    roles = _roles(stores={READ}, admin={READ, CHANGE, PICK})
    result = nobody_can.judge(_world(_action()), roles)
    assert _found(result, "create") == []
    assert [p.code for p in result.admin_only if p.sort == "action"] == ["create"]


def test_only_a_declaration_excuses_a_right_nobody_holds() -> None:
    roles = _roles(stores={READ, PICK})
    assert _found(nobody_can.judge(_world(_action()), roles), "create")
    roles.meant = {CHANGE: "the pack says nobody's"}
    result = nobody_can.judge(_world(_action()), roles)
    assert _found(result, "create") == []
    assert result.exempt == [("the pack says nobody's", f"probe.ask create ({CHANGE})")]


def test_a_button_on_a_record_no_holder_of_the_press_sees_is_found() -> None:
    button = SimpleNamespace(
        key="ask_from_visit",
        of="visit",
        route="",
        list_code="probe.ask",
        action="create",
    )
    world = _world(_action(required=False), (button,))
    roles = _roles(stores={READ, CHANGE}, planner={PICK})
    result = nobody_can.judge(world, roles)
    assert [f.press.code for f in result.findings] == [
        "ask_from_visit -> probe.ask.create"
    ]


def _page_world(*routes: Any) -> nobody_can.World:
    return nobody_can.World(
        lists=_Lists(), records=_Records({}), datasets={}, routes=routes
    )


def test_a_page_s_press_needs_the_rights_of_the_page_it_stands_on() -> None:
    world = _page_world(
        ("probe", "staff/rules/{rule_id}", "GET", (READ,)),
        ("probe", "staff/rules/{id}/stop", "POST", (CHANGE,)),
    )
    roles = _roles(stores={CHANGE}, planner={READ}, admin={READ, CHANGE})
    result = nobody_can.judge(world, roles)
    found = _found(result, "POST")
    assert [(f.press.on, f.admin_can) for f in found] == [
        ("staff/rules/{id}/stop", True)
    ]


def test_a_press_with_no_page_above_it_is_not_judged() -> None:
    world = _page_world(("probe", "staff/rules/stop", "POST", (CHANGE,)))
    result = nobody_can.judge(world, _roles(stores={CHANGE}))
    assert result.findings == []
    assert [why for why, _ in result.unjudged] == [
        "cannot tell: a press with no page above it"
    ]


def test_the_output_says_what_it_leaves_out() -> None:
    roles = _roles(stores={READ, CHANGE, PICK})
    result = nobody_can.judge(_world(_action(required=False)), roles)
    assert ("an optional record box", "probe.ask.create box visit") in result.unjudged
    assert nobody_can.NEVER_LOOKED_AT in nobody_can.render(result, roles)


# -- settings that check their own saver (D-2072), not run ---------------------


def _checking(*fields: Any, money: bool = True) -> nobody_can.World:
    page = SettingsPageSpec(
        code="probe.rules",
        title="Rules",
        group="regional",
        read="probe.rules.read",
        manage="probe.rules.change",
        fields=fields,
    )
    return nobody_can.World(
        lists=_Lists(),
        records=_Records({}),
        datasets={},
        settings=(("probe", page),),
        money=frozenset({"probe"}) if money else frozenset(),
    )


_SAVER = {"probe.rules.read", "probe.rules.change"}
_CODES = frozenset({*_SAVER, "probe.month.close"})


@pytest.mark.parametrize(
    ("made", "held", "said"),
    [
        ({}, set(), "does not say what it checks"),
        (
            {"checks": (("probe.month.close",),)},
            {"probe.month.close"},
            "not guarded",
        ),
        ({"checks": (("probe.month.gone",),)}, set(), "does not exist"),
        ({"guards": True}, set(), "names no act"),
        ({"guards": True, "checks": ()}, set(), "names no act"),
    ],
)
def test_each_way_a_guard_can_be_missing_is_found(made, held, said):
    world = _checking(SettingsField("probe", "rule", **made))
    roles = _roles(clerk=_SAVER | held)
    (line,) = nobody_can.checked(world, roles, _CODES)
    assert said in line


@pytest.mark.parametrize(
    "made",
    [
        {"checks": ()},
        {"checks": (("probe.month.close",),)},
        {"checks": (("probe.month.close",),), "guards": True},
    ],
)
def test_a_setting_whose_act_the_saver_lacks_or_that_guards_is_fine(made):
    world = _checking(SettingsField("probe", "rule", **made))
    held = {"probe.month.close"} if made.get("guards") else set()
    assert nobody_can.checked(world, _roles(clerk=_SAVER | held), _CODES) == []


def test_a_role_that_gets_the_acts_right_makes_the_field_a_finding():
    world = _checking(SettingsField("probe", "rule", checks=(("probe.month.close",),)))
    assert nobody_can.checked(world, _roles(clerk=_SAVER), _CODES) == []
    given = _roles(clerk=_SAVER | {"probe.month.close"})
    assert len(nobody_can.checked(world, given, _CODES)) == 1


def test_a_module_without_money_need_not_say():
    world = _checking(SettingsField("probe", "rule"), money=False)
    assert nobody_can.checked(world, _roles(clerk=_SAVER), _CODES) == []


@pytest.mark.parametrize("money", [True, False], ids=["money", "page-says"])
def test_a_key_the_module_s_table_does_not_name_is_reported(money):
    table: dict[str, tuple[tuple[str, ...], ...]] = {"named": ()}
    world = _checking(
        *(
            SettingsField("probe", key, checks=table.get(key))
            for key in ("named", "new")
        ),
        money=money,
    )
    (line,) = nobody_can.checked(world, _roles(clerk=_SAVER), _CODES)
    assert line == "probe.rules probe/new: does not say what it checks"


def test_no_setting_is_taken_for_a_working_choice_by_default():
    """``_SETTING_CHECKS.get(key)``, with nothing to fall back on."""
    found = []
    for path in sorted(nobody_can.ROOT.glob("packages/*/src/**/*.py")):
        for node in ast.walk(ast.parse(path.read_text())):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "_SETTING_CHECKS"
                and len(node.args) > 1
            ):
                found.append(f"{path.name}:{node.lineno}")
    assert found == []


def test_the_loaded_application_has_no_setting_left_unmarked(monkeypatch):
    from dotmac_kernel.permissions import active_permissions

    from app.example.main import app

    monkeypatch.setattr(nobody_can, "_compose", lambda: app)
    world, roles = nobody_can.read()
    codes = frozenset(active_permissions().codes())
    assert nobody_can.checked(world, roles, codes) == []


# the act each of these stops or delays, as the right its code asks
_ACTS = {
    "inventory/store_request_approve_material": "inventory.store_request.ask",
    "inventory/store_request_approve_buy": "inventory.store_request.ask",
    "work_orders/review_before_approval": "work_orders.material.book",
    "procurement/quotes_sealed_until_closing": "procurement.vendor_quote.read",
    "assets/proof_needed": "assets.asset.cost | assets.valuation.book | "
    "assets.book_opening.confirm",
    "procurement/return_needs_approval": "procurement.supplier_return.send",
    "subscriptions/handover.own_by_another": "subscriptions.charged_elsewhere.say",
    "accounting.posting/hand_on_module_accounts": "accounting.journal.change",
    "accounting.posting/journal_file_month_open": "accounting.journal.change",
    "campaigns/mailing_needs_approval": "campaigns.campaign.plan",
    "network/rollout_batch": "network_control.device_rollout.change",
    "network/firmware_devices_at_once": "network_control.device_firmware.send",
    "network/login_stop_after_failures": "network_control.sending.change",
    "network/device_checks_per_hour": "network_control.device_change.change",
    "network/device_check_targets": "network_control.device_change.change",
    "network/device_check_own_ranges": "network_control.device_change.change",
}


def test_each_setting_names_the_act_its_code_stops():
    from app.example.main import app

    said = {
        f"{f.area}/{f.key}": " | ".join(" + ".join(act) for act in f.checks or ())
        for page in app.state.settings_page_registry.pages()
        for f in page.fields
    }
    assert {name: said[name] for name in _ACTS} == _ACTS
