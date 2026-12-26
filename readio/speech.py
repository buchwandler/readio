"""Semantic, in-memory speech workflows built from Readio's specialist APIs."""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import numpy as np

if TYPE_CHECKING:
    from readio.api.types import CancellationToken, SpeakRequest, SpeakResult
from readio.errors import (
    WorkflowReplanError,
    WorkflowResolutionError,
    WorkflowStageError,
    WorkflowStateError,
)
from readio.playback import play_audio
from readio.voice_selector import VoiceSelector, parse_voice_selector

MAX_SPEAK_REPLANS = 8
WorkflowProgressHandler = Callable[[Any], None] | None


def _code(error: Exception) -> str | None:
    value = getattr(error, "code", None)
    return value if isinstance(value, str) else None


_SPACY_REQUIRED_TOKEN_FIELDS = frozenset({"pos", "tag", "morph"})
_SPACY_MODEL_TIERS = ("sm", "md", "lg", "trf")


@dataclass(frozen=True, slots=True)
class SpeechPlanningRequirements:
    language: str
    token_fields: tuple[str, ...]
    requires_spacy: bool
    spacy_model: str | None
    spacy_tier: str | None
    recommended_spacy_tier: str | None
    recommended_spacy_model: str | None


def _speech_planning_requirements(
    profile: Any, requested_tier: str | None = None
) -> SpeechPlanningRequirements:
    role_profile = profile.roles[profile.default_role]
    token_fields = tuple(sorted(set(role_profile.requirements.token_fields)))
    requires_spacy = bool(_SPACY_REQUIRED_TOKEN_FIELDS.intersection(token_fields))
    spacy_model = None
    spacy_tier = None
    recommended_spacy_tier = None
    recommended_spacy_model = None
    if requires_spacy:
        from readio.spacy_resources import list_spacy_models

        models = sorted(
            list_spacy_models(role_profile.language),
            key=lambda model: _SPACY_MODEL_TIERS.index(model.tier),
        )
        if requested_tier is None:
            selected = next((model for model in models if model.installed), None)
            recommended = selected or models[0]
        else:
            selected = next((model for model in models if model.tier == requested_tier), None)
            if selected is None:
                raise ValueError(f"unsupported spaCy model tier: {requested_tier}")
            recommended = selected
            if not selected.installed:
                selected = None
        if selected is not None:
            spacy_model = selected.model
            spacy_tier = selected.tier
        recommended_spacy_tier = recommended.tier
        recommended_spacy_model = recommended.model
    return SpeechPlanningRequirements(
        language=role_profile.language,
        token_fields=token_fields,
        requires_spacy=requires_spacy,
        spacy_model=spacy_model,
        spacy_tier=spacy_tier,
        recommended_spacy_tier=recommended_spacy_tier,
        recommended_spacy_model=recommended_spacy_model,
    )


def _speech_linguistics_error(
    planning: SpeechPlanningRequirements, *, cause: Exception | None = None
) -> WorkflowResolutionError:
    required_fields = ", ".join(planning.token_fields)
    return WorkflowResolutionError(
        "The selected speech profile requires linguistic annotations for token fields "
        f"{required_fields}, but no compatible local spaCy model is installed for {planning.language}.",
        code="speech_linguistics_required",
        cause=cause,
        details={
            "language": planning.language,
            "required_token_fields": list(planning.token_fields),
            "spacy_required": True,
            "recommended_spacy_tier": planning.recommended_spacy_tier,
            "recommended_spacy_model": planning.recommended_spacy_model,
        },
        recoverable=True,
        suggested_action="install_spacy_model",
    )


def _resolve_engine_options(
    request: SpeakRequest,
    *,
    engine: str,
    target: str,
    language: str,
    options: Mapping[str, Any],
) -> dict[str, Any]:
    pronunciation_keys = {"lexicons", "g2lex_files", "lexicon_data_policy"}
    if not request.pronunciation.specified and not pronunciation_keys.intersection(options):
        return dict(options)

    from readio.integrations import voicerender as voicerender_integration

    try:
        return voicerender_integration.resolve_pronunciation_options(
            engine=engine,
            target=target,
            language=language,
            options=options,
            lexicons=request.pronunciation.lexicons,
            g2lex_files=request.pronunciation.g2lex_files,
            lexicon_data_policy=request.pronunciation.lexicon_data_policy,
        )
    except Exception as error:
        raise WorkflowResolutionError(
            f"cannot resolve pronunciation options for {engine!r}:{target!r}: {error}",
            code=_code(error) or "pronunciation_resolution_failed",
            cause=error,
            details={"engine": engine, "target": target, "language": language},
        ) from error


