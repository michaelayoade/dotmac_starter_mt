"""Accounting 0.1.0a4: the posting-intake contract (GAP-7 A1), contract only."""

from __future__ import annotations

import copy
from datetime import date
from zoneinfo import ZoneInfo

import jsonschema
import pytest
from dotmac_accounting import posting_conformance as kit
from dotmac_accounting.contracts import AccountClass, PostingConfigRefused
from dotmac_accounting.posting_catalogue import (
    CatalogueError,
    RoleCatalogue,
    RoleCatalogueRegistry,
)
from dotmac_accounting.posting_contract import (
    SCHEMA_DIGEST_V1,
    SCHEMA_ID_V1,
    ContractViolation,
    PostingConsequenceV1,
    PostingIntake,
    canonical_json_bytes,
    consequence_schema_v1,
    digest_of_document,
    schema_digest,
    seal_payload,
    validate_payload,
)
from dotmac_accounting.posting_settings import (
    DEFAULT_TIMING_ROWS,
    STATIC_SPECS,
    command_owned_keys,
    parse_timing_rows,
    posting_setting_specs,
    timing_in_force,
)
from dotmac_kernel.settings_resolver import validate_spec_value

#: The design section 2.3 billing catalogue, as the DATA a producer publishes.
BILLING_CATALOGUE = {
    "owner": "billing",
    "version": "1",
    "roles": [
        {"role": "receivable", "allowed_classes": ["ASSET"]},
        {"role": "customer_credit", "allowed_classes": ["LIABILITY"]},
        {"role": "prepaid_funding", "allowed_classes": ["LIABILITY"]},
        {
            "role": "revenue",
            "mapping_keys": ["revenue_class"],
            "allowed_classes": ["REVENUE"],
            "wildcard_allowed": True,
        },
        {
            "role": "output_tax_unsettled",
            "mapping_keys": ["tax_code_id", "treatment_code"],
            "required_keys": ["document_issued_on"],
            "allowed_classes": ["LIABILITY"],
            "tax_phase": "deferred",
        },
        {
            "role": "output_tax_settled",
            "mapping_keys": ["tax_code_id", "treatment_code"],
            "required_keys": ["document_issued_on"],
            "allowed_classes": ["LIABILITY"],
            "tax_phase": "due",
        },
        {
            "role": "withholding_receivable",
            "mapping_keys": ["tax_code_id"],
            "allowed_classes": ["ASSET"],
        },
        {
            "role": "opening_clearing",
            "mapping_keys": ["lane"],
            "allowed_classes": ["ANY"],
            "wildcard_allowed": True,
        },
        {
            "role": "cash",
            "mapping_keys": ["destination", "source"],
            "allowed_classes": ["ASSET"],
            "wildcard_allowed": True,
        },
    ],
}


def _catalogue() -> RoleCatalogue:
    return RoleCatalogue.from_data(BILLING_CATALOGUE)


# ---- schema and digest ------------------------------------------------------


def test_published_schema_hashes_to_the_pinned_digest() -> None:
    assert schema_digest(consequence_schema_v1()) == SCHEMA_DIGEST_V1
    assert len(SCHEMA_DIGEST_V1) == 64
    assert consequence_schema_v1()["$id"] == SCHEMA_ID_V1


def test_schema_digest_is_sensitive_to_any_schema_change() -> None:
    changed = consequence_schema_v1()
    changed["properties"]["minor_units"]["maximum"] = 7
    assert schema_digest(changed) != SCHEMA_DIGEST_V1


def test_golden_digests_are_pinned_and_stable() -> None:
    payloads = kit.golden_payloads()
    assert {n: p["digest"] for n, p in payloads.items()} == dict(kit.GOLDEN_DIGESTS)
    for payload in payloads.values():
        assert digest_of_document(payload) == payload["digest"]
        assert PostingConsequenceV1.from_payload(payload).to_payload() == payload


def test_digest_ignores_key_order_and_offsets_but_not_content() -> None:
    golden = kit.golden_payloads()
    # The non-canonical vector (unsorted keys, +01:00, "1.0") is canonicalised;
    # its own digest differs from post_invoice only through the source identity.
    assert golden["non_canonical_input"]["exchange_rate"] == "1"
    assert golden["non_canonical_input"]["occurred_at"] == "2026-12-01T10:00:00.000000Z"
    keys = golden["non_canonical_input"]["lines"][2]["keys"]
    assert keys == sorted(keys)
    changed = copy.deepcopy(kit.logical_vectors()["post_invoice"])
    changed["lines"][0]["amount"] += 1
    assert seal_payload(changed)["digest"] != golden["post_invoice"]["digest"]


