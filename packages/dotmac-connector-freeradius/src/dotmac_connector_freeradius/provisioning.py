"""PROVISION handlers: projection apply/observe/cancel and CoA disconnect.

Result discipline (the engine's settlement table is built around it):

* A refused secret fetch is TERMINAL with the closed
  `secret_fetch_refused` code — retrying would re-fetch, which ADR-0076
  forbids; the engine parks the step in reconciliation for a product-side
  reissue. An unreachable fetch is RETRYABLE.
* A database write that raises propagates: the engine maps a raised apply to
  AMBIGUOUS and follows with observe, which is the only honest next step
  when the write may have landed.
* Apply verifies by read-back before claiming success. Observed fingerprint
  in evidence is the step input's `expected_fingerprint`, asserted only
  after the rendered rows were read back exactly (password by presence).
* Disconnect answers are business outcomes in evidence, not engine
  failures: acknowledged/refused/unsupported all settle SUCCEEDED — the
  command was executed and the NAS answered. Silence is AMBIGUOUS.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Final

from dotmac_integration.owner_secrets import OwnerSecretFetch, owner_secret
from dotmac_integration.spi import (
    CONNECTION_ID_CONFIG_KEY,
    NetworkTargetError,
    ProvisionApplyRequest,
    ProvisionCancelRequest,
    ProvisioningResult,
    ProvisionObserveRequest,
    ProvisionPlanRequest,
    ProvisionPlanResult,
    ProvisionResultStatus,
    bound_network_targets,
    require_network_target,
)

from dotmac_connector_freeradius.config import TargetConfig, target_config
from dotmac_connector_freeradius.ports import (
    CoaPort,
    RadiusDbPort,
    SecretFetchPort,
    SecretFetchRefused,
    SecretFetchUnavailable,
    UnconfiguredSecretFetch,
)
from dotmac_connector_freeradius.render import (
    Claim,
    Refused,
    RenderRefused,
    render_projection,
    row_mac,
    rows_match,
)

PROJECTION_CAPABILITY: Final = "network.access_projection.v2"
DISCONNECT_CAPABILITY: Final = "network.session_disconnect.v2"


class _BoundFetch:
    """The application's own fetch, in the same program."""

    def __init__(self, fetch: OwnerSecretFetch) -> None:
        self._fetch = fetch

    def fetch_secret(
        self,
        *,
        credential_id: str,
        secret_version: int,
        projection_request_ref: str,
        operation_ref: str,
    ) -> str:
        try:
            return self._fetch(
                credential_id=credential_id,
                secret_version=secret_version,
                request_ref=projection_request_ref,
            )
        except (LookupError, ValueError) as exc:
            raise SecretFetchRefused(type(exc).__name__) from None


DbFactory = Callable[[Mapping[str, object], Mapping[str, object]], RadiusDbPort]


def _result(
    status: ProvisionResultStatus,
    *,
    error_code: str | None = None,
    evidence: Mapping[str, object] | None = None,
    provider_operation_ref: str | None = None,
) -> ProvisioningResult:
    return ProvisioningResult(
        status=status,
        error_code=error_code,
        evidence=dict(evidence or {}),
        provider_operation_ref=provider_operation_ref,
    )


