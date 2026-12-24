from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from readio import cli


def test_control_command_parser_families_and_required_source() -> None:
    parser = cli.build_parser()
    parsed = parser.parse_args(["models", "install", "v1", "--engine", "kokoro", "--json"])
    assert parsed.command == "models"
    assert parsed.model_command == "install"
    assert parsed.target == "v1"
    assert parsed.engine == "kokoro"
    with pytest.raises(SystemExit):
        parser.parse_args(
            ["voice", "clone", "--engine", "e", "--target", "t", "--language", "en", "-o", "x"]
        )
    parsed = parser.parse_args(
        [
            "profile",
            "role",
            "set",
            "p.toml",
            "alice",
            "--engine",
            "e",
            "--target",
            "t",
            "--language",
            "en",
            "--voice",
            "v",
            "--in-place",
        ]
    )
    assert parsed.profile_command == "role"
    assert parsed.role_command == "set"
    assert parsed.voice == "v"
    assert parsed.in_place is True


def test_lexicon_commands_parse_list_inspect_and_local_file() -> None:
    parser = cli.build_parser()
    listed = parser.parse_args(
        [
            "lexicons",
            "list",
            "--engine",
            "kokoro",
            "--target",
            "v1.0",
            "--lang",
            "en-US",
            "--offline",
            "--refresh",
            "--preference",
            "local",
            "--json",
        ]
    )
    assert listed.lexicon_command == "list"
    assert listed.engine == "kokoro"
    assert listed.target == "v1.0"
    assert listed.lang == "en-US"
    assert listed.offline and listed.refresh
    assert listed.preference == "local"

    inspected = parser.parse_args(
        ["lexicons", "inspect", "lexhint", "--engine", "kokoro", "--lang", "en-US"]
    )
    assert inspected.selector == "lexhint"
    local_file = parser.parse_args(
        ["lexicons", "inspect-file", "custom.g2lex", "--engine", "kokoro"]
    )
    assert local_file.path == Path("custom.g2lex")


