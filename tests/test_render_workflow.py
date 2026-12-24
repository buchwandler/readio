from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from readio import render_workflow as workflow
from readio.api.service import Readio
from readio.api.types import (
    CancellationToken,
    ProjectionOptions,
    PronunciationOptions,
    RenderPlanRequest,
    RenderRequest,
    WorkflowEvent,
    WorkflowPlan,
    WorkflowStep,
)
from readio.errors import (
    OutputCollisionError,
    WorkflowCancelledError,
    WorkflowResolutionError,
    WorkflowStageError,
    WorkflowStateError,
)
from readio.workspace import PreparationOptions, WorkspacePolicy, WorkspaceRef

_FORMATS = {
    "mp3": SimpleNamespace(extension=".mp3"),
    "m4b": SimpleNamespace(extension=".m4b"),
}


def _request(
    tmp_path: Path,
    *,
    suffix: str = ".md",
    bundle: Path | None = None,
    output: Path | None = None,
    chapters: str = "all",
    rebuild_from: str | None = None,
    replace_output: bool = False,
) -> RenderRequest:
    source = tmp_path / f"source{suffix}"
    source.write_text("source", encoding="utf-8")
    profile = tmp_path / "voice.renderprofile.toml"
    profile.write_text("profile", encoding="utf-8")
    return RenderRequest(
        source=source,
        profile=profile,
        chapters=chapters,
        bundle=bundle,
        output=output,
        rebuild_from=rebuild_from,  # type: ignore[arg-type]
        replace_output=replace_output,
    )


def _mock_source_inputs(monkeypatch: pytest.MonkeyPatch, kind: str = "document") -> None:
    monkeypatch.setattr(
        workflow,
        "inspect_source",
        lambda _source: SimpleNamespace(kind=kind),
    )
    monkeypatch.setattr(workflow, "load_render_profile", lambda _profile: object())
    monkeypatch.setattr(workflow, "supported_formats", lambda: _FORMATS)


def _install_fake_cancel_workflow(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    token: CancellationToken,
    completed: list[str],
    calls: list[str],
    workspace_paths: list[Path],
) -> tuple[object, RenderRequest]:
    _mock_source_inputs(monkeypatch)
    request = _request(tmp_path, output=tmp_path / "result.mp3")

    def current_plan(
        resolved: workflow._ResolvedRender,
        _request: RenderRequest,
        policy: WorkspacePolicy,
    ) -> WorkflowPlan:
        steps = tuple(
            WorkflowStep(
                stage=stage,
                package=workflow._STAGE_PACKAGES[stage],
                action="reuse" if stage in completed else "execute",
                selector="all",
                reason="fake specialist state",
                state="complete" if stage in completed else "not_started",
                details={},
            )
            for stage in workflow._STAGE_ORDER
        )
        return WorkflowPlan(
            source=resolved.source,
            workspace=policy.root,
            workspace_mode=policy.mode,
            variant="voice--profile",
            output=resolved.output,
            steps=steps,
        )

    monkeypatch.setattr(workflow, "_inspect_with_policy", current_plan)
    monkeypatch.setattr(
        workflow,
        "resolve_workspace",
        lambda root: WorkspaceRef(root=root, kind="document"),
    )

    class FakeService:
        def _run(self, stage: str, callback: Callable[[object], None] | None = None) -> object:
            calls.append(stage)
            if callback is not None:
                try:
                    callback(SimpleNamespace(kind="stage.progress", current=1, total=1))
                except Exception as error:
                    if stage == "render":
                        import voicerender

                        raise voicerender.RenderEventCallbackError(
                            "render.progress", error
                        ) from error
                    raise
            result: object = None
            if stage == "render_plan":
                result = SimpleNamespace(variant="voice--profile")
            elif stage == "export":
                request.output.write_bytes(b"audio")
                token.cancel()
            completed.append(stage)
            return result

        def create_workspace(
            self,
            _source: Path,
            create_request: object,
            *,
            on_progress: Callable[[object], None] | None = None,
        ) -> object:
            workspace = create_request.output  # type: ignore[attr-defined]
            workspace.mkdir(parents=True)
            workspace_paths.append(workspace)
            return self._run("convert", on_progress)

        def plan(
            self,
            *_args: object,
            on_progress: Callable[[object], None] | None = None,
            **_kwargs: object,
        ) -> object:
            return self._run("compile", on_progress)

        def render_plan(
            self,
            *_args: object,
            on_progress: Callable[[object], None] | None = None,
            **_kwargs: object,
        ) -> object:
            return self._run("render_plan", on_progress)

        def render(
            self,
            *_args: object,
            on_progress: Callable[[object], None] | None = None,
            **_kwargs: object,
        ) -> object:
            return self._run("render", on_progress)

        def compose(
            self,
            *_args: object,
            on_progress: Callable[[object], None] | None = None,
            **_kwargs: object,
        ) -> object:
            return self._run("compose", on_progress)

        def export(self, _workspace: WorkspaceRef, _export_request: object) -> object:
            return self._run("export")

    return FakeService(), request


