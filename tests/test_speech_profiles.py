from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from readio import speech_profiles
from readio.api.types import (
    SpeechInventoryRequest,
    SpeechReplacementProfileWriteRequest,
)
from readio.errors import ReadioError
from readio.speech_profiles import (
    inspect_speech_replacement_profile,
    inventory_speech_replacements,
    save_speech_replacement_profile,
)


def _write_profile(path: Path) -> Path:
    path.write_text(
        'schema = "ssmdconvert-speech-profile"\n'
        "version = 1\n"
        "derive_possessives = true\n\n"
        "[replacements]\n"
        '"ART" = "art"\n'
        '"B-E" = "B E"\n',
        encoding="utf-8",
    )
    return path


def test_inspect_speech_profile_normalizes_specialist_values(tmp_path: Path) -> None:
    profile_path = _write_profile(tmp_path / "reader.speech.toml")

    inspection = inspect_speech_replacement_profile(profile_path)

    assert inspection.path == profile_path.resolve()
    assert inspection.schema == "ssmdconvert-speech-profile"
    assert inspection.version == 1
    assert inspection.derive_possessives is True
    assert dict(inspection.replacements) == {"ART": "art", "B-E": "B E"}
    assert inspection.effective_replacements["ART's"] == "art's"
    assert inspection.effective_replacements["ART’s"] == "art’s"
    assert len(inspection.fingerprint) == 64
    with pytest.raises(TypeError):
        inspection.replacements["NEW"] = "new"  # type: ignore[index]
    with pytest.raises(TypeError):
        inspection.effective_replacements["NEW"] = "new"  # type: ignore[index]


def test_inspect_speech_profile_reports_missing_and_invalid_profiles(tmp_path: Path) -> None:
    with pytest.raises(ReadioError, match="Profile not found"):
        inspect_speech_replacement_profile(tmp_path / "missing.toml")

    invalid = _write_profile(tmp_path / "invalid.toml")
    invalid.write_text('schema = "not-a-profile"\nversion = 1\n', encoding="utf-8")
    with pytest.raises(ReadioError, match="Cannot load Speech Replacement Profile"):
        inspect_speech_replacement_profile(invalid)


def test_save_speech_profile_requires_replace_and_round_trips(tmp_path: Path) -> None:
    output = tmp_path / "saved.speech.toml"
    request = SpeechReplacementProfileWriteRequest(
        path=output,
        replacements={"Readio": "ree-dee-oh"},
        derive_possessives=False,
    )
    with pytest.raises(TypeError):
        request.replacements["Other"] = "other"  # type: ignore[index]

    saved = save_speech_replacement_profile(request)
    assert saved.path == output.resolve()
    assert dict(saved.replacements) == {"Readio": "ree-dee-oh"}
    assert saved.effective_replacements == {"Readio": "ree-dee-oh"}
    assert saved.derive_possessives is False

    with pytest.raises(ReadioError, match="Cannot save Speech Replacement Profile"):
        save_speech_replacement_profile(request)

    replaced = save_speech_replacement_profile(
        SpeechReplacementProfileWriteRequest(
            path=output,
            replacements={"Readio": "read-ee-oh"},
            replace=True,
        )
    )
    assert dict(replaced.replacements) == {"Readio": "read-ee-oh"}


def test_inventory_request_validates_supported_options() -> None:
    with pytest.raises(ValueError, match="chapters must not be empty"):
        SpeechInventoryRequest(source=Path("source.txt"), chapters=" ")
    with pytest.raises(ValueError, match="spacy must be one of"):
        SpeechInventoryRequest(source=Path("source.txt"), spacy="invalid")
    with pytest.raises(ValueError, match="max_contexts must be non-negative"):
        SpeechInventoryRequest(source=Path("source.txt"), max_contexts=-1)


def test_inventory_normalizes_candidate_and_preserves_profile_mapping(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    source = tmp_path / "source.txt"
    original = "The ART appears here."
    source.write_text(original, encoding="utf-8")
    profile_path = _write_profile(tmp_path / "reader.speech.toml")
    profile = SimpleNamespace(
        schema="ssmdconvert-speech-profile",
        version=1,
        derive_possessives=True,
        replacements={"ART": "art"},
    )
    occurrence = SimpleNamespace(
        section_id="document-0001",
        section_index=1,
        paragraph_index=1,
        context="The ART appears here.",
        pos="PROPN",
        proper_noun=True,
        lemma="ART",
    )
    candidate = SimpleNamespace(
        surface="ART",
        count=1,
        reasons=("all-caps",),
        section_ids=("document-0001",),
        existing_spoken_forms=("art",),
        profile_replacement="art",
        profile_shadowed=True,
        occurrences=(occurrence,),
    )
    calls: dict[str, Any] = {}
    effective = {"ART": "art", "ART's": "art's"}

    monkeypatch.setattr(speech_profiles.ssmdconvert, "load_speech_profile", lambda _path: profile)
    monkeypatch.setattr(
        speech_profiles.ssmdconvert,
        "effective_replacements",
        lambda _profile: effective,
    )
    monkeypatch.setattr(
        speech_profiles.ssmdconvert,
        "speech_profile_fingerprint",
        lambda _profile: "fingerprint",
    )

    def inventory(_source: Path, *, options: object) -> object:
        calls["options"] = options
        return SimpleNamespace(
            source=str(source),
            chapters=("document-0001",),
            candidates=(candidate,),
        )

    monkeypatch.setattr(speech_profiles.ssmdconvert, "inventory_speech", inventory)

    result = inventory_speech_replacements(
        SpeechInventoryRequest(
            source=source,
            speech_profile=profile_path,
            chapters="1",
            language="en-US",
            spacy="off",
            include_existing=True,
            max_contexts=3,
        )
    )

    options = calls["options"]
    assert options.chapters == "1"
    assert options.language == "en-US"
    assert options.spacy == "off"
    assert dict(options.pronunciations) == effective
    assert options.include_existing is True
    assert options.max_contexts == 3
    assert result.schema == "readio.speech-inventory.v1"
    assert result.source == source.resolve()
    assert result.chapters == ("document-0001",)
    assert result.profile is not None
    assert result.profile.path == profile_path.resolve()
    assert len(result.candidates) == 1
    normalized = result.candidates[0]
    assert normalized.profile_replacement == "art"
    assert normalized.profile_shadowed is True
    assert normalized.existing_spoken_forms == ("art",)
    assert normalized.reasons == ("all-caps",)
    assert normalized.occurrences[0].context == occurrence.context
    assert normalized.occurrences[0].pos == "PROPN"
    assert normalized.occurrences[0].proper_noun is True
    assert normalized.occurrences[0].lemma == "ART"
    assert source.read_text(encoding="utf-8") == original


def test_inventory_reports_missing_source(tmp_path: Path) -> None:
    with pytest.raises(ReadioError, match="inventory source not found"):
        inventory_speech_replacements(SpeechInventoryRequest(source=tmp_path / "missing.txt"))
