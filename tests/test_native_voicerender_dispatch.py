from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal

import pytest
import voicerender

from readio.api.types import VoiceRenderRequest
from readio.errors import WorkflowStageError
from readio.pipeline import render
from readio.workspace import WorkspaceRef


def _workspace(tmp_path: Path, kind: Literal["document", "book"]) -> WorkspaceRef:
    return WorkspaceRef(root=tmp_path / "source.ssmd-bundle", kind=kind)


@pytest.mark.parametrize("kind", ["document", "book"])
def test_render_forwards_bundle_options_for_both_kinds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: Literal["document", "book"]
) -> None:
    workspace = _workspace(tmp_path, kind)
    rendered = object()
    event = SimpleNamespace(completed=2, total=5, message="segment rendered")
    captured: dict[str, Any] = {}
    normalized: list[object] = []

    def render_bundle(path: Path, **kwargs: Any) -> object:
        captured.update(path=path, **kwargs)
        kwargs["on_progress"](event)
        return rendered

    monkeypatch.setattr(voicerender, "render_bundle", render_bundle)
    actual = render(
        workspace,
        VoiceRenderRequest(
            variant="narration--exact-hash",
            chapters="5-17",
            speech="selected",
            renderplan_root=tmp_path / "renderplan-custom",
            output_root=tmp_path / "rendered-custom",
            cache_dir=tmp_path / "cache-custom",
            force=True,
            reset_stale_output=True,
            fail_fast=True,
            emphasis_policy="defer-to-compose",
        ),
        on_event=normalized.append,
    )

    assert actual is rendered
    assert captured["path"] == workspace.root
    assert captured["variant"] == "narration--exact-hash"
    assert captured["chapters"] == "5-17"
    assert captured["speech"] == "selected"
    assert captured["renderplan_root"] == tmp_path / "renderplan-custom"
    assert captured["output_root"] == tmp_path / "rendered-custom"
    assert captured["cache_dir"] == tmp_path / "cache-custom"
    assert captured["force"] is True
    assert captured["reset_stale"] is True
    assert captured["fail_fast"] is True
    assert captured["emphasis_policy"] == "defer-to-compose"
    assert normalized[0].stage == "render"
    assert normalized[0].current == 2
    assert normalized[0].total == 5
    assert normalized[0].source is event


def test_render_raises_for_failed_book_bundle_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = _workspace(tmp_path, "book")
    error_message = (
        "Engine returned invalid rendered speech:\n"
        "audio exceeds PCM full-scale range [-1, 1] (peak=1.074020)"
    )
    outcome = SimpleNamespace(
        status="failed",
        error_code="synthesis.backend_error",
        error_type="EngineBackendError",
        error_message=error_message,
        error_engine="kokoro",
        error_segment_number=29,
        error_segment_id="segment-29",
        error_stage="synthesis",
        error_root_cause_type="EngineBackendError",
        error_root_cause_message="PCM output exceeded full scale",
        render_diagnostics=tmp_path / "render-diagnostics.json",
        id="chapter-id",
        source_number=5,
        rendered=28,
        reused=0,
        available_speech=266,
    )
    book = SimpleNamespace(
        outcomes=(outcome,),
        failed=1,
        partial_chapters=0,
        exit_code=1,
    )
    result = voicerender.BundleRenderResult(kind="book", value=book)
    monkeypatch.setattr(voicerender, "render_bundle", lambda *_args, **_kwargs: result)
    request = VoiceRenderRequest(variant="narration--exact-hash")

    with pytest.raises(WorkflowStageError) as caught:
        render(workspace, request)

    error = caught.value
    assert error.code == "stage_failed"
    assert error.stage == "render"
    assert error.package == "voicerender"
    assert error.selector == "chapter 5, speech 29"
    assert error.details["specialist_code"] == "synthesis.backend_error"
    assert error.details["specialist_error_type"] == "EngineBackendError"
    assert error.details["error_engine"] == "kokoro"
    assert error.details["error_segment_number"] == 29
    assert error.details["render_diagnostics"] == str(tmp_path / "render-diagnostics.json")
    assert error.details["failed_chapters"] == 1
    assert str(error.cause) == error_message


def test_render_raises_for_failed_document_bundle_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = _workspace(tmp_path, "document")
    document = SimpleNamespace(
        status="failed",
        error_code="synthesis.backend_error",
        error_type="EngineBackendError",
        error_message="Engine returned invalid rendered speech: PCM peak exceeded full scale",
        error_engine="kokoro",
        error_segment_number=29,
        error_segment_id="segment-29",
        error_stage="synthesis",
        error_root_cause_type="EngineBackendError",
        error_root_cause_message="PCM output exceeded full scale",
        render_diagnostics=tmp_path / "render-diagnostics.json",
        exit_code=1,
    )
    result = voicerender.BundleRenderResult(kind="document", value=document)
    monkeypatch.setattr(voicerender, "render_bundle", lambda *_args, **_kwargs: result)

    with pytest.raises(WorkflowStageError) as caught:
        render(workspace, VoiceRenderRequest(variant="narration--exact-hash"))

    error = caught.value
    assert error.code == "stage_failed"
    assert error.stage == "render"
    assert error.package == "voicerender"
    assert error.selector == "speech 29"
    assert error.details["status"] == "failed"
    assert error.details["specialist_code"] == "synthesis.backend_error"
    assert error.details["error_root_cause_type"] == "EngineBackendError"