@pytest.mark.parametrize(
    "cancel_stage", ["convert", "compile", "render_plan", "render", "compose", "export"]
)
def test_cancellation_stops_at_stage_boundaries_and_cleans_temporary_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cancel_stage: str
) -> None:
    token = CancellationToken()
    completed: list[str] = []
    calls: list[str] = []
    workspace_paths: list[Path] = []
    service, request = _install_fake_cancel_workflow(
        monkeypatch, tmp_path, token, completed, calls, workspace_paths
    )

    def on_progress(event: WorkflowEvent) -> None:
        if event.stage == cancel_stage and event.kind == "stage.progress":
            token.cancel()

    with pytest.raises(WorkflowCancelledError) as caught:
        workflow.render_workflow(service, request, on_progress=on_progress, cancellation=token)

    assert caught.value.stage == cancel_stage
    assert calls == list(workflow._STAGE_ORDER[: workflow._STAGE_ORDER.index(cancel_stage) + 1])
    if cancel_stage == "export":
        assert request.output.read_bytes() == b"audio"
        assert completed == list(workflow._STAGE_ORDER)
    else:
        assert not request.output.exists()
        assert completed == list(workflow._STAGE_ORDER[: workflow._STAGE_ORDER.index(cancel_stage)])
    assert workspace_paths
    assert not workspace_paths[0].parent.exists()


def test_cancellation_keeps_persistent_workspace_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = CancellationToken()
    completed: list[str] = []
    calls: list[str] = []
    workspace_paths: list[Path] = []
    service, request = _install_fake_cancel_workflow(
        monkeypatch, tmp_path, token, completed, calls, workspace_paths
    )
    request = replace(request, bundle=tmp_path / "persistent.ssmd-bundle")

    def cancel_after_conversion(event: WorkflowEvent) -> None:
        if event.stage == "convert" and event.kind == "stage.progress":
            token.cancel()

    with pytest.raises(WorkflowCancelledError) as caught:
        workflow.render_workflow(
            service,
            request,
            on_progress=cancel_after_conversion,
            cancellation=token,
        )

    assert caught.value.stage == "convert"
    assert calls == ["convert"]
    assert workspace_paths[0].exists()
    assert workspace_paths[0].parent.exists()
    assert not request.output.exists()


def test_cancelled_render_stops_before_request_resolution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    request = _request(tmp_path)
    token = CancellationToken()
    token.cancel()
    monkeypatch.setattr(
        workflow,
        "_resolve",
        lambda _request: pytest.fail("a cancelled render must stop before resolution"),
    )

    with pytest.raises(WorkflowCancelledError):
        workflow.render_workflow(object(), request, cancellation=token)


def test_non_cancellation_voice_render_callback_error_is_not_unwrapped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import voicerender

    token = CancellationToken()
    completed: list[str] = []
    calls: list[str] = []
    workspace_paths: list[Path] = []
    service, request = _install_fake_cancel_workflow(
        monkeypatch, tmp_path, token, completed, calls, workspace_paths
    )
    callback_error = RuntimeError("progress callback failed")

    def on_progress(event: WorkflowEvent) -> None:
        if event.stage == "render" and event.kind == "stage.progress":
            raise callback_error

    with pytest.raises(WorkflowStageError) as caught:
        workflow.render_workflow(service, request, on_progress=on_progress, cancellation=token)

    assert caught.value.stage == "render"
    assert isinstance(caught.value.__cause__, voicerender.RenderEventCallbackError)
    assert caught.value.__cause__.__cause__ is callback_error
    assert not request.output.exists()
    assert workspace_paths and not workspace_paths[0].parent.exists()


