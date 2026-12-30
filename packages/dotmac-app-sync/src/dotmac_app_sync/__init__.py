"""Public surface for provider-neutral inter-application synchronization."""

from dotmac_app_sync.contracts import (
    AuthenticatedPeer,
    DuplicateContract,
    EnvelopeInvalid,
    PeerMismatch,
    SyncAcceptance,
    SyncContract,
    SyncContractError,
    SyncContractRegistry,
    SyncEnvelope,
    SyncReceipt,
    SyncReceiver,
    UnknownContract,
    deliver_authenticated,
    encode_envelope,
    fingerprint_for,
    idempotency_key_for,
)
from dotmac_app_sync.feed import (
    FEED_FORMAT,
    FORMAT_HEADER,
    KEY_HEADER,
    MAX_CURSOR_LENGTH,
    RESOURCE_HEADER,
    SOURCE_HEADER,
    feed_path,
)

__version__ = "0.1.0a1"

__all__ = [
    "FEED_FORMAT",
    "FORMAT_HEADER",
    "KEY_HEADER",
    "MAX_CURSOR_LENGTH",
    "RESOURCE_HEADER",
    "SOURCE_HEADER",
    "feed_path",
    "AuthenticatedPeer",
    "DuplicateContract",
    "EnvelopeInvalid",
    "PeerMismatch",
    "SyncAcceptance",
    "SyncContract",
    "SyncContractError",
    "SyncContractRegistry",
    "SyncEnvelope",
    "SyncReceipt",
    "SyncReceiver",
    "UnknownContract",
    "deliver_authenticated",
    "encode_envelope",
    "fingerprint_for",
    "idempotency_key_for",
]
