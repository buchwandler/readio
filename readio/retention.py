"""Verified inventory, cleanup planning, and workspace serialization for audio retention."""

from __future__ import annotations

import hashlib
import os
import stat
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from functools import wraps
from pathlib import Path
from typing import Any, Literal, TypeVar, cast

from readio.errors import ReadioError
from readio.integrations.audioexport import inspect_bundle_export

RetentionPolicy = Literal["final", "rendered", "all"]
T = TypeVar("T")


@dataclass(frozen=True, slots=True)
class FinalOutputReceipt:
    variant: str
    output: Path | None
    identity: str | None
    state: str
    selected_chapters: tuple[str, ...]
    detail: str | None

    @property
    def verified(self) -> bool:
        return (
            self.state == "complete"
            and self.identity is not None
            and self.identity.startswith("sha256:")
            and self.output is not None
            and self.output.is_file()
            and not self.output.is_symlink()
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "verified": self.verified,
            "variant": self.variant,
            "output": str(self.output) if self.output is not None else None,
            "identity": self.identity,
            "state": self.state,
            "selected_chapters": list(self.selected_chapters),
            "detail": self.detail,
        }


@dataclass(frozen=True, slots=True)
class RetentionArtifact:
    owner: str
    artifact_id: str
    scope: str
    path: Path
    availability: str
    size_bytes: int | None
    reason: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "owner": self.owner,
            "artifact_id": self.artifact_id,
            "scope": self.scope,
            "path": str(self.path),
            "availability": self.availability,
            "size_bytes": self.size_bytes,
            "reason": self.reason,
        }


@dataclass(frozen=True, slots=True)
class StorageInspection:
    workspace: Path
    variant: str
    artifacts: tuple[RetentionArtifact, ...]
    errors: tuple[str, ...] = ()

    @property
    def reclaimable_bytes(self) -> int:
        return sum(
            artifact.size_bytes or 0
            for artifact in self.artifacts
            if artifact.availability == "available"
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "workspace": str(self.workspace),
            "variant": self.variant,
            "artifact_count": len(self.artifacts),
            "reclaimable_bytes": self.reclaimable_bytes,
            "artifacts": [artifact.to_dict() for artifact in self.artifacts],
            "errors": list(self.errors),
        }


@dataclass(frozen=True, slots=True)
class _RenderOwnerGroup:
    chapter_id: str
    render_plan: Any
    output_dir: Path
    manifest_revision: str
    artifact_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class CleanupPlan:
    workspace: Path
    variant: str
    chapters: str
    speech: str
    policy: RetentionPolicy
    receipt: FinalOutputReceipt
    export_request: Any
    composition_dir: Path
    composition_revision: str | None
    composition_artifact_ids: tuple[str, ...]
    render_groups: tuple[_RenderOwnerGroup, ...]
    inspection: StorageInspection

    @property
    def reclaimable_bytes(self) -> int:
        candidates = {
            ("audiocompose", artifact_id) for artifact_id in self.composition_artifact_ids
        }
        candidates.update(
            ("voicerender", artifact_id)
            for group in self.render_groups
            for artifact_id in group.artifact_ids
        )
        return sum(
            artifact.size_bytes or 0
            for artifact in self.inspection.artifacts
            if (artifact.owner, artifact.artifact_id) in candidates
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "workspace": str(self.workspace),
            "variant": self.variant,
            "chapters": self.chapters,
            "policy": self.policy,
            "receipt": self.receipt.to_dict(),
            "candidate_artifact_ids": {
                "audiocompose": list(self.composition_artifact_ids),
                "voicerender": {
                    group.chapter_id: list(group.artifact_ids) for group in self.render_groups
                },
            },
            "reclaimable_bytes": self.reclaimable_bytes,
            "inspection_errors": list(self.inspection.errors),
        }


