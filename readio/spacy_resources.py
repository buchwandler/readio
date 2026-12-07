"""Readio-owned inspection and explicit provisioning of local spaCy models."""

from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import dataclass
from importlib import import_module
from importlib.metadata import PackageNotFoundError, version
from typing import Literal

from utterplan.spacy_models import resolve_spacy_model

from readio.errors import ReadioError

SpacyTier = Literal["sm", "md", "lg", "trf"]


_SPACY_MODEL_TIERS: tuple[SpacyTier, ...] = ("sm", "md", "lg", "trf")

_DIAGNOSTIC_TAIL_LIMIT = 4000
_SPACY_VERIFY_SCRIPT = """
import importlib.metadata
import json
import sys

model = sys.argv[1]
spacy_version = importlib.metadata.version("spacy")
model_version = importlib.metadata.version(model)

import spacy

spacy.load(model)
print(
    json.dumps(
        {
            "ok": True,
            "spacy_version": spacy_version,
            "model_version": model_version,
        }
    )
)
"""


@dataclass(frozen=True, slots=True)
class SpacyModelInfo:
    language: str
    tier: SpacyTier
    model: str
    installed: bool
    spacy_version: str | None
    model_version: str | None


class SpacyProvisioningError(ReadioError):
    """A failed spaCy model installation with bounded, structured diagnostics."""

    code = "spacy_model_provisioning_failed"

    def __init__(
        self,
        language: str,
        tier: SpacyTier,
        model: str,
        *,
        installer_exit_code: int,
        installer_stdout_tail: str | None,
        installer_stderr_tail: str | None,
        verification_stdout_tail: str | None = None,
        verification_failed: bool = False,
        verification_stderr_tail: str | None = None,
    ) -> None:
        stage = "fresh-process verification" if verification_failed else "installer"
        message = f"spaCy model {model!r} {stage} failed"
        diagnostic = verification_stderr_tail or verification_stdout_tail
        if diagnostic is None and not verification_failed:
            diagnostic = installer_stderr_tail or installer_stdout_tail
        if diagnostic:
            message = f"{message}: {diagnostic}"
        super().__init__(message)
        self.language = language
        self.tier = tier
        self.model = model
        self.installer_exit_code = installer_exit_code
        self.verification_failed = verification_failed
        self.installer_stdout_tail = installer_stdout_tail
        self.installer_stderr_tail = installer_stderr_tail
        self.verification_stdout_tail = verification_stdout_tail
        self.verification_stderr_tail = verification_stderr_tail
        self.details = {
            "language": language,
            "tier": tier,
            "model": model,
            "installer_exit_code": installer_exit_code,
            "installer_stdout_tail": installer_stdout_tail,
            "installer_stderr_tail": installer_stderr_tail,
            "verification_failed": verification_failed,
            "verification_stdout_tail": verification_stdout_tail,
            "verification_stderr_tail": verification_stderr_tail,
        }


def _distribution_version(package: str) -> str | None:
    try:
        return version(package)
    except PackageNotFoundError:
        return None


def _load_model(model: str) -> None:
    spacy = import_module("spacy")
    spacy.load(model)


def list_spacy_models(language: str) -> tuple[SpacyModelInfo, ...]:
    """List concrete spaCy model packages using distribution metadata only."""
    spacy_version = _distribution_version("spacy")
    models: list[SpacyModelInfo] = []
    for tier in _SPACY_MODEL_TIERS:
        model = resolve_spacy_model(language, tier)
        model_version = _distribution_version(model)
        models.append(
            SpacyModelInfo(
                language=language,
                tier=tier,
                model=model,
                installed=model_version is not None,
                spacy_version=spacy_version,
                model_version=model_version,
            )
        )
    return tuple(models)


