"""Flush-only owner for tax policy, determinations, reports and returns."""

from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import cast
from uuid import UUID, uuid4

from dotmac_kernel.booking import has_books
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.money import DEFAULT_ROUNDING, Currency, Money
from dotmac_kernel.setting_scopes import SettingScope
from dotmac_kernel.settings_resolver import resolve_strict
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from dotmac_tax._dependencies import (
    DEPENDENCY_BASE,
    attach_dependency_components,
    attach_prior_results,
    dependency_component,
    fact_fingerprint_v2,
    policy_from_payload,
    prior_reference,
    resolve_prior_results,
    result_content_fingerprint_v2,
    rule_policy,
    select_dependency_components,
)
from dotmac_tax.charged_signs import RELEASED, taking_back
from dotmac_tax.contracts import (
    StatutoryReportBoxInput,
    TaxAuthorityInput,
    TaxAuthorityV1,
    TaxCodeV1,
    TaxCommercialSourceV1,
    TaxDependencyComponentV1,
    TaxDeterminationComponentV1,
    TaxDeterminationComponentV2,
    TaxDeterminationLineV1,
    TaxDeterminationSetV1,
    TaxDeterminationSetV2,
    TaxFact,
    TaxFactV2,
    TaxJurisdictionInput,
    TaxJurisdictionV1,
    TaxPolicyPreviewComponentV1,
    TaxPolicyPreviewComponentV2,
    TaxPolicyPreviewV1,
    TaxPolicyPreviewV2,
    TaxRuleBandV1,
    TaxRuleInput,
    TaxRuleInputV2,
    TaxRuleSupersessionInput,
    TaxRuleSupersessionInputV2,
    TaxRuleSupersessionV1,
    TaxRuleSupersessionV2,
    TaxRuleV1,
    TaxRuleV2,
    TaxSubjectClassificationInput,
    TaxSubjectClassificationV1,
)
from dotmac_tax.models import (
    FROM_TREATMENT,
    StatutoryReport,
    StatutoryReportBox,
    StatutoryReportDefinition,
    StatutoryReportLine,
    StatutoryReportValue,
    TaxAuthority,
    TaxCategoryCode,
    TaxCode,
    TaxDetermination,
    TaxDeterminationLine,
    TaxDeterminationSent,
    TaxDeterminationSet,
    TaxFilingObligation,
    TaxJurisdiction,
    TaxReturn,
    TaxReturnEvent,
    TaxReturnLine,
    TaxRule,
    TaxRuleBand,
    TaxRuleDependencyCode,
    TaxRuleSupersession,
    TaxSubjectClassification,
)
from dotmac_tax.settings import RETURN_NEEDS_APPROVAL, RETURN_SECOND_PERSON


class TaxNotFound(LookupError):
    """A tenant-local tax record does not exist."""


class TaxConflict(ValueError):
    """A tax identity or immutable evidence conflicts with existing data."""


class TaxRuleViolation(ValueError):
    """A tax policy, determination or filing transition is invalid."""


# The two classes above, bare, are a fault in the code or in what a caller built
# (their message starts "fault: "). A sentence for the person is one of these.


class Refused(ConflictError, TaxRuleViolation):
    """A rule of tax, in words for the person who pressed."""


class RefusedConflict(ConflictError, TaxConflict):
    """What is already there, in words for the person who pressed."""


@dataclass(frozen=True, slots=True)
class _ApplicableTaxRule:
    rule: TaxRule
    party_category: str | None
    supply_category: str | None
    place_code: str | None
    party_classification: TaxSubjectClassification | None
    supply_classification: TaxSubjectClassification | None
    place_classification: TaxSubjectClassification | None
    tax_code: str


#: ``withholding`` is what we keep from a supplier and owe;
#: ``withheld_from_us`` what a customer keeps from us, a credit of its own.
WITHHELD_FROM_US = "withheld_from_us"
_SIDES = frozenset({"input", "output", "withholding", WITHHELD_FROM_US, "liability"})


def _clean(value: str, label: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise Refused(f"{label} must not be blank")
    return cleaned


def _utc_datetime(value: datetime) -> datetime:
    """Return one stable UTC representation across database drivers."""

    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _country(value: str) -> str:
    code = value.strip().upper()
    if len(code) != 2 or not code.isalpha() or not code.isascii():
        raise Refused("country code must be a two-letter code")
    return code


def _authority(
    db: Session, tenant_id: UUID, authority_id: UUID, *, refresh: bool = False
) -> TaxAuthority:
    row = db.scalar(
        select(TaxAuthority)
        .where(TaxAuthority.tenant_id == tenant_id, TaxAuthority.id == authority_id)
        .execution_options(populate_existing=refresh)
    )
    if row is None:
        raise TaxNotFound("tax authority not found")
    return row


def _jurisdiction(
    db: Session, tenant_id: UUID, jurisdiction_id: UUID, *, refresh: bool = False
) -> TaxJurisdiction:
    row = db.scalar(
        select(TaxJurisdiction)
        .where(
            TaxJurisdiction.tenant_id == tenant_id,
            TaxJurisdiction.id == jurisdiction_id,
        )
        .execution_options(populate_existing=refresh)
    )
    if row is None:
        raise TaxNotFound("tax jurisdiction not found")
    return row


def _code(
    db: Session, tenant_id: UUID, tax_code_id: UUID, *, refresh: bool = False
) -> TaxCode:
    row = db.scalar(
        select(TaxCode)
        .where(TaxCode.tenant_id == tenant_id, TaxCode.id == tax_code_id)
        .execution_options(populate_existing=refresh)
    )
    if row is None:
        raise TaxNotFound("tax code not found")
    return row


def _authority_contract(row: TaxAuthority) -> TaxAuthorityV1:
    return TaxAuthorityV1(
        tenant_id=row.tenant_id,
        authority_id=row.id,
        code=row.code,
        name=row.name,
        authority_level_code=row.authority_level_code,
        status=row.status,
    )


def _jurisdiction_contract(row: TaxJurisdiction) -> TaxJurisdictionV1:
    return TaxJurisdictionV1(
        tenant_id=row.tenant_id,
        jurisdiction_id=row.id,
        authority_id=row.authority_id,
        code=row.code,
        name=row.name,
        country_code=row.country_code,
        subdivision_code=row.subdivision_code,
        currency=Currency(row.currency_code, row.minor_units),
        status=row.status,
    )


def _code_contract(row: TaxCode) -> TaxCodeV1:
    return TaxCodeV1(
        tenant_id=row.tenant_id,
        tax_code_id=row.id,
        jurisdiction_id=row.jurisdiction_id,
        code=row.code,
        name=row.name,
        tax_kind_code=row.tax_kind_code,
        description=row.description,
        status=row.status,
    )


def _exact_policy_money(amount: Decimal, *, currency: Currency) -> Money:
    value = Money(amount=amount, currency=currency)
    if value.amount != amount:
        raise TaxConflict(
            "fault: persisted fixed tax amount exceeds the "
            "jurisdiction currency's minor units"
        )
    return value


def _rule_contract(
    db: Session, *, tenant_id: UUID, row: TaxRule, _v2: bool = False
) -> TaxRuleV1:
    if not _v2 and row.dependency_selection is not None:
        raise TaxConflict("fault: dependency rule requires the V2 rule API")
    if row.is_published is False:
        raise TaxConflict("fault: tax rule version is not published")
    code = _code(db, tenant_id, row.tax_code_id)
    jurisdiction = _jurisdiction(db, tenant_id, code.jurisdiction_id)
    currency = Currency(jurisdiction.currency_code, jurisdiction.minor_units)
    rule_type = TaxRuleV2 if _v2 else TaxRuleV1
    extra = {"dependency_policy": rule_policy(row)} if _v2 else {}
    return rule_type(
        **extra,
        tenant_id=row.tenant_id,
        rule_id=row.id,
        tax_code_id=row.tax_code_id,
        version=row.version,
        effective_from=row.effective_from,
        effective_to=row.effective_to,
        priority=row.priority,
        fact_kind=row.fact_kind,
        recognition_basis_code=row.recognition_basis_code,
        transaction_side=row.transaction_side,
        calculation_method=row.calculation_method,
        rate=row.rate,
        fixed_amount=(
            _exact_policy_money(row.fixed_amount, currency=currency)
            if row.fixed_amount is not None
            else None
        ),
        inclusive=row.inclusive,
        recoverable_rate=row.recoverable_rate,
        party_category=row.party_category,
        supply_category=row.supply_category,
        place_code=row.place_code,
        treatment_code=row.treatment_code,
        calculation_sequence=row.calculation_sequence,
        calculation_base_code=row.calculation_base_code,
        published_at=_utc_datetime(row.published_at),
        bands=tuple(
            TaxRuleBandV1(
                sequence=band.sequence,
                lower_bound=band.lower_bound,
                upper_bound=band.upper_bound,
                rate=band.rate,
            )
            for band in row.bands
        ),
    )


def _classification_contract(
    row: TaxSubjectClassification,
) -> TaxSubjectClassificationV1:
    return TaxSubjectClassificationV1(
        tenant_id=row.tenant_id,
        classification_id=row.id,
        tax_code_id=row.tax_code_id,
        subject_kind=row.subject_kind,
        subject_ref=row.subject_ref,
        category_code=row.category_code,
        version=row.version,
        effective_from=row.effective_from,
        effective_to=row.effective_to,
        basis_code=row.basis_code,
        evidence_ref=row.evidence_ref,
        published_by_ref=row.published_by_ref,
        source_ref=row.source_ref,
        source_version=row.source_version,
        source_fingerprint=row.source_fingerprint,
        published_at=_utc_datetime(row.published_at),
    )


def get_tax_authority(db: Session, *, tenant_id: UUID, code: str) -> TaxAuthorityV1:
    """Read one authority by its tenant-local natural identity."""

    normalized_code = _clean(code, "tax authority code")
    row = db.scalar(
        select(TaxAuthority).where(
            TaxAuthority.tenant_id == tenant_id,
            TaxAuthority.code == normalized_code,
        )
    )
    if row is None:
        raise TaxNotFound("tax authority not found")
    return _authority_contract(row)


def get_tax_jurisdiction(
    db: Session, *, tenant_id: UUID, code: str
) -> TaxJurisdictionV1:
    """Read one jurisdiction by its tenant-local natural identity."""

    normalized_code = _clean(code, "jurisdiction code")
    row = db.scalar(
        select(TaxJurisdiction).where(
            TaxJurisdiction.tenant_id == tenant_id,
            TaxJurisdiction.code == normalized_code,
        )
    )
    if row is None:
        raise TaxNotFound("tax jurisdiction not found")
    return _jurisdiction_contract(row)


def get_tax_code(
    db: Session, *, tenant_id: UUID, jurisdiction_id: UUID, code: str
) -> TaxCodeV1:
    """Read one tax code by its jurisdiction-local natural identity."""

    normalized_code = _clean(code, "tax code")
    row = db.scalar(
        select(TaxCode).where(
            TaxCode.tenant_id == tenant_id,
            TaxCode.jurisdiction_id == jurisdiction_id,
            TaxCode.code == normalized_code,
        )
    )
    if row is None:
        raise TaxNotFound("tax code not found")
    return _code_contract(row)


def get_tax_rule(
    db: Session, *, tenant_id: UUID, tax_code_id: UUID, version: int
) -> TaxRuleV1:
    """Read one immutable rule version without exposing ORM state."""

    row = db.scalar(
        select(TaxRule).where(
            TaxRule.tenant_id == tenant_id,
            TaxRule.is_published.is_(True),
            TaxRule.tax_code_id == tax_code_id,
            TaxRule.version == version,
        )
    )
    if row is None:
        raise TaxNotFound("tax rule not found")
    return _rule_contract(db, tenant_id=tenant_id, row=row)


def get_tax_subject_classification(
    db: Session, *, tenant_id: UUID, source_ref: str, source_version: str
) -> TaxSubjectClassificationV1:
    """Read classification evidence by its idempotent source identity."""

    normalized_ref = _clean(source_ref, "classification source reference")
    normalized_version = _clean(source_version, "classification source version")
    row = db.scalar(
        select(TaxSubjectClassification).where(
            TaxSubjectClassification.tenant_id == tenant_id,
            TaxSubjectClassification.source_ref == normalized_ref,
            TaxSubjectClassification.source_version == normalized_version,
        )
    )
    if row is None:
        raise TaxNotFound("tax subject classification not found")
    return _classification_contract(row)


def _currency_matches(currency: Currency, code: str, minor_units: int) -> bool:
    return currency.code == code and currency.minor_units == minor_units


def _round(value: Decimal, minor_units: int) -> Decimal:
    return value.quantize(Decimal(1).scaleb(-minor_units), rounding=ROUND_HALF_UP)


def _require_aware_input(value: datetime) -> None:
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise TaxRuleViolation("fault: determined_at must be timezone-aware")


def _require_aware_persisted(value: datetime, label: str) -> datetime:
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise TaxConflict(f"fault: persisted {label} must be timezone-aware")
    return value


def _fixed_decimal(value: Decimal, scale: int, label: str) -> str:
    if not isinstance(value, Decimal) or not value.is_finite():
        raise TaxConflict(f"fault: persisted {label} must be a finite Decimal")
    normalized = value.quantize(Decimal(1).scaleb(-scale), rounding=DEFAULT_ROUNDING)
    if normalized != value:
        raise TaxConflict(f"fault: persisted {label} exceeds its storage scale")
    return f"{normalized:.{scale}f}"


def _result_value(value: object, label: str) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, datetime):
        aware = _require_aware_persisted(value, label)
        return aware.astimezone(UTC).isoformat(timespec="microseconds")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        return value
    raise TaxConflict(f"fault: persisted {label} has unsupported result content")


def _result_content_fingerprint(row: TaxDeterminationSet) -> str:
    """Digest the full normalized set/component/line result as ``rv1``."""

    pairs: list[tuple[str, str | None]] = []

    def add(key: str, value: object) -> None:
        pairs.append((key, _result_value(value, key)))

    def money(key: str, value: Decimal) -> None:
        pairs.append((key, _fixed_decimal(value, 6, key)))

    add("set.id", row.id)
    add("set.tenant_id", row.tenant_id)
    add("set.jurisdiction_id", row.jurisdiction_id)
    add("set.occurred_on", row.occurred_on)
    add("set.fact_kind", row.fact_kind)
    add("set.recognition_basis_code", row.recognition_basis_code)
    add("set.transaction_side", row.transaction_side)
    money("set.source_amount", row.source_amount)
    money("set.net_amount", row.net_amount)
    money("set.tax_amount", row.tax_amount)
    money("set.gross_amount", row.gross_amount)
    add("set.currency_code", row.currency_code)
    add("set.minor_units", row.minor_units)
    add("set.source_ref", row.source_ref)
    add("set.source_version", row.source_version)
    add("set.source_fingerprint", row.source_fingerprint)
    add("set.evidence_ref", row.evidence_ref)
    add("set.counterparty_ref", row.counterparty_ref)
    add("set.supply_ref", row.supply_ref)
    add("set.place_ref", row.place_ref)
    add("set.determined_at", row.determined_at)

    for component_index, component in enumerate(row.components, start=1):
        prefix = f"component.{component_index}"
        add(f"{prefix}.id", component.id)
        add(f"{prefix}.tenant_id", component.tenant_id)
        add(f"{prefix}.determination_set_id", component.determination_set_id)
        add(f"{prefix}.component_sequence", component.component_sequence)
        add(f"{prefix}.jurisdiction_id", component.jurisdiction_id)
        add(f"{prefix}.tax_code_id", component.tax_code_id)
        add(f"{prefix}.rule_id", component.rule_id)
        add(f"{prefix}.rule_version", component.rule_version)
        add(f"{prefix}.occurred_on", component.occurred_on)
        add(f"{prefix}.fact_kind", component.fact_kind)
        add(
            f"{prefix}.recognition_basis_code",
            component.recognition_basis_code,
        )
        add(f"{prefix}.transaction_side", component.transaction_side)
        add(f"{prefix}.treatment_code", component.treatment_code)
        add(f"{prefix}.calculation_base_code", component.calculation_base_code)
        add(f"{prefix}.inclusive", component.inclusive)
        add(f"{prefix}.party_category", component.party_category)
        add(f"{prefix}.supply_category", component.supply_category)
        add(f"{prefix}.place_code", component.place_code)
        add(
            f"{prefix}.party_classification_id",
            component.party_classification_id,
        )
        add(
            f"{prefix}.supply_classification_id",
            component.supply_classification_id,
        )
        add(
            f"{prefix}.place_classification_id",
            component.place_classification_id,
        )
        money(f"{prefix}.base_amount", component.base_amount)
        money(f"{prefix}.tax_amount", component.tax_amount)
        money(f"{prefix}.recoverable_amount", component.recoverable_amount)
        money(
            f"{prefix}.non_recoverable_amount",
            component.non_recoverable_amount,
        )
        add(f"{prefix}.currency_code", component.currency_code)
        add(f"{prefix}.minor_units", component.minor_units)
        add(f"{prefix}.source_ref", component.source_ref)
        add(f"{prefix}.source_version", component.source_version)
        add(f"{prefix}.source_fingerprint", component.source_fingerprint)
        add(f"{prefix}.evidence_ref", component.evidence_ref)
        add(f"{prefix}.counterparty_ref", component.counterparty_ref)
        add(f"{prefix}.determined_at", component.determined_at)
        for line_index, line in enumerate(component.lines, start=1):
            line_prefix = f"{prefix}.line.{line_index}"
            add(f"{line_prefix}.id", line.id)
            add(f"{line_prefix}.tenant_id", line.tenant_id)
            add(f"{line_prefix}.determination_id", line.determination_id)
            add(f"{line_prefix}.sequence", line.sequence)
            money(f"{line_prefix}.taxable_amount", line.taxable_amount)
            pairs.append(
                (
                    f"{line_prefix}.rate",
                    None
                    if line.rate is None
                    else _fixed_decimal(line.rate, 8, f"{line_prefix}.rate"),
                )
            )
            money(f"{line_prefix}.tax_amount", line.tax_amount)

    payload = bytearray()
    for key, value in pairs:
        key_bytes = key.encode("utf-8")
        value_bytes = b"\x00" if value is None else value.encode("utf-8")
        payload.extend(str(len(key_bytes)).encode("ascii"))
        payload.extend(b":")
        payload.extend(key_bytes)
        payload.extend(str(len(value_bytes)).encode("ascii"))
        payload.extend(b":")
        payload.extend(value_bytes)
    return f"rv1:{hashlib.sha256(payload).hexdigest()}"


