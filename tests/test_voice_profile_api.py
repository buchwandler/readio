from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from readio import profile_source, profiles, speech_profiles
from readio.api.service import Readio
from readio.api.types import (
    SpeechInventoryRequest,
    SpeechInventoryResult,
    SpeechReplacementProfileInspection,
    SpeechReplacementProfileWriteRequest,
    VoiceProfileInspection,
)
from readio.errors import ReadioError


def test_inspect_voice_profile_normalizes_bindings_and_keeps_role_order(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    profile_path = tmp_path / "cast.renderprofile.toml"
    profile_path.write_text("native profile", encoding="utf-8")
    narrator_binding = {
        "engine": "kokoro",
        "target_id": "v1.0",
        "voice": "af_heart",
        "speaker": None,
        "engine_options": {"speed": 0.9, "nested": {"sample": 1}},
        "voice_source": {"kind": "voicefolio", "value": "catalog:reader"},
    }
    guest_binding = {
        "engine": "piper",
        "target": "en_US-lessac-medium",
        "voice": None,
        "speaker": "guest-speaker",
        "options": {"length_scale": 1.1},
        "reference_audio": Path("guest.wav"),
    }
    profile = SimpleNamespace(
        profile_id="profile-123",
        default_role="narrator",
        roles={
            "narrator": SimpleNamespace(language="en-US", binding=narrator_binding),
            "guest": SimpleNamespace(language="en-US", binding=guest_binding),
        },
    )
    monkeypatch.setattr(profiles, "validate_profile", lambda path: profile)

    inspection = profiles.inspect_voice_profile(profile_path)

    assert inspection.path == profile_path.resolve()
    assert inspection.profile_id == "profile-123"
    assert inspection.default_role == "narrator"
    assert [role.role for role in inspection.roles] == ["narrator", "guest"]
    narrator = inspection.roles[0]
    assert narrator.engine == "kokoro"
    assert narrator.target == "v1.0"
    assert narrator.language == "en-US"
    assert narrator.voice == "af_heart"
    assert narrator.speaker is None
    assert narrator.options["speed"] == 0.9
    assert narrator.binding_details["voice_source"]["value"] == "catalog:reader"
    assert narrator.binding_details["engine_options"]["nested"]["sample"] == 1
    guest = inspection.roles[1]
    assert guest.target == "en_US-lessac-medium"
    assert guest.speaker == "guest-speaker"
    assert guest.binding_details["reference_audio"] == "guest.wav"
    with pytest.raises(TypeError):
        narrator.options["speed"] = 1.2  # type: ignore[index]
    with pytest.raises(TypeError):
        narrator.binding_details["voice_source"]["value"] = "changed"  # type: ignore[index]


def test_inspect_voice_profile_normalizes_missing_and_invalid_profiles(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with pytest.raises(ReadioError, match="Voice Profile not found"):
        profiles.inspect_voice_profile(tmp_path / "missing.toml")

    profile_path = tmp_path / "invalid.renderprofile.toml"
    profile_path.write_text("native profile", encoding="utf-8")
    invalid = SimpleNamespace(
        profile_id=None,
        default_role="narrator",
        roles={"narrator": SimpleNamespace(language="en-US", binding={"voice": "af_heart"})},
    )
    monkeypatch.setattr(profiles, "validate_profile", lambda _path: invalid)
    with pytest.raises(ReadioError, match="has no engine"):
        profiles.inspect_voice_profile(profile_path)


def test_readio_instance_methods_delegate_to_public_facades(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    service = Readio()
    source = tmp_path / "source.ssmd.md"
    request = SpeechInventoryRequest(source=source)
    inspection = SpeechReplacementProfileInspection(
        path=tmp_path / "speech.toml",
        schema="ssmdconvert-speech-profile",
        version=1,
        derive_possessives=True,
        replacements={},
        effective_replacements={},
        fingerprint="fingerprint",
    )
    inventory = SpeechInventoryResult(source=source, chapters=(), candidates=(), profile=None)
    voice_profile = VoiceProfileInspection(source, "id", "narrator", ())
    requirements = object()
    created = object()
    calls: list[str] = []

    monkeypatch.setattr(
        profile_source,
        "inspect_document_voice_requirements",
        lambda _source: calls.append("requirements") or requirements,
    )
    monkeypatch.setattr(
        profile_source,
        "create_document_profile",
        lambda _source, **_options: calls.append("create") or created,
    )
    monkeypatch.setattr(
        profiles, "inspect_voice_profile", lambda _path: calls.append("voice") or voice_profile
    )
    monkeypatch.setattr(
        speech_profiles,
        "inspect_speech_replacement_profile",
        lambda _path: calls.append("speech-inspect") or inspection,
    )
    monkeypatch.setattr(
        speech_profiles,
        "save_speech_replacement_profile",
        lambda _request: calls.append("speech-save") or inspection,
    )
    monkeypatch.setattr(
        speech_profiles,
        "inventory_speech_replacements",
        lambda _request: calls.append("inventory") or inventory,
    )

    assert service.inspect_document_voice_requirements(source) is requirements
    assert (
        service.create_document_profile(
            source,
            engine="kokoro",
            target="v1.0",
            language="en-US",
            output=tmp_path / "cast.toml",
        )
        is created
    )
    assert service.inspect_voice_profile(tmp_path / "cast.toml") is voice_profile
    assert service.inspect_speech_replacement_profile(tmp_path / "speech.toml") is inspection
    assert (
        service.save_speech_replacement_profile(
            SpeechReplacementProfileWriteRequest(tmp_path / "speech.toml", {})
        )
        is inspection
    )
    assert service.inventory_speech_replacements(request) is inventory
    assert calls == [
        "requirements",
        "create",
        "voice",
        "speech-inspect",
        "speech-save",
        "inventory",
    ]
