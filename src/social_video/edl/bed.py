"""The music bed's level, measured where the viewer hears it.

A bed's gain used to be a raw number applied to the music file before the
voice was brought to its target. The render then raised the whole mix by
whatever the voice needed, so the same `gain_db` put the music 6 dB under a
loud recording and 30 dB under a quiet one. The ducking had the same fault:
its threshold was compared with the voice as recorded, so a quiet recording
never crossed it and the bed was never pulled down.

Here the level is a target in the finished file. The render measures the
speech, works out the gain the mix is about to get, and sets the bed so that
it lands at `under_speech_lufs` while someone speaks and at
`under_endcard_lufs` under a held end card. The ducking key is raised by the
same gain, so its threshold is a level of the finished voice. The bed's level
is then measured on its own, through the same chain, and recorded.

The sidechain compressor's gain depends on the key alone, not on the bed it
is applied to, so moving the bed's input gain moves its ducked output by
exactly as much: one measurement at a known gain is enough to solve for the
target.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from social_video.ffmpeg.filters import LOUDNORM_I
from social_video.schemas.edl import AudioBed

#: How long the bed takes to move to its end-card level.
ENDCARD_RAMP_S = 0.3
#: A window shorter than this has no meaningful integrated loudness.
MIN_WINDOW_S = 1.0
#: A computed gain is kept inside this range, whatever the music measures.
MAX_BED_GAIN_DB = 30.0
#: How far a measured level may sit from its target before QA says so.
TARGET_TOLERANCE_LU = 2.0
#: A bed closer than this to the voice competes with it.
MIN_UNDER_VOICE_LU = 8.0


@dataclass(frozen=True)
class BedLevels:
    """The gains the bed gets in this render, and how they were decided."""

    #: Applied to the bed before ducking.
    gain_db: float
    #: Applied to the ducking key only, so its threshold reads the finished voice.
    key_gain_db: float = 0.0
    #: Extra gain from `endcard_start` on, for a held end card.
    endcard_gain_db: float = 0.0
    endcard_start: float | None = None
    #: The speech as measured before normalisation, and the gain expected for it.
    speech_lufs: float | None = None
    expected_gain_db: float = 0.0
    #: Where speech ends on the output timeline: the end card starts there.
    speech_end: float | None = None
    notes: tuple[str, ...] = field(default_factory=tuple)


def bed_chain(bed: AudioBed, duration: float, levels: BedLevels) -> list[str]:
    """The bed's own filters: format, length, gain, fades and end-card step."""
    chain = [
        "aresample=48000:async=1:first_pts=0",
        "aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo",
        f"apad=whole_dur={duration:.9f}",
        f"atrim=duration={duration:.9f}",
        "asetpts=N/SR/TB",
        f"volume={levels.gain_db:.2f}dB",
    ]
    if bed.fade_in > 0:
        chain.append(f"afade=t=in:st=0:d={min(bed.fade_in, duration):.3f}")
    if bed.fade_out > 0:
        start = max(0.0, duration - bed.fade_out)
        chain.append(f"afade=t=out:st={start:.3f}:d={min(bed.fade_out, duration):.3f}")
    if levels.endcard_start is not None and abs(levels.endcard_gain_db) >= 0.05:
        factor = 10.0 ** (levels.endcard_gain_db / 20.0)
        start = levels.endcard_start
        # Quoted so the commas stay inside the expression; a short ramp, not a step.
        chain.append(
            f"volume='if(lt(t,{start:.3f}),1,"
            f"1+({factor:.6f}-1)*min(1,(t-{start:.3f})/{ENDCARD_RAMP_S}))':eval=frame"
        )
    return chain


def duck_filter(bed: AudioBed) -> str:
    """The sidechain compressor, with the bed's own threshold, ratio and timing."""
    threshold = 10.0 ** (bed.duck_threshold_db / 20.0)
    return (
        f"sidechaincompress=threshold={threshold:.6f}:ratio={bed.duck_ratio:.2f}:"
        f"attack={bed.duck_attack_ms}:release={bed.duck_release_ms}:level_sc=1"
    )