@dataclass(frozen=True, slots=True)
class CleanupResult:
    policy: RetentionPolicy
    status: Literal["completed", "partial", "skipped"]
    final_verified: bool
    receipt_identity: str | None
    bytes_unlinked: int
    events: tuple[dict[str, object], ...]
    warnings: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "policy": self.policy,
            "status": self.status,
            "final_verified": self.final_verified,
            "receipt_identity": self.receipt_identity,
            "bytes_unlinked": self.bytes_unlinked,
            "events": list(self.events),
            "warnings": list(self.warnings),
        }


def _workspace_ref(root: Path) -> Any:
    class Workspace:
        def __init__(self, value: Path) -> None:
            self.root = value

    return Workspace(root)


def inspect_final_output(workspace: Path, request: Any) -> FinalOutputReceipt:
    """Verify a final export receipt without requiring intermediate WAVs to exist."""
    report = inspect_bundle_export(_workspace_ref(workspace), request, verify_composed_inputs=False)
    output = getattr(report, "output", None)
    identity = getattr(report, "export_identity", None)
    selected = getattr(report, "selected_chapters", ())
    return FinalOutputReceipt(
        variant=str(getattr(report, "variant", request.variant)),
        output=Path(output) if output is not None else None,
        identity=identity if isinstance(identity, str) else None,
        state=str(getattr(report, "state", "unknown")),
        selected_chapters=tuple(selected) if isinstance(selected, (tuple, list)) else (),
        detail=getattr(report, "detail", None),
    )


def _resolve_root(value: Path | None, workspace: Path, name: str) -> Path:
    return (value if value is not None else workspace / name).expanduser().resolve(strict=False)


def inspect_storage(
    workspace: Path,
    *,
    variant: str,
    chapters: str = "all",
    speech: str = "all",
    renderplan_root: Path | None = None,
    voicerender_root: Path | None = None,
    audiocompose_root: Path | None = None,
) -> StorageInspection:
    """Inspect specialist-owned intermediates without following unowned paths."""
    workspace = workspace.expanduser().resolve(strict=False)
    compose_root = _resolve_root(audiocompose_root, workspace, "audiocompose") / variant
    renderplan = _resolve_root(renderplan_root, workspace, "renderplan")
    voice_root = _resolve_root(voicerender_root, workspace, "voicerender")
    artifacts: list[RetentionArtifact] = []
    errors: list[str] = []

    try:
        import audiocompose

        inventory = cast(Any, audiocompose).inspect_composed_artifacts(
            compose_root, variant=variant
        )
        for item in inventory.artifacts:
            artifacts.append(
                RetentionArtifact(
                    owner="audiocompose",
                    artifact_id=item.artifact_id,
                    scope=item.unit_id,
                    path=compose_root / item.relative_path,
                    availability=item.availability,
                    size_bytes=item.size_bytes,
                    reason=item.reason,
                )
            )
    except Exception as exc:  # noqa: BLE001 - any uncertain owner state blocks cleanup
        errors.append(f"AudioCompose inventory unavailable: {exc}")

    try:
        import voicerender

        inventories = cast(Any, voicerender).inspect_bundle_audio_artifacts(
            workspace,
            variant=variant,
            chapters=chapters,
            speech=speech,
            renderplan_root=renderplan,
            output_root=voice_root,
        )
        for group in inventories:
            for item in group.inventory.artifacts:
                artifacts.append(
                    RetentionArtifact(
                        owner="voicerender",
                        artifact_id=item.artifact_id,
                        scope=group.chapter_id,
                        path=group.output_dir / item.relative_path,
                        availability=item.availability,
                        size_bytes=item.size_bytes,
                    )
                )
    except Exception as exc:  # noqa: BLE001 - any uncertain owner state blocks cleanup
        errors.append(f"VoiceRender inventory unavailable: {exc}")

    return StorageInspection(workspace, variant, tuple(artifacts), tuple(errors))