def test_line_order_is_significant_to_the_digest() -> None:
    logical = kit.logical_vectors()["post_invoice"]
    swapped = copy.deepcopy(logical)
    swapped["lines"][0], swapped["lines"][1] = swapped["lines"][1], swapped["lines"][0]
    assert seal_payload(swapped)["digest"] != seal_payload(logical)["digest"]


def test_tampered_digest_is_refused() -> None:
    payload = copy.deepcopy(kit.golden_payloads()["post_invoice"])
    payload["lines"][0]["amount"] += 1
    with pytest.raises(ContractViolation) as exc:
        PostingConsequenceV1.from_payload(payload)
    assert ("$.digest", "digest_mismatch") in exc.value.violations


def test_canonical_json_is_pinned_to_its_rules() -> None:
    assert canonical_json_bytes({"b": [1, "é"], "a": None}) == (
        '{"a":null,"b":[1,"é"]}'.encode()
    )
    with pytest.raises(ValueError):
        canonical_json_bytes({"x": float("nan")})


# ---- wire validation ---------------------------------------------------------


@pytest.mark.parametrize("name", sorted(kit.broken_vectors()))
def test_every_broken_vector_is_refused_with_its_code(name: str) -> None:
    payload, code = kit.broken_vectors()[name]
    assert code in {c for _, c in validate_payload(payload)}
    with pytest.raises(ContractViolation):
        PostingConsequenceV1.from_payload(payload)


def test_violations_never_echo_values() -> None:
    payload, _ = kit.broken_vectors()["float_amount"]
    assert "1075.5" not in str(ContractViolation(validate_payload(payload)))


def test_hand_validator_agrees_with_the_published_schema() -> None:
    validator = jsonschema.Draft202012Validator(consequence_schema_v1())
    jsonschema.Draft202012Validator.check_schema(consequence_schema_v1())
    for name, payload in kit.golden_payloads().items():
        assert not validate_payload(payload), name
        assert not list(validator.iter_errors(payload)), name
    for name, (payload, _code) in kit.broken_vectors().items():
        if name in {"duplicate_key_name", "lone_surrogate", "instant_overflow"}:
            # not expressible in JSON Schema (pair-name uniqueness, UTF-8
            # encodability, calendar range); the wire validator enforces them
            continue
        assert list(validator.iter_errors(payload)), f"schema accepted {name}"


# ---- integrity helpers and kit ----------------------------------------------


def test_balance_and_business_date_helpers() -> None:
    message = PostingConsequenceV1.from_payload(kit.golden_payloads()["post_invoice"])
    assert message.unbalanced_by() == 0
    assert message.business_date_in(ZoneInfo("Africa/Lagos")) == date(2026, 12, 1)
    late = PostingConsequenceV1.from_payload(
        seal_payload(
            {
                **kit.logical_vectors()["post_invoice"],
                "occurred_at": "2026-12-01T23:30:00.000000Z",
            }
        )
    )
    assert late.business_date_in(ZoneInfo("Africa/Lagos")) == date(2026, 12, 2)
    assert late.business_date_in(ZoneInfo("UTC")) == date(2026, 12, 1)


def test_unbalanced_message_is_wire_valid_but_reported() -> None:
    logical = copy.deepcopy(kit.logical_vectors()["post_invoice"])
    logical["lines"][0]["amount"] += 1
    report = kit.check_payload(seal_payload(logical), catalogue=_catalogue())
    assert not report.ok and report.unbalanced_by == 1 and not report.violations


def test_kit_accepts_the_golden_vectors_against_the_billing_catalogue() -> None:
    for name, payload in kit.golden_payloads().items():
        report = kit.check_payload(payload, catalogue=_catalogue())
        assert report.ok, (name, report)


def test_kit_reports_undeclared_roles_and_bad_keys() -> None:
    logical = copy.deepcopy(kit.logical_vectors()["post_invoice"])
    logical["lines"][1]["role"] = "mystery"
    report = kit.check_payload(seal_payload(logical), catalogue=_catalogue())
    assert report.undeclared_roles == ("mystery",)
    logical = copy.deepcopy(kit.logical_vectors()["post_invoice"])
    logical["lines"][2]["keys"] = [["tax_code_id", "vat-std"]]
    report = kit.check_payload(seal_payload(logical), catalogue=_catalogue())
    assert ("output_tax_unsettled", "required_key_missing") in report.key_problems


