"""One bucket of an S3-compatible store.

Always verified HTTPS. No presigned addresses are made: every read goes through
an access check in the application. A bucket that allows anonymous reading, or
whose policy cannot be read, is refused. Large files go up in parts.
"""

from __future__ import annotations

import hashlib
import io
import json
import uuid
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import IO, Any, Final

import urllib3
from dotmac_integration.spi import (
    CapabilityDeclaration,
    ConnectorManifest,
    ConnectorMode,
    Diagnostic,
    EgressDeclaration,
    QueryRequest,
    QueryResult,
    QueryStatus,
    RequestHandler,
    SecretBindingDeclaration,
    SpiRange,
)
from dotmac_integration.typed_connection import (
    AddressRefused,
    pinned_pool,
    was_refused,
)
from minio import Minio

CONNECTOR_KEY: Final = "s3_storage"
STORAGE: Final = "storage.object.v1"
#: The published contract this connector claims to implement (ADR-0024 10).
STORAGE_CONTRACT: Final = (
    "cbbe130fe455f477bec7b6bdd409e62e6add8598bf3771c253b4ebe34b7650b0"
)
ACCESS_KEY: Final = "access_key"
SECRET_KEY: Final = "secret_key"
_PART: Final = 16 * 1024 * 1024
_CHECKSUM: Final = "x-amz-meta-sha256"
_ABSENT: Final = frozenset({"NoSuchKey", "NoSuchObject"})

MANIFEST: Final = ConnectorManifest(
    connector_key=CONNECTOR_KEY,
    version="0.1.0a1",
    spi_range=SpiRange.parse(">=1.6,<2.0"),
    capabilities=(
        CapabilityDeclaration(
            capability_id=STORAGE,
            config_schema={
                "type": "object",
                "additionalProperties": False,
                "required": ["address", "bucket"],
                "properties": {
                    "address": {
                        "type": "string",
                        "pattern": r"^[A-Za-z0-9.-]{1,253}(:[0-9]{1,5})?$",
                    },
                    "bucket": {"type": "string", "minLength": 3, "maxLength": 63},
                    "region": {"type": "string", "maxLength": 40},
                },
            },
            modes=frozenset({ConnectorMode.REQUEST}),
            claims_contract_digest=STORAGE_CONTRACT,
        ),
    ),
    secret_bindings=(
        SecretBindingDeclaration(name=ACCESS_KEY, description="Access key."),
        SecretBindingDeclaration(name=SECRET_KEY, description="Secret key."),
    ),
    egress=EgressDeclaration(hosts=(), typed_address=True),
)
#: As connections made before it said so are pinned.
_BEFORE: Final = replace(MANIFEST, egress=EgressDeclaration(hosts=()))


def _code(error: Exception) -> str:
    return str(getattr(error, "code", ""))


def _allows_anyone(policy: str) -> bool:
    for statement in json.loads(policy).get("Statement", ()):
        principal = statement.get("Principal")
        if isinstance(principal, dict):
            principal = principal.get("AWS")
        named = principal if isinstance(principal, list) else [principal]
        if statement.get("Effect") == "Allow" and "*" in named:
            return True
    return False


class _Response:
    """The client's response as a readable that gives its connection back."""

    def __init__(self, response: Any) -> None:
        self._response = response

    def read(self, size: int = -1) -> bytes:
        return bytes(self._response.read(None if size < 0 else size))

    def close(self) -> None:
        self._response.close()
        self._response.release_conn()


