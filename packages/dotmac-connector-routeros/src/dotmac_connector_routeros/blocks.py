"""Blocking one address: an entry in an address list, held by named references.

The entry carries ``<owner mark>:<ref>,<ref>``. Each block adds its own
reference, an unblock takes only its own away, and the entry goes with the last.
An entry without a comment on one of the configured lists may be taken over or
removed when the order says so; any other entry that is not ours is reported and
never touched. "Blocked" means active: not disabled and not expiring.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Callable, Mapping
from typing import Final

from dotmac_integration.spi import ProvisioningResult
from dotmac_integration.spi import ProvisionResultStatus as Status

from dotmac_connector_routeros.changes import Refused, Session, result
from dotmac_connector_routeros.connection import Router
from dotmac_connector_routeros.errors import Lost, NotSent, Rejected, RouterError
from dotmac_connector_routeros.wire import Row, Wire

BLOCK_OPERATIONS: Final = ("block.add", "block.remove")
MENUS: Final = {4: "/ip/firewall/address-list", 6: "/ipv6/firewall/address-list"}
ADDRESS_MENUS: Final = {4: "/ip/address", 6: "/ipv6/address"}
MAX_HOLDERS: Final = 64
_REFERENCE: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_LIST: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}$")

Network = ipaddress.IPv4Network | ipaddress.IPv6Network


def network(text: object, limit: int) -> Network:
    """A numeric address or a range no larger than ``limit`` addresses."""
    if not isinstance(text, str) or "%" in text:
        raise Refused(Status.TERMINAL, "address_invalid")
    try:
        found = ipaddress.ip_network(text, strict=True)
    except ValueError:
        raise Refused(Status.TERMINAL, "address_invalid") from None
    if found.prefixlen == 0 or found.num_addresses > limit:
        raise Refused(Status.TERMINAL, "address_too_wide")
    return found


def stored(found: Network) -> str:
    """The text the router keeps: a single IPv4 host has no prefix."""
    if found.version == 4 and found.num_addresses == 1:
        return str(found.network_address)
    return str(found)


def holders(row: Mapping[str, str], mark: str) -> list[str] | None:
    """Who holds an entry of ours; ``None`` when it is not ours."""
    comment = row.get("comment", "")
    if not comment.startswith(f"{mark}:"):
        return None
    return [ref for ref in comment[len(mark) + 1 :].split(",") if ref]


def active(row: Mapping[str, str]) -> bool:
    return (
        row.get("disabled", "false") != "true"
        and row.get("dynamic", "false") != "true"
        and "timeout" not in row
    )


class BlockChange:
    """``{"list", "address", "reference"}`` and optionally ``"take_unmarked"``."""

    unreadable = False

    def __init__(
        self, operation: str, body: Mapping[str, object], router: Router
    ) -> None:
        wanted = {"list", "address", "reference"}
        if set(body) - {"take_unmarked"} != wanted:
            raise Refused(Status.TERMINAL, "invalid_step")
        name, reference = body["list"], body["reference"]
        take = body.get("take_unmarked", False)
        if (
            not isinstance(name, str)
            or not _LIST.fullmatch(name)
            or not isinstance(reference, str)
            or not _REFERENCE.fullmatch(reference)
            or not isinstance(take, bool)
        ):
            raise Refused(Status.TERMINAL, "invalid_step")
        self.adding = operation == "block.add"
        self.router = router
        self.list = name
        self.reference = reference
        self.mark = router.owner_mark
        self.ours_list = name in router.block_lists
        self.take = take and self.ours_list
        if self.adding:
            if not self.ours_list:
                raise Refused(Status.TERMINAL, "list_not_named_for_blocks")
            limit = router.max_block_addresses
        else:  # removing harms nothing, so any range we once made can go
            limit = 1 << 16
        self.network = network(body["address"], limit)
        self.address = stored(self.network)
        self.menu = MENUS[self.network.version]
        #: a write was attempted; one was answered; an entry was taken away
        self._trying = self._wrote = self._removed = False

    def _rows(self, wire: Wire) -> list[Row]:
        return wire.rows(self.menu, {"list": self.list, "address": self.address})

    def _split(self, rows: list[Row]) -> tuple[list[Row], list[Row]]:
        ours = [r for r in rows if holders(r, self.mark) is not None]
        return ours, [r for r in rows if holders(r, self.mark) is None]

    def _refs(self, rows: list[Row]) -> set[str]:
        return {ref for r in rows for ref in holders(r, self.mark) or ()}

    def holds(self, wire: Wire) -> str | None:
        ours, others = self._split(self._rows(wire))
        if self.adding:
            for row in ours:
                if self.reference in (holders(row, self.mark) or ()) and active(row):
                    return row.get(".id", self.mark)
            return None
        if self.reference in self._refs(ours):
            return None
        if self.take and any(not r.get("comment") for r in others):
            return None
        return self.mark

    def _own_address(self, wire: Wire) -> None:
        """A router is never told to block itself."""
        own = [self.router.address]
        own += [
            row.get("address", "").split("/")[0]
            for row in wire.rows(ADDRESS_MENUS[self.network.version])
        ]
        for text in own:
            try:
                address = ipaddress.ip_address(text)
            except ValueError:
                continue
            if address in self.network:
                raise Refused(Status.TERMINAL, "router_own_address")

    def _not_ours(self, others: list[Row]) -> ProvisioningResult:
        return result(
            Status.TERMINAL,
            "listed_not_ours",
            changed=False,
            active=any(active(r) for r in others),
        )

    def _comment(self, refs: set[str]) -> str:
        if len(refs) > MAX_HOLDERS:
            raise Refused(Status.TERMINAL, "too_many_holders")
        return f"{self.mark}:{','.join(sorted(refs))}"

    def _write(self, call: Callable[..., None], *args: object) -> None:
        self._trying = True
        call(*args)
        self._wrote = True

    def _add(self, wire: Wire, comment: str) -> None:
        entry = {"list": self.list, "address": self.address, "comment": comment}
        self._write(wire.add, self.menu, entry)

    def _remove(self, wire: Wire, rows: list[Row]) -> None:
        for row in rows:
            self._removed = True
            self._write(wire.remove, self.menu, row[".id"])

    def _keep_one(self, wire: Wire, rows: list[Row], comment: str) -> None:
        """One permanent, enabled entry with ``comment`` in place of ``rows``."""
        lasting = [r for r in rows if r.get("dynamic") != "true" and "timeout" not in r]
        if not lasting:  # an expiring entry cannot be made permanent: replace it
            self._remove(wire, rows)
            self._add(wire, comment)
        else:
            values = {"comment": comment, "disabled": "false"}
            self._write(wire.set, self.menu, lasting[0][".id"], values)
            for row in rows:
                if row is not lasting[0]:
                    self._write(wire.remove, self.menu, row[".id"])

    def _plan(
        self, wire: Wire
    ) -> tuple[ProvisioningResult | None, str | None, list[str]]:
        """``(final answer)`` or, after writing, ``(None, code, holders)``."""
        rows = self._rows(wire)
        ours, others = self._split(rows)
        held = self._refs(ours)
        unmarked = [r for r in others if not r.get("comment")]
        if self.adding:
            return self._plan_add(wire, ours, others, unmarked, held)
        return self._plan_remove(wire, ours, others, unmarked, held)

    def _plan_add(
        self,
        wire: Wire,
        ours: list[Row],
        others: list[Row],
        unmarked: list[Row],
        held: set[str],
    ) -> tuple[ProvisioningResult | None, str | None, list[str]]:
        self._own_address(wire)
        refs = held | {self.reference}
        if ours:
            works = any(active(r) for r in ours)
            if self.reference in held and works:
                done = result(
                    Status.SUCCEEDED,
                    ref=ours[0].get(".id", self.mark),
                    changed=False,
                    held_by=sorted(held),
                )
                return done, None, []
            self._keep_one(wire, ours, self._comment(refs))
            return None, None if works else "repaired", sorted(refs)
        if others:
            if not (self.take and len(unmarked) == len(others)):
                return self._not_ours(others), None, []
            self._keep_one(wire, unmarked, self._comment(refs))
            return None, "took_over", sorted(refs)
        self._add(wire, self._comment(refs))
        return None, None, sorted(refs)

    def _plan_remove(
        self,
        wire: Wire,
        ours: list[Row],
        others: list[Row],
        unmarked: list[Row],
        held: set[str],
    ) -> tuple[ProvisioningResult | None, str | None, list[str]]:
        def nothing(code: str) -> tuple[ProvisioningResult, None, list[str]]:
            done = result(
                Status.SUCCEEDED,
                code,
                self.mark,
                changed=False,
                held_by=sorted(held),
            )
            return done, None, []

        if ours:
            if self.reference not in held:
                return nothing("was_not_there")
            left = held - {self.reference}
            if left:
                self._keep_one(wire, ours, self._comment(left))
                return None, "still_held", sorted(left)
            self._remove(wire, ours)
            if self.take and unmarked:
                self._remove(wire, unmarked)
            return None, "listed_not_ours_remains" if others else None, []
        if not others:
            return nothing("was_not_there")
        if not (self.take and len(unmarked) == len(others)):
            return self._not_ours(others), None, []
        self._remove(wire, unmarked)
        return None, "removed_unmarked", []

    def apply(self, session: Session) -> ProvisioningResult:
        wire = session.wire
        refused = lost = False
        code: str | None = None
        held: list[str] = []
        try:
            final, code, held = self._plan(wire)
            if final is not None:
                return final
        except Rejected:
            refused = True
        except NotSent as exc:
            if not self._wrote:
                return result(Status.RETRYABLE, exc.code)
            lost = True
        except Lost as exc:
            if not self._trying:  # the reading failed: nothing was written
                return result(Status.RETRYABLE, exc.code)
            lost = True
        # Read the entry again, whatever the write answered.
        try:
            fresh = wire if refused else session.again()
            try:
                found = self.holds(fresh)
            finally:
                if fresh is not wire:
                    fresh.close()
        except RouterError:
            return result(Status.AMBIGUOUS, "outcome_unknown")
        if found is not None and not refused:
            return result(Status.SUCCEEDED, code, found, changed=True, held_by=held)
        if self._removed:  # a replaced entry may be missing: put it back
            return result(Status.RETRYABLE, "changed_meanwhile")
        if refused:
            return result(Status.TERMINAL, "router_refused")
        if lost:
            return result(Status.AMBIGUOUS, "read_back_differs")
        return result(Status.RETRYABLE, "changed_meanwhile")


__all__ = [
    "BLOCK_OPERATIONS",
    "BlockChange",
    "MENUS",
    "active",
    "holders",
    "network",
    "stored",
]