_COMPONENT_SET_FIELDS = (
    "tenant_id",
    "jurisdiction_id",
    "occurred_on",
    "fact_kind",
    "recognition_basis_code",
    "transaction_side",
    "currency_code",
    "minor_units",
    "source_ref",
    "source_version",
    "source_fingerprint",
    "evidence_ref",
    "counterparty_ref",
    "determined_at",
)


def _validate_persisted_result_structure(row: TaxDeterminationSet) -> None:
    _require_aware_persisted(row.determined_at, "determination set time")
    if not row.components:
        raise TaxConflict(
            "fault: persisted determination set requires at least one component"
        )
    sequences = [component.component_sequence for component in row.components]
    if any(
        not isinstance(sequence, int) or isinstance(sequence, bool)
        for sequence in sequences
    ):
        raise TaxConflict(
            "fault: persisted determination components must have strict unique ordering"
        )
    component_sequences = cast(list[int], sequences)
    if component_sequences != sorted(component_sequences) or len(
        component_sequences
    ) != len(set(component_sequences)):
        raise TaxConflict(
            "fault: persisted determination components must have strict unique ordering"
        )
    for component in row.components:
        if component.determination_set_id != row.id:
            raise TaxConflict(
                "fault: persisted determination component belongs to another set"
            )
        _require_aware_persisted(
            component.determined_at, "determination component time"
        )
        for field in _COMPONENT_SET_FIELDS:
            if getattr(component, field) != getattr(row, field):
                label = field.replace("_", " ")
                raise TaxConflict(
                    "fault: persisted determination component "
                    f"{label} differs from its set"
                )
        if not component.lines:
            raise TaxConflict(
                "fault: persisted determination component requires at least one line"
            )
        line_sequences = [line.sequence for line in component.lines]
        if (
            any(
                not isinstance(sequence, int) or isinstance(sequence, bool)
                for sequence in line_sequences
            )
            or line_sequences != sorted(line_sequences)
            or len(line_sequences) != len(set(line_sequences))
        ):
            raise TaxConflict(
                "fault: persisted determination lines must have strict unique ordering"
            )
        for line in component.lines:
            if line.tenant_id != row.tenant_id:
                raise TaxConflict(
                    "fault: persisted determination line tenant differs from its set"
                )
            if line.determination_id != component.id:
                raise TaxConflict(
                    "fault: persisted determination line belongs to another component"
                )


def _sealed_result_fingerprint(row: TaxDeterminationSet, *, _v2: bool = False) -> str:
    if row.result_seal_state != "sealed":
        if row.result_seal_state is None:
            raise TaxConflict(
                "fault: persisted determination set predates the rv1 result-content "
                "seal; submit a new source version rather than rewriting evidence"
            )
        raise TaxConflict("fault: persisted determination set is not sealed")
    value = row.result_fingerprint
    if value is None:
        raise TaxConflict(
            "fault: persisted sealed determination has no result fingerprint"
        )
    if (
        len(value) != 68
        or not value.startswith("rv2:" if _v2 else "rv1:")
        or any(character not in "0123456789abcdef" for character in value[4:])
    ):
        raise TaxConflict(
            "fault: persisted determination result fingerprint is invalid"
        )
    return value


def _exact_money(
    amount: Decimal,
    *,
    currency: Currency,
    label: str,
) -> Money:
    value = Money(amount=amount, currency=currency)
    if value.amount != amount:
        raise TaxConflict(
            f"fault: persisted {label} exceeds the determination currency's minor units"
        )
    return value


def _determination_set_contract(
    row: TaxDeterminationSet, *, _v2: bool = False
) -> TaxDeterminationSetV1:
    """Project persisted evidence into the public, ORM-free read contract."""

    if (row.contract_version or 1) != (2 if _v2 else 1):
        raise TaxConflict(
            "fault: determination contract version requires its matching read API"
        )
    _validate_persisted_result_structure(row)
    sealed_fingerprint = _sealed_result_fingerprint(row, _v2=_v2)
    component_type = TaxDeterminationComponentV2 if _v2 else TaxDeterminationComponentV1
    currency = Currency(row.currency_code, row.minor_units)
    components: list[TaxDeterminationComponentV1] = []
    for component in row.components:
        if (
            component.currency_code != currency.code
            or component.minor_units != currency.minor_units
        ):
            raise TaxConflict(
                "fault: persisted determination component currency differs from its set"
            )
        if component.component_sequence is None:
            raise TaxConflict(
                "fault: persisted determination component has no sequence"
            )
        if component.determination_set_id is None:
            raise TaxConflict(
                "fault: persisted determination component has no determination set"
            )
        if component.determination_set_id != row.id:
            raise TaxConflict(
                "fault: persisted determination component belongs to another set"
            )
        if component.treatment_code is None:
            raise TaxConflict(
                "fault: persisted determination component has no treatment"
            )
        if component.calculation_base_code is None:
            raise TaxConflict(
                "fault: persisted determination component has no calculation base"
            )
        if component.inclusive is None:
            raise TaxConflict(
                "fault: persisted determination component has no inclusive flag"
            )
        lines = tuple(
            TaxDeterminationLineV1(
                sequence=line.sequence,
                taxable_amount=_exact_money(
                    line.taxable_amount,
                    currency=currency,
                    label="determination line taxable amount",
                ),
                rate=line.rate,
                tax_amount=_exact_money(
                    line.tax_amount,
                    currency=currency,
                    label="determination line tax amount",
                ),
            )
            for line in component.lines
        )
        components.append(
            component_type(
                **(
                    {
                        "selected_dependency_policy": policy_from_payload(
                            component.selected_dependency_policy
                        )
                        if component.selected_dependency_policy is not None
                        else None,
                        "dependency_components": tuple(
                            dependency_component(item)
                            for item in component.dependency_components
                        ),
                    }
                    if _v2
                    else {}
                ),
                determination_id=component.id,
                determination_set_id=component.determination_set_id,
                component_sequence=component.component_sequence,
                tax_code_id=component.tax_code_id,
                rule_id=component.rule_id,
                rule_version=component.rule_version,
                treatment_code=component.treatment_code,
                calculation_base_code=component.calculation_base_code,
                inclusive=component.inclusive,
                party_category=component.party_category,
                supply_category=component.supply_category,
                place_code=component.place_code,
                party_classification_id=component.party_classification_id,
                supply_classification_id=component.supply_classification_id,
                place_classification_id=component.place_classification_id,
                base_amount=_exact_money(
                    component.base_amount,
                    currency=currency,
                    label="determination component base amount",
                ),
                tax_amount=_exact_money(
                    component.tax_amount,
                    currency=currency,
                    label="determination component tax amount",
                ),
                recoverable_amount=_exact_money(
                    component.recoverable_amount,
                    currency=currency,
                    label="determination component recoverable amount",
                ),
                non_recoverable_amount=_exact_money(
                    component.non_recoverable_amount,
                    currency=currency,
                    label="determination component non-recoverable amount",
                ),
                lines=lines,
            )
        )
    contract_type: type[TaxDeterminationSetV1] = (
        TaxDeterminationSetV2 if _v2 else TaxDeterminationSetV1
    )
    contract = contract_type(
        **(
            {
                "commercial_source": TaxCommercialSourceV1(
                    cast(str, row.commercial_source_ref),
                    cast(str, row.commercial_source_version),
                ),
                "prior_results": tuple(prior_reference(ref) for ref in row.prior_sets),
            }
            if _v2
            else {}
        ),
        tenant_id=row.tenant_id,
        determination_set_id=row.id,
        jurisdiction_id=row.jurisdiction_id,
        occurred_on=row.occurred_on,
        fact_kind=row.fact_kind,
        recognition_basis_code=row.recognition_basis_code,
        transaction_side=row.transaction_side,
        source_amount=_exact_money(
            row.source_amount,
            currency=currency,
            label="determination source amount",
        ),
        net_amount=_exact_money(
            row.net_amount,
            currency=currency,
            label="determination net amount",
        ),
        tax_amount=_exact_money(
            row.tax_amount,
            currency=currency,
            label="determination tax amount",
        ),
        gross_amount=_exact_money(
            row.gross_amount,
            currency=currency,
            label="determination gross amount",
        ),
        source_ref=row.source_ref,
        source_version=row.source_version,
        source_fingerprint=row.source_fingerprint,
        result_fingerprint=sealed_fingerprint,
        evidence_ref=row.evidence_ref,
        counterparty_ref=row.counterparty_ref,
        supply_ref=row.supply_ref,
        place_ref=row.place_ref,
        determined_at=row.determined_at,
        components=tuple(components),
    )
    expected_fingerprint = (
        result_content_fingerprint_v2(row) if _v2 else _result_content_fingerprint(row)
    )
    if not hmac.compare_digest(sealed_fingerprint, expected_fingerprint):
        raise TaxConflict(
            "fault: persisted determination result fingerprint does not match"
        )
    return contract


