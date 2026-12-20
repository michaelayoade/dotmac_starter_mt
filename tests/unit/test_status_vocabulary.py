"""Status vocabularies: declaration, refusal and the `status_of` global."""

from __future__ import annotations

from enum import Enum, StrEnum
from types import SimpleNamespace

import pytest
from dotmac_kernel.features import FeatureManifest
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.status_vocabulary import (
    STATUS_TONES,
    UNKNOWN,
    DuplicateStatusVocabularyError,
    StatusState,
    StatusVocabulariesNotInstalledError,
    StatusVocabularyError,
    StatusVocabularyRegistry,
    StatusVocabularySpec,
    UndeclaredStatusError,
    UndeclaredStatusVocabularyError,
)
from dotmac_kernel.templating import status_of
from dotmac_kernel.web_surfaces import LocalizedText


def _state(code: str, label: str, tone: str = "neutral") -> StatusState:
    return StatusState(code, LocalizedText(f"test.{code}", label), tone)


def _spec(code: str = "test.run", absent: str | None = "never") -> StatusVocabularySpec:
    return StatusVocabularySpec(
        code=code,
        states=(
            _state("ok", "Succeeded", "positive"),
            _state("failed", "Failed", "negative"),
            _state("never", "Never run"),
        ),
        absent=absent,
    )


def _registry(spec: StatusVocabularySpec | None = None) -> StatusVocabularyRegistry:
    return StatusVocabularyRegistry([("owner", spec or _spec())])


def test_the_tone_set_is_the_five_published_tones() -> None:
    assert STATUS_TONES == {"positive", "info", "warning", "negative", "neutral"}


def test_a_state_refuses_an_unknown_tone() -> None:
    with pytest.raises(StatusVocabularyError, match="tone"):
        _state("ok", "Succeeded", "purple")


def test_the_unknown_code_is_reserved_to_the_kernel() -> None:
    with pytest.raises(StatusVocabularyError, match="reserved"):
        _state("unknown", "Unknown")


def test_the_kernel_unknown_state_is_neutral() -> None:
    assert UNKNOWN.tone == "neutral"


def test_an_empty_vocabulary_is_refused() -> None:
    with pytest.raises(StatusVocabularyError, match="empty"):
        StatusVocabularySpec("test.run", ())


def test_repeated_states_and_labels_are_refused() -> None:
    with pytest.raises(StatusVocabularyError, match="repeats a state"):
        StatusVocabularySpec("test.run", (_state("ok", "A"), _state("ok", "B")))
    with pytest.raises(StatusVocabularyError, match="one label"):
        StatusVocabularySpec("test.run", (_state("ok", "Same"), _state("bad", "same")))


def test_absent_must_name_a_declared_state() -> None:
    with pytest.raises(StatusVocabularyError, match="absent"):
        StatusVocabularySpec("test.run", (_state("ok", "A"),), absent="nope")


def test_a_declared_value_resolves_to_label_and_tone() -> None:
    result = _registry().present("test.run", "ok")
    assert (result.code, result.label, result.tone) == ("ok", "Succeeded", "positive")


def test_none_maps_to_the_absent_state() -> None:
    assert _registry().present("test.run", None).label == "Never run"


def test_none_without_an_absent_state_is_the_neutral_unknown() -> None:
    result = _registry(_spec(absent=None)).present("test.run", None)
    assert (result.code, result.label, result.tone) == ("unknown", "Unknown", "neutral")


def test_an_undeclared_value_raises() -> None:
    with pytest.raises(UndeclaredStatusError, match="skipped"):
        _registry().present("test.run", "skipped")


def test_a_stored_unknown_string_reads_as_the_neutral_unknown() -> None:
    for absent in ("never", None):
        result = _registry(_spec(absent=absent)).present("test.run", "unknown")
        assert (result.code, result.label, result.tone) == (
            "unknown",
            "Unknown",
            "neutral",
        )


def test_a_module_still_cannot_declare_unknown_and_other_strings_still_raise() -> None:
    with pytest.raises(StatusVocabularyError, match="reserved"):
        _state("unknown", "Unknown")
    with pytest.raises(UndeclaredStatusError):
        _registry().present("test.run", "unknown_state")
    with pytest.raises(UndeclaredStatusError):
        _registry().present("test.run", "UNKNOWN")


def test_an_undeclared_vocabulary_raises() -> None:
    with pytest.raises(UndeclaredStatusVocabularyError):
        _registry().present("nobody.owns.this", "ok")


def test_a_plain_enum_is_a_type_error_and_a_str_enum_is_accepted() -> None:
    class Plain(Enum):
        OK = "ok"

    class Strict(StrEnum):
        OK = "ok"

    with pytest.raises(TypeError):
        _registry().present("test.run", Plain.OK)
    assert _registry().present("test.run", Strict.OK).code == "ok"


def test_two_modules_cannot_own_one_vocabulary() -> None:
    with pytest.raises(DuplicateStatusVocabularyError):
        StatusVocabularyRegistry([("a", _spec()), ("b", _spec())])


def test_from_manifests_reads_module_and_feature_manifests() -> None:
    registry = StatusVocabularyRegistry.from_manifests(
        [
            FeatureManifest(name="legacy"),
            ModuleManifest(
                code="owner", version="1.0.0", status_vocabularies=(_spec(),)
            ),
        ]
    )
    assert registry.owner("test.run") == "owner"
    assert registry.vocabularies() == {"test.run"}


def _context(registry: StatusVocabularyRegistry | None) -> dict[str, object]:
    state = SimpleNamespace(status_vocabulary_registry=registry)
    app = SimpleNamespace(state=state)
    return {"request": SimpleNamespace(scope={"app": app})}


def test_status_of_reads_the_registry_from_app_state() -> None:
    # `pass_context` returns the function itself; a mapping stands in for the context.
    result = status_of(_context(_registry()), "test.run", "failed")
    assert result.tone == "negative"


def test_status_of_refuses_an_app_without_a_registry() -> None:
    with pytest.raises(StatusVocabulariesNotInstalledError):
        status_of(_context(None), "test.run", "ok")


def test_status_of_without_a_request_blames_the_context_not_create_app() -> None:
    with pytest.raises(
        StatusVocabulariesNotInstalledError, match="request template context"
    ) as raised:
        status_of({}, "test.run", "ok")
    assert "create_app" not in str(raised.value)