def test_kit_pin_and_roundtrip_are_non_vacuous() -> None:
    kit.assert_schema_pin(SCHEMA_DIGEST_V1)
    with pytest.raises(AssertionError):
        kit.assert_schema_pin("0" * 64)
    kit.assert_roundtrip(seal_payload)
    with pytest.raises(AssertionError):
        kit.assert_roundtrip(
            lambda logical: {**seal_payload(logical), "partition_key": "x"}
        )

    def lazy(logical):  # a producer that forgets to canonicalise key order
        out = seal_payload(logical)
        out["digest"] = "f" * 64
        return out

    with pytest.raises(AssertionError):
        kit.assert_roundtrip(lazy)
    kit.assert_refuses_broken(lambda p: bool(validate_payload(p)))
    with pytest.raises(AssertionError):
        kit.assert_refuses_broken(lambda p: False)


def test_protocol_is_runtime_checkable_and_engineless() -> None:
    assert not isinstance(object(), PostingIntake)
    import dotmac_accounting.posting_contract as contract

    assert not hasattr(contract, "receive")


# ---- catalogue ---------------------------------------------------------------


def test_catalogue_data_round_trips_and_digest_is_stable() -> None:
    first = _catalogue()
    again = RoleCatalogue.from_data(first.to_data())
    assert first.digest() == again.digest()
    assert first.roles["revenue"].admits_class(AccountClass.REVENUE)
    assert not first.roles["revenue"].admits_class(AccountClass.LIABILITY)


def test_catalogue_registry_refuses_a_conflicting_reregistration() -> None:
    registry = RoleCatalogueRegistry()
    registry.register(_catalogue())
    registry.register(_catalogue())  # identical: idempotent
    other = copy.deepcopy(BILLING_CATALOGUE)
    other["roles"].append({"role": "extra", "allowed_classes": ["ANY"]})
    with pytest.raises(CatalogueError):
        registry.register(RoleCatalogue.from_data(other))
    with pytest.raises(CatalogueError):
        registry.get("nobody")


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d["roles"].append(dict(d["roles"][0])),
        lambda d: d["roles"][0].update(allowed_classes=["NOPE"]),
        lambda d: d["roles"][0].update(wildcard_allowed=True),
        lambda d: d["roles"][0].update(unknown=1),
        lambda d: d["roles"][3].update(tax_phase="deferred"),
    ],
)
def test_malformed_catalogue_data_is_refused(mutate) -> None:
    data = copy.deepcopy(BILLING_CATALOGUE)
    mutate(data)
    with pytest.raises(CatalogueError):
        RoleCatalogue.from_data(data)


# ---- settings declarations ----------------------------------------------------


def test_every_declared_default_satisfies_its_own_spec() -> None:
    for spec in posting_setting_specs(["billing"]):
        validate_spec_value(spec, spec.default)


def test_product_defaults_fail_closed() -> None:
    by_key = {s.key: s for s in posting_setting_specs(["billing"])}
    assert by_key["rules.billing"].default == {}
    assert by_key["rules.billing"].inherits is False
    assert by_key["enabled.billing"].default is False
    assert "rules_dual_control" not in by_key  # dropped until its mechanism exists
    assert by_key["output_tax_timing"].inherits is False
    assert by_key["closed_period_policy"].default == "next_open_period"
    assert by_key["opening_items"].default == "clearing"
    assert by_key["journal_number_prefix"].default == "PST-"
    assert [
        by_key[k].default
        for k in (
            "settle_seconds",
            "resummarize_days",
            "rescan_days",
            "rescan_batch",
            "history_floor",
        )
    ] == [300, 45, 7, 24, "2000-01-01"]
    assert by_key["output_tax_timing"].default == [
        {"effective_from": "2000-01-01", "timing": "at_issue"}
    ]
    assert {s.key for s in STATIC_SPECS} <= set(by_key)