def _profile_for_request(request: SpeakRequest) -> Any:

    from readio.integrations import voicerender as voicerender_integration

    has_direct_voice = any(
        value is not None for value in (request.engine, request.target, request.voice)
    )
    if request.profile is not None:
        if has_direct_voice:
            raise WorkflowResolutionError(
                "profile is mutually exclusive with direct engine, target, and voice arguments"
            )
        try:
            profile = voicerender_integration.load_render_profile(request.profile)
        except Exception as error:
            raise WorkflowResolutionError(
                f"cannot load RenderProfile {request.profile}: {error}", cause=error
            ) from error
        pronunciation_keys = {"lexicons", "g2lex_files", "lexicon_data_policy"}
        has_pronunciation_override = request.pronunciation.specified or bool(
            pronunciation_keys.intersection(request.engine_options)
        )
        if has_pronunciation_override and request.role is None and len(profile.roles) > 1:
            raise WorkflowResolutionError(
                "pronunciation overrides on a multi-role RenderProfile require an explicit role"
            )
        role_name = request.role or profile.default_role
        if role_name not in profile.roles:
            raise WorkflowResolutionError(
                f"RenderProfile has no role {role_name!r}",
                details={"profile": str(request.profile), "role": role_name},
            )
        role_profile = profile.roles[role_name]
        binding = role_profile.binding
        if not isinstance(binding, Mapping):
            raise WorkflowResolutionError(
                f"RenderProfile role {role_name!r} has an invalid binding"
            )
        engine = binding.get("engine", binding.get("renderer"))
        target = binding.get("target_id", binding.get("target"))
        language = request.language or role_profile.language
        base_options = binding.get("engine_options", binding.get("options", {}))
        if not isinstance(base_options, Mapping):
            raise WorkflowResolutionError(
                f"RenderProfile role {role_name!r} has invalid engine options"
            )
        options = dict(base_options)
        options.update(request.engine_options)
        for key, selected in (
            ("lexicons", request.pronunciation.lexicons),
            ("g2lex_files", request.pronunciation.g2lex_files),
            ("lexicon_data_policy", request.pronunciation.lexicon_data_policy),
        ):
            if selected is not None and key not in request.engine_options:
                options.pop(key, None)
        if request.pronunciation.specified or {
            "lexicons",
            "g2lex_files",
            "lexicon_data_policy",
        }.intersection(options):
            if not isinstance(engine, str) or not isinstance(target, str):
                raise WorkflowResolutionError(
                    f"RenderProfile role {role_name!r} has no engine or target for pronunciation"
                )
            options = _resolve_engine_options(
                request,
                engine=engine,
                target=target,
                language=language,
                options=options,
            )

        speaker = request.speaker if request.speaker is not None else binding.get("speaker")
        changed = (
            role_name != profile.default_role
            or language != role_profile.language
            or request.speaker is not None
            or bool(request.engine_options)
            or request.pronunciation.specified
        )
        if not changed:
            return profile
        if not isinstance(engine, str) or not isinstance(target, str):
            raise WorkflowResolutionError(
                f"RenderProfile role {role_name!r} has no engine or target"
            )
        try:
            return voicerender_integration.set_profile_role(
                profile,
                role_name,
                engine=engine,
                target_id=target,
                language=language,
                voice=binding.get("voice"),
                speaker=speaker,
                voice_source=binding.get("voice_source"),
                options=options,
                offline=request.offline,
                refresh=request.refresh,
                make_default=role_name != profile.default_role,
            )
        except Exception as error:
            raise WorkflowResolutionError(
                f"cannot derive RenderProfile role {role_name!r}: {error}",
                cause=error,
                details={"profile": str(request.profile), "role": role_name},
            ) from error

    selector = parse_voice_selector(request.voice)
    engine = request.engine or selector.engine
    target_id = request.target or selector.target_id
    if not engine or not target_id:
        raise WorkflowResolutionError(
            "direct voice speech requires an engine and target, or a fully qualified voice selector"
        )
    language = request.language or "en-US"
    resolved_options = _resolve_engine_options(
        request,
        engine=engine,
        target=target_id,
        language=language,
        options=dict(request.engine_options),
    )
    try:
        return voicerender_integration.create_render_profile(
            engine=engine,
            target_id=target_id,
            language=language,
            role=request.role or "narrator",
            voice=selector.voice,
            speaker=request.speaker,
            options=resolved_options,
            offline=request.offline,
            refresh=request.refresh,
        )
    except Exception as error:
        raise WorkflowResolutionError(
            f"cannot create an in-memory RenderProfile: {error}",
            cause=error,
            details={"engine": engine, "target": target_id, "voice": selector.voice},
        ) from error