def has_confirmed_pruned_intermediates(
    workspace: Path,
    *,
    selected_chapters: tuple[str, ...] | None = None,
    variant: str,
    chapters: str = "all",
    speech: str = "all",
    renderplan_root: Path | None = None,
    voicerender_root: Path | None = None,
    audiocompose_root: Path | None = None,
) -> bool:
    inspection = inspect_storage(
        workspace,
        variant=variant,
        chapters=chapters,
        speech=speech,
        renderplan_root=renderplan_root,
        voicerender_root=voicerender_root,
        audiocompose_root=audiocompose_root,
    )
    artifacts = inspection.artifacts
    if selected_chapters is not None:
        selected = set(selected_chapters)
        artifacts = tuple(item for item in artifacts if item.scope in selected)
    if inspection.errors or not artifacts:
        return False
    if not any(item.owner == "voicerender" for item in artifacts):
        return False
    if any(item.availability not in {"available", "pruned"} for item in artifacts):
        return False

    try:
        import voicerender

        render_inspection = voicerender.inspect_bundle_render(
            workspace,
            variant=variant,
            chapters=chapters,
            speech=speech,
            renderplan_root=_resolve_root(renderplan_root, workspace, "renderplan"),
            output_root=_resolve_root(voicerender_root, workspace, "voicerender"),
        )
    except Exception:  # noqa: BLE001 - unverifiable selection must not reuse cached final output
        return False
    occurrences = getattr(render_inspection, "occurrences", ())
    if not occurrences:
        return False
    pruned = any(item.availability == "pruned" for item in artifacts)
    for occurrence in occurrences:
        if occurrence.state == "reusable":
            continue
        detail = occurrence.detail or ""
        if occurrence.state == "missing" and "intentionally pruned" in detail.casefold():
            pruned = True
            continue
        return False
    return pruned


def plan_cleanup(
    workspace: Path,
    *,
    variant: str,
    chapters: str,
    speech: str,
    policy: RetentionPolicy,
    receipt: FinalOutputReceipt,
    export_request: Any,
    renderplan_root: Path | None = None,
    voicerender_root: Path | None = None,
    audiocompose_root: Path | None = None,
) -> CleanupPlan:
    if policy not in {"final", "rendered", "all"}:
        raise ValueError(f"unsupported retention policy: {policy!r}")
    if not receipt.verified:
        raise ReadioError("Audio retention requires a verified final AudioExport receipt")
    workspace = workspace.expanduser().resolve(strict=False)
    compose_root = _resolve_root(audiocompose_root, workspace, "audiocompose") / variant
    inspection = inspect_storage(
        workspace,
        variant=variant,
        chapters=chapters,
        speech=speech,
        renderplan_root=renderplan_root,
        voicerender_root=voicerender_root,
        audiocompose_root=audiocompose_root,
    )
    if inspection.errors:
        raise ReadioError(
            "Audio retention inventory is incomplete: " + "; ".join(inspection.errors)
        )

    selected = set(receipt.selected_chapters)
    if not selected:
        raise ReadioError("AudioExport receipt does not identify a cleanup selection")
    import audiocompose

    composition_inventory = cast(Any, audiocompose).inspect_composed_artifacts(
        compose_root, variant=variant
    )
    composed = tuple(item for item in composition_inventory.artifacts if item.unit_id in selected)
    composition_revision = composition_inventory.report_revision
    composition_ids = (
        tuple(item.artifact_id for item in composed if item.availability == "available")
        if policy != "all"
        else ()
    )
    render_groups: tuple[_RenderOwnerGroup, ...] = ()
    if policy == "final":
        import voicerender

        owner_groups = cast(Any, voicerender).inspect_bundle_audio_artifacts(
            workspace,
            variant=variant,
            chapters=chapters,
            speech=speech,
            renderplan_root=_resolve_root(renderplan_root, workspace, "renderplan"),
            output_root=_resolve_root(voicerender_root, workspace, "voicerender"),
        )
        render_groups = tuple(
            _RenderOwnerGroup(
                chapter_id=group.chapter_id,
                render_plan=group.render_plan,
                output_dir=group.output_dir,
                manifest_revision=group.inventory.manifest_revision,
                artifact_ids=tuple(
                    item.artifact_id
                    for item in group.inventory.artifacts
                    if item.availability == "available"
                ),
            )
            for group in owner_groups
            if group.inventory.manifest_revision is not None
            and any(item.availability == "available" for item in group.inventory.artifacts)
        )
    return CleanupPlan(
        workspace=workspace,
        variant=variant,
        chapters=chapters,
        speech=speech,
        policy=policy,
        receipt=receipt,
        export_request=export_request,
        composition_dir=compose_root,
        composition_revision=composition_revision,
        composition_artifact_ids=composition_ids,
        render_groups=render_groups,
        inspection=inspection,
    )


