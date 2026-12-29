from __future__ import annotations

import importlib
import io
import sys
import wave
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from renderplan import RenderProfile, RoleProfile

from readio import speech
from readio.api.types import (
    AudioBuffer,
    CancellationToken,
    PronunciationOptions,
    SpeakRequest,
    SpeakResult,
)
from readio.errors import (
    OutputCollisionError,
    WorkflowCancelledError,
    WorkflowReplanError,
    WorkflowResolutionError,
    WorkflowStageError,
)

_SEGMENT_ID = "a" * 64


def test_parse_voice_selector() -> None:
    selector = speech.parse_voice_selector("kokoro:kokoro-v1/af_heart")

    assert selector.engine == "kokoro"
    assert selector.target_id == "kokoro-v1"
    assert selector.voice == "af_heart"


@pytest.mark.parametrize(
    ("token_fields", "requires_spacy"),
    [
        ((), False),
        (("span",), False),
        (("lemma",), False),
        (("pos",), True),
        (("tag",), True),
        (("morph",), True),
    ],
)
def test_speech_planning_requirements_classify_token_fields(
    token_fields: tuple[str, ...], requires_spacy: bool
) -> None:
    role = SimpleNamespace(
        language="fr-FR",
        requirements=SimpleNamespace(token_fields=token_fields),
    )
    profile = SimpleNamespace(default_role="narrator", roles={"narrator": role})

    planning = speech._speech_planning_requirements(profile)

    assert planning.language == "fr-FR"
    assert planning.token_fields == tuple(sorted(set(token_fields)))
    assert planning.requires_spacy is requires_spacy
    assert planning.spacy_model is None


