"""Precedence, locking, and the source report that makes both auditable.

The invariant this file protects: **a resolved brand is the merge the caller's
chain specifies, a locked field is not overridable by anything below it, and
every resolved field says which layer supplied it.**

A suite that only checked merged values would pass against an implementation
with no locking at all — and locking is the half that stops a reseller
rebranding the operator's legal identity, which is the failure ADR-0006 § 3's
second safety rule exists for.

In-memory SQLite — logic only. RLS, grants and the dual-plane isolation are
proven against real Postgres in
`tests/test_brand_profiles_dual_plane_isolation.py`.
"""

from __future__ import annotations

import uuid
from collections.abc import Generator

import pytest
from dotmac_brand_profiles import (
    BRAND_OVERRIDE_INPUTS,
    DISPLAY_FIELDS,
    IDENTITY_FIELDS,
    LOCKABLE_FIELDS,
    BrandProfile,
    BrandProfileVersion,
    Disposition,
    PlatformBrandProfile,
    ProfileFields,
    ProfileRefusedError,
    ProfileStatus,
    UnknownLockedFieldError,
    UpsertPlatformProfileCommand,
    UpsertTenantProfileCommand,
    activate_platform_profile,
    activate_tenant_profile,
    bind_host,
    get_version,
    module,
    resolvable_by,
    resolve,
    resolve_by_host,
    resolve_for_tenant,
    translate_legacy_brand_values,
    upsert_platform_profile,
    upsert_tenant_profile,
    validate_brand_values,
)
from dotmac_brand_profiles.ports import HostBindingRefusedError
from dotmac_kernel.audit_actions import AuditActionRegistry, install_audit_actions
from dotmac_kernel.models import Base
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker

_TENANT = uuid.UUID("11111111-1111-1111-1111-111111111111")


@pytest.fixture(autouse=True)
def _installed_module_audit_actions() -> None:
    install_audit_actions(AuditActionRegistry.from_manifests([module]))


@pytest.fixture
def db() -> Generator[Session, None, None]:
    engine = create_engine("sqlite://", future=True)

    @event.listens_for(engine, "connect")
    def _attach(dbapi_connection, _record):  # type: ignore[no-untyped-def]
        dbapi_connection.isolation_level = None
        dbapi_connection.execute("ATTACH DATABASE ':memory:' AS mod_brand")

    @event.listens_for(engine, "begin")
    def _emit_begin(connection):  # type: ignore[no-untyped-def]
        connection.exec_driver_sql("BEGIN")

    Base.metadata.create_all(
        engine,
        tables=[
            table
            for table in Base.metadata.tables.values()
            if table.schema == "mod_brand"
            or table.name
            in {
                "idempotency_records",
                "platform_idempotency_records",
                "audit_events",
                "platform_audit_events",
                "platform_admins",
                "tenants",
                "parties",
            }
        ],
    )
    session = sessionmaker(bind=engine, autocommit=False, autoflush=False)()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _cmd() -> str:
    return f"cmd-{uuid.uuid4().hex[:12]}"


def _profile(**overrides: object) -> BrandProfileVersion:
    """A detached row, for the pure-merge tests. `resolve` takes rows and does
    no I/O, so the precedence mechanics can be driven without a database at
    all — which is what makes them cheap enough to test exhaustively."""
    fields: dict[str, object] = {
        "tenant_id": _TENANT,
        "profile_id": uuid.uuid4(),
        "version": 1,
        "saved_by": "test",
        "display_name": "Base",
        "status": ProfileStatus.ACTIVE.value,
    }
    fields.update(overrides)
    return BrandProfileVersion(**fields)  # type: ignore[arg-type]


