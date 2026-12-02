"""A SYNTHETIC accepting admission provider, for tests only.

It is the same kind of sequencing double Starter's own executor tests use
(`tests/unit/host_source_stance.py`): internally consistent made-up values, no
real attestation and no claim of trusted provenance. It exists because the
rehearsal admission provider (S4) is a separate, security-reviewed slice that
this package does not contain; until it exists, a real rehearsal through the
installed CLI refuses, and these tests drive the executor past the gate with an
object they hand over themselves.
"""

from __future__ import annotations

import dataclasses

from dotmac_deployment_foundation.digest import Digest
from dotmac_deployment_foundation.host_source import HostSource
from dotmac_deployment_foundation.host_source_admission import (
    HostSourceAdmissionTrace,
)
from dotmac_deployment_foundation.trusted_host_source import (
    AttestationPairVerificationResultV1,
    AttestationVerifiedRootV1,
)

_DIGEST = "b" * 64
_HOST = "fleet-host-1"
_INCARNATION = "sha256:" + "b" * 64
_ENROLMENT = "00000000-0000-4000-8000-000000000001"


def _root(fingerprint: str, version: str) -> AttestationVerifiedRootV1:
    return AttestationVerifiedRootV1(
        public_key_fingerprint=fingerprint,
        trust_root_version=version,
        key_id="synthetic-test-key",
        algorithm="ed25519",
        purpose="synthetic-test-purpose",
        custody_domain="synthetic-test-custody",
        issuer="synthetic-test-issuer",
    )


@dataclasses.dataclass(slots=True)
class SyntheticAcceptingProvider:
    calls: int = 0

    def admit_host_source(self) -> tuple[HostSource, HostSourceAdmissionTrace]:
        self.calls += 1
        source = HostSource(
            distribution="dotmac-deployment-foundation",
            version="0.1.0",
            artifact_digest=Digest.parse(_DIGEST, where="synthetic"),
            source_revision="a" * 40,
            repository="dotmac/dotmac-deployment-foundation",
            run_id="run-1",
            artifact_id="artifact-1",
            read_from="synthetic test double, not an installer reading",
        )
        trace = HostSourceAdmissionTrace(
            candidate_subject_digest=Digest.parse(_DIGEST, where="synthetic"),
            host_observation_id="dispatch-test-1",
            host_identity=_HOST,
            candidate_signer_fingerprint="candidate-signer-1",
            candidate_trust_root_version="v1",
            installed_signer_fingerprint=_INCARNATION,
            installed_trust_root_version=_ENROLMENT,
            pair_verification_result=AttestationPairVerificationResultV1(
                candidate_attestation_envelope_digest="sha256:" + "c" * 64,
                installed_attestation_envelope_digest="sha256:" + "d" * 64,
                verification_context_digest="sha256:" + "e" * 64,
                expected_host_identity=_HOST,
                expected_observation_id="dispatch-test-1",
                expected_package="dotmac-deployment-foundation",
                candidate_audience="synthetic-test-candidate",
                installed_audience=_HOST,
                candidate_root=_root("candidate-signer-1", "v1"),
                installed_root=_root(_INCARNATION, _ENROLMENT),
            ),
            opaque_finalization=object(),
        )
        return source, trace