def test_speech_planning_requirements_selects_first_installed_model_by_tier(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from readio import spacy_resources

    models = (
        SimpleNamespace(tier="lg", model="en_core_web_lg", installed=True),
        SimpleNamespace(tier="sm", model="en_core_web_sm", installed=False),
        SimpleNamespace(tier="md", model="en_core_web_md", installed=True),
        SimpleNamespace(tier="trf", model="en_core_web_trf", installed=True),
    )
    monkeypatch.setattr(spacy_resources, "list_spacy_models", lambda _language: models)
    role = SimpleNamespace(
        language="en-US",
        requirements=SimpleNamespace(token_fields=("span", "pos", "tag")),
    )
    profile = SimpleNamespace(default_role="narrator", roles={"narrator": role})

    planning = speech._speech_planning_requirements(profile)

    assert planning.requires_spacy
    assert planning.spacy_model == "en_core_web_md"
    assert planning.spacy_tier == "md"
    assert planning.recommended_spacy_tier == "md"
    assert planning.recommended_spacy_model == "en_core_web_md"


def test_speech_planning_requirements_uses_requested_installed_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from readio import spacy_resources

    models = (
        SimpleNamespace(tier="sm", model="en_core_web_sm", installed=True),
        SimpleNamespace(tier="md", model="en_core_web_md", installed=False),
        SimpleNamespace(tier="lg", model="en_core_web_lg", installed=True),
        SimpleNamespace(tier="trf", model="en_core_web_trf", installed=False),
    )
    monkeypatch.setattr(spacy_resources, "list_spacy_models", lambda _language: models)
    role = SimpleNamespace(
        language="en-US",
        requirements=SimpleNamespace(token_fields=("pos",)),
    )
    profile = SimpleNamespace(default_role="narrator", roles={"narrator": role})

    planning = speech._speech_planning_requirements(profile, "lg")

    assert planning.spacy_model == "en_core_web_lg"
    assert planning.spacy_tier == "lg"
    assert planning.recommended_spacy_tier == "lg"
    assert planning.recommended_spacy_model == "en_core_web_lg"


def test_speech_planning_requirements_recommends_requested_missing_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from readio import spacy_resources

    models = (
        SimpleNamespace(tier="sm", model="en_core_web_sm", installed=True),
        SimpleNamespace(tier="md", model="en_core_web_md", installed=False),
        SimpleNamespace(tier="lg", model="en_core_web_lg", installed=False),
        SimpleNamespace(tier="trf", model="en_core_web_trf", installed=False),
    )
    monkeypatch.setattr(spacy_resources, "list_spacy_models", lambda _language: models)
    role = SimpleNamespace(
        language="en-US",
        requirements=SimpleNamespace(token_fields=("pos",)),
    )
    profile = SimpleNamespace(default_role="narrator", roles={"narrator": role})

    planning = speech._speech_planning_requirements(profile, "lg")

    assert planning.spacy_model is None
    assert planning.spacy_tier is None
    assert planning.recommended_spacy_tier == "lg"
    assert planning.recommended_spacy_model == "en_core_web_lg"


def test_speech_planning_requirements_recommends_smallest_model_when_none_installed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from readio import spacy_resources

    models = (
        SimpleNamespace(tier="trf", model="en_core_web_trf", installed=False),
        SimpleNamespace(tier="md", model="en_core_web_md", installed=False),
        SimpleNamespace(tier="sm", model="en_core_web_sm", installed=False),
        SimpleNamespace(tier="lg", model="en_core_web_lg", installed=False),
    )
    monkeypatch.setattr(spacy_resources, "list_spacy_models", lambda _language: models)
    role = SimpleNamespace(
        language="en-US",
        requirements=SimpleNamespace(token_fields=("pos",)),
    )
    profile = SimpleNamespace(default_role="narrator", roles={"narrator": role})

    planning = speech._speech_planning_requirements(profile)

    assert planning.spacy_model is None
    assert planning.spacy_tier is None
    assert planning.recommended_spacy_tier == "sm"
    assert planning.recommended_spacy_model == "en_core_web_sm"


@pytest.mark.parametrize("offline", [False, True])
def test_required_linguistics_without_installed_model_fails_before_compile(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, offline: bool
) -> None:
    from readio import spacy_resources

    setup = _install_pipeline(monkeypatch, tmp_path)
    models = tuple(
        SimpleNamespace(tier=tier, model=model, installed=False)
        for tier, model in (
            ("sm", "fr_core_news_sm"),
            ("md", "fr_core_news_md"),
            ("lg", "fr_core_news_lg"),
            ("trf", "fr_dep_news_trf"),
        )
    )
    monkeypatch.setattr(spacy_resources, "list_spacy_models", lambda _language: models)
    monkeypatch.setattr(
        spacy_resources,
        "ensure_spacy_model",
        lambda *_args, **_kwargs: pytest.fail("missing-model speech must not download spaCy"),
    )
    profile = SimpleNamespace(
        profile_id="profile-linguistics",
        default_role="narrator",
        roles={
            "narrator": SimpleNamespace(
                language="fr-FR",
                requirements=SimpleNamespace(token_fields=("span", "pos", "tag")),
            )
        },
    )
    monkeypatch.setattr(speech, "_profile_for_request", lambda _request: profile)

    with pytest.raises(WorkflowResolutionError) as caught:
        speech.speak_request(SpeakRequest(text="Bonjour", offline=offline, spacy_model_size="lg"))

    error = caught.value
    assert error.code == "speech_linguistics_required"
    assert error.recoverable is True
    assert error.suggested_action == "install_spacy_model"
    assert error.details == {
        "language": "fr-FR",
        "required_token_fields": ["pos", "span", "tag"],
        "spacy_required": True,
        "recommended_spacy_tier": "lg",
        "recommended_spacy_model": "fr_core_news_lg",
    }
    assert "fr-FR" in str(error)
    assert not any(call[0] in {"compile", "build"} for call in setup["calls"])


def test_unusable_installed_model_returns_actionable_error_with_original_cause(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from readio import spacy_resources
    from readio.integrations import utterplan as utterplan_adapter

    setup = _install_pipeline(monkeypatch, tmp_path)
    models = tuple(
        SimpleNamespace(
            tier=tier,
            model=model,
            installed=tier == "sm",
        )
        for tier, model in (
            ("sm", "en_core_web_sm"),
            ("md", "en_core_web_md"),
            ("lg", "en_core_web_lg"),
            ("trf", "en_core_web_trf"),
        )
    )
    monkeypatch.setattr(spacy_resources, "list_spacy_models", lambda _language: models)
    profile = SimpleNamespace(
        profile_id="profile-linguistics",
        default_role="narrator",
        roles={
            "narrator": SimpleNamespace(
                language="en-US",
                requirements=SimpleNamespace(token_fields=("pos", "tag")),
            )
        },
    )
    monkeypatch.setattr(speech, "_profile_for_request", lambda _request: profile)
    original_errors: list[RuntimeError] = []

    def compile_broken_model(_text: str, **_options: Any) -> Any:
        try:
            raise OSError("model data is unavailable")
        except OSError as cause:
            error = RuntimeError("Requested spaCy model 'en_core_web_sm' is unavailable")
            original_errors.append(error)
            raise error from cause

    monkeypatch.setattr(utterplan_adapter, "compile_document", compile_broken_model)

    with pytest.raises(WorkflowResolutionError) as caught:
        speech.speak_request(SpeakRequest(text="Hello"))

    error = caught.value
    from readio.api import describe_error

    public_error = describe_error(error)
    assert public_error.code == "speech_linguistics_required"
    assert public_error.details == error.details
    assert public_error.recoverable is True
    assert public_error.suggested_action == "install_spacy_model"
    assert error.code == "speech_linguistics_required"
    assert error.recoverable is True
    assert error.suggested_action == "install_spacy_model"
    assert error.cause is original_errors[0]
    assert error.__cause__ is original_errors[0]
    assert isinstance(original_errors[0].__cause__, OSError)
    assert not any(call[0] == "build" for call in setup["calls"])


def _report(status: str, *, replan: tuple[Any, ...] = (), checks: tuple[Any, ...] = ()) -> Any:
    return SimpleNamespace(status=status, replan=replan, checks=checks)


def _late_replan_result() -> Any:
    report = _report(
        "replan",
        replan=(
            SimpleNamespace(
                segment_number=2,
                segment_id=_SEGMENT_ID,
                metric="model_tokens",
                measured=42,
                maximum=None,
            ),
        ),
    )
    return SimpleNamespace(
        rendered=(),
        warnings=(),
        error="provider rejected the synthesis request",
        error_code="preflight.replan",
        error_segment_number=2,
        error_segment_id=_SEGMENT_ID,
        error_engine="mimo",
        error_type="CapacityError",
        error_diagnostic={"reason": "fresh context feedback"},
        selection_complete=False,
        fresh_preflight=report,
    )


def _install_pipeline(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    preflights: list[Any] | None = None,
    repeated_replan: bool = False,
) -> dict[str, Any]:
    import readio.integrations.audiocompose as compose_adapter
    import readio.integrations.utterplan as plan_adapter
    import readio.integrations.voicerender as render_adapter

    monkeypatch.chdir(tmp_path)
    calls: list[Any] = []
    progress: list[Any] = []
    profile = SimpleNamespace(
        profile_id="profile-1",
        default_role="narrator",
        roles={
            "narrator": SimpleNamespace(
                language="en-US", requirements=SimpleNamespace(token_fields=())
            )
        },
    )
    flow = object()
    plan1 = SimpleNamespace(plan_id="render-plan-1")
    plan2 = SimpleNamespace(plan_id="render-plan-1" if repeated_replan else "render-plan-2")
    reports = list(
        preflights
        or [
            _report(
                "replan",
                replan=(
                    SimpleNamespace(
                        segment_number=1,
                        segment_id=_SEGMENT_ID,
                        metric="max_words",
                        measured=120,
                        maximum=100,
                    ),
                ),
            ),
            _report("ok"),
        ]
    )
    compiled = SimpleNamespace(
        plan=flow,
        diagnostics=(SimpleNamespace(message="compiler note"),),
    )
    speech_buffer = SimpleNamespace(
        audio=np.array([0.25, -0.25], dtype=np.float32),
        sample_rate=24000,
        warnings=("render note",),
        word_timings=(
            SimpleNamespace(
                text="Hello",
                char_start=0,
                char_end=5,
                start_sample=0,
                end_sample=2,
            ),
        ),
        metadata={"source": "test"},
    )
    rendered_result = SimpleNamespace(
        rendered=(SimpleNamespace(number=1, segment_id=_SEGMENT_ID, speech=speech_buffer),),
        warnings=(),
        error=None,
        selection_complete=True,
        error_segment_number=None,
        error_segment_id=None,
        fresh_preflight=None,
    )
    composed_audio = np.array([0.5, -0.5, 0.0], dtype=np.float32)

    def emit(callback: Any, kind: str) -> None:
        if callback is not None:
            callback(
                SimpleNamespace(
                    kind=kind,
                    current=1,
                    total=1,
                    details={"segment_number": 1, "segment_id": _SEGMENT_ID},
                )
            )

    def compile_document(text: str, **options: Any) -> Any:
        calls.append(("compile", text, options["input_format"], options["config"].language))
        emit(options.get("on_progress"), "compile.finished")
        return compiled

    def create_profile(**options: Any) -> Any:
        calls.append(("profile", options))
        return profile

    def build_render_plan(
        actual_flow: Any,
        actual_profile: Any,
        *,
        previous_plan: Any | None = None,
        preflight: Any | None = None,
    ) -> Any:
        calls.append(("build", actual_flow, actual_profile, previous_plan, preflight))
        if previous_plan is None:
            return plan1
        return plan1 if repeated_replan else plan2

    def preflight_render_plan(plan: Any, *, output: Any, on_event: Any) -> Any:
        calls.append(("preflight", plan, output))
        emit(on_event, "preflight.checked")
        if reports:
            return reports.pop(0)
        return _report("replan")

    def render_memory(plan: Any, *, preflight: Any, on_event: Any) -> Any:
        calls.append(("render", plan, preflight))
        emit(on_event, "render.finished")
        return rendered_result

    def adapt_buffer(
        audio: Any,
        sample_rate: int,
        *,
        word_timings: Any,
        metadata: Any,
    ) -> Any:
        calls.append(("buffer", audio, sample_rate, word_timings, metadata))
        return SimpleNamespace(audio=audio, sample_rate=sample_rate)

    def compose_memory(plan: Any, buffers: Any, *, on_progress: Any) -> Any:
        calls.append(("compose", plan, buffers))
        emit(on_progress, "compose.finished")
        return SimpleNamespace(audio=composed_audio, sample_rate=24000, warnings=("compose note",))

    monkeypatch.setattr(
        plan_adapter,
        "planner_config",
        lambda language, **options: SimpleNamespace(language=language, **options),
    )
    monkeypatch.setattr(plan_adapter, "compile_document", compile_document)
    monkeypatch.setattr(plan_adapter, "build_render_plan", build_render_plan)
    monkeypatch.setattr(render_adapter, "create_render_profile", create_profile)
    monkeypatch.setattr(render_adapter, "preflight_render_plan", preflight_render_plan)
    monkeypatch.setattr(render_adapter, "render_renderplan_memory", render_memory)
    monkeypatch.setattr(compose_adapter, "rendered_audio_buffer", adapt_buffer)
    monkeypatch.setattr(compose_adapter, "compose_renderplan_memory", compose_memory)
    return {
        "calls": calls,
        "progress": progress,
        "profile": profile,
        "flow": flow,
        "plan1": plan1,
        "plan2": plan2,
        "rendered": rendered_result,
        "audio": composed_audio,
    }


def test_fallback_safe_speech_uses_best_effort_without_spacy_provisioning(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from readio import spacy_resources
    from readio.integrations import utterplan as utterplan_adapter

    setup = _install_pipeline(monkeypatch, tmp_path)
    setup["profile"].roles["narrator"].requirements = SimpleNamespace(
        token_fields=("span", "lemma")
    )
    monkeypatch.setattr(
        spacy_resources,
        "list_spacy_models",
        lambda _language: pytest.fail("fallback-safe speech must not inspect spaCy models"),
    )
    monkeypatch.setattr(
        spacy_resources,
        "ensure_spacy_model",
        lambda *_args, **_kwargs: pytest.fail("speech must not provision spaCy models"),
    )
    planner_configs: list[Any] = []

    def planner_config(
        language: str, *, spacy_model: str | None = None, require_spacy: bool = False
    ) -> Any:
        config = SimpleNamespace(
            language=language,
            spacy_model=spacy_model,
            require_spacy=require_spacy,
        )
        planner_configs.append(config)
        return config

    monkeypatch.setattr(utterplan_adapter, "planner_config", planner_config)

    result = speech.speak_request(SpeakRequest(text="Hello", engine="kokoro", target="kokoro-v1"))

    assert isinstance(result, SpeakResult)
    assert len(planner_configs) == 1
    assert planner_configs[0].language == "en-US"
    assert planner_configs[0].spacy_model is None
    assert planner_configs[0].require_spacy is False
    assert any(call[0] == "compose" for call in setup["calls"])


@pytest.mark.parametrize("token_fields", [("span", "pos", "tag"), ("morph",)])
def test_required_linguistics_uses_installed_model_for_profile_requirements(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, token_fields: tuple[str, ...]
) -> None:
    from readio import spacy_resources
    from readio.integrations import utterplan as utterplan_adapter

    original_planner_config = utterplan_adapter.planner_config
    setup = _install_pipeline(monkeypatch, tmp_path)
    setup["profile"].roles["narrator"].requirements = SimpleNamespace(token_fields=token_fields)
    models = tuple(
        SimpleNamespace(
            tier=tier,
            model=model,
            installed=tier == "sm",
        )
        for tier, model in (
            ("sm", "en_core_web_sm"),
            ("md", "en_core_web_md"),
            ("lg", "en_core_web_lg"),
            ("trf", "en_core_web_trf"),
        )
    )
    monkeypatch.setattr(spacy_resources, "list_spacy_models", lambda _language: models)
    planner_configs: list[Any] = []

    def planner_config(
        language: str, *, spacy_model: str | None = None, require_spacy: bool = False
    ) -> Any:
        config = original_planner_config(
            language, spacy_model=spacy_model, require_spacy=require_spacy
        )
        planner_configs.append(config)
        return config

    monkeypatch.setattr(utterplan_adapter, "planner_config", planner_config)

    result = speech.speak_request(SpeakRequest(text="Hello", engine="kokoro", target="kokoro-v1"))

    assert isinstance(result, SpeakResult)
    assert [call[0] for call in setup["calls"][:3]] == ["profile", "compile", "build"]
    assert len(planner_configs) == 1
    linguistics = planner_configs[0].linguistics
    assert linguistics.use_spacy is True
    assert linguistics.require_spacy is True
    assert linguistics.spacy_model == "en_core_web_sm"


def test_speak_request_uses_semantic_in_memory_pipeline_and_bounded_replan(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    setup = _install_pipeline(monkeypatch, tmp_path)
    request = SpeakRequest(
        text="Hello, semantic world.",
        engine="kokoro",
        target="kokoro-v1",
        voice="af_heart",
        language="en-US",
    )

    result = speech.speak_request(request, on_progress=setup["progress"].append)

    assert [call[0] for call in setup["calls"]] == [
        "profile",
        "compile",
        "build",
        "preflight",
        "build",
        "preflight",
        "render",
        "buffer",
        "compose",
    ]
    assert setup["calls"][1][1:4] == (request.text, "plain", "en-US")
    assert setup["calls"][3][2] is None
    assert setup["calls"][5][2] is None
    assert setup["calls"][4][3] is setup["plan1"]
    assert setup["calls"][4][4].status == "replan"
    assert setup["calls"][6][1] is setup["plan2"]
    assert setup["calls"][7][3] == (
        {
            "text": "Hello",
            "char_start": 0,
            "char_end": 5,
            "start_sample": 0,
            "end_sample": 2,
        },
    )
    speech_audio = setup["rendered"].rendered[0].speech.audio
    buffer_call = next(call for call in setup["calls"] if call[0] == "buffer")
    compose_call = next(call for call in setup["calls"] if call[0] == "compose")
    composed_input = compose_call[2][(1, _SEGMENT_ID)]
    assert buffer_call[1] is speech_audio
    assert composed_input.audio is speech_audio
    assert np.array_equal(speech_audio, np.array([0.25, -0.25], dtype=np.float32))
    assert result.profile_id == "profile-1"
    assert isinstance(result.audio, AudioBuffer)
    assert result.audio.sample_rate == 24000
    assert len(result.audio) == 3
    assert result.audio.channels == 1
    assert result.audio.audio.tolist() == [0.5, -0.5, 0.0]
    assert result.warnings == ("compiler note", "render note", "compose note")
    assert result.elapsed_seconds is not None
    assert {event.stage for event in setup["progress"]} == {"compile", "render", "compose"}
    assert not list(tmp_path.iterdir()), "semantic speech must not create pipeline files"


def test_direct_voice_profile_creation_and_stored_profile_overrides(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import readio.integrations.voicerender as render_adapter

    created: list[dict[str, Any]] = []
    direct_profile = SimpleNamespace(profile_id="direct-profile")
    monkeypatch.setattr(
        render_adapter,
        "create_render_profile",
        lambda **options: created.append(options) or direct_profile,
    )
    direct = speech._profile_for_request(
        SpeakRequest(
            text="hello",
            voice="kokoro:kokoro-v1/af_heart",
            language="en-GB",
            speaker=3,
            engine_options={"speed": 1.2},
        )
    )
    assert direct is direct_profile
    assert created[0]["engine"] == "kokoro"
    assert created[0]["target_id"] == "kokoro-v1"
    assert created[0]["voice"] == "af_heart"
    assert created[0]["language"] == "en-GB"
    assert created[0]["speaker"] == 3
    assert created[0]["options"] == {"speed": 1.2}

    stored = RenderProfile(
        roles={
            "narrator": RoleProfile(
                language="en-US",
                binding={"renderer": "kokoro", "target_id": "kokoro-v1", "voice": "a"},
            ),
            "guide": RoleProfile(
                language="fr-FR",
                binding={
                    "renderer": "kokoro",
                    "target_id": "kokoro-v1",
                    "engine_options": {"speed": 1.0, "lexicons": ["profile-lexicon"]},
                },
            ),
        },
        default_role="narrator",
    ).with_identity()
    monkeypatch.setattr(render_adapter, "load_render_profile", lambda _path: stored)
    profile_calls: list[tuple[str, dict[str, Any]]] = []

    def resolve_options(**options: Any) -> dict[str, Any]:
        profile_calls.append(("resolve", options))
        return {"speed": options["options"]["speed"], "lexicons": ["canonical-guide"]}

    def update_role(profile: RenderProfile, role: str, **options: Any) -> RenderProfile:
        profile_calls.append(("set", options))
        old_role = profile.roles[role]
        binding = dict(old_role.binding)
        binding["speaker"] = options["speaker"]
        binding["engine_options"] = options["options"]
        roles = dict(profile.roles)
        roles[role] = RoleProfile(
            language=options["language"], binding=binding, requirements=old_role.requirements
        )
        default_role = role if options["make_default"] else profile.default_role
        return RenderProfile(roles=roles, default_role=default_role).with_identity()

    monkeypatch.setattr(render_adapter, "resolve_pronunciation_options", resolve_options)
    monkeypatch.setattr(render_adapter, "set_profile_role", update_role)
    resolved = speech._profile_for_request(
        SpeakRequest(
            text="hello",
            profile=tmp_path / "profile.toml",
            role="guide",
            language="de-DE",
            speaker="speaker-a",
            engine_options={"speed": 1.3},
            pronunciation=PronunciationOptions(lexicons=("guide",)),
        )
    )

    assert resolved.default_role == "guide"
    assert resolved.roles["guide"].language == "de-DE"
    assert resolved.roles["guide"].binding["speaker"] == "speaker-a"
    assert resolved.roles["guide"].binding["engine_options"] == {
        "speed": 1.3,
        "lexicons": ["canonical-guide"],
    }
    assert "lexicons" not in profile_calls[0][1]["options"]
    assert profile_calls[0][0] == "resolve"
    assert profile_calls[1][0] == "set"
    assert profile_calls[1][1]["options"] == {
        "speed": 1.3,
        "lexicons": ["canonical-guide"],
    }
    assert stored.default_role == "narrator"
    assert stored.roles["guide"].language == "fr-FR"
    assert stored.roles["guide"].binding["engine_options"] == {
        "speed": 1.0,
        "lexicons": ["profile-lexicon"],
    }
    assert resolved.profile_id != stored.profile_id
    assert not list(tmp_path.iterdir()), "loading and adapting profiles must not persist artifacts"


def test_profile_pronunciation_override_requires_role_for_multi_role_profile(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import readio.integrations.voicerender as render_adapter

    profile = RenderProfile(
        roles={
            "narrator": RoleProfile(
                language="en-US",
                binding={"engine": "kokoro", "target_id": "v1", "voice": "a"},
            ),
            "guide": RoleProfile(
                language="en-US",
                binding={"engine": "kokoro", "target_id": "v1", "voice": "b"},
            ),
        },
        default_role="narrator",
    ).with_identity()
    monkeypatch.setattr(render_adapter, "load_render_profile", lambda _path: profile)

    with pytest.raises(WorkflowResolutionError, match="require an explicit role"):
        speech._profile_for_request(
            SpeakRequest(
                text="hello",
                profile=Path("multi-role.toml"),
                pronunciation=PronunciationOptions(lexicons=("guide",)),
            )
        )


def test_direct_speak_resolves_pronunciation_before_profile_creation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import readio.integrations.voicerender as render_adapter

    calls: list[tuple[str, dict[str, Any]]] = []
    profile = SimpleNamespace(profile_id="pronunciation-profile")
    monkeypatch.setattr(
        render_adapter,
        "resolve_pronunciation_options",
        lambda **options: (
            calls.append(("resolve", options)) or {"speed": 1.2, "lexicons": ["canonical-lexicon"]}
        ),
    )
    monkeypatch.setattr(
        render_adapter,
        "create_render_profile",
        lambda **options: calls.append(("create", options)) or profile,
    )

    resolved = speech._profile_for_request(
        SpeakRequest(
            text="Who is there?",
            voice="kokoro:kokoro-v1/af_heart",
            language="en-US",
            engine_options={"speed": 1.2},
            pronunciation=PronunciationOptions(
                lexicons=["lexhint"],
                g2lex_files=[Path("custom.g2lex")],
                lexicon_data_policy="installed-only",
            ),
        )
    )

    assert resolved is profile
    assert [name for name, _options in calls] == ["resolve", "create"]
    resolver_options = calls[0][1]
    assert resolver_options["engine"] == "kokoro"
    assert resolver_options["target"] == "kokoro-v1"
    assert resolver_options["lexicons"] == ("lexhint",)
    assert resolver_options["g2lex_files"] == (Path("custom.g2lex"),)
    assert resolver_options["lexicon_data_policy"] == "installed-only"
    assert calls[1][1]["options"] == {"speed": 1.2, "lexicons": ["canonical-lexicon"]}


@pytest.mark.parametrize(
    ("voice_selector", "expected_voice"),
    [
        ("pocket:english_2026-10/alba", "alba"),
        ("pocket:english_2026-10/kokoro:af_heart", "kokoro:af_heart"),
    ],
)
def test_pocket_voice_selector_creates_render_profile(
    monkeypatch: pytest.MonkeyPatch,
    voice_selector: str,
    expected_voice: str,
) -> None:
    import readio.integrations.voicerender as render_adapter

    created: list[dict[str, Any]] = []
    profile = SimpleNamespace(profile_id="pocket-profile")
    monkeypatch.setattr(
        render_adapter,
        "create_render_profile",
        lambda **options: created.append(options) or profile,
    )

    resolved = speech._profile_for_request(
        SpeakRequest(
            text="I see interfered decisions.",
            voice=voice_selector,
        )
    )

    assert resolved is profile
    assert created == [
        {
            "engine": "pocket",
            "target_id": "english_2026-10",
            "language": "en-US",
            "role": "narrator",
            "voice": expected_voice,
            "speaker": None,
            "options": {},
            "offline": False,
            "refresh": False,
        }
    ]


def test_speak_convenience_function_builds_pronunciation_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests: list[SpeakRequest] = []
    monkeypatch.setattr(
        speech, "speak_request", lambda request, **_kwargs: requests.append(request) or object()
    )

    result = speech.speak(
        "Hello",
        no_play=True,
        lexicons=["first", "second"],
        g2lex_files=[Path("custom.g2lex")],
        lexicon_data_policy="auto",
    )

    assert result is not None
    assert requests[0].pronunciation.lexicons == ("first", "second")
    assert requests[0].pronunciation.g2lex_files == (Path("custom.g2lex"),)
    assert requests[0].pronunciation.lexicon_data_policy == "auto"


def test_speak_request_synthesizes_direct_mimo_selector_with_fake_backend(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    setup = _install_pipeline(monkeypatch, tmp_path)
    request = SpeakRequest(
        text="Who is there?",
        voice="mimo:mimo-v2.5-tts/Chloe",
        language="en-us",
    )

    result = speech.speak_request(request)

    profile_options = setup["calls"][0][1]
    assert profile_options["engine"] == "mimo"
    assert profile_options["target_id"] == "mimo-v2.5-tts"
    assert profile_options["voice"] == "Chloe"
    assert profile_options["language"] == "en-us"
    stages = [call[0] for call in setup["calls"]]
    assert stages.index("preflight") < stages.index("render") < stages.index("compose")
    assert isinstance(result, SpeakResult)


@pytest.mark.parametrize(
    ("request_language", "expected_language"),
    [(None, "fr-FR"), ("de-DE", "de-DE")],
)
def test_speak_request_uses_profile_role_language(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    request_language: str | None,
    expected_language: str,
) -> None:
    import readio.integrations.voicerender as render_adapter

    setup = _install_pipeline(monkeypatch, tmp_path)
    stored = RenderProfile(
        roles={
            "narrator": RoleProfile(
                language="fr-FR",
                binding={"engine": "kokoro", "target_id": "kokoro-v1", "voice": "a"},
            )
        },
        default_role="narrator",
    ).with_identity()
    profile_path = tmp_path / "profile.toml"

    def load_profile(path: Path) -> RenderProfile:
        setup["calls"].append(("profile", path))
        return stored

    monkeypatch.setattr(render_adapter, "load_render_profile", load_profile)

    def update_profile(profile: RenderProfile, role: str, **options: Any) -> RenderProfile:
        roles = dict(profile.roles)
        old_role = roles[role]
        roles[role] = RoleProfile(
            language=options["language"],
            binding=old_role.binding,
            requirements=old_role.requirements,
        )
        return RenderProfile(roles=roles, default_role=profile.default_role).with_identity()

    monkeypatch.setattr(render_adapter, "set_profile_role", update_profile)
    request = SpeakRequest(
        text="Bonjour",
        profile=profile_path,
        language=request_language,
    )

    speech.speak_request(request)

    assert [call[0] for call in setup["calls"][:3]] == ["profile", "compile", "build"]
    assert setup["calls"][1][1:4] == (request.text, "plain", expected_language)
    assert stored.roles["narrator"].language == "fr-FR"


def test_profile_and_direct_voice_arguments_are_mutually_exclusive() -> None:
    with pytest.raises(ValueError, match="mutually exclusive"):
        SpeakRequest(text="hello", profile=Path("profile.toml"), engine="kokoro")


def test_preflight_rejection_uses_detail_source_and_occurrence_fields(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    failure = SimpleNamespace(
        status="error",
        segment_number=4,
        segment_id=_SEGMENT_ID,
        metric="max_words",
        measured=150,
        maximum=100,
        source="fake.measure",
        detail="capacity exceeded",
    )
    setup = _install_pipeline(
        monkeypatch, tmp_path, preflights=[_report("reject", checks=(failure,))]
    )

    with pytest.raises(WorkflowStageError) as caught:
        speech.speak_request(SpeakRequest(text="hello", engine="kokoro", target="kokoro-v1"))

    error = caught.value
    assert error.stage == "preflight"
    assert error.package == "voicerender"
    assert error.variant == setup["profile"].profile_id
    assert error.selector == f"speech 4 ({_SEGMENT_ID})"
    assert "capacity exceeded" in str(error)
    assert "max_words=150/100" in str(error)
    assert "source=fake.measure" in str(error)
    assert error.details["specialist_code"] == "voicerender.preflight.reject"
    assert error.details["first_failure"] == {
        "source": "fake.measure",
        "detail": "capacity exceeded",
        "segment_number": 4,
        "segment_id": _SEGMENT_ID,
    }
    assert error.details["status"] == "reject"
    assert error.details["checks"][0]["detail"] == "capacity exceeded"
    assert error.details["checks"][0]["source"] == "fake.measure"
    assert isinstance(error.cause, RuntimeError)
    assert "capacity exceeded" in str(error.cause)
    assert error.__cause__ is error.cause
    assert not any(call[0] in {"render", "compose"} for call in setup["calls"])


def test_preflight_specialist_exception_preserves_workflow_context(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import readio.integrations.voicerender as render_adapter

    class SpecialistFailure(RuntimeError):
        code = "fake.preflight.unavailable"

    setup = _install_pipeline(monkeypatch, tmp_path)
    specialist_error = SpecialistFailure("preflight inspection failed")

    def fail_preflight(*_args: Any, **_kwargs: Any) -> Any:
        raise specialist_error

    monkeypatch.setattr(render_adapter, "preflight_render_plan", fail_preflight)

    with pytest.raises(WorkflowStageError, match="preflight inspection failed") as caught:
        speech.speak_request(SpeakRequest(text="hello", engine="kokoro", target="kokoro-v1"))

    error = caught.value
    assert error.stage == "preflight"
    assert error.package == "voicerender"
    assert error.variant == setup["profile"].profile_id
    assert error.details["specialist_code"] == "fake.preflight.unavailable"
    assert error.cause is specialist_error
    assert error.__cause__ is specialist_error
    assert not any(call[0] in {"render", "compose"} for call in setup["calls"])


def test_preflight_rejection_omits_null_measurements(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    failure = SimpleNamespace(
        status="error",
        segment_number=1,
        segment_id=_SEGMENT_ID,
        metric="unknown",
        measured=None,
        maximum=None,
        source="fake.no_measurement",
        detail="Engine did not provide an authoritative request measurement",
    )
    setup = _install_pipeline(
        monkeypatch, tmp_path, preflights=[_report("reject", checks=(failure,))]
    )

    with pytest.raises(WorkflowStageError) as caught:
        speech.speak_request(SpeakRequest(text="hello", engine="kokoro", target="kokoro-v1"))

    message = str(caught.value)
    assert "Engine did not provide an authoritative request measurement" in message
    assert "source=fake.no_measurement" in message
    assert "unknown None / None" not in message
    assert "None / None" not in message
    assert "unknown" not in message
    assert caught.value.details["checks"][0]["source"] == "fake.no_measurement"
    assert not any(call[0] in {"render", "compose"} for call in setup["calls"])


def test_preflight_rejection_without_occurrence_fields_has_no_selector(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    failure = SimpleNamespace(
        status="error",
        source="fake.unidentified",
        detail="unidentified preflight failure",
    )
    _install_pipeline(monkeypatch, tmp_path, preflights=[_report("reject", checks=(failure,))])

    with pytest.raises(WorkflowStageError) as caught:
        speech.speak_request(SpeakRequest(text="hello", engine="kokoro", target="kokoro-v1"))

    assert caught.value.selector is None
    assert "unidentified preflight failure" in str(caught.value)


def test_render_failure_preserves_specialist_diagnostics_and_occurrence_identity(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import readio.integrations.voicerender as render_adapter

    setup = _install_pipeline(monkeypatch, tmp_path, preflights=[_report("ok")])
    failure = SimpleNamespace(
        rendered=(),
        warnings=(),
        error="engine could not synthesize occurrence",
        error_code="engine.render_failed",
        error_segment_number=3,
        error_segment_id=_SEGMENT_ID,
        error_engine="kokoro",
        error_type="EngineError",
        error_diagnostic={"reason": "unavailable"},
        selection_complete=False,
        fresh_preflight=None,
    )
    monkeypatch.setattr(
        render_adapter, "render_renderplan_memory", lambda *_args, **_kwargs: failure
    )

    with pytest.raises(
        WorkflowStageError, match="engine could not synthesize occurrence"
    ) as caught:
        speech.speak_request(SpeakRequest(text="hello", engine="kokoro", target="kokoro-v1"))

    error = caught.value
    assert error.stage == "render"
    assert error.code == "stage_failed"
    assert error.details["specialist_code"] == "engine.render_failed"
    assert error.selector == f"speech 3 ({_SEGMENT_ID})"
    assert error.details["error_engine"] == "kokoro"
    assert error.details["error_diagnostic"] == {"reason": "unavailable"}
    assert isinstance(error.cause, RuntimeError)
    assert not any(call[0] == "compose" for call in setup["calls"])


def test_late_render_replan_builds_new_plan_and_restarts_preflight(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import readio.integrations.voicerender as render_adapter

    setup = _install_pipeline(monkeypatch, tmp_path, preflights=[_report("ok"), _report("ok")])
    late_replan = _late_replan_result()
    render_results = [late_replan, setup["rendered"]]

    def render_memory(plan: Any, *, preflight: Any, on_event: Any) -> Any:
        setup["calls"].append(("render", plan, preflight))
        return render_results.pop(0)

    monkeypatch.setattr(render_adapter, "render_renderplan_memory", render_memory)

    result = speech.speak_request(SpeakRequest(text="hello", engine="mimo", target="mimo-v2.5-tts"))

    assert isinstance(result, SpeakResult)
    assert [call[0] for call in setup["calls"]] == [
        "profile",
        "compile",
        "build",
        "preflight",
        "render",
        "build",
        "preflight",
        "render",
        "buffer",
        "compose",
    ]
    build_calls = [call for call in setup["calls"] if call[0] == "build"]
    assert build_calls[1][3] is setup["plan1"]
    assert build_calls[1][4] is late_replan.fresh_preflight
    preflight_calls = [call for call in setup["calls"] if call[0] == "preflight"]
    assert preflight_calls[0][1] is setup["plan1"]
    assert preflight_calls[1][1] is setup["plan2"]


def test_late_replan_rejects_repeated_plan_identity(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import readio.integrations.voicerender as render_adapter

    setup = _install_pipeline(
        monkeypatch, tmp_path, preflights=[_report("ok")], repeated_replan=True
    )
    late_replan = _late_replan_result()
    monkeypatch.setattr(
        render_adapter,
        "render_renderplan_memory",
        lambda plan, **options: setup["calls"].append(("late-render", plan)) or late_replan,
    )

    with pytest.raises(
        WorkflowReplanError, match="did not produce a new RenderPlan identity"
    ) as caught:
        speech.speak_request(SpeakRequest(text="hello", engine="mimo", target="mimo-v2.5-tts"))

    assert caught.value.details["previous_render_plan_id"] == "render-plan-1"
    assert caught.value.details["replanned_render_plan_id"] == "render-plan-1"
    assert len([call for call in setup["calls"] if call[0] == "preflight"]) == 1
    assert not any(call[0] == "compose" for call in setup["calls"])


def test_replan_budget_is_shared_by_early_and_late_feedback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import readio.integrations.utterplan as plan_adapter
    import readio.integrations.voicerender as render_adapter

    late_replan = _late_replan_result()
    early_replan = _report("replan", replan=late_replan.fresh_preflight.replan)
    setup = _install_pipeline(
        monkeypatch,
        tmp_path,
        preflights=[early_replan, _report("ok"), _report("ok")],
    )
    next_plan_number = 2

    def build_plan(
        _flow: Any, _profile: Any, *, previous_plan: Any = None, preflight: Any = None
    ) -> Any:
        nonlocal next_plan_number
        setup["calls"].append(("mixed-build", previous_plan, preflight))
        if previous_plan is None:
            return setup["plan1"]
        plan = SimpleNamespace(plan_id=f"render-plan-{next_plan_number}")
        next_plan_number += 1
        return plan

    def render_late_replan(plan: Any, **_options: Any) -> Any:
        setup["calls"].append(("late-render", plan))
        return late_replan

    monkeypatch.setattr(plan_adapter, "build_render_plan", build_plan)
    monkeypatch.setattr(render_adapter, "render_renderplan_memory", render_late_replan)
    monkeypatch.setattr(speech, "MAX_SPEAK_REPLANS", 2)

    with pytest.raises(WorkflowReplanError, match="more than 2 replans") as caught:
        speech.speak_request(SpeakRequest(text="hello", engine="mimo", target="mimo-v2.5-tts"))

    assert caught.value.details["replan_count"] == 2
    assert len([call for call in setup["calls"] if call[0] == "preflight"]) == 3
    assert len([call for call in setup["calls"] if call[0] == "late-render"]) == 2
    assert not any(call[0] == "compose" for call in setup["calls"])


def test_replan_rejects_repeated_plan_identity(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    setup = _install_pipeline(monkeypatch, tmp_path, repeated_replan=True)

    with pytest.raises(
        WorkflowReplanError, match="did not produce a new RenderPlan identity"
    ) as caught:
        speech.speak_request(SpeakRequest(text="hello", engine="kokoro", target="kokoro-v1"))

    assert caught.value.details["previous_render_plan_id"] == "render-plan-1"
    assert caught.value.details["replanned_render_plan_id"] == "render-plan-1"
    assert not any(call[0] == "render" for call in setup["calls"])


def test_replan_loop_is_bounded(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    setup = _install_pipeline(monkeypatch, tmp_path, repeated_replan=False)
    next_id = 2

    import readio.integrations.utterplan as plan_adapter

    def new_plan(
        _flow: Any, _profile: Any, *, previous_plan: Any = None, preflight: Any = None
    ) -> Any:
        nonlocal next_id
        setup["calls"].append(("bounded-build", previous_plan, preflight))
        if previous_plan is None:
            return setup["plan1"]
        plan = SimpleNamespace(plan_id=f"render-plan-{next_id}")
        next_id += 1
        return plan

    import readio.integrations.voicerender as render_adapter

    def always_replan(plan: Any, *, output: Any, **_options: Any) -> Any:
        setup["calls"].append(("bounded-preflight", plan, output))
        return _report(
            "replan",
            replan=(
                SimpleNamespace(
                    segment_number=2,
                    segment_id=_SEGMENT_ID,
                    metric="max_words",
                    measured=101,
                    maximum=100,
                ),
            ),
        )

    monkeypatch.setattr(plan_adapter, "build_render_plan", new_plan)
    monkeypatch.setattr(render_adapter, "preflight_render_plan", always_replan)
    monkeypatch.setattr(speech, "MAX_SPEAK_REPLANS", 2)

    with pytest.raises(WorkflowReplanError, match="more than 2 replans") as caught:
        speech.speak_request(SpeakRequest(text="hello", engine="kokoro", target="kokoro-v1"))

    assert caught.value.details["replan_count"] == 2
    assert len([call for call in setup["calls"] if call[0] == "bounded-preflight"]) == 3
    assert f"speech 2 ({_SEGMENT_ID})" in str(caught.value)


def test_readio_synthesize_is_pure_and_speak_delegates_to_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    service_module = importlib.import_module("readio.api.service")
    monkeypatch.chdir(tmp_path)
    result = SpeakResult(
        audio=AudioBuffer(audio=np.array([0.2, -0.2], dtype=np.float32), sample_rate=22050),
        profile_id="profile-1",
    )
    calls: list[Any] = []
    synthesize_options: list[dict[str, Any]] = []

    def synthesize(_request: SpeakRequest, **options: Any) -> SpeakResult:
        synthesize_options.append(options)
        return result

    monkeypatch.setattr(service_module, "_speak_request", synthesize)
    monkeypatch.setattr(
        service_module,
        "play_audio",
        lambda audio, rate: calls.append((audio.copy(), rate)),
    )
    api = service_module.Readio()
    request = SpeakRequest(text="Hello", engine="kokoro", target="kokoro-v1")
    token = CancellationToken()

    assert api.synthesize(request, cancellation=token) is result
    assert synthesize_options[-1]["cancellation"] is token
    assert calls == []

    original_synthesize = api.synthesize
    delegated: list[dict[str, Any]] = []

    def synthesize_spy(_request: SpeakRequest, **options: Any) -> SpeakResult:
        delegated.append(options)
        return original_synthesize(_request, **options)

    monkeypatch.setattr(api, "synthesize", synthesize_spy)
    assert api.speak(request) is result
    assert len(delegated) == 1
    assert calls[0][1] == 22050
    assert calls[0][0].tolist() == pytest.approx([0.2, -0.2])
    assert api.speak(request, play=False) is result
    assert len(calls) == 1
    assert len(delegated) == 2
    assert not list(tmp_path.iterdir()), (
        "semantic speech and playback must not require pipeline files"
    )


def test_runtime_speech_has_no_readio_engine_import() -> None:
    source = Path(speech.__file__).read_text(encoding="utf-8")
    assert "readio.engines" not in source


def test_play_audio_uses_generic_mono_output_stream(monkeypatch: pytest.MonkeyPatch) -> None:

    captured: dict[str, Any] = {}

    class OutputStream:
        def __init__(
            self,
            *,
            samplerate: int,
            channels: int,
            device: str | int | None,
            dtype: str,
        ) -> None:
            captured["samplerate"] = samplerate
            captured["channels"] = channels
            captured["device"] = device
            captured["dtype"] = dtype

        def start(self) -> None:
            captured["started"] = True

        def write(self, audio: np.ndarray) -> None:
            captured["audio"] = audio.copy()

        def stop(self) -> None:
            captured["stopped"] = True

        def close(self) -> None:
            captured["closed"] = True

    monkeypatch.setitem(sys.modules, "sounddevice", SimpleNamespace(OutputStream=OutputStream))
    audio = np.array([0.25, -0.5], dtype=np.float32)
    speech.play_audio(audio, 22050)

    assert captured["samplerate"] == 22050
    assert captured["channels"] == 1
    assert captured["dtype"] == "float32"
    assert captured["audio"].reshape(-1).tolist() == [0.25, -0.5]


def test_speak_request_validates_boundary_and_copies_engine_options() -> None:
    with pytest.raises(ValueError, match="whitespace-only"):
        SpeakRequest(text="  \t\n")
    with pytest.raises(ValueError, match="mutually exclusive"):
        SpeakRequest(text="hello", profile=Path("profile.toml"), voice="engine:target/voice")
    with pytest.raises(ValueError, match="requires --profile"):
        SpeakRequest(text="hello", role="narrator")
    with pytest.raises(ValueError, match="spacy_model_size"):
        SpeakRequest(text="hello", spacy_model_size="en_core_web_lg")
    assert SpeakRequest(text="hello", spacy_model_size="lg").spacy_model_size == "lg"

    options = {"speed": 1.0}
    request = SpeakRequest(text="hello", engine_options=options)
    options["speed"] = 1.5
    assert request.engine_options == {"speed": 1.0}
    with pytest.raises(TypeError):
        request.engine_options["speed"] = 2.0  # type: ignore[index]
    assert not hasattr(request, "__dict__")


def test_audio_buffer_validates_sample_rate_and_channel_shape() -> None:
    with pytest.raises(ValueError, match="sample_rate"):
        AudioBuffer(audio=np.array([0.0]), sample_rate=0)
    with pytest.raises(ValueError, match="one- or two-dimensional"):
        AudioBuffer(audio=np.array(0.0), sample_rate=22050)
    with pytest.raises(ValueError, match="channel dimension"):
        AudioBuffer(audio=np.empty((2, 0)), sample_rate=22050)


def test_audio_buffer_wav_bytes_are_in_memory_and_preserve_audio_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def filesystem_access(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("to_wav_bytes must not access the filesystem")

    monkeypatch.setattr(Path, "open", filesystem_access)
    monkeypatch.setattr(Path, "mkdir", filesystem_access)
    buffer = AudioBuffer(
        audio=np.array([[-1.0, 0.25], [1.0, 0.5]], dtype=np.float32),
        sample_rate=24000,
    )

    encoded = buffer.to_wav_bytes()
    assert buffer.frames == 2
    assert buffer.duration_seconds == pytest.approx(2 / 24000)
    assert buffer.channels == 2
    with wave.open(io.BytesIO(encoded), "rb") as stream:
        assert stream.getframerate() == 24000
        assert stream.getnchannels() == 2
        assert stream.getnframes() == 2
        assert stream.getsampwidth() == 2
        assert np.frombuffer(stream.readframes(2), dtype="<i2").tolist() == [
            -32767,
            8192,
            32767,
            16384,
        ]


def test_audio_buffer_write_wav_uses_same_encoder_and_replacement_policy(
    tmp_path: Path,
) -> None:
    path = tmp_path / "nested" / "speech.wav"
    buffer = AudioBuffer(audio=np.array([0.25, -0.25], dtype=np.float32), sample_rate=22050)

    assert buffer.write_wav(path) == path
    assert path.read_bytes() == buffer.to_wav_bytes()
    with pytest.raises(OutputCollisionError):
        buffer.write_wav(path)

    replacement = AudioBuffer(audio=np.array([0.5], dtype=np.float32), sample_rate=16000)
    assert replacement.write_wav(path, replace=True) == path
    assert path.read_bytes() == replacement.to_wav_bytes()
    assert SpeakResult(audio=replacement, profile_id="profile").duration_seconds == pytest.approx(
        1 / 16000
    )


def test_cancellation_token_raises_after_cancel() -> None:
    token = CancellationToken()
    assert not token.cancelled
    token.raise_if_cancelled()

    token.cancel()
    token.cancel()
    assert token.cancelled
    with pytest.raises(WorkflowCancelledError, match="workflow cancelled"):
        token.raise_if_cancelled()


def test_cancelled_synthesis_does_not_compile(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    setup = _install_pipeline(monkeypatch, tmp_path)
    token = CancellationToken()
    token.cancel()

    with pytest.raises(WorkflowCancelledError):
        speech.speak_request(
            SpeakRequest(text="hello", engine="kokoro", target="kokoro-v1"),
            cancellation=token,
        )

    assert setup["calls"] == []


@pytest.mark.parametrize(
    ("stage", "blocked_stage", "blocked_count"),
    (
        ("compile", "build", 0),
        ("profile", "build", 0),
        ("build", "preflight", 0),
        ("preflight", "build", 1),
        ("replan", "preflight", 1),
        ("render", "compose", 0),
        ("compose", "result", 0),
    ),
)
def test_cancellation_after_stage_prevents_following_work(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    stage: str,
    blocked_stage: str,
    blocked_count: int,
) -> None:
    setup = _install_pipeline(monkeypatch, tmp_path)
    import readio.integrations.audiocompose as compose_adapter
    import readio.integrations.utterplan as plan_adapter
    import readio.integrations.voicerender as render_adapter

    operations: dict[str, tuple[Any, str]] = {
        "compile": (plan_adapter, "compile_document"),
        "profile": (render_adapter, "create_render_profile"),
        "build": (plan_adapter, "build_render_plan"),
        "replan": (plan_adapter, "build_render_plan"),
        "preflight": (render_adapter, "preflight_render_plan"),
        "render": (render_adapter, "render_renderplan_memory"),
        "compose": (compose_adapter, "compose_renderplan_memory"),
    }
    module, name = operations[stage]
    operation = getattr(module, name)
    token = CancellationToken()

    def cancel_after(*args: Any, **kwargs: Any) -> Any:
        result = operation(*args, **kwargs)
        if stage != "replan" or kwargs.get("previous_plan") is not None:
            token.cancel()
        return result

    monkeypatch.setattr(module, name, cancel_after)
    with pytest.raises(WorkflowCancelledError):
        speech.speak_request(
            SpeakRequest(text="hello", engine="kokoro", target="kokoro-v1"),
            cancellation=token,
        )

    call_names = [call[0] for call in setup["calls"]]
    assert call_names.count(blocked_stage) == blocked_count