@pytest.mark.parametrize("plane", ["platform"])
class TestTaglineWrites:
    def write(self, db, plane, fields, *, clear=(), key=None):
        if plane == "tenant":
            return upsert_tenant_profile(
                db,
                UpsertTenantProfileCommand(
                    key or _cmd(),
                    _TENANT,
                    "tenant",
                    "tagline",
                    fields,
                    saved_by="tester",
                    clear_fields=clear,
                ),
            )
        return upsert_platform_profile(
            db,
            UpsertPlatformProfileCommand(
                key or _cmd(),
                "tagline",
                fields,
                clear_fields=clear,
            ),
        )

    def test_set_replace_none_clear_and_replay(self, db, plane):
        from dotmac_kernel.idempotency import IdempotencyConflict

        model = BrandProfile if plane == "tenant" else PlatformBrandProfile
        ident = self.write(
            db, plane, ProfileFields(tagline="x" * 255, legal_name="Legal")
        )
        row = db.get(model, ident)
        assert row.tagline == "x" * 255
        assert row.status == "draft"
        assert row.record_version == 1
        row.status = "active"
        row.locked_fields = ["legal_name"]
        self.write(db, plane, ProfileFields(tagline="  "))
        assert row.tagline == "  "
        assert row.record_version == 2
        assert row.locked_fields == []
        assert row.status == "active"
        self.write(db, plane, ProfileFields())
        assert row.record_version == 3
        self.write(db, plane, ProfileFields(tagline=None))
        assert row.record_version == 4
        assert row.tagline == "  "
        self.write(db, plane, ProfileFields(tagline=""))
        assert row.tagline == ""
        assert row.record_version == 5
        key = _cmd()
        self.write(db, plane, ProfileFields(), clear=("tagline",), key=key)
        assert row.tagline is None
        assert row.record_version == 6
        assert row.legal_name == "Legal"
        version = row.record_version
        self.write(db, plane, ProfileFields(), clear=("tagline",), key=key)
        assert row.record_version == version
        with pytest.raises(IdempotencyConflict):
            self.write(db, plane, ProfileFields(tagline="changed"), key=key)

    @pytest.mark.parametrize("value", ["x" * 256, 12, False, [], {}])
    def test_invalid_tagline_has_no_database_side_effect(self, plane, value):
        class NoDatabase:
            def __getattr__(self, name):
                pytest.fail(f"validation touched database: {name}")

        with pytest.raises(ProfileRefusedError):
            self.write(NoDatabase(), plane, ProfileFields(tagline=value))

    @pytest.mark.parametrize(
        "clear,value",
        [
            (("id",), None),
            (("legal_name",), None),
            (("unknown",), None),
            (("tagline", "tagline"), None),
            (("tagline",), ""),
            (("tagline",), "text"),
            (["tagline"], None),
            (([],), None),
        ],
    )
    def test_invalid_clear_has_no_database_side_effect(self, plane, clear, value):
        class NoDatabase:
            def __getattr__(self, name):
                pytest.fail(f"validation touched database: {name}")

        with pytest.raises(ProfileRefusedError):
            self.write(NoDatabase(), plane, ProfileFields(tagline=value), clear=clear)

    def test_caller_rollback_owns_tagline_write(self, db, plane):
        model = BrandProfile if plane == "tenant" else PlatformBrandProfile
        ident = self.write(db, plane, ProfileFields(tagline="before"))
        db.commit()
        self.write(db, plane, ProfileFields(tagline="after"))
        db.rollback()
        assert db.get(model, ident).tagline == "before"

    def test_legacy_fingerprintless_replay_does_not_execute_clear(self, db, plane):
        from dotmac_kernel.idempotency_models import (
            IdempotencyRecord,
            PlatformIdempotencyRecord,
        )
        from sqlalchemy import select

        model = BrandProfile if plane == "tenant" else PlatformBrandProfile
        key = _cmd()
        ident = self.write(db, plane, ProfileFields(tagline="legacy"), key=key)
        ledger = IdempotencyRecord if plane == "tenant" else PlatformIdempotencyRecord
        record = db.execute(select(ledger).where(ledger.key == key)).scalar_one()
        record.fingerprint = None
        db.flush()
        version = db.get(model, ident).record_version
        assert (
            self.write(db, plane, ProfileFields(), clear=("tagline",), key=key) == ident
        )
        assert db.get(model, ident).tagline == "legacy"
        assert db.get(model, ident).record_version == version
        self.write(db, plane, ProfileFields(), clear=("tagline",))
        assert db.get(model, ident).tagline is None

    def test_new_key_refuses_different_non_tagline_intent(self, db, plane):
        from dotmac_kernel.idempotency import IdempotencyConflict

        key = _cmd()
        self.write(
            db, plane, ProfileFields(legal_name="Original", tagline="copy"), key=key
        )
        with pytest.raises(IdempotencyConflict):
            self.write(db, plane, ProfileFields(legal_name="Different"), key=key)
        with pytest.raises(IdempotencyConflict):
            self.write(db, plane, ProfileFields(), clear=("tagline",), key=key)

    def test_replay_with_different_clear_fields_is_refused(self, db, plane):
        from dotmac_kernel.idempotency import IdempotencyConflict

        model = BrandProfile if plane == "tenant" else PlatformBrandProfile
        ident = self.write(db, plane, ProfileFields(tagline="kept"))
        key = _cmd()
        self.write(db, plane, ProfileFields(), clear=("tagline",), key=key)
        row = db.get(model, ident)
        assert row.tagline is None
        version = row.record_version
        # Same command_id and same fields, but the clear intent was dropped.
        with pytest.raises(IdempotencyConflict):
            self.write(db, plane, ProfileFields(), key=key)
        # Same command_id, clear intent kept, but fields now also set a value
        # (and a clear-plus-set is refused before the ledger is entered).
        with pytest.raises(ProfileRefusedError):
            self.write(
                db, plane, ProfileFields(tagline="x"), clear=("tagline",), key=key
            )
        assert row.tagline is None
        assert row.record_version == version
        # The reverse direction: first write without clear, replay adds a clear.
        key2 = _cmd()
        self.write(db, plane, ProfileFields(legal_name="Again"), key=key2)
        with pytest.raises(IdempotencyConflict):
            self.write(
                db,
                plane,
                ProfileFields(legal_name="Again"),
                clear=("tagline",),
                key=key2,
            )
        assert row.tagline is None