def test_returned_voicerender_failure_is_not_masked_by_post_stage_inspection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import voicerender

    from readio.pipeline import render as render_stage

    bundle = tmp_path / "source.ssmd-bundle"
    bundle.mkdir()
    request = _request(tmp_path, bundle=bundle, output=tmp_path / "result.mp3")
    policy = WorkspacePolicy(
        mode="persistent",
        root=bundle,
        source_is_bundle=False,
        newly_created=False,
        cleanup=False,
    )
    resolved = workflow._ResolvedRender(
        source=request.source.resolve(),
        profile=request.profile.resolve(),
        policy=policy,
        source_kind="document",
        format="mp3",
        output=request.output,
        expected_extension=".mp3",
        warnings=(),
    )
    monkeypatch.setattr(workflow, "_resolve", lambda _request: resolved)
    outcome = SimpleNamespace(
        status="failed",
        error_code="synthesis.backend_error",
        error_type="EngineBackendError",
        error_message="Engine returned invalid rendered speech: PCM peak exceeded full scale",
        error_engine="kokoro",
        error_segment_number=29,
        id="chapter-5",
        source_number=5,
    )
    book = SimpleNamespace(outcomes=(outcome,), failed=1, partial_chapters=0, exit_code=1)
    result = voicerender.BundleRenderResult(kind="book", value=book)
    monkeypatch.setattr(voicerender, "render_bundle", lambda *_args, **_kwargs: result)
    monkeypatch.setattr(
        workflow,
        "resolve_workspace",
        lambda root: WorkspaceRef(root=root, kind="document"),
    )
    inspections: list[None] = []

    def inspect(*_args: object) -> SimpleNamespace:
        inspections.append(None)
        steps = tuple(
            SimpleNamespace(
                stage=stage,
                package=workflow._STAGE_PACKAGES[stage],
                action="execute" if stage == "render" else "reuse",
                selector="all",
                force=False,
                state="not_started" if stage == "render" else "complete",
                reason_code="fake specialist state",
                details={},
            )
            for stage in workflow._STAGE_ORDER
        )
        return SimpleNamespace(steps=steps, variant="narration--profile")

    monkeypatch.setattr(workflow, "_inspect_with_policy", inspect)

    class PipelineBackedService:
        def render(
            self,
            workspace: WorkspaceRef,
            render_request: object,
            **kwargs: object,
        ) -> object:
            return render_stage(
                workspace,
                render_request,
                on_event=kwargs.get("on_progress"),
            )

    with pytest.raises(WorkflowStageError) as caught:
        workflow.render_workflow(PipelineBackedService(), request)

    assert not isinstance(caught.value, WorkflowStateError)
    assert caught.value.code == "stage_failed"
    assert caught.value.selector == "chapter 5, speech 29"
    assert caught.value.details["specialist_code"] == "synthesis.backend_error"
    assert len(inspections) == 6


