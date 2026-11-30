"""Speech Replacement Profile operations delegated to SSMDConvert."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

import ssmdconvert  # type: ignore[import-not-found]

from readio.errors import ReadioError

if TYPE_CHECKING:
    from readio.api.types import (
        SpeechInventoryRequest,
        SpeechInventoryResult,
        SpeechReplacementProfileInspection,
        SpeechReplacementProfileWriteRequest,
    )

_PROFILE_SCHEMA = "ssmdconvert-speech-profile"
_PROFILE_VERSION = 1


def _resolve_profile_path(path: str | Path) -> Path:
    supplied = Path(path).expanduser()
    try:
        resolved = supplied.resolve(strict=True)
    except FileNotFoundError:
        raise ReadioError(f"Speech Replacement Profile not found: {supplied}") from None
    except OSError as error:
        raise ReadioError(
            f"Cannot resolve Speech Replacement Profile {supplied}: {error}"
        ) from None
    if not resolved.is_file():
        raise ReadioError(f"Speech Replacement Profile is not a file: {resolved}")
    return resolved


def _inspection(path: Path, profile: Any) -> SpeechReplacementProfileInspection:
    from readio.api.types import SpeechReplacementProfileInspection

    try:
        effective = ssmdconvert.effective_replacements(profile)
        fingerprint = ssmdconvert.speech_profile_fingerprint(profile)
        return SpeechReplacementProfileInspection(
            path=path,
            schema=profile.schema,
            version=profile.version,
            derive_possessives=profile.derive_possessives,
            replacements=profile.replacements,
            effective_replacements=effective,
            fingerprint=fingerprint,
        )
    except Exception as error:  # noqa: BLE001 - normalize specialist failures at the public API boundary
        raise ReadioError(f"Cannot inspect Speech Replacement Profile {path}: {error}") from None


def inspect_speech_replacement_profile(
    path: str | Path,
) -> SpeechReplacementProfileInspection:
    """Load and normalize a specialist-owned Speech Replacement Profile."""
    resolved = _resolve_profile_path(path)
    try:
        profile = ssmdconvert.load_speech_profile(resolved)
    except Exception as error:  # noqa: BLE001 - normalize specialist failures at the public API boundary
        raise ReadioError(f"Cannot load Speech Replacement Profile {resolved}: {error}") from None
    return _inspection(resolved, profile)


def save_speech_replacement_profile(
    request: SpeechReplacementProfileWriteRequest,
) -> SpeechReplacementProfileInspection:
    """Validate and save a profile through SSMDConvert, then return its inspection."""
    destination = Path(request.path).expanduser()
    try:
        profile = ssmdconvert.SpeechReplacementProfile(
            schema=_PROFILE_SCHEMA,
            version=_PROFILE_VERSION,
            replacements=dict(request.replacements),
            derive_possessives=request.derive_possessives,
        )
        saved_path = ssmdconvert.save_speech_profile(profile, destination, force=request.replace)
    except Exception as error:  # noqa: BLE001 - normalize specialist failures at the public API boundary
        raise ReadioError(
            f"Cannot save Speech Replacement Profile {destination}: {error}"
        ) from None
    return inspect_speech_replacement_profile(saved_path)


def inventory_speech_replacements(
    request: SpeechInventoryRequest,
) -> SpeechInventoryResult:
    """Inventory speech candidates without modifying source content."""
    from readio.api.types import (
        SpeechInventoryCandidateInfo,
        SpeechInventoryOccurrenceInfo,
        SpeechInventoryResult,
    )

    source = Path(request.source).expanduser()
    try:
        resolved_source = source.resolve(strict=True)
    except FileNotFoundError:
        raise ReadioError(f"Speech inventory source not found: {source}") from None
    except OSError as error:
        raise ReadioError(f"Cannot resolve speech inventory source {source}: {error}") from None

    inspection = None
    pronunciations: Mapping[str, str] = {}
    if request.speech_profile is not None:
        profile_inspection = inspect_speech_replacement_profile(request.speech_profile)
        inspection = profile_inspection
        pronunciations = profile_inspection.effective_replacements
    try:
        options = ssmdconvert.SpeechInventoryOptions(
            chapters=request.chapters,
            language=request.language,
            spacy=request.spacy,
            pronunciations=pronunciations,
            include_existing=request.include_existing,
            max_contexts=request.max_contexts,
        )
        inventory = ssmdconvert.inventory_speech(resolved_source, options=options)
    except Exception as error:  # noqa: BLE001 - normalize specialist failures at the public API boundary
        raise ReadioError(f"Cannot inventory speech in {resolved_source}: {error}") from None

    candidates = tuple(
        SpeechInventoryCandidateInfo(
            surface=candidate.surface,
            count=candidate.count,
            reasons=candidate.reasons,
            section_ids=candidate.section_ids,
            existing_spoken_forms=candidate.existing_spoken_forms,
            profile_replacement=candidate.profile_replacement,
            profile_shadowed=candidate.profile_shadowed,
            occurrences=tuple(
                SpeechInventoryOccurrenceInfo(
                    section_id=occurrence.section_id,
                    section_index=occurrence.section_index,
                    paragraph_index=occurrence.paragraph_index,
                    context=occurrence.context,
                    pos=occurrence.pos,
                    proper_noun=occurrence.proper_noun,
                    lemma=occurrence.lemma,
                )
                for occurrence in candidate.occurrences
            ),
        )
        for candidate in inventory.candidates
    )
    return SpeechInventoryResult(
        source=resolved_source,
        chapters=inventory.chapters,
        candidates=candidates,
        profile=inspection,
    )


__all__ = [
    "inspect_speech_replacement_profile",
    "inventory_speech_replacements",
    "save_speech_replacement_profile",
]