def test_platform_tagline_clear_audits_once_and_rollback_restores(db):
    from dotmac_kernel.models_platform import PlatformAuditEvent
    from sqlalchemy import select

    def events():
        return db.execute(select(PlatformAuditEvent)).scalars().all()

    ident = upsert_platform_profile(
        db,
        UpsertPlatformProfileCommand(
            _cmd(), "audit-copy", ProfileFields(tagline="original")
        ),
    )
    db.commit()
    row = db.get(PlatformBrandProfile, ident)
    before = len(events())
    key = _cmd()
    clear = UpsertPlatformProfileCommand(
        key, "audit-copy", ProfileFields(), clear_fields=("tagline",)
    )
    upsert_platform_profile(db, clear)
    assert row.record_version == 2
    assert len(events()) == before + 1
    written = next(event for event in events() if event.details["record_version"] == 2)
    assert written.details["created"] is False
    upsert_platform_profile(db, clear)
    assert row.record_version == 2
    assert len(events()) == before + 1
    db.rollback()
    assert row.tagline == "original"
    assert row.record_version == 1
    assert len(events()) == before


@pytest.mark.parametrize(
    "value,expected,source",
    [
        (None, "fallback", "platform"),
        ("", "fallback", "platform"),
        ("  ", "  ", "tenant"),
        ("copy", "copy", "tenant"),
    ],
)
def test_tagline_resolution_and_lock_metadata(value, expected, source):
    resolved = resolve(
        [
            ("tenant", _profile(tagline=value, locked_fields=["tagline"])),
            ("platform", _profile(tagline="fallback")),
        ]
    )
    assert resolved.get("tagline") == expected
    assert resolved.source_of("tagline") == source
    assert "tagline" in resolved.locked
    assert "tagline" not in resolvable_by(resolved, scope_type="tenant")
    assert "tagline" in DISPLAY_FIELDS & LOCKABLE_FIELDS
    assert "tagline" not in IDENTITY_FIELDS | set(BRAND_OVERRIDE_INPUTS)


def test_tagline_is_not_a_legacy_colour_override_input():
    translated = translate_legacy_brand_values({"tagline": "Customer copy"})
    assert translated.accepted == {}
    assert len(translated.unsupported) == 1
    assert translated.unsupported[0].disposition is Disposition.NOT_AN_ALLOWLISTED_INPUT


