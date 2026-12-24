from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from ssmdconvert import BookConversionOptions

from readio import render_workflow as workflow
from readio.api.service import Readio
from readio.api.types import ComposeRequest, RenderRequest
from readio.errors import WorkflowStateError
from readio.workspace import PreparationOptions, WorkspacePolicy, WorkspaceRef

_FORMATS = {"m4b": SimpleNamespace(extension=".m4b")}


def _persistent_inputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[RenderRequest, Path]:
    source = tmp_path / "novel.epub"
    source.write_bytes(b"source")
    profile = tmp_path / "narrator.renderprofile.toml"
    profile.write_text("profile", encoding="utf-8")
    bundle = tmp_path / "novel.ssmd-bundle"
    bundle.mkdir()
    policy = WorkspacePolicy(
        mode="persistent",
        root=bundle,
        source_is_bundle=False,
        newly_created=False,
        cleanup=False,
    )
    monkeypatch.setattr(workflow, "resolve_workspace_policy", lambda *_a, **_k: policy)
    monkeypatch.setattr(
        workflow,
        "inspect_source",
        lambda _source: SimpleNamespace(kind="book"),
    )
    monkeypatch.setattr(workflow, "load_render_profile", lambda _profile: object())
    monkeypatch.setattr(workflow, "supported_formats", lambda: _FORMATS)
    monkeypatch.setattr(
        workflow,
        "resolve_workspace",
        lambda root: WorkspaceRef(root=root, kind="book"),
    )
    request = RenderRequest(
        source=source,
        profile=profile,
        bundle=bundle,
        chapters="2",
        output=tmp_path / "novel.m4b",
    )
    return request, bundle


def _install_default_inspections(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        workflow,
        "inspect_source_provenance",
        lambda *_args, **_kwargs: SimpleNamespace(
            state="match", reason=None, replacement_safe=True, force_required=False
        ),
    )
    monkeypatch.setattr(
        workflow,
        "inspect_bundle_compile",
        lambda *_args, **_kwargs: SimpleNamespace(
            state="partial",
            recommended_selector="2",
            replacement_safe=True,
            force_required=False,
        ),
    )
    monkeypatch.setattr(
        workflow,
        "inspect_bundle_projection",
        lambda *_args, **_kwargs: SimpleNamespace(
            state="partial",
            variant="narrator--new-profile",
            recommended_selector="2",
            replacement_safe=True,
            force_required=False,
        ),
    )
    monkeypatch.setattr(
        workflow,
        "inspect_bundle_render",
        lambda *_args, **_kwargs: SimpleNamespace(state="not_started"),
    )
    monkeypatch.setattr(
        workflow,
        "inspect_bundle_composition",
        lambda *_args, **_kwargs: SimpleNamespace(state="not_started"),
    )
    monkeypatch.setattr(
        workflow,
        "inspect_bundle_export",
        lambda *_args, **_kwargs: SimpleNamespace(state="not_started"),
    )


def _install_complete_upstream_inspections(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        workflow,
        "inspect_bundle_compile",
        lambda *_args, **_kwargs: SimpleNamespace(state="complete", replacement_safe=True),
    )
    monkeypatch.setattr(
        workflow,
        "inspect_bundle_projection",
        lambda *_args, **_kwargs: SimpleNamespace(
            state="complete", variant="narrator--new-profile", replacement_safe=True
        ),
    )
    monkeypatch.setattr(
        workflow,
        "inspect_bundle_render",
        lambda *_args, **_kwargs: SimpleNamespace(state="complete", replacement_safe=True),
    )


def test_matching_persistent_bundle_reuses_conversion_and_scopes_selected_chapter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    request, bundle = _persistent_inputs(tmp_path, monkeypatch)
    _install_default_inspections(monkeypatch)

    plan = Readio().inspect(request)

    assert plan.workspace == bundle
    assert plan.workspace_mode == "persistent"
    assert plan.variant == "narrator--new-profile"
    assert plan.steps[0].action == "reuse"
    assert plan.steps[1].selector == "2"
    assert plan.steps[1].action == "execute"
    assert plan.steps[2].selector == "2"
    assert plan.steps[2].action == "execute"


