"""The manifest fingerprint cache keys on ``==``; pin that to the canonical encoder.

``opening_receivable_validation._entry`` returns one cached fingerprint (and
analysis) for any manifest that compares equal. That is only sound while equal
manifests have equal canonical payloads. These tests fail if a future field makes
``==`` coarser than the encoder (a raw Decimal or float, an unnormalised instant).
"""

from __future__ import annotations

from dataclasses import fields, is_dataclass, replace
from datetime import timedelta, timezone
from decimal import Decimal

from dotmac_billing.opening_receivable_validation import (
    _payload,
    opening_manifest_fingerprint_v2,
)
from dotmac_kernel.fingerprints import fingerprint_of

from tests.unit import test_billing_opening_receivable_contracts as contracts


def _manifest():
    return contracts._candidate().manifest


def test_the_cached_fingerprint_is_the_canonical_encoder_over_the_payload():
    manifest = _manifest()
    assert opening_manifest_fingerprint_v2(manifest) == fingerprint_of(
        {"domain": "billing.opening.manifest.v2", "candidate": _payload(manifest)}
    )


def test_an_equal_copy_shares_the_fingerprint_and_a_changed_one_does_not():
    manifest = _manifest()
    copy = replace(manifest)
    assert copy is not manifest and copy == manifest
    assert _payload(copy) == _payload(manifest)
    assert opening_manifest_fingerprint_v2(copy) == opening_manifest_fingerprint_v2(
        manifest
    )
    changed = replace(
        manifest, capture=replace(manifest.capture, snapshot_id="another-snapshot")
    )
    assert changed != manifest
    assert opening_manifest_fingerprint_v2(changed) != opening_manifest_fingerprint_v2(
        manifest
    )


def test_equal_instants_in_other_zones_compare_equal_and_encode_equal():
    manifest = _manifest()
    shifted = timezone(timedelta(hours=5))
    other = replace(
        manifest,
        capture=replace(
            manifest.capture,
            captured_at=manifest.capture.captured_at.astimezone(shifted),
        ),
    )
    assert other == manifest  # datetime equality is instant equality
    assert _payload(other) == _payload(manifest)  # the encoder normalises to UTC
    assert opening_manifest_fingerprint_v2(other) == opening_manifest_fingerprint_v2(
        manifest
    )


def _map_decimals(value, change):
    if isinstance(value, tuple):
        return tuple(_map_decimals(item, change) for item in value)
    if is_dataclass(value) and not isinstance(value, type):
        return replace(
            value,
            **{
                f.name: _map_decimals(getattr(value, f.name), change)
                for f in fields(value)
            },
        )
    return change(value) if isinstance(value, Decimal) else value


def test_decimals_that_compare_equal_encode_equal_and_no_field_is_a_float():
    """Decimal('0.2') == Decimal('0.20') must encode equal; no float field."""
    manifest = _manifest()
    padded = _map_decimals(manifest, lambda d: Decimal(f"{d}0"))
    assert padded == manifest
    assert _payload(padded) == _payload(manifest)
    assert opening_manifest_fingerprint_v2(padded) == opening_manifest_fingerprint_v2(
        manifest
    )
    seen: set[type] = set()

    def walk(value: object) -> None:
        if isinstance(value, tuple):
            for item in value:
                walk(item)
        elif is_dataclass(value) and not isinstance(value, type):
            for field in fields(value):
                walk(getattr(value, field.name))
        else:
            seen.add(type(value))

    walk(manifest)
    assert float not in seen
