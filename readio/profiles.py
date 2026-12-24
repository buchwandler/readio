"""RenderProfile lifecycle and role operations delegated to VoiceRender."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import fields, is_dataclass
from enum import Enum
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, cast

import voicerender  # type: ignore[import-not-found]

from readio.errors import ReadioError

if TYPE_CHECKING:
    from readio.api.types import VoiceProfileInspection

from ._outputs import save_specialist_file


def _persist_profile(
    profile: voicerender.RenderProfile, path: str | Path, *, force: bool = False
) -> Path:
    return save_specialist_file(
        path,
        lambda destination: voicerender.save_render_profile(profile, destination),
        force=force,
    )


def _binding_source(
    *,
    voicefolio_ref: str | None = None,
    reference_wav: str | Path | None = None,
    prepared_voice: str | Path | None = None,
    voice_source: str | Path | dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    choices = (voicefolio_ref, reference_wav, prepared_voice, voice_source)
    if sum(item is not None for item in choices) > 1:
        raise ValueError("voice source options are mutually exclusive")
    if voicefolio_ref is not None:
        return voicerender.managed_reference_source(voicefolio_ref)
    if reference_wav is not None:
        return voicerender.local_reference_source(reference_wav)
    if prepared_voice is not None:
        path = Path(prepared_voice).expanduser()
        return voicerender.local_prepared_voice_source(path, format=path.suffix.lstrip("."))
    if isinstance(voice_source, (str, Path)):
        return dict(voicerender.load_voice_source(voice_source))
    return voice_source


def _resolved_profile_options(
    *,
    engine: str,
    target: str,
    language: str,
    options: Mapping[str, Any] | None,
    lexicons: Sequence[str] | None,
    g2lex_files: Sequence[object] | None,
    lexicon_data_policy: str | None,
) -> dict[str, Any]:
    selected = dict(options or {})
    pronunciation_keys = {"lexicons", "g2lex_files", "lexicon_data_policy"}
    if (
        lexicons is None
        and g2lex_files is None
        and lexicon_data_policy is None
        and not pronunciation_keys.intersection(selected)
    ):
        return selected
    return voicerender.resolve_pronunciation_options(
        engine=engine,
        target=target,
        language=language,
        options=selected,
        lexicons=lexicons,
        g2lex_files=g2lex_files,
        lexicon_data_policy=lexicon_data_policy,
    )


def create_profile(
    *,
    engine: str,
    target: str,
    language: str,
    role: str = "narrator",
    voice: str | None = None,
    voicefolio_ref: str | None = None,
    reference_wav: str | Path | None = None,
    prepared_voice: str | Path | None = None,
    voice_source: str | Path | dict[str, Any] | None = None,
    speaker: str | int | None = None,
    options: dict[str, Any] | None = None,
    lexicons: Sequence[str] | None = None,
    g2lex_files: Sequence[object] | None = None,
    lexicon_data_policy: str | None = None,
    offline: bool = False,
    refresh: bool = False,
    output: str | Path,
    force: bool = False,
) -> object:
    source = _binding_source(
        voicefolio_ref=voicefolio_ref,
        reference_wav=reference_wav,
        prepared_voice=prepared_voice,
        voice_source=voice_source,
    )
    resolved_options = _resolved_profile_options(
        engine=engine,
        target=target,
        language=language,
        options=options,
        lexicons=lexicons,
        g2lex_files=g2lex_files,
        lexicon_data_policy=lexicon_data_policy,
    )
    profile = voicerender.create_render_profile(
        engine=engine,
        target_id=target,
        language=language,
        role=role,
        voice=voice,
        speaker=speaker,
        voice_source=source,
        options=resolved_options,
        offline=offline,
        refresh=refresh,
    )
    _persist_profile(profile, output, force=force)
    return profile


def load_profile(profile: str | Path) -> object:
    return voicerender.load_render_profile(profile)


def validate_profile(profile: str | Path) -> object:
    return voicerender.validate_render_profile(profile)


def _normalize_binding_value(value: Any) -> Any:
    if isinstance(value, Enum):
        return _normalize_binding_value(value.value)
    if isinstance(value, Path):
        return value.as_posix()
    if isinstance(value, Mapping):
        return MappingProxyType(
            {str(key): _normalize_binding_value(item) for key, item in value.items()}
        )
    if isinstance(value, (tuple, list)):
        return tuple(_normalize_binding_value(item) for item in value)
    if is_dataclass(value) and not isinstance(value, type):
        return MappingProxyType(
            {
                item.name: _normalize_binding_value(getattr(value, item.name))
                for item in fields(value)
            }
        )
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def inspect_voice_profile(path: str | Path) -> VoiceProfileInspection:
    """Load, validate, and normalize a VoiceRender RenderProfile."""
    from readio.api.types import VoiceProfileInspection, VoiceProfileRoleInfo

    supplied = Path(path).expanduser()
    try:
        resolved = supplied.resolve(strict=True)
    except FileNotFoundError:
        raise ReadioError(f"Voice Profile not found: {supplied}") from None
    except OSError as error:
        raise ReadioError(f"Cannot resolve Voice Profile {supplied}: {error}") from None
    if not resolved.is_file():
        raise ReadioError(f"Voice Profile is not a file: {resolved}")

    try:
        profile = cast(Any, validate_profile(resolved))
        roles = profile.roles
        if not isinstance(roles, Mapping):
            raise TypeError("RenderProfile roles are not a mapping")
        role_infos = []
        for role, role_profile in roles.items():
            binding = role_profile.binding
            if not isinstance(binding, Mapping):
                raise TypeError(f"RenderProfile role {role!r} has an invalid binding")
            engine = binding.get("engine")
            target = binding.get("target_id", binding.get("target"))
            language = role_profile.language
            if not isinstance(engine, str) or not engine:
                raise ValueError(f"RenderProfile role {role!r} has no engine")
            if not isinstance(target, str) or not target:
                raise ValueError(f"RenderProfile role {role!r} has no target")
            if not isinstance(language, str) or not language:
                raise ValueError(f"RenderProfile role {role!r} has no language")
            options = binding.get("engine_options", binding.get("options", {}))
            if not isinstance(options, Mapping):
                raise TypeError(f"RenderProfile role {role!r} has invalid engine options")
            role_infos.append(
                VoiceProfileRoleInfo(
                    role=role,
                    engine=engine,
                    target=target,
                    language=language,
                    voice=binding.get("voice"),
                    speaker=binding.get("speaker"),
                    options=_normalize_binding_value(options),
                    binding_details=_normalize_binding_value(binding),
                )
            )
        default_role = profile.default_role
        if not isinstance(default_role, str) or not default_role:
            raise ValueError("RenderProfile has no default role")
        profile_id = getattr(profile, "profile_id", None)
        if profile_id is not None and not isinstance(profile_id, str):
            profile_id = str(profile_id)
        return VoiceProfileInspection(
            path=resolved,
            profile_id=profile_id,
            default_role=default_role,
            roles=tuple(role_infos),
        )
    except Exception as error:  # noqa: BLE001 - normalize VoiceRender failures at the public API boundary
        raise ReadioError(f"Cannot inspect Voice Profile {resolved}: {error}") from None


def refresh_profile(
    profile: str | Path,
    *,
    output: str | Path | None = None,
    force: bool = False,
) -> object:
    refreshed = voicerender.refresh_render_profile(profile)
    if output is not None:
        _persist_profile(refreshed, output, force=force)
    return refreshed


def list_profile_roles(profile: str | Path) -> object:
    return voicerender.list_profile_roles(profile)


def set_profile_role(
    profile: str | Path,
    role: str,
    *,
    engine: str,
    target: str,
    language: str,
    voice: str | None = None,
    voicefolio_ref: str | None = None,
    reference_wav: str | Path | None = None,
    prepared_voice: str | Path | None = None,
    voice_source: str | Path | dict[str, Any] | None = None,
    speaker: str | int | None = None,
    options: dict[str, Any] | None = None,
    lexicons: Sequence[str] | None = None,
    g2lex_files: Sequence[object] | None = None,
    lexicon_data_policy: str | None = None,
    offline: bool = False,
    refresh: bool = False,
    make_default: bool = False,
    output: str | Path | None = None,
    in_place: bool = False,
) -> object:
    if (output is None) == (not in_place):
        raise ValueError("exactly one of output or in_place is required")
    source = _binding_source(
        voicefolio_ref=voicefolio_ref,
        reference_wav=reference_wav,
        prepared_voice=prepared_voice,
        voice_source=voice_source,
    )
    resolved_options = _resolved_profile_options(
        engine=engine,
        target=target,
        language=language,
        options=options,
        lexicons=lexicons,
        g2lex_files=g2lex_files,
        lexicon_data_policy=lexicon_data_policy,
    )
    updated = voicerender.set_profile_role(
        profile,
        role,
        engine=engine,
        target_id=target,
        language=language,
        voice=voice,
        speaker=speaker,
        voice_source=source,
        options=resolved_options,
        offline=offline,
        refresh=refresh,
        make_default=make_default,
    )
    destination = Path(profile).expanduser() if in_place else Path(output).expanduser()  # type: ignore[arg-type]
    if in_place:
        voicerender.save_render_profile(updated, destination)
    else:
        _persist_profile(updated, destination)
    return updated


def remove_profile_role(
    profile: str | Path,
    role: str,
    *,
    output: str | Path | None = None,
    in_place: bool = False,
    new_default_role: str | None = None,
) -> object:
    if (output is None) == (not in_place):
        raise ValueError("exactly one of output or in_place is required")
    updated = voicerender.remove_profile_role(
        profile,
        role,
        new_default_role=new_default_role,
    )
    destination = Path(profile).expanduser() if in_place else Path(output).expanduser()  # type: ignore[arg-type]
    if in_place:
        voicerender.save_render_profile(updated, destination)
    else:
        _persist_profile(updated, destination)
    return updated


def set_default_profile_role(
    profile: str | Path,
    role: str,
    *,
    output: str | Path | None = None,
    in_place: bool = False,
) -> object:
    if (output is None) == (not in_place):
        raise ValueError("exactly one of output or in_place is required")
    updated = voicerender.set_default_profile_role(profile, role)
    destination = Path(profile).expanduser() if in_place else Path(output).expanduser()  # type: ignore[arg-type]
    if in_place:
        voicerender.save_render_profile(updated, destination)
    else:
        _persist_profile(updated, destination)
    return updated


__all__ = [
    "create_profile",
    "inspect_voice_profile",
    "list_profile_roles",
    "load_profile",
    "refresh_profile",
    "remove_profile_role",
    "set_default_profile_role",
    "set_profile_role",
    "validate_profile",
]
