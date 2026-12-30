"""Image digests, parsed once.

`sha256:<64 lowercase hex>` is the only spelling accepted: a tag or a bare hex
string names nothing an executor could verify.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TypeVar

from dotmac_deployment_control.ports import DigestEncodingError

#: The one algorithm this module computes. A parser that accepted others would
#: be claiming a verification capability the module does not have.
ALGORITHM = "sha256"


#: 32 bytes. Named so the length check reads as a fact about sha256 rather than
#: as a magic number.
DIGEST_BYTES = 32


_CANONICAL = re.compile(r"\Asha256:([0-9a-f]{64})\Z")


_BARE_HEX = re.compile(r"\A[0-9a-f]{64}\Z")


_ANY_PREFIXED = re.compile(r"\A([A-Za-z0-9_-]+):(.*)\Z", re.DOTALL)


_R = TypeVar("_R", bound="_ReceivedSha256Digest")


def _refuse(subject: str, value: object, reason: str) -> DigestEncodingError:
    return DigestEncodingError(
        f"{value!r} is not a readable {subject}: {reason}. This is an ENCODING "
        f"fault, not a statement about any plan or deployment — nothing has "
        f"been compared, and nothing has been found to have changed."
    )


def _parse_hex(subject: str, value: object, *, allow_bare: bool) -> bytes:
    """The whole parse, as one function, so both types refuse identically."""
    if not isinstance(value, str):
        raise _refuse(subject, value, f"it is a {type(value).__name__}, not a string")
    if not value:
        raise _refuse(subject, value, "it is empty")
    if value != value.strip():
        raise _refuse(
            subject,
            value,
            "it carries leading or trailing whitespace. Stripping it here would "
            "make this parser tolerant of a caller that is corrupting the value "
            "somewhere upstream",
        )

    canonical = _CANONICAL.match(value)
    if canonical is not None:
        return bytes.fromhex(canonical.group(1))

    prefixed = _ANY_PREFIXED.match(value)
    if prefixed is not None:
        algorithm, body = prefixed.group(1), prefixed.group(2)
        if algorithm.lower() != ALGORITHM:
            raise _refuse(
                subject,
                value,
                f"it names algorithm {algorithm!r} and this module computes "
                f"{ALGORITHM!r} only. Refusing rather than guessing: a digest "
                "read under the wrong algorithm compares unequal forever",
            )
        if algorithm != ALGORITHM:
            raise _refuse(
                subject,
                value,
                f"the algorithm must be lowercase {ALGORITHM!r}, not "
                f"{algorithm!r}. One digest with two spellings is one digest "
                "with two identities",
            )
        if body.lower() == body and _BARE_HEX.match(body) is None:
            raise _refuse(
                subject,
                value,
                f"the {ALGORITHM} body must be exactly 64 lowercase hex "
                f"characters; this is {len(body)} character(s) and "
                f"{'not hex' if not _is_hexish(body) else 'the wrong length'}",
            )
        raise _refuse(
            subject,
            value,
            "hexadecimal must be lowercase. Uppercase would give one digest two "
            "encodings, which is the whole defect this type exists to remove",
        )

    if _BARE_HEX.match(value) is not None:
        if allow_bare:
            return bytes.fromhex(value)
        raise _refuse(
            subject,
            value,
            "it is bare hexadecimal with no algorithm. That is the 0.1.0a4 form; "
            "it is accepted only through `parse_accepting_a4_bare_hex`, which is "
            "named for the version it exists for. A bare digest cannot say which "
            "algorithm produced it",
        )

    if _is_hexish(value) and value.lower() != value:
        raise _refuse(
            subject,
            value,
            "hexadecimal must be lowercase. Uppercase would give one digest two "
            "encodings, which is the whole defect this type exists to remove",
        )
    raise _refuse(
        subject,
        value,
        f"it is neither `{ALGORITHM}:<64 lowercase hex>` nor 64 lowercase hex "
        f"characters (it is {len(value)} character(s) long)",
    )


def _is_hexish(value: str) -> bool:
    return bool(value) and all(
        character in "0123456789abcdefABCDEF" for character in value
    )


@dataclass(frozen=True, slots=True)
class _ReceivedSha256Digest:
    """A digest this module can READ and RENDER, and cannot COMPUTE.

    Algorithm plus BYTES. The bytes are the identity; the text is a rendering.
    `algorithm` is carried explicitly rather than implied by the class, because
    a value that travels needs to say what it is. It is validated on
    construction: a value naming an algorithm this module cannot compute is
    refused at the boundary rather than becoming a digest that never matches
    anything.

    ## The absence is the feature

    There is no `over_json` here, and no other constructor that turns a payload
    into a digest. The computing constructors live one level DOWN, on
    `_Sha256Digest`, so a type that must never be recomputed simply does not
    inherit them. That is a property of the class graph rather than a rule
    somebody has to remember at each call site — see `ExecutionPlanDigestV1`.
    """

    algorithm: str
    digest: bytes

    def __post_init__(self) -> None:
        if self.algorithm != ALGORITHM:
            raise _refuse(
                type(self).__name__, self.algorithm, f"only {ALGORITHM!r} is computed"
            )
        if not isinstance(self.digest, bytes) or len(self.digest) != DIGEST_BYTES:
            raise _refuse(
                type(self).__name__,
                self.digest,
                f"a {ALGORITHM} digest is exactly {DIGEST_BYTES} bytes",
            )

    # ── construction ────────────────────────────────────────────────────────

    @classmethod
    def parse(cls: type[_R], value: object) -> _R:
        """STRICT. Canonical `sha256:<64 lowercase hex>` and nothing else.

        VALIDATION, not normalization, and the difference is load-bearing for
        `ExecutionPlanDigestV1`: a value that is not already canonical is
        REFUSED rather than rewritten, so the text that reaches storage is
        byte-identical to the text the caller sent. A parser that accepted bare
        hex or uppercase and tidied it would be a second canonicalization of
        somebody else's value, which is the whole defect class this repair
        exists to close.
        """
        return cls(ALGORITHM, _parse_hex(cls.__name__, value, allow_bare=False))

    # ── rendering ───────────────────────────────────────────────────────────

    @property
    def canonical(self) -> str:
        """`sha256:<64 lowercase hex>` — the one serialization that leaves here."""
        return f"{self.algorithm}:{self.digest.hex()}"

    def __str__(self) -> str:
        return self.canonical


@dataclass(frozen=True, slots=True)
class ImageDigestV1(_ReceivedSha256Digest):
    """The identity of ONE CONTAINER IMAGE MANIFEST. A registry's value.

    ## This is a fourth type and it is not a fourth plan digest

    The three above are all about a PLAN: Control's frozen snapshot, a target's
    running spec, and the Foundation's rendered execution. Adding a fourth of
    those by accident is how a binding ends up comparing two values that
    describe different things while reading as correct, and it is exactly what
    `ExecutionPlanDigestV1`'s docstring warns about.

    This one has a different SUBJECT entirely. It is `sha256` over an OCI image
    manifest — the value a registry publishes and a runtime resolves — and it
    never participates in a plan-digest, spec-digest or execution-plan-digest
    comparison. A dataclass compares unequal across types, so it structurally
    cannot: an `ImageDigestV1` can never satisfy any of the three bindings by
    arriving in the right shape, and none of them can satisfy an image
    comparison.

    ## Why it inherits the READ-ONLY base

    Same reason, and it is even more clear-cut here than for the execution
    plan: Control does not build container images, does not talk to a registry,
    and holds none of the bytes an image manifest is hashed over. A value it
    cannot possibly compute must not have a constructor that pretends
    otherwise, so `ImageDigestV1.over_json(...)` is an `AttributeError` rather
    than a plausible-looking number.

    ## Why a digest and never a tag

    A tag is a mutable pointer. An "authorized image set" pinned by tag
    authorizes whatever that tag names at the moment something looks — which is
    a different set tomorrow, under the same approval, with the same plan
    digest. Only the constructor `parse` exists and it accepts only
    `sha256:<64 lowercase hex>`, so a tag cannot become an authorized image by
    any route through this module.
    """


__all__ = ["ALGORITHM", "DIGEST_BYTES", "ImageDigestV1"]
