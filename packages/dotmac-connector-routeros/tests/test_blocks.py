"""Blocking one address: who holds it, what is not ours, and what is refused."""

from __future__ import annotations

import pytest
from dotmac_integration.spi import ProvisionResultStatus as Status
from dotmac_integration.spi import QueryStatus
from fake_router import Router
from ros_support import apply, config, observe, read

LIST = "/ip/firewall/address-list"
LIST6 = "/ipv6/firewall/address-list"
ADDRESS = "198.51.100.7"
BLOCK = {"list": "blocked", "address": ADDRESS, "reference": "service-a"}
FIND = "router.block.find.v1"


def settings(**change: object):
    return config(block_lists=["blocked"], **change)


def block(router: Router, operation: str = "block.add", **change: object):
    body = {**BLOCK, **change}
    return apply(router.plugin(), operation, body, settings=settings())


def entry(router: Router, path: str = LIST) -> dict[str, str]:
    (row,) = router.table(path)
    return row


def test_two_services_hold_one_address_until_the_last_lets_go() -> None:
    router = Router()
    assert block(router).status is Status.SUCCEEDED
    second = block(router, reference="service-b")
    assert second.evidence["held_by"] == ["service-a", "service-b"]
    assert entry(router)["comment"] == "owned:service-a,service-b"
    first_gone = block(router, "block.remove")
    assert first_gone.error_code == "still_held"
    assert first_gone.evidence["held_by"] == ["service-b"]
    assert entry(router)["comment"] == "owned:service-b"
    last = block(router, "block.remove", reference="service-b")
    assert (last.status, last.error_code) == (Status.SUCCEEDED, None)
    assert router.table(LIST) == []


def test_done_was_not_there_and_not_ours_are_three_answers() -> None:
    router = Router()
    absent = block(router, "block.remove")
    assert (absent.error_code, absent.evidence["changed"]) == ("was_not_there", False)
    block(router)
    other = block(router, "block.remove", reference="service-z")
    assert other.error_code == "was_not_there"
    assert other.evidence["held_by"] == ["service-a"]
    assert block(router, "block.remove").error_code is None
    router.put(LIST, list="blocked", address=ADDRESS)
    there = block(router, "block.remove")
    assert (there.status, there.error_code) == (Status.TERMINAL, "listed_not_ours")
    assert there.evidence["active"] is True and len(router.table(LIST)) == 1


@pytest.mark.parametrize(
    ("operation", "code", "left"),
    [("block.add", "took_over", 1), ("block.remove", "removed_unmarked", 0)],
)
def test_an_unmarked_entry_on_a_named_list_is_taken_only_when_told(
    operation: str, code: str, left: int
) -> None:
    router = Router()
    router.put(LIST, list="blocked", address=ADDRESS)
    assert block(router, operation).error_code == "listed_not_ours"
    assert router.writes == []
    out = block(router, operation, take_unmarked=True)
    assert (out.status, out.error_code) == (Status.SUCCEEDED, code)
    assert len(router.table(LIST)) == left


@pytest.mark.parametrize(("listed", "comment"), [("blocked", "by hand"), ("other", "")])
def test_a_commented_entry_or_another_list_is_never_touched(
    listed: str, comment: str
) -> None:
    router = Router()
    router.put(LIST, list=listed, address=ADDRESS, comment=comment)
    before = router.table(LIST)
    out = block(router, "block.remove", list=listed, take_unmarked=True)
    assert out.error_code == "listed_not_ours"
    assert router.table(LIST) == before and router.writes == []


def test_only_a_named_list_can_be_blocked_on() -> None:
    out = block(Router(), list="allowed-managers")
    assert out.error_code == "list_not_named_for_blocks"


@pytest.mark.parametrize(
    ("row", "code"),
    [
        ({"disabled": "true"}, "repaired"),
        ({"dynamic": "true", "timeout": "59m"}, "repaired"),
        ({"dynamic": "true"}, "repaired"),
    ],
)
def test_blocked_means_active(row: dict[str, str], code: str) -> None:
    router = Router()
    router.put(LIST, list="blocked", address=ADDRESS, comment="owned:service-a", **row)
    out = block(router)
    assert (out.status, out.error_code) == (Status.SUCCEEDED, code)
    left = entry(router)
    assert left.get("disabled", "false") == "false" and "timeout" not in left
    assert left.get("dynamic", "false") == "false"