# ── The merge mechanics ─────────────────────────────────────────────────────


class TestPrecedenceIsFirstNonNullWins:
    def test_a_higher_layer_supplies_the_value(self) -> None:
        resolved = resolve(
            [
                ("reseller", _profile(display_name="Acme Broadband")),
                ("tenant", _profile(display_name="Base")),
            ]
        )
        assert resolved.get("display_name") == "Acme Broadband"
        assert resolved.source_of("display_name") == "reseller"

    def test_a_lower_layer_fills_a_gap(self) -> None:
        """The point of a chain: a partial override is partial, not total."""
        resolved = resolve(
            [
                ("reseller", _profile(display_name="Acme Broadband")),
                ("tenant", _profile(display_name="Base", support_phone="123")),
            ]
        )
        assert resolved.get("support_phone") == "123"
        assert resolved.source_of("support_phone") == "tenant"

    def test_a_null_does_not_override(self) -> None:
        """`None` means "not set at this layer", never "clear it". A merge that
        treated null as a value would make every partially-filled higher layer
        blank the one below."""
        resolved = resolve(
            [
                ("reseller", _profile(display_name="Acme", support_phone=None)),
                ("tenant", _profile(display_name="Base", support_phone="123")),
            ]
        )
        assert resolved.get("support_phone") == "123"

    def test_row_mechanics_never_leak_into_the_merge(self) -> None:
        """Merging `id`, `status` or `record_version` would produce a resolved
        brand carrying one layer's primary key."""
        resolved = resolve([("tenant", _profile())])
        assert set(resolved.values) <= LOCKABLE_FIELDS
        for mechanic in ("id", "status", "record_version", "tenant_id"):
            assert mechanic not in resolved.values

    def test_an_empty_chain_resolves_to_nothing_rather_than_failing(self) -> None:
        """A tenant with no profile has no brand, which is a legitimate state —
        the caller falls back to the deployment default."""
        resolved = resolve([])
        assert resolved.values == {}
        assert resolved.locked == frozenset()


