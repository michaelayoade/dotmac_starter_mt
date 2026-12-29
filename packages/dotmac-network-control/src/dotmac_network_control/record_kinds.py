"""The definitions of network control's records that no list is made from: what
each is, how it ends and what refuses removal. Nothing is made, changed, taken out or
listed from these; no change history."""

from __future__ import annotations

from dotmac_kernel.audit_columns import audited

from dotmac_network_control.models import Command

# The command calls stay: they are the network suite's published contract.
audited(record=False)(Command)