@pytest.mark.parametrize(
    ("key", "bad"),
    [
        ("closed_period_policy", "someday"),
        ("opening_items", "maybe"),
        ("posting_timezone", "Mars/Olympus"),
        ("opening_items", "carried_or_not"),
        ("history_floor", "yesterday"),
        ("journal_number_prefix", "bad prefix!"),
        ("rescan_days", 0),
        ("output_tax_timing", []),
    ],
)
def test_validators_refuse_bad_values(key: str, bad) -> None:
    spec = {s.key: s for s in posting_setting_specs([])}[key]
    from dotmac_kernel.exceptions import BadRequestError

    with pytest.raises(BadRequestError):
        validate_spec_value(spec, bad)


def test_command_owned_keys_name_rules_enabled_and_timing() -> None:
    assert command_owned_keys(["billing"]) == {
        ("accounting.posting", "output_tax_timing"),
        ("accounting.posting", "rules.billing"),
        ("accounting.posting", "enabled.billing"),
        # frozen after the first intake row (A2): written by a command only
        ("accounting.posting", "posting_timezone"),
        ("accounting.posting", "opening_items"),
        ("accounting.posting", "history_floor"),
        ("accounting.posting", "functional_currency"),
    }


def test_timing_regime_follows_the_issue_date() -> None:
    rows = parse_timing_rows(
        [
            {"effective_from": "2000-01-01", "timing": "on_settlement"},
            {"effective_from": "2027-01-01", "timing": "at_issue"},
        ]
    )
    assert timing_in_force(rows, date(2026, 12, 31)) == "on_settlement"
    assert timing_in_force(rows, date(2027, 1, 1)) == "at_issue"
    with pytest.raises(PostingConfigRefused):
        timing_in_force(rows, date(1999, 12, 31))
    assert parse_timing_rows(list(DEFAULT_TIMING_ROWS))[0][1] == "at_issue"
    with pytest.raises(ValueError):
        parse_timing_rows(
            [
                {"effective_from": "2027-01-01", "timing": "at_issue"},
                {"effective_from": "2026-01-01", "timing": "on_settlement"},
            ]
        )


# ---- R1 fix-up: digest-changing rules -----------------------------------------


def _logical(**changes):
    base = copy.deepcopy(kit.logical_vectors()["post_invoice"])
    base.update(changes)
    return base


def test_amount_is_bounded_and_non_zero() -> None:
    top = 2**53 - 1
    for amount in (top, -top):
        assert not validate_payload(
            seal_payload(
                _logical(
                    lines=[
                        {"role": "r", "keys": [], "amount": amount, "memo_code": None}
                    ]
                )
            )
        )
    for amount in (top + 1, -top - 1, 2**80):
        codes = {
            c
            for _, c in validate_payload(
                {
                    **kit.golden_payloads()["post_invoice"],
                    "lines": [
                        {"role": "r", "keys": [], "amount": amount, "memo_code": None}
                    ],
                }
            )
        }
        assert "amount_not_integer_minor_units" in codes
    codes = {
        c
        for _, c in validate_payload(
            {
                **kit.golden_payloads()["post_invoice"],
                "lines": [{"role": "r", "keys": [], "amount": 0, "memo_code": None}],
            }
        )
    }
    assert "amount_zero" in codes


def test_no_posting_carries_no_lines() -> None:
    golden = kit.golden_payloads()["no_posting_lane_neutral"]
    assert golden["lines"] == [] and golden["disposition"] == "no_posting"
    bad = {**golden, "lines": kit.golden_payloads()["post_invoice"]["lines"]}
    assert ("$.lines", "lines_forbidden") in validate_payload(bad)


def test_opening_disposition_is_policy_neutral_and_needs_its_object() -> None:
    golden = kit.golden_payloads()["opening"]
    assert golden["disposition"] == "opening" and golden["lines"]
    assert golden["reason_code"] is None and golden["opening"] is not None
    assert "opening_carried" not in {
        d.value
        for d in __import__(
            "dotmac_accounting.posting_contract", fromlist=["Disposition"]
        ).Disposition
    }
    no_object = {**golden, "opening": None}
    assert ("$.opening", "requires_opening") in validate_payload(no_object)
    empty = {**golden, "lines": []}
    assert ("$.lines", "lines_required") in validate_payload(empty)
    stray = {**kit.golden_payloads()["post_invoice"], "opening": golden["opening"]}
    assert ("$.opening", "opening_forbidden") in validate_payload(stray)
    assert kit.check_payload(golden, catalogue=_catalogue()).ok


