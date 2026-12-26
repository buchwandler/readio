from __future__ import annotations

import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

from readio import retention
from readio.retention import FinalOutputReceipt, RetentionArtifact, StorageInspection


def test_inspect_final_output_uses_receipt_without_composed_inputs(
    tmp_path: Path, monkeypatch
) -> None:
    output = tmp_path / "final.m4b"
    output.write_bytes(b"verified audio")
    identity = "sha256:" + "a" * 64
    request = SimpleNamespace(variant="variant")
    observed: list[tuple[Path, bool]] = []
    report = SimpleNamespace(
        variant="variant",
        output=output,
        export_identity=identity,
        state="complete",
        selected_chapters=("chapter-0001",),
        detail="verified",
    )

    def inspect(workspace, _request, *, verify_composed_inputs=True):
        observed.append((workspace.root, verify_composed_inputs))
        return report

    monkeypatch.setattr(retention, "inspect_bundle_export", inspect)

    receipt = retention.inspect_final_output(tmp_path, request)

    assert receipt.verified
    assert receipt.identity == identity
    assert observed == [(tmp_path, False)]


def test_cleanup_rechecks_receipt_and_prunes_only_selected_owner_artifacts(
    tmp_path: Path, monkeypatch
) -> None:
    output = tmp_path / "final.m4b"
    output.write_bytes(b"verified audio")
    identity = "sha256:" + "b" * 64
    receipt = FinalOutputReceipt(
        variant="variant",
        output=output,
        identity=identity,
        state="complete",
        selected_chapters=("chapter-0001",),
        detail="verified",
    )
    composition_inventory = SimpleNamespace(
        report_revision="sha256:" + "c" * 64,
        artifacts=(
            SimpleNamespace(
                artifact_id="compose-selected",
                unit_id="chapter-0001",
                availability="available",
            ),
            SimpleNamespace(
                artifact_id="compose-other",
                unit_id="chapter-0002",
                availability="available",
            ),
        ),
    )
    render_artifact = SimpleNamespace(artifact_id="render-selected", availability="available")
    owner_group = SimpleNamespace(
        chapter_id="chapter-0001",
        render_plan=object(),
        output_dir=tmp_path / "rendered",
        inventory=SimpleNamespace(
            manifest_revision="sha256:" + "d" * 64,
            artifacts=(render_artifact,),
        ),
    )
    inspection = StorageInspection(
        tmp_path,
        "variant",
        (
            RetentionArtifact(
                "audiocompose",
                "compose-selected",
                "chapter-0001",
                tmp_path / "compose.wav",
                "available",
                10,
            ),
            RetentionArtifact(
                "audiocompose",
                "compose-other",
                "chapter-0002",
                tmp_path / "other.wav",
                "available",
                20,
            ),
            RetentionArtifact(
                "voicerender",
                "render-selected",
                "chapter-0001",
                tmp_path / "render.wav",
                "available",
                30,
            ),
        ),
    )
    monkeypatch.setattr(retention, "inspect_storage", lambda *_args, **_kwargs: inspection)
    calls: list[tuple[str, object]] = []

    def inspect_composed(_root, *, variant):
        assert variant == "variant"
        return composition_inventory

    def prune_composed(_root, artifact_ids, **kwargs):
        calls.append(("audiocompose", kwargs))
        assert artifact_ids == ("compose-selected",)
        return SimpleNamespace(
            outcomes=(
                SimpleNamespace(
                    artifact_id="compose-selected",
                    status="pruned",
                    bytes_unlinked=10,
                    reason=None,
                ),
            )
        )

    def inspect_render(*_args, **_kwargs):
        return (owner_group,)

    def prune_render(_plan, _root, artifact_ids, **kwargs):
        calls.append(("voicerender", kwargs))
        assert artifact_ids == ("render-selected",)
        return SimpleNamespace(
            outcomes=(
                SimpleNamespace(
                    artifact_id="render-selected",
                    status="pruned",
                    bytes_unlinked=30,
                    detail=None,
                ),
            )
        )

    monkeypatch.setitem(
        sys.modules,
        "audiocompose",
        SimpleNamespace(
            inspect_composed_artifacts=inspect_composed,
            prune_composed_artifacts=prune_composed,
        ),
    )
    monkeypatch.setitem(
        sys.modules,
        "voicerender",
        SimpleNamespace(
            inspect_bundle_audio_artifacts=inspect_render,
            prune_render_artifacts=prune_render,
        ),
    )
    monkeypatch.setattr(
        retention,
        "inspect_bundle_export",
        lambda workspace, request, **_kwargs: SimpleNamespace(
            variant=request.variant,
            output=output,
            export_identity=identity,
            state="complete",
            selected_chapters=("chapter-0001",),
            detail="verified",
        ),
    )

    @contextmanager
    def export_lock(_path: Path) -> Iterator[None]:
        yield

    monkeypatch.setitem(
        sys.modules,
        "audioexport",
        SimpleNamespace(exclusive_export_lock=export_lock),
    )
    plan = retention.plan_cleanup(
        tmp_path,
        variant="variant",
        chapters="1",
        speech="all",
        policy="final",
        receipt=receipt,
        export_request=SimpleNamespace(variant="variant"),
    )

    assert plan.composition_artifact_ids == ("compose-selected",)
    assert plan.render_groups[0].artifact_ids == ("render-selected",)
    assert plan.reclaimable_bytes == 40
    assert plan.to_dict()["reclaimable_bytes"] == 40
    result = retention.execute_cleanup(plan, lock_held=True)

    assert result.status == "completed"
    assert result.final_verified
    assert result.bytes_unlinked == 40
    assert [owner for owner, _kwargs in calls] == ["audiocompose", "voicerender"]
    compose_options = calls[0][1]
    assert compose_options["protected_paths"] == (output,)
    assert compose_options["authorizing_final_receipt"] == identity
    render_options = calls[1][1]
    assert render_options["authorizing_final_receipt"] == identity