class FreeRadiusProvisioningHandler:
    def __init__(
        self,
        *,
        db_factory: DbFactory,
        secret_fetch: SecretFetchPort | None = None,
        coa_port: CoaPort,
    ) -> None:
        self._db_factory = db_factory
        self._secret_fetch = secret_fetch
        self._coa = coa_port

    def _fetch_for(self) -> SecretFetchPort:
        """An injected port (tests), else the application's own fetch in the
        same program. Without one it refuses: there is no road over a network."""
        if self._secret_fetch is not None:
            return self._secret_fetch
        bound = owner_secret(PROJECTION_CAPABILITY)
        if bound is not None:
            return _BoundFetch(bound)
        return UnconfiguredSecretFetch()

    # ── plan ────────────────────────────────────────────────────────────

    def plan(self, request: ProvisionPlanRequest) -> ProvisionPlanResult:
        # Owner-authored plans are validated, never rewritten. Shape errors
        # surface as TERMINAL at apply, where the failing step is named;
        # refusing here could only say "somewhere in the plan".
        return ProvisionPlanResult(steps=request.steps, plan_hash=request.plan_hash)

    # ── apply ───────────────────────────────────────────────────────────

    def apply(self, request: ProvisionApplyRequest) -> ProvisioningResult:
        if request.capability_id == DISCONNECT_CAPABILITY:
            return self._apply_disconnect(request)
        return self._apply_projection(request)

    def _apply_projection(self, request: ProvisionApplyRequest) -> ProvisioningResult:
        config = target_config(request.config)
        step_input = dict(request.step.input)
        username = str(step_input.get("username") or "")
        desired_state = str(step_input.get("desired_state") or "")

        cleartext: str | None = None
        policy = str(step_input.get("policy_code") or "")
        if step_input.get("operation") == "projection.give_back":
            return self._give_back(request, config, step_input)
        take_over = step_input.get("operation") == "projection.take_over"
        # A message page keeps the password the server already holds.
        keep = desired_state == "enabled" and policy == "captive"
        connection = str(request.config.get(CONNECTION_ID_CONFIG_KEY) or "")
        if not connection:
            return _result(
                ProvisionResultStatus.TERMINAL, error_code="connection_unknown"
            )
        key = str(request.secrets.get("row_key") or "")
        if not key:
            return _result(ProvisionResultStatus.TERMINAL, error_code="row_key_missing")
        # Reject renders no password row: naming a credential there is a
        # contract violation, and fetching would burn the single-use fetch.
        if desired_state == "enabled" and policy not in ("reject", "captive"):
            credential_id = step_input.get("credential_id")
            secret_version = step_input.get("secret_version")
            request_ref = step_input.get("projection_request_ref")
            if not (
                isinstance(credential_id, str)
                and isinstance(secret_version, int)
                and isinstance(request_ref, str)
            ):
                return _result(
                    ProvisionResultStatus.TERMINAL,
                    error_code="credential_identity_missing",
                )
            try:
                cleartext = self._fetch_for().fetch_secret(
                    credential_id=credential_id,
                    secret_version=secret_version,
                    projection_request_ref=request_ref,
                    operation_ref=request.operation_ref,
                )
            except SecretFetchRefused:
                return _result(
                    ProvisionResultStatus.TERMINAL,
                    error_code="secret_fetch_refused",
                )
            except SecretFetchUnavailable:
                return _result(
                    ProvisionResultStatus.RETRYABLE,
                    error_code="secret_fetch_unavailable",
                )

        try:
            rendered = render_projection(
                step_input,
                config=config.render,
                # replaced by the held value before anything is written
                cleartext_secret="held" if keep else cleartext,
            )
        except RenderRefused as exc:
            return _result(
                ProvisionResultStatus.TERMINAL,
                error_code="render_refused",
                evidence={"detail_code": str(exc)[:120]},
            )

        usernames = [username]
        previous = step_input.get("previous_username")
        if isinstance(previous, str) and previous and previous != username:
            usernames.append(previous)
        claim = Claim(
            login_id=str(step_input.get("credential_id") or ""),
            key=key,
            connection=connection,
            password_attribute=config.render.password_attribute,
            new_password=bool(step_input.get("new_password")),
            take_over=take_over,
            unmarked_free=config.unmarked_logins == "free",
            keep_password=keep,
        )
        try:
            db = self._db_factory(request.config, request.secrets)
            if take_over and not config.only_server:
                # a login that works on another server too would stay on there
                elsewhere = db.stands_elsewhere(username)
                if elsewhere is None:
                    raise Refused("other_servers_unsaid")
                if elsewhere:
                    raise Refused("also_elsewhere")
            written = db.apply_projection(
                usernames=usernames,
                rendered=rendered,
                lock_key=config.lock_key_prefix,
                claim=claim,
            )
        except Refused as refused:
            return _result(
                ProvisionResultStatus.TERMINAL,
                error_code=refused.code,
                provider_operation_ref=username,
                evidence={"target_ref": config.target_ref},
            )
        check, reply, groups = db.read_projection(username)
        # taken over, the rows stay in the other program's own words
        if not take_over and not rows_match(
            rendered,
            check_rows=check,
            reply_rows=reply,
            group_rows=groups,
            password_attribute=config.render.password_attribute,
        ):
            return _result(
                ProvisionResultStatus.AMBIGUOUS,
                error_code="readback_mismatch",
                provider_operation_ref=username,
            )
        applied_state = (
            desired_state
            if desired_state == "enabled"
            else ("absent" if rendered.rows_written == 0 else desired_state)
        )
        return _result(
            ProvisionResultStatus.SUCCEEDED,
            provider_operation_ref=username,
            evidence={
                "applied_state": applied_state,
                "credential_id": step_input.get("credential_id"),
                "secret_version": step_input.get("secret_version"),
                "observed_fingerprint": step_input.get("expected_fingerprint"),
                "rows_written": written,
                "target_ref": config.target_ref,
            },
        )

    def _give_back(
        self,
        request: ProvisionApplyRequest,
        config: TargetConfig,
        step_input: Mapping[str, object],
    ) -> ProvisioningResult:
        username = str(step_input.get("username") or "")
        try:
            self._db_factory(request.config, request.secrets).give_back(
                username=username,
                login_id=str(step_input.get("credential_id") or ""),
                lock_key=config.lock_key_prefix,
            )
        except Refused as refused:
            return _result(
                ProvisionResultStatus.TERMINAL,
                error_code=refused.code,
                provider_operation_ref=username,
                evidence={"target_ref": config.target_ref},
            )
        return self._given_back(config, step_input)

    def _given_back(
        self, config: TargetConfig, step_input: Mapping[str, object]
    ) -> ProvisioningResult:
        return _result(
            ProvisionResultStatus.SUCCEEDED,
            provider_operation_ref=str(step_input.get("username") or ""),
            evidence={
                "applied_state": "given_back",
                "credential_id": step_input.get("credential_id"),
                "rows_written": 0,
                "target_ref": config.target_ref,
            },
        )

    def _apply_disconnect(self, request: ProvisionApplyRequest) -> ProvisioningResult:
        config = target_config(request.config)
        step_input = dict(request.step.input)
        address = str(step_input.get("nas_address") or "")
        port_value = step_input.get("coa_port")
        port = port_value if isinstance(port_value, int) else 3799
        try:
            require_network_target(
                bound_network_targets(request.config),
                address=address,
                port=port,
                protocol="udp",
            )
        except NetworkTargetError:
            return _result(
                ProvisionResultStatus.TERMINAL,
                error_code="network_target_refused",
            )
        db = self._db_factory(request.config, request.secrets)
        secret = db.nas_secret(
            nas_ref=str(step_input.get("nas_ref") or ""), nas_address=address
        )
        if secret is None:
            return _result(
                ProvisionResultStatus.TERMINAL,
                error_code="nas_secret_missing",
            )
        attributes: dict[str, str] = {
            "User-Name": str(step_input.get("username") or "")
        }
        if step_input.get("session_ref"):
            attributes["Acct-Session-Id"] = str(step_input["session_ref"])
        if step_input.get("framed_ipv4_address"):
            attributes["Framed-IP-Address"] = str(step_input["framed_ipv4_address"])
        outcome = self._coa.disconnect(
            address=address,
            port=port,
            secret=secret,
            attributes=attributes,
            timeout_seconds=config.coa_timeout_seconds,
        )
        evidence: dict[str, object] = {
            "disconnect_outcome": outcome.outcome,
            "error_cause": outcome.error_cause,
            "target_ref": config.target_ref,
        }
        if outcome.outcome == "unanswered":
            return _result(
                ProvisionResultStatus.AMBIGUOUS,
                error_code="disconnect_unanswered",
                evidence=evidence,
                provider_operation_ref=str(step_input.get("username") or ""),
            )
        return _result(
            ProvisionResultStatus.SUCCEEDED,
            evidence=evidence,
            provider_operation_ref=str(step_input.get("username") or ""),
        )

    # ── observe ─────────────────────────────────────────────────────────

    def observe(self, request: ProvisionObserveRequest) -> ProvisioningResult:
        if request.capability_id == DISCONNECT_CAPABILITY:
            # A disconnect has no readable target state; its truth arrives as
            # accounting. NOT_FOUND parks the step in reconciliation.
            return _result(ProvisionResultStatus.NOT_FOUND, error_code="not_observable")
        config = target_config(request.config)
        step_input = dict(request.target)
        username = str(step_input.get("username") or "")
        if step_input.get("operation") == "projection.give_back":
            db = self._db_factory(request.config, request.secrets)
            if db.read_mark(username) is None:
                return self._given_back(config, step_input)
            return _result(ProvisionResultStatus.TERMINAL, error_code="still_marked")
        try:
            rendered = render_projection(
                step_input,
                config=config.render,
                # Presence-masked by rows_match; the value is never compared.
                cleartext_secret="x",  # noqa: S106 # nosec B106 -- presence sentinel, not a secret
            )
        except RenderRefused:
            return _result(ProvisionResultStatus.TERMINAL, error_code="render_refused")
        db = self._db_factory(request.config, request.secrets)
        check, reply, groups = db.read_projection(username)
        mark = db.read_mark(username)
        # ours, and unchanged since it was marked
        ours = mark is not None and mark.row_mac == row_mac(
            str(request.secrets.get("row_key") or ""),
            str(request.config.get(CONNECTION_ID_CONFIG_KEY) or ""),
            (check, reply, groups),
        )
        if ours and (
            step_input.get("operation") == "projection.take_over"
            or rows_match(
                rendered,
                check_rows=check,
                reply_rows=reply,
                group_rows=groups,
                password_attribute=config.render.password_attribute,
            )
        ):
            desired_state = str(step_input.get("desired_state") or "")
            return _result(
                ProvisionResultStatus.SUCCEEDED,
                provider_operation_ref=username,
                evidence={
                    "applied_state": (
                        desired_state
                        if desired_state == "enabled"
                        else "absent"
                        if rendered.rows_written == 0
                        else desired_state
                    ),
                    "credential_id": step_input.get("credential_id"),
                    "secret_version": step_input.get("secret_version"),
                    "observed_fingerprint": step_input.get("expected_fingerprint"),
                    "rows_written": rendered.rows_written,
                    "target_ref": config.target_ref,
                },
            )
        return _result(
            ProvisionResultStatus.TERMINAL,
            error_code="projection_drift",
            provider_operation_ref=username,
            evidence={
                "observed_check_rows": len(check),
                "observed_reply_rows": len(reply),
                "observed_group_rows": len(groups),
                "target_ref": config.target_ref,
            },
        )

    # ── cancel ──────────────────────────────────────────────────────────

    def cancel(self, request: ProvisionCancelRequest) -> ProvisioningResult:
        if request.capability_id == DISCONNECT_CAPABILITY:
            # Nothing to undo: a disconnect either happened or did not.
            return _result(ProvisionResultStatus.CANCELLED)
        # Nothing is written: a change taken back before it went leaves the
        # server as it was, and one that went is undone only by a new wish.
        username = str(dict(request.target).get("username") or "")
        return _result(ProvisionResultStatus.CANCELLED, provider_operation_ref=username)


__all__ = [
    "DISCONNECT_CAPABILITY",
    "DbFactory",
    "FreeRadiusProvisioningHandler",
    "PROJECTION_CAPABILITY",
]
