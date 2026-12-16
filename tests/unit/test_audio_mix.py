"""Music bed and sound effects: schema limits and graph shape."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError as PydanticValidationError

from social_video.edl.render import AudioMix, build_audio_graph
from social_video.ffmpeg.probe import MediaInfo
from social_video.schemas.edl import EDL, AudioBed, EDLRange, SoundEffect


def _bed(**kwargs) -> AudioBed:
    base = {"path": "music.m4a", "reason": "Podkład pod montaż.", "license_confirmed": True}
    return AudioBed(**{**base, **kwargs})


def _edl(**kwargs) -> EDL:
    return EDL(ranges=[EDLRange(source="talk", start=0.0, end=10.0)], **kwargs)


def test_music_and_effects_need_no_licence_declaration() -> None:
    assert not AudioBed(path="music.m4a", reason="r").license_confirmed
    assert not SoundEffect(path="ping.wav", at=1.0, reason="r").license_confirmed


def test_a_bed_louder_than_the_voice_is_not_a_bed() -> None:
    with pytest.raises(PydanticValidationError, match="less than or equal to 0"):
        _bed(gain_db=3.0)


def test_an_effect_after_the_output_ends_is_refused() -> None:
    with pytest.raises(PydanticValidationError, match="lands after"):
        _edl(sound_effects=[SoundEffect(path="p.wav", at=40.0, reason="r", license_confirmed=True)])


def _ranges(duration: float = 10.0):
    from social_video.edl.render import RenderRange

    info = MediaInfo(
        path=Path("talk.mp4"),
        duration=duration,
        size_bytes=1,
        format_name="mp4",
        video=None,
        audio=(),
    )
    return [
        RenderRange(
            video_input=0,
            audio_input=None,
            video_info=info,
            audio_info=info,
            fill_input=None,
            fill_info=None,
            target_frames=int(duration * 30),
            target_duration=duration,
        )
    ]


def test_without_music_the_audio_graph_is_untouched() -> None:
    graph, label = build_audio_graph(_edl(), _ranges(), AudioMix())
    assert "sidechaincompress" not in graph
    assert label == "[cam]"


def test_a_ducked_bed_sidechains_the_speech_into_the_compressor() -> None:
    edl = _edl(audio_bed=_bed(gain_db=-20.0, duck=True, duck_ratio=6.0))
    graph, label = build_audio_graph(edl, _ranges(), AudioMix(bed_input=2))
    assert "asplit=2[spmain][spkey]" in graph
    assert "[bedp][spkey]sidechaincompress=" in graph
    assert "ratio=6.00" in graph
    assert "volume=-20.00dB" in graph
    # The bed must be mixed in, not replace the voice.
    assert "amix=inputs=2:duration=first" in graph
    assert label == "[amixout]"


def test_an_undocked_bed_skips_the_sidechain_but_still_mixes() -> None:
    edl = _edl(audio_bed=_bed(duck=False))
    graph, _ = build_audio_graph(edl, _ranges(), AudioMix(bed_input=2))
    assert "sidechaincompress" not in graph
    assert "amix=inputs=2" in graph


def test_effects_are_delayed_to_their_stated_moment() -> None:
    edl = _edl(
        sound_effects=[
            SoundEffect(path="p.wav", at=1.5, reason="Akcent.", license_confirmed=True),
            SoundEffect(path="q.wav", at=4.0, reason="Akcent.", license_confirmed=True),
        ]
    )
    graph, _ = build_audio_graph(edl, _ranges(), AudioMix(sfx_inputs=(2, 3)))
    assert "adelay=1500|1500" in graph
    assert "adelay=4000|4000" in graph
    assert "amix=inputs=3:duration=first" in graph


def test_an_unnormalised_mix_gets_a_limiter_because_nothing_else_caps_it() -> None:
    edl = _edl(audio_bed=_bed(), normalize_audio=False)
    graph, _ = build_audio_graph(edl, _ranges(), AudioMix(bed_input=2))
    assert "alimiter=limit=0.891" in graph
    normalised, _ = build_audio_graph(_edl(audio_bed=_bed()), _ranges(), AudioMix(bed_input=2))
    assert "alimiter" not in normalised


def test_a_target_level_needs_a_level_under_the_voice_first() -> None:
    with pytest.raises(PydanticValidationError, match="needs under_speech_lufs"):
        _bed(under_endcard_lufs=-22.0)
    assert _bed(under_speech_lufs=-26.0).targets_loudness
    assert not _bed().targets_loudness


def test_planned_levels_raise_the_key_and_step_the_bed_up_under_the_end_card() -> None:
    from social_video.edl.bed import BedLevels

    bed = _bed(duck_attack_ms=35, duck_release_ms=600)
    levels = BedLevels(gain_db=-7.5, key_gain_db=18.0, endcard_gain_db=4.0, endcard_start=10.0)
    graph, _ = build_audio_graph(_edl(audio_bed=bed), _ranges(), AudioMix(bed_input=2),
                                 levels=levels, hold=2.0)  # fmt: skip
    assert "volume=-7.50dB" in graph
    assert "[spkey]volume=18.00dB[spkeyg]" in graph
    assert "[bedp][spkeyg]sidechaincompress=" in graph
    assert "attack=35:release=600" in graph
    assert "volume='if(lt(t,10.000),1," in graph
    # The held end card is part of the measured audio.
    assert "apad=whole_dur=12.000000000" in graph


def test_the_normalisers_single_gain_is_read_back_for_measuring_the_bed() -> None:
    from social_video.edl.bed import normaliser_gain

    assert normaliser_gain(None) == 0.0
    assert normaliser_gain("volume=9.50dB,alimiter=limit=0.8913") == 9.5
    linear = "loudnorm=I=-14.0:TP=-1.0:LRA=11.0:measured_I=-30.00:measured_TP=-12:linear=true"
    assert normaliser_gain(linear) == 16.0
    assert normaliser_gain("loudnorm=I=-14.0:TP=-1.0:LRA=11.0") is None


def test_brand_qa_reads_the_measured_bed_against_its_targets() -> None:
    from social_video.edl.bed import level_problems

    on_target = {"voice_lufs": -14.0, "under_speech_target_lufs": -26.0,
                 "under_speech_lufs": -26.4, "under_endcard_target_lufs": -22.0,
                 "under_endcard_lufs": -21.2}  # fmt: skip
    assert level_problems(on_target) == []
    loud = {**on_target, "under_speech_lufs": -19.0}
    problems = level_problems(loud)
    assert any("5.0 LU below" in p for p in problems)
    assert any("-19.0 LUFS against a target of -26.0" in p for p in problems)
    unmeasured = {k: v for k, v in on_target.items() if k != "under_endcard_lufs"}
    assert any("could not be measured" in p for p in level_problems(unmeasured))