def _profile_id(profile: Any) -> str:
    profile_id = getattr(profile, "profile_id", None)
    if isinstance(profile_id, str) and profile_id:
        return profile_id
    return profile.computed_id()


def _plan_id(plan: Any) -> str:
    plan_id = getattr(plan, "plan_id", None)
    return plan_id if isinstance(plan_id, str) and plan_id else plan.computed_id()


def _preflight_check_details(item: Any) -> Any:
    to_dict = getattr(item, "to_dict", None)
    if callable(to_dict):
        value = to_dict()
        if isinstance(value, Mapping):
            return {str(key): item_value for key, item_value in value.items()}
    if isinstance(item, Mapping):
        return dict(item)
    fields = (
        "status",
        "segment_number",
        "segment_id",
        "metric",
        "measured",
        "maximum",
        "source",
        "detail",
    )
    return {name: getattr(item, name) for name in fields if hasattr(item, name)}


def _preflight_details(report: Any) -> dict[str, object]:
    to_dict = getattr(report, "to_dict", None)
    if callable(to_dict):
        value = to_dict()
        if isinstance(value, Mapping):
            return {str(key): item for key, item in value.items()}
    requests = tuple(
        item.to_dict() if callable(getattr(item, "to_dict", None)) else item
        for item in getattr(report, "replan", ())
    )
    checks = tuple(_preflight_check_details(item) for item in getattr(report, "checks", ()))
    return {"status": getattr(report, "status", None), "replan": requests, "checks": checks}


def _replan_summary(report: Any) -> tuple[str, ...]:
    summaries: list[str] = []
    for item in getattr(report, "replan", ()):
        number = getattr(item, "segment_number", "?")
        segment_id = getattr(item, "segment_id", "unknown")
        metric = getattr(item, "metric", None) or "measurement"
        measured = getattr(item, "measured", None)
        maximum = getattr(item, "maximum", None)
        summaries.append(f"speech {number} ({segment_id}): {metric} {measured} exceeds {maximum}")
    return tuple(summaries)


def _check_field(item: Any, name: str, default: Any = None) -> Any:
    if isinstance(item, Mapping):
        return item.get(name, default)
    return getattr(item, name, default)


def _check_selector(item: Any) -> str | None:
    number = _check_field(item, "segment_number")
    segment_id = _check_field(item, "segment_id")
    if number is None and segment_id is None:
        return None
    if number is None:
        return f"speech ({segment_id})"
    if segment_id is None:
        return f"speech {number}"
    return f"speech {number} ({segment_id})"


def _check_summary(report: Any) -> tuple[str, ...]:
    summaries: list[str] = []
    for item in getattr(report, "checks", ()):
        if _check_field(item, "status") == "ok":
            continue
        identity = _check_selector(item)
        parts: list[str] = []
        detail = _check_field(item, "detail")
        if detail:
            parts.append(str(detail))
        metric = _check_field(item, "metric")
        measured = _check_field(item, "measured")
        maximum = _check_field(item, "maximum")
        if measured is not None or maximum is not None:
            metric_name = str(metric) if metric and metric != "unknown" else None
            if measured is not None and maximum is not None:
                value = f"{measured}/{maximum}"
            elif measured is not None:
                value = str(measured)
            else:
                value = f"maximum={maximum}"
            parts.append(f"{metric_name}={value}" if metric_name else value)
        source = _check_field(item, "source")
        if source:
            parts.append(f"source={source}")
        summary = "; ".join(parts)
        summaries.append(f"{identity}: {summary}" if identity and summary else identity or summary)
    return tuple(summaries)


