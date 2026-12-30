"""VoiceRender public API adapter for SSMD bundle workspaces."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Literal, cast

import voicerender  # type: ignore[import-not-found]

from readio.api.types import VoiceRenderRequest
from readio.errors import ReadioStageError, WorkflowCancelledError
from readio.workspace import WorkspaceRef

EventCallback = Callable[[Any], None] | None


def _emphasis_policy(value: str) -> Literal["reject", "defer-to-compose"]:
    if value not in ("reject", "defer-to-compose"):
        raise ValueError("emphasis_policy must be 'reject' or 'defer-to-compose'")
    return cast(Literal["reject", "defer-to-compose"], value)


def render_bundle(
    workspace: WorkspaceRef,
    request: VoiceRenderRequest,
    *,
    on_event: EventCallback = None,
) -> Any:
    result = voicerender.render_bundle(
        workspace.root,
        variant=request.variant,
        chapters=request.chapters,
        speech=request.speech,
        renderplan_root=request.renderplan_root,
        output_root=request.output_root,
        cache_dir=request.cache_dir,
        force=request.force,
        reset_stale=request.reset_stale_output,
        fail_fast=request.fail_fast,
        emphasis_policy=_emphasis_policy(request.emphasis_policy),
        on_progress=on_event,
    )
    _raise_if_render_failed(result, workspace=workspace, request=request)
    return result


def _value(source: Any, name: str, default: Any = None) -> Any:
    if isinstance(source, Mapping):
        return source.get(name, default)
    return getattr(source, name, default)


def _diagnostic_details(source: Any) -> dict[str, object]:
    fields = (
        ("specialist_code", "error_code"),
        ("specialist_error_type", "error_type"),
        ("specialist_error_message", "error_message"),
        ("error_engine", "error_engine"),
        ("error_segment_number", "error_segment_number"),
        ("error_segment_id", "error_segment_id"),
        ("error_stage", "error_stage"),
        ("error_root_cause_type", "error_root_cause_type"),
        ("error_root_cause_message", "error_root_cause_message"),
        ("render_diagnostics", "render_diagnostics"),
    )
    details: dict[str, object] = {}
    for key, field in fields:
        value = _value(source, field)
        if value is not None:
            details[key] = str(value) if key == "render_diagnostics" else value
    return details


def _render_selector(chapter: Any, segment: Any) -> str | None:
    chapter_value = _value(chapter, "source_number")
    if chapter_value is None:
        chapter_value = _value(chapter, "id")
    parts = []
    if chapter_value is not None:
        parts.append(f"chapter {chapter_value}")
    if segment is not None:
        parts.append(f"speech {segment}")
    return ", ".join(parts) or None


def _raise_if_render_failed(
    result: Any,
    *,
    workspace: WorkspaceRef,
    request: VoiceRenderRequest,
) -> None:
    exit_code = _value(result, "exit_code")
    if exit_code is None or exit_code == 0:
        return

    kind = _value(result, "kind")
    value = _value(result, "value")
    selector = None
    if kind == "book":
        outcomes = _value(value, "outcomes", ()) or ()
        failed = tuple(outcome for outcome in outcomes if _value(outcome, "status") == "failed")
        primary = failed[0] if failed else value
        details = _diagnostic_details(primary)
        replan_chapters: list[int] = []
        for outcome in failed:
            source_number = _value(outcome, "source_number")
            if (
                _value(outcome, "error_code") == "preflight.replan"
                and isinstance(source_number, int)
                and not isinstance(source_number, bool)
            ):
                replan_chapters.append(source_number)
        if replan_chapters:
            details["replan_chapters"] = tuple(replan_chapters)
        for key, field in (("failed_chapters", "failed"), ("partial_chapters", "partial_chapters")):
            aggregate = _value(value, field)
            if aggregate is not None:
                details[key] = aggregate
        if failed:
            chapter = failed[0]
            for key, field in (
                ("chapter_id", "id"),
                ("chapter_source_number", "source_number"),
                ("chapter_status", "status"),
                ("rendered", "rendered"),
                ("reused", "reused"),
                ("available_speech", "available_speech"),
            ):
                field_value = _value(chapter, field)
                if field_value is not None:
                    details[key] = field_value
            selector = _render_selector(chapter, _value(chapter, "error_segment_number"))
    else:
        primary = value
        details = _diagnostic_details(primary)
        status = _value(primary, "status")
        if status is not None:
            details["status"] = status
        selector = _render_selector(None, _value(primary, "error_segment_number"))

    error_message = _value(primary, "error_message") or _value(value, "error_message")
    if not isinstance(error_message, str) or not error_message:
        error_message = f"VoiceRender returned a failed render result (exit code {exit_code})."
    cause = RuntimeError(error_message)
    raise ReadioStageError(
        "render",
        error_message,
        package="voicerender",
        workspace=workspace.root,
        variant=request.variant,
        selector=selector,
        cause=cause,
        details=details,
    )


def inspect_bundle_render(
    workspace: WorkspaceRef,
    request: VoiceRenderRequest,
) -> Any:
    """Inspect requested persisted render occurrences through VoiceRender."""
    return voicerender.inspect_bundle_render(
        workspace.root,
        variant=request.variant,
        chapters=request.chapters,
        speech=request.speech,
        renderplan_root=request.renderplan_root,
        output_root=request.output_root,
    )


def preflight_render_plan(plan: Any, *, output: Any = None, **options: Any) -> Any:
    """Preflight an in-memory RenderPlan through VoiceRender's canonical engine path."""
    return voicerender.preflight_render_plan(plan, output=output, **options)


