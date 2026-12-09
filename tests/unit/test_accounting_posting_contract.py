"""Accounting 0.1.0a4: the posting-intake contract (GAP-7 A1), contract only."""

from __future__ import annotations

import copy
from datetime import date
from zoneinfo import ZoneInfo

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


jsonschema = pytest.importorskip("jsonschema")


def test_hand_validator_agrees_with_the_published_schema() -> None:
    validator = jsonschema.Draft202012Validator(consequence_schema_v1())
    jsonschema.Draft202012Validator.check_schema(consequence_schema_v1())
    for name, payload in kit.golden_payloads().items():
        assert not validate_payload(payload), name
        assert not list(validator.iter_errors(payload)), name
    for name, (payload, _code) in kit.broken_vectors().items():
        if name == "duplicate_key_name":
            continue  # uniqueness of pair names is not expressible in JSON Schema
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
    assert by_key["rules_dual_control"].default is False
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


def test_command_owned_keys_name_rules_and_timing_only() -> None:
    assert command_owned_keys(["billing"]) == {
        ("accounting.posting", "output_tax_timing"),
        ("accounting.posting", "rules.billing"),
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