def _diagnostic_message(item: Any) -> str:
    message = getattr(item, "message", None)
    return message if isinstance(message, str) else str(item)


def _word_timing(item: Any) -> Mapping[str, object]:
    if isinstance(item, Mapping):
        return dict(item)
    to_dict = getattr(item, "to_dict", None)
    if callable(to_dict):
        value = to_dict()
        if isinstance(value, Mapping):
            return dict(value)
    return {
        name: getattr(item, name)
        for name in ("text", "char_start", "char_end", "start_sample", "end_sample")
        if hasattr(item, name)
    }


def _raise_if_cancelled(cancellation: CancellationToken | None) -> None:
    if cancellation is not None:
        cancellation.raise_if_cancelled()


def speak_request(
    request: SpeakRequest,
    *,
    on_progress: WorkflowProgressHandler = None,
    cancellation: CancellationToken | None = None,
) -> SpeakResult:
    """Run UtterPlan, VoiceRender, and AudioCompose entirely in memory."""
    from readio.api.types import AudioBuffer, SpeakResult
    from readio.integrations import audiocompose as audiocompose_integration
    from readio.integrations import utterplan as utterplan_integration
    from readio.integrations import voicerender as voicerender_integration
    from readio.progress import normalize_workflow_progress

    started = time.perf_counter()
    compile_progress = normalize_workflow_progress("compile", "utterplan", on_progress)
    _raise_if_cancelled(cancellation)
    try:
        profile = _profile_for_request(request)
    except WorkflowResolutionError:
        raise
    except Exception as error:
        raise WorkflowResolutionError(
            f"cannot resolve a RenderProfile: {error}", cause=error
        ) from error
    _raise_if_cancelled(cancellation)
    planning = _speech_planning_requirements(profile, request.spacy_model_size)
    language = planning.language
    if planning.requires_spacy and planning.spacy_model is None:
        raise _speech_linguistics_error(planning)
    profile_id = _profile_id(profile)
    try:
        compiled = utterplan_integration.compile_document(
            request.text,
            input_format="plain",
            config=utterplan_integration.planner_config(
                language,
                spacy_model=planning.spacy_model,
                require_spacy=planning.requires_spacy,
            ),
            on_progress=compile_progress,
        )
    except Exception as error:
        if (
            planning.requires_spacy
            and planning.spacy_model is not None
            and isinstance(error, RuntimeError)
            and isinstance(error.__cause__, (OSError, ValueError))
        ):
            raise _speech_linguistics_error(planning, cause=error) from error
        raise WorkflowStageError(
            "compile",
            str(error),
            package="utterplan",
            details={"specialist_code": _code(error)},
            cause=error,
        ) from error
    flow_plan = compiled.plan
    _raise_if_cancelled(cancellation)
    try:
        render_plan = utterplan_integration.build_render_plan(flow_plan, profile)
    except Exception as error:
        raise WorkflowStageError(
            "render_plan",
            str(error),
            package="utterplan",
            variant=profile_id,
            details={"specialist_code": _code(error)},
            cause=error,
        ) from error

    _raise_if_cancelled(cancellation)
    seen_plan_ids: set[str] = set()
    replan_count = 0

    def refine_plan(preflight_report: Any, summary: tuple[str, ...]) -> None:
        nonlocal render_plan, replan_count
        details = _preflight_details(preflight_report)
        if replan_count >= MAX_SPEAK_REPLANS:
            raise WorkflowReplanError(
                f"VoiceRender requested more than {MAX_SPEAK_REPLANS} replans: "
                + ("; ".join(summary) or "no segment detail was supplied"),
                details={**details, "replan_count": replan_count},
            )
        _raise_if_cancelled(cancellation)
        current_plan_id = _plan_id(render_plan)
        try:
            refined_plan = utterplan_integration.build_render_plan(
                flow_plan,
                profile,
                previous_plan=render_plan,
                preflight=preflight_report,
            )
        except Exception as error:
            raise WorkflowStageError(
                "render_plan",
                str(error),
                package="utterplan",
                variant=profile_id,
                selector="; ".join(summary) or None,
                details={**details, "specialist_code": _code(error)},
                cause=error,
            ) from error
        _raise_if_cancelled(cancellation)
        refined_plan_id = _plan_id(refined_plan)
        if refined_plan_id == current_plan_id or refined_plan_id in seen_plan_ids:
            raise WorkflowReplanError(
                "UtterPlan replanning did not produce a new RenderPlan identity: "
                + ("; ".join(summary) or current_plan_id),
                details={
                    **details,
                    "previous_render_plan_id": current_plan_id,
                    "replanned_render_plan_id": refined_plan_id,
                },
            )
        render_plan = refined_plan
        replan_count += 1

    while True:
        while True:
            _raise_if_cancelled(cancellation)
            current_plan_id = _plan_id(render_plan)
            if current_plan_id in seen_plan_ids:
                raise WorkflowReplanError(
                    f"UtterPlan repeated RenderPlan identity {current_plan_id} during replanning",
                    details={"render_plan_id": current_plan_id},
                )
            seen_plan_ids.add(current_plan_id)
            try:
                preflight = voicerender_integration.preflight_render_plan(
                    render_plan,
                    output=None,
                    on_event=normalize_workflow_progress("render", "voicerender", on_progress),
                )
            except Exception as error:
                raise WorkflowStageError(
                    "preflight",
                    str(error),
                    package="voicerender",
                    variant=profile_id,
                    details={"specialist_code": _code(error)},
                    cause=error,
                ) from error

            _raise_if_cancelled(cancellation)
            status = getattr(preflight, "status", None)
            if status == "ok":
                break
            details = _preflight_details(preflight)
            summary = _replan_summary(preflight)
            if status == "reject":
                failures = _check_summary(preflight)
                first_check = next(
                    (
                        item
                        for item in getattr(preflight, "checks", ())
                        if _check_field(item, "status") != "ok"
                    ),
                    None,
                )
                message = (
                    "; ".join(failures) or "VoiceRender rejected the plan without a check detail"
                )
                cause = RuntimeError(message)
                selector = _check_selector(first_check) if first_check is not None else None
                error_details = {**details, "specialist_code": "voicerender.preflight.reject"}
                if first_check is not None:
                    error_details["first_failure"] = {
                        name: _check_field(first_check, name)
                        for name in ("source", "detail", "segment_number", "segment_id")
                    }
                raise WorkflowStageError(
                    "preflight",
                    message,
                    package="voicerender",
                    variant=profile_id,
                    selector=selector,
                    cause=cause,
                    details=error_details,
                ) from cause
            if status != "replan":
                raise WorkflowStateError(
                    f"VoiceRender returned an unknown preflight status {status!r}",
                    details=details,
                )
            refine_plan(preflight, summary)

        _raise_if_cancelled(cancellation)
        try:
            rendered = voicerender_integration.render_renderplan_memory(
                render_plan,
                preflight=preflight,
                on_event=normalize_workflow_progress("render", "voicerender", on_progress),
            )
        except Exception as error:
            raise WorkflowStageError(
                "render",
                str(error),
                package="voicerender",
                variant=profile_id,
                details={"specialist_code": _code(error)},
                cause=error,
            ) from error
        _raise_if_cancelled(cancellation)
        fresh_preflight = getattr(rendered, "fresh_preflight", None)
        if (
            getattr(rendered, "error_code", None) == "preflight.replan"
            and getattr(fresh_preflight, "status", None) == "replan"
        ):
            refine_plan(fresh_preflight, _replan_summary(fresh_preflight))
            continue
        if getattr(rendered, "error", None) is not None or not getattr(
            rendered, "selection_complete", False
        ):
            error_message = (
                getattr(rendered, "error", None) or "VoiceRender returned an incomplete selection"
            )
            segment_number = getattr(rendered, "error_segment_number", None)
            segment_id = getattr(rendered, "error_segment_id", None)
            selector = (
                f"speech {segment_number} ({segment_id})"
                if segment_number is not None or segment_id is not None
                else None
            )
            error_details = {
                "error": error_message,
                "error_code": getattr(rendered, "error_code", None),
                "error_segment_number": segment_number,
                "error_segment_id": segment_id,
                "error_engine": getattr(rendered, "error_engine", None),
                "error_type": getattr(rendered, "error_type", None),
                "error_diagnostic": getattr(rendered, "error_diagnostic", None),
                "fresh_preflight": _preflight_details(fresh_preflight)
                if fresh_preflight is not None
                else None,
            }
            cause = RuntimeError(str(error_message))
            raise WorkflowStageError(
                "render",
                str(error_message),
                package="voicerender",
                variant=profile_id,
                selector=selector,
                cause=cause,
                details={
                    **error_details,
                    "specialist_code": getattr(rendered, "error_code", None),
                },
            ) from cause
        break
    audio_buffers: dict[tuple[int, str], Any] = {}
    render_warnings = list(getattr(rendered, "warnings", ()))
    for occurrence in rendered.rendered:
        speech = occurrence.speech
        word_timings = tuple(_word_timing(item) for item in getattr(speech, "word_timings", ()))
        audio_buffers[(occurrence.number, occurrence.segment_id)] = (
            audiocompose_integration.rendered_audio_buffer(
                speech.audio,
                speech.sample_rate,
                word_timings=word_timings,
                metadata=getattr(speech, "metadata", {}),
            )
        )
        render_warnings.extend(getattr(speech, "warnings", ()))

    _raise_if_cancelled(cancellation)
    try:
        composed = audiocompose_integration.compose_renderplan_memory(
            render_plan,
            audio_buffers,
            on_progress=normalize_workflow_progress("compose", "audiocompose", on_progress),
        )
    except Exception as error:
        raise WorkflowStageError(
            "compose",
            str(error),
            package="audiocompose",
            variant=profile_id,
            details={"specialist_code": _code(error)},
            cause=error,
        ) from error

    _raise_if_cancelled(cancellation)
    diagnostics = tuple(getattr(compiled, "diagnostics", ()))
    warnings = tuple(
        dict.fromkeys(
            [
                *(_diagnostic_message(item) for item in diagnostics),
                *render_warnings,
                *getattr(composed, "warnings", ()),
            ]
        )
    )
    audio = np.asarray(composed.audio, dtype=np.float32)
    buffer = AudioBuffer(audio=audio, sample_rate=int(composed.sample_rate))
    return SpeakResult(
        audio=buffer,
        profile_id=profile_id,
        warnings=warnings,
        elapsed_seconds=time.perf_counter() - started,
    )