class TestALockBeatsPrecedence:
    def test_a_locked_field_is_reported_as_locked(self) -> None:
        resolved = resolve(
            [("tenant", _profile(support_phone="1", locked_fields=["support_phone"]))]
        )
        assert "support_phone" in resolved.locked

    def test_a_lock_from_a_broader_level_covers_the_whole_chain(self) -> None:
        """Chains run narrowest first. The tenant's locked value beats the
        reseller's, who is narrower."""
        resolved = resolve(
            [
                ("reseller", _profile(support_phone="reseller")),
                (
                    "tenant",
                    _profile(support_phone="tenant", locked_fields=["support_phone"]),
                ),
            ]
        )
        assert resolved.get("support_phone") == "tenant"
        assert resolved.source_of("support_phone") == "tenant"
        assert "support_phone" in resolved.locked

    def test_a_narrower_levels_lock_does_not_bind_a_broader_one(self) -> None:
        """The old rule let a reseller's lock pin the reseller's own value over
        the tenant's. A lock binds only the levels narrower than it."""
        resolved = resolve(
            [
                (
                    "reseller",
                    _profile(support_phone="reseller", locked_fields=["support_phone"]),
                ),
                ("tenant", _profile(support_phone="tenant")),
            ]
        )
        assert resolved.get("support_phone") == "reseller"  # nothing broader locked it

    def test_the_broadest_lock_wins_when_several_levels_lock(self) -> None:
        resolved = resolve(
            [
                ("org", _profile(support_phone="org", locked_fields=["support_phone"])),
                (
                    "reseller",
                    _profile(support_phone="reseller", locked_fields=["support_phone"]),
                ),
                (
                    "tenant",
                    _profile(support_phone="tenant", locked_fields=["support_phone"]),
                ),
            ]
        )
        assert resolved.get("support_phone") == "tenant"

    def test_a_locking_level_without_a_value_leaves_the_field_to_broader_ones(
        self,
    ) -> None:
        resolved = resolve(
            [
                ("reseller", _profile(support_phone="reseller")),
                ("tenant", _profile(locked_fields=["support_phone"])),
                ("product", _profile(support_phone="product")),
            ]
        )
        assert resolved.get("support_phone") == "product"

    def test_a_locked_legal_name_wins_at_every_level_and_is_never_merged(self) -> None:
        """Legal fields are read by level, whole; a chain never mixes them."""
        resolved = resolve(
            [
                ("reseller", _profile(legal_name="Reseller Ltd")),
                (
                    "tenant",
                    _profile(legal_name="Tenant Ltd", locked_fields=["legal_name"]),
                ),
            ]
        )
        assert "legal_name" not in resolved.values
        assert "legal_name" in resolved.locked
        with pytest.raises(ValueError):
            resolve(
                [("a", _profile(legal_name="A")), ("b", _profile(legal_name="B"))],
                include_legal=True,
            )

    def test_identity_fields_and_display_fields_partition_the_lockable_set(
        self,
    ) -> None:
        """ADR-0006 § 3's third rule made expressible: "let them change the
        look, not who they are" has to be one call, not a convention."""
        assert DISPLAY_FIELDS | IDENTITY_FIELDS == LOCKABLE_FIELDS
        assert not (DISPLAY_FIELDS & IDENTITY_FIELDS)
        assert "legal_name" in IDENTITY_FIELDS
        assert "display_name" in DISPLAY_FIELDS

    def test_locking_the_identity_set_leaves_display_free(self) -> None:
        resolved = resolve(
            [("platform", _profile(locked_fields=sorted(IDENTITY_FIELDS)))],
            include_legal=True,
        )
        free = resolvable_by(resolved, scope_type="reseller")
        assert DISPLAY_FIELDS <= free
        assert not (IDENTITY_FIELDS & free)

    def test_a_lock_naming_an_unknown_field_is_refused(self, db) -> None:
        """A lock nothing honours is worse than no lock: the operator who set it
        believes the field is pinned, and it is not."""
        with pytest.raises(UnknownLockedFieldError, match="cannot lock"):
            upsert_tenant_profile(
                db,
                UpsertTenantProfileCommand(
                    command_id=_cmd(),
                    tenant_id=_TENANT,
                    scope_type="tenant",
                    profile_code="default",
                    fields=ProfileFields(display_name="Base"),
                    saved_by="tester",
                    lock=["record_version"],
                ),
            )

    def test_a_lock_on_a_row_mechanic_is_ignored_by_the_merge(self) -> None:
        """Belt and braces: even a lock written directly to the column cannot
        pin something that does not participate in precedence."""
        resolved = resolve([("tenant", _profile(locked_fields=["id", "status"]))])
        assert resolved.locked == frozenset()


# ── The colour boundary ─────────────────────────────────────────────────────


class TestTheColourBoundary:
    """Michael 2026-08-19: the module owns constrained runtime values; the
    ASSEMBLY maps them into `BrandOverride`; `dotmac-ui` owns vocabulary,
    projection and contrast."""

    def test_the_allowlist_is_exactly_dotmac_uis_accepted_inputs(self) -> None:
        """The anti-drift device — see the architecture guard for the assertion
        against `BrandOverride`'s own fields. Here we just pin the shape a caller
        maps through."""
        assert BRAND_OVERRIDE_INPUTS == {
            "primary_hex": "primary",
            "accent_hex": "accent",
        }

    def test_the_module_exposes_no_brand_override_constructor(self) -> None:
        """Returning a ready-made override would take the assembly's job back."""
        import dotmac_brand_profiles

        assert not hasattr(dotmac_brand_profiles, "brand_override")

    def test_a_malformed_colour_is_refused_on_write(self, db) -> None:
        """Validation is dotmac-ui's, called on write so a bad value fails where
        it was entered rather than when a page renders. This module owns no
        colour parser; a second one would eventually accept something the first
        refuses."""
        # dotmac_ui owns the type
        with pytest.raises(ValueError):
            upsert_tenant_profile(
                db,
                UpsertTenantProfileCommand(
                    command_id=_cmd(),
                    tenant_id=_TENANT,
                    scope_type="tenant",
                    profile_code="bad",
                    fields=ProfileFields(
                        display_name="Bad", primary_hex="not-a-colour"
                    ),
                    saved_by="tester",
                ),
            )

    def test_an_uncoloured_profile_is_legitimate(self) -> None:
        """A deployment with no brand colour falls back to dotmac-ui's own
        tokens rather than to whatever this module happened to pick."""
        validate_brand_values({})

    def test_an_accent_without_a_primary_is_refused(self) -> None:
        """`render_brand_css` generates the accent ramp only alongside a brand
        ramp, so this would be a value that silently never reaches a page."""
        with pytest.raises(ValueError, match="never reach a page"):
            validate_brand_values({"accent_hex": "#06b6d4"})

    def test_the_models_carry_no_css_column(self) -> None:
        """ADR-0006 D8 made structural: a `custom_css` column cannot be added
        because there is nothing here that could render it."""
        for model in (BrandProfileVersion, PlatformBrandProfile):
            names = set(model.__table__.columns.keys())
            for forbidden in ("custom_css", "css", "stylesheet", "theme_css"):
                assert forbidden not in names, model.__tablename__


