"""The figure counts in the size the allocator gives out. Written new, not
run."""

from __future__ import annotations

from types import SimpleNamespace

from dotmac_ipam.fullness import _size
from dotmac_ipam.prefixes import delegation_length


def _of(cidr: str, chosen: int | None) -> int | None:
    return _size(
        cidr, delegation_length(SimpleNamespace(delegation_prefix_length=chosen))
    )  # type: ignore[arg-type]


def test_an_ipv6_range_counts_in_the_allocators_size() -> None:
    assert _of("2001:db8::/48", None) == 65536
    assert _of("2001:db8::/48", 56) == 256
    assert _of("2001:db8::/80", None) is None  # smaller than what is given


def test_an_ipv4_range_counts_its_hosts() -> None:
    assert _of("192.0.2.0/24", None) == 254