def _fact_fingerprint(fact: TaxFact, *, source_ref: str, source_version: str) -> str:
    payload = {
        "jurisdiction_id": str(fact.jurisdiction_id),
        "occurred_on": fact.occurred_on.isoformat(),
        "fact_kind": fact.fact_kind,
        "recognition_basis_code": fact.recognition_basis_code,
        "transaction_side": fact.transaction_side,
        "amount": str(fact.base_amount.amount),
        "currency_code": fact.base_amount.currency.code,
        "minor_units": fact.base_amount.currency.minor_units,
        "source_ref": source_ref,
        "source_version": source_version,
        "evidence_ref": fact.evidence_ref.strip(),
        "party_category": fact.party_category,
        "supply_category": fact.supply_category,
        "place_code": fact.place_code,
        "counterparty_ref": fact.counterparty_ref,
        "supply_ref": fact.supply_ref,
        "place_ref": fact.place_ref,
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _a1_fact_fingerprint(fact: TaxFact, *, source_ref: str, source_version: str) -> str:
    """Reproduce the published a1 fingerprint for standalone replay only."""
    payload = {
        "jurisdiction_id": str(fact.jurisdiction_id),
        "occurred_on": fact.occurred_on.isoformat(),
        "fact_kind": fact.fact_kind,
        "recognition_basis_code": fact.recognition_basis_code,
        "transaction_side": fact.transaction_side,
        "amount": str(fact.base_amount.amount),
        "currency_code": fact.base_amount.currency.code,
        "minor_units": fact.base_amount.currency.minor_units,
        "source_ref": source_ref,
        "source_version": source_version,
        "evidence_ref": fact.evidence_ref.strip(),
        "party_category": fact.party_category,
        "supply_category": fact.supply_category,
        "place_code": fact.place_code,
        "counterparty_ref": fact.counterparty_ref,
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _classification_fingerprint(
    command: TaxSubjectClassificationInput,
    *,
    subject_ref: str,
    category_code: str,
    basis_code: str,
    evidence_ref: str,
    published_by_ref: str,
    source_ref: str,
    source_version: str,
) -> str:
    payload = {
        "tax_code_id": str(command.tax_code_id),
        "subject_kind": command.subject_kind,
        "subject_ref": subject_ref,
        "category_code": category_code,
        "version": command.version,
        "effective_from": command.effective_from.isoformat(),
        "effective_to": (
            command.effective_to.isoformat() if command.effective_to else None
        ),
        "basis_code": basis_code,
        "evidence_ref": evidence_ref,
        "published_by_ref": published_by_ref,
        "source_ref": source_ref,
        "source_version": source_version,
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def codes_for_category(
    db: Session, *, tenant_id: UUID, category: str, on: date
) -> tuple[date | None, tuple[UUID, ...]]:
    """The date the answer holds from and the taxes ``category`` carries on
    ``on``; no date and nothing when nobody has said."""
    rows = db.execute(
        select(TaxCategoryCode.starts_on, TaxCategoryCode.tax_code_id).where(
            TaxCategoryCode.tenant_id == tenant_id,
            TaxCategoryCode.category == category,
            TaxCategoryCode.starts_on <= on,
        )
    ).all()
    if not rows:
        return None, ()
    latest = max(start for start, _ in rows)
    return latest, tuple(sorted((c for start, c in rows if start == latest), key=str))


def withheld_codes(
    db: Session,
    *,
    tenant_id: UUID,
    jurisdiction_id: UUID,
    fact_kind: str,
    recognition_basis_code: str,
    customer_ref: str,
    on: date,
) -> tuple[UUID, ...]:
    """The taxes this customer keeps from what they pay us on ``on``: active,
    with a published rate of that side, and the customer classified for them.
    None means nothing is expected."""
    classified = select(TaxSubjectClassification.tax_code_id).where(
        TaxSubjectClassification.tenant_id == tenant_id,
        TaxSubjectClassification.subject_kind == "party",
        TaxSubjectClassification.subject_ref == customer_ref,
        # one a treatment wrote counts only as long as the treatment does
        ~TaxSubjectClassification.source_ref.startswith(FROM_TREATMENT),
        TaxSubjectClassification.effective_from <= on,
        (TaxSubjectClassification.effective_to.is_(None))
        | (TaxSubjectClassification.effective_to >= on),
    )
    # what the customer's own tax treatment says they keep back
    from dotmac_tax.treatments import kept_back_by

    said = kept_back_by(db, tenant_id, customer_ref, on)
    found = db.scalars(
        select(TaxRule.tax_code_id)
        .join(
            TaxCode,
            (TaxCode.tenant_id == TaxRule.tenant_id)
            & (TaxCode.id == TaxRule.tax_code_id),
        )
        .where(
            TaxRule.tenant_id == tenant_id,
            TaxRule.is_published.is_(True),
            TaxRule.transaction_side == WITHHELD_FROM_US,
            TaxRule.fact_kind == fact_kind,
            TaxRule.recognition_basis_code == recognition_basis_code,
            TaxRule.effective_from <= on,
            (TaxRule.effective_to.is_(None)) | (TaxRule.effective_to >= on),
            TaxRule.tax_code_id.in_(classified) | TaxRule.tax_code_id.in_(said),
            TaxCode.jurisdiction_id == jurisdiction_id,
            TaxCode.status == "active",
            (TaxCode.ends_on.is_(None)) | (TaxCode.ends_on >= on),
        )
        .distinct()
    )
    return tuple(sorted(found, key=str))


def jurisdiction_of_codes(
    db: Session, *, tenant_id: UUID, codes: tuple[UUID, ...]
) -> tuple[UUID, str]:
    """The one jurisdiction of ``codes`` and its country."""
    found = db.execute(
        select(TaxJurisdiction.id, TaxJurisdiction.country_code)
        .join(
            TaxCode,
            (TaxCode.tenant_id == TaxJurisdiction.tenant_id)
            & (TaxCode.jurisdiction_id == TaxJurisdiction.id),
        )
        .where(TaxCode.tenant_id == tenant_id, TaxCode.id.in_(codes))
        .distinct()
    ).all()
    if len(found) != 1:
        raise Refused("the taxes of a category belong to one jurisdiction")
    return found[0][0], str(found[0][1] or "")


def add_category_code(
    db: Session,
    *,
    tenant_id: UUID,
    category: str,
    starts_on: date,
    tax_code_id: UUID,
    record_id: UUID | None = None,
) -> TaxCategoryCode:
    code = db.get(TaxCode, tax_code_id)
    if code is None or code.tenant_id != tenant_id or code.status != "active":
        raise Refused("choose an active tax")
    row = TaxCategoryCode(
        tenant_id=tenant_id,
        category=_clean(category, "category"),
        starts_on=starts_on,
        tax_code_id=tax_code_id,
    )
    together = {tax_code_id} | set(
        db.scalars(
            select(TaxCategoryCode.tax_code_id).where(
                TaxCategoryCode.tenant_id == tenant_id,
                TaxCategoryCode.category == row.category,
                TaxCategoryCode.starts_on == starts_on,
            )
        )
    )
    if len(together) > 1 and db.scalar(
        select(TaxRule.id)
        .where(
            TaxRule.tenant_id == tenant_id,
            TaxRule.tax_code_id.in_(together),
            TaxRule.is_published.is_(True),
            TaxRule.inclusive.is_(True),
            (TaxRule.effective_to.is_(None)) | (TaxRule.effective_to >= starts_on),
        )
        .limit(1)
    ):
        raise Refused("a tax included in the price can't stand beside another tax")
    if record_id is not None:
        row.id = record_id
    db.add(row)
    db.flush()
    return row


def create_tax_authority(
    db: Session, *, tenant_id: UUID, command: TaxAuthorityInput
) -> TaxAuthority:
    code = _clean(command.code, "tax authority code")
    existing = db.scalar(
        select(TaxAuthority).where(
            TaxAuthority.tenant_id == tenant_id, TaxAuthority.code == code
        )
    )
    if existing is not None:
        raise RefusedConflict(f"tax authority {code} already exists")
    row = TaxAuthority(
        tenant_id=tenant_id,
        code=code,
        name=_clean(command.name, "tax authority name"),
        authority_level_code=(
            command.authority_level_code.strip()
            if command.authority_level_code
            else None
        ),
        status="active",
    )
    db.add(row)
    db.flush()
    return row


def update_tax_authority(
    db: Session,
    *,
    tenant_id: UUID,
    authority_id: UUID,
    name: str,
    authority_level_code: str | None,
) -> TaxAuthority:
    row = _authority(db, tenant_id, authority_id)
    if row.status != "active":
        raise RefusedConflict("retired tax authority cannot be changed")
    row.name = _clean(name, "tax authority name")
    row.authority_level_code = (
        authority_level_code.strip() if authority_level_code else None
    )
    db.flush()
    return row


def create_tax_jurisdiction(
    db: Session, *, tenant_id: UUID, command: TaxJurisdictionInput
) -> TaxJurisdiction:
    authority = _authority(db, tenant_id, command.authority_id)
    if authority.status != "active":
        raise RefusedConflict("tax authority is retired")
    row = TaxJurisdiction(
        tenant_id=tenant_id,
        authority_id=authority.id,
        code=_clean(command.code, "jurisdiction code"),
        name=_clean(command.name, "jurisdiction name"),
        country_code=_country(command.country_code),
        subdivision_code=(
            command.subdivision_code.strip() if command.subdivision_code else None
        ),
        currency_code=command.currency.code,
        minor_units=command.currency.minor_units,
        status="active",
    )
    db.add(row)
    db.flush()
    return row


def update_tax_jurisdiction(
    db: Session,
    *,
    tenant_id: UUID,
    jurisdiction_id: UUID,
    name: str,
    subdivision_code: str | None,
) -> TaxJurisdiction:
    row = _jurisdiction(db, tenant_id, jurisdiction_id)
    if row.status != "active":
        raise RefusedConflict("retired tax jurisdiction cannot be changed")
    row.name = _clean(name, "jurisdiction name")
    row.subdivision_code = subdivision_code.strip() if subdivision_code else None
    db.flush()
    return row


def create_tax_code(
    db: Session,
    *,
    tenant_id: UUID,
    jurisdiction_id: UUID,
    code: str,
    name: str,
    tax_kind_code: str,
    description: str | None = None,
) -> TaxCode:
    jurisdiction = _jurisdiction(db, tenant_id, jurisdiction_id)
    if jurisdiction.status != "active":
        raise RefusedConflict("tax jurisdiction is retired")
    row = TaxCode(
        tenant_id=tenant_id,
        jurisdiction_id=jurisdiction.id,
        code=_clean(code, "tax code"),
        name=_clean(name, "tax code name"),
        tax_kind_code=_clean(tax_kind_code, "tax kind code"),
        description=description.strip() if description else None,
        status="active",
    )
    db.add(row)
    db.flush()
    return row


def update_tax_code(
    db: Session,
    *,
    tenant_id: UUID,
    tax_code_id: UUID,
    name: str,
    description: str | None,
) -> TaxCode:
    row = _code(db, tenant_id, tax_code_id)
    if row.status != "active":
        raise RefusedConflict("retired tax code cannot be changed")
    row.name = _clean(name, "tax code name")
    row.description = description.strip() if description else None
    db.flush()
    return row


def end_tax_code(
    db: Session, *, tenant_id: UUID, tax_code_id: UUID, ends_on: date | None
) -> TaxCode:
    """Give a tax its last day (or take it away). It stays in use: a document
    dated on or before it takes the rate of its own date."""
    row = _code(db, tenant_id, tax_code_id)
    if row.status != "active":
        raise RefusedConflict("retired tax code cannot be changed")
    if ends_on is not None and (
        named := _categories_after(db, tenant_id, tax_code_id, ends_on)
    ):
        raise RefusedConflict(
            f"{row.code} is still the tax of {', '.join(named)}: give each another "
            "tax from a day first"
        )
    row.ends_on = ends_on
    db.flush()
    return row


def _categories_after(
    db: Session, tenant_id: UUID, tax_code_id: UUID, last_day: date
) -> list[str]:
    """The categories that would still carry this tax after ``last_day``: by the
    set in force on the next day, or by a later one."""
    rows = db.execute(
        select(
            TaxCategoryCode.category,
            TaxCategoryCode.starts_on,
            TaxCategoryCode.tax_code_id,
        ).where(TaxCategoryCode.tenant_id == tenant_id)
    ).all()
    after = last_day + timedelta(days=1)
    in_force: dict[str, date] = {}
    for category, starts_on, _ in rows:
        if starts_on <= after:
            in_force[category] = max(starts_on, in_force.get(category, starts_on))
    return sorted(
        {
            category
            for category, starts_on, code_id in rows
            if code_id == tax_code_id and starts_on >= in_force.get(category, after)
        }
    )


def publish_tax_rule(
    db: Session,
    *,
    tenant_id: UUID,
    command: TaxRuleInput,
    published_at: datetime | None = None,
    _v2: bool = False,
) -> TaxRule:
    dependency_policy = (
        command.dependency_policy if isinstance(command, TaxRuleInputV2) else None
    )
    if not _v2 and dependency_policy is not None:
        raise TaxRuleViolation("fault: dependency policy requires V2 authoring")
    if (command.calculation_base_code == DEPENDENCY_BASE) != (
        dependency_policy is not None
    ):
        raise TaxRuleViolation(
            "fault: dependency base requires exactly one dependency policy"
        )
    code = _code(db, tenant_id, command.tax_code_id)
    jurisdiction = _jurisdiction(db, tenant_id, code.jurisdiction_id)
    if code.status != "active" or jurisdiction.status != "active":
        raise RefusedConflict("tax rule cannot be published for retired policy")
    if command.version <= 0:
        raise Refused("tax rule version must be positive")
    if (
        command.effective_to is not None
        and command.effective_to < command.effective_from
    ):
        raise Refused("tax rule effective end precedes its start")
    if command.transaction_side not in _SIDES:
        raise TaxRuleViolation("fault: unknown tax transaction side")
    if command.calculation_method not in {"percentage", "fixed", "progressive"}:
        raise TaxRuleViolation("fault: unknown tax calculation method")
    if command.treatment_code not in {
        "standard_rated",
        "zero_rated",
        "exempt",
        "out_of_scope",
    }:
        raise TaxRuleViolation("fault: unknown tax treatment")
    if command.calculation_sequence <= 0:
        raise Refused("tax calculation sequence must be positive")
    if command.calculation_base_code not in {
        "source_amount",
        "source_plus_prior_tax",
        *({DEPENDENCY_BASE} if _v2 else set()),
    }:
        raise TaxRuleViolation("fault: unknown tax calculation base")
    if not 0 <= command.recoverable_rate <= 1:
        raise Refused("recoverable rate must be between zero and one")
    if command.calculation_method == "percentage":
        if command.rate is None or command.rate < 0 or command.fixed_amount is not None:
            raise Refused("percentage rule requires only a non-negative rate")
    elif command.calculation_method == "fixed":
        if command.fixed_amount is None or command.rate is not None:
            raise Refused("fixed rule requires only a fixed amount")
        if not _currency_matches(
            command.fixed_amount.currency,
            jurisdiction.currency_code,
            jurisdiction.minor_units,
        ):
            raise TaxRuleViolation(
                "fault: fixed tax amount uses the wrong jurisdiction currency"
            )
    else:
        if (
            command.rate is not None
            or command.fixed_amount is not None
            or not command.bands
        ):
            raise Refused("progressive rule requires bands and no header amount")
    if command.calculation_method != "progressive" and command.bands:
        raise TaxRuleViolation("fault: only progressive rules may declare bands")
    if command.inclusive and (
        command.calculation_method != "percentage"
        or command.calculation_base_code != "source_amount"
    ):
        raise Refused("inclusive tax must be percentage-based on the source amount")
    if command.treatment_code != "standard_rated" and (
        command.calculation_method != "percentage"
        or command.rate != 0
        or command.inclusive
        or command.recoverable_rate != 0
    ):
        raise Refused(
            "zero-rated, exempt and out-of-scope rules must explicitly calculate zero"
        )
    ordered = sorted(command.bands, key=lambda item: item.sequence)
    previous_upper: Decimal | None = None
    for expected, band in enumerate(ordered, start=1):
        if band.sequence != expected or band.lower_bound < 0 or not 0 <= band.rate <= 1:
            raise Refused("progressive tax bands are invalid")
        if previous_upper is not None and band.lower_bound != previous_upper:
            raise Refused("progressive tax bands must be contiguous")
        if band.upper_bound is not None and band.upper_bound <= band.lower_bound:
            raise Refused("progressive tax band upper bound is invalid")
        if previous_upper is None and expected > 1:
            raise Refused("an unbounded tax band must be last")
        previous_upper = band.upper_bound
    existing = db.scalar(
        select(TaxRule).where(
            TaxRule.tenant_id == tenant_id,
            TaxRule.tax_code_id == command.tax_code_id,
            TaxRule.version == command.version,
        )
    )
    if existing is not None:
        raise RefusedConflict("tax rule version already exists")
    row = TaxRule(
        is_published=False,
        tenant_id=tenant_id,
        tax_code_id=command.tax_code_id,
        version=command.version,
        effective_from=command.effective_from,
        effective_to=command.effective_to,
        priority=command.priority,
        fact_kind=_clean(command.fact_kind, "fact kind"),
        recognition_basis_code=_clean(
            command.recognition_basis_code, "recognition basis code"
        ),
        transaction_side=command.transaction_side,
        calculation_method=command.calculation_method,
        rate=command.rate,
        fixed_amount=(command.fixed_amount.amount if command.fixed_amount else None),
        inclusive=command.inclusive,
        recoverable_rate=command.recoverable_rate,
        party_category=command.party_category.strip()
        if command.party_category
        else None,
        supply_category=(
            command.supply_category.strip() if command.supply_category else None
        ),
        place_code=command.place_code.strip() if command.place_code else None,
        treatment_code=command.treatment_code,
        calculation_sequence=command.calculation_sequence,
        calculation_base_code=command.calculation_base_code,
        published_at=published_at or datetime.now(UTC),
    )
    if dependency_policy is not None:
        prior_jurisdiction = _jurisdiction(
            db, tenant_id, dependency_policy.prior_signature.jurisdiction_id
        )
        if prior_jurisdiction.authority_id != jurisdiction.authority_id:
            raise TaxRuleViolation(
                "fault: dependency policy must use the same authority"
            )
        row.dependency_jurisdiction_id = (
            dependency_policy.prior_signature.jurisdiction_id
        )
        row.dependency_fact_kind = dependency_policy.prior_signature.fact_kind
        row.dependency_recognition_basis_code = (
            dependency_policy.prior_signature.recognition_basis_code
        )
        row.dependency_transaction_side = (
            dependency_policy.prior_signature.transaction_side
        )
        row.dependency_selection = dependency_policy.selection
        for code_id in dependency_policy.tax_code_ids:
            dependency_code = _code(db, tenant_id, code_id)
            if (
                dependency_code.jurisdiction_id
                != dependency_policy.prior_signature.jurisdiction_id
            ):
                raise TaxRuleViolation(
                    "fault: selected dependency code uses a different jurisdiction"
                )
            row.dependency_codes.append(
                TaxRuleDependencyCode(tenant_id=tenant_id, tax_code_id=code_id)
            )
    row.bands.extend(
        TaxRuleBand(
            tenant_id=tenant_id,
            sequence=band.sequence,
            lower_bound=band.lower_bound,
            upper_bound=band.upper_bound,
            rate=band.rate,
        )
        for band in ordered
    )
    db.add(row)
    db.flush()
    row.is_published = True
    db.flush()
    return row


def publish_tax_subject_classification(
    db: Session,
    *,
    tenant_id: UUID,
    command: TaxSubjectClassificationInput,
    published_at: datetime | None = None,
) -> TaxSubjectClassification:
    code = _code(db, tenant_id, command.tax_code_id)
    if code.status != "active":
        raise RefusedConflict("tax classification cannot be published for retired code")
    if command.subject_kind not in {"party", "supply", "place"}:
        raise TaxRuleViolation("fault: unknown tax subject kind")
    if command.version <= 0:
        raise Refused("tax subject classification version must be positive")
    if (
        command.effective_to is not None
        and command.effective_to < command.effective_from
    ):
        raise Refused("tax subject classification effective end precedes its start")
    subject_ref = _clean(command.subject_ref, "tax subject reference")
    if command.subject_kind == "party":
        # a customer's treatment is said in one place, whichever road says it
        from dotmac_tax.treatments import held_by

        if held_by(
            db, tenant_id, subject_ref, command.effective_from, command.effective_to
        ):
            raise Refused("This customer holds a tax treatment: it is said there.")
    category_code = _clean(command.category_code, "tax subject category")
    basis_code = _clean(command.basis_code, "classification basis")
    evidence_ref = _clean(command.evidence_ref, "classification evidence reference")
    published_by_ref = _clean(
        command.published_by_ref, "classification publisher reference"
    )
    source_ref = _clean(command.source_ref, "classification source reference")
    source_version = _clean(command.source_version, "classification source version")
    fingerprint = _classification_fingerprint(
        command,
        subject_ref=subject_ref,
        category_code=category_code,
        basis_code=basis_code,
        evidence_ref=evidence_ref,
        published_by_ref=published_by_ref,
        source_ref=source_ref,
        source_version=source_version,
    )
    existing = db.scalar(
        select(TaxSubjectClassification).where(
            TaxSubjectClassification.tenant_id == tenant_id,
            TaxSubjectClassification.source_ref == source_ref,
            TaxSubjectClassification.source_version == source_version,
        )
    )
    if existing is not None:
        if existing.source_fingerprint != fingerprint:
            raise TaxConflict(
                "fault: tax classification source version was "
                "reused with different facts"
            )
        return existing
    current_version = db.scalar(
        select(func.max(TaxSubjectClassification.version)).where(
            TaxSubjectClassification.tenant_id == tenant_id,
            TaxSubjectClassification.tax_code_id == command.tax_code_id,
            TaxSubjectClassification.subject_kind == command.subject_kind,
            TaxSubjectClassification.subject_ref == subject_ref,
        )
    )
    expected_version = int(current_version or 0) + 1
    if command.version != expected_version:
        raise RefusedConflict(
            f"next tax classification version must be {expected_version}"
        )
    row = TaxSubjectClassification(
        tenant_id=tenant_id,
        tax_code_id=command.tax_code_id,
        subject_kind=command.subject_kind,
        subject_ref=subject_ref,
        category_code=category_code,
        version=command.version,
        effective_from=command.effective_from,
        effective_to=command.effective_to,
        basis_code=basis_code,
        evidence_ref=evidence_ref,
        published_by_ref=published_by_ref,
        source_ref=source_ref,
        source_version=source_version,
        source_fingerprint=fingerprint,
        published_at=published_at or datetime.now(UTC),
    )
    db.add(row)
    db.flush()
    return row


def _flush_authoring_transaction(db: Session, *, tenant_id: UUID) -> None:
    """Preserve the caller's autoflush setting while flushing its pending UOW.

    These APIs are write participants, including on exact replay. Flushing
    before refreshed reads preserves pending owner edits and avoids accepting
    stale mutable catalog content from a long-lived Session identity map.
    """
    if not isinstance(tenant_id, UUID):
        raise TypeError("Tax authoring requires an explicit tenant UUID")
    db.flush()


def ensure_tax_authority_in_transaction(
    db: Session, *, tenant_id: UUID, command: TaxAuthorityInput
) -> TaxAuthorityV1:
    """Flush/create or exact-replay an authority inside the caller's transaction.

    No commit, rollback or savepoint is performed. The initial flush may flush
    all pending owner work, without changing ``Session.autoflush``. A unique
    insert loser propagates ``IntegrityError``: the owner must roll back and
    retry its whole command in a fresh transaction. Do not query the failed
    transaction. Catalog replay compares current transaction-visible content;
    it is not durable idempotency across catalog mutation/deletion.

    A helper's duplicate precheck may observe a winner after this command's
    first read. Only a healthy, mutation-free domain conflict is re-read for
    exact replay; database integrity failures always propagate to the owner.
    """
    _flush_authoring_transaction(db, tenant_id=tenant_id)
    code = _clean(command.code, "tax authority code")
    identity = (
        select(TaxAuthority)
        .where(TaxAuthority.tenant_id == tenant_id, TaxAuthority.code == code)
        .execution_options(populate_existing=True)
    )
    existing = db.scalar(identity)
    if existing is None:
        try:
            existing = create_tax_authority(db, tenant_id=tenant_id, command=command)
        except TaxConflict:
            # create_tax_authority's domain conflict is its duplicate precheck,
            # before db.add/flush. Never reread an aborted session or pending
            # UOW. This guard does not prove that future code has not flushed
            # writes: domain-conflict paths must remain before any mutation.
            if not db.is_active or db.new or db.dirty or db.deleted:
                raise
            existing = db.scalar(identity)
            if existing is None:
                raise
    return _exact_authority_replay(
        existing,
        code=code,
        name=command.name.strip(),
        authority_level_code=(
            command.authority_level_code.strip()
            if command.authority_level_code
            else None
        ),
    )


def ensure_tax_jurisdiction_in_transaction(
    db: Session, *, tenant_id: UUID, command: TaxJurisdictionInput
) -> TaxJurisdictionV1:
    """Flush/create or exact-replay a jurisdiction; caller owns rollback/retry.

    The owner boundary and mutable-catalog guarantees are the same as
    ``ensure_tax_authority_in_transaction``. Exact replay precedes parent-state
    admission, preserving the existing ensure contract for retired parents.
    """
    _flush_authoring_transaction(db, tenant_id=tenant_id)
    code = _clean(command.code, "jurisdiction code")
    existing = db.scalar(
        select(TaxJurisdiction)
        .where(TaxJurisdiction.tenant_id == tenant_id, TaxJurisdiction.code == code)
        .execution_options(populate_existing=True)
    )
    if existing is not None:
        return _exact_jurisdiction_replay(
            existing,
            command=command,
            code=code,
            name=command.name.strip(),
            country_code=command.country_code.strip().upper(),
            subdivision_code=(
                command.subdivision_code.strip() if command.subdivision_code else None
            ),
        )
    # Refresh a possibly preloaded mutable parent before the established
    # creation helper performs its ordinary parent-state admission.
    _authority(db, tenant_id, command.authority_id, refresh=True)
    return _jurisdiction_contract(
        create_tax_jurisdiction(db, tenant_id=tenant_id, command=command)
    )


def ensure_tax_code_in_transaction(
    db: Session,
    *,
    tenant_id: UUID,
    jurisdiction_id: UUID,
    code: str,
    name: str,
    tax_kind_code: str,
    description: str | None = None,
) -> TaxCodeV1:
    """Flush/create or exact-replay a code; caller owns full rollback/retry.

    See ``ensure_tax_authority_in_transaction`` for the owner boundary, initial
    UOW flush and transaction-visible mutable-catalog replay guarantees.
    """
    _flush_authoring_transaction(db, tenant_id=tenant_id)
    normalized_code = _clean(code, "tax code")
    existing = db.scalar(
        select(TaxCode)
        .where(
            TaxCode.tenant_id == tenant_id,
            TaxCode.jurisdiction_id == jurisdiction_id,
            TaxCode.code == normalized_code,
        )
        .execution_options(populate_existing=True)
    )
    if existing is not None:
        return _exact_code_replay(
            existing,
            normalized_code=normalized_code,
            normalized_name=name.strip(),
            normalized_kind=tax_kind_code.strip(),
            normalized_description=description.strip() if description else None,
        )
    _jurisdiction(db, tenant_id, jurisdiction_id, refresh=True)
    return _code_contract(
        create_tax_code(
            db,
            tenant_id=tenant_id,
            jurisdiction_id=jurisdiction_id,
            code=code,
            name=name,
            tax_kind_code=tax_kind_code,
            description=description,
        )
    )


def ensure_tax_rule_in_transaction(
    db: Session, *, tenant_id: UUID, command: TaxRuleInput, _v2: bool = False
) -> TaxRuleV1:
    """Flush/publish or exact-replay one immutable published rule version.

    See ``ensure_tax_authority_in_transaction`` for whole-owner rollback/retry
    and pending-UOW flush guarantees. Rules and ordered bands are published
    through Tax's established publication helper. Unpublished rows fail closed;
    this API does not complete a transaction to publish them.
    """
    _flush_authoring_transaction(db, tenant_id=tenant_id)
    identity = (
        select(TaxRule)
        .where(
            TaxRule.tenant_id == tenant_id,
            TaxRule.tax_code_id == command.tax_code_id,
            TaxRule.version == command.version,
        )
        .execution_options(populate_existing=True)
    )
    existing = db.scalar(identity)
    # Currency in rule DTOs is supplied by the mutable jurisdiction catalog.
    # Refresh both parents even for immutable-rule replay.
    code = _code(db, tenant_id, command.tax_code_id, refresh=True)
    _jurisdiction(db, tenant_id, code.jurisdiction_id, refresh=True)
    if existing is None:
        try:
            existing = publish_tax_rule(
                db, tenant_id=tenant_id, command=command, _v2=_v2
            )
        except TaxConflict:
            # The helper's retired-parent/duplicate domain checks all precede
            # db.add/flush. A winner may now exist, and exact replay continues
            # to precede mutable-parent admission, as in the existing API.
            if not db.is_active or db.new or db.dirty or db.deleted:
                raise
            existing = db.scalar(identity)
            if existing is None:
                raise
    if _v2:
        result = _rule_contract(db, tenant_id=tenant_id, row=existing, _v2=True)
        if _rule_contract_content(result) != _rule_command_content(
            command
        ) or rule_policy(existing) != getattr(command, "dependency_policy", None):
            raise RefusedConflict("tax rule version has different content")
        return result
    return _exact_rule_replay(db, tenant_id=tenant_id, row=existing, command=command)


def ensure_tax_authority(
    db: Session, *, tenant_id: UUID, command: TaxAuthorityInput
) -> TaxAuthorityV1:
    """Create an authority or replay the exact active natural-key command."""

    code = command.code.strip()
    name = command.name.strip()
    authority_level_code = (
        command.authority_level_code.strip() if command.authority_level_code else None
    )
    existing = db.scalar(
        select(TaxAuthority).where(
            TaxAuthority.tenant_id == tenant_id,
            TaxAuthority.code == code,
        )
    )
    if existing is not None:
        return _exact_authority_replay(
            existing,
            code=code,
            name=name,
            authority_level_code=authority_level_code,
        )

    from dotmac_kernel.transactions import conflict_savepoint

    try:
        with conflict_savepoint(db):
            row = create_tax_authority(db, tenant_id=tenant_id, command=command)
    except (IntegrityError, TaxConflict) as exc:
        winner = db.scalar(
            select(TaxAuthority).where(
                TaxAuthority.tenant_id == tenant_id,
                TaxAuthority.code == code,
            )
        )
        if winner is None:
            if isinstance(exc, TaxConflict):
                raise
            raise RefusedConflict(f"tax authority {code} identity conflicts") from exc
        try:
            return _exact_authority_replay(
                winner,
                code=code,
                name=name,
                authority_level_code=authority_level_code,
            )
        except TaxConflict as conflict:
            raise conflict from exc
    return _authority_contract(row)


def _exact_authority_replay(
    row: TaxAuthority,
    *,
    code: str,
    name: str,
    authority_level_code: str | None,
) -> TaxAuthorityV1:
    contract = _authority_contract(row)
    if (
        contract.name,
        contract.authority_level_code,
        contract.status,
    ) != (name, authority_level_code, "active"):
        raise RefusedConflict(
            f"tax authority {code} exists with different current content"
        )
    return contract


def ensure_tax_jurisdiction(
    db: Session, *, tenant_id: UUID, command: TaxJurisdictionInput
) -> TaxJurisdictionV1:
    """Create a jurisdiction or replay its exact natural-key command."""

    code = command.code.strip()
    name = command.name.strip()
    country_code = command.country_code.strip().upper()
    subdivision_code = (
        command.subdivision_code.strip() if command.subdivision_code else None
    )
    existing = db.scalar(
        select(TaxJurisdiction).where(
            TaxJurisdiction.tenant_id == tenant_id,
            TaxJurisdiction.code == code,
        )
    )
    if existing is not None:
        return _exact_jurisdiction_replay(
            existing,
            command=command,
            code=code,
            name=name,
            country_code=country_code,
            subdivision_code=subdivision_code,
        )

    from dotmac_kernel.transactions import conflict_savepoint

    try:
        with conflict_savepoint(db):
            row = create_tax_jurisdiction(db, tenant_id=tenant_id, command=command)
    except IntegrityError as exc:
        winner = db.scalar(
            select(TaxJurisdiction).where(
                TaxJurisdiction.tenant_id == tenant_id,
                TaxJurisdiction.code == code,
            )
        )
        if winner is None:
            raise RefusedConflict(
                f"tax jurisdiction {code} identity conflicts"
            ) from exc
        try:
            return _exact_jurisdiction_replay(
                winner,
                command=command,
                code=code,
                name=name,
                country_code=country_code,
                subdivision_code=subdivision_code,
            )
        except TaxConflict as conflict:
            raise conflict from exc
    return _jurisdiction_contract(row)


def _exact_jurisdiction_replay(
    row: TaxJurisdiction,
    *,
    command: TaxJurisdictionInput,
    code: str,
    name: str,
    country_code: str,
    subdivision_code: str | None,
) -> TaxJurisdictionV1:
    contract = _jurisdiction_contract(row)
    if (
        contract.authority_id,
        contract.name,
        contract.country_code,
        contract.subdivision_code,
        contract.currency,
        contract.status,
    ) != (
        command.authority_id,
        name,
        country_code,
        subdivision_code,
        command.currency,
        "active",
    ):
        raise RefusedConflict(
            f"tax jurisdiction {code} exists with different current content"
        )
    return contract


def ensure_tax_code(
    db: Session,
    *,
    tenant_id: UUID,
    jurisdiction_id: UUID,
    code: str,
    name: str,
    tax_kind_code: str,
    description: str | None = None,
) -> TaxCodeV1:
    """Create a tax code or replay its exact jurisdiction-local command."""

    normalized_code = code.strip()
    normalized_name = name.strip()
    normalized_kind = tax_kind_code.strip()
    normalized_description = description.strip() if description else None
    existing = db.scalar(
        select(TaxCode).where(
            TaxCode.tenant_id == tenant_id,
            TaxCode.jurisdiction_id == jurisdiction_id,
            TaxCode.code == normalized_code,
        )
    )
    if existing is not None:
        return _exact_code_replay(
            existing,
            normalized_code=normalized_code,
            normalized_name=normalized_name,
            normalized_kind=normalized_kind,
            normalized_description=normalized_description,
        )

    from dotmac_kernel.transactions import conflict_savepoint

    try:
        with conflict_savepoint(db):
            row = create_tax_code(
                db,
                tenant_id=tenant_id,
                jurisdiction_id=jurisdiction_id,
                code=code,
                name=name,
                tax_kind_code=tax_kind_code,
                description=description,
            )
    except IntegrityError as exc:
        winner = db.scalar(
            select(TaxCode).where(
                TaxCode.tenant_id == tenant_id,
                TaxCode.jurisdiction_id == jurisdiction_id,
                TaxCode.code == normalized_code,
            )
        )
        if winner is None:
            raise RefusedConflict(
                f"tax code {normalized_code} identity conflicts"
            ) from exc
        try:
            return _exact_code_replay(
                winner,
                normalized_code=normalized_code,
                normalized_name=normalized_name,
                normalized_kind=normalized_kind,
                normalized_description=normalized_description,
            )
        except TaxConflict as conflict:
            raise conflict from exc
    return _code_contract(row)


def _exact_code_replay(
    row: TaxCode,
    *,
    normalized_code: str,
    normalized_name: str,
    normalized_kind: str,
    normalized_description: str | None,
) -> TaxCodeV1:
    contract = _code_contract(row)
    if (
        contract.name,
        contract.tax_kind_code,
        contract.description,
        contract.status,
    ) != (
        normalized_name,
        normalized_kind,
        normalized_description,
        "active",
    ):
        raise RefusedConflict(
            f"tax code {normalized_code} exists with different current content"
        )
    return contract


def _rule_command_content(command: TaxRuleInput) -> tuple[object, ...]:
    return (
        command.effective_from,
        command.effective_to,
        command.priority,
        command.fact_kind.strip(),
        command.recognition_basis_code.strip(),
        command.transaction_side,
        command.calculation_method,
        command.rate,
        command.fixed_amount,
        command.inclusive,
        command.recoverable_rate,
        command.party_category.strip() if command.party_category else None,
        command.supply_category.strip() if command.supply_category else None,
        command.place_code.strip() if command.place_code else None,
        command.treatment_code,
        command.calculation_sequence,
        command.calculation_base_code,
        tuple(
            TaxRuleBandV1(
                sequence=band.sequence,
                lower_bound=band.lower_bound,
                upper_bound=band.upper_bound,
                rate=band.rate,
            )
            for band in sorted(command.bands, key=lambda item: item.sequence)
        ),
    )


def _rule_contract_content(contract: TaxRuleV1) -> tuple[object, ...]:
    return (
        contract.effective_from,
        contract.effective_to,
        contract.priority,
        contract.fact_kind,
        contract.recognition_basis_code,
        contract.transaction_side,
        contract.calculation_method,
        contract.rate,
        contract.fixed_amount,
        contract.inclusive,
        contract.recoverable_rate,
        contract.party_category,
        contract.supply_category,
        contract.place_code,
        contract.treatment_code,
        contract.calculation_sequence,
        contract.calculation_base_code,
        contract.bands,
    )


def ensure_tax_rule(
    db: Session, *, tenant_id: UUID, command: TaxRuleInput
) -> TaxRuleV1:
    """Publish a rule or replay exact content for its immutable version."""

    existing = db.scalar(
        select(TaxRule).where(
            TaxRule.tenant_id == tenant_id,
            TaxRule.tax_code_id == command.tax_code_id,
            TaxRule.version == command.version,
        )
    )
    if existing is not None:
        return _exact_rule_replay(
            db, tenant_id=tenant_id, row=existing, command=command
        )

    from dotmac_kernel.transactions import conflict_savepoint

    try:
        with conflict_savepoint(db):
            row = publish_tax_rule(db, tenant_id=tenant_id, command=command)
    except (IntegrityError, TaxConflict) as exc:
        winner = db.scalar(
            select(TaxRule).where(
                TaxRule.tenant_id == tenant_id,
                TaxRule.tax_code_id == command.tax_code_id,
                TaxRule.version == command.version,
            )
        )
        if winner is None:
            if isinstance(exc, TaxConflict):
                raise
            raise RefusedConflict("tax rule version identity conflicts") from exc
        try:
            return _exact_rule_replay(
                db,
                tenant_id=tenant_id,
                row=winner,
                command=command,
            )
        except TaxConflict as conflict:
            raise conflict from exc
    return _rule_contract(db, tenant_id=tenant_id, row=row)


def _exact_rule_replay(
    db: Session,
    *,
    tenant_id: UUID,
    row: TaxRule,
    command: TaxRuleInput,
) -> TaxRuleV1:
    contract = _rule_contract(db, tenant_id=tenant_id, row=row)
    if _rule_contract_content(contract) != _rule_command_content(command):
        raise RefusedConflict("tax rule version exists with different current content")
    return contract


def _supersession_contract(
    db: Session, *, tenant_id: UUID, row: TaxRuleSupersession, _v2: bool = False
) -> TaxRuleSupersessionV1:
    replacement = db.scalar(
        select(TaxRule).where(
            TaxRule.tenant_id == tenant_id, TaxRule.id == row.replacement_rule_id
        )
    )
    if replacement is None:
        raise TaxConflict("fault: supersession replacement is missing")
    contract_type: type[TaxRuleSupersessionV1] = (
        TaxRuleSupersessionV2 if _v2 else TaxRuleSupersessionV1
    )
    return contract_type(
        tenant_id,
        row.id,
        row.predecessor_rule_id,
        row.predecessor_version,
        _rule_contract(db, tenant_id=tenant_id, row=replacement, _v2=_v2),
        row.effective_from,
        row.actor_id,
        row.published_by_ref,
        row.reason,
        row.evidence_ref,
        row.source_ref,
        row.source_version,
        _utc_datetime(row.published_at),
    )


def supersede_tax_rule(
    db: Session,
    *,
    tenant_id: UUID,
    command: TaxRuleSupersessionInput,
    published_at: datetime | None = None,
    _v2: bool = False,
) -> TaxRuleSupersessionV1:
    """Append one explicit replacement, flush only; caller owns rollback/retry.

    The tenant/code row serializes competing policy authors. Exact source replay
    precedes leaf validation so later replacements never invalidate a retry.
    """
    predecessor = db.scalar(
        select(TaxRule).where(
            TaxRule.tenant_id == tenant_id,
            TaxRule.id == command.predecessor_rule_id,
            TaxRule.is_published.is_(True),
        )
    )
    if predecessor is None:
        raise TaxNotFound("predecessor tax rule was not found")
    db.execute(
        select(TaxCode.id)
        .where(TaxCode.tenant_id == tenant_id, TaxCode.id == predecessor.tax_code_id)
        .with_for_update(key_share=True)
    ).scalar_one()
    metadata = tuple(
        _clean(value, label)
        for value, label in (
            (command.published_by_ref, "publisher"),
            (command.reason, "reason"),
            (command.evidence_ref, "evidence reference"),
            (command.source_ref, "source reference"),
            (command.source_version, "source version"),
        )
    )
    existing = db.scalar(
        select(TaxRuleSupersession).where(
            TaxRuleSupersession.tenant_id == tenant_id,
            TaxRuleSupersession.source_ref == metadata[3],
            TaxRuleSupersession.source_version == metadata[4],
        )
    )
    if existing is not None:
        contract = _supersession_contract(
            db, tenant_id=tenant_id, row=existing, _v2=_v2
        )
        if (
            contract.predecessor_rule_id != command.predecessor_rule_id
            or contract.predecessor_version != command.predecessor_version
            or contract.effective_from != command.effective_from
            or contract.actor_id != command.actor_id
            or (
                contract.published_by_ref,
                contract.reason,
                contract.evidence_ref,
                contract.source_ref,
                contract.source_version,
            )
            != metadata
            or contract.replacement.tax_code_id != command.replacement.tax_code_id
            or contract.replacement.version != command.replacement.version
            or _rule_contract_content(contract.replacement)
            != _rule_command_content(command.replacement)
            or getattr(contract.replacement, "dependency_policy", None)
            != getattr(command.replacement, "dependency_policy", None)
        ):
            raise TaxConflict(
                "fault: supersession source identity has different content"
            )
        return contract
    if predecessor.version != command.predecessor_version:
        raise RefusedConflict("predecessor tax rule version is stale")
    if (
        db.scalar(
            select(TaxRuleSupersession.id).where(
                TaxRuleSupersession.tenant_id == tenant_id,
                TaxRuleSupersession.predecessor_rule_id == predecessor.id,
            )
        )
        is not None
    ):
        raise RefusedConflict("predecessor tax rule has already been superseded")
    replacement = command.replacement
    identity = (
        "tax_code_id",
        "priority",
        "fact_kind",
        "recognition_basis_code",
        "transaction_side",
        "party_category",
        "supply_category",
        "place_code",
    )
    old = _rule_contract(db, tenant_id=tenant_id, row=predecessor, _v2=_v2)
    for name in identity:
        value = getattr(replacement, name)
        if isinstance(value, str):
            value = value.strip()
        if value != getattr(old, name):
            raise Refused("supersession must preserve applicability identity")
    if (
        replacement.version <= predecessor.version
        or replacement.effective_from != command.effective_from
        or command.effective_from < predecessor.effective_from
        or (
            predecessor.effective_to is not None
            and command.effective_from > predecessor.effective_to
        )
        or replacement.effective_to != predecessor.effective_to
    ):
        raise Refused("supersession must replace the remaining predecessor interval")
    when = published_at or datetime.now(UTC)
    _require_aware_input(when)
    successor = publish_tax_rule(
        db, tenant_id=tenant_id, command=replacement, published_at=when, _v2=_v2
    )
    row = TaxRuleSupersession(
        tenant_id=tenant_id,
        predecessor_rule_id=predecessor.id,
        predecessor_version=predecessor.version,
        replacement_rule_id=successor.id,
        replacement_version=successor.version,
        effective_from=command.effective_from,
        actor_id=command.actor_id,
        published_by_ref=metadata[0],
        reason=metadata[1],
        evidence_ref=metadata[2],
        source_ref=metadata[3],
        source_version=metadata[4],
        published_at=when,
    )
    db.add(row)
    db.flush()
    return _supersession_contract(db, tenant_id=tenant_id, row=row, _v2=_v2)


def _classification_command_content(
    command: TaxSubjectClassificationInput,
    *,
    subject_ref: str,
    category_code: str,
    basis_code: str,
    evidence_ref: str,
    published_by_ref: str,
    source_ref: str,
    source_version: str,
    fingerprint: str,
) -> tuple[object, ...]:
    return (
        command.tax_code_id,
        command.subject_kind,
        subject_ref,
        category_code,
        command.version,
        command.effective_from,
        command.effective_to,
        basis_code,
        evidence_ref,
        published_by_ref,
        source_ref,
        source_version,
        fingerprint,
    )


def _classification_contract_content(
    contract: TaxSubjectClassificationV1,
) -> tuple[object, ...]:
    return (
        contract.tax_code_id,
        contract.subject_kind,
        contract.subject_ref,
        contract.category_code,
        contract.version,
        contract.effective_from,
        contract.effective_to,
        contract.basis_code,
        contract.evidence_ref,
        contract.published_by_ref,
        contract.source_ref,
        contract.source_version,
        contract.source_fingerprint,
    )


def _exact_classification_replay(
    row: TaxSubjectClassification,
    *,
    expected: tuple[object, ...],
    identity: str,
) -> TaxSubjectClassificationV1:
    contract = _classification_contract(row)
    if _classification_contract_content(contract) != expected:
        conflict_identity = "source identity" if identity == "source" else identity
        raise RefusedConflict(
            f"tax classification {conflict_identity} exists with different "
            "current content"
        )
    return contract


def ensure_tax_subject_classification(
    db: Session,
    *,
    tenant_id: UUID,
    command: TaxSubjectClassificationInput,
) -> TaxSubjectClassificationV1:
    """Publish classification evidence or replay either exact identity."""

    subject_ref = command.subject_ref.strip()
    category_code = command.category_code.strip()
    basis_code = command.basis_code.strip()
    evidence_ref = command.evidence_ref.strip()
    published_by_ref = command.published_by_ref.strip()
    source_ref = command.source_ref.strip()
    source_version = command.source_version.strip()
    fingerprint = _classification_fingerprint(
        command,
        subject_ref=subject_ref,
        category_code=category_code,
        basis_code=basis_code,
        evidence_ref=evidence_ref,
        published_by_ref=published_by_ref,
        source_ref=source_ref,
        source_version=source_version,
    )
    expected = _classification_command_content(
        command,
        subject_ref=subject_ref,
        category_code=category_code,
        basis_code=basis_code,
        evidence_ref=evidence_ref,
        published_by_ref=published_by_ref,
        source_ref=source_ref,
        source_version=source_version,
        fingerprint=fingerprint,
    )
    source_match = db.scalar(
        select(TaxSubjectClassification).where(
            TaxSubjectClassification.tenant_id == tenant_id,
            TaxSubjectClassification.source_ref == source_ref,
            TaxSubjectClassification.source_version == source_version,
        )
    )
    if source_match is not None:
        return _exact_classification_replay(
            source_match,
            expected=expected,
            identity="source",
        )
    version_match = db.scalar(
        select(TaxSubjectClassification).where(
            TaxSubjectClassification.tenant_id == tenant_id,
            TaxSubjectClassification.tax_code_id == command.tax_code_id,
            TaxSubjectClassification.subject_kind == command.subject_kind,
            TaxSubjectClassification.subject_ref == subject_ref,
            TaxSubjectClassification.version == command.version,
        )
    )
    if version_match is not None:
        return _exact_classification_replay(
            version_match,
            expected=expected,
            identity="version",
        )

    from dotmac_kernel.transactions import conflict_savepoint

    try:
        with conflict_savepoint(db):
            row = publish_tax_subject_classification(
                db,
                tenant_id=tenant_id,
                command=command,
            )
    except (IntegrityError, TaxConflict) as exc:
        source_winner = db.scalar(
            select(TaxSubjectClassification).where(
                TaxSubjectClassification.tenant_id == tenant_id,
                TaxSubjectClassification.source_ref == source_ref,
                TaxSubjectClassification.source_version == source_version,
            )
        )
        version_winner = db.scalar(
            select(TaxSubjectClassification).where(
                TaxSubjectClassification.tenant_id == tenant_id,
                TaxSubjectClassification.tax_code_id == command.tax_code_id,
                TaxSubjectClassification.subject_kind == command.subject_kind,
                TaxSubjectClassification.subject_ref == subject_ref,
                TaxSubjectClassification.version == command.version,
            )
        )
        if (
            source_winner is not None
            and version_winner is not None
            and source_winner.id == version_winner.id
        ):
            contract = _classification_contract(source_winner)
            if _classification_contract_content(contract) == expected:
                return contract
        if isinstance(exc, TaxConflict):
            raise
        if source_winner is None or version_winner is None:
            raise RefusedConflict("tax classification identity conflicts") from exc
        if source_winner.id != version_winner.id:
            raise RefusedConflict(
                "tax classification identities resolve to different records"
            ) from exc
        raise RefusedConflict(
            "tax classification source and version identity exists with different "
            "current content"
        ) from exc
    return _classification_contract(row)


def _optional_match(configured: str | None, observed: str | None) -> bool:
    return configured is None or configured == observed


def _subject_classification(
    db: Session,
    *,
    tenant_id: UUID,
    tax_code_id: UUID,
    subject_kind: str,
    subject_ref: str | None,
    direct_category: str | None,
    occurred_on: date,
) -> tuple[str | None, TaxSubjectClassification | None]:
    if subject_ref is None:
        return direct_category, None
    cleaned_ref = _clean(subject_ref, f"{subject_kind} reference")
    rows = db.scalars(
        select(TaxSubjectClassification)
        .where(
            TaxSubjectClassification.tenant_id == tenant_id,
            TaxSubjectClassification.tax_code_id == tax_code_id,
            TaxSubjectClassification.subject_kind == subject_kind,
            TaxSubjectClassification.subject_ref == cleaned_ref,
            TaxSubjectClassification.effective_from <= occurred_on,
            (TaxSubjectClassification.effective_to.is_(None))
            | (TaxSubjectClassification.effective_to >= occurred_on),
        )
        .order_by(TaxSubjectClassification.version.desc())
    ).all()
    if not rows:
        return direct_category, None
    selected = rows[0]
    if direct_category is not None and direct_category != selected.category_code:
        raise RefusedConflict(
            f"{subject_kind} tax category conflicts with owned classification"
        )
    return selected.category_code, selected


def _refuse_lapsed_rates(
    db: Session, tenant_id: UUID, fact: TaxFact, applying: set[UUID]
) -> None:
    """A tax still in use whose rate ended, with none after it, is refused: it is
    never left out silently beside another tax. A last day says it is over."""
    lapsed = db.scalars(
        select(TaxCode.code)
        .join(
            TaxRule,
            (TaxRule.tenant_id == TaxCode.tenant_id)
            & (TaxRule.tax_code_id == TaxCode.id),
        )
        .where(
            TaxCode.tenant_id == tenant_id,
            TaxCode.jurisdiction_id == fact.jurisdiction_id,
            TaxCode.status == "active",
            (TaxCode.ends_on.is_(None)) | (TaxCode.ends_on >= fact.occurred_on),
            TaxCode.id.not_in(applying),
            TaxRule.is_published.is_(True),
            TaxRule.fact_kind == fact.fact_kind,
            TaxRule.recognition_basis_code == fact.recognition_basis_code,
            TaxRule.transaction_side == fact.transaction_side,
            TaxRule.effective_to < fact.occurred_on,
        )
        .distinct()
    ).all()
    if lapsed:
        raise Refused(
            f"the rate of {', '.join(sorted(lapsed))} has ended: give it a new "
            "rate, or the tax a last day"
        )


def _applicable_rules(
    db: Session,
    tenant_id: UUID,
    fact: TaxFact,
    only_codes: frozenset[UUID] | None = None,
) -> list[_ApplicableTaxRule]:
    rows = db.scalars(
        select(TaxRule)
        .join(
            TaxCode,
            (TaxCode.tenant_id == TaxRule.tenant_id)
            & (TaxCode.id == TaxRule.tax_code_id),
        )
        .where(
            TaxRule.tenant_id == tenant_id,
            TaxRule.is_published.is_(True),
            TaxCode.jurisdiction_id == fact.jurisdiction_id,
            TaxCode.status == "active",
            (TaxCode.ends_on.is_(None)) | (TaxCode.ends_on >= fact.occurred_on),
            TaxRule.fact_kind == fact.fact_kind,
            TaxRule.recognition_basis_code == fact.recognition_basis_code,
            TaxRule.transaction_side == fact.transaction_side,
            ~select(TaxRuleSupersession.id)
            .where(
                TaxRuleSupersession.tenant_id == tenant_id,
                TaxRuleSupersession.predecessor_rule_id == TaxRule.id,
                TaxRuleSupersession.effective_from <= fact.occurred_on,
            )
            .exists(),
            TaxRule.effective_from <= fact.occurred_on,
            (TaxRule.effective_to.is_(None))
            | (TaxRule.effective_to >= fact.occurred_on),
            *(() if only_codes is None else (TaxRule.tax_code_id.in_(only_codes),)),
        )
    ).all()
    if only_codes is not None and {row.tax_code_id for row in rows} != only_codes:
        raise Refused("no applicable tax rule")
    if not rows:
        raise Refused("no applicable tax rule")
    # with named taxes each of them has a rate today, checked above
    if only_codes is None:
        _refuse_lapsed_rates(db, tenant_id, fact, {row.tax_code_id for row in rows})

    codes = {
        row.id: row.code
        for row in db.scalars(
            select(TaxCode).where(
                TaxCode.tenant_id == tenant_id,
                TaxCode.id.in_({rule.tax_code_id for rule in rows}),
            )
        ).all()
    }
    grouped: dict[UUID, list[TaxRule]] = {}
    for row in rows:
        grouped.setdefault(row.tax_code_id, []).append(row)

    selected_rules: list[_ApplicableTaxRule] = []
    for tax_code_id, candidates in grouped.items():
        party_category, party_classification = _subject_classification(
            db,
            tenant_id=tenant_id,
            tax_code_id=tax_code_id,
            subject_kind="party",
            subject_ref=fact.counterparty_ref,
            direct_category=fact.party_category,
            occurred_on=fact.occurred_on,
        )
        supply_category, supply_classification = _subject_classification(
            db,
            tenant_id=tenant_id,
            tax_code_id=tax_code_id,
            subject_kind="supply",
            subject_ref=fact.supply_ref,
            direct_category=fact.supply_category,
            occurred_on=fact.occurred_on,
        )
        place_code, place_classification = _subject_classification(
            db,
            tenant_id=tenant_id,
            tax_code_id=tax_code_id,
            subject_kind="place",
            subject_ref=fact.place_ref,
            direct_category=fact.place_code,
            occurred_on=fact.occurred_on,
        )
        ranked = [
            (
                row.priority,
                sum(
                    value is not None
                    for value in (
                        row.party_category,
                        row.supply_category,
                        row.place_code,
                    )
                ),
                row.version,
                row,
            )
            for row in candidates
            if _optional_match(row.party_category, party_category)
            and _optional_match(row.supply_category, supply_category)
            and _optional_match(row.place_code, place_code)
        ]
        if not ranked:
            raise Refused(f"no applicable tax rule for {codes[tax_code_id]}")
        ranked.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
        top = ranked[0]
        if len(ranked) > 1 and ranked[1][:2] == top[:2]:
            raise Refused(
                f"tax determination for {codes[tax_code_id]} is ambiguous at "
                "the highest priority"
            )
        selected_rules.append(
            _ApplicableTaxRule(
                rule=top[3],
                party_category=party_category,
                supply_category=supply_category,
                place_code=place_code,
                party_classification=party_classification,
                supply_classification=supply_classification,
                place_classification=place_classification,
                tax_code=codes[tax_code_id],
            )
        )
    if not selected_rules:
        raise Refused("no applicable tax rule")
    selected_rules.sort(
        key=lambda item: (item.rule.calculation_sequence, item.tax_code)
    )
    sequences = [item.rule.calculation_sequence for item in selected_rules]
    if len(sequences) != len(set(sequences)):
        raise Refused("tax calculation sequence is ambiguous")
    if any(item.rule.inclusive for item in selected_rules) and len(selected_rules) > 1:
        raise Refused("inclusive tax cannot be combined with another tax component")
    return selected_rules


def _calculate_rule(
    rule: TaxRule,
    *,
    calculation_base: Decimal,
    minor_units: int,
) -> tuple[Decimal, Decimal, list[tuple[Decimal, Decimal | None, Decimal]]]:
    base = calculation_base
    line_values: list[tuple[Decimal, Decimal | None, Decimal]] = []
    if rule.calculation_method == "percentage":
        if rule.rate is None:
            raise TaxRuleViolation("fault: percentage tax rule has no rate")
        if rule.inclusive:
            taxable = base / (Decimal(1) + rule.rate)
            tax_amount = base - taxable
            base = taxable
        else:
            tax_amount = base * rule.rate
        tax_amount = _round(tax_amount, minor_units)
        base = _round(base, minor_units)
        line_values.append((base, rule.rate, tax_amount))
    elif rule.calculation_method == "fixed":
        if rule.fixed_amount is None:
            raise TaxRuleViolation("fault: fixed tax rule has no amount")
        tax_amount = _round(rule.fixed_amount, minor_units)
        base = _round(base, minor_units)
        line_values.append((base, None, tax_amount))
    else:
        tax_amount = Decimal(0)
        if not rule.bands:
            raise TaxRuleViolation("fault: progressive tax rule has no bands")
        for band in rule.bands:
            upper = base if band.upper_bound is None else min(base, band.upper_bound)
            taxable = max(Decimal(0), upper - band.lower_bound)
            amount = _round(taxable * band.rate, minor_units)
            line_values.append((taxable, band.rate, amount))
            tax_amount += amount
        tax_amount = _round(tax_amount, minor_units)
        base = _round(base, minor_units)
    return base, tax_amount, line_values


def _validate_tax_fact(
    db: Session, *, tenant_id: UUID, fact: TaxFact
) -> tuple[TaxJurisdiction, str, str, str]:
    jurisdiction = _jurisdiction(db, tenant_id, fact.jurisdiction_id)
    if not _currency_matches(
        fact.base_amount.currency,
        jurisdiction.currency_code,
        jurisdiction.minor_units,
    ):
        raise Refused("tax fact uses the wrong jurisdiction currency")
    if fact.base_amount.amount < 0:
        raise Refused("tax fact base amount must be non-negative")
    source_ref = _clean(fact.source_ref, "source reference")
    source_version = _clean(fact.source_version, "source version")
    fingerprint = _fact_fingerprint(
        fact, source_ref=source_ref, source_version=source_version
    )
    return jurisdiction, source_ref, source_version, fingerprint


def _determine_tax_set_row(
    db: Session,
    *,
    tenant_id: UUID,
    fact: TaxFact,
    determined_at: datetime,
) -> TaxDeterminationSet:
    _require_aware_input(determined_at)
    jurisdiction, source_ref, source_version, fingerprint = _validate_tax_fact(
        db, tenant_id=tenant_id, fact=fact
    )
    legacy = db.scalar(
        select(TaxDetermination).where(
            TaxDetermination.tenant_id == tenant_id,
            TaxDetermination.source_ref == source_ref,
            TaxDetermination.source_version == source_version,
            TaxDetermination.determination_set_id.is_(None),
        )
    )
    existing = db.scalar(
        select(TaxDeterminationSet).where(
            TaxDeterminationSet.tenant_id == tenant_id,
            TaxDeterminationSet.source_ref == source_ref,
            TaxDeterminationSet.source_version == source_version,
        )
    )
    if legacy is not None and existing is not None:
        raise TaxConflict(
            "fault: tax source version has conflicting determination owners"
        )
    if legacy is not None:
        a1_fingerprint = _a1_fact_fingerprint(
            fact, source_ref=source_ref, source_version=source_version
        )
        if (
            fact.supply_ref is not None
            or fact.place_ref is not None
            or legacy.source_fingerprint != a1_fingerprint
        ):
            raise TaxConflict(
                "fault: tax source version was reused with different facts"
            )
        raise TaxConflict(
            "fault: tax source version was already determined through the legacy "
            "single-component API"
        )
    if existing is not None:
        if existing.source_fingerprint != fingerprint:
            raise TaxConflict(
                "fault: tax source version was reused with different facts"
            )
        return existing
    if jurisdiction.status != "active":
        raise RefusedConflict("tax determination cannot use a retired jurisdiction")

    row = _build_tax_policy_result(
        db,
        tenant_id=tenant_id,
        fact=fact,
        determined_at=determined_at,
        jurisdiction=jurisdiction,
        source_ref=source_ref,
        source_version=source_version,
        fingerprint=fingerprint,
    )
    db.add(row)
    db.flush()
    row.result_fingerprint = _result_content_fingerprint(row)
    row.result_seal_state = "sealed"
    db.flush()
    return row


def _build_tax_policy_result(
    db: Session,
    *,
    tenant_id: UUID,
    fact: TaxFact,
    determined_at: datetime,
    jurisdiction: TaxJurisdiction,
    source_ref: str,
    source_version: str,
    fingerprint: str,
    dependency_fact: TaxFactV2 | None = None,
    only_codes: frozenset[UUID] | None = None,
) -> TaxDeterminationSet:
    prior_results = (
        resolve_prior_results(db, tenant_id=tenant_id, command=dependency_fact)
        if dependency_fact is not None
        else ()
    )
    selected_rules = _applicable_rules(db, tenant_id, fact, only_codes)
    if dependency_fact is None and any(
        item.rule.dependency_selection is not None for item in selected_rules
    ):
        raise TaxRuleViolation("fault: dependency rule requires determine_tax_set_v2")
    has_external = any(
        item.rule.calculation_base_code == DEPENDENCY_BASE for item in selected_rules
    )
    if has_external and any(
        item.rule.calculation_base_code == "source_plus_prior_tax"
        or item.rule.inclusive
        for item in selected_rules
    ):
        raise TaxRuleViolation(
            "fault: external dependency cannot combine with "
            "local compound or inclusive bases"
        )
    determination_set_id = uuid4()
    source_amount = _round(fact.base_amount.amount, jurisdiction.minor_units)
    prior_tax = Decimal(0)
    inclusive_tax = Decimal(0)
    components: list[TaxDetermination] = []
    for applicable in selected_rules:
        rule = applicable.rule
        calculation_base = source_amount
        if rule.calculation_base_code == "source_plus_prior_tax":
            calculation_base += prior_tax
        dependency_policy = rule_policy(rule)
        snapshots: tuple[TaxDependencyComponentV1, ...] = ()
        if rule.calculation_base_code == DEPENDENCY_BASE:
            if dependency_policy is None:
                raise TaxRuleViolation("fault: dependency rule has no policy")
            snapshots = select_dependency_components(dependency_policy, prior_results)
            calculation_base += sum(
                (item.tax_amount.amount for item in snapshots), Decimal(0)
            )
        elif dependency_policy is not None:
            raise TaxRuleViolation(
                "fault: dependency policy has an incompatible calculation base"
            )
        base, tax_amount, line_values = _calculate_rule(
            rule,
            calculation_base=calculation_base,
            minor_units=jurisdiction.minor_units,
        )
        recoverable = _round(
            tax_amount * rule.recoverable_rate, jurisdiction.minor_units
        )
        non_recoverable = tax_amount - recoverable
        determination_id = uuid4()
        component = TaxDetermination(
            id=determination_id,
            tenant_id=tenant_id,
            determination_set_id=determination_set_id,
            component_sequence=rule.calculation_sequence,
            jurisdiction_id=jurisdiction.id,
            tax_code_id=rule.tax_code_id,
            rule_id=rule.id,
            rule_version=rule.version,
            occurred_on=fact.occurred_on,
            fact_kind=fact.fact_kind,
            recognition_basis_code=fact.recognition_basis_code,
            transaction_side=fact.transaction_side,
            treatment_code=rule.treatment_code,
            calculation_base_code=rule.calculation_base_code,
            inclusive=rule.inclusive,
            party_category=applicable.party_category,
            supply_category=applicable.supply_category,
            place_code=applicable.place_code,
            party_classification_id=(
                applicable.party_classification.id
                if applicable.party_classification
                else None
            ),
            supply_classification_id=(
                applicable.supply_classification.id
                if applicable.supply_classification
                else None
            ),
            place_classification_id=(
                applicable.place_classification.id
                if applicable.place_classification
                else None
            ),
            base_amount=base,
            tax_amount=tax_amount,
            recoverable_amount=recoverable,
            non_recoverable_amount=non_recoverable,
            currency_code=jurisdiction.currency_code,
            minor_units=jurisdiction.minor_units,
            source_ref=source_ref,
            source_version=source_version,
            source_fingerprint=fingerprint,
            evidence_ref=_clean(fact.evidence_ref, "evidence reference"),
            counterparty_ref=(
                fact.counterparty_ref.strip() if fact.counterparty_ref else None
            ),
            determined_at=determined_at,
        )
        if dependency_policy is not None:
            attach_dependency_components(component, dependency_policy, snapshots)
        component.lines.extend(
            TaxDeterminationLine(
                id=uuid4(),
                tenant_id=tenant_id,
                determination_id=determination_id,
                sequence=sequence,
                taxable_amount=taxable,
                rate=rate,
                tax_amount=amount,
            )
            for sequence, (taxable, rate, amount) in enumerate(line_values, start=1)
        )
        components.append(component)
        prior_tax += tax_amount
        if rule.inclusive:
            inclusive_tax += tax_amount

    tax_amount = _round(prior_tax, jurisdiction.minor_units)
    net_amount = _round(source_amount - inclusive_tax, jurisdiction.minor_units)
    gross_amount = _round(net_amount + tax_amount, jurisdiction.minor_units)
    row = TaxDeterminationSet(
        id=determination_set_id,
        tenant_id=tenant_id,
        jurisdiction_id=jurisdiction.id,
        occurred_on=fact.occurred_on,
        fact_kind=fact.fact_kind,
        recognition_basis_code=fact.recognition_basis_code,
        transaction_side=fact.transaction_side,
        source_amount=source_amount,
        net_amount=net_amount,
        tax_amount=tax_amount,
        gross_amount=gross_amount,
        currency_code=jurisdiction.currency_code,
        minor_units=jurisdiction.minor_units,
        source_ref=source_ref,
        source_version=source_version,
        source_fingerprint=fingerprint,
        result_seal_state="building",
        result_fingerprint=None,
        contract_version=2 if dependency_fact is not None else 1,
        evidence_ref=_clean(fact.evidence_ref, "evidence reference"),
        counterparty_ref=(
            fact.counterparty_ref.strip() if fact.counterparty_ref else None
        ),
        supply_ref=fact.supply_ref.strip() if fact.supply_ref else None,
        place_ref=fact.place_ref.strip() if fact.place_ref else None,
        determined_at=determined_at,
    )
    row.components.extend(components)
    if dependency_fact is not None:
        attach_prior_results(row, dependency_fact)
    _validate_persisted_result_structure(row)
    return row


def preview_tax_policy(
    db: Session,
    *,
    tenant_id: UUID,
    fact: TaxFact,
    determined_at: datetime,
    only_codes: frozenset[UUID] | None = None,
) -> TaxPolicyPreviewV1:
    """Read current persisted policy without writes or durable evidence IDs.

    Refusals raise the same typed errors as determination. Proposed unpublished
    replacements are outside this preview's scope. Source identities are not replayed.
    """
    _require_aware_input(determined_at)
    with db.no_autoflush:
        jurisdiction, source_ref, source_version, fingerprint = _validate_tax_fact(
            db, tenant_id=tenant_id, fact=fact
        )
        if jurisdiction.status != "active":
            raise RefusedConflict("tax preview cannot use a retired jurisdiction")
        row = _build_tax_policy_result(
            db,
            tenant_id=tenant_id,
            fact=fact,
            determined_at=determined_at,
            jurisdiction=jurisdiction,
            source_ref=source_ref,
            source_version=source_version,
            fingerprint=fingerprint,
            only_codes=only_codes,
        )
        currency = Currency(row.currency_code, row.minor_units)

        def money(amount: Decimal) -> Money:
            return _exact_money(amount, currency=currency, label="preview amount")

        return TaxPolicyPreviewV1(
            tenant_id,
            row.jurisdiction_id,
            row.occurred_on,
            money(row.source_amount),
            money(row.net_amount),
            money(row.tax_amount),
            money(row.gross_amount),
            tuple(
                TaxPolicyPreviewComponentV1(
                    cast(int, item.component_sequence),
                    item.tax_code_id,
                    item.rule_id,
                    item.rule_version,
                    cast(str, item.treatment_code),
                    cast(str, item.calculation_base_code),
                    cast(bool, item.inclusive),
                    money(item.base_amount),
                    money(item.tax_amount),
                    money(item.recoverable_amount),
                    money(item.non_recoverable_amount),
                    tuple(
                        TaxDeterminationLineV1(
                            line.sequence,
                            money(line.taxable_amount),
                            line.rate,
                            money(line.tax_amount),
                        )
                        for line in item.lines
                    ),
                )
                for item in row.components
            ),
        )


def determine_tax_set(
    db: Session,
    *,
    tenant_id: UUID,
    fact: TaxFact,
    determined_at: datetime,
) -> TaxDeterminationSetV1:
    """Determine and return an ORM-free, exact-money result contract."""

    row = _determine_tax_set_row(
        db,
        tenant_id=tenant_id,
        fact=fact,
        determined_at=determined_at,
    )
    try:
        return _determination_set_contract(row)
    except TaxConflict:
        raise
    except ValueError as exc:
        raise TaxConflict(
            f"fault: persisted determination set is invalid: {exc}"
        ) from exc


def determine_tax(
    db: Session,
    *,
    tenant_id: UUID,
    fact: TaxFact,
    determined_at: datetime,
) -> TaxDetermination:
    _require_aware_input(determined_at)
    jurisdiction, source_ref, source_version, fingerprint = _validate_tax_fact(
        db, tenant_id=tenant_id, fact=fact
    )
    legacy = db.scalar(
        select(TaxDetermination).where(
            TaxDetermination.tenant_id == tenant_id,
            TaxDetermination.source_ref == source_ref,
            TaxDetermination.source_version == source_version,
            TaxDetermination.determination_set_id.is_(None),
        )
    )
    existing_set = db.scalar(
        select(TaxDeterminationSet).where(
            TaxDeterminationSet.tenant_id == tenant_id,
            TaxDeterminationSet.source_ref == source_ref,
            TaxDeterminationSet.source_version == source_version,
        )
    )
    if legacy is not None and existing_set is not None:
        raise TaxConflict(
            "fault: tax source version has conflicting determination owners"
        )
    if legacy is not None:
        a1_fingerprint = _a1_fact_fingerprint(
            fact, source_ref=source_ref, source_version=source_version
        )
        if (
            fact.supply_ref is not None
            or fact.place_ref is not None
            or legacy.source_fingerprint != a1_fingerprint
        ):
            raise TaxConflict(
                "fault: tax source version was reused with different facts"
            )
        _require_aware_persisted(legacy.determined_at, "legacy determination time")
        return legacy
    if existing_set is not None:
        if existing_set.source_fingerprint != fingerprint:
            raise TaxConflict(
                "fault: tax source version was reused with different facts"
            )
        _determination_set_contract(existing_set)
        if len(existing_set.components) != 1:
            raise TaxRuleViolation(
                "fault: multiple tax components require the determine_tax_set API"
            )
        return existing_set.components[0]
    if jurisdiction.status != "active":
        raise RefusedConflict("tax determination cannot use a retired jurisdiction")
    if len(_applicable_rules(db, tenant_id, fact)) != 1:
        raise TaxRuleViolation(
            "fault: multiple tax components require the determine_tax_set API"
        )
    determination_set = _determine_tax_set_row(
        db,
        tenant_id=tenant_id,
        fact=fact,
        determined_at=determined_at,
    )
    if len(determination_set.components) != 1:
        raise TaxRuleViolation(
            "fault: multiple tax components require the determine_tax_set API"
        )
    _determination_set_contract(determination_set)
    return determination_set.components[0]


def create_statutory_report_definition(
    db: Session,
    *,
    tenant_id: UUID,
    jurisdiction_id: UUID,
    code: str,
    name: str,
    currency: Currency,
    payable_box_code: str,
    boxes: tuple[StatutoryReportBoxInput, ...],
) -> StatutoryReportDefinition:
    jurisdiction = _jurisdiction(db, tenant_id, jurisdiction_id)
    if not _currency_matches(
        currency, jurisdiction.currency_code, jurisdiction.minor_units
    ):
        raise Refused("report definition uses the wrong jurisdiction currency")
    if not boxes:
        raise Refused("report definition requires at least one box")
    box_codes = [_clean(item.box_code, "report box code") for item in boxes]
    if len(set(box_codes)) != len(box_codes):
        raise Refused("report box codes must be unique")
    payable = _clean(payable_box_code, "payable box code")
    if payable not in box_codes:
        raise Refused("payable box code is not declared")
    for item in boxes:
        tax_code = _code(db, tenant_id, item.tax_code_id)
        if tax_code.jurisdiction_id != jurisdiction.id:
            raise Refused("report box tax code belongs to another jurisdiction")
        if item.value_source not in {
            "base_amount",
            "tax_amount",
            "recoverable_amount",
            "non_recoverable_amount",
        }:
            raise TaxRuleViolation("fault: unknown report-box value source")
    row = StatutoryReportDefinition(
        tenant_id=tenant_id,
        jurisdiction_id=jurisdiction.id,
        code=_clean(code, "report definition code"),
        name=_clean(name, "report definition name"),
        currency_code=currency.code,
        minor_units=currency.minor_units,
        payable_box_code=payable,
        status="active",
    )
    row.boxes.extend(
        StatutoryReportBox(
            tenant_id=tenant_id,
            box_code=item.box_code.strip(),
            label=_clean(item.label, "report box label"),
            sequence=item.sequence,
            tax_code_id=item.tax_code_id,
            value_source=item.value_source,
            multiplier=item.multiplier,
        )
        for item in boxes
    )
    db.add(row)
    db.flush()
    return row


def create_filing_obligation(
    db: Session,
    *,
    tenant_id: UUID,
    definition_id: UUID,
    obligation_ref: str,
    period_start: date,
    period_end: date,
    due_on: date,
    taxpayer_ref: str,
) -> TaxFilingObligation:
    definition = db.scalar(
        select(StatutoryReportDefinition).where(
            StatutoryReportDefinition.tenant_id == tenant_id,
            StatutoryReportDefinition.id == definition_id,
        )
    )
    if definition is None:
        raise TaxNotFound("statutory report definition not found")
    if definition.status != "active":
        raise RefusedConflict("a retired return layout opens no new period")
    if period_end < period_start:
        raise Refused("filing period end precedes its start")
    row = TaxFilingObligation(
        tenant_id=tenant_id,
        definition_id=definition.id,
        obligation_ref=_clean(obligation_ref, "obligation reference"),
        period_start=period_start,
        period_end=period_end,
        due_on=due_on,
        taxpayer_ref=_clean(taxpayer_ref, "taxpayer reference"),
        status="open",
    )
    db.add(row)
    db.flush()
    return row


def _verified_determination_contracts_for_period(
    db: Session,
    *,
    tenant_id: UUID,
    jurisdiction_id: UUID,
    period_start: date,
    period_end: date,
    also: frozenset[UUID] = frozenset(),
) -> tuple[TaxDeterminationSetV1, ...]:
    """Return only sealed evidence for an authoritative report projection: the
    period's sets, and ``also``."""

    legacy_id = db.scalar(
        select(TaxDetermination.id)
        .where(
            TaxDetermination.tenant_id == tenant_id,
            TaxDetermination.jurisdiction_id == jurisdiction_id,
            TaxDetermination.occurred_on >= period_start,
            TaxDetermination.occurred_on <= period_end,
            TaxDetermination.determination_set_id.is_(None),
        )
        .limit(1)
    )
    if legacy_id is not None:
        raise TaxConflict(
            "fault: legacy unsealed determinations cannot feed an a3 statutory report; "
            "submit new source versions through determine_tax_set"
        )
    rows = db.scalars(
        select(TaxDeterminationSet)
        .where(
            TaxDeterminationSet.tenant_id == tenant_id,
            TaxDeterminationSet.jurisdiction_id == jurisdiction_id,
            (
                (TaxDeterminationSet.occurred_on >= period_start)
                & (TaxDeterminationSet.occurred_on <= period_end)
            )
            | TaxDeterminationSet.id.in_(also),
        )
        .order_by(
            TaxDeterminationSet.occurred_on,
            TaxDeterminationSet.source_ref,
            TaxDeterminationSet.source_version,
        )
    ).all()
    return tuple(
        _determination_set_contract(row, _v2=row.contract_version == 2) for row in rows
    )


def _filed_lines(db: Session, tenant_id: UUID) -> set[tuple[UUID, UUID]]:
    return {
        (row.determination_set_id, row.tax_code_id)
        for row in db.scalars(
            select(TaxReturnLine).where(TaxReturnLine.tenant_id == tenant_id)
        )
    }


def _claimed_by(
    db: Session, tenant_id: UUID, obligation_id: UUID
) -> set[tuple[UUID, UUID]]:
    """The lines that filed returns of this period hold."""
    return {
        (row.determination_set_id, row.tax_code_id)
        for row in db.scalars(
            select(TaxReturnLine)
            .join(TaxReturn, TaxReturn.id == TaxReturnLine.return_id)
            .where(
                TaxReturnLine.tenant_id == tenant_id,
                TaxReturn.obligation_id == obligation_id,
            )
        )
    }


def _late_sets(
    db: Session,
    *,
    tenant_id: UUID,
    definition: StatutoryReportDefinition,
    before: date,
) -> frozenset[UUID]:
    """Determinations dated in a period already filed that no filed return
    holds: they go in the next one, as the difference. A retired layout has no
    next one, so the layout that holds the same tax takes its periods over."""
    codes = {box.tax_code_id for box in definition.boxes}
    held = {definition.id: codes}
    for old in db.scalars(
        select(StatutoryReportDefinition).where(
            StatutoryReportDefinition.tenant_id == tenant_id,
            StatutoryReportDefinition.jurisdiction_id == definition.jurisdiction_id,
            StatutoryReportDefinition.status == "retired",
            StatutoryReportDefinition.id != definition.id,
        )
    ):
        held[old.id] = codes & {box.tax_code_id for box in old.boxes}
    filed = _filed_lines(db, tenant_id)
    late: set[UUID] = set()
    returns = db.execute(
        select(TaxFilingObligation, StatutoryReport)
        .join(TaxReturn, TaxReturn.obligation_id == TaxFilingObligation.id)
        .join(StatutoryReport, StatutoryReport.id == TaxReturn.report_id)
        .where(
            TaxFilingObligation.tenant_id == tenant_id,
            TaxFilingObligation.definition_id.in_(held),
            TaxFilingObligation.period_end < before,
            TaxReturn.status.in_(("filed", "accepted")),
        )
    ).all()
    for period, report in returns:
        counted = db.scalar(
            select(StatutoryReportLine.id)
            .where(
                StatutoryReportLine.tenant_id == tenant_id,
                StatutoryReportLine.report_id == report.id,
            )
            .limit(1)
        )
        found = (
            select(TaxDeterminationSet.id, TaxDetermination.tax_code_id)
            .join(
                TaxDetermination,
                TaxDetermination.determination_set_id == TaxDeterminationSet.id,
            )
            .where(
                TaxDeterminationSet.tenant_id == tenant_id,
                TaxDeterminationSet.jurisdiction_id == definition.jurisdiction_id,
                TaxDeterminationSet.occurred_on >= period.period_start,
                TaxDeterminationSet.occurred_on <= period.period_end,
                TaxDeterminationSet.transaction_side != WITHHELD_FROM_US,
            )
        )
        if counted is None:
            # A return filed before lines were recorded holds what there was
            # when its report was made.
            found = found.where(TaxDeterminationSet.determined_at > report.generated_at)
        late.update(
            set_id
            for set_id, code_id in db.execute(found).all()
            if code_id in held[period.definition_id] and (set_id, code_id) not in filed
        )
    from dotmac_tax.sent import handed_over_on

    day = handed_over_on(db, tenant_id) if has_books() else None
    if day is not None and before >= day:
        # filed by the sending application: what it typed after that comes late
        for set_id, code_id in db.execute(
            select(TaxDeterminationSet.id, TaxDetermination.tax_code_id)
            .join(
                TaxDetermination,
                TaxDetermination.determination_set_id == TaxDeterminationSet.id,
            )
            .where(
                TaxDeterminationSet.tenant_id == tenant_id,
                TaxDeterminationSet.jurisdiction_id == definition.jurisdiction_id,
                TaxDeterminationSet.source_ref.startswith("total:"),
                TaxDeterminationSet.occurred_on < day,
                TaxDeterminationSet.transaction_side != WITHHELD_FROM_US,
            )
        ):
            if (set_id, code_id) not in filed:
                late.add(set_id)
    return frozenset(late)


def generate_statutory_report(
    db: Session,
    *,
    tenant_id: UUID,
    obligation_id: UUID,
    generated_by_id: UUID,
    generated_at: datetime,
) -> StatutoryReport:
    obligation = db.scalar(
        select(TaxFilingObligation).where(
            TaxFilingObligation.tenant_id == tenant_id,
            TaxFilingObligation.id == obligation_id,
        )
    )
    if obligation is None:
        raise TaxNotFound("tax filing obligation not found")
    definition = db.scalar(
        select(StatutoryReportDefinition).where(
            StatutoryReportDefinition.tenant_id == tenant_id,
            StatutoryReportDefinition.id == obligation.definition_id,
        )
    )
    if definition is None:
        raise TaxNotFound("statutory report definition not found")
    previous = db.scalar(
        select(func.max(StatutoryReport.version)).where(
            StatutoryReport.tenant_id == tenant_id,
            StatutoryReport.obligation_id == obligation.id,
        )
    )
    version = int(previous or 0) + 1
    # a new version of a filed period counts again what that period holds
    own = _claimed_by(db, tenant_id, obligation.id)
    determinations = _verified_determination_contracts_for_period(
        db,
        tenant_id=tenant_id,
        jurisdiction_id=definition.jurisdiction_id,
        period_start=obligation.period_start,
        period_end=obligation.period_end,
        also=_late_sets(
            db,
            tenant_id=tenant_id,
            definition=definition,
            before=obligation.period_start,
        )
        | frozenset(set_id for set_id, _code in own),
    )
    filed = _filed_lines(db, tenant_id) - own
    elsewhere = _sent_sets(db, tenant_id)
    counted: set[tuple[UUID, UUID]] = set()
    report_currency = Currency(definition.currency_code, definition.minor_units)
    amounts: dict[str, Decimal] = {}
    less = taking_back(db, tenant_id)
    for box in sorted(definition.boxes, key=lambda item: item.sequence):
        if box.tax_code_id is None:
            adds, takes_off = (box.adds or "").split(), (box.takes_off or "").split()
            if any(name not in amounts for name in (*adds, *takes_off)):
                raise Refused(
                    f"box {box.box_code} stands on a box that is not above it"
                )
            raw = sum((amounts[n] for n in adds), Decimal(0)) - sum(
                (amounts[n] for n in takes_off), Decimal(0)
            )
            amounts[box.box_code] = _round(raw * box.multiplier, definition.minor_units)
            continue
        raw = Decimal(0)
        for determination in determinations:
            # what was withheld from us is a credit, never part of what we owe
            if determination.transaction_side == WITHHELD_FROM_US:
                continue
            if box.side and determination.transaction_side != box.side:
                continue
            sign = -1 if determination.determination_set_id in less else 1
            for component in determination.components:
                if component.tax_code_id != box.tax_code_id:
                    continue
                line = (determination.determination_set_id, component.tax_code_id)
                if line in filed or determination.determination_set_id in elsewhere:
                    continue
                counted.add(line)
                value = getattr(component, box.value_source)
                if not isinstance(value, Money) or value.currency != report_currency:
                    raise TaxConflict(
                        "fault: determination component currency "
                        "differs from statutory report"
                    )
                raw += sign * value.amount
        amounts[box.box_code] = _round(raw * box.multiplier, definition.minor_units)
    if definition.payable_box_code not in amounts:
        raise Refused("the return layout has no box for what is paid")
    row = StatutoryReport(
        tenant_id=tenant_id,
        definition_id=definition.id,
        obligation_id=obligation.id,
        version=version,
        total_payable=amounts[definition.payable_box_code],
        currency_code=definition.currency_code,
        minor_units=definition.minor_units,
        snapshot_ref=f"obligation:{obligation.id}:report-version:{version}",
        generated_by_id=generated_by_id,
        generated_at=generated_at,
    )
    row.values.extend(
        StatutoryReportValue(
            tenant_id=tenant_id,
            box_code=box.box_code,
            label=box.label,
            sequence=box.sequence,
            amount=amounts[box.box_code],
        )
        for box in definition.boxes
    )
    db.add(row)
    db.flush()
    db.add_all(
        StatutoryReportLine(
            tenant_id=tenant_id,
            report_id=row.id,
            determination_set_id=set_id,
            tax_code_id=code_id,
        )
        for set_id, code_id in sorted(counted)
    )
    db.flush()
    return row


def _claim_lines(db: Session, tax_return: TaxReturn) -> None:
    """Each line is filed in exactly one return."""
    lines = db.scalars(
        select(StatutoryReportLine).where(
            StatutoryReportLine.tenant_id == tax_return.tenant_id,
            StatutoryReportLine.report_id == tax_return.report_id,
        )
    ).all()
    # what an earlier version of this period holds stays with that version
    own = _claimed_by(db, tax_return.tenant_id, tax_return.obligation_id)
    filed = _filed_lines(db, tax_return.tenant_id) - own
    if any((line.determination_set_id, line.tax_code_id) in filed for line in lines):
        raise RefusedConflict(
            "a line of this report is in another filed return: make the report again"
        )
    if _sent_sets(db, tax_return.tenant_id) & {x.determination_set_id for x in lines}:
        raise RefusedConflict(
            "a line of this report has been sent to the accounting application: "
            "make the report again"
        )
    db.add_all(
        TaxReturnLine(
            tenant_id=tax_return.tenant_id,
            return_id=tax_return.id,
            determination_set_id=line.determination_set_id,
            tax_code_id=line.tax_code_id,
        )
        for line in lines
        if (line.determination_set_id, line.tax_code_id) not in own
    )


def list_withheld_from_us(
    db: Session,
    *,
    tenant_id: UUID,
    jurisdiction_id: UUID,
    period_start: date,
    period_end: date,
) -> tuple[TaxDeterminationSetV1, ...]:
    """Tax customers kept from us in the period: its own list, in no return."""
    return tuple(
        item
        for item in _verified_determination_contracts_for_period(
            db,
            tenant_id=tenant_id,
            jurisdiction_id=jurisdiction_id,
            period_start=period_start,
            period_end=period_end,
        )
        if item.transaction_side == WITHHELD_FROM_US
    )


def _event(
    db: Session,
    *,
    tax_return: TaxReturn,
    from_status: str | None,
    to_status: str,
    actor_id: UUID,
    occurred_at: datetime,
    authority_reference: str | None = None,
) -> TaxReturnEvent:
    sequence = db.scalar(
        select(func.coalesce(func.max(TaxReturnEvent.sequence), 0)).where(
            TaxReturnEvent.tenant_id == tax_return.tenant_id,
            TaxReturnEvent.return_id == tax_return.id,
        )
    )
    row = TaxReturnEvent(
        tenant_id=tax_return.tenant_id,
        return_id=tax_return.id,
        sequence=int(sequence or 0) + 1,
        from_status=from_status,
        to_status=to_status,
        actor_id=actor_id,
        authority_reference=authority_reference,
        occurred_at=occurred_at,
    )
    db.add(row)
    db.flush()
    return row


def create_tax_return(
    db: Session,
    *,
    tenant_id: UUID,
    report_id: UUID,
    adjustment: Money,
    created_by_id: UUID,
    created_at: datetime,
    original_return_id: UUID | None = None,
    amendment_reason: str | None = None,
) -> TaxReturn:
    report = db.scalar(
        select(StatutoryReport).where(
            StatutoryReport.tenant_id == tenant_id, StatutoryReport.id == report_id
        )
    )
    if report is None:
        raise TaxNotFound("statutory report not found")
    if not _currency_matches(
        adjustment.currency, report.currency_code, report.minor_units
    ):
        raise Refused("return adjustment uses the wrong currency")
    row = TaxReturn(
        tenant_id=tenant_id,
        report_id=report.id,
        obligation_id=report.obligation_id,
        status="draft",
        report_amount=report.total_payable,
        adjustment_amount=adjustment.amount,
        payable_amount=report.total_payable + adjustment.amount,
        currency_code=report.currency_code,
        minor_units=report.minor_units,
        created_by_id=created_by_id,
        created_at=created_at,
        original_return_id=original_return_id,
        amendment_reason=(amendment_reason.strip() if amendment_reason else None),
    )
    db.add(row)
    db.flush()
    _event(
        db,
        tax_return=row,
        from_status=None,
        to_status="draft",
        actor_id=created_by_id,
        occurred_at=created_at,
    )
    return row


def _return(db: Session, tenant_id: UUID, return_id: UUID) -> TaxReturn:
    row = db.scalar(
        select(TaxReturn)
        .where(TaxReturn.tenant_id == tenant_id, TaxReturn.id == return_id)
        .with_for_update()
    )
    if row is None:
        raise TaxNotFound("tax return not found")
    return row


def _may_file(
    db: Session, tenant_id: UUID, row: TaxReturn, *, blockers: bool = False
) -> None:
    """One application files each period; ``blockers``: also what the period
    of this return still lacks."""
    from dotmac_tax.sent import may_file

    period = db.get(TaxFilingObligation, row.obligation_id)
    may_file(db, tenant_id, period, blockers=blockers)


def _sent_sets(db: Session, tenant_id: UUID) -> set[UUID]:
    """Sent to the accounting application: its return holds them, none here."""
    return set(
        db.scalars(
            select(TaxDeterminationSent.determination_set_id).where(
                TaxDeterminationSent.tenant_id == tenant_id
            )
        )
    )


def _came_since(db: Session, tenant_id: UUID, row: TaxReturn) -> bool:
    """VAT of this return's period that the report doesn't count: claimed when
    its bill was paid and not among the report's lines, or sent by another
    application after the report was made. A claim is compared with the lines
    and not by its moment: a payment begun before the report and saved after it
    is older than the report."""
    report = db.get(StatutoryReport, row.report_id)
    period = db.get(TaxFilingObligation, row.obligation_id)
    if report is None or period is None:
        return False
    definition = db.get(StatutoryReportDefinition, period.definition_id)
    if definition is None:
        return False
    found = TaxDeterminationSet
    of_period = (
        found.tenant_id == tenant_id,
        found.jurisdiction_id == definition.jurisdiction_id,
        found.occurred_on >= period.period_start,
        found.occurred_on <= period.period_end,
    )
    if db.scalar(
        select(found.id)
        .where(
            *of_period,
            found.source_ref.startswith("total:"),
            found.determined_at > report.generated_at,
        )
        .limit(1)
    ):
        return True
    # the taxes a box of this return counts on the side that claims are on
    codes = [
        box.tax_code_id
        for box in definition.boxes
        if box.tax_code_id is not None and box.side in (None, "", "input")
    ]
    claimed = db.execute(
        select(found.id, TaxDetermination.tax_code_id)
        .join(
            TaxDetermination,
            (TaxDetermination.tenant_id == found.tenant_id)
            & (TaxDetermination.determination_set_id == found.id),
        )
        .where(
            *of_period,
            found.source_ref.contains(RELEASED),
            TaxDetermination.tax_code_id.in_(codes),
        )
    ).all()
    if not claimed:
        return False
    counted = {
        (line.determination_set_id, line.tax_code_id)
        for line in db.scalars(
            select(StatutoryReportLine).where(
                StatutoryReportLine.tenant_id == tenant_id,
                StatutoryReportLine.report_id == report.id,
            )
        )
    }
    elsewhere = _filed_lines(db, tenant_id)
    return any(
        (set_id, code) not in counted and (set_id, code) not in elsewhere
        for set_id, code in claimed
    )


def prepare_tax_return(
    db: Session,
    *,
    tenant_id: UUID,
    return_id: UUID,
    prepared_by_id: UUID,
    prepared_at: datetime,
) -> TaxReturn:
    row = _return(db, tenant_id, return_id)
    _may_file(db, tenant_id, row)
    if row.status != "draft":
        raise RefusedConflict("only a draft return can be prepared")
    previous = row.status
    row.status = "prepared"
    row.prepared_by_id = prepared_by_id
    row.prepared_at = prepared_at
    _event(
        db,
        tax_return=row,
        from_status=previous,
        to_status=row.status,
        actor_id=prepared_by_id,
        occurred_at=prepared_at,
    )
    db.flush()
    return row


def approve_tax_return(
    db: Session,
    *,
    tenant_id: UUID,
    return_id: UUID,
    approved_by_id: UUID,
    approved_at: datetime,
) -> TaxReturn:
    row = _return(db, tenant_id, return_id)
    _may_file(db, tenant_id, row)
    if row.status != "prepared":
        raise RefusedConflict("only a prepared return can be approved")
    if row.prepared_by_id == approved_by_id and resolve_strict(
        db, RETURN_SECOND_PERSON, scope=SettingScope.tenant(tenant_id)
    ):
        raise Refused("return preparer cannot approve")
    previous = row.status
    row.status = "approved"
    row.approved_by_id = approved_by_id
    row.approved_at = approved_at
    _event(
        db,
        tax_return=row,
        from_status=previous,
        to_status=row.status,
        actor_id=approved_by_id,
        occurred_at=approved_at,
    )
    db.flush()
    return row


def withdraw_tax_approval(
    db: Session,
    *,
    tenant_id: UUID,
    return_id: UUID,
    withdrawn_by_id: UUID,
    withdrawn_at: datetime,
) -> TaxReturn:
    """Until it is filed. The history keeps the approval and who took it back."""
    row = _return(db, tenant_id, return_id)
    if row.status != "approved":
        raise RefusedConflict("only an approved return, not yet filed, is taken back")
    previous = row.status
    row.status = "prepared"
    row.approved_by_id = None
    row.approved_at = None
    _event(
        db,
        tax_return=row,
        from_status=previous,
        to_status=row.status,
        actor_id=withdrawn_by_id,
        occurred_at=withdrawn_at,
    )
    db.flush()
    return row


def return_tax_return_to_draft(
    db: Session,
    *,
    tenant_id: UUID,
    return_id: UUID,
    returned_by_id: UUID,
    returned_at: datetime,
) -> TaxReturn:
    """A prepared return that is wrong: a draft again, to be made anew."""
    row = _return(db, tenant_id, return_id)
    if row.status != "prepared":
        raise RefusedConflict("only a prepared return goes back to draft")
    previous = row.status
    row.status = "draft"
    row.prepared_by_id = None
    row.prepared_at = None
    _event(
        db,
        tax_return=row,
        from_status=previous,
        to_status=row.status,
        actor_id=returned_by_id,
        occurred_at=returned_at,
    )
    db.flush()
    return row


def file_tax_return(
    db: Session,
    *,
    tenant_id: UUID,
    return_id: UUID,
    filed_by_id: UUID,
    filed_at: datetime,
    filing_reference: str,
) -> TaxReturn:
    row = _return(db, tenant_id, return_id)
    _may_file(db, tenant_id, row, blockers=True)
    # before what came since is read: a claim that holds the period is waited
    # for, and then seen
    db.execute(
        select(TaxFilingObligation.id)
        .where(
            TaxFilingObligation.tenant_id == tenant_id,
            TaxFilingObligation.id == row.obligation_id,
        )
        .with_for_update()
    ).all()
    if _came_since(db, tenant_id, row):
        raise RefusedConflict(
            "VAT of this period has arrived since the report was made: make the "
            "report again"
        )
    if row.status != "approved":
        scope = SettingScope.tenant(tenant_id)
        asked = row.status != "prepared" or any(
            resolve_strict(db, spec, scope=scope)
            for spec in (RETURN_NEEDS_APPROVAL, RETURN_SECOND_PERSON)
        )
        if asked:
            raise RefusedConflict("only an approved return can be filed")
    previous = row.status
    row.status = "filed"
    row.filed_by_id = filed_by_id
    row.filed_at = filed_at
    row.filing_reference = _clean(filing_reference, "filing reference")
    obligation = db.scalar(
        select(TaxFilingObligation)
        .where(
            TaxFilingObligation.tenant_id == tenant_id,
            TaxFilingObligation.id == row.obligation_id,
        )
        # the row a sender of VAT waits on (``sent.take``)
        .with_for_update()
    )
    if obligation is None:
        raise TaxNotFound("tax filing obligation not found")
    obligation.status = "filed"
    # also for a new version of a filed return, where the word is the same: a
    # sender that read before this filing must fail on the row (D-959)
    flag_modified(obligation, "status")
    # written before what was sent is read: a sender either saw it or is seen
    db.flush()
    _claim_lines(db, row)
    _event(
        db,
        tax_return=row,
        from_status=previous,
        to_status=row.status,
        actor_id=filed_by_id,
        occurred_at=filed_at,
        authority_reference=row.filing_reference,
    )
    db.flush()
    return row


def _authority_response(
    db: Session,
    *,
    tenant_id: UUID,
    return_id: UUID,
    status: str,
    recorded_by_id: UUID,
    recorded_at: datetime,
    authority_reference: str,
) -> TaxReturn:
    row = _return(db, tenant_id, return_id)
    if row.status != "filed":
        raise RefusedConflict("only a filed return can receive an authority response")
    previous = row.status
    row.status = status
    row.authority_reference = _clean(authority_reference, "authority reference")
    obligation = db.scalar(
        select(TaxFilingObligation).where(
            TaxFilingObligation.tenant_id == tenant_id,
            TaxFilingObligation.id == row.obligation_id,
        )
    )
    if obligation is None:
        raise TaxNotFound("tax filing obligation not found")
    if status == "accepted":
        obligation.status = "accepted"
    _event(
        db,
        tax_return=row,
        from_status=previous,
        to_status=status,
        actor_id=recorded_by_id,
        occurred_at=recorded_at,
        authority_reference=row.authority_reference,
    )
    db.flush()
    return row


def accept_tax_return(
    db: Session,
    *,
    tenant_id: UUID,
    return_id: UUID,
    recorded_by_id: UUID,
    recorded_at: datetime,
    authority_reference: str,
) -> TaxReturn:
    return _authority_response(
        db,
        tenant_id=tenant_id,
        return_id=return_id,
        status="accepted",
        recorded_by_id=recorded_by_id,
        recorded_at=recorded_at,
        authority_reference=authority_reference,
    )


def reject_tax_return(
    db: Session,
    *,
    tenant_id: UUID,
    return_id: UUID,
    recorded_by_id: UUID,
    recorded_at: datetime,
    authority_reference: str,
) -> TaxReturn:
    # A rejected return holds nothing: its lines may be filed again.
    for line in db.scalars(
        select(TaxReturnLine).where(
            TaxReturnLine.tenant_id == tenant_id,
            TaxReturnLine.return_id == _return(db, tenant_id, return_id).id,
        )
    ):
        db.delete(line)
    return _authority_response(
        db,
        tenant_id=tenant_id,
        return_id=return_id,
        status="rejected",
        recorded_by_id=recorded_by_id,
        recorded_at=recorded_at,
        authority_reference=authority_reference,
    )


def amend_tax_return(
    db: Session,
    *,
    tenant_id: UUID,
    original_return_id: UUID,
    adjustment: Money,
    reason: str,
    created_by_id: UUID,
    created_at: datetime,
) -> TaxReturn:
    original = _return(db, tenant_id, original_return_id)
    _may_file(db, tenant_id, original)
    if original.status != "rejected":
        raise RefusedConflict(
            "only a rejected return is made again; after filing, a difference "
            "goes in the next return"
        )
    report = generate_statutory_report(
        db,
        tenant_id=tenant_id,
        obligation_id=original.obligation_id,
        generated_by_id=created_by_id,
        generated_at=created_at,
    )
    previous = original.status
    original.status = "superseded"
    _event(
        db,
        tax_return=original,
        from_status=previous,
        to_status="superseded",
        actor_id=created_by_id,
        occurred_at=created_at,
    )
    return create_tax_return(
        db,
        tenant_id=tenant_id,
        report_id=report.id,
        adjustment=adjustment,
        created_by_id=created_by_id,
        created_at=created_at,
        original_return_id=original.id,
        amendment_reason=_clean(reason, "amendment reason"),
    )


def correct_tax_return(
    db: Session,
    *,
    tenant_id: UUID,
    original_return_id: UUID,
    reason: str,
    created_by_id: UUID,
    created_at: datetime,
) -> TaxReturn:
    """A new version of a filed return, as a draft. The filed one is not
    touched; the new one is prepared and filed like any other."""
    original = _return(db, tenant_id, original_return_id)
    _may_file(db, tenant_id, original)
    if original.status not in ("filed", "accepted"):
        raise RefusedConflict("only a filed return is corrected by a new version")
    why = _clean(reason, "amendment reason")
    later = db.scalar(
        select(TaxReturn.id)
        .where(
            TaxReturn.tenant_id == tenant_id,
            TaxReturn.obligation_id == original.obligation_id,
            TaxReturn.id != original.id,
            TaxReturn.status.in_(("draft", "prepared", "approved"))
            | (
                TaxReturn.status.in_(("filed", "accepted"))
                & (TaxReturn.filed_at > original.filed_at)
            ),
        )
        .limit(1)
    )
    if later is not None:
        raise RefusedConflict("a later version of this return is there already")
    report = generate_statutory_report(
        db,
        tenant_id=tenant_id,
        obligation_id=original.obligation_id,
        generated_by_id=created_by_id,
        generated_at=created_at,
    )
    return create_tax_return(
        db,
        tenant_id=tenant_id,
        report_id=report.id,
        adjustment=Money.of(
            original.adjustment_amount,
            Currency(original.currency_code, original.minor_units),
        ),
        created_by_id=created_by_id,
        created_at=created_at,
        original_return_id=original.id,
        amendment_reason=why,
    )


__all__ = [
    "Refused",
    "RefusedConflict",
    "TaxConflict",
    "TaxNotFound",
    "TaxRuleViolation",
    "accept_tax_return",
    "amend_tax_return",
    "correct_tax_return",
    "withdraw_tax_approval",
    "return_tax_return_to_draft",
    "approve_tax_return",
    "create_filing_obligation",
    "create_statutory_report_definition",
    "add_category_code",
    "codes_for_category",
    "jurisdiction_of_codes",
    "create_tax_authority",
    "create_tax_code",
    "create_tax_jurisdiction",
    "create_tax_return",
    "end_tax_code",
    "determine_tax",
    "determine_tax_set",
    "ensure_tax_authority",
    "ensure_tax_authority_in_transaction",
    "ensure_tax_code",
    "ensure_tax_code_in_transaction",
    "ensure_tax_jurisdiction",
    "ensure_tax_jurisdiction_in_transaction",
    "ensure_tax_rule",
    "ensure_tax_rule_in_transaction",
    "ensure_tax_subject_classification",
    "file_tax_return",
    "generate_statutory_report",
    "get_tax_authority",
    "get_tax_code",
    "get_tax_jurisdiction",
    "get_tax_rule",
    "get_tax_subject_classification",
    "prepare_tax_return",
    "publish_tax_rule",
    "supersede_tax_rule",
    "preview_tax_policy",
    "publish_tax_subject_classification",
    "reject_tax_return",
    "update_tax_authority",
    "update_tax_code",
    "update_tax_jurisdiction",
]


def ensure_tax_rule_v2_in_transaction(
    db: Session, *, tenant_id: UUID, command: TaxRuleInputV2
) -> TaxRuleV2:
    """Flush-only publication and exact replay of complete dependency policy."""
    return cast(
        TaxRuleV2,
        ensure_tax_rule_in_transaction(
            db, tenant_id=tenant_id, command=command, _v2=True
        ),
    )


def supersede_tax_rule_v2(
    db: Session,
    *,
    tenant_id: UUID,
    command: TaxRuleSupersessionInputV2,
    published_at: datetime | None = None,
) -> TaxRuleSupersessionV2:
    return cast(
        TaxRuleSupersessionV2,
        supersede_tax_rule(
            db,
            tenant_id=tenant_id,
            command=command,
            published_at=published_at,
            _v2=True,
        ),
    )


def get_tax_determination_set_v2(
    db: Session, *, tenant_id: UUID, determination_set_id: UUID
) -> TaxDeterminationSetV2:
    """Read one tenant-local sealed V2 result without mutable policy admission.

    The caller owns the session and transaction. The owner verifies immutable
    result content, including its bound source fingerprint, without recalculation.
    V1 or unsealed evidence cannot be promoted to a V2 dependency reference.
    """
    if not isinstance(tenant_id, UUID) or not isinstance(determination_set_id, UUID):
        raise TaxRuleViolation(
            "fault: tax result reads require UUID tenant and set identities"
        )
    with db.no_autoflush:
        row = db.scalar(
            select(TaxDeterminationSet).where(
                TaxDeterminationSet.tenant_id == tenant_id,
                TaxDeterminationSet.id == determination_set_id,
                TaxDeterminationSet.contract_version == 2,
            )
        )
        if row is None:
            raise TaxNotFound("V2 tax determination set not found")
        source_fingerprint = row.source_fingerprint
        if (
            not isinstance(source_fingerprint, str)
            or len(source_fingerprint) != 64
            or any(
                character not in "0123456789abcdef" for character in source_fingerprint
            )
        ):
            raise TaxConflict(
                "fault: persisted determination source fingerprint is invalid"
            )
        return cast(TaxDeterminationSetV2, _determination_set_contract(row, _v2=True))


def determine_tax_set_v2(
    db: Session,
    *,
    tenant_id: UUID,
    fact: TaxFactV2,
    determined_at: datetime,
    only_codes: frozenset[UUID] | None = None,
) -> TaxDeterminationSetV2:
    """Determine one purpose from original commercial facts and sealed references."""
    _require_aware_input(determined_at)
    # Tenant lookup establishes scope, while mutable currency/status admission
    # is deferred until a canonical source identity has failed exact replay.
    jurisdiction = _jurisdiction(db, tenant_id, fact.fact.jurisdiction_id)
    source_ref = _clean(fact.fact.source_ref, "source reference")
    source_version = _clean(fact.fact.source_version, "source version")
    common = _fact_fingerprint(
        fact.fact, source_ref=source_ref, source_version=source_version
    )
    fingerprint = fact_fingerprint_v2(fact, common_fingerprint=common)
    existing = db.scalar(
        select(TaxDeterminationSet).where(
            TaxDeterminationSet.tenant_id == tenant_id,
            TaxDeterminationSet.source_ref == source_ref,
            TaxDeterminationSet.source_version == source_version,
        )
    )
    if existing is not None:
        if existing.source_fingerprint != fingerprint:
            raise TaxConflict(
                "fault: tax source version was reused with different facts"
            )
        return cast(
            TaxDeterminationSetV2, _determination_set_contract(existing, _v2=True)
        )
    legacy = db.scalar(
        select(TaxDetermination.id).where(
            TaxDetermination.tenant_id == tenant_id,
            TaxDetermination.source_ref == source_ref,
            TaxDetermination.source_version == source_version,
            TaxDetermination.determination_set_id.is_(None),
        )
    )
    if legacy is not None:
        raise TaxConflict(
            "fault: tax source version already has legacy determination evidence"
        )
    _validate_tax_fact(db, tenant_id=tenant_id, fact=fact.fact)
    if jurisdiction.status != "active":
        raise RefusedConflict("tax determination cannot use a retired jurisdiction")
    row = _build_tax_policy_result(
        db,
        tenant_id=tenant_id,
        fact=fact.fact,
        determined_at=determined_at,
        jurisdiction=jurisdiction,
        source_ref=source_ref,
        source_version=source_version,
        fingerprint=fingerprint,
        dependency_fact=fact,
        only_codes=only_codes,
    )
    db.add(row)
    db.flush()
    row.result_fingerprint = result_content_fingerprint_v2(row)
    row.result_seal_state = "sealed"
    db.flush()
    return cast(TaxDeterminationSetV2, _determination_set_contract(row, _v2=True))


def preview_tax_policy_v2(
    db: Session, *, tenant_id: UUID, fact: TaxFactV2, determined_at: datetime
) -> TaxPolicyPreviewV2:
    """Advisory persisted-policy preview; no writes or durable financial evidence."""
    _require_aware_input(determined_at)
    with db.no_autoflush:
        jurisdiction, source_ref, source_version, common = _validate_tax_fact(
            db, tenant_id=tenant_id, fact=fact.fact
        )
        if jurisdiction.status != "active":
            raise RefusedConflict("tax preview cannot use a retired jurisdiction")
        row = _build_tax_policy_result(
            db,
            tenant_id=tenant_id,
            fact=fact.fact,
            determined_at=determined_at,
            jurisdiction=jurisdiction,
            source_ref=source_ref,
            source_version=source_version,
            fingerprint=fact_fingerprint_v2(fact, common_fingerprint=common),
            dependency_fact=fact,
        )
        currency = Currency(row.currency_code, row.minor_units)

        def money(value: Decimal) -> Money:
            return _exact_money(value, currency=currency, label="preview amount")

        return TaxPolicyPreviewV2(
            tenant_id,
            row.jurisdiction_id,
            row.occurred_on,
            money(row.source_amount),
            money(row.net_amount),
            money(row.tax_amount),
            money(row.gross_amount),
            tuple(
                TaxPolicyPreviewComponentV2(
                    cast(int, item.component_sequence),
                    item.tax_code_id,
                    item.rule_id,
                    item.rule_version,
                    cast(str, item.treatment_code),
                    cast(str, item.calculation_base_code),
                    cast(bool, item.inclusive),
                    money(item.base_amount),
                    money(item.tax_amount),
                    money(item.recoverable_amount),
                    money(item.non_recoverable_amount),
                    tuple(
                        TaxDeterminationLineV1(
                            line.sequence,
                            money(line.taxable_amount),
                            line.rate,
                            money(line.tax_amount),
                        )
                        for line in item.lines
                    ),
                    policy_from_payload(item.selected_dependency_policy)
                    if item.selected_dependency_policy
                    else None,
                    tuple(
                        dependency_component(snapshot)
                        for snapshot in item.dependency_components
                    ),
                )
                for item in row.components
            ),
        )


__all__ += [
    "get_tax_determination_set_v2",
    "determine_tax_set_v2",
    "preview_tax_policy_v2",
    "ensure_tax_rule_v2_in_transaction",
    "supersede_tax_rule_v2",
]