@pytest.mark.parametrize(
    ("address", "code"),
    [
        ("0.0.0.0/0", "address_too_wide"),
        ("::/0", "address_too_wide"),
        ("198.51.100.0/30", "address_too_wide"),
        ("2001:db8::/64", "address_too_wide"),
        ("router.example", "address_invalid"),
        ("198.51.100.7/24", "address_invalid"),
    ],
)
def test_only_single_addresses_are_blocked(address: str, code: str) -> None:
    router = Router()
    assert block(router, address=address).error_code == code
    assert router.writes == []


def test_a_small_range_only_as_a_setting_allows() -> None:
    router = Router()
    body = {**BLOCK, "address": "198.51.100.0/30"}
    wide = settings(max_block_addresses=4)
    out = apply(router.plugin(), "block.add", body, settings=wide)
    assert out.status is Status.SUCCEEDED


@pytest.mark.parametrize("own", ["192.0.2.30", "203.0.113.1"])
def test_a_routers_own_address_is_never_blocked(own: str) -> None:
    router = Router()
    router.put("/ip/address", address="203.0.113.1/24")
    out = block(router, address=own)
    assert out.error_code == "router_own_address" and router.writes == []


def test_ipv6_is_blocked_on_its_own_list() -> None:
    router = Router()
    assert block(router, address="2001:db8::7").status is Status.SUCCEEDED
    assert entry(router, LIST6)["address"] == "2001:db8::7/128"


@pytest.mark.parametrize(
    ("fault", "status", "writes"),
    [
        ("lose_answer", Status.SUCCEEDED, 1),
        ("lose_request", Status.AMBIGUOUS, 1),
        ("slow_read_back", Status.AMBIGUOUS, 1),
        ("refuse", Status.TERMINAL, 1),
        ("offline", Status.RETRYABLE, 0),
        ("wrong_login", Status.RETRYABLE, 0),
    ],
)
def test_block_faults(fault: str, status: Status, writes: int) -> None:
    router = Router()
    setattr(router, fault, True)
    out = block(router)
    assert out.status is status, out.error_code
    assert len(router.writes) == writes


def test_a_repeat_writes_nothing_and_observe_reads() -> None:
    router = Router()
    block(router)
    assert block(router).evidence["changed"] is False and len(router.writes) == 1
    seen = observe(router.plugin(), "block.add", BLOCK, settings=settings())
    assert seen.status is Status.SUCCEEDED


def test_a_write_another_process_undoes_is_asked_again() -> None:
    router = Router()
    original = router.put

    def vanishing(path: str, **row: str) -> str:
        number = original(path, **row)
        router.tables[path] = []
        return number

    router.put = vanishing  # type: ignore[method-assign]
    out = block(router)
    assert (out.status, out.error_code) == (Status.RETRYABLE, "changed_meanwhile")


def test_where_an_address_is_blocked_over_all_lists() -> None:
    router = Router()
    router.put(LIST, list="blocked", address=ADDRESS, comment="owned:service-a")
    router.put(LIST, list="old", address=ADDRESS, comment="by hand, a name")
    router.put(LIST, list="blocked", address="198.51.100.4/30", disabled="true")
    router.put(LIST, list="blocked", address="198.51.100.9")
    wide = settings(max_block_addresses=4)
    out = read(router.plugin(), FIND, {"address": ADDRESS}, settings=wide)
    assert out.status is QueryStatus.SUCCEEDED
    entries = out.observation["entries"]
    assert [(e["list"], e["ours"], e["active"]) for e in entries] == [
        ("blocked", True, True),
        ("old", False, True),
        ("blocked", False, False),
    ]
    assert "by hand" not in repr(out.observation)


@pytest.mark.parametrize(
    ("values", "code"),
    [
        ({"chain": "forward", "action": "drop"}, "rule_without_condition"),
        ({"chain": "forward", "action": "drop", "src-address-list": "x"}, None),
    ],
)
def test_general_rules_cannot_stop_everything(values, code) -> None:
    body = {
        "resource": "firewall_filter",
        "key": "k",
        "values": values,
        "expect": "absent",
    }
    out = apply(Router().plugin(), "row.ensure", body, settings=settings())
    assert out.error_code == code


def test_a_block_list_is_not_edited_as_rows() -> None:
    body = {
        "resource": "firewall_address_list",
        "key": "k",
        "values": {"list": "blocked", "address": ADDRESS},
        "expect": "absent",
    }
    router = Router()
    out = apply(router.plugin(), "row.ensure", body, settings=settings())
    assert out.error_code == "use_block_operation" and router.writes == []