def test_lexicon_cli_forwards_arguments_and_emits_json_and_human(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    captured: dict[str, object] = {}
    monkeypatch.setattr(
        cli.api,
        "list_lexicons",
        lambda engine, **kwargs: (
            captured.update(engine=engine, **kwargs) or {"engine": engine, "entries": []}
        ),
    )
    assert (
        cli.main(
            [
                "lexicons",
                "list",
                "--engine",
                "kokoro",
                "--target",
                "v1.0",
                "--lang",
                "en-US",
                "--offline",
                "--refresh",
                "--preference",
                "local",
                "--json",
            ]
        )
        == 0
    )
    assert captured == {
        "engine": "kokoro",
        "language": "en-US",
        "target": "v1.0",
        "offline": True,
        "refresh": True,
        "preference": "local",
    }
    assert json.loads(capsys.readouterr().out)["result"]["entries"] == []

    monkeypatch.setattr(
        cli.api,
        "inspect_lexicon",
        lambda selector, **kwargs: (
            captured.update(selector=selector, **kwargs) or {"selector": selector}
        ),
    )
    assert (
        cli.main(
            [
                "lexicons",
                "inspect",
                "lexhint",
                "--engine",
                "kokoro",
                "--target",
                "v1.0",
                "--lang",
                "en-US",
                "--offline",
                "--refresh",
                "--preference",
                "local",
                "--json",
            ]
        )
        == 0
    )
    assert captured["selector"] == "lexhint"
    assert captured["engine"] == "kokoro"
    assert captured["preference"] == "local"
    capsys.readouterr()

    monkeypatch.setattr(
        cli.api,
        "inspect_lexicon_file",
        lambda path, *, engine: captured.update(path=path, file_engine=engine) or {"valid": True},
    )
    assert cli.main(["lexicons", "inspect-file", "custom.g2lex", "--engine", "kokoro"]) == 0
    assert captured["path"] == Path("custom.g2lex")
    assert captured["file_engine"] == "kokoro"
    assert "valid: True" in capsys.readouterr().out


def test_speak_cli_forwards_ordered_pronunciation_options(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    captured: dict[str, object] = {}
    result = SimpleNamespace(sample_rate=22050, audio=[0.0, 0.0])
    monkeypatch.setattr(
        cli.api,
        "speak",
        lambda text, **kwargs: captured.update(text=text, **kwargs) or result,
    )

    assert (
        cli.main(
            [
                "speak",
                "Who",
                "is",
                "there?",
                "--voice",
                "kokoro:kokoro-v1/af_heart",
                "--lexicon",
                "first",
                "--lexicon",
                "second",
                "--g2lex",
                "first.g2lex",
                "--g2lex",
                "second.g2lex",
                "--lexicon-data-policy",
                "installed-only",
                "--no-play",
                "--json",
            ]
        )
        == 0
    )
    assert captured["text"] == "Who is there?"
    assert captured["lexicons"] == ["first", "second"]
    assert captured["g2lex_files"] == [Path("first.g2lex"), Path("second.g2lex")]
    assert captured["lexicon_data_policy"] == "installed-only"
    assert json.loads(capsys.readouterr().out)["result"]["sample_rate"] == 22050


def test_profile_document_inspect_emits_human_and_json_results(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    source = Path("cast.ssmd.md")
    requirements = SimpleNamespace(
        source=source,
        roles=(SimpleNamespace(name="narrator", blocks=2), SimpleNamespace(name="host", blocks=1)),
        default_role_candidate="narrator",
        uses_default_role=False,
        implicit_blocks=0,
    )
    monkeypatch.setattr(
        cli.api, "inspect_document_voice_requirements", lambda _source: requirements
    )

    assert cli.main(["profile", "document", "inspect", str(source), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["result"]["roles"] == [
        {"role": "narrator", "blocks": 2},
        {"role": "host", "blocks": 1},
    ]
    assert payload["result"]["default_role_candidate"] == "narrator"

    assert cli.main(["profile", "document", "inspect", str(source)]) == 0
    output = capsys.readouterr().out
    assert "VOICE ROLES" in output
    assert "narrator" in output and "host" in output
    assert "readio profile document create" in output


def test_profile_document_create_translates_assignments_and_emits_json(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    source = tmp_path / "cast.ssmd.md"
    output = tmp_path / "cast.renderprofile.toml"
    captured: dict[str, object] = {}
    requirements = SimpleNamespace(
        source=source,
        roles=(SimpleNamespace(name="narrator", blocks=2), SimpleNamespace(name="host", blocks=1)),
    )
    profile = SimpleNamespace(
        roles={"narrator": object(), "host": object()},
        default_role="narrator",
        profile_id="profile-1",
    )
    monkeypatch.setattr(
        cli.api, "inspect_document_voice_requirements", lambda _source: requirements
    )
    monkeypatch.setattr(
        cli.api,
        "create_document_profile",
        lambda source, **kwargs: captured.update(source=source, **kwargs) or profile,
    )

    assert (
        cli.main(
            [
                "profile",
                "document",
                "create",
                str(source),
                "--engine",
                "kokoro",
                "--target",
                "v1.0",
                "--language",
                "en-US",
                "--same-as",
                "analyst=narrator",
                "--voice",
                "narrator=af_heart",
                "--speaker",
                "host=host-speaker",
                "--option",
                "narrator:speed=0.95",
                "--default-role",
                "narrator",
                "--offline",
                "--refresh",
                "-o",
                str(output),
                "--json",
                "--force",
            ]
        )
        == 0
    )
    assert captured == {
        "source": source,
        "engine": "kokoro",
        "target": "v1.0",
        "language": "en-US",
        "voices": {"narrator": "af_heart"},
        "speakers": {"host": "host-speaker"},
        "aliases": {"analyst": "narrator"},
        "options": {"narrator": {"speed": "0.95"}},
        "default_role": "narrator",
        "offline": True,
        "refresh": True,
        "output": output,
        "force": True,
    }
    payload = cast(dict[str, Any], json.loads(capsys.readouterr().out))
    result = cast(dict[str, Any], payload["result"])
    assert result["source"] == source.as_posix()
    assert result["output"] == output.as_posix()
    assert result["bound_roles"] == ["narrator", "host"]
    assert result["aliases"] == {"analyst": "narrator"}
    assert result["profile_id"] == "profile-1"


def test_profile_document_create_human_output(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    source = tmp_path / "cast.ssmd.md"
    output_path = tmp_path / "cast.renderprofile.toml"
    requirements = SimpleNamespace(
        source=source,
        roles=(SimpleNamespace(name="narrator", blocks=2), SimpleNamespace(name="host", blocks=1)),
    )
    profile = SimpleNamespace(
        roles={"narrator": object(), "host": object()},
        default_role="narrator",
        profile_id="profile-1",
    )
    monkeypatch.setattr(
        cli.api, "inspect_document_voice_requirements", lambda _source: requirements
    )
    monkeypatch.setattr(cli.api, "create_document_profile", lambda _source, **_kwargs: profile)

    assert (
        cli.main(
            [
                "profile",
                "document",
                "create",
                str(source),
                "--engine",
                "kokoro",
                "--target",
                "v1.0",
                "--language",
                "en-US",
                "--voice",
                "narrator=af_heart",
                "--same-as",
                "host=narrator",
                "-o",
                str(output_path),
            ]
        )
        == 0
    )
    output = capsys.readouterr().out
    assert f"Created RenderProfile: {output_path}" in output
    assert "Bound roles:\n  narrator\n  host" in output
    assert "Role aliases:\n  host = narrator" in output
    assert "Profile ID: profile-1" in output


def test_profile_document_create_rejects_duplicate_role_options(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    source = tmp_path / "cast.ssmd.md"
    requirements = SimpleNamespace(source=source, roles=())
    monkeypatch.setattr(
        cli.api, "inspect_document_voice_requirements", lambda _source: requirements
    )
    created = False

    def create_profile(_source: Path, **_kwargs: object) -> object:
        nonlocal created
        created = True
        return object()

    monkeypatch.setattr(cli.api, "create_document_profile", create_profile)
    assert (
        cli.main(
            [
                "profile",
                "document",
                "create",
                str(source),
                "--engine",
                "kokoro",
                "--target",
                "v1.0",
                "--language",
                "en-US",
                "--voice",
                "narrator=af_heart",
                "--option",
                "narrator:speed=1",
                "--option",
                "narrator:speed=2",
                "-o",
                str(tmp_path / "cast.toml"),
                "--json",
            ]
        )
        == 2
    )
    assert not created
    error = json.loads(capsys.readouterr().out)
    assert "supplied more than once" in error["error"]["message"]


def test_profile_document_create_rejects_duplicate_voice_and_alias_assignments(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    source = tmp_path / "cast.ssmd.md"
    requirements = SimpleNamespace(source=source, roles=())
    monkeypatch.setattr(
        cli.api, "inspect_document_voice_requirements", lambda _source: requirements
    )
    created = False

    def create_profile(_source: Path, **_kwargs: object) -> object:
        nonlocal created
        created = True
        return object()

    monkeypatch.setattr(cli.api, "create_document_profile", create_profile)
    common = [
        "profile",
        "document",
        "create",
        str(source),
        "--engine",
        "kokoro",
        "--target",
        "v1.0",
        "--language",
        "en-US",
        "-o",
        str(tmp_path / "cast.toml"),
        "--json",
    ]
    for repeated in (
        ["--voice", "narrator=af_heart", "--voice", "narrator=af_sarah"],
        ["--same-as", "analyst=guest", "--same-as", "analyst=host"],
    ):
        assert cli.main([*common, *repeated]) == 2
        error = json.loads(capsys.readouterr().out)["error"]["message"]
        assert "supplied more than once" in error
    assert not created


def test_engines_and_models_cli_forward_public_api_values(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    captured: dict[str, object] = {}
    monkeypatch.setattr(
        cli.api,
        "list_engine_models",
        lambda *args, **kwargs: captured.update(args=args, kwargs=kwargs) or (),
    )
    assert (
        cli.main(
            ["models", "list", "--engine", "kokoro", "--available", "--lang", "en-US", "--json"]
        )
        == 0
    )
    assert captured == {
        "args": ("kokoro",),
        "kwargs": {
            "language": "en-US",
            "installed": None,
            "available": True,
            "offline": False,
            "refresh": False,
        },
    }
    assert json.loads(capsys.readouterr().out) == {"ok": True, "result": []}


def test_voice_list_human_output_has_contract_columns(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    descriptor = SimpleNamespace(
        selector="kokoro:v1/af_heart",
        engine="kokoro",
        target_id="v1",
        voice="af_heart",
        speaker=None,
        languages=("en-US",),
        kind="builtin",
        installed=True,
    )
    monkeypatch.setattr(cli.api, "list_voices", lambda **_kwargs: (descriptor,))
    assert cli.main(["voices", "list", "--engine", "kokoro", "--target", "v1"]) == 0
    output = capsys.readouterr().out.splitlines()
    assert output[0] == "SELECTOR ENGINE TARGET VOICE/SPEAKER LANGUAGE KIND STATUS"
    assert output[1] == "kokoro:v1/af_heart kokoro v1 af_heart en-US builtin installed"


def test_voice_clone_and_profile_role_set_forward_binding_options(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    captured: dict[str, object] = {}
    monkeypatch.setattr(
        cli.api, "clone_voice", lambda **kwargs: captured.update(kwargs) or "profile"
    )
    output = tmp_path / "alice.toml"
    assert (
        cli.main(
            [
                "voice",
                "clone",
                "--engine",
                "kokoro",
                "--target",
                "clone",
                "--language",
                "en-US",
                "--reference-wav",
                "alice.wav",
                "--transcript",
                "spoken text",
                "--option",
                "temperature=0.5",
                "-o",
                str(output),
                "--json",
            ]
        )
        == 0
    )
    assert captured["target"] == "clone"
    assert captured["reference_wav"] == Path("alice.wav")
    assert captured["options"] == {"temperature": "0.5"}
    assert captured["output"] == output
    assert json.loads(capsys.readouterr().out)["result"] == "profile"

    monkeypatch.setattr(
        cli.api,
        "set_profile_role",
        lambda *args, **kwargs: captured.update(args=args, kwargs=kwargs) or "updated",
    )
    assert (
        cli.main(
            [
                "profile",
                "role",
                "set",
                "narrator.toml",
                "alice",
                "--engine",
                "kokoro",
                "--target",
                "clone",
                "--language",
                "en-US",
                "--voicefolio-ref",
                "alice-ref",
                "--option",
                "x=y",
                "--lexicon",
                "first",
                "--lexicon",
                "second",
                "--g2lex",
                "custom.g2lex",
                "--lexicon-data-policy",
                "auto",
                "--make-default",
                "--in-place",
            ]
        )
        == 0
    )
    assert captured["args"] == (Path("narrator.toml"), "alice")
    role_kwargs = cast(dict[str, object], captured["kwargs"])
    assert role_kwargs["voicefolio_ref"] == "alice-ref"
    assert role_kwargs["options"] == {"x": "y"}
    assert role_kwargs["lexicons"] == ["first", "second"]
    assert role_kwargs["g2lex_files"] == [Path("custom.g2lex")]
    assert role_kwargs["lexicon_data_policy"] == "auto"
    assert role_kwargs["make_default"] is True


def test_profile_create_forwards_pronunciation_options(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    captured: dict[str, object] = {}
    monkeypatch.setattr(
        cli.api,
        "create_profile",
        lambda **kwargs: captured.update(kwargs) or "created",
    )
    output = tmp_path / "profile.toml"

    assert (
        cli.main(
            [
                "profile",
                "create",
                "--engine",
                "kokoro",
                "--target",
                "v1",
                "--language",
                "en-US",
                "--voice",
                "af_heart",
                "--lexicon",
                "first",
                "--lexicon",
                "second",
                "--g2lex",
                "custom.g2lex",
                "--lexicon-data-policy",
                "auto",
                "-o",
                str(output),
                "--json",
            ]
        )
        == 0
    )
    assert captured["lexicons"] == ["first", "second"]
    assert captured["g2lex_files"] == [Path("custom.g2lex")]
    assert captured["lexicon_data_policy"] == "auto"
    assert json.loads(capsys.readouterr().out)["result"] == "created"


def test_render_cli_builds_pronunciation_request_options(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    parser = cli.build_parser()
    args = parser.parse_args(
        [
            "render",
            "source.md",
            "--profile",
            "profile.toml",
            "--role",
            "guide",
            "--lexicon",
            "first",
            "--lexicon",
            "second",
            "--g2lex",
            "custom.g2lex",
            "--lexicon-data-policy",
            "installed-only",
        ]
    )
    intent = object()
    captured: dict[str, object] = {}
    monkeypatch.setattr(cli, "_one_off_render_intent", lambda *_args: intent)
    monkeypatch.setattr(
        cli.api,
        "render_request_from_intent",
        lambda actual_intent, **kwargs: (
            captured.update(intent=actual_intent, **kwargs) or "request"
        ),
    )

    assert cli._render_request(args, SimpleNamespace()) == "request"
    assert captured["intent"] is intent
    assert captured["role"] == "guide"
    pronunciation = captured["pronunciation"]
    assert isinstance(pronunciation, cli.api.PronunciationOptions)
    assert pronunciation.lexicons == ("first", "second")
    assert pronunciation.g2lex_files == (Path("custom.g2lex"),)
    assert pronunciation.lexicon_data_policy == "installed-only"


def test_speak_cli_profile_role_and_structured_usage_errors(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    captured: dict[str, object] = {}
    api_speak = cli.api.speak
    monkeypatch.setattr(
        cli.api,
        "speak",
        lambda text, **kwargs: (
            captured.update(text=text, **kwargs) or SimpleNamespace(audio=[0, 1], sample_rate=24000)
        ),
    )
    output = tmp_path / "speech.wav"
    assert (
        cli.main(
            [
                "speak",
                "Hello",
                "--profile",
                "narrator.toml",
                "--role",
                "alice",
                "--output",
                str(output),
                "--no-play",
                "--json",
            ]
        )
        == 0
    )
    assert captured["profile"] == Path("narrator.toml")
    assert captured["role"] == "alice"
    assert captured["output"] == output
    assert captured["no_play"] is True
    assert json.loads(capsys.readouterr().out)["result"]["played"] is False
    monkeypatch.setattr(cli.api, "speak", api_speak)

    assert cli.main(["speak", "Hello", "--profile", "narrator.toml", "--voice", "x", "--json"]) == 2
    error = json.loads(capsys.readouterr().out)
    assert error["ok"] is False
    assert error["error"]["type"] == "CLIUsageError"
    assert cli.main(["speak", "Hello", "--role", "alice", "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["error"]["message"] == "--role requires --profile"


def test_model_commands_offer_opt_in_normalized_json_for_every_operation(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from readio.api import EngineModelInfo

    model = EngineModelInfo("kitten", "kitten-v1", state="ready", installed=True)
    calls: list[tuple[str, tuple[object, ...], dict[str, object]]] = []

    def make_method(name: str):
        def method(*args: object, **kwargs: object) -> EngineModelInfo:
            calls.append((name, args, kwargs))
            return model

        return method

    service = SimpleNamespace(
        list_models=make_method("list_models"),
        model_status=make_method("model_status"),
        install_model=make_method("install_model"),
        verify_model=make_method("verify_model"),
        remove_model=make_method("remove_model"),
    )
    monkeypatch.setattr(cli.api, "Readio", lambda: service)

    commands = (
        (["models", "list", "--engine", "kitten", "--normalized-json"], "list_models"),
        (
            ["models", "show", "kitten-v1", "--engine", "kitten", "--normalized-json"],
            "model_status",
        ),
        (
            ["models", "install", "kitten-v1", "--engine", "kitten", "--normalized-json"],
            "install_model",
        ),
        (
            ["models", "verify", "kitten-v1", "--engine", "kitten", "--normalized-json"],
            "verify_model",
        ),
        (
            ["models", "remove", "kitten-v1", "--engine", "kitten", "--yes", "--normalized-json"],
            "remove_model",
        ),
    )
    for argv, method_name in commands:
        assert cli.main(argv) == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["result"]["schema"] == "readio.engine-models.v1"
        assert payload["result"]["result"]["models"][0]["target"] == "kitten-v1"
        assert calls[-1][0] == method_name


def test_model_human_output_uses_normalized_status_table(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from readio.api import EngineModelInfo

    model = EngineModelInfo(
        "kitten",
        "kitten-v1",
        installed=True,
        state="ready",
        local_version="rev-2",
        bytes_installed=1024,
    )
    service = SimpleNamespace(list_models=lambda *_args, **_kwargs: (model,))
    monkeypatch.setattr(cli.api, "Readio", lambda: service)

    assert cli.main(["models", "list", "--engine", "kitten"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == (
        "ENGINE\tTARGET\tQUALITY\tSTATE\tLOCAL VERSION\tAVAILABLE VERSION\tSIZE\tUPDATE"
    )
    assert lines[1] == "kitten\tkitten-v1\t-\tready\trev-2\t-\t1024 B / -\tunknown"