def inspect_spacy_model(language: str, tier: SpacyTier) -> SpacyModelInfo:
    """Inspect whether the resolved local model is installed and loadable."""
    model = resolve_spacy_model(language, tier)
    spacy_version = _distribution_version("spacy")
    model_version = _distribution_version(model)
    installed = spacy_version is not None and model_version is not None
    if installed:
        _load_model(model)
    return SpacyModelInfo(
        language=language,
        tier=tier,
        model=model,
        installed=installed,
        spacy_version=spacy_version,
        model_version=model_version if installed else None,
    )


def _diagnostic_tail(value: str | None) -> str | None:
    if not value:
        return None
    value = value.strip()
    return value[-_DIAGNOSTIC_TAIL_LIMIT:] if value else None


class _SpacyVerificationError(RuntimeError):
    def __init__(self, stdout_tail: str | None, stderr_tail: str | None) -> None:
        message = stderr_tail or stdout_tail or "child process returned invalid verification output"
        super().__init__(message)
        self.stdout_tail = stdout_tail
        self.stderr_tail = stderr_tail


def _verify_spacy_model_in_fresh_process(model: str) -> tuple[str, str]:
    """Verify installed distributions and model loading in a new interpreter."""
    completed = subprocess.run(
        [sys.executable, "-c", _SPACY_VERIFY_SCRIPT, model],
        check=False,
        capture_output=True,
        text=True,
    )
    stdout_tail = _diagnostic_tail(completed.stdout)
    stderr_tail = _diagnostic_tail(completed.stderr)
    if completed.returncode != 0:
        raise _SpacyVerificationError(stdout_tail, stderr_tail)

    try:
        result = json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        raise _SpacyVerificationError(stdout_tail, stderr_tail) from error
    if (
        not isinstance(result, dict)
        or result.get("ok") is not True
        or not isinstance(result.get("spacy_version"), str)
        or not isinstance(result.get("model_version"), str)
    ):
        raise _SpacyVerificationError(stdout_tail, stderr_tail)
    return result["spacy_version"], result["model_version"]


def ensure_spacy_model(
    language: str,
    tier: SpacyTier,
    *,
    offline: bool = False,
) -> SpacyModelInfo:
    """Return a loadable model, explicitly downloading it when allowed."""
    info = inspect_spacy_model(language, tier)
    if info.installed:
        return info
    if offline:
        raise RuntimeError(
            f"spaCy model {info.model!r} is not installed and offline mode is enabled"
        )
    if info.spacy_version is None:
        raise RuntimeError('spaCy is not installed; install Readio with the "spacy" extra first')

    installer = subprocess.run(
        [sys.executable, "-m", "spacy", "download", info.model],
        check=False,
        capture_output=True,
        text=True,
    )
    installer_stdout_tail = _diagnostic_tail(installer.stdout)
    installer_stderr_tail = _diagnostic_tail(installer.stderr)
    if installer.returncode != 0:
        raise SpacyProvisioningError(
            language,
            tier,
            info.model,
            installer_exit_code=installer.returncode,
            installer_stdout_tail=installer_stdout_tail,
            installer_stderr_tail=installer_stderr_tail,
        )

    try:
        spacy_version, model_version = _verify_spacy_model_in_fresh_process(info.model)
    except _SpacyVerificationError as error:
        raise SpacyProvisioningError(
            language,
            tier,
            info.model,
            installer_exit_code=installer.returncode,
            installer_stdout_tail=installer_stdout_tail,
            installer_stderr_tail=installer_stderr_tail,
            verification_failed=True,
            verification_stdout_tail=error.stdout_tail,
            verification_stderr_tail=error.stderr_tail,
        ) from error
    return SpacyModelInfo(
        language=language,
        tier=tier,
        model=info.model,
        installed=True,
        spacy_version=spacy_version,
        model_version=model_version,
    )


__all__ = [
    "SpacyModelInfo",
    "SpacyProvisioningError",
    "ensure_spacy_model",
    "inspect_spacy_model",
    "list_spacy_models",
]
