"""High-level Readio orchestration over native SSMD workspaces."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import replace
from pathlib import Path
from types import MappingProxyType
from typing import Any, cast

from readio.api.types import (
    BundleStatus,
    CancellationToken,
    ComposeRequest,
    CompositionOptions,
    DiagnosticsMode,
    EngineInfo,
    EngineModelInfo,
    EngineOptionInfo,
    ExportFormatCapability,
    ExportOptions,
    ExportRequest,
    PipelineEvent,
    PipelineResult,
    PlanningOptions,
    PlanRequest,
    ProjectionOptions,
    PronunciationOptions,
    ReadioCapabilities,
    RebuildStage,
    RenderExecutionOptions,
    RenderPlanRequest,
    RenderRequest,
    RenderResult,
    RetentionPolicy,
    RunRequest,
    SourceCapabilities,
    SourceChapter,
    SourceInspection,
    SpeakRequest,
    SpeakResult,
    SpeechInventoryRequest,
    SpeechInventoryResult,
    SpeechReplacementProfileInspection,
    SpeechReplacementProfileWriteRequest,
    StatusRequest,
    SynthesisCapabilities,
    TargetInfo,
    VoiceInfo,
    VoiceProfileInspection,
    VoiceRenderOptions,
    VoiceRenderRequest,
    WorkflowEvent,
    WorkflowPlan,
)
from readio.diagnostics import log_event, logger_for, timed_span
from readio.errors import CatalogError, ModelOperationError, ReadioError
from readio.integrations.ssmdconvert import inspect_source as _inspect_source_with_ssmdconvert
from readio.intent import RenderIntent
from readio.intent_resolver import ResolvedRenderIntent, resolve_render_intent
from readio.model_catalog import model_info
from readio.pipeline import compose, export, plan, render, render_plan
from readio.playback import play_audio
from readio.profile_source import DocumentVoiceRequirements
from readio.progress import cancellation_aware_callback, check_cancellation, normalize_progress
from readio.render_service import _compose_options, _planner_config
from readio.retention import CleanupPlan, FinalOutputReceipt, StorageInspection
from readio.speech import speak_request as _speak_request
from readio.status import inspect_status
from readio.workspace import (
    CreateWorkspaceRequest,
    PreparationOptions,
    WorkspaceRef,
)
from readio.workspace import create_workspace as _create_workspace
from readio.workspace import resolve_workspace as _resolve_workspace

ProgressHandler = Callable[[PipelineEvent], None] | None


_LOGGER = logger_for("service")


def _model_info_from_operation_result(
    result: object,
    quality: str | None,
) -> EngineModelInfo | None:
    artifact = (
        result.get("artifact") if isinstance(result, Mapping) else getattr(result, "artifact", None)
    )
    if artifact is None:
        return None
    try:
        return replace(model_info(artifact), quality=quality)
    except CatalogError:
        return None


def _model_operation_error(
    operation: str,
    engine: str,
    target: str,
    quality: str | None,
    cause: Exception,
    details: Mapping[str, object] | None = None,
) -> ModelOperationError:
    return ModelOperationError(
        f"Cannot {operation} model {engine!r}:{target!r}.",
        operation=operation,
        engine=engine,
        target=target,
        quality=quality,
        cause=cause,
        details=details,
    )


def inspect_source(source: str | Path) -> SourceInspection:
    """Inspect a source or bundle without creating a render workspace."""
    try:
        source_path = Path(source).expanduser().resolve(strict=True)
    except FileNotFoundError:
        raise ReadioError(f"Source not found: {source}") from None
    except Exception as error:  # noqa: BLE001 - normalize source path errors at the public API boundary
        raise ReadioError(f"Cannot resolve source {source}: {error}") from None

    try:
        inspection = _inspect_source_with_ssmdconvert(source_path)
        kind = inspection.kind
        if kind not in {"document", "book"}:
            raise ReadioError(f"Unsupported source kind: {kind!r}")
        value = inspection.value
        metadata = getattr(value, "metadata", {})
        if not isinstance(metadata, Mapping):
            raise ReadioError("Source inspection returned invalid metadata.")
        chapters: tuple[SourceChapter, ...] = ()
        if kind == "book":
            chapters = tuple(
                SourceChapter(
                    number=getattr(chapter, "source_number", index),
                    title=str(getattr(chapter, "title", None) or f"Chapter {index}"),
                    source_id=getattr(chapter, "source_id", None) or getattr(chapter, "id", None),
                    parent_id=getattr(chapter, "source_parent_id", None)
                    or getattr(chapter, "parent_id", None),
                    level=getattr(chapter, "level", None),
                    char_count=getattr(chapter, "char_count", None),
                )
                for index, chapter in enumerate(getattr(value, "chapters", ()), start=1)
            )
        return SourceInspection(
            source=source_path,
            kind=kind,
            metadata=MappingProxyType(dict(metadata)),
            chapters=chapters,
        )
    except ReadioError:
        raise
    except Exception as error:  # noqa: BLE001 - hide specialist traceback behind a Readio error
        raise ReadioError(f"Cannot inspect source {source_path}: {error}") from None


def render_request_from_intent(
    intent: RenderIntent,
    *,
    config_path: str | Path | None = None,
    source: str | Path | None = None,
    bundle: str | Path | None = None,
    profile: str | Path | None = None,
    variant: str | None = None,
    chapters: str | None = None,
    language: str | None = None,
    output_format: str | None = None,
    output: str | Path | None = None,
    rebuild_from: RebuildStage | None = None,
    replace_output: bool = False,
    ffmpeg: Path | None = None,
    ffprobe: Path | None = None,
    role: str | None = None,
    pronunciation: PronunciationOptions | None = None,
) -> RenderRequest:
    """Resolve a persisted intent into the canonical file-to-audio request."""
    resolved = resolve_render_intent(
        intent,
        config_path=config_path,
        source=source,
        bundle=bundle,
        profile=profile,
        variant=variant,
        chapters=chapters,
        language=language,
        output_format=output_format,
        output=output,
        check_output_collision=False,
    )
    return RenderRequest(
        source=resolved.source,
        profile=resolved.profile,
        chapters=resolved.chapters,
        language=resolved.language,
        bundle=resolved.bundle,
        variant=resolved.intent.voice.variant,
        output=resolved.output,
        format=resolved.output_format,
        bitrate=resolved.intent.output.bitrate,
        sample_rate=resolved.intent.output.sample_rate,
        channels=resolved.intent.output.channels,
        rebuild_from=rebuild_from,
        replace_output=replace_output,
        planning=PlanningOptions(
            planner_config=_planner_config(resolved),
            diagnostics=cast(DiagnosticsMode, resolved.intent.planning.diagnostics),
        ),
        projection=ProjectionOptions(
            pause_timing=resolved.intent.projection.pause_timing,
        ),
        preparation=PreparationOptions(
            speech_semantics=resolved.intent.preparation.speech_semantics,
            spacy=resolved.intent.preparation.spacy or "off",
            speech_profile=resolved.intent.preparation.speech_profile,
            pronunciations=resolved.intent.preparation.pronunciations,
        ),
        voice_render=VoiceRenderOptions(
            speech=resolved.intent.render.speech,
            emphasis_policy=resolved.intent.render.emphasis_policy,
        ),
        composition=CompositionOptions(
            options=_compose_options(resolved),
            emphasis_policy=resolved.intent.compose.emphasis_policy,
        ),
        export=ExportOptions(
            metadata=resolved.intent.output.metadata,
            cover=resolved.intent.output.cover,
            timeline=resolved.intent.output.timeline,
            ffmpeg=ffmpeg,
            ffprobe=ffprobe,
        ),
        role=role,
        pronunciation=pronunciation if pronunciation is not None else PronunciationOptions(),
    )


_INTENT_STAGE_ORDER: tuple[RebuildStage, ...] = (
    "convert",
    "compile",
    "render_plan",
    "render",
    "compose",
    "export",
)


def _with_execution_options(
    request: RenderRequest,
    options: RenderExecutionOptions | None,
) -> RenderRequest:
    if options is None:
        return request

    selected = set(options.force_stages)
    if options.restart_from is not None:
        selected.add(options.restart_from)
    if options.reset_stale_output:
        selected.add("render")
    invalid = selected - set(_INTENT_STAGE_ORDER)
    if invalid:
        raise ValueError(f"unknown forced stage(s): {', '.join(sorted(invalid))}")

    starts = selected | ({request.rebuild_from} if request.rebuild_from is not None else set())
    rebuild_from = min(starts, key=_INTENT_STAGE_ORDER.index) if starts else None
    return replace(
        request,
        rebuild_from=rebuild_from,
        replace_output=request.replace_output or bool(selected),
        export=replace(
            request.export,
            ffmpeg=options.ffmpeg or request.export.ffmpeg,
            ffprobe=options.ffprobe or request.export.ffprobe,
        ),
    )


class Readio:
    """Convenience gateway for unified and specialist-backed Readio workflows."""

    def inspect_source(self, source: str | Path) -> SourceInspection:
        """Return normalized, read-only source metadata and chapter inventory."""
        return inspect_source(source)

    def inspect_document_voice_requirements(self, source: str | Path) -> DocumentVoiceRequirements:
        """Inspect source-aware logical voice roles in an SSMD document."""
        from readio.profile_source import inspect_document_voice_requirements

        return inspect_document_voice_requirements(source)

    def create_document_profile(
        self,
        source: str | Path,
        *,
        engine: str,
        target: str,
        language: str,
        voices: Mapping[str, str] | None = None,
        speakers: Mapping[str, str | int] | None = None,
        aliases: Mapping[str, str] | None = None,
        options: Mapping[str, Mapping[str, Any]] | None = None,
        default_role: str | None = None,
        offline: bool = False,
        refresh: bool = False,
        output: str | Path,
        force: bool = False,
    ) -> object:
        """Create a validated VoiceRender profile for the source's logical roles."""
        from readio.profile_source import create_document_profile

        return create_document_profile(
            source,
            engine=engine,
            target=target,
            language=language,
            voices=voices,
            speakers=speakers,
            aliases=aliases,
            options=options,
            default_role=default_role,
            offline=offline,
            refresh=refresh,
            output=output,
            force=force,
        )

    def inspect_voice_profile(self, path: str | Path) -> VoiceProfileInspection:
        """Return normalized role bindings from a validated VoiceRender profile."""
        from readio.profiles import inspect_voice_profile

        return inspect_voice_profile(path)

    def inspect_speech_replacement_profile(
        self, path: str | Path
    ) -> SpeechReplacementProfileInspection:
        """Inspect a Speech Replacement Profile as a Readio-owned record."""
        from readio.speech_profiles import inspect_speech_replacement_profile

        return inspect_speech_replacement_profile(path)

    def save_speech_replacement_profile(
        self, request: SpeechReplacementProfileWriteRequest
    ) -> SpeechReplacementProfileInspection:
        """Save a Speech Replacement Profile through SSMDConvert."""
        from readio.speech_profiles import save_speech_replacement_profile

        return save_speech_replacement_profile(request)

    def inventory_speech_replacements(
        self, request: SpeechInventoryRequest
    ) -> SpeechInventoryResult:
        """Return normalized speech-risk inventory from SSMDConvert."""
        from readio.speech_profiles import inventory_speech_replacements

        return inventory_speech_replacements(request)

    def resolve_workspace(self, path: str | Path) -> WorkspaceRef:
        return _resolve_workspace(path)

    def create_workspace(
        self,
        source: str | Path,
        request: CreateWorkspaceRequest | None = None,
        *,
        on_progress: ProgressHandler = None,
    ) -> WorkspaceRef:
        with timed_span(_LOGGER, "stage", stage="convert", source=str(source)):
            return _create_workspace(
                source,
                request,
                on_progress=normalize_progress("convert", on_progress),
            )

    def ensure_workspace(
        self,
        source: str | Path,
        request: CreateWorkspaceRequest | None = None,
        *,
        on_progress: ProgressHandler = None,
    ) -> WorkspaceRef:
        return self.create_workspace(source, request, on_progress=on_progress)

    def synthesize(
        self,
        request: SpeakRequest,
        *,
        on_progress: Callable[[WorkflowEvent], None] | None = None,
        cancellation: CancellationToken | None = None,
    ) -> SpeakResult:
        """Synthesize semantic text in memory without playback or file output."""
        with timed_span(
            _LOGGER,
            "stage",
            stage="speak",
            profile=str(request.profile) if request.profile is not None else None,
            role=request.role,
            engine=request.engine,
            target=request.target,
        ):
            return _speak_request(
                request,
                on_progress=on_progress,
                cancellation=cancellation,
            )

    def speak(
        self,
        request: SpeakRequest,
        *,
        play: bool = True,
        on_progress: Callable[[WorkflowEvent], None] | None = None,
        cancellation: CancellationToken | None = None,
    ) -> SpeakResult:
        """Synthesize semantic text entirely in memory and optionally play the result."""
        result = self.synthesize(
            request,
            on_progress=on_progress,
            cancellation=cancellation,
        )
        if play:
            play_audio(result.audio.audio, result.audio.sample_rate)
        return result

    def capabilities(self) -> ReadioCapabilities:
        """Return read-only aggregate installation and workflow capabilities."""
        from readio.capabilities import collect_capabilities

        return collect_capabilities(self)

    def source_capabilities(self, source: str | Path) -> SourceCapabilities:
        """Inspect capabilities for one concrete source without creating a workspace."""
        from readio.capabilities import source_capabilities

        return source_capabilities(self, source)

    def synthesis_capabilities(self) -> SynthesisCapabilities:
        """Return normalized synthesis-engine availability without loading a model."""
        from readio.capabilities import synthesis_capabilities

        return synthesis_capabilities(self)

    def export_capabilities(self) -> tuple[ExportFormatCapability, ...]:
        """Return output formats and their read-only AudioExport preflight status."""
        from readio.capabilities import export_capabilities

        return export_capabilities()

    def list_engines(self) -> tuple[EngineInfo, ...]:
        """List engines as Readio-owned application catalog records."""
        from readio import engines as engine_api
        from readio.catalog import engine_info

        try:
            return tuple(engine_info(item) for item in engine_api.list_engines())
        except Exception as error:
            raise CatalogError(
                f"Cannot list engines: {error}",
                operation="list_engines",
                cause=error,
            ) from error

    def list_targets(
        self,
        engine: str,
        *,
        language: str | None = None,
        offline: bool = False,
        refresh: bool = False,
    ) -> tuple[TargetInfo, ...]:
        """Discover targets as Readio-owned application catalog records."""
        from readio import engines as engine_api
        from readio.catalog import target_info

        try:
            targets = engine_api.discover_engine_targets(
                engine,
                language=language,
                offline=offline,
                refresh=refresh,
            )
            return tuple(target_info(item) for item in targets)
        except Exception as error:
            raise CatalogError(
                f"Cannot list targets for engine {engine!r}: {error}",
                operation="list_targets",
                engine=engine,
                cause=error,
                details={"language": language, "offline": offline, "refresh": refresh},
            ) from error

    def list_voices(
        self,
        *,
        engine: str,
        target: str,
        language: str | None = None,
        offline: bool = False,
        refresh: bool = False,
    ) -> tuple[VoiceInfo, ...]:
        """List voices as Readio-owned application catalog records."""
        from readio import voices as voice_api
        from readio.catalog import voice_info

        try:
            voices = voice_api.list_voices(
                engine=engine,
                target=target,
                language=language,
                offline=offline,
                refresh=refresh,
            )
            return tuple(info for item in voices if (info := voice_info(item)) is not None)
        except Exception as error:
            raise CatalogError(
                f"Cannot list voices for {engine!r}:{target!r}: {error}",
                operation="list_voices",
                engine=engine,
                target=target,
                cause=error,
                details={"language": language, "offline": offline, "refresh": refresh},
            ) from error

    def list_lexicons(
        self,
        engine: str,
        *,
        language: str | None = None,
        target: str | None = None,
        offline: bool = False,
        refresh: bool = False,
        preference: str = "auto",
    ) -> Any:
        """Discover named lexicons without initializing a synthesis model."""
        from readio.integrations import voicerender

        details = {
            "language": language,
            "offline": offline,
            "refresh": refresh,
            "preference": preference,
        }
        try:
            return voicerender.discover_lexicons(
                engine=engine,
                language=language,
                target=target,
                offline=offline,
                refresh=refresh,
                preference=preference,
            )
        except Exception as error:
            raise CatalogError(
                f"Cannot list pronunciation lexicons for engine {engine!r}.",
                operation="list_lexicons",
                engine=engine,
                target=target,
                cause=error,
                details=details,
            ) from error

    def inspect_lexicon(
        self,
        selector: str,
        *,
        engine: str,
        language: str | None = None,
        target: str | None = None,
        offline: bool = False,
        refresh: bool = False,
        preference: str = "auto",
    ) -> Any:
        """Inspect one named pronunciation lexicon without loading a model."""
        from readio.integrations import voicerender

        details = {
            "selector": selector,
            "language": language,
            "offline": offline,
            "refresh": refresh,
            "preference": preference,
        }
        try:
            return voicerender.inspect_lexicon(
                selector,
                engine=engine,
                language=language,
                target=target,
                offline=offline,
                refresh=refresh,
                preference=preference,
            )
        except Exception as error:
            raise CatalogError(
                f"Cannot inspect pronunciation lexicon {selector!r} for engine {engine!r}.",
                operation="inspect_lexicon",
                engine=engine,
                target=target,
                cause=error,
                details=details,
            ) from error

    def inspect_lexicon_file(self, path: str | Path, *, engine: str) -> Any:
        """Inspect one local G2Lex manifest through VoiceRender."""
        from readio.integrations import voicerender

        try:
            return voicerender.inspect_g2lex_file(path, engine=engine)
        except Exception as error:
            raise CatalogError(
                f"Cannot inspect G2Lex file {path!s} for engine {engine!r}.",
                operation="inspect_lexicon_file",
                engine=engine,
                cause=error,
                details={"path": str(path)},
            ) from error


    def inspect_pronunciation_stack(
        self, binding: Mapping[str, Any], *, language: str
    ) -> Any:
        """Inspect the effective pronunciation stack for one profile binding."""
        from readio.integrations import voicerender

        try:
            return voicerender.inspect_pronunciation_stack(binding, language=language)
        except Exception as error:
            engine = binding.get("renderer")
            raise CatalogError(
                "Cannot inspect the effective pronunciation stack.",
                operation="inspect_pronunciation_stack",
                engine=engine if isinstance(engine, str) else None,
                cause=error,
                details={"language": language},
            ) from error

    def list_engine_options(
        self,
        engine: str,
        *,
        target: str | None = None,
    ) -> tuple[EngineOptionInfo, ...]:
        """Inspect engine options as Readio-owned application catalog records."""
        from readio import engines as engine_api
        from readio.catalog import engine_option_info

        try:
            options = engine_api.list_engine_options(engine, target=target)
            return tuple(engine_option_info(item) for item in options)
        except Exception as error:
            raise CatalogError(
                f"Cannot inspect options for engine {engine!r}: {error}",
                operation="list_engine_options",
                engine=engine,
                target=target,
                cause=error,
            ) from error

    def list_models(
        self,
        engine: str,
        *,
        language: str | None = None,
        installed: bool | None = None,
        available: bool = False,
        offline: bool = False,
        refresh: bool = False,
    ) -> tuple[EngineModelInfo, ...]:
        """List model inventory as normalized Readio records without side effects."""
        if installed is not None and available:
            raise ValueError("installed and available filters are mutually exclusive")
        from readio import engines as engine_api

        details = {
            "language": language,
            "installed": installed,
            "available": available,
            "offline": offline,
            "refresh": refresh,
        }
        try:
            models = engine_api.list_engine_models(
                engine,
                language=language,
                installed=installed,
                available=available,
                offline=offline,
                refresh=refresh,
            )
            return tuple(model_info(item) for item in models)
        except Exception as error:
            raise CatalogError(
                f"Cannot list models for engine {engine!r}.",
                operation="list_models",
                engine=engine,
                cause=error,
                details=details,
            ) from error

    def model_status(
        self,
        engine: str,
        target: str,
        *,
        quality: str | None = None,
    ) -> EngineModelInfo:
        """Inspect one model and return its normalized specialist-reported status."""
        from readio import engines as engine_api

        try:
            descriptor = engine_api.inspect_engine_model(target, engine=engine, quality=quality)
            return replace(model_info(descriptor), quality=quality)
        except Exception as error:
            raise CatalogError(
                f"Cannot inspect model {engine!r}:{target!r}.",
                operation="model_status",
                engine=engine,
                target=target,
                cause=error,
                details={"quality": quality},
            ) from error

    def install_model(
        self,
        engine: str,
        target: str,
        *,
        quality: str | None = None,
        source: str | None = None,
        cache_dir: str | Path | None = None,
        force: bool = False,
    ) -> EngineModelInfo:
        """Install through VoiceRender and return a normalized post-operation status."""
        from readio import engines as engine_api

        try:
            result = engine_api.install_engine_model(
                target,
                engine=engine,
                quality=quality,
                source=source,
                cache_dir=cache_dir,
                force=force,
            )
            info = _model_info_from_operation_result(result, quality)
            return info if info is not None else self.model_status(engine, target, quality=quality)
        except Exception as error:
            raise _model_operation_error(
                "install", engine, target, quality, error, {"source": source, "force": force}
            ) from error

    def update_model(
        self,
        engine: str,
        target: str,
        *,
        quality: str | None = None,
        cache_dir: str | Path | None = None,
    ) -> EngineModelInfo:
        """Reject updates until VoiceRender publishes authoritative update semantics."""
        del cache_dir
        raise ModelOperationError(
            "VoiceRender does not provide authoritative model update semantics.",
            operation="update",
            engine=engine,
            target=target,
            quality=quality,
            details={"supported": False},
        )

    def verify_model(
        self,
        engine: str,
        target: str,
        *,
        quality: str | None = None,
        cache_dir: str | Path | None = None,
    ) -> EngineModelInfo:
        """Verify through VoiceRender and return normalized status after verification."""
        from readio import engines as engine_api

        try:
            result = engine_api.verify_engine_model(
                target,
                engine=engine,
                quality=quality,
                cache_dir=cache_dir,
            )
            info = _model_info_from_operation_result(result, quality)
            return info if info is not None else self.model_status(engine, target, quality=quality)
        except Exception as error:
            raise _model_operation_error("verify", engine, target, quality, error) from error

    def remove_model(
        self,
        engine: str,
        target: str,
        *,
        quality: str | None = None,
        cache_dir: str | Path | None = None,
    ) -> EngineModelInfo:
        """Remove through VoiceRender and return a fresh status after removal."""
        from readio import engines as engine_api

        try:
            engine_api.remove_engine_model(
                target,
                engine=engine,
                quality=quality,
                cache_dir=cache_dir,
            )
            return self.model_status(engine, target, quality=quality)
        except Exception as error:
            raise _model_operation_error("remove", engine, target, quality, error) from error

    def plan(
        self,
        workspace: WorkspaceRef | str | Path,
        request: PlanRequest,
        *,
        on_progress: ProgressHandler = None,
    ) -> Any:
        with timed_span(
            _LOGGER,
            "stage",
            stage="compile",
            workspace=str(self._root(workspace)),
            chapters=request.chapters,
            language=request.language,
        ):
            return plan(
                self._workspace(workspace),
                request,
                on_start=on_progress,
                on_progress=on_progress,
            )

    def render_plan(
        self,
        workspace: WorkspaceRef | str | Path,
        request: RenderPlanRequest,
        *,
        on_progress: ProgressHandler = None,
    ) -> Any:
        with timed_span(
            _LOGGER,
            "stage",
            stage="render_plan",
            workspace=str(self._root(workspace)),
            chapters=request.chapters,
            profile=request.profile,
            variant=request.variant,
            output_root=request.output_root,
        ):
            return render_plan(
                self._workspace(workspace),
                request,
                on_start=on_progress,
                on_progress=on_progress,
            )

    def inspect(self, request: RenderRequest) -> WorkflowPlan:
        """Inspect a complete file-to-audio workflow without making changes."""
        from readio.render_workflow import inspect_render_workflow

        return inspect_render_workflow(request)

    def inspect_audio_storage(
        self, request: RenderRequest
    ) -> tuple[FinalOutputReceipt, StorageInspection]:
        """Inspect specialist-owned intermediate audio and the committed final receipt."""
        from readio.render_workflow import inspect_retention_storage

        return inspect_retention_storage(request)

    def plan_audio_cleanup(
        self, request: RenderRequest, policy: RetentionPolicy
    ) -> CleanupPlan:
        """Build a revision-bound manual cleanup plan for a resolved render request."""
        from readio.render_workflow import plan_retention_cleanup

        return plan_retention_cleanup(request, policy)

    def render(
        self,
        workspace: WorkspaceRef | str | Path | RenderRequest,
        request: VoiceRenderRequest | None = None,
        *,
        dry_run: bool = False,
        on_progress: Callable[[Any], None] | None = None,
        cancellation: CancellationToken | None = None,
        include_report: bool = False,
    ) -> Any:
        """Execute a complete RenderRequest, or the legacy VoiceRender stage adapter."""
        if isinstance(workspace, RenderRequest):
            if request is not None:
                raise TypeError("a RenderRequest cannot be combined with a stage request")
            from readio.render_workflow import render_workflow

            with timed_span(
                _LOGGER,
                "workflow.render",
                source=str(workspace.source),
                dry_run=dry_run,
            ):
                workflow_options: dict[str, Any] = {
                    "dry_run": dry_run,
                    "on_progress": on_progress,
                }
                if cancellation is not None:
                    workflow_options["cancellation"] = cancellation
                if include_report:
                    workflow_options["include_report"] = True
                return render_workflow(self, workspace, **workflow_options)
        if include_report:
            raise TypeError("include_report is only supported with a file-to-audio RenderRequest")
        if request is None:
            raise TypeError("the VoiceRender stage API requires a VoiceRenderRequest")
        if dry_run:
            raise TypeError("dry_run is only supported with a file-to-audio RenderRequest")
        with timed_span(
            _LOGGER,
            "stage",
            stage="render",
            workspace=str(self._root(workspace)),
            variant=request.variant,
            output_root=request.output_root,
            cache_dir=request.cache_dir,
        ):
            from readio.integrations.voicerender import unwrap_workflow_cancellation

            check_cancellation(cancellation, "render")
            callback = cancellation_aware_callback(cancellation, on_progress, stage="render")
            try:
                result = render(self._workspace(workspace), request, on_event=callback)
            except Exception as error:
                cancellation_error = unwrap_workflow_cancellation(error)
                if cancellation_error is not None:
                    raise cancellation_error from error
                raise
            check_cancellation(cancellation, "render")
            return result

    def compose(
        self,
        workspace: WorkspaceRef | str | Path,
        request: ComposeRequest,
        *,
        on_progress: ProgressHandler = None,
    ) -> Any:
        with timed_span(
            _LOGGER,
            "stage",
            stage="compose",
            workspace=str(self._root(workspace)),
            variant=request.variant,
            output_root=request.output_root,
            voicerender_root=request.voicerender_root,
        ):
            return compose(self._workspace(workspace), request, on_progress=on_progress)

    def export(
        self,
        workspace: WorkspaceRef | str | Path,
        request: ExportRequest,
    ) -> Any:
        with timed_span(
            _LOGGER,
            "stage",
            stage="export",
            workspace=str(self._workspace(workspace).root),
            variant=request.variant,
            output=request.output,
            output_root=request.output_root,
        ):
            return export(self._workspace(workspace), request)

    def status(
        self,
        workspace: WorkspaceRef | str | Path,
        request: StatusRequest | None = None,
    ) -> BundleStatus:
        resolved = self._workspace(workspace)
        selected = request or StatusRequest()
        log_event(
            _LOGGER,
            logging.DEBUG,
            "status.request",
            workspace=resolved.root,
            kind=resolved.kind,
            chapters=selected.chapters,
            profile=selected.profile,
            variant=selected.variant,
        )
        with timed_span(
            _LOGGER,
            "stage",
            stage="status",
            workspace=str(resolved.root),
            chapters=selected.chapters,
            variant=selected.variant,
        ):
            return inspect_status(resolved, selected)

    def resolve_intent(self, intent: RenderIntent, **overrides: Any) -> ResolvedRenderIntent:
        """Resolve a render intent and apply explicit path/value overrides."""
        return resolve_render_intent(intent, **overrides)

    def request_from_intent(
        self,
        intent: RenderIntent,
        *,
        config_path: str | Path | None = None,
        **overrides: Any,
    ) -> RenderRequest:
        """Resolve a saved render intent into a canonical RenderRequest."""
        return render_request_from_intent(intent, config_path=config_path, **overrides)

    def inspect_intent(
        self,
        intent: RenderIntent,
        *,
        config_path: str | Path | None = None,
        **overrides: Any,
    ) -> WorkflowPlan:
        """Inspect a persisted intent through the canonical RenderRequest workflow."""
        request = self.request_from_intent(intent, config_path=config_path, **overrides)
        return self.inspect(request)

    def plan_render_intent(
        self,
        intent: RenderIntent,
        options: RenderExecutionOptions | None = None,
        **overrides: Any,
    ) -> WorkflowPlan:
        """Compatibility alias for inspecting an intent-derived workflow request."""
        request = self.request_from_intent(intent, **overrides)
        return self.inspect(_with_execution_options(request, options))

    def render_intent(
        self,
        intent: RenderIntent,
        options: RenderExecutionOptions | None = None,
        *,
        dry_run: bool = False,
        on_progress: Callable[[Any], None] | None = None,
        cancellation: CancellationToken | None = None,
        include_report: bool = False,
        **overrides: Any,
    ) -> RenderResult | WorkflowPlan:
        """Render an intent through the canonical RenderRequest workflow."""
        request = self.request_from_intent(intent, **overrides)
        render_options: dict[str, Any] = {
            "dry_run": dry_run,
            "on_progress": on_progress,
        }
        if cancellation is not None:
            render_options["cancellation"] = cancellation
        if include_report:
            render_options["include_report"] = True
        return self.render(_with_execution_options(request, options), **render_options)

    def run(
        self,
        source_or_workspace: str | Path,
        request: RunRequest,
        *,
        on_progress: ProgressHandler = None,
    ) -> PipelineResult:
        with timed_span(
            _LOGGER,
            "pipeline",
            source=str(source_or_workspace),
            chapters=request.plan.chapters,
            export=request.export is not None,
        ):
            return self._run_pipeline(source_or_workspace, request, on_progress=on_progress)

    def _run_pipeline(
        self,
        source_or_workspace: str | Path,
        request: RunRequest,
        *,
        on_progress: ProgressHandler = None,
    ) -> PipelineResult:
        workspace = self.ensure_workspace(
            source_or_workspace,
            request.create,
            on_progress=on_progress,
        )
        compile_result = self.plan(workspace, request.plan, on_progress=on_progress)
        projection = self.render_plan(workspace, request.render_plan, on_progress=on_progress)
        variant = projection.variant
        render_result = self.render(
            workspace,
            replace(request.render, variant=variant),
            on_progress=on_progress,
        )
        compose_result = self.compose(
            workspace,
            replace(request.compose, variant=variant),
            on_progress=on_progress,
        )
        export_result = None
        if request.export is not None:
            export_result = self.export(
                workspace,
                replace(request.export, variant=variant),
            )
        return PipelineResult(
            workspace=workspace,
            compile=compile_result,
            render_plan=projection,
            render=render_result,
            compose=compose_result,
            export=export_result,
            variant=variant,
        )

    @staticmethod
    def _root(workspace: WorkspaceRef | str | Path) -> Path:
        return workspace.root if isinstance(workspace, WorkspaceRef) else Path(workspace)

    @staticmethod
    def _workspace(workspace: WorkspaceRef | str | Path) -> WorkspaceRef:
        return workspace if isinstance(workspace, WorkspaceRef) else _resolve_workspace(workspace)


__all__ = ["Readio"]