def test_changed_final_receipt_blocks_cleanup_before_owner_deletion(
    tmp_path: Path, monkeypatch
) -> None:
    output = tmp_path / "final.m4b"
    output.write_bytes(b"verified audio")
    receipt = FinalOutputReceipt(
        variant="variant",
        output=output,
        identity="sha256:" + "e" * 64,
        state="complete",
        selected_chapters=("chapter-0001",),
        detail="verified",
    )
    plan = retention.CleanupPlan(
        workspace=tmp_path,
        variant="variant",
        chapters="1",
        speech="all",
        policy="rendered",
        receipt=receipt,
        export_request=SimpleNamespace(variant="variant"),
        composition_dir=tmp_path / "compose",
        composition_revision="sha256:" + "f" * 64,
        composition_artifact_ids=("owned",),
        render_groups=(),
        inspection=StorageInspection(tmp_path, "variant", ()),
    )
    monkeypatch.setattr(
        retention,
        "inspect_bundle_export",
        lambda *_args, **_kwargs: SimpleNamespace(
            variant="variant",
            output=output,
            export_identity="sha256:" + "0" * 64,
            state="stale",
            selected_chapters=("chapter-0001",),
            detail="changed",
        ),
    )

    @contextmanager
    def export_lock(_path: Path) -> Iterator[None]:
        yield

    monkeypatch.setitem(
        sys.modules,
        "audioexport",
        SimpleNamespace(exclusive_export_lock=export_lock),
    )

    result = retention.execute_cleanup(plan, lock_held=True)

    assert result.status == "skipped"
    assert not result.final_verified
    assert not result.events
    assert "retained" in result.warnings[0]


def test_readio_retention_facade_preserves_scoped_request(tmp_path: Path, monkeypatch) -> None:
    from readio import render_workflow
    from readio.api import Readio

    workspace = tmp_path / "book.ssmd-bundle"
    roots = SimpleNamespace(
        renderplan_root=tmp_path / "renderplan",
        voicerender_root=tmp_path / "voicerender",
        output_root=tmp_path / "audiocompose",
    )
    request = SimpleNamespace(
        variant="narrator",
        chapters="1-2",
        voice_render=SimpleNamespace(speech="2"),
        composition=roots,
    )
    resolved = SimpleNamespace(
        policy=SimpleNamespace(root=workspace),
        cleanup=lambda: cleanups.append("cleanup"),
    )
    cleanups: list[str] = []
    export_request = SimpleNamespace(variant="narrator")
    receipt = SimpleNamespace(verified=True, output=tmp_path / "book.m4b")
    storage = StorageInspection(workspace, "narrator", ())
    plan = object()
    observed: list[tuple[str, Path, dict[str, object]]] = []

    monkeypatch.setattr(render_workflow, "_resolve", lambda _request: resolved)
    monkeypatch.setattr(
        render_workflow,
        "_export_request",
        lambda _resolved, _request, _variant, _chapters: export_request,
    )
    monkeypatch.setattr(
        render_workflow,
        "inspect_final_output",
        lambda _workspace, _request: receipt,
    )

    def inspect_storage(workspace_path: Path, **kwargs: object) -> StorageInspection:
        observed.append(("inspect", workspace_path, kwargs))
        return storage

    def plan_cleanup(workspace_path: Path, **kwargs: object) -> object:
        observed.append(("plan", workspace_path, kwargs))
        return plan

    monkeypatch.setattr(render_workflow, "inspect_storage", inspect_storage)
    monkeypatch.setattr(render_workflow, "plan_cleanup", plan_cleanup)

    readio = Readio()
    actual_receipt, actual_storage = readio.inspect_audio_storage(request)
    actual_plan = readio.plan_audio_cleanup(request, "final")

    assert actual_receipt is receipt
    assert actual_storage is storage
    assert actual_plan is plan
    assert observed[0] == (
        "inspect",
        workspace,
        {
            "variant": "narrator",
            "chapters": "1-2",
            "speech": "2",
            "renderplan_root": roots.renderplan_root,
            "voicerender_root": roots.voicerender_root,
            "audiocompose_root": roots.output_root,
        },
    )
    assert observed[1] == (
        "plan",
        workspace,
        {
            "variant": "narrator",
            "chapters": "1-2",
            "speech": "2",
            "policy": "final",
            "receipt": receipt,
            "export_request": export_request,
            "renderplan_root": roots.renderplan_root,
            "voicerender_root": roots.voicerender_root,
            "audiocompose_root": roots.output_root,
        },
    )
    assert cleanups == ["cleanup", "cleanup"]
