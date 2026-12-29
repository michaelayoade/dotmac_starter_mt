"""Users, roles, grants and leaver revoke over the kernel identity tables.

Writes only through the kernel's identity-storage, outbox and audit owners,
inside the caller's transaction. Its routes, permissions, audit actions and
outbox event type are declared by the `staff_workspace` manifest.
"""