def test_schema_enforces_the_same_disposition_rules() -> None:
    validator = jsonschema.Draft202012Validator(consequence_schema_v1())
    golden = kit.golden_payloads()
    for bad in (
        {**golden["no_posting_lane_neutral"], "lines": golden["post_invoice"]["lines"]},
        {**golden["opening"], "opening": None},
        {**golden["post_invoice"], "opening": golden["opening"]["opening"]},
        {
            **golden["post_invoice"],
            "lines": [{"role": "r", "keys": [], "amount": 0, "memo_code": None}],
        },
    ):
        assert list(validator.iter_errors(bad))


# ---- R1 fix-up: validator never raises -----------------------------------------


def test_validate_payload_never_raises_on_hostile_input() -> None:
    golden = kit.golden_payloads()["post_invoice"]
    for field, value in (
        ("partition_key", "a\ud800"),
        ("occurred_at", "0001-01-01T00:00:00+05:00"),
        ("disposition", ["x"]),
        ("lines", [None, 3, {"role": {}, "keys": [[1, 2]]}]),
        ("sequence", [["x"]]),
        ("reverses", 5),
        ("minor_units", float("nan")),
    ):
        assert validate_payload({**golden, field: value})
    assert validate_payload({"a\nINJECT": 1}) and "INJECT" not in str(
        validate_payload({"a\nINJECT": 1})
    )
    assert validate_payload(object()) == [("$", "not_an_object")]


def test_instant_year_one_with_positive_offset_is_refused_not_crashing() -> None:
    payload = {
        **kit.golden_payloads()["post_invoice"],
        "committed_at": "0001-01-01T00:00:00+05:00",
    }
    assert ("$.committed_at", "invalid_instant") in validate_payload(payload)


# ---- R1 fix-up: catalogue constraints ------------------------------------------


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d["roles"][4].update(required_keys=[]),  # tax role w/o issue date
        lambda d: d["roles"][5].update(mapping_keys=["tax_code_id"]),  # keys differ
        lambda d: d["roles"].append({**d["roles"][4], "role": "second_deferred"}),
        lambda d: d["roles"][0].update(role="Bad-Name"),
        lambda d: d["roles"][3].update(mapping_keys=["Bad Key"]),
    ],
)
def test_catalogue_constraints_are_enforced(mutate) -> None:
    data = copy.deepcopy(BILLING_CATALOGUE)
    mutate(data)
    with pytest.raises(CatalogueError):
        RoleCatalogue.from_data(data)


def test_issue_date_value_must_be_an_iso_date() -> None:
    logical = copy.deepcopy(kit.logical_vectors()["post_invoice"])
    logical["lines"][2]["keys"] = [
        ["document_issued_on", "01/12/2026"],
        ["tax_code_id", "vat-std"],
    ]
    report = kit.check_payload(seal_payload(logical), catalogue=_catalogue())
    assert ("output_tax_unsettled", "issue_date_invalid") in report.key_problems


def test_sequence_and_digest_rules_are_documented_in_the_contract() -> None:
    import dotmac_accounting.posting_contract as contract

    text = contract.__doc__ or ""
    assert "RFC 8785" in text and "code point" in text and "never decides" in text


# ---- R1b: the seal leaves the message ---------------------------------------------


def test_opening_carries_a_window_ref_and_an_admission_only() -> None:
    from dotmac_accounting.posting_contract import (
        OpeningAdmission,
        OpeningSealSummary,
        WaitingReason,
    )

    golden = kit.golden_payloads()["opening"]
    assert golden["opening"] == {"window_ref": "window-0001", "admission": "pre_seal"}
    assert {a.value for a in OpeningAdmission} == {
        "pre_seal",
        "post_seal",
        "held_release",
    }
    assert WaitingReason.OPENING_SEAL_PENDING.value == "opening_seal_pending"
    assert set(OpeningSealSummary.__dataclass_fields__) == {
        "window_ref",
        "sealed_at",
        "pre_seal_count",
        "chained_digest",
        "held_partition_keys",
    }
    assert "record_opening_seal" in dir(PostingIntake)
    for bad, code in (
        ({"window_ref": "w", "admission": "sealed"}, "invalid_admission"),
        ({"window_ref": "", "admission": "pre_seal"}, "invalid_text"),
        ({"window_ref": "w"}, "missing_field"),
        (
            {"window_ref": "w", "admission": "post_seal", "sealed_at": "x"},
            "unknown_field",
        ),
    ):
        assert code in {c for _, c in validate_payload({**golden, "opening": bad})}
    assert not validate_payload(
        {**golden, "opening": {"window_ref": "w", "admission": "post_seal"}}
    )


