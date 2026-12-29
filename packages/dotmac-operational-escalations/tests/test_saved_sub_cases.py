"""The module raises like today's Sub code on the same made-up cases.

`cases/sub_saved_cases.json` was produced by running today's Sub escalation
code (see `cases/generate_sub_cases.py.txt`). Here the same steps run through
the module, with the severity words mapped by the test the way the move tool
would. A difference not listed in `cases/wanted_differences.json` is a fault.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from dotmac_operational_escalations import (
    Conflict,
    DraftPolicyVersion,
    EscalationEvent,
    ImportPolicy,
    ImportVersion,
    PolicyVersionState,
    SavePolicy,
    STARTING_SEVERITIES,
    SettleEscalation,
    Subject,
    acknowledge_escalation,
    activate_version,
    cancel_for_subject,
    draft_version,
    history_for,
    import_policy,
    open_for,
    raise_for_event,
    resolve_escalation,
    save_policy,
    set_severities,
)

HERE = Path(__file__).parent / "cases"
CASES = json.loads((HERE / "sub_saved_cases.json").read_text())["cases"]
WANTED = {d["case"]: d for d in json.loads((HERE / "wanted_differences.json").read_text())["differences"]}
T0 = datetime(2030, 1, 10, 9, 0, tzinfo=UTC)
def load(db, scope, case):
    set_severities(db, scope=scope, words=STARTING_SEVERITIES)
    codes = {}
    known = {w.word for w in STARTING_SEVERITIES}
    for p in case["policies"]:
        if not p.get("is_active", True):
            continue
        if p.get("min_severity") and p["min_severity"].strip().lower() not in known:
            # An older policy with a minimum the order does not hold: imported as it is.
            version_id = uuid.uuid4()
            pid = import_policy(
                db, scope=scope,
                command=ImportPolicy(
                    uuid.uuid4(), p["name"], p["name"], p.get("entity_type"), p.get("trigger"),
                    versions=(ImportVersion(
                        version_id, 1, p.get("level", 1), ("EMAIL",), PolicyVersionState.ACTIVE,
                        minimum_severity=p["min_severity"],
                        minimum_affected=p.get("min_affected_customers"),
                        activated_at=T0 - timedelta(days=1),
                    ),),
                ),
            )
            codes[pid] = (p["name"], p.get("level", 1))
            continue
        pid = save_policy(
            db, scope=scope,
            command=SavePolicy(p["name"], p["name"], p.get("entity_type"), p.get("trigger")),
            expected_version=None,
        )
        try:
            v = draft_version(
                db, scope=scope,
                command=DraftPolicyVersion(
                    policy_id=pid, level=p.get("level", 1), channels=("EMAIL",),
                    minimum_severity=p.get("min_severity"),
                    minimum_affected=p.get("min_affected_customers"),
                ),
            )
        except Conflict:
            continue  # refused: listed for staff (a listed difference)
        activate_version(db, scope=scope, version_id=v.id, at=T0 - timedelta(days=1))
        codes[pid] = (p["name"], p.get("level", 1))
    return codes


def replay(db, scope, case):
    codes = load(db, scope, case)
    out = []
    for n, step in enumerate(case["steps"]):
        subject = Subject(step["entity_type"], step["entity"])
        when = T0 + timedelta(minutes=step["at"])
        op = step["op"]
        if op == "emit":
            res = raise_for_event(
                db, scope=scope,
                event=EscalationEvent(
                    step["entity_type"], step["entity"], step["trigger"], f"k{n}", when,
                    severity=step.get("severity"), affected=step.get("affected"),
                ),
            )
            by_id = {v.id: v.policy_id for v in history_for(db, scope=scope, subject=subject)}
            new = {codes[by_id[i]] for i in res.raised}
            matched = new | {codes[s.policy_id] for s in res.skipped if s.reason == "already_open"}
            out.append({
                "matched": [m[0] for m in sorted(matched, key=lambda m: (m[1], m[0]))],
                "events": [
                    {"policy": m[0], "level": m[1], "new": m in new}
                    for m in sorted(matched, key=lambda m: (m[1], m[0]))
                ],
            })
        elif op in ("ack", "resolve"):
            rows = [v for v in open_for(db, scope=scope, subjects=[subject]).get(subject, ()) if v.trigger == step["trigger"]]
            for v in rows:
                cmd = SettleEscalation(v.id, "actor", "done", when)
                (acknowledge_escalation if op == "ack" else resolve_escalation)(db, scope=scope, command=cmd)
            out.append({"changed": len(rows)})
        else:
            before = open_for(db, scope=scope, subjects=[subject]).get(subject, ())
            cancel_for_subject(
                db, scope=scope, subject_type=subject.subject_type,
                subject_reference=subject.subject_reference, at=when, reason="x",
                trigger=step.get("trigger"),
            )
            names = sorted(codes[v.policy_id][0] for v in before if v.status.value == "OPEN" and (not step.get("trigger") or v.trigger == step["trigger"]))
            out.append({"cancelled": names})
    return out


@pytest.mark.parametrize("case", CASES, ids=[c["name"][:60] for c in CASES])
def test_the_module_does_what_sub_did(db, scope, case):
    got = replay(db, scope, case)
    if case["name"] in WANTED:
        assert got != case["today"], "a listed difference no longer differs: remove it"
        assert got == WANTED[case["name"]]["new"]
        return
    assert got == case["today"]


def test_every_wanted_difference_names_a_saved_case():
    assert set(WANTED) <= {c["name"] for c in CASES}


def test_an_unlisted_difference_would_fail(db, scope):
    case = json.loads(json.dumps(CASES[0]))
    case["today"][0]["events"][0]["level"] = 9
    assert replay(db, scope, case) != case["today"]