def _verify_receipt(plan: CleanupPlan) -> FinalOutputReceipt:
    return inspect_final_output(plan.workspace, plan.export_request)


def execute_cleanup(plan: CleanupPlan, *, lock_held: bool = False) -> CleanupResult:
    """Delete only planned owner artifacts after rechecking the final receipt."""
    if plan.policy == "all":
        return CleanupResult("all", "skipped", plan.receipt.verified, plan.receipt.identity, 0, ())
    if not lock_held:
        with exclusive_workflow_lock(plan.workspace):
            return execute_cleanup(plan, lock_held=True)
    if not plan.composition_artifact_ids and not plan.render_groups:
        return CleanupResult(
            plan.policy,
            "skipped",
            plan.receipt.verified,
            plan.receipt.identity,
            0,
            (),
            ("No verified available intermediate artifacts were found.",),
        )
    try:
        if plan.receipt.output is None:
            raise ReadioError("Final output path is unavailable")
        import audioexport

        with audioexport.exclusive_export_lock(plan.receipt.output):
            return _execute_cleanup_with_export_lock(plan)
    except Exception as exc:  # noqa: BLE001 - lock uncertainty must retain every intermediate
        return CleanupResult(
            plan.policy,
            "skipped",
            plan.receipt.verified,
            plan.receipt.identity,
            0,
            (),
            (f"Could not lock the final output; intermediates were retained: {exc}",),
        )


