"""The outside sign-in provider chosen on the integrator's connections page, as
the sign-in pages take one:

    install_sign_in_providers({"staff": ConnectedProviders()})

``dotmac_integration`` gives the connection and carries the requests;
``dotmac_auth_oidc`` checks the answer (signature, issuer, audience, one-time
value). An app without either has no outside sign-in.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_kernel import staff_sign_in
from dotmac_kernel.models import ExternalSignInState
from dotmac_kernel.record_secrets import open_secret_of, put_secret
from dotmac_kernel.security import hash_token
from sqlalchemy import delete
from sqlalchemy.orm import Session

#: Built once per connection settings: it keeps the provider's documents.
_clients: dict[tuple[object, ...], Any] = {}
_MOST_CLIENTS: Final = 64


@dataclass(frozen=True, slots=True)
class _States:
    """Where one sign-in waits for its answer, in the request's own transaction.
    ``take`` deletes and returns in one statement, so it works once."""

    db: Session
    tenant_id: UUID

    def put(self, state: Any, *, ttl_seconds: int) -> None:
        now = datetime.now(UTC)
        self.db.execute(
            delete(ExternalSignInState)
            .where(
                ExternalSignInState.tenant_id == self.tenant_id,
                ExternalSignInState.expires_at <= now,
            )
            .execution_options(synchronize_session=False)
        )
        row = ExternalSignInState(
            id=uuid4(),  # the sealed verifier is bound to the row
            tenant_id=self.tenant_id,
            state_id=state.state_id,
            nonce=state.nonce,
            redirect_uri=state.redirect_uri,
            return_to=state.return_to,
            issued_at=state.issued_at,
            expires_at=now + timedelta(seconds=ttl_seconds),
        )
        put_secret(row, "code_verifier_secret_sealed", state.code_verifier)
        self.db.add(row)
        self.db.flush()

    def take(self, state_id: str) -> Any:
        from dotmac_auth_oidc import LoginState

        row = self.db.scalars(
            delete(ExternalSignInState)
            .where(
                ExternalSignInState.tenant_id == self.tenant_id,
                ExternalSignInState.state_id == state_id,
                ExternalSignInState.expires_at > datetime.now(UTC),
            )
            .returning(ExternalSignInState)
            .execution_options(synchronize_session=False)
        ).first()
        if row is None:
            return None
        return LoginState(
            state_id=state_id,
            nonce=row.nonce,
            code_verifier=open_secret_of(row, "code_verifier_secret_sealed") or "",
            redirect_uri=row.redirect_uri,
            issued_at=row.issued_at,
            return_to=row.return_to,
        )


@dataclass(frozen=True, slots=True)
class _Bound:
    client: Any
    states: _States

    def start_login(self, **asked: str) -> Any:
        return self.client.start_login(state_store=self.states, **asked)

    def complete_login(self, **answer: str) -> Any:
        return self.client.complete_login(state_store=self.states, **answer)


@dataclass(frozen=True, slots=True)
class ConnectedProviders:
    """The integrator's sign-in connections, those switched on for staff."""

    def connections(self, db: Session, tenant_id: UUID) -> list[tuple[str, str, str]]:
        try:
            from dotmac_integration.live import sign_in_connections
        except ImportError:
            return []
        return sign_in_connections(db, tenant_id)

    def codes(self, db: Session, tenant_id: UUID) -> Mapping[str, str]:
        try:
            # without it no answer could be checked: no link is offered
            from dotmac_auth_oidc import OIDCClient  # noqa: F401
        except ImportError:
            return {}
        on = staff_sign_in.on_codes(db, tenant_id)
        if not on:
            return {}
        return {
            code: name
            for code, name, _ in self.connections(db, tenant_id)
            if code in on
        }

    def client(self, db: Session, tenant_id: UUID, code: str, redirect_uri: str) -> Any:
        try:
            from dotmac_auth_oidc import (
                PER_REQUEST_STATE_STORE,
                OIDCClient,
                RelyingPartyConfig,
            )

            from dotmac_integration.live import SIGN_IN, NotConnected, live_client
        except ImportError:
            return None
        try:
            live = live_client(db, tenant_id, SIGN_IN, code)
        except (NotConnected, ValueError):
            return None
        found = live.client
        key = (
            tenant_id,
            live.connection_id,
            found.issuer,
            found.client_id,
            hash_token(found.client_secret),
            redirect_uri,
        )
        client = _clients.get(key)
        if client is None:
            if len(_clients) >= _MOST_CLIENTS:
                _clients.clear()
            client = _clients[key] = OIDCClient(
                RelyingPartyConfig(
                    provider_binding=code,
                    issuer=found.issuer,
                    client_id=found.client_id,
                    client_secret=found.client_secret,
                    redirect_uri=redirect_uri,
                ),
                state_store=PER_REQUEST_STATE_STORE,
                transport=found,
            )
        return _Bound(client, _States(db, tenant_id))


__all__ = ["ConnectedProviders"]