def _write_speech_wav(result: SpeakResult, output: str | Path) -> Path:
    return result.audio.write_wav(output)


def speak(
    request: SpeakRequest | str,
    *,
    voice: str | None = None,
    engine: str | None = None,
    target: str | None = None,
    language: str | None = None,
    speaker: str | int | None = None,
    offline: bool = False,
    refresh: bool = False,
    engine_options: Mapping[str, Any] | None = None,
    lexicons: Sequence[str] | None = None,
    g2lex_files: Sequence[object] | None = None,
    lexicon_data_policy: str | None = None,
    profile: str | Path | None = None,
    role: str | None = None,
    output: str | Path | None = None,
    no_play: bool = False,
    on_progress: WorkflowProgressHandler = None,
    cancellation: CancellationToken | None = None,
) -> SpeakResult:
    """Speak text semantically, while retaining the transitional function-call form."""
    from readio.api.types import PronunciationDataPolicy, PronunciationOptions, SpeakRequest

    if isinstance(request, str):
        request = SpeakRequest(
            text=request,
            profile=Path(profile) if profile is not None else None,
            role=role,
            voice=voice,
            engine=engine,
            target=target,
            language=language,
            speaker=speaker,
            engine_options=dict(engine_options or {}),
            offline=offline,
            refresh=refresh,
            pronunciation=PronunciationOptions(
                lexicons=cast(tuple[str, ...] | None, lexicons),
                g2lex_files=cast(tuple[object, ...] | None, g2lex_files),
                lexicon_data_policy=cast(PronunciationDataPolicy | None, lexicon_data_policy),
            ),
        )
    elif (
        any(
            value is not None
            for value in (
                voice,
                engine,
                target,
                language,
                speaker,
                profile,
                role,
                engine_options,
                lexicons,
                g2lex_files,
                lexicon_data_policy,
            )
        )
        or offline
        or refresh
    ):
        raise ValueError("pass either a SpeakRequest or direct speak options, not both")

    result = speak_request(request, on_progress=on_progress, cancellation=cancellation)
    if output is not None:
        _write_speech_wav(result, output)
    if not no_play:
        play_audio(result.audio.audio, result.audio.sample_rate)
    return result


__all__ = ["MAX_SPEAK_REPLANS", "VoiceSelector", "parse_voice_selector", "speak", "speak_request"]