class TestLegacyTranslationReportsWhatItCannotCarry:
    """`dotmac_ui.BrandWarning`'s rule applied to migration: unsupported input is
    reported to the caller, never quietly dropped."""

    def test_subs_two_colour_columns_translate(self) -> None:
        result = translate_legacy_brand_values(
            {"primary_color": "#206a07", "secondary_color": "#06b6d4"}
        )
        assert result.accepted == {
            "primary_hex": "#206a07",
            "accent_hex": "#06b6d4",
        }
        assert result.is_lossless

    def test_already_migrated_spellings_pass_through(self) -> None:
        """So a cutover can hand this a partially-migrated record without
        special-casing it."""
        result = translate_legacy_brand_values({"primary_hex": "#206a07"})
        assert result.accepted == {"primary_hex": "#206a07"}

    def test_the_semantic_quintet_is_reported_as_owned_by_a_published_token(
        self,
    ) -> None:
        """RULED 2026-08-19. The objection is ownership, not safety: Sub already
        constrains these to known tones, 6-digit hex and WCAG AA in both themes.
        `dotmac_ui.SEMANTIC_INTENTS` publishes the same five names as tokens with
        built-in ramps, so a per-profile override would be a second authority."""
        result = translate_legacy_brand_values(
            {
                "primary_color": "#206a07",
                "positive": "#15803d",
                "info": "#1d4ed8",
                "warning": "#a16207",
                "negative": "#b91c1c",
                "neutral": "#475569",
            }
        )
        assert result.accepted == {"primary_hex": "#206a07"}
        assert not result.is_lossless
        assert len(result.unsupported) == 5
        assert all(
            item.disposition is Disposition.OWNED_BY_PUBLISHED_TOKEN
            for item in result.unsupported
        )

    def test_subs_flat_semantic_spellings_are_recognised_too(self) -> None:
        """Sub uses `semantic_<tone>_color` in its static map and the bare tone
        in `metadata_`. A translation that knew only one spelling would silently
        pass the other through to `NOT_AN_ALLOWLISTED_INPUT` and lose the
        actionable reason."""
        result = translate_legacy_brand_values(
            {
                "semantic_positive_color": "#15803d",
                "brand_semantic_info_color": "#1d4ed8",
            }
        )
        assert len(result.unsupported) == 2
        assert all(
            item.disposition is Disposition.OWNED_BY_PUBLISHED_TOKEN
            for item in result.unsupported
        )

    def test_the_reported_value_is_carried_not_just_the_key(self) -> None:
        """A cutover reviewer deciding whether a tone mattered needs to see what
        it was."""
        result = translate_legacy_brand_values({"positive": "#15803d"})
        assert result.unsupported[0].value == "#15803d"
        assert result.unsupported[0].source_key == "positive"
        assert "SEMANTIC_INTENTS" in result.unsupported[0].detail or (
            "semantic" in result.unsupported[0].detail
        )

    def test_an_unknown_key_is_a_different_disposition(self) -> None:
        """`OWNED_BY_PUBLISHED_TOKEN` has a path forward — change the published
        token. `NOT_AN_ALLOWLISTED_INPUT` does not. Collapsing them would leave
        an operator unable to tell which."""
        result = translate_legacy_brand_values({"glow_colour": "#ff00ff"})
        assert result.unsupported[0].disposition is (
            Disposition.NOT_AN_ALLOWLISTED_INPUT
        )

    def test_unset_values_are_skipped_not_reported(self) -> None:
        """An unset column is not an unsupported value, and reporting it would
        bury the five that matter under every blank optional field."""
        result = translate_legacy_brand_values(
            {"primary_color": "#206a07", "secondary_color": None, "positive": None}
        )
        assert result.is_lossless
        assert result.accepted == {"primary_hex": "#206a07"}