def test_only_the_opening_golden_changed_with_the_new_opening_shape() -> None:
    # These four have opening = null, so their digests are independent of it.
    pinned = {
        "post_invoice": "57512b0f1f99cd85fcaae0fc7d9f786a686ca7c9"
        "c8a989722f8e900b955a16ca",
        "exact_negation_reversal": "cf9bbefe326056ae31b8fa1fb8f4e7d2"
        "39f7ccbca396f18c315ee47481e0ad9b",
        "no_posting_lane_neutral": "b704f5927835caafa38a5d2d9a23f941"
        "67d7403e09c83822e1e66e8132e1a19e",
        "non_canonical_input": "6d23e110aa8f1e0a18b295c9746d9371"
        "a03da7543fc197c2e7b127ea67e628a2",
    }
    for name, digest in pinned.items():
        assert kit.GOLDEN_DIGESTS[name] == digest


# ---- R1b section 10: held_release and the unprojected exact negation ----------------


def test_held_release_is_a_third_admission() -> None:
    from dotmac_accounting.posting_contract import (
        OpeningAdmission,
        OpeningSealSummary,
        RefusalReason,
    )

    assert OpeningAdmission.HELD_RELEASE.value == "held_release"
    golden = kit.golden_payloads()["opening_held_release"]
    assert golden["opening"]["admission"] == "held_release"
    assert kit.check_payload(golden, catalogue=_catalogue()).ok
    assert RefusalReason.PREDECESSOR_UNPOSTED.value == "predecessor_unposted"
    seal = OpeningSealSummary("w", __import__("datetime").datetime.now(), 0, "d")
    assert seal.held_partition_keys == ()
    assert "held_partition_keys" in OpeningSealSummary.__dataclass_fields__
    validator = jsonschema.Draft202012Validator(consequence_schema_v1())
    assert not list(validator.iter_errors(golden))


def test_exact_negation_may_carry_no_lines_only_for_post() -> None:
    golden = kit.golden_payloads()["exact_negation_unprojected"]
    assert golden["lines"] == [] and golden["exact_negation"] is True
    assert golden["disposition"] == "post" and golden["reverses"] is not None
    assert not validate_payload(golden)
    validator = jsonschema.Draft202012Validator(consequence_schema_v1())
    assert not list(validator.iter_errors(golden))
    assert kit.check_payload(golden, catalogue=_catalogue()).ok
    # without the negation an empty post stays refused, by both validators
    plain = {**kit.golden_payloads()["post_invoice"], "lines": []}
    assert ("$.lines", "lines_required") in validate_payload(plain)
    assert list(validator.iter_errors(plain))
    # an opening still needs lines even when it reverses nothing
    opening = {**kit.golden_payloads()["opening"], "lines": []}
    assert ("$.lines", "lines_required") in validate_payload(opening)
    assert list(validator.iter_errors(opening))
    # post still forbids a reason and an opening object
    bad = {**golden, "reason_code": "x"}
    assert list(validator.iter_errors(bad))


def test_the_five_original_goldens_are_unchanged() -> None:
    expected = {
        "post_invoice": "57512b0f",
        "exact_negation_reversal": "cf9bbefe",
        "no_posting_lane_neutral": "b704f592",
        "opening": "838f0cbf",
        "non_canonical_input": "6d23e110",
    }
    for name, prefix in expected.items():
        assert kit.GOLDEN_DIGESTS[name].startswith(prefix)


# ---- R1b section 12: the summary chain ----------------------------------------


def test_summary_chain_is_defined_ordered_and_pinned() -> None:
    import hashlib
    import json

    from dotmac_accounting.posting_contract import (
        sequence_ordered,
        summary_chain_digest,
    )

    assert summary_chain_digest([]) == "0" * 64
    assert summary_chain_digest(kit.CHAIN_ITEMS) == kit.CHAIN_GOLDEN
    assert sequence_ordered(kit.CHAIN_ROWS) == list(kit.CHAIN_ITEMS)
    assert sequence_ordered(reversed(kit.CHAIN_ROWS)) == list(kit.CHAIN_ITEMS)
    assert summary_chain_digest(reversed(kit.CHAIN_ITEMS)) != kit.CHAIN_GOLDEN
    kit.assert_chain(summary_chain_digest)
    # independent, stdlib-only restatement of the rule
    h = "0" * 64
    for doc, ver, fp in kit.CHAIN_ITEMS:
        h = hashlib.sha256(
            json.dumps(
                [h, doc, ver, fp],
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
            ).encode()
        ).hexdigest()
    assert h == kit.CHAIN_GOLDEN
    # code-point order, not numeric: "10" < "9"
    a = (("s", "10"), "d1", "1", "a" * 64)
    b = (("s", "9"), "d2", "1", "b" * 64)
    assert [i[0] for i in sequence_ordered([b, a])] == ["d1", "d2"]
    # a separator inside a value cannot forge another item boundary
    one = summary_chain_digest([("x,y", "1", "f" * 64)])
    assert one != summary_chain_digest([("x", "y,1", "f" * 64)])


