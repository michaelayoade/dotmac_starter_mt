"""The definitions of party's records. Its commands write them; this says
what each is. An empty part is not said yet, for its owner."""

from __future__ import annotations

from dotmac_kernel.audit_columns import audited

from dotmac_party.models import PartyMembership, PartyRelationship

# History off: not switched on until it asks the record's own right
# (D-493); today's writers are not changed.
audited(record=False)(PartyMembership)
# History off: not switched on until it asks the record's own right
# (D-493); today's writers are not changed.
audited(record=False)(PartyRelationship)