def test_pronunciation_render_passes_effective_profile_to_utterplan_and_voice_render(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _mock_source_inputs(monkeypatch)
    source_profile = SimpleNamespace(
        default_role="narrator",
        roles={
            "narrator": SimpleNamespace(
                language="en-US",
                binding={
                    "engine": "kokoro",
                    "target_id": "v1",
                    "voice": "a",
                    "engine_options": {"speed": 1.0, "lexicons": ["profile-lexicon"]},
                },
            )
        },
    )
    captured: dict[str, object] = {}
    monkeypatch.setattr(workflow, "load_render_profile", lambda _path: source_profile)
    monkeypatch.setattr(
        workflow,
        "resolve_pronunciation_options",
        lambda **kwargs: (
            captured.update(resolved=kwargs)
            or {
                "speed": 1.0,
                "lexicons": ["canonical"],
                "lexicon_data_policy": "installed-only",
            }
        ),
    )
    effective_profile = object()
    monkeypatch.setattr(
        workflow,
        "set_profile_role",
        lambda profile, role, **kwargs: (
            captured.update(profile=profile, role=role, options=kwargs["options"])
            or effective_profile
        ),
    )

    def save_profile(profile: object, path: Path) -> Path:
        captured["saved_profile"] = profile
        Path(path).write_text("effective profile", encoding="utf-8")
        return Path(path)

    monkeypatch.setattr(workflow, "save_render_profile", save_profile)
    request = replace(
        _request(tmp_path, output=tmp_path / "result.mp3"),
        role="narrator",
        pronunciation=PronunciationOptions(
            lexicons=("named:example",), lexicon_data_policy="installed-only"
        ),
    )
    resolved = workflow._resolve(request)
    assert resolved.profile != request.profile
    assert resolved.profile.read_text(encoding="utf-8") == "effective profile"
    assert request.profile.read_text(encoding="utf-8") == "profile"
    assert captured["role"] == "narrator"
    assert "lexicons" not in captured["resolved"]["options"]
    assert captured["options"] == {
        "speed": 1.0,
        "lexicons": ["canonical"],
        "lexicon_data_policy": "installed-only",
    }

    workspaces: list[WorkspaceRef] = []
    monkeypatch.setattr(
        workflow,
        "resolve_workspace",
        lambda root: (
            workspaces.append(WorkspaceRef(root=Path(root), kind="document")) or workspaces[-1]
        ),
    )
    calls: list[tuple[str, object]] = []

    class Service:
        def render_plan(
            self, _workspace: WorkspaceRef, stage_request: RenderPlanRequest, **_kwargs: object
        ) -> object:
            assert stage_request.profile == resolved.profile
            calls.append(("render_plan", stage_request.profile))
            return object()

        def render(
            self, _workspace: WorkspaceRef, stage_request: object, **_kwargs: object
        ) -> object:
            calls.append(("render", stage_request))
            return object()

    try:
        workflow._invoke_stage(
            Service(),
            request,
            resolved,
            resolved.policy,
            SimpleNamespace(stage="render_plan", package="UtterPlan", selector="all", force=False),
            None,
        )
        workflow._invoke_stage(
            Service(),
            request,
            resolved,
            resolved.policy,
            SimpleNamespace(stage="render", package="VoiceRender", selector="all", force=False),
            "narrator--effective",
        )
        assert [name for name, _ in calls] == ["render_plan", "render"]
        assert calls[1][1].variant == "narrator--effective"
    finally:
        profile_path = resolved.profile
        resolved.cleanup()
    assert not profile_path.exists()


def test_invalid_render_pronunciation_stops_before_workflow_stages(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _mock_source_inputs(monkeypatch)
    source_profile = SimpleNamespace(
        default_role="narrator",
        roles={
            "narrator": SimpleNamespace(
                language="en-US",
                binding={"engine": "kokoro", "target_id": "v1"},
            )
        },
    )
    failure = ValueError("a pinned pronunciation file changed")
    monkeypatch.setattr(workflow, "load_render_profile", lambda _path: source_profile)

    def reject_pronunciation(**_kwargs: object) -> object:
        raise failure

    monkeypatch.setattr(workflow, "resolve_pronunciation_options", reject_pronunciation)
    request = replace(
        _request(tmp_path, output=tmp_path / "result.mp3"),
        pronunciation=PronunciationOptions(g2lex_files=(tmp_path / "custom.g2lex",)),
    )
    calls: list[str] = []

    class Service:
        def create_workspace(self, *_args: object, **_kwargs: object) -> object:
            calls.append("convert")
            return object()

    with pytest.raises(WorkflowResolutionError) as caught:
        workflow.render_workflow(Service(), request)

    assert caught.value.cause is failure
    assert caught.value.code == "pronunciation_resolution_failed"
    assert calls == []


def test_inspect_and_render_dry_run_use_temporary_policy_without_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mock_source_inputs(monkeypatch)
    request = _request(tmp_path, output=tmp_path / "result.mp3")

    api = Readio()
    inspected = api.inspect(request)
    dry_run = api.render(request, dry_run=True)

    assert isinstance(inspected, WorkflowPlan)
    assert isinstance(dry_run, WorkflowPlan)
    assert inspected.workspace_mode == "temporary"
    assert inspected.workspace is not None and not inspected.workspace.exists()
    assert [step.action for step in inspected.steps] == ["execute"] * 6
    assert not (tmp_path / "result.mp3").exists()
    assert not list(tmp_path.glob("*.ssmd-bundle"))


def test_persistent_book_plan_materializes_all_chapters_before_selection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mock_source_inputs(monkeypatch, kind="book")
    bundle = tmp_path / "novel.ssmd-bundle"
    request = _request(
        tmp_path,
        suffix=".epub",
        bundle=bundle,
        output=tmp_path / "novel.m4b",
        chapters="2",
    )

    plan = Readio().inspect(request)

    assert plan.workspace_mode == "persistent"
    assert plan.steps[0].stage == "convert"
    assert plan.steps[0].selector == "all"
    assert plan.steps[0].action == "execute"
    assert plan.steps[1].selector == "2"
    assert not bundle.exists()


def test_existing_final_output_requires_explicit_replacement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mock_source_inputs(monkeypatch)
    output = tmp_path / "result.mp3"
    output.write_bytes(b"user media")
    request = _request(tmp_path, output=output)

    blocked = Readio().inspect(request)
    allowed = Readio().inspect(replace(request, replace_output=True))

    assert blocked.steps[-1].action == "blocked"
    assert allowed.steps[-1].action == "replace"
    with pytest.raises(OutputCollisionError):
        workflow.render_workflow(object(), request)
    assert output.read_bytes() == b"user media"


def test_source_provenance_mismatch_requires_explicit_safe_convert_rebuild(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mock_source_inputs(monkeypatch)
    source = tmp_path / "source.md"
    source.write_text("source", encoding="utf-8")
    profile = tmp_path / "voice.renderprofile.toml"
    profile.write_text("profile", encoding="utf-8")
    bundle = tmp_path / "existing.ssmd-bundle"
    bundle.mkdir()
    policy = WorkspacePolicy(
        mode="persistent",
        root=bundle,
        source_is_bundle=False,
        newly_created=False,
        cleanup=False,
    )
    monkeypatch.setattr(workflow, "resolve_workspace_policy", lambda *_args, **_kwargs: policy)
    monkeypatch.setattr(
        workflow,
        "resolve_workspace",
        lambda root: WorkspaceRef(root=root, kind="document"),
    )
    monkeypatch.setattr(
        workflow,
        "inspect_source_provenance",
        lambda *_args, **_kwargs: SimpleNamespace(
            state="stale",
            reason="source digest changed",
            force_required=True,
            replacement_safe=True,
        ),
    )
    monkeypatch.setattr(
        workflow,
        "inspect_bundle_compile",
        lambda *_args, **_kwargs: SimpleNamespace(
            state="complete", replacement_safe=True, force_required=False
        ),
    )
    monkeypatch.setattr(
        workflow,
        "inspect_bundle_projection",
        lambda *_args, **_kwargs: SimpleNamespace(
            state="complete", variant="voice--profile", replacement_safe=True
        ),
    )
    monkeypatch.setattr(
        workflow,
        "inspect_bundle_render",
        lambda *_args, **_kwargs: SimpleNamespace(state="complete", replacement_safe=True),
    )
    monkeypatch.setattr(
        workflow,
        "inspect_bundle_composition",
        lambda *_args, **_kwargs: SimpleNamespace(state="complete", replacement_safe=True),
    )
    monkeypatch.setattr(
        workflow,
        "inspect_bundle_export",
        lambda *_args, **_kwargs: SimpleNamespace(state="not_started", replacement_safe=True),
    )
    request = RenderRequest(
        source=source,
        profile=profile,
        bundle=bundle,
        output=tmp_path / "result.mp3",
    )

    blocked = Readio().inspect(request)
    rebuilt = Readio().inspect(replace(request, rebuild_from="convert"))

    assert blocked.steps[0].action == "blocked"
    assert rebuilt.steps[0].action == "replace"
    assert all(step.action != "blocked" for step in rebuilt.steps)


def test_temporary_workspace_is_removed_when_conversion_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mock_source_inputs(monkeypatch)
    request = _request(tmp_path, output=tmp_path / "result.mp3")
    workspace_paths: list[Path] = []

    class FailingService:
        def create_workspace(
            self, _source: Path, create_request: object, **_kwargs: object
        ) -> None:
            workspace_paths.append(create_request.output)  # type: ignore[attr-defined,arg-type]
            raise RuntimeError("conversion failed")

    with pytest.raises(WorkflowStageError, match="conversion failed"):
        workflow.render_workflow(FailingService(), request)

    assert len(workspace_paths) == 1
    assert not workspace_paths[0].parent.exists()
    assert not (tmp_path / "result.mp3").exists()


@pytest.mark.parametrize(
    ("kind", "action", "force", "expected_current"),
    (
        ("stage.started", "execute", False, 3),
        ("stage.started", "replace", True, 0),
        ("stage.reused", "reuse", False, 10),
        ("stage.completed", "execute", False, 10),
    ),
)
def test_lifecycle_events_include_safe_inspection_details_and_progress(
    kind: str, action: str, force: bool, expected_current: int
) -> None:
    from enum import Enum

    class InspectionState(Enum):
        PARTIAL = "partial"

    details = {
        "current": 3,
        "total": 10,
        "completed_units": 4,
        "total_units": 12,
        "action": "specialist action",
        "state": "specialist state",
        "path": Path("render-diagnostics.json"),
        "opaque": object(),
        "nested": {"state": InspectionState.PARTIAL},
    }
    step = WorkflowStep(
        stage="render",
        package="voicerender",
        action=action,
        selector="chapter-2",
        reason="Inspection summary",
        force=force,
        state="partial",
        details=details,
    )
    events: list[WorkflowEvent] = []

    workflow._emit(events.append, "render", kind, step)

    event = events[0]
    assert (event.current, event.total) == (expected_current, 10)
    assert event.details["action"] == action
    assert event.details["state"] == "partial"
    assert event.details["path"] == "render-diagnostics.json"
    assert event.details["opaque"] == "<object>"
    assert event.details["nested"] == {"state": "partial"}


def test_inspection_progress_rejects_invalid_counter_pairs() -> None:
    for details in (
        {"current": -1, "total": 10},
        {"current": 11, "total": 10},
        {"current": 1, "total": 0},
        {"current": True, "total": 10},
        {"current": 1, "total": False},
        {"current": "1", "total": 10},
    ):
        assert workflow._inspection_progress(details) == (None, None)

    assert workflow._inspection_progress(
        {"current": True, "total": 10, "completed_units": 3, "total_units": 10}
    ) == (3, 10)
    assert workflow._inspection_total({"total_units": 10}) == 10


def test_temporary_workflow_runs_all_stages_and_keeps_output_after_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mock_source_inputs(monkeypatch)
    request = _request(tmp_path, output=tmp_path / "result.mp3")
    executed: list[str] = []
    workspace_paths: list[Path] = []
    progress_events: list[WorkflowEvent] = []

    def current_plan(
        resolved: workflow._ResolvedRender,
        _request: RenderRequest,
        policy: WorkspacePolicy,
    ) -> WorkflowPlan:
        steps = tuple(
            WorkflowStep(
                stage=stage,
                package=workflow._STAGE_PACKAGES[stage],
                action="reuse" if stage in executed else "execute",
                selector="all",
                reason="fake specialist state",
                state="complete" if stage in executed else "not_started",
                details=(
                    {
                        "completed_units": 3,
                        "total_units": 10,
                        "artifact": Path("render-report.json"),
                    }
                    if stage == "render"
                    else {}
                ),
            )
            for stage in workflow._STAGE_ORDER
        )
        return WorkflowPlan(
            source=resolved.source,
            workspace=policy.root,
            workspace_mode=policy.mode,
            variant="voice--profile",
            output=resolved.output,
            steps=steps,
        )

    monkeypatch.setattr(workflow, "_inspect_with_policy", current_plan)
    monkeypatch.setattr(
        workflow,
        "resolve_workspace",
        lambda root: WorkspaceRef(root=root, kind="document"),
    )

    class FakeService:
        @staticmethod
        def _emit_progress(on_progress: Callable[[object], None] | None, stage: str) -> None:
            assert on_progress is not None
            on_progress(SimpleNamespace(kind=f"{stage}.progress", current=1, total=2))

        def create_workspace(
            self,
            _source: Path,
            create_request: object,
            *,
            on_progress: Callable[[object], None] | None = None,
        ) -> None:
            workspace_paths.append(create_request.output)  # type: ignore[attr-defined,arg-type]
            create_request.output.mkdir(parents=True)  # type: ignore[attr-defined]
            executed.append("convert")
            self._emit_progress(on_progress, "convert")

        def plan(
            self,
            *_args: object,
            on_progress: Callable[[object], None] | None = None,
            **_kwargs: object,
        ) -> None:
            executed.append("compile")
            self._emit_progress(on_progress, "compile")

        def render_plan(
            self,
            *_args: object,
            on_progress: Callable[[object], None] | None = None,
            **_kwargs: object,
        ) -> object:
            executed.append("render_plan")
            self._emit_progress(on_progress, "render_plan")
            return SimpleNamespace(variant="voice--profile")

        def render(
            self,
            *_args: object,
            on_progress: Callable[[object], None] | None = None,
            **_kwargs: object,
        ) -> None:
            executed.append("render")
            self._emit_progress(on_progress, "render")

        def compose(
            self,
            *_args: object,
            on_progress: Callable[[object], None] | None = None,
            **_kwargs: object,
        ) -> None:
            executed.append("compose")
            self._emit_progress(on_progress, "compose")

        def export(self, _workspace: WorkspaceRef, export_request: object) -> None:
            executed.append("export")
            export_request.output.write_bytes(b"audio")  # type: ignore[attr-defined]

    service = FakeService()

    def package_version(package: str) -> str | None:
        if package == "voicerender":
            raise RuntimeError("metadata lookup failed")
        return "test-version"

    monkeypatch.setattr(workflow, "distribution_version", package_version)
    result = workflow.render_workflow(
        service, request, on_progress=progress_events.append, include_report=True
    )

    assert result.workspace is None
    assert result.workspace_mode == "temporary"
    assert result.executed_stages == tuple(workflow._STAGE_ORDER)
    assert executed == list(workflow._STAGE_ORDER)
    assert workspace_paths and not workspace_paths[0].parent.exists()
    assert (tmp_path / "result.mp3").read_bytes() == b"audio"
    assert result.report is not None
    report = result.report
    assert report.source == request.source.resolve()
    assert report.workspace is None
    assert report.workspace_mode == "temporary"
    assert report.selected_chapters == request.chapters
    assert report.profile == request.profile.resolve()
    assert report.output == request.output
    assert report.output_format == "mp3"
    assert tuple(record.stage for record in report.stages) == workflow._STAGE_ORDER
    assert all(record.state_before == "not_started" for record in report.stages)
    assert all(record.state_after == "complete" for record in report.stages)
    assert all(record.elapsed_seconds >= 0 for record in report.stages)
    assert report.elapsed_seconds >= 0
    assert report.specialist_versions["voicerender"] is None
    assert tuple(report.specialist_versions) == (
        "ssmdconvert",
        "utterplan",
        "voicerender",
        "audiocompose",
        "audioexport",
        "renderplan",
    )
    assert any("Could not determine" in warning for warning in report.warnings)
    assert not list(tmp_path.rglob("*.report*"))
    assert not list(tmp_path.rglob(".readio"))

    from readio.api.serialization import render_result_to_dict

    serialized = render_result_to_dict(result)
    assert serialized["schema"] == "readio.render-result.v1"
    assert serialized["result"]["report"]["stages"][0]["stage"] == "convert"

    callback_stages = {"convert", "compile", "render_plan", "render", "compose"}
    expected_events: list[tuple[str, str]] = []
    for stage in workflow._STAGE_ORDER:
        expected_events.append((stage, "stage.started"))
        if stage in callback_stages:
            expected_events.append((stage, f"{stage}.progress"))
        expected_events.append((stage, "stage.completed"))
    assert [(event.stage, event.kind) for event in progress_events] == expected_events
    specialist_events = [event for event in progress_events if event.kind.endswith(".progress")]
    assert len(specialist_events) == len(callback_stages)
    assert all((event.current, event.total) == (1, 2) for event in specialist_events)
    assert all(
        event.package == workflow._STAGE_PACKAGES[event.stage] for event in specialist_events
    )

    render_started = next(
        event
        for event in progress_events
        if event.stage == "render" and event.kind == "stage.started"
    )
    assert (render_started.current, render_started.total) == (3, 10)
    assert render_started.details["artifact"] == "render-report.json"
    assert render_started.details["action"] == "execute"

    render_completed = next(
        event
        for event in progress_events
        if event.stage == "render" and event.kind == "stage.completed"
    )
    assert (render_completed.current, render_completed.total) == (10, 10)

    calls_after_execution = list(executed)
    reused_events: list[WorkflowEvent] = []
    reused = workflow.render_workflow(service, request, on_progress=reused_events.append)
    assert reused.reused_stages == tuple(workflow._STAGE_ORDER)
    assert reused.report is None
    assert executed == calls_after_execution
    assert [(event.stage, event.kind) for event in reused_events] == [
        (stage, "stage.reused") for stage in workflow._STAGE_ORDER
    ]

    render_reused = next(event for event in reused_events if event.stage == "render")
    assert (render_reused.current, render_reused.total) == (10, 10)


@pytest.mark.parametrize("pause_timing", ["fixed", "natural", "engaging"])
def test_projection_options_and_render_plan_request_validate_pause_timing(
    pause_timing: str,
) -> None:
    assert ProjectionOptions(pause_timing=pause_timing).pause_timing == pause_timing
    assert (
        RenderPlanRequest(
            profile=Path("voice.renderprofile.toml"), pause_timing=pause_timing
        ).pause_timing
        == pause_timing
    )


def test_projection_options_reject_invalid_pause_timing() -> None:
    with pytest.raises(ValueError, match="pause_timing must be one of"):
        ProjectionOptions(pause_timing="silent")  # type: ignore[arg-type]

    with pytest.raises(ValueError, match="pause_timing must be one of"):
        RenderPlanRequest(
            profile=Path("voice.renderprofile.toml"),
            pause_timing="silent",  # type: ignore[arg-type]
        )


def test_workflow_inspection_and_execution_share_pause_timing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    request = replace(
        _request(tmp_path, output=tmp_path / "result.mp3"),
        projection=ProjectionOptions(pause_timing="engaging"),
    )
    bundle = tmp_path / "existing.ssmd-bundle"
    bundle.mkdir()
    policy = WorkspacePolicy(
        mode="persistent",
        root=bundle,
        source_is_bundle=False,
        newly_created=False,
        cleanup=False,
    )
    workspace = WorkspaceRef(root=bundle, kind="document")
    resolved = workflow._ResolvedRender(
        source=request.source,
        profile=request.profile,
        policy=policy,
        source_kind="document",
        format="mp3",
        output=request.output,
        expected_extension=".mp3",
        warnings=(),
    )
    projection_calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        workflow,
        "inspect_source_provenance",
        lambda *_args, **_kwargs: SimpleNamespace(state="complete", replacement_safe=True),
    )
    monkeypatch.setattr(workflow, "resolve_workspace", lambda _root: workspace)
    monkeypatch.setattr(
        workflow,
        "inspect_bundle_compile",
        lambda *_args, **_kwargs: SimpleNamespace(state="complete", replacement_safe=True),
    )

    def inspect_projection(_workspace: WorkspaceRef, **kwargs: object) -> object:
        projection_calls.append(kwargs)
        state = "stale" if kwargs["pause_timing"] == "engaging" else "complete"
        variant = "voice--engaging" if state == "stale" else "voice--fixed"
        return SimpleNamespace(state=state, variant=variant, replacement_safe=True)

    monkeypatch.setattr(workflow, "inspect_bundle_projection", inspect_projection)
    monkeypatch.setattr(
        workflow,
        "inspect_bundle_render",
        lambda *_args, **_kwargs: SimpleNamespace(state="complete", replacement_safe=True),
    )
    monkeypatch.setattr(
        workflow,
        "inspect_bundle_composition",
        lambda *_args, **_kwargs: SimpleNamespace(state="complete", replacement_safe=True),
    )
    monkeypatch.setattr(
        workflow,
        "inspect_bundle_export",
        lambda *_args, **_kwargs: SimpleNamespace(state="complete", replacement_safe=True),
    )

    plan = workflow._inspect_with_policy(resolved, request, policy)
    execution_requests: list[RenderPlanRequest] = []

    class FakeService:
        def render_plan(
            self,
            received_workspace: WorkspaceRef,
            render_request: RenderPlanRequest,
            **_kwargs: object,
        ) -> object:
            assert received_workspace == workspace
            execution_requests.append(render_request)
            return SimpleNamespace(variant="voice--engaging")

    result = workflow._invoke_stage(
        FakeService(),
        request,
        resolved,
        policy,
        SimpleNamespace(stage="render_plan", package="UtterPlan", selector="all", force=False),
        variant=None,
    )

    assert plan.variant == "voice--engaging"
    assert plan.steps[0].stage == "convert" and plan.steps[0].action == "reuse"
    assert plan.steps[1].stage == "compile" and plan.steps[1].action == "reuse"
    assert plan.steps[2].stage == "render_plan" and plan.steps[2].action == "replace"
    assert projection_calls[0]["pause_timing"] == "engaging"
    assert result.variant == plan.variant
    assert execution_requests[0].pause_timing == projection_calls[0]["pause_timing"]


def test_preparation_change_rebuilds_from_conversion_and_forwards_options(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    preparation = PreparationOptions(
        spacy="md",
        speech_profile=tmp_path / "speech-profile.toml",
        pronunciations={"Readio": "ree-dee-oh"},
    )
    request = replace(
        _request(tmp_path, output=tmp_path / "result.mp3"),
        rebuild_from="convert",
        preparation=preparation,
    )
    bundle = tmp_path / "existing.ssmd-bundle"
    bundle.mkdir()
    policy = WorkspacePolicy(
        mode="persistent",
        root=bundle,
        source_is_bundle=False,
        newly_created=False,
        cleanup=False,
    )
    resolved = workflow._ResolvedRender(
        source=request.source,
        profile=request.profile,
        policy=policy,
        source_kind="document",
        format="mp3",
        output=request.output,
        expected_extension=".mp3",
        warnings=(),
    )
    completed = {"state": "complete", "replacement_safe": True}

    assert workflow._plan_step(request, "convert", completed).action == "replace"
    assert workflow._plan_step(request, "compile", completed).action == "replace"

    captured: list[object] = []

    class FakeService:
        def create_workspace(
            self, _source: Path, create_request: object, **_kwargs: object
        ) -> object:
            captured.append(create_request)
            return object()

    workflow._invoke_stage(
        FakeService(),
        request,
        resolved,
        policy,
        SimpleNamespace(stage="convert", package="SSMDConvert", selector="all", force=True),
        variant=None,
    )

    assert captured[0].preparation == preparation  # type: ignore[attr-defined]


def test_invoke_render_stage_forwards_normalized_progress(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    request = _request(tmp_path, output=tmp_path / "result.mp3")
    bundle = tmp_path / "existing.ssmd-bundle"
    bundle.mkdir()
    policy = WorkspacePolicy(
        mode="persistent",
        root=bundle,
        source_is_bundle=False,
        newly_created=False,
        cleanup=False,
    )
    resolved = workflow._ResolvedRender(
        source=request.source,
        profile=request.profile,
        policy=policy,
        source_kind="document",
        format="mp3",
        output=request.output,
        expected_extension=".mp3",
        warnings=(),
    )
    workspace = WorkspaceRef(root=bundle, kind="document")
    monkeypatch.setattr(workflow, "resolve_workspace", lambda _root: workspace)
    events: list[WorkflowEvent] = []
    callbacks: list[Callable[[object], None] | None] = []

    class FakeService:
        def render(
            self,
            received_workspace: WorkspaceRef,
            render_request: object,
            *,
            on_progress: Callable[[object], None] | None = None,
        ) -> object:
            assert received_workspace == workspace
            assert render_request is not None
            callbacks.append(on_progress)
            if on_progress is not None:
                on_progress(
                    SimpleNamespace(
                        kind="speech.completed",
                        current=2,
                        total=5,
                        elapsed_seconds=1.25,
                        chapter_id="c7",
                        number=7,
                    )
                )
            return object()

    service = FakeService()
    step = SimpleNamespace(stage="render", package="VoiceRender", selector="chapter-2", force=False)
    workflow._invoke_stage(
        service,
        request,
        resolved,
        policy,
        step,
        variant="voice--profile",
        on_progress=events.append,
    )
    workflow._invoke_stage(service, request, resolved, policy, step, variant="voice--profile")

    assert len(events) == 1
    assert callbacks[0] is not None and callbacks[1] is None
    event = events[0]
    assert (event.stage, event.package, event.selector) == ("render", "VoiceRender", "chapter-2")
    assert (event.current, event.total) == (2, 5)
    assert event.kind == "speech.completed"
    assert event.elapsed_seconds == 1.25
    assert event.details["chapter_id"] == "c7"
    assert event.details["chapter_number"] == 7


def test_resolve_maps_source_profile_format_and_output_failures_to_stable_codes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mock_source_inputs(monkeypatch)
    request = _request(tmp_path)
    monkeypatch.setattr(
        workflow,
        "inspect_source",
        lambda _source: (_ for _ in ()).throw(ValueError("unsupported source bytes")),
    )
    with pytest.raises(WorkflowResolutionError) as source_error:
        workflow._resolve(request)
    assert source_error.value.code == "unsupported_source"

    _mock_source_inputs(monkeypatch)
    monkeypatch.setattr(
        workflow,
        "load_render_profile",
        lambda _profile: (_ for _ in ()).throw(ValueError("invalid profile")),
    )
    with pytest.raises(WorkflowResolutionError) as profile_error:
        workflow._resolve(request)
    assert profile_error.value.code == "invalid_profile"

    _mock_source_inputs(monkeypatch)
    format_request = RenderRequest(
        source=request.source,
        profile=request.profile,
        format="unknown-format",
    )
    with pytest.raises(WorkflowResolutionError) as format_error:
        workflow._resolve(format_request)
    assert format_error.value.code == "unsupported_output_format"

    output_request = RenderRequest(
        source=request.source,
        profile=request.profile,
        output=tmp_path / "wrong.wav",
    )
    with pytest.raises(WorkflowResolutionError) as output_error:
        workflow._resolve(output_request)
    assert output_error.value.code == "invalid_output"
