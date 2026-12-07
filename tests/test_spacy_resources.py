from __future__ import annotations

import subprocess
import sys

import pytest

from readio import spacy_resources
from readio.api import (
    SpacyModelInfo,
    SpacyProvisioningError,
    ensure_spacy_model,
    inspect_spacy_model,
    list_spacy_models,
)


def _info(
    *,
    installed: bool,
    spacy_version: str | None = "3.8.0",
    model_version: str | None = None,
) -> SpacyModelInfo:
    return SpacyModelInfo(
        language="en-US",
        tier="sm",
        model="en_core_web_sm",
        installed=installed,
        spacy_version=spacy_version,
        model_version=model_version,
    )


def test_public_api_exposes_stable_model_resource_functions() -> None:
    assert inspect_spacy_model is spacy_resources.inspect_spacy_model
    assert SpacyProvisioningError is spacy_resources.SpacyProvisioningError
    assert ensure_spacy_model is spacy_resources.ensure_spacy_model
    assert list_spacy_models is spacy_resources.list_spacy_models


def test_list_spacy_models_reports_metadata_in_stable_tier_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    packages = {
        "sm": "en_core_web_sm",
        "md": "en_core_web_md",
        "lg": "en_core_web_lg",
        "trf": "en_core_web_trf",
    }
    versions = {
        "spacy": "3.8.0",
        "en_core_web_sm": "3.8.1",
        "en_core_web_lg": "3.8.2",
    }
    resolved: list[tuple[str, str]] = []

    def resolve(language: str, tier: str) -> str:
        resolved.append((language, tier))
        return packages[tier]

    monkeypatch.setattr(spacy_resources, "resolve_spacy_model", resolve)
    monkeypatch.setattr(spacy_resources, "_distribution_version", versions.get)

    models = list_spacy_models("en-US")

    assert tuple(info.tier for info in models) == ("sm", "md", "lg", "trf")
    assert tuple(info.model for info in models) == tuple(packages.values())
    assert tuple(info.installed for info in models) == (True, False, True, False)
    assert tuple(info.model_version for info in models) == ("3.8.1", None, "3.8.2", None)
    assert all(info.spacy_version == "3.8.0" for info in models)
    assert resolved == [("en-US", tier) for tier in ("sm", "md", "lg", "trf")]


def test_list_spacy_models_never_loads_or_provisions_installed_models(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(spacy_resources, "_distribution_version", lambda _package: "3.8.0")
    monkeypatch.setattr(
        spacy_resources,
        "_load_model",
        lambda *_args: pytest.fail("spaCy inventory must not load models"),
    )
    monkeypatch.setattr(
        spacy_resources.subprocess,
        "run",
        lambda *_args, **_kwargs: pytest.fail("spaCy inventory must not provision models"),
    )

    models = list_spacy_models("en-US")

    assert tuple(info.tier for info in models) == ("sm", "md", "lg", "trf")
    assert all(info.installed for info in models)


def test_inspect_reports_installed_model_and_versions(monkeypatch: pytest.MonkeyPatch) -> None:
    versions = {"spacy": "3.8.0", "en_core_web_sm": "3.8.1"}
    loaded: list[str] = []
    monkeypatch.setattr(spacy_resources, "_distribution_version", versions.get)
    monkeypatch.setattr(spacy_resources, "_load_model", loaded.append)

    info = inspect_spacy_model("en-US", "sm")

    assert info == _info(installed=True, model_version="3.8.1")
    assert info.model == "en_core_web_sm"
    assert loaded == ["en_core_web_sm"]


def test_offline_ensure_fails_without_attempting_provisioning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        spacy_resources,
        "_distribution_version",
        lambda package: "3.8.0" if package == "spacy" else None,
    )
    monkeypatch.setattr(
        spacy_resources.subprocess,
        "run",
        lambda *_args, **_kwargs: pytest.fail("offline ensure must not provision"),
    )

    with pytest.raises(RuntimeError, match="offline mode is enabled"):
        ensure_spacy_model("en-US", "sm", offline=True)


def test_ensure_reuses_an_installed_model(monkeypatch: pytest.MonkeyPatch) -> None:
    info = _info(installed=True, model_version="3.8.1")
    monkeypatch.setattr(spacy_resources, "inspect_spacy_model", lambda *_args: info)
    monkeypatch.setattr(
        spacy_resources.subprocess,
        "run",
        lambda *_args, **_kwargs: pytest.fail("installed model must be reused"),
    )

    assert ensure_spacy_model("en-US", "sm") is info