def test_persistent_conversion_inspection_uses_effective_preparation_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    request, _bundle = _persistent_inputs(tmp_path, monkeypatch)
    request = replace(
        request,
        preparation=PreparationOptions(
            speech_semantics="preserve",
            spacy="lg",
            pronunciations={"ID": "I D"},
        ),
    )
    _install_default_inspections(monkeypatch)
    captured: dict[str, object] = {}

    def inspect_source_provenance(*_args: object, **kwargs: object) -> SimpleNamespace:
        captured.update(kwargs)
        return SimpleNamespace(
            state="stale", reason="effective conversion settings differ", replacement_safe=True
        )

    monkeypatch.setattr(workflow, "inspect_source_provenance", inspect_source_provenance)
    plan = Readio().inspect(request)
    conversion_step = plan.steps[0]
    assert conversion_step.state == "stale"
    assert conversion_step.action == "blocked"
    options = captured["expected_conversion_options"]
    assert isinstance(options, BookConversionOptions)
    assert options.chapters == "all"
    assert options.speech.mode == "preserve"
    assert options.speech.spacy == "lg"
    assert dict(options.speech.pronunciations) == {"ID": "I D"}
    assert captured["expected_pronunciations"] is None

    rebuilt = Readio().inspect(replace(request, rebuild_from="convert"))
    assert rebuilt.steps[0].action == "replace"
    assert rebuilt.steps[0].force is True


def test_corrupt_render_state_fails_closed_before_any_stage_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    request, _bundle = _persistent_inputs(tmp_path, monkeypatch)
    _install_default_inspections(monkeypatch)
    monkeypatch.setattr(
        workflow,
        "inspect_bundle_render",
        lambda *_args, **_kwargs: SimpleNamespace(
            state="corrupt", reason="render manifest is invalid", replacement_safe=False
        ),
    )
    executed: list[str] = []

    class NoRunService:
        def create_workspace(self, *_args: object, **_kwargs: object) -> None:
            executed.append("convert")

        def plan(self, *_args: object, **_kwargs: object) -> None:
            executed.append("compile")

    plan = Readio().inspect(request)
    assert plan.steps[3].action == "blocked"
    with pytest.raises(WorkflowStateError, match="render"):
        workflow.render_workflow(NoRunService(), request)
    assert executed == []


