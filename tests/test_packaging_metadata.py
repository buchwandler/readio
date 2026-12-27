from __future__ import annotations

import re
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.10
    import tomli as tomllib  # type: ignore[no-redef]

ROOT = Path(__file__).resolve().parents[1]
EXPECTED_DEPENDENCIES = {
    "numpy>=1.23",
    "utterplan>=0.6.19,<0.7",
    "voicerender>=0.2.18,<0.3",
    "audiocompose>=0.3.14,<0.4",
    "audioexport>=0.1.10,<0.2",
    "ssmdconvert>=0.2.7,<0.3",
    "sounddevice>=0.4.6,<1.0",
    "tomli>=2.0; python_version < '3.11'",
}
FORBIDDEN_DISTRIBUTIONS = {
    "pykokoro",
    "pipersynth",
    "pocketsynth",
    "kittensynth",
    "supertonicsynth",
    "inflectsynth",
    "soprosynth",
    "qwen3synth",
    "onnxvoice",
    "onnxruntime",
    "voicefolio",
    "moondream",
    "ssmd",
    "soundfile",
    "platformdirs",
    "tomli-w",
    "typing-extensions",
}


def _metadata() -> dict[str, object]:
    with (ROOT / "pyproject.toml").open("rb") as stream:
        return tomllib.load(stream)


def _distribution_name(requirement: str) -> str:
    match = re.match(r"[A-Za-z0-9_.-]+", requirement)
    assert match is not None
    return match.group().lower().replace("_", "-")


def test_core_dependencies_match_the_specialist_stack() -> None:
    project = _metadata()["project"]
    dependencies = set(project["dependencies"])
    assert dependencies == EXPECTED_DEPENDENCIES
    assert not {_distribution_name(item) for item in dependencies} & FORBIDDEN_DISTRIBUTIONS


def test_optional_dependencies_do_not_mirror_engine_extras() -> None:
    project = _metadata()["project"]
    optional = project["optional-dependencies"]
    assert set(optional) == {
        "spacy",
        "documents",
        "kokoro",
        "piper",
        "pocket",
        "kitten",
        "supertonic",
        "inflect",
        "mimo",
        "dev",
        "mcp",
    }
    assert optional["spacy"] == ["utterplan[spacy]>=0.6.19,<0.7"]
    assert optional["documents"] == ["ssmdconvert[pdf,docx]>=0.2.7,<0.3"]
    assert optional["mcp"] == ["mcp>=1.28,<2"]
    for extra in ("kokoro", "piper", "pocket", "kitten", "supertonic", "inflect", "mimo"):
        assert optional[extra] == [f"voicerender[{extra}]>=0.2.18,<0.3"]
    assert not any("renderplan" in item for item in project["dependencies"])


def test_minimum_stack_ci_targets_requested_releases() -> None:
    workflow = (ROOT / ".github/workflows/tests.yml").read_text(encoding="utf-8")
    for requirement in (
        '"ssmdconvert[pdf,docx]==0.2.7"',
        '"utterplan[spacy]==0.6.19"',
        '"renderplan==0.2.1"',
        '"voicerender==0.2.18"',
        '"audiocompose==0.3.14"',
        '"audioexport==0.1.10"',
    ):
        assert requirement in workflow
    audio_workflow = (ROOT / ".github/workflows/audio-e2e.yml").read_text(encoding="utf-8")
    assert "voicerender[kokoro]>=0.2.18,<0.3" in audio_workflow
