from __future__ import annotations

from pathlib import Path

import pytest

from readio import api
from readio.errors import CatalogError
from readio.integrations import voicerender


def test_voice_render_adapters_forward_to_public_api(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}
    result = object()
    monkeypatch.setattr(
        voicerender.voicerender,
        "discover_lexicons",
        lambda **kwargs: captured.update(operation="discover", kwargs=kwargs) or result,
        raising=False,
    )
    monkeypatch.setattr(
        voicerender.voicerender,
        "inspect_lexicon",
        lambda selector, **kwargs: (
            captured.update(operation="inspect", selector=selector, kwargs=kwargs) or result
        ),
        raising=False,
    )
    monkeypatch.setattr(
        voicerender.voicerender,
        "inspect_g2lex_file",
        lambda path, **kwargs: (
            captured.update(operation="inspect-file", path=path, kwargs=kwargs) or result
        ),
        raising=False,
    )

    voicerender.discover_lexicons(engine="kokoro", language="en-US", target="v1.0")
    assert captured == {
        "operation": "discover",
        "kwargs": {
            "engine": "kokoro",
            "language": "en-US",
            "target": "v1.0",
            "offline": False,
            "refresh": False,
            "preference": "auto",
        },
    }
    voicerender.inspect_lexicon("lexhint", engine="kokoro")
    assert captured["operation"] == "inspect"
    assert captured["selector"] == "lexhint"
    voicerender.inspect_g2lex_file("custom.g2lex", engine="kokoro")
    assert captured["operation"] == "inspect-file"
    assert captured["path"] == "custom.g2lex"


def test_list_lexicons_forwards_discovery_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}
    result = object()
    monkeypatch.setattr(
        voicerender,
        "discover_lexicons",
        lambda **kwargs: captured.update(kwargs) or result,
    )

    actual = api.Readio().list_lexicons(
        "kokoro",
        language="en-US",
        target="v1.0",
        offline=True,
        refresh=True,
        preference="local",
    )

    assert actual is result
    assert captured == {
        "engine": "kokoro",
        "language": "en-US",
        "target": "v1.0",
        "offline": True,
        "refresh": True,
        "preference": "local",
    }


def test_inspect_lexicon_forwards_selector_and_wraps_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    failure = RuntimeError("catalog unavailable")
    monkeypatch.setattr(
        voicerender,
        "inspect_lexicon",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(failure),
    )

    with pytest.raises(CatalogError) as raised:
        api.inspect_lexicon("lexhint", engine="kokoro", language="en-US", target="v1.0")

    assert raised.value.operation == "inspect_lexicon"
    assert raised.value.cause is failure
    assert raised.value.details["selector"] == "lexhint"


def test_inspect_lexicon_file_forwards_path_and_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}
    result = object()
    monkeypatch.setattr(
        voicerender,
        "inspect_g2lex_file",
        lambda path, *, engine: captured.update(path=path, engine=engine) or result,
    )

    actual = api.inspect_lexicon_file(Path("custom.g2lex"), engine="kokoro")

    assert actual is result
    assert captured == {"path": Path("custom.g2lex"), "engine": "kokoro"}