def test_ensure_provisions_missing_model_once_and_verifies_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[tuple[object, ...], dict[str, object]]] = []
    monkeypatch.setattr(
        spacy_resources,
        "inspect_spacy_model",
        lambda *_args: _info(installed=False),
    )

    def run(*args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append((args, kwargs))
        if len(calls) == 1:
            return subprocess.CompletedProcess(args[0], 0, "installed", "")
        return subprocess.CompletedProcess(
            args[0],
            0,
            '{"ok": true, "spacy_version": "3.8.0", "model_version": "3.8.1"}',
            "",
        )

    monkeypatch.setattr(spacy_resources.subprocess, "run", run)

    info = ensure_spacy_model("en-US", "sm")

    assert info == _info(installed=True, model_version="3.8.1")
    assert calls[0] == (
        ([sys.executable, "-m", "spacy", "download", "en_core_web_sm"],),
        {"check": False, "capture_output": True, "text": True},
    )
    assert calls[1] == (
        (
            [
                sys.executable,
                "-c",
                spacy_resources._SPACY_VERIFY_SCRIPT,
                "en_core_web_sm",
            ],
        ),
        {"check": False, "capture_output": True, "text": True},
    )


def test_ensure_does_not_install_spacy_itself(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        spacy_resources,
        "inspect_spacy_model",
        lambda *_args: _info(installed=False, spacy_version=None),
    )
    monkeypatch.setattr(
        spacy_resources.subprocess,
        "run",
        lambda *_args, **_kwargs: pytest.fail("spaCy itself must not be installed implicitly"),
    )

    with pytest.raises(RuntimeError, match='install Readio with the "spacy" extra'):
        ensure_spacy_model("en-US", "sm")


def test_verify_spacy_model_runs_fresh_child_and_parses_versions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[tuple[object, ...], dict[str, object]]] = []
    completed = subprocess.CompletedProcess(
        [],
        0,
        '{"ok": true, "spacy_version": "3.8.0", "model_version": "3.8.1"}',
        "",
    )

    def run(*args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append((args, kwargs))
        return completed

    monkeypatch.setattr(spacy_resources.subprocess, "run", run)

    assert spacy_resources._verify_spacy_model_in_fresh_process("en_core_web_sm") == (
        "3.8.0",
        "3.8.1",
    )
    assert calls == [
        (
            (
                [
                    sys.executable,
                    "-c",
                    spacy_resources._SPACY_VERIFY_SCRIPT,
                    "en_core_web_sm",
                ],
            ),
            {"check": False, "capture_output": True, "text": True},
        )
    ]


def test_ensure_reports_bounded_installer_failure_diagnostics(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        spacy_resources,
        "inspect_spacy_model",
        lambda *_args: _info(installed=False),
    )
    monkeypatch.setattr(
        spacy_resources.subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(args[0], 7, "o" * 5001, "e" * 5001),
    )

    with pytest.raises(SpacyProvisioningError) as error:
        ensure_spacy_model("en-US", "sm")

    assert error.value.language == "en-US"
    assert error.value.tier == "sm"
    assert error.value.model == "en_core_web_sm"
    assert error.value.installer_exit_code == 7
    assert len(error.value.installer_stdout_tail or "") == 4000
    assert len(error.value.installer_stderr_tail or "") == 4000
    assert error.value.verification_failed is False
    assert error.value.details["installer_exit_code"] == 7


def test_ensure_reports_fresh_process_verification_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        spacy_resources,
        "inspect_spacy_model",
        lambda *_args: _info(installed=False),
    )
    results = iter(
        [
            subprocess.CompletedProcess([], 0, "installation succeeded", ""),
            subprocess.CompletedProcess([], 1, "", "model could not be loaded"),
        ]
    )
    monkeypatch.setattr(spacy_resources.subprocess, "run", lambda *_args, **_kwargs: next(results))

    with pytest.raises(SpacyProvisioningError, match="fresh-process verification failed") as error:
        ensure_spacy_model("en-US", "sm")

    assert error.value.installer_exit_code == 0
    assert error.value.installer_stdout_tail == "installation succeeded"
    assert error.value.verification_stderr_tail == "model could not be loaded"
    assert error.value.verification_failed is True
    assert error.value.details["verification_stderr_tail"] == "model could not be loaded"
