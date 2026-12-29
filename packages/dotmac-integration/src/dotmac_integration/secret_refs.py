"""Secret REFERENCES only — the refusal that keeps `secret_refs` honest.

Named for what it enforces, not for what it forbids. It was `secrets.py`, which
the release wheel-content policy correctly refuses: a name-shaped check cannot
tell a module ABOUT secret handling from a file CONTAINING secret material, and
the guard is right to assume the worse of the two. Weakening a security check to
accommodate a filename would trade a real protection for a cosmetic one — and
`secret_refs` is the more accurate name anyway, since references are the only
thing here.


ADR-0024 § 7 requires a connector's configuration contract to carry "secret
REFERENCES, never secret values". A column named `secret_refs` does not enforce
that; this does.

## Why a refusal and not a convention

The failure is silent and permanent. A connector author who writes the API key
straight into config gets a working integration, and the value is then in a
config revision that is IMMUTABLE by design and replicated into every backup.
Nothing downstream would ever complain. So the check belongs at the write, and
it belongs on both fields — a value smuggled into `config_json` is exactly as
leaked as one in `secret_refs`.

## The rule

A reference is `<scheme>://<opaque>` with a scheme this deployment recognises.
Anything else in `secret_refs` is refused. In `config_json` the rule is the
mirror image: a key whose NAME suggests secret material must not carry a
literal — it must be a reference, or live in `secret_refs`.

This deliberately does not dereference anything. ADR-0009 already settled that:
a secret is HELD, never fetched on a resolution path. The module stores a
pointer and hands it to whatever materialises secrets at the deployment
boundary.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping
from typing import Final

__all__ = [
    "SECRET_REFERENCE_SCHEMES",
    "SecretValueError",
    "is_stored_name",
    "validate_config_revision",
    "validate_no_secret_material",
    "validate_secret_refs",
]


class SecretValueError(ValueError):
    """Secret MATERIAL was supplied where a reference was required."""


#: Recognised pointer schemes. `bao://` is the fleet's store; `env://` and
#: `file://` exist for deployments that inject material out of band. Adding a
#: scheme is a reviewed diff, not a config toggle — an unrecognised scheme is
#: indistinguishable from a password that happens to contain "://".
SECRET_REFERENCE_SCHEMES: Final[frozenset[str]] = frozenset(
    {"bao", "env", "file", "aws-sm", "gcp-sm"}
)

_REFERENCE_RE: Final[re.Pattern[str]] = re.compile(r"^([a-z][a-z0-9-]*)://(\S+)$")

#: Config key names that imply secret material. Substring match, because
#: `vendor_api_key` and `apiKey` must both be caught. (The illustration is
#: deliberately provider-neutral: `tests/architecture/
#: test_integration_ingress_hygiene.py` scans this package for provider names,
#: and a name in a comment is a name in the module — ADR-0024 § 7.)
_SECRET_NAME_HINTS: Final[tuple[str, ...]] = (
    "secret",
    "password",
    "passwd",
    "token",
    "api_key",
    "apikey",
    "private_key",
    "credential",
    "client_secret",
    # Device settings that do not say "secret" or "password".
    "passphrase",
    "presharedkey",
    "preshared-key",
    "pre-shared-key",
    "wepkey",
    "sharedsecret",
    "auth-key",
    "authentication-key",
    "md5-key",
    "private-key",
)

# `{"secret": name}`, `{"secret_ref": name}`, `{"secret": name, "type": t}`.
_REFERENCE_SHAPES: Final = (
    frozenset({"secret"}),
    frozenset({"secret_ref"}),
    frozenset({"secret", "type"}),
)


def _is_reference(value: object) -> bool:
    if not isinstance(value, str):
        return False
    match = _REFERENCE_RE.fullmatch(value.strip())
    return match is not None and match.group(1) in SECRET_REFERENCE_SCHEMES


#: A name in the app's sealed store: no scheme, no separator, no file suffix.
_STORED_NAME_RE: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")


def is_stored_name(value: object) -> bool:
    return isinstance(value, str) and _STORED_NAME_RE.fullmatch(value) is not None


def validate_secret_refs(secret_refs: Mapping[str, object]) -> None:
    """Every value in `secret_refs` must be a name in the app's sealed store.

    Applies to rows written before this rule too: they are named, not used. The
    message never carries the value.
    """
    refused = sorted(
        name for name, value in (secret_refs or {}).items() if not is_stored_name(value)
    )
    if refused:
        raise SecretValueError(
            f"secret_refs {', '.join(map(repr, refused))}: not a name in this "
            "app's sealed store. Store the value with `put_connector_secret` and "
            "list its name"
        )


def _walk(
    node: object, path: str = "", *, numbers: bool = False
) -> list[tuple[str, object]]:
    """Every (dotted path, string value) pair in a nested config."""
    found: list[tuple[str, object]] = []
    if isinstance(node, dict):
        for key, value in node.items():
            child = f"{path}.{key}" if path else str(key)
            found.extend(_walk(value, child, numbers=numbers))
    elif isinstance(node, list):
        for index, value in enumerate(node):
            found.extend(_walk(value, f"{path}[{index}]", numbers=numbers))
    elif isinstance(node, str) or (
        numbers and isinstance(node, int | float) and not isinstance(node, bool)
    ):  # a numeric PIN is material too
        found.append((path, node))
    return found


def validate_config_revision(
    config_json: dict[str, object], secret_refs: dict[str, object]
) -> None:
    """Refuse a revision that carries secret material anywhere in it.

    Walks `config_json` recursively: a nested `{"auth": {"api_key": "sk_live_…"}}`
    leaks exactly as much as a top-level one, and a check that only looked at
    the first level would pass the shape most connectors actually use.
    """
    validate_secret_refs(secret_refs)
    for path, _ in _walk(config_json or {}, numbers=True):
        leaf = path.rsplit(".", 1)[-1].split("[", 1)[0].lower()
        words = set(leaf.replace("_", "-").split("-"))
        if not (
            any(hint in leaf for hint in _SECRET_NAME_HINTS)
            or (_SECRET_WORDS & words and not leaf.endswith(_IDENTIFIER_SUFFIXES))
        ):
            continue
        raise SecretValueError(
            f"config_json.{path} names secret material. Store the value with "
            "`put_connector_secret` and list its name in secret_refs — a "
            "configuration revision is immutable and ends up in every backup"
        )


#: Name suffixes that identify or version a secret without carrying it. A
#: payload may name `credential_id`, `secret_version` or `secret_fingerprint`
#: (ADR-0076 §8 carries exactly those), while `password`, `api_key` or a
#: nested `{"password": {"value": …}}` remains material and is refused.
_IDENTIFIER_SUFFIXES: Final[tuple[str, ...]] = (
    "_id",
    "_ref",
    "_refs",
    "_version",
    "_fingerprint",
    "_digest",
    "_name",
    "_kind",
    "_type",
)


#: Short names that are secrets as a whole word only ("ping" is not a pin).
_SECRET_WORDS: Final = frozenset({"psk", "pin", "community", "pwd"})


def names_secret(name: str) -> bool:
    """Whether a field of this name holds secret material."""
    segment = name.lower()
    if segment.endswith(_IDENTIFIER_SUFFIXES):
        return False
    dashed = segment.replace("_", "-")
    return any(
        hint in segment or hint in dashed for hint in _SECRET_NAME_HINTS
    ) or bool(_SECRET_WORDS & set(dashed.split("-")))


def _strip_references(
    node: object, declared: Collection[str], what: str, path: str
) -> object:
    """The payload without its references to DECLARED secrets.

    Only a declared name makes a reference: otherwise `{"secret": "<the value>"}`
    would carry the value in under a reference's shape.
    """
    if isinstance(node, list | tuple):
        return [
            _strip_references(v, declared, what, f"{path}[{i}]")
            for i, v in enumerate(node)
        ]
    if not isinstance(node, dict):
        return node
    if frozenset(node) in _REFERENCE_SHAPES:
        name = node.get("secret", node.get("secret_ref"))
        if isinstance(name, str) and name in declared:
            return None
    if "secret_ref" in node:
        ref = node["secret_ref"]
        if not (isinstance(ref, str) and ref in declared):
            raise SecretValueError(
                f"{what}{path}.secret_ref does not name a supplied or listed secret"
            )
    return {
        key: _strip_references(value, declared, what, f"{path}.{key}")
        for key, value in node.items()
    }


def validate_no_secret_material(
    payload: dict[str, object],
    *,
    what: str = "payload",
    references: Collection[str] | None = None,
) -> None:
    """Refuse secret MATERIAL in a payload that may name secrets by identity.

    The companion to `validate_config_revision` for command payloads (a
    provision step input is the first consumer): any path segment naming
    secret material refuses a literal beneath it, while identifier-shaped
    names — the credential's id, its secret version, its keyed fingerprint —
    cross freely, because naming a secret is not carrying one.
    """
    stripped: object = payload or {}
    if references is not None:  # None: the caller has no secrets to be named
        stripped = _strip_references(stripped, references, what, "")
    for path, value in _walk(stripped, numbers=True):
        segments = [
            segment.lower()
            for segment in re.split(r"[.\[\]]+", path)
            if segment and not segment.isdigit()
        ]
        material = any(names_secret(segment) for segment in segments)
        if not material:
            continue
        if references is None and _is_reference(value):
            continue  # with named secrets, a caller never says where one is
        raise SecretValueError(
            f"{what}.{path} names secret material but holds a literal. "
            "Carry the credential's identifier and version instead — the "
            "secret itself crosses only through its owner's fetch "
            "(ADR-0076 §7), never in a payload"
        )
