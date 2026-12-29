"""Surveys declares no record of its own here. The rating settings are read and
saved by their own calls and page; this only keeps their change history off."""

from __future__ import annotations

from dotmac_kernel.audit_columns import audited

from dotmac_surveys.models import RatingSettingsRow

# History off: not switched on until it asks the record's own right
# (D-493); today's writers are not changed.
audited(record=False)(RatingSettingsRow)