def _execute_cleanup_with_export_lock(plan: CleanupPlan) -> CleanupResult:
    warnings: list[str] = []
    events: list[dict[str, object]] = []
    before = _verify_receipt(plan)
    if (
        not before.verified
        or before.identity != plan.receipt.identity
        or before.output != plan.receipt.output
    ):
        return CleanupResult(
            plan.policy,
            "skipped",
            False,
            plan.receipt.identity,
            0,
            (),
            ("Final receipt changed or is no longer verifiable; intermediates were retained.",),
        )

    composition_safe = True
    if plan.composition_artifact_ids:
        try:
            import audiocompose

            result = cast(Any, audiocompose).prune_composed_artifacts(
                plan.composition_dir,
                plan.composition_artifact_ids,
                variant=plan.variant,
                protected_paths=(plan.receipt.output,),
                expected_report_revision=plan.composition_revision,
                policy="final",
                authorizing_final_receipt=plan.receipt.identity,
                scope=f"readio:{plan.variant}:{plan.chapters}",
            )
            events.extend(
                {
                    "owner": "audiocompose",
                    "artifact_id": item.artifact_id,
                    "status": item.status,
                    "bytes_unlinked": item.bytes_unlinked,
                    "reason": item.reason,
                }
                for item in result.outcomes
            )
            composition_safe = all(
                item.status in {"pruned", "already_pruned"} for item in result.outcomes
            )
        except Exception as exc:  # noqa: BLE001 - keep remaining intermediates on owner uncertainty
            composition_safe = False
            warnings.append(f"AudioCompose cleanup was not completed: {exc}")

    if plan.policy == "final" and composition_safe:
        try:
            import voicerender

            for group in plan.render_groups:
                try:
                    result = cast(Any, voicerender).prune_render_artifacts(
                        group.render_plan,
                        group.output_dir,
                        group.artifact_ids,
                        expected_manifest_revision=group.manifest_revision,
                        policy="final",
                        authorizing_final_receipt=plan.receipt.identity,
                        scope=group.chapter_id,
                    )
                    events.extend(
                        {
                            "owner": "voicerender",
                            "scope": group.chapter_id,
                            "artifact_id": item.artifact_id,
                            "status": item.status,
                            "bytes_unlinked": item.bytes_unlinked,
                            "detail": item.detail,
                        }
                        for item in result.outcomes
                    )
                except Exception as exc:  # noqa: BLE001 - owner failure is recorded, never broadened
                    warnings.append(
                        f"VoiceRender cleanup for {group.chapter_id} was not completed: {exc}"
                    )
        except Exception as exc:  # noqa: BLE001
            warnings.append(f"VoiceRender cleanup is unavailable: {exc}")
    elif plan.policy == "final" and not composition_safe:
        warnings.append(
            "VoiceRender cleanup was skipped because AudioCompose cleanup was uncertain."
        )

    after = _verify_receipt(plan)
    if not after.verified or after.identity != plan.receipt.identity:
        warnings.append("Final output receipt changed during cleanup.")
    bytes_unlinked = sum(cast(int, event.get("bytes_unlinked", 0)) for event in events)
    status: Literal["completed", "partial", "skipped"] = (
        "partial"
        if warnings
        or any(event.get("status") not in {"pruned", "already_pruned"} for event in events)
        else "completed"
    )
    return CleanupResult(
        plan.policy,
        status,
        after.verified and after.identity == plan.receipt.identity,
        plan.receipt.identity,
        bytes_unlinked,
        tuple(events),
        tuple(warnings),
    )


@contextmanager
def exclusive_workflow_lock(workspace: Path) -> Iterator[None]:
    """Serialize complete Readio workflows and retention operations per workspace."""
    canonical = workspace.expanduser().resolve(strict=False)
    lock_dir = Path(tempfile.gettempdir()) / "readio-workflow-locks"
    lock_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not stat.S_ISDIR(lock_dir.lstat().st_mode):
        raise ReadioError("refusing unsafe Readio workflow lock directory")
    lock_name = hashlib.sha256(os.fsencode(str(canonical))).hexdigest() + ".lock"
    descriptor = os.open(
        lock_dir / lock_name,
        os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0),
        0o600,
    )
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ReadioError("refusing unsafe Readio workflow lock")
        try:
            import fcntl
        except ImportError:
            import msvcrt

            if info.st_size == 0:
                os.write(descriptor, b"\0")
            os.lseek(descriptor, 0, os.SEEK_SET)
            cast(Any, msvcrt).locking(descriptor, cast(Any, msvcrt).LK_LOCK, 1)
            try:
                yield
            finally:
                os.lseek(descriptor, 0, os.SEEK_SET)
                cast(Any, msvcrt).locking(descriptor, cast(Any, msvcrt).LK_UNLCK, 1)
        else:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
    finally:
        os.close(descriptor)


def workflow_locked(function: Callable[..., T]) -> Callable[..., T]:
    """Lock persistent bundle workflows while leaving ephemeral workspaces independent."""

    @wraps(function)
    def wrapped(service: Any, request: Any, *args: Any, **kwargs: Any) -> T:
        candidate = request.bundle
        if candidate is None:
            source = Path(request.source).expanduser()
            if source.name.casefold().endswith((".ssmd-bundle", ".ssmd-bundle.zip")):
                candidate = source
        if candidate is None:
            return function(service, request, *args, **kwargs)
        with exclusive_workflow_lock(Path(candidate)):
            return function(service, request, *args, **kwargs)

    return wrapped