def discover_lexicons(
    *,
    engine: str,
    language: str | None = None,
    target: str | None = None,
    offline: bool = False,
    refresh: bool = False,
    preference: str = "auto",
) -> Any:
    """Discover named pronunciation sources through VoiceRender's public API."""
    return voicerender.discover_lexicons(
        engine=engine,
        language=language,
        target=target,
        offline=offline,
        refresh=refresh,
        preference=preference,
    )


def inspect_lexicon(
    selector: str,
    *,
    engine: str,
    language: str | None = None,
    target: str | None = None,
    offline: bool = False,
    refresh: bool = False,
    preference: str = "auto",
) -> Any:
    """Inspect one named pronunciation source through VoiceRender's public API."""
    return voicerender.inspect_lexicon(
        selector,
        engine=engine,
        language=language,
        target=target,
        offline=offline,
        refresh=refresh,
        preference=preference,
    )


def inspect_g2lex_file(path: str | Path, *, engine: str) -> Any:
    """Inspect a local G2Lex manifest through VoiceRender's public API."""
    return voicerender.inspect_g2lex_file(path, engine=engine)


def inspect_pronunciation_stack(binding: Mapping[str, Any], *, language: str) -> Any:
    """Inspect an engine-confirmed pronunciation stack through VoiceRender."""
    return voicerender.inspect_pronunciation_stack(binding, language=language)


def resolve_pronunciation_options(
    *,
    engine: str,
    language: str,
    target: str | None = None,
    options: Mapping[str, Any] | None = None,
    lexicons: Any = None,
    g2lex_files: Any = None,
    lexicon_data_policy: str | None = None,
) -> dict[str, Any]:
    """Canonicalize dedicated and generic pronunciation options in VoiceRender."""
    return voicerender.resolve_pronunciation_options(
        engine=engine,
        language=language,
        target=target,
        options=options,
        lexicons=lexicons,
        g2lex_files=g2lex_files,
        lexicon_data_policy=lexicon_data_policy,
    )


def render_renderplan_memory(plan: Any, **options: Any) -> Any:
    """Render selected RenderPlan occurrences without persisting their audio."""
    return voicerender.render_renderplan_memory(plan, **options)


def set_profile_role(profile: Any, role: str, **options: Any) -> Any:
    """Derive an in-memory RenderProfile role through VoiceRender's public API."""
    return voicerender.set_profile_role(profile, role, **options)


def save_render_profile(profile: Any, path: str | Path) -> Path:
    """Save an effective RenderProfile through VoiceRender's public API."""
    return voicerender.save_render_profile(profile, path)


def create_render_profile(**options: Any) -> Any:
    """Create an in-memory RenderProfile through VoiceRender's public API."""
    return voicerender.create_render_profile(**options)


def load_render_profile(profile: Any) -> Any:
    """Load or validate an existing in-memory RenderProfile through VoiceRender."""
    return voicerender.load_render_profile(profile)


def unwrap_workflow_cancellation(error: Exception) -> Exception | None:
    """Unwrap VoiceRender's public callback wrapper only for Readio cancellation."""
    if isinstance(error, voicerender.RenderEventCallbackError):
        cause = error.__cause__

        if isinstance(cause, WorkflowCancelledError):
            return cause
    return None