def add_bed_branch(
    parts: list[str],
    speech_label: str,
    bed: AudioBed,
    bed_input: int,
    duration: float,
    levels: BedLevels | None,
) -> tuple[str, str]:
    """Add the bed and its ducking to ``parts``.

    Returns the speech label to mix (the key took a copy) and the bed's label.
    """
    levels = levels or BedLevels(gain_db=bed.gain_db)
    parts.append(f"[{bed_input}:a:0]{','.join(bed_chain(bed, duration, levels))}[bedp]")
    if not bed.duck:
        return speech_label, "[bedp]"
    parts.append(f"{speech_label}asplit=2[spmain][spkey]")
    key = "[spkey]"
    if abs(levels.key_gain_db) >= 0.05:
        parts.append(f"[spkey]volume={levels.key_gain_db:.2f}dB[spkeyg]")
        key = "[spkeyg]"
    parts.append(f"[bedp]{key}{duck_filter(bed)}[bedd]")
    return "[spmain]", "[bedd]"


def normaliser_gain(normaliser: str | None) -> float | None:
    """The one gain a normaliser applies, or ``None`` when it rides the level.

    Both forms `loudnorm_filter` builds apply one gain: the linear `loudnorm`
    from its measured input, the limited form as a plain `volume`. Its
    single-pass dynamic fallback has no single gain to name.
    """
    if not normaliser:
        return 0.0
    if found := re.match(r"volume=(-?\d+(?:\.\d+)?)dB", normaliser):
        return float(found.group(1))
    found = re.search(r"measured_I=(-?\d+(?:\.\d+)?)", normaliser)
    if "linear=true" in normaliser and found:
        return LOUDNORM_I - float(found.group(1))
    return None


def evidence(
    bed: AudioBed,
    levels: BedLevels | None,
    measured: dict[str, float | None],
) -> dict[str, object]:
    """What the render did with the bed, for the manifest and brand QA."""
    applied = levels or BedLevels(gain_db=bed.gain_db)
    record: dict[str, object] = {
        "path": bed.path,
        "gain_db": round(applied.gain_db, 2),
        "ducked": bed.duck,
        "looped": bed.loop,
        "license_confirmed": bed.license_confirmed,
        "voice_lufs": LOUDNORM_I,
    }
    if bed.duck:
        record["duck"] = {
            "threshold_db": bed.duck_threshold_db,
            "ratio": bed.duck_ratio,
            "attack_ms": bed.duck_attack_ms,
            "release_ms": bed.duck_release_ms,
            "key_gain_db": round(applied.key_gain_db, 2),
        }
    if bed.targets_loudness:
        record["under_speech_target_lufs"] = bed.under_speech_lufs
        if bed.under_endcard_lufs is not None:
            record["under_endcard_target_lufs"] = bed.under_endcard_lufs
        if applied.endcard_start is not None:
            record["endcard_gain_db"] = round(applied.endcard_gain_db, 2)
    for key in ("under_speech_lufs", "under_endcard_lufs"):
        value = measured.get(key)
        if value is not None:
            record[key] = round(value, 1)
    if applied.notes:
        record["notes"] = list(applied.notes)
    return record


def level_problems(applied: dict) -> list[str]:
    """What a render's bed evidence says is wrong with its level, if anything."""
    problems: list[str] = []
    voice = float(applied.get("voice_lufs", LOUDNORM_I))
    under = applied.get("under_speech_lufs")
    if under is not None and float(under) > voice - MIN_UNDER_VOICE_LU:
        problems.append(
            f"the music measures {under} LUFS under the voice, {voice - float(under):.1f} LU "
            f"below it; keep it at least {MIN_UNDER_VOICE_LU:g} LU below"
        )
    for key, name in (("under_speech", "under the voice"), ("under_endcard", "under the end card")):
        target, value = applied.get(f"{key}_target_lufs"), applied.get(f"{key}_lufs")
        if target is None:
            continue
        if value is None:
            problems.append(f"the music {name} could not be measured (target {target} LUFS)")
        elif abs(float(value) - float(target)) > TARGET_TOLERANCE_LU:
            problems.append(
                f"the music {name} measures {value} LUFS against a target of {target} LUFS"
            )
    return problems