# ── The tenant plane, end to end ────────────────────────────────────────────


def _save(db, code="default", fields=None, *, expected=None, key=None, **extra):
    return upsert_tenant_profile(
        db,
        UpsertTenantProfileCommand(
            command_id=key or _cmd(),
            tenant_id=_TENANT,
            scope_type="tenant",
            profile_code=code,
            fields=fields or ProfileFields(display_name="Base"),
            saved_by="tester",
            expected_version=expected,
            **extra,
        ),
    )


class TestTenantProfiles:
    def test_an_upsert_lands_as_draft(self, db) -> None:
        """A profile becomes resolvable only by explicit activation. Creating
        straight to active would put a half-entered brand in front of customers
        the moment someone opened the form."""
        profile_id = _save(db)
        row = db.get(BrandProfile, profile_id)
        assert row is not None
        assert row.status == ProfileStatus.DRAFT.value

    def test_a_draft_does_not_resolve(self, db) -> None:
        _save(db)
        resolved = resolve_for_tenant(db, tenant_id=_TENANT, chain=[("tenant", None)])
        assert resolved.values == {}

    def test_an_activated_profile_resolves(self, db) -> None:
        profile_id = _save(
            db, fields=ProfileFields(display_name="Base", support_phone="1")
        )
        activate_tenant_profile(
            db,
            command_id=_cmd(),
            tenant_id=_TENANT,
            profile_id=profile_id,
            saved_by="tester",
            expected_version=1,
        )
        resolved = resolve_for_tenant(db, tenant_id=_TENANT, chain=[("tenant", None)])
        assert resolved.get("display_name") == "Base"
        assert resolved.source_of("support_phone") == "tenant"

    def test_an_upsert_leaves_unset_fields_alone(self, db) -> None:
        """`None` means "leave alone", never "clear": the behaviour an admin
        form that posts one section needs."""
        profile_id = _save(
            db, fields=ProfileFields(display_name="Base", legal_name="Base Ltd")
        )
        _save(db, fields=ProfileFields(display_name="Renamed"), expected=1)
        head = db.get(BrandProfile, profile_id)
        assert head is not None and head.record_version == 2
        current = get_version(db, tenant_id=_TENANT, profile_id=profile_id, version=2)
        assert current is not None
        assert current.display_name == "Renamed"
        assert current.legal_name == "Base Ltd"

    def test_replaying_a_command_id_does_not_write_twice(self, db) -> None:
        first = _save(db, key="cmd-fixed")
        second = _save(db, key="cmd-fixed")
        assert first == second
        row = db.get(BrandProfile, first)
        assert row is not None
        assert row.record_version == 1

    def test_a_profile_with_no_display_name_cannot_activate(self, db) -> None:
        profile_id = _save(db)
        current = get_version(db, tenant_id=_TENANT, profile_id=profile_id, version=1)
        assert current is not None
        current.display_name = ""
        db.flush()
        with pytest.raises(ProfileRefusedError, match="nothing to show"):
            activate_tenant_profile(
                db,
                command_id=_cmd(),
                tenant_id=_TENANT,
                profile_id=profile_id,
                saved_by="tester",
                expected_version=1,
            )


# ── The platform plane and host bindings ────────────────────────────────────