def test_assert_chain_is_non_vacuous() -> None:
    with pytest.raises(AssertionError):
        kit.assert_chain(lambda items: "0" * 64)
    with pytest.raises(AssertionError):
        kit.assert_chain(lambda items: kit.CHAIN_GOLDEN)  # empty set must be the seed
    from dotmac_accounting.posting_contract import summary_chain_digest

    with pytest.raises(AssertionError):  # a chain that sorts its input is order-blind
        kit.assert_chain(lambda items: summary_chain_digest(sorted(items)))


def test_chain_change_leaves_the_pinned_digests_alone() -> None:
    assert SCHEMA_DIGEST_V1.startswith("7b7c31ba")
    prefixes = (
        "57512b0f",
        "cf9bbefe",
        "b704f592",
        "838f0cbf",
        "6d23e110",
        "41da011c",
        "befe24b1",
    )
    assert [d[:8] for d in kit.GOLDEN_DIGESTS.values()] == list(prefixes)


# ---- R1b section 13: structural seal port ---------------------------------


def test_a_producer_value_satisfies_the_seal_protocol() -> None:
    from dataclasses import dataclass
    from datetime import UTC, datetime

    import dotmac_accounting
    from dotmac_accounting.posting_contract import (
        OpeningSealSource,
        OpeningSealSummary,
        OpeningSealSummaryLike,
    )

    @dataclass(frozen=True)
    class ProducerSeal:  # a producer's own frozen type, no accounting import
        window_ref: str
        sealed_at: datetime
        pre_seal_count: int
        chained_digest: str
        held_partition_keys: tuple[str, ...]

    seal = ProducerSeal(
        "w1", datetime(2026, 12, 1, tzinfo=UTC), 3, "a" * 64, ("a", "b")
    )
    assert isinstance(seal, OpeningSealSummaryLike)
    kit.assert_seal_summary_conforms(seal)
    kit.assert_seal_summary_conforms(
        OpeningSealSummary("w1", datetime(2026, 12, 1, tzinfo=UTC), 0, "0" * 64)
    )

    def source(db, scope, *, window_ref):  # a plain function is the port
        return seal if window_ref == "w1" else None

    assert isinstance(source, OpeningSealSource)
    assert source(None, None, window_ref="w1") is seal
    assert {"OpeningSealSource", "OpeningSealSummary", "OpeningSealSummaryLike"} <= set(
        dotmac_accounting.__all__
    )


@pytest.mark.parametrize(
    "change",
    [
        {"window_ref": ""},
        {"sealed_at": None},
        {"pre_seal_count": -1},
        {"pre_seal_count": True},
        {"chained_digest": "A" * 64},
        {"chained_digest": "abc"},
        {"held_partition_keys": ["a"]},
        {"held_partition_keys": ("b", "a")},
        {"held_partition_keys": ("a", "a")},
    ],
)
def test_the_seal_conformance_helper_refuses_each_violation(change) -> None:
    from dataclasses import dataclass
    from datetime import UTC, datetime

    @dataclass(frozen=True)
    class Seal:
        window_ref: str = "w1"
        sealed_at: datetime | None = datetime(2026, 12, 1, tzinfo=UTC)
        pre_seal_count: int = 1
        chained_digest: str = "a" * 64
        held_partition_keys: tuple[str, ...] | list[str] = ("a",)

    kit.assert_seal_summary_conforms(Seal())
    with pytest.raises(AssertionError):
        kit.assert_seal_summary_conforms(Seal(**change))
    with pytest.raises(AssertionError):
        kit.assert_seal_summary_conforms(object())
    with pytest.raises(AssertionError):  # naive instant
        kit.assert_seal_summary_conforms(Seal(sealed_at=datetime(2026, 12, 1)))
