from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from renderplan import RenderProfile, RoleProfile
from voicerender.renderplan_input import speech_request_from_renderplan
from voicerender.renderprofile import save_render_profile

from readio import speech as readio_speech
from readio.api.types import SpeakRequest, SpeakResult
from readio.integrations import audiocompose as audiocompose_integration
from readio.integrations import utterplan as utterplan_integration
from readio.integrations import voicerender as voicerender_integration


class _NoAcousticRenderer:
    def render(self, *_args: Any, **_kwargs: Any) -> None:
        pytest.fail("frontend preparation must not run acoustic rendering")


def test_id_say_as_reaches_pykokoro_as_character_name_annotations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    kokorog2p = pytest.importorskip("kokorog2p")
    pykokoro = pytest.importorskip("pykokoro")
    from pykokoro.prepared_g2p import PreparedG2PAdapter
    from voicerender.engines.kokoro import _pykokoro_request

    request = SpeakRequest(
        text="Hi, ID child.",
        voice="kokoro:v1.0/am_michael",
        language="en-US",
    )
    profile = RenderProfile(
        roles={
            "narrator": RoleProfile(
                language="en-US",
                binding={"renderer": "kokoro", "target_id": "v1.0", "voice": "am_michael"},
            )
        },
        default_role="narrator",
    ).with_identity()
    compiled = utterplan_integration.compile_document(
        request.text,
        input_format="plain",
        config=utterplan_integration.planner_config("en-US"),
    )
    render_plan = utterplan_integration.build_render_plan(compiled.plan, profile)
    item = render_plan.speech[0]

    assert item.text == "Hi, I D child."
    controls = [control for control in item.controls if control.name == "say_as"]
    assert [
        (control.start, control.end, control.params["interpret_as"]) for control in controls
    ] == [(4, 7, "characters")]

    # Supply deterministic POS/tag fields required by VoiceRender's Kokoro contract.
    item = replace(
        item,
        tokens=replace(
            item.tokens,
            pos=tuple("NOUN" for _ in item.tokens.span),
            tag=tuple("NN" for _ in item.tokens.span),
        ),
        segment_id=None,
    )
    lowered = speech_request_from_renderplan(item)
    assert lowered.text == "Hi, I D child."
    assert [(span.start, span.end, span.interpret_as) for span in lowered.say_as] == [
        (4, 7, "characters")
    ]

    g2p_calls: list[tuple[Any, ...]] = []
    phonemize_prepared = kokorog2p.phonemize_prepared

    def record_annotations(*args: Any, **kwargs: Any) -> Any:
        g2p_calls.append(tuple(kwargs["annotations"] or ()))
        return phonemize_prepared(*args, **kwargs)

    monkeypatch.setattr(kokorog2p, "phonemize_prepared", record_annotations)
    pykokoro_request = _pykokoro_request(lowered, pykokoro)
    with pykokoro.KokoroSynthesizer(
        g2p=PreparedG2PAdapter(),
        renderer=_NoAcousticRenderer(),
    ) as synthesizer:
        prepared = synthesizer.prepare(pykokoro_request)

    character_annotations = [
        annotation for annotation in g2p_calls[0] if annotation.tag == "CHARACTER"
    ]
    assert [(annotation.text, annotation.lemma) for annotation in character_annotations] == [
        ("I", "I"),
        ("D", "D"),
    ]
    character_tokens = [token for token in prepared.alignment_tokens if token.text in {"I", "D"}]
    assert [(token.text, token.phonemes) for token in character_tokens] == [
        ("I", "ˈI"),
        ("D", "dˈi"),
    ]


def test_compiled_id_say_as_reaches_kitten_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from voicerender.engines.base import EngineSelection, SayAsSpan
    from voicerender.engines.kittensynth import KittenSynthEngineAdapter
    from voicerender.engines.registry import _ADAPTERS

    text = "Hi, ID child."
    compiled = utterplan_integration.compile_document(
        text,
        input_format="plain",
        config=utterplan_integration.planner_config("en-US"),
    )
    profile = RenderProfile(
        roles={
            "narrator": RoleProfile(
                language="en-US",
                binding={
                    "renderer": "kitten",
                    "target_id": "nano-0.8-int8",
                    "voice": "Jasper",
                },
            )
        },
        default_role="narrator",
    ).with_identity()
    render_plan = utterplan_integration.build_render_plan(compiled.plan, profile)
    item = render_plan.speech[0]
    adapter = KittenSynthEngineAdapter()
    if not adapter.capabilities().supports_say_as:
        pytest.skip("Kitten adapter does not support say_as controls")
    monkeypatch.setattr(adapter, "probe_api", lambda: SimpleNamespace(compatible=True))
    monkeypatch.setitem(_ADAPTERS, "kitten", adapter)
    monkeypatch.setattr(
        "voicerender.renderplan_input.resolve_voice",
        lambda _request: (
            EngineSelection(
                engine="kitten",
                target_id="nano-0.8-int8",
                language="en-US",
                voice="Jasper",
            ),
            (),
        ),
    )

    lowered = speech_request_from_renderplan(item)
    start = lowered.text.index("I D")

    assert lowered.text == "Hi, I D child."
    assert lowered.say_as == (SayAsSpan(start, start + len("I D"), "characters"),)


def test_speak_request_composes_rendered_audio_in_memory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    profile = RenderProfile(
        roles={
            "narrator": RoleProfile(
                language="en-US",
                binding={"renderer": "kokoro", "target_id": "v1.0", "voice": "am_michael"},
            )
        },
        default_role="narrator",
    ).with_identity()
    profile_path = save_render_profile(profile, tmp_path / "kokoro.toml")
    request = SpeakRequest(
        text="Hi, ID child.",
        profile=profile_path,
        language="en-US",
    )

    preflight_plans: list[Any] = []
    rendered_plans: list[Any] = []
    composed_plans: list[Any] = []

    def fake_preflight(render_plan: Any, **_kwargs: Any) -> Any:
        preflight_plans.append(render_plan)
        return SimpleNamespace(status="ok")

    def fake_render(render_plan: Any, **_kwargs: Any) -> Any:
        rendered_plans.append(render_plan)
        item = render_plan.speech[0]
        occurrence = SimpleNamespace(
            number=item.number,
            segment_id=item.segment_id or item.computed_id(),
            speech=SimpleNamespace(
                audio=np.asarray([0.125, -0.125, 0.25, -0.25], dtype=np.float32),
                sample_rate=24000,
            ),
        )
        return SimpleNamespace(
            rendered=(occurrence,),
            warnings=(),
            error=None,
            selection_complete=True,
        )

    monkeypatch.setattr(voicerender_integration, "preflight_render_plan", fake_preflight)
    monkeypatch.setattr(voicerender_integration, "render_renderplan_memory", fake_render)
    real_compose = audiocompose_integration.compose_renderplan_memory

    def observe_compose(render_plan: Any, buffers: Any, **options: Any) -> Any:
        composed_plans.append(render_plan)
        return real_compose(render_plan, buffers, **options)

    monkeypatch.setattr(audiocompose_integration, "compose_renderplan_memory", observe_compose)

    result = readio_speech.speak_request(request)

    assert isinstance(result, SpeakResult)
    assert result.audio.sample_rate == 24000
    assert result.audio.frames > 0
    assert len(preflight_plans) == len(rendered_plans) == len(composed_plans) == 1
    controls = [
        control for control in composed_plans[0].speech[0].controls if control.name == "say_as"
    ]
    assert [
        (control.start, control.end, control.params["interpret_as"]) for control in controls
    ] == [(4, 7, "characters")]