class TestPlatformProfilesAndHosts:
    def _active_platform(self, db, code: str = "ndic-academy"):  # type: ignore[no-untyped-def]
        profile_id = upsert_platform_profile(
            db,
            UpsertPlatformProfileCommand(
                command_id=_cmd(),
                profile_code=code,
                fields=ProfileFields(
                    display_name="NDIC Academy", primary_hex="#123456"
                ),
            ),
        )
        activate_platform_profile(db, command_id=_cmd(), profile_id=profile_id)
        return profile_id

    def test_a_host_resolves_to_a_brand_before_any_tenant_exists(self, db) -> None:
        """The property that makes a brand profile something other than a tenant
        setting: the answer is available before a tenant is resolved."""
        profile_id = self._active_platform(db)
        bind_host(
            db,
            command_id=_cmd(),
            host="learn.ndic.example",
            profile_id=profile_id,
            is_canonical=True,
        )
        resolved = resolve_by_host(db, "learn.ndic.example")
        assert resolved is not None
        assert resolved.get("display_name") == "NDIC Academy"
        assert resolved.source_of("display_name") == "platform"

    def test_one_artifact_presents_two_brands_at_two_hosts(self, db) -> None:
        """The requirement in one test: the same released artifact appearing as
        Dotmac Academy and as NDIC Academy through approved profiles."""
        ndic = self._active_platform(db, "ndic-academy")
        dotmac = upsert_platform_profile(
            db,
            UpsertPlatformProfileCommand(
                command_id=_cmd(),
                profile_code="dotmac-academy",
                fields=ProfileFields(display_name="Dotmac Academy"),
            ),
        )
        activate_platform_profile(db, command_id=_cmd(), profile_id=dotmac)
        bind_host(db, command_id=_cmd(), host="learn.ndic.example", profile_id=ndic)
        bind_host(
            db, command_id=_cmd(), host="academy.dotmac.example", profile_id=dotmac
        )

        first = resolve_by_host(db, "learn.ndic.example")
        second = resolve_by_host(db, "academy.dotmac.example")
        assert first is not None and second is not None
        assert first.get("display_name") == "NDIC Academy"
        assert second.get("display_name") == "Dotmac Academy"

    def test_an_unbound_host_resolves_to_nothing(self, db) -> None:
        """Fail-open would mean serving whichever brand happened to be first."""
        assert resolve_by_host(db, "unknown.example") is None

    def test_a_draft_profile_does_not_resolve_by_host(self, db) -> None:
        profile_id = upsert_platform_profile(
            db,
            UpsertPlatformProfileCommand(
                command_id=_cmd(),
                profile_code="pending",
                fields=ProfileFields(display_name="Pending"),
            ),
        )
        bind_host(db, command_id=_cmd(), host="pending.example", profile_id=profile_id)
        assert resolve_by_host(db, "pending.example") is None

    def test_an_unnormalised_host_is_refused(self, db) -> None:
        """This module binds hosts and does not normalise them: two normalisers
        eventually disagree, at which point one binds a host the other cannot
        find."""
        profile_id = self._active_platform(db)
        with pytest.raises(HostBindingRefusedError, match="not normalised"):
            bind_host(
                db,
                command_id=_cmd(),
                host="Learn.NDIC.Example",
                profile_id=profile_id,
            )

    def test_rebinding_a_host_moves_it_rather_than_duplicating(self, db) -> None:
        """A host has one brand. Two rows would make resolution order-dependent,
        and the order would be whatever the query planner chose that day."""
        from dotmac_brand_profiles import PlatformBrandHostBinding

        first = self._active_platform(db, "ndic-academy")
        second = self._active_platform(db, "other-academy")
        bind_host(db, command_id=_cmd(), host="shared.example", profile_id=first)
        bind_host(db, command_id=_cmd(), host="shared.example", profile_id=second)
        rows = (
            db.query(PlatformBrandHostBinding)
            .filter(PlatformBrandHostBinding.host == "shared.example")
            .all()
        )
        assert len(rows) == 1
        assert rows[0].profile_id == second


# ── Transaction authority ───────────────────────────────────────────────────


class TestTheModuleOwnsNoTransaction:
    def test_nothing_is_committed_so_a_rollback_discards_it(self, db) -> None:
        profile_id = _save(db)
        db.rollback()
        assert db.get(BrandProfile, profile_id) is None
