"""Display settings domain: spec registration + validator behavior, plus
(Task 2) the per-request resolution + Jinja filters. The end-to-end page
render is in `test_audit_history.py`.

Write path (update_setting/validate_spec_value) rejects loudly; read path
(resolve_value) silently degrades a bad stored row to the spec default —
same split the resolver already applies to allowed/min/max violations.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import dotmac_settings_admin.specs  # noqa: F401 — registration side effect
import pytest
from dotmac_kernel.display import DisplaySettings
from dotmac_kernel.exceptions import BadRequestError
from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import DomainSetting, SettingDomain
from dotmac_kernel.settings_resolver import (
    get_spec,
    resolve_value,
    validate_spec_value,
)
from dotmac_kernel.templating import templates


class TestDisplaySpecs:
    def test_display_specs_registered_with_expected_defaults(self) -> None:
        assert get_spec(SettingDomain.display, "timezone").default == "UTC"
        assert get_spec(SettingDomain.display, "date_format").default == "%d %b %Y"
        assert (
            get_spec(SettingDomain.display, "datetime_format").default
            == "%d %b %Y %H:%M"
        )

    def test_timezone_write_rejects_unknown_iana_name(self) -> None:
        spec = get_spec(SettingDomain.display, "timezone")
        with pytest.raises(BadRequestError):
            validate_spec_value(spec, "Mars/Olympus_Mons")

    def test_timezone_write_accepts_real_iana_name(self) -> None:
        spec = get_spec(SettingDomain.display, "timezone")
        assert validate_spec_value(spec, "Europe/London") == "Europe/London"

    def test_format_write_rejects_null_byte(self) -> None:
        spec = get_spec(SettingDomain.display, "date_format")
        with pytest.raises(BadRequestError):
            validate_spec_value(spec, "%Y\x00")

    def test_format_write_rejects_directive_free_string(self) -> None:
        spec = get_spec(SettingDomain.display, "date_format")
        with pytest.raises(BadRequestError):
            validate_spec_value(spec, "yyyy-mm-dd")  # no % directive

    def test_format_write_accepts_strftime_pattern(self) -> None:
        spec = get_spec(SettingDomain.display, "datetime_format")
        assert validate_spec_value(spec, "%d %b %Y %H:%M") == "%d %b %Y %H:%M"

    def test_format_write_accepts_default_date_pattern(self) -> None:
        spec = get_spec(SettingDomain.display, "date_format")
        assert validate_spec_value(spec, "%Y-%m-%d") == "%Y-%m-%d"

    def test_format_write_rejects_platform_specific_directive(self) -> None:
        """`%Q` is not a documented Python strftime directive. On glibc,
        `datetime.strftime` silently passes unknown directives through as
        literal text (no exception) — the old `"%" in fmt` + probe-render
        check wrongly accepted this. The tokenizer must reject it explicitly.
        """
        spec = get_spec(SettingDomain.display, "date_format")
        with pytest.raises(BadRequestError):
            validate_spec_value(spec, "%Q")

    def test_format_write_rejects_escape_only_string(self) -> None:
        """`%%` is the literal-`%` escape, not a real directive — a format
        string consisting ONLY of `%%` renders fine (no exception) but
        contains zero actual strftime directives, so it must be rejected.
        """
        spec = get_spec(SettingDomain.display, "date_format")
        with pytest.raises(BadRequestError):
            validate_spec_value(spec, "%%")

    def test_format_write_rejects_trailing_percent(self) -> None:
        """A dangling `%` at the end of the string (no directive character
        following it) is platform-dependent under the old probe-render
        check (glibc renders it as a literal `%` with no exception) — must
        be rejected explicitly instead of relying on the platform libc.
        """
        spec = get_spec(SettingDomain.display, "date_format")
        with pytest.raises(BadRequestError):
            validate_spec_value(spec, "%Y-%m-%d %")

    def test_format_write_accepts_escape_plus_real_directive(self) -> None:
        """`%%` (escape) alongside a real directive is valid — the
        "at least one real directive" rule only excludes strings with
        ZERO real directives, not strings that merely contain an escape."""
        spec = get_spec(SettingDomain.display, "date_format")
        assert validate_spec_value(spec, "100%% %Y") == "100%% %Y"

    def test_read_path_degrades_bad_stored_timezone_to_default(
        self, db, tenant_row
    ) -> None:
        # A legacy or hand-edited row: planted directly, because the WRITE path
        # now refuses a value the spec rejects. That refusal is the point — the
        # writer used to accept it and the read silently degraded it, so an
        # operator saw success and got the default. This test still covers the
        # read half: whatever is already in the table must degrade safely.
        db.add(
            DomainSetting(
                tenant_id=tenant_row.id,
                domain=SettingDomain.display,
                key="timezone",
                value_type=SettingValueType("string"),
                value_text="Not/AZone",
            )
        )
        db.flush()
        assert (
            resolve_value(
                db, SettingDomain.display, "timezone", tenant_id=tenant_row.id
            )
            == "UTC"
        )


def _fake_request_ctx(display: DisplaySettings | None) -> dict:
    state = SimpleNamespace()
    if display is not None:
        state.display = display
    return {"request": SimpleNamespace(state=state)}


class TestLocalFilters:
    def test_local_datetime_converts_to_request_timezone_and_format(self) -> None:
        tmpl = templates.env.from_string("{{ value | local_datetime }}")
        display = DisplaySettings(
            timezone=ZoneInfo("America/New_York"),
            date_format="%Y-%m-%d",
            datetime_format="%d %b %Y %H:%M",
        )
        value = datetime(2026, 7, 18, 12, 0, tzinfo=UTC)
        out = tmpl.render(value=value, **_fake_request_ctx(display))
        assert out == "18 Jul 2026 08:00"  # UTC-4 in July (EDT)

    def test_local_datetime_treats_naive_as_utc(self) -> None:
        # SQLite (unit DB) returns naive datetimes; models store UTC.
        tmpl = templates.env.from_string("{{ value | local_datetime }}")
        display = DisplaySettings(
            timezone=ZoneInfo("Europe/London"),
            date_format="%Y-%m-%d",
            datetime_format="%H:%M",
        )
        out = tmpl.render(
            value=datetime(2026, 7, 18, 12, 0), **_fake_request_ctx(display)
        )
        assert out == "13:00"  # BST = UTC+1

    def test_local_datetime_falls_back_when_state_not_warmed(self) -> None:
        # Error pages / unauthenticated renders never resolved display —
        # the filter must not raise and must use spec defaults (UTC).
        tmpl = templates.env.from_string("{{ value | local_datetime }}")
        out = tmpl.render(
            value=datetime(2026, 7, 18, 12, 0, tzinfo=UTC),
            **_fake_request_ctx(None),
        )
        assert out == "18 Jul 2026 12:00"

    def test_local_datetime_of_none_is_empty(self) -> None:
        tmpl = templates.env.from_string("{{ value | local_datetime }}")
        assert tmpl.render(value=None, **_fake_request_ctx(None)) == ""

    def test_local_date_uses_date_format(self) -> None:
        tmpl = templates.env.from_string("{{ value | local_date }}")
        display = DisplaySettings(
            timezone=ZoneInfo("UTC"),
            date_format="%d/%m/%Y",
            datetime_format="%Y-%m-%d %H:%M",
        )
        out = tmpl.render(
            value=datetime(2026, 7, 18, 23, 30, tzinfo=UTC),
            **_fake_request_ctx(display),
        )
        assert out == "18/07/2026"