class BucketClient:
    """``storage.object.v1`` over one bucket. ``FileNotFoundError``,
    ``FileExistsError`` and ``ConnectionError`` are what goes wrong."""

    def __init__(self, client: Any, bucket: str) -> None:
        self._client = client
        self._bucket = bucket
        self._private = False

    def _require_private(self) -> None:
        if self._private:
            return
        try:
            public = _allows_anyone(self._client.get_bucket_policy(self._bucket))
        except Exception as error:
            if _code(error) != "NoSuchBucketPolicy":
                raise ConnectionError("bucket_policy_unreadable") from None
            public = False
        if public:
            raise ConnectionError("bucket_allows_anyone")
        self._private = True

    def _stat(self, key: str) -> Any | None:
        self._require_private()
        try:
            return self._client.stat_object(self._bucket, key)
        except Exception as error:
            if _code(error) in _ABSENT:
                return None
            raise ConnectionError("storage_unreachable") from None

    def put(
        self,
        key: str,
        content: IO[bytes],
        *,
        content_type: str,
        size_bytes: int,
        checksum_sha256: str,
    ) -> None:
        def same(found: Any) -> bool:
            metadata = dict(found.metadata or {})
            return found.size == size_bytes and (
                metadata.get(_CHECKSUM) == checksum_sha256
            )

        # Keys are new ids, so nothing else writes this one meanwhile.
        found = self._stat(key)
        if found is not None:
            if not same(found):
                raise FileExistsError("key_holds_other_content")
            return
        try:
            self._client.put_object(
                self._bucket,
                key,
                content,
                length=size_bytes,
                content_type=content_type,
                metadata={_CHECKSUM: checksum_sha256},
                part_size=_PART,
            )
        except Exception:
            raise ConnectionError("object_not_written") from None
        written = self._stat(key)
        if written is None or not same(written):
            raise ConnectionError("object_not_readable_back")

    def open(self, key: str) -> _Response:
        self._require_private()
        try:
            return _Response(self._client.get_object(self._bucket, key))
        except Exception as error:
            if _code(error) in _ABSENT:
                raise FileNotFoundError("no_object") from None
            raise ConnectionError("object_unreadable") from None

    def exists(self, key: str) -> bool:
        return self._stat(key) is not None

    def delete(self, key: str) -> None:
        self._require_private()
        try:
            self._client.remove_object(self._bucket, key)
        except Exception as error:
            if _code(error) not in _ABSENT:
                raise ConnectionError("object_not_removed") from None

    def list(self, prefix: str) -> Iterator[tuple[str, int, datetime]]:
        self._require_private()
        try:
            for item in self._client.list_objects(
                self._bucket, prefix=prefix, recursive=True
            ):
                yield item.object_name, item.size, item.last_modified
        except Exception:
            raise ConnectionError("list_unreadable") from None


def _client(config: Mapping[str, object], secrets: Mapping[str, str]) -> BucketClient:
    pool = urllib3.PoolManager(
        timeout=urllib3.Timeout(connect=5, read=60),
        retries=urllib3.Retry(total=2, redirect=0),
        cert_reqs="CERT_REQUIRED",
    )
    raw = Minio(
        str(config["address"]),
        access_key=secrets[ACCESS_KEY],
        secret_key=secrets[SECRET_KEY],
        region=str(config.get("region") or "") or None,
        secure=True,
        http_client=pinned_pool(pool),
    )
    return BucketClient(raw, str(config["bucket"]))


@dataclass(frozen=True, slots=True)
class _Test:
    """Write a small object, read it back, remove it."""

    client_for: Callable[[Mapping[str, object], Mapping[str, str]], BucketClient]

    def query(self, request: QueryRequest) -> QueryResult:
        secrets = {name: str(value) for name, value in request.secrets.items()}
        data = uuid.uuid4().bytes
        key = f"connection-test/{uuid.uuid4().hex}"
        try:
            client = self.client_for(request.config, secrets)
            client.put(
                key,
                io.BytesIO(data),
                content_type="application/octet-stream",
                size_bytes=len(data),
                checksum_sha256=hashlib.sha256(data).hexdigest(),
            )
            try:
                response = client.open(key)
                try:
                    held = response.read()
                finally:
                    response.close()
            finally:
                client.delete(key)
        except Exception as error:
            if was_refused(error):
                raise AddressRefused from None
            return QueryResult(QueryStatus.PROVIDER_UNAVAILABLE)
        if held != data:
            return QueryResult(QueryStatus.MALFORMED_PROVIDER_RESPONSE)
        return QueryResult(QueryStatus.SUCCEEDED, {"read_back": True})


@dataclass(frozen=True, slots=True)
class S3Connector:
    client_for: Callable[[Mapping[str, object], Mapping[str, str]], BucketClient] = (
        field(default=_client, repr=False)
    )
    manifest: ConnectorManifest = MANIFEST
    historical_manifests: tuple[ConnectorManifest, ...] = (_BEFORE,)
    modes: frozenset[ConnectorMode] = frozenset({ConnectorMode.REQUEST})
    live_capabilities: tuple[str, ...] = (STORAGE,)
    live_secrets: tuple[str, ...] = (ACCESS_KEY, SECRET_KEY)
    test_question: tuple[str, Mapping[str, object]] = (STORAGE, {})

    def request_handler_for(self, capability_id: str) -> RequestHandler:
        self.manifest.require_declares(capability_id)
        return _Test(self.client_for)

    def live_client(
        self,
        capability_id: str,
        *,
        config: Mapping[str, object],
        secrets: Mapping[str, str],
    ) -> BucketClient:
        self.manifest.require_declares(capability_id)
        return self.client_for(config, secrets)

    def validate_connection(
        self, *, config: dict[str, object], secrets: dict[str, object]
    ) -> tuple[Diagnostic, ...]:
        if not secrets.get(ACCESS_KEY) or not secrets.get(SECRET_KEY):
            return (Diagnostic(ok=False, code="required_material_unavailable"),)
        return ()


PLUGIN: Final = S3Connector()
