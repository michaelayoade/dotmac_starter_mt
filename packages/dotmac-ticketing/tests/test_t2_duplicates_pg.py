# ruff: noqa: E501, F811, C408  (long lines kept whole by `# fmt: skip`; fixtures imported)
"""T2: duplicate scoring, as saved cases made from today's Sub scoring tests (with
made-up rows), plus the settings that drive it."""

from __future__ import annotations

import dataclasses
import json
import uuid
from pathlib import Path

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_ticketing import (
    actions,
    categories,
    duplicates,
)
from dotmac_ticketing import (
    settings as tenant_settings,
)
from dotmac_ticketing.contracts import (
    CreateTicket,
    DuplicateProbe,
    DuplicateWeights,
    LinkKind,
    LinkRef,
    SaveCategory,
    Status,
)
from test_core_ports_pg import (  # noqa: F401  (fixtures and helpers)
    STAFF,
    _no_reason_needed,
    _reasons,
    admin,
    app,
    database,
    holds_all,
    kit,
    tenant,
)
from ticketing_support import tenant_session

CASES = json.loads(
    (Path(__file__).parent / "saved_cases" / "duplicates.json").read_text()
)
ID_KINDS = {"customer", "account", "person", "lead"}
WEIGHTS = DuplicateWeights(
    links=(("customer", 40), ("account", 20), ("person", 20), ("lead", 15), ("base_station", 35), ("infrastructure", 45)),
    exclusive=("base_station", "infrastructure"),
    similar_required=("infrastructure",),
)  # fmt: skip


def S(tenant):
    return TenantScope(tenant)


def ref(kind, value):
    if kind in ID_KINDS:
        return LinkRef(kind, ref_id=uuid.uuid5(uuid.NAMESPACE_DNS, value))
    return LinkRef(kind, ref_text=value)


def wired(ports):
    kinds = tuple(LinkKind(k, k) for k in [*ID_KINDS, "base_station", "infrastructure"])
    return dataclasses.replace(ports, link_kinds=kinds)


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_saved_case(case, app, tenant, kit):
    ports = wired(kit[0])
    with tenant_session(app, tenant) as db:
        _no_reason_needed(db, S(tenant))
        made: dict[str, uuid.UUID] = {}
        codes = {x["category"] for x in case["tickets"] if x["category"]} | {case["probe"]["category"]} - {None}  # fmt: skip
        for code in sorted(codes):
            categories.save_category(db, scope=S(tenant), actor=STAFF, holds=holds_all, category=SaveCategory(code=code, name=code), expected_version=None)  # fmt: skip
        for item in case["tickets"]:
            t = actions.open_ticket(
                db, scope=S(tenant), actor=STAFF, holds=holds_all, ports=ports, key=uuid.uuid4().hex,
                command=CreateTicket(title=item["title"], description=item["description"], category_code=item["category"], tags=tuple(item["tags"]) or None, links=tuple(ref(*x) for x in item["links"])),
            ).ticket  # fmt: skip
            if item["status"] != "open":
                actions.move_ticket(db, scope=S(tenant), actor=STAFF, holds=holds_all, ticket_id=t.id, expected_version=t.version, target=Status(item["status"]), ports=ports)  # fmt: skip
            made[item["ref"]] = t.id
        probe = case["probe"]
        settings = dataclasses.replace(tenant_settings.read_settings(db, scope=S(tenant)), duplicate_weights=WEIGHTS)  # fmt: skip
        found = duplicates.find_duplicates(
            db, scope=S(tenant), settings=settings, ports=ports,
            probe=DuplicateProbe(title=probe["title"], description=probe["description"], category_code=probe["category"], tags=tuple(probe["tags"]), links=tuple(ref(*x) for x in probe["links"]), exclude_ticket_id=made.get(probe["exclude"]) if probe["exclude"] else None),
        )  # fmt: skip
        by_ref = {v: k for k, v in made.items()}
        got = [by_ref[m.ticket_id] for m in found]
        if "expect_count" in case:
            assert len(found) == case["expect_count"]
            assert not set(case["expect_not"]) & set(got)
            assert [m.score for m in found] == sorted(
                (m.score for m in found), reverse=True
            )
        else:
            assert got == [e["ref"] for e in case["expect"]], found
            for match, want in zip(found, case["expect"], strict=True):
                for reason in want["reasons"]:
                    assert reason in match.reasons, (reason, match.reasons)
                assert match.score >= want.get("min_score", 55)
                assert match.score <= want.get("max_score", 100)
                if "likely" in want:
                    assert match.likely is want["likely"]
        db.rollback()


def test_settings_drive_the_scoring_and_are_stored_with_their_weights(app, tenant, kit):
    ports = wired(kit[0])
    with tenant_session(app, tenant) as db:
        _no_reason_needed(db, S(tenant))
        t = actions.open_ticket(db, scope=S(tenant), actor=STAFF, holds=holds_all, ports=ports, key=uuid.uuid4().hex, command=CreateTicket(title="Router keeps rebooting")).ticket  # fmt: skip
        probe = DuplicateProbe(title="Router keeps rebooting")
        assert [m.ticket_id for m in duplicates.find_duplicates(db, scope=S(tenant), probe=probe, ports=ports)] == [t.id]  # fmt: skip
        current = tenant_settings.ensure_defaults(db, scope=S(tenant))
        saved = tenant_settings.save_settings(
            db, scope=S(tenant), actor=STAFF, holds=holds_all, expected_version=current.version,
            settings=dataclasses.replace(current, duplicate_warn=95, duplicate_likely=99, duplicate_weights=WEIGHTS),
        )  # fmt: skip
        again = tenant_settings.read_settings(db, scope=S(tenant))
        assert (
            again.duplicate_weights == WEIGHTS and saved.version == current.version + 1
        )
        # an unlinked ticket with a strong match is raised to the warning bar
        (match,) = duplicates.find_duplicates(
            db, scope=S(tenant), probe=probe, ports=ports
        )
        assert (match.score, match.likely) == (95, False)
        assert duplicates.find_duplicates(db, scope=S(tenant), probe=DuplicateProbe(title="")) == ()  # fmt: skip
        db.rollback()