def test_stale_voice_render_output_requires_explicit_rebuild(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    request, _bundle = _persistent_inputs(tmp_path, monkeypatch)
    _install_default_inspections(monkeypatch)
    monkeypatch.setattr(
        workflow,
        "inspect_bundle_render",
        lambda *_args, **_kwargs: SimpleNamespace(
            state="stale",
            reason="VoiceRender artifact policy changed",
            force_required=True,
            replacement_safe=True,
        ),
    )
    calls: list[object] = []

    class RecordingService:
        def render(self, *_args: object, **_kwargs: object) -> None:
            calls.append((_args, _kwargs))

    plan = Readio().inspect(request)
    render_step = next(step for step in plan.steps if step.stage == "render")
    assert render_step.state == "stale"
    assert render_step.action == "blocked"
    assert not render_step.force
    with pytest.raises(WorkflowStateError, match="render"):
        workflow.render_workflow(RecordingService(), request)
    assert calls == []


def test_explicit_render_rebuild_resets_stale_voice_render_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    request, _bundle = _persistent_inputs(tmp_path, monkeypatch)
    request = replace(request, rebuild_from="render")
    _install_default_inspections(monkeypatch)
    state = {"render": False, "compose": False, "export": False}
    monkeypatch.setattr(
        workflow,
        "inspect_bundle_compile",
        lambda *_args, **_kwargs: SimpleNamespace(state="complete", replacement_safe=True),
    )
    monkeypatch.setattr(
        workflow,
        "inspect_bundle_projection",
        lambda *_args, **_kwargs: SimpleNamespace(
            state="complete", variant="narrator--new-profile", replacement_safe=True
        ),
    )
    monkeypatch.setattr(
        workflow,
        "inspect_bundle_render",
        lambda *_args, **_kwargs: SimpleNamespace(
            state="complete" if state["render"] else "stale",
            force_required=not state["render"],
            replacement_safe=True,
        ),
    )
    monkeypatch.setattr(
        workflow,
        "inspect_bundle_composition",
        lambda *_args, **_kwargs: SimpleNamespace(
            state="complete" if state["compose"] else "not_started", replacement_safe=True
        ),
    )
    monkeypatch.setattr(
        workflow,
        "inspect_bundle_export",
        lambda *_args, **_kwargs: SimpleNamespace(
            state="complete" if state["export"] else "not_started", replacement_safe=True
        ),
    )

    plan = Readio().inspect(request)
    steps = {step.stage: step for step in plan.steps}
    assert steps["render"].action == "replace"
    assert steps["render"].force
    assert steps["compose"].action == "execute"
    assert steps["export"].action == "execute"

    calls: list[tuple[str, object]] = []

    class RecordingService:
        def render(self, _workspace: object, render_request: object) -> None:
            calls.append(("render", render_request))
            state["render"] = True

        def compose(self, _workspace: object, _compose_request: object) -> None:
            calls.append(("compose", _compose_request))
            state["compose"] = True

        def export(self, _workspace: object, export_request: object) -> None:
            calls.append(("export", export_request))
            state["export"] = True

    result = workflow.render_workflow(RecordingService(), request)

    assert [stage for stage, _request in calls] == ["render", "compose", "export"]
    render_request = calls[0][1]
    assert render_request.force is True
    assert render_request.reset_stale_output is True
    assert result.executed_stages == ("render", "compose", "export")


def test_audiocompose_rerender_recovery_recomposes_and_exports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    request, _bundle = _persistent_inputs(tmp_path, monkeypatch)
    _install_default_inspections(monkeypatch)
    _install_complete_upstream_inspections(monkeypatch)
    state = {"render": False, "compose": False, "export": False}

    monkeypatch.setattr(
        workflow,
        "inspect_bundle_render",
        lambda *_args, **_kwargs: SimpleNamespace(state="complete", replacement_safe=True),
    )

    def inspect_composition(*_args: object, **_kwargs: object) -> SimpleNamespace:
        if state["compose"]:
            return SimpleNamespace(state="complete", replacement_safe=True)
        if state["render"]:
            return SimpleNamespace(
                state="stale",
                force_required=True,
                replacement_safe=True,
                recovery_action="recompose",
                automatic_convergence_safe=True,
            )
        return SimpleNamespace(
            state="error",
            reason="The current VoiceRender handoff uses an unsupported policy.",
            recovery_action="rerender",
            automatic_convergence_safe=True,
            required_audio_artifact_policy="voicerender.preserve-silence.v3",
            required_voicerender=">=0.2.12,<0.3",
        )

    monkeypatch.setattr(workflow, "inspect_bundle_composition", inspect_composition)
    monkeypatch.setattr(
        workflow,
        "inspect_bundle_export",
        lambda *_args, **_kwargs: SimpleNamespace(
            state=("complete" if state["export"] else "not_started")
            if state["compose"]
            else "error",
            reason="Composition has not converged.",
        ),
    )

    plan = Readio().inspect(request)
    steps = {step.stage: step for step in plan.steps}
    assert steps["render"].action == "replace"
    assert steps["render"].force is True
    assert "voicerender.preserve-silence.v3" in steps["render"].reason
    assert steps["compose"].action == "execute"
    assert steps["compose"].details["inspection_deferred"] is True
    assert steps["export"].action == "execute"
    assert steps["export"].details["inspection_deferred"] is True

    calls: list[tuple[str, object]] = []

    class RecordingService:
        def render(self, _workspace: object, render_request: object) -> None:
            calls.append(("render", render_request))
            state["render"] = True

        def compose(self, _workspace: object, compose_request: object) -> None:
            calls.append(("compose", compose_request))
            state["compose"] = True

        def export(self, _workspace: object, export_request: object) -> None:
            calls.append(("export", export_request))
            state["export"] = True

    result = workflow.render_workflow(RecordingService(), request)

    assert [stage for stage, _stage_request in calls] == ["render", "compose", "export"]
    render_request = calls[0][1]
    assert render_request.force is True
    assert render_request.reset_stale_output is True
    compose_request = calls[1][1]
    assert isinstance(compose_request, ComposeRequest)
    assert compose_request.force is True
    assert result.executed_stages == ("render", "compose", "export")


def test_audiocompose_rerender_request_blocks_without_voicerender_safety(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    request, _bundle = _persistent_inputs(tmp_path, monkeypatch)
    _install_default_inspections(monkeypatch)
    _install_complete_upstream_inspections(monkeypatch)
    monkeypatch.setattr(
        workflow,
        "inspect_bundle_render",
        lambda *_args, **_kwargs: SimpleNamespace(state="complete", replacement_safe=False),
    )
    monkeypatch.setattr(
        workflow,
        "inspect_bundle_composition",
        lambda *_args, **_kwargs: SimpleNamespace(
            state="error",
            recovery_action="rerender",
            automatic_convergence_safe=True,
            required_audio_artifact_policy="voicerender.preserve-silence.v3",
        ),
    )

    plan = Readio().inspect(request)
    steps = {step.stage: step for step in plan.steps}
    assert steps["render"].action == "blocked"
    assert "VoiceRender did not certify replacement safety" in steps["render"].reason
    assert steps["compose"].action == "blocked"

    with pytest.raises(WorkflowStateError, match="render"):
        workflow.render_workflow(object(), request)


@pytest.mark.parametrize(
    ("recovery_action", "automatic_convergence_safe"),
    [("rerender", False), (None, True), ("unknown", True)],
)
def test_unsafe_audiocompose_rerender_metadata_does_not_replace_render(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    recovery_action: str | None,
    automatic_convergence_safe: bool,
) -> None:
    request, _bundle = _persistent_inputs(tmp_path, monkeypatch)
    _install_default_inspections(monkeypatch)
    _install_complete_upstream_inspections(monkeypatch)
    monkeypatch.setattr(
        workflow,
        "inspect_bundle_composition",
        lambda *_args, **_kwargs: SimpleNamespace(
            state="error",
            recovery_action=recovery_action,
            automatic_convergence_safe=automatic_convergence_safe,
        ),
    )

    plan = Readio().inspect(request)
    steps = {step.stage: step for step in plan.steps}
    assert steps["render"].action == "reuse"
    assert steps["render"].force is False
    assert steps["compose"].action == "blocked"


@pytest.mark.parametrize("rebuild_from", [None, "compose"])
def test_stale_replacement_safe_composition_auto_recovers_and_exports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rebuild_from: str | None
) -> None:
    request, _bundle = _persistent_inputs(tmp_path, monkeypatch)
    if rebuild_from is not None:
        request = replace(request, rebuild_from=rebuild_from)
    _install_default_inspections(monkeypatch)
    _install_complete_upstream_inspections(monkeypatch)
    state = {"compose": False, "export": False}
    monkeypatch.setattr(
        workflow,
        "inspect_bundle_composition",
        lambda *_args, **_kwargs: SimpleNamespace(
            state="complete" if state["compose"] else "stale",
            reason="Previous VoiceRender handoff failure was repaired.",
            force_required=not state["compose"],
            replacement_safe=True,
            recovery_action="recompose",
            automatic_convergence_safe=True,
        ),
    )
    monkeypatch.setattr(
        workflow,
        "inspect_bundle_export",
        lambda *_args, **_kwargs: SimpleNamespace(
            state=("complete" if state["export"] else "not_started")
            if state["compose"]
            else "error",
            reason="Prior composition is unusable.",
        ),
    )

    plan = Readio().inspect(request)
    steps = {step.stage: step for step in plan.steps}
    assert steps["compose"].action == "replace"
    assert steps["compose"].state == "stale"
    assert steps["compose"].force is True
    assert steps["export"].action == "execute"
    assert steps["export"].details["inspection_deferred"] is True
    assert steps["export"].details["prior_inspection"].state == "error"
    assert request.rebuild_from == rebuild_from

    calls: list[tuple[str, object]] = []

    class RecordingService:
        def compose(self, _workspace: object, compose_request: object) -> None:
            calls.append(("compose", compose_request))
            state["compose"] = True

        def export(self, _workspace: object, export_request: object) -> None:
            calls.append(("export", export_request))
            state["export"] = True

    result = workflow.render_workflow(RecordingService(), request)

    assert [stage for stage, _request in calls] == ["compose", "export"]
    compose_request = calls[0][1]
    assert isinstance(compose_request, ComposeRequest)
    assert compose_request.force is True
    assert result.executed_stages == ("compose", "export")


@pytest.mark.parametrize(
    ("state", "replacement_safe"),
    [
        ("stale", False),
        ("stale", None),
        ("error", True),
        ("unknown", True),
        ("blocked", True),
    ],
)
@pytest.mark.parametrize("rebuild_from", [None, "compose"])
def test_unsafe_or_failed_composition_remains_blocked(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    state: str,
    replacement_safe: bool | None,
    rebuild_from: str | None,
) -> None:
    request, _bundle = _persistent_inputs(tmp_path, monkeypatch)
    if rebuild_from is not None:
        request = replace(request, rebuild_from=rebuild_from)
    _install_default_inspections(monkeypatch)
    _install_complete_upstream_inspections(monkeypatch)
    compose_inspection: dict[str, object] = {
        "state": state,
        "force_required": True,
        "reason": "Composition cannot be safely reused or replaced.",
    }
    if replacement_safe is not None:
        compose_inspection["replacement_safe"] = replacement_safe
    monkeypatch.setattr(
        workflow,
        "inspect_bundle_composition",
        lambda *_args, **_kwargs: compose_inspection,
    )
    calls: list[str] = []

    class RecordingService:
        def compose(self, *_args: object, **_kwargs: object) -> None:
            calls.append("compose")

    plan = Readio().inspect(request)
    compose_step = next(step for step in plan.steps if step.stage == "compose")
    assert compose_step.action == "blocked"
    assert not compose_step.force
    with pytest.raises(WorkflowStateError, match="compose"):
        workflow.render_workflow(RecordingService(), request)
    assert calls == []
