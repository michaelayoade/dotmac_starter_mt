"""Continuity preserves multi-source and adjacency insertion order."""

from dotmac_fiber_plant._native import continuity


def test_breadth_first_order_and_shortest_hop_count():
    edges = [
        ("a", "x", "1"),
        ("a", "b", "2"),
        ("x", "t", "3"),
        ("b", "t", "4"),
        ("z", "t", "5"),
    ]
    assert continuity(edges, ["a", "z"], ["t"]) == (["z", "t"], ["5"])
    assert continuity(edges, ["a"], ["t"]) == (["a", "x", "t"], ["1", "3"])


def test_duplicates_cycles_disconnected_and_identity():
    edges = [("a", "b", "1"), ("b", "c", "2"), ("c", "a", "3")]
    assert continuity(edges, ["a", "a"], ["c"]) == (["a", "c"], ["3"])
    assert continuity(edges, ["a"], ["a"]) == (["a"], [])
    assert continuity(edges, [], ["a"]) == ([], [])
    assert continuity(edges, ["a"], ["missing"]) == ([], [])


def test_a_second_person_is_not_compulsory_for_a_plant_change() -> None:
    from dotmac_fiber_plant.approval_link import PROCESS

    assert PROCESS.default_settings.allow_own_approval is True
