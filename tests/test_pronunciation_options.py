from __future__ import annotations

from pathlib import Path

import pytest

from readio.api.types import PronunciationOptions, RenderRequest, SpeakRequest


def test_pronunciation_options_preserve_absent_and_explicit_empty_values() -> None:
    omitted = PronunciationOptions()
    cleared = PronunciationOptions(lexicons=[], g2lex_files=[])

    assert omitted.lexicons is None
    assert omitted.g2lex_files is None
    assert not omitted.specified
    assert cleared.lexicons == ()
    assert cleared.g2lex_files == ()
    assert cleared.specified


def test_pronunciation_options_preserve_selector_and_file_order() -> None:
    references = (Path("first.g2lex"), {"path": "second.g2lex", "sha256": "abc"})
    options = PronunciationOptions(
        lexicons=["first", "second"],
        g2lex_files=references,
        lexicon_data_policy="installed-only",
    )

    assert options.lexicons == ("first", "second")
    assert options.g2lex_files == references
    assert options.lexicon_data_policy == "installed-only"


def test_pronunciation_options_reject_invalid_selectors_and_policy() -> None:
    with pytest.raises(ValueError, match="non-empty strings"):
        PronunciationOptions(lexicons=["valid", " "])
    with pytest.raises(ValueError, match="lexicon_data_policy"):
        PronunciationOptions(lexicon_data_policy="network")  # type: ignore[arg-type]


def test_speak_and_render_requests_default_to_unset_pronunciation_options() -> None:
    speak = SpeakRequest("Hello")
    render = RenderRequest(source=Path("book.epub"), profile=Path("voice.toml"))

    assert not speak.pronunciation.specified
    assert not render.pronunciation.specified
