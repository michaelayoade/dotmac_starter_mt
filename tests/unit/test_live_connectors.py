"""Sign-in and file storage connectors, against made-up stand-ins."""

from __future__ import annotations

import hashlib
import io
from types import SimpleNamespace

import httpx
import pytest
from dotmac_connector_oidc.plugin import SignInClient, SignInUnavailable
from dotmac_connector_s3.plugin import BucketClient
from dotmac_files.connected import ConnectedStorageProvider
from dotmac_files.providers import ObjectMissing, StorageUnavailable


class _Error(Exception):
    def __init__(self, code: str) -> None:
        self.code = code


class _Store:
    def __init__(self, policy: str | None = None) -> None:
        self.objects: dict[str, tuple[bytes, dict[str, str]]] = {}
        self.policy = policy

    def get_bucket_policy(self, bucket: str) -> str:
        if self.policy is None:
            raise _Error("NoSuchBucketPolicy")
        return self.policy

    def stat_object(self, bucket: str, key: str) -> SimpleNamespace:
        if key not in self.objects:
            raise _Error("NoSuchKey")
        data, metadata = self.objects[key]
        return SimpleNamespace(size=len(data), metadata=metadata)

    def put_object(self, bucket, key, content, *, length, metadata, **_more) -> None:
        self.objects[key] = (content.read(), metadata)

    def remove_object(self, bucket: str, key: str) -> None:
        self.objects.pop(key, None)


def _put(client: BucketClient, data: bytes) -> None:
    client.put(
        "tenants/x/files/y",
        io.BytesIO(data),
        content_type="text/plain",
        size_bytes=len(data),
        checksum_sha256=hashlib.sha256(data).hexdigest(),
    )


def test_an_anonymous_bucket_is_refused() -> None:
    policy = '{"Statement": [{"Effect": "Allow", "Principal": "*"}]}'

    with pytest.raises(ConnectionError):
        _put(BucketClient(_Store(policy), "bucket"), b"a")


def test_a_key_never_takes_other_content() -> None:
    client = BucketClient(_Store(), "bucket")
    _put(client, b"a")
    _put(client, b"a")

    with pytest.raises(FileExistsError):
        _put(client, b"b")


def test_platform_files_are_not_held_in_an_organisations_bucket() -> None:
    provider = ConnectedStorageProvider(lambda tenant_id: None)

    with pytest.raises(StorageUnavailable):
        provider.exists("platform/files/x")


def test_a_missing_object_is_said_in_files_own_words() -> None:
    class _Gone:
        def open(self, key: str) -> None:
            raise FileNotFoundError(key)

    provider = ConnectedStorageProvider(lambda tenant_id: _Gone())

    with pytest.raises(ObjectMissing):
        provider.open("tenants/00000000-0000-0000-0000-000000000001/files/x")


def test_sign_in_never_follows_a_redirect() -> None:
    def respond(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "https://other.example"})

    client = SignInClient(
        "https://id.example.com", "app", "made-up", httpx.MockTransport(respond)
    )

    with pytest.raises(SignInUnavailable):
        client.get_json("https://id.example.com/x")
