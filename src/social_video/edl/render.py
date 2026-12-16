"""Rendering an EDL to a finished video.

Architecture note. Upstream encodes every segment to its own file, concatenates
them with ``-c copy``, and then re-encodes the whole timeline again the moment
there are captions or overlays -- which is the normal case. So the stream-copy
optimisation it is built around is spent immediately, and the audio is encoded
twice (segment AAC, then loudnorm AAC) for no benefit.

Here each range is a separate *input* with its own fast seek, and one
``filter_complex`` trims, reframes, fades, concatenates, captions, and
normalises in a single pass. One decode, one encode, no intermediate files, and
because every range is scaled onto the same canvas before the concat filter,
mixing portrait and landscape sources works -- upstream's stream-copy concat
produces an undecodable file in that case.
"""

from __future__ import annotations

import logging
import tempfile
from dataclasses import dataclass, replace
from fractions import Fraction
from pathlib import Path
from uuid import uuid4

from social_video.edl.bed import (
    MAX_BED_GAIN_DB,
    MIN_WINDOW_S,
    BedLevels,
    add_bed_branch,
    normaliser_gain,
)
from social_video.edl.bed import evidence as bed_evidence
from social_video.edl.levels import (
    MAX_LEVEL_GAIN_DB,
    MIN_SPEECH_S,
    NO_LEVELS,
    SpeechLevels,
    plan_levels,
)
from social_video.edl.loudness import is_limited_gain, loudnorm_filter, measure_loudness
from social_video.edl.picture import (
    NO_CORRECTION,
    PictureCorrection,
    measure_sources,
    plan_correction,
    unavailable_filters,
)
from social_video.edl.timeline import Timeline
from social_video.edl.validate import validate_edl
from social_video.edl.voice import NO_CLEANUP, VoiceCleanup, measure_voice, plan_cleanup
from social_video.errors import CapabilityError, ValidationError
from social_video.ffmpeg.filters import (
    LOUDNORM_I,
    TONEMAP_CHAIN,
    audio_cut_fades,
    crop_position_expression,
    escape_filter_path,
)
from social_video.ffmpeg.probe import (
    MediaInfo,
    probe,
    resolve_output_fps,
)
from social_video.ffmpeg.run import has_libass, has_libzimg, run_ffmpeg
from social_video.fsutil import atomic_copy, atomic_target, utc_timestamp
from social_video.grades import grade_filter
from social_video.paths import app_home
from social_video.schemas.edl import (
    EDL,
    EDLRange,
    Pane,
    PaneFit,
    ReframeMode,
    VisualFillStrategy,
)
from social_video.schemas.qa import RenderManifest
from social_video.schemas.source import SourceManifest

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Quality:
    """An encode preset. Named so intent is visible at the call site."""

    name: str
    crf: int
    preset: str
    #: Longest edge of the output canvas, or None to use the EDL's canvas.
    max_edge: int | None = None
    #: Two-pass loudness is accurate but doubles the audio work.
    two_pass_loudness: bool = False


DRAFT = Quality("draft", crf=30, preset="ultrafast", max_edge=854)
PREVIEW = Quality("preview", crf=24, preset="veryfast", max_edge=1280)
FINAL = Quality("final", crf=19, preset="medium", two_pass_loudness=True)

QUALITIES = {q.name: q for q in (DRAFT, PREVIEW, FINAL)}


@dataclass(frozen=True)
class RenderRange:
    video_input: int
    audio_input: int | None
    video_info: MediaInfo
    audio_info: MediaInfo
    fill_input: int | None
    fill_info: MediaInfo | None
    target_frames: int
    target_duration: float


#: One cloned frame of headroom before a range is trimmed to its exact length.
#: Expressed in frames because tpad's duration form is rounded down by ffmpeg,
#: which turns "one frame" into "no frames" at some rates.
CLONE_HEADROOM_FRAMES = 1


def allocate_range_frames(edl: EDL, fps: str) -> list[int]:
    """Round cumulative boundaries, so per-cut rounding cannot accumulate."""
    rate = float(Fraction(fps))
    frames: list[int] = []
    cursor = 0.0
    previous = 0
    for rng in edl.ranges:
        cursor += rng.output_duration
        boundary = max(previous + 1, round(cursor * rate))
        frames.append(boundary - previous)
        previous = boundary
    return frames


def end_hold_frames(edl: EDL, fps: str) -> int:
    """Frames of held last picture after the last range, for a held end card."""
    if edl.end_hold <= 0:
        return 0
    rate = float(Fraction(fps))
    ranges = sum(allocate_range_frames(edl, fps))
    return max(0, round(edl.total_duration * rate) - ranges)


@dataclass(frozen=True)
class ShakeWindow:
    """A moment the whole picture shakes, on the output timeline."""

    start: float
    end: float
    amplitude_pct: float
    frequency_hz: float


def shake_graph(label: str, shakes: list[ShakeWindow], canvas: tuple[int, int]) -> tuple[str, str]:
    """Shake the picture inside each window and leave it untouched outside.

    The shaken copy is enlarged just enough that its moving edge never shows,
    and laid over the steady picture only while the window is open. The
    displacement rises and falls with the window, so it never jumps.
    """
    width, height = canvas
    parts: list[str] = []
    for number, shake in enumerate(shakes):
        amp = shake.amplitude_pct / 100 * width
        margin = shake.amplitude_pct / 100 + 0.005
        big_w = round(width * (1 + 2 * margin) / 2) * 2
        big_h = round(height * (1 + 2 * margin) / 2) * 2
        length = max(shake.end - shake.start, 1e-3)
        rise = f"sin(PI*(t-{shake.start:.4f})/{length:.4f})"
        wave = f"(t-{shake.start:.4f})*{shake.frequency_hz:.3f}*2*PI"
        x = f"(iw-ow)/2+{amp:.2f}*{rise}*sin({wave})"
        y = f"(ih-oh)/2+{amp * 0.6:.2f}*{rise}*cos({wave}*1.3)"
        steady, moving, shaken, out = (
            f"[shk{number}a]",
            f"[shk{number}b]",
            f"[shk{number}s]",
            f"[shk{number}]",
        )
        parts.append(f"{label}split{steady}{moving}")
        parts.append(
            f"{moving}scale={big_w}:{big_h}:flags=bicubic,"
            f"crop={width}:{height}:x='{x}':y='{y}',setsar=1{shaken}"
        )
        parts.append(
            f"{steady}{shaken}overlay=0:0:"
            f"enable='between(t,{shake.start:.4f},{shake.end:.4f})'{out}"
        )
        label = out
    return ";".join(parts), label


def _canvas_for(edl: EDL, quality: Quality) -> tuple[int, int]:
    """Output canvas, scaled down for the cheaper qualities.

    The aspect ratio never changes with quality: a preview that reframes
    differently from the final render is worse than useless.
    """
    width, height = edl.output_width, edl.output_height
    if quality.max_edge and max(width, height) > quality.max_edge:
        scale = quality.max_edge / max(width, height)
        width = max(2, round(width * scale / 2) * 2)
        height = max(2, round(height * scale / 2) * 2)
    return width, height


def _reframe_filter(
    rng: EDLRange,
    info: MediaInfo,
    canvas: tuple[int, int],
    default: ReframeMode,
    *,
    force_fit: bool = False,
    label: str = "r",
    post_scale: str = "",
) -> str:
    """Geometry for one range: crop if asked, then fit onto the canvas.

    ``label`` keeps a split layout's internal pad names unique in the graph.
    ``post_scale`` is a filter for the scaled picture alone (sharpening an
    enlarged recording): it runs before the padding, so bars stay clean.
    """
    out_w, out_h = canvas
    plan = None if force_fit else rng.reframe
    mode = ReframeMode.FIT if force_fit else (plan.mode if plan else default)

    src_w, src_h = info.video.display_size if info.video else (out_w, out_h)
    if mode is ReframeMode.SPLIT_STACK and plan and plan.panes:
        return _stack_filter(plan.panes, (src_w, src_h), canvas, label, post_scale)
    parts: list[str] = []

    if mode is not ReframeMode.FIT and plan and plan.crop_width and plan.crop_height:
        crop_w = min(plan.crop_width, src_w)
        crop_h = min(plan.crop_height, src_h)
        max_x, max_y = src_w - crop_w, src_h - crop_h
        if plan.keyframes:
            # Animate between keyframes. Clamping happens inside the expression
            # builder, on both edges: clipsai clamps only the low side, so its
            # crop can run past the right or bottom of the frame.
            x_expr = crop_position_expression([(k.t, k.x) for k in plan.keyframes], lo=0, hi=max_x)
            y_expr = crop_position_expression([(k.t, k.y) for k in plan.keyframes], lo=0, hi=max_y)
        else:
            x_expr, y_expr = str(max_x // 2), str(max_y // 2)
        parts.append(f"crop={crop_w}:{crop_h}:x='{x_expr}':y='{y_expr}'")
    elif mode is not ReframeMode.FIT:
        # Asked to crop but given no geometry: centre-crop to the output aspect.
        target = out_w / out_h
        if src_w / src_h > target:
            crop_w = max(2, round(src_h * target / 2) * 2)
            parts.append(f"crop={crop_w}:{src_h}:(iw-{crop_w})/2:0")
        else:
            crop_h = max(2, round(src_w / target / 2) * 2)
            parts.append(f"crop={src_w}:{crop_h}:0:(ih-{crop_h})/2")

    if rng.zoom > 1.0 and not force_fit:
        # A punch-in is a crop by 1/zoom, applied before the final scale so it
        # costs no resolution beyond the zoom itself. It pushes in on the
        # speaker's eyes where the reframe plan measured them -- that point
        # stays where it was on screen -- and on the centre otherwise.
        z = rng.zoom
        focus_x = plan.focus_x if plan and plan.focus_x is not None else 0.5
        focus_y = plan.focus_y if plan and plan.focus_y is not None else 0.5
        keep = 1.0 - 1.0 / z
        parts.append(f"crop=iw/{z:.4f}:ih/{z:.4f}:iw*{focus_x * keep:.5f}:ih*{focus_y * keep:.5f}")

    parts.append(f"scale={out_w}:{out_h}:force_original_aspect_ratio=decrease:flags=lanczos")
    if post_scale:
        parts.append(post_scale)
    parts.append(f"pad={out_w}:{out_h}:(ow-iw)/2:(oh-ih)/2:color=black")
    parts.append("setsar=1")
    return ",".join(parts)


def _stack_filter(
    panes: list[Pane],
    source: tuple[int, int],
    canvas: tuple[int, int],
    label: str,
    post_scale: str = "",
) -> str:
    """Split the picture, frame each region as one band, and stack the bands.

    Returned as a sub-graph that sits inside the range's chain: it starts from
    that chain's stream and ends with one stacked stream the chain continues
    from, so everything after it -- frame rate, padding, captions -- is shared
    with the single-crop route.
    """
    src_w, src_h = source
    out_w, out_h = canvas
    heights = [max(2, round(out_h * pane.share / 2) * 2) for pane in panes[:-1]]
    heights.append(out_h - sum(heights))
    names = [f"{label}p{index}" for index in range(len(panes))]
    graph = [f"split={len(panes)}" + "".join(f"[{name}]" for name in names)]
    stacked: list[str] = []
    for pane, name, band_h in zip(panes, names, heights, strict=True):
        width = max(2, min(pane.width, src_w) // 2 * 2)
        height = max(2, min(pane.height, src_h) // 2 * 2)
        x = min(pane.x, src_w - width)
        y = min(pane.y, src_h - height)
        chain = [f"crop={width}:{height}:{x}:{y}"]
        if pane.fit is PaneFit.COVER:
            chain += [
                f"scale={out_w}:{band_h}:force_original_aspect_ratio=increase:flags=lanczos",
                *([post_scale] if post_scale else []),
                f"crop={out_w}:{band_h}",
            ]
        else:
            chain += [
                f"scale={out_w}:{band_h}:force_original_aspect_ratio=decrease:flags=lanczos",
                *([post_scale] if post_scale else []),
                f"pad={out_w}:{band_h}:(ow-iw)/2:(oh-ih)/2:color=black",
            ]
        chain.append("setsar=1")
        graph.append(f"[{name}]{','.join(chain)}[{name}s]")
        stacked.append(f"[{name}s]")
    graph.append(f"{''.join(stacked)}vstack=inputs={len(panes)},setsar=1")
    return ";".join(graph)


@dataclass(frozen=True)
class AudioMix:
    """Where the music bed and sound effects landed in the input list."""

    bed_input: int | None = None
    sfx_inputs: tuple[int, ...] = ()

    @property
    def active(self) -> bool:
        return self.bed_input is not None or bool(self.sfx_inputs)


def build_speech_graph(
    edl: EDL, ranges: list[RenderRange], *, hold: float = 0.0
) -> tuple[str, str]:
    """The cut speech alone: no bed, no effects, no cleanup, no normalisation.

    This is what voice cleanup measures. Measuring the finished mix instead
    would describe the music as if it were room noise. ``hold`` pads the end
    with the silence of a held end card, for a measurement that must cover it.
    """
    parts: list[str] = []
    labels: list[str] = []
    for index, (rng, media) in enumerate(zip(edl.ranges, ranges, strict=True)):
        parts.append(_audio_chain(index, rng, media, runs_into_next=_runs_into_next(edl, index)))
        labels.append(f"[a{index}]")
    parts.append(f"{''.join(labels)}concat=n={len(edl.ranges)}:v=0:a=1[ca]")
    total = sum(media.target_duration for media in ranges) + hold
    parts.append(f"[ca]{_final_audio_chain(total)}[cam]")
    return ";".join(parts), "[cam]"


def build_audio_graph(
    edl: EDL,
    ranges: list[RenderRange],
    mix: AudioMix | None = None,
    *,
    cleanup: str | None = None,
    levels: BedLevels | None = None,
    hold: float = 0.0,
) -> tuple[str, str]:
    """Build only the audio half of the graph, for the measurement pass.

    Identical to what the render will do to the audio, so the measurement
    describes the audio that will actually be produced -- including the music
    bed, which changes the integrated loudness it is measuring, and the voice
    cleanup, which changes it too.
    """
    speech, label = build_speech_graph(edl, ranges, hold=hold)
    parts = [speech]
    total = sum(media.target_duration for media in ranges) + hold
    if cleanup:
        # Cleanup sits on the speech, before the bed: denoising a mix would
        # treat the music as noise, and compressing it would pump with it.
        parts.append(f"{label}{cleanup}[acleaned]")
        label = "[acleaned]"
    label = _mix_music_and_effects(parts, label, edl, mix, total, levels)
    return ";".join(parts), label


def _mix_music_and_effects(
    parts: list[str],
    label: str,
    edl: EDL,
    mix: AudioMix | None,
    duration: float,
    levels: BedLevels | None = None,
) -> str:
    """Mix the bed under the speech, duck it, and place explicit effects.

    The bed is ducked by sidechaining the speech into a compressor rather than
    by a static volume automation curve, so it gets out of the way of whatever
    the speaker actually does instead of of where we guessed they would pause.
    ``levels`` are the bed's gains for this render (`_plan_bed`); without them
    the bed gets its configured `gain_db` and the key is the voice as recorded.
    """
    if mix is None or not mix.active:
        return label
    bed = edl.audio_bed
    if bed is not None and mix.bed_input is not None:
        speech_label, bed_label = add_bed_branch(parts, label, bed, mix.bed_input, duration, levels)
        parts.append(
            f"{speech_label}{bed_label}"
            "amix=inputs=2:duration=first:dropout_transition=0:normalize=0[amixed]"
        )
        label = "[amixed]"
    if mix.sfx_inputs:
        effect_labels: list[str] = []
        for number, (effect, input_index) in enumerate(
            zip(edl.sound_effects, mix.sfx_inputs, strict=True)
        ):
            delay = max(0, round(effect.at * 1000))
            parts.append(
                f"[{input_index}:a:0]"
                "aresample=48000:async=1:first_pts=0,"
                "aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
                f"volume={effect.gain_db:.2f}dB,"
                f"adelay={delay}|{delay},"
                f"atrim=duration={duration:.9f},asetpts=N/SR/TB[sfx{number}]"
            )
            effect_labels.append(f"[sfx{number}]")
        parts.append(
            f"{label}{''.join(effect_labels)}"
            f"amix=inputs={len(effect_labels) + 1}:duration=first:"
            "dropout_transition=0:normalize=0[awithsfx]"
        )
        label = "[awithsfx]"
    if not edl.normalize_audio:
        # Without the loudnorm pass nothing else limits the summed peaks, and a
        # mix is exactly where clipping appears.
        parts.append(f"{label}alimiter=limit=0.891[alimited]")
        label = "[alimited]"
    parts.append(f"{label}{_final_audio_chain(duration)}[amixout]")
    return "[amixout]"


def _audio_chain(
    index: int, rng: EDLRange, media: RenderRange, *, runs_into_next: bool = False
) -> str:
    """The per-range audio chain, shared by the measurement and render passes.

    ``runs_into_next``: the next range carries on from this one with nothing
    removed, so this one's tail is not a splice and is not faded.
    """
    target = media.target_duration
    if rng.muted or media.audio_input is None or not media.audio_info.has_audio:
        # A silent range still needs an audio stream or concat refuses. The
        # explicit duration and aformat matter: without them the generated
        # stream can reach the encoder with an unexpected sample format.
        return (
            f"anullsrc=r=48000:cl=stereo:d={target:.9f},"
            f"aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
            f"asettb=1/48000,asetpts=N/SR/TB[a{index}]"
        )
    # Render the same track that was transcribed. Mapping 0:a:0 unconditionally
    # is what makes a multi-track recording come out silent: OBS puts desktop
    # audio on track 0 and the microphone on track 1.
    track = min(rng.audio_track, max(0, len(media.audio_info.audio) - 1))
    chain: list[str] = [
        f"atrim=duration={rng.audio_duration:.9f}",
        "aresample=48000:async=1:first_pts=0",
        "aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo",
        "asettb=1/48000",
        "asetpts=N/SR/TB",
    ]
    if rng.voice_speed != 1.0:
        chain.extend(_atempo_chain(rng.voice_speed))
    if rng.audio_gain_db:
        chain.append(f"volume={rng.audio_gain_db:.2f}dB")
    # Short fades at both edges prevent the click that a hard splice makes.
    chain.extend(
        [
            f"apad=whole_dur={target:.9f}",
            f"atrim=duration={target:.9f}",
            audio_cut_fades(target, at_start=not rng.runs_on, at_end=not runs_into_next),
            "aresample=48000:async=1:first_pts=0",
            "aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo",
            "asettb=1/48000",
            "asetpts=N/SR/TB",
        ]
    )
    return f"[{media.audio_input}:a:{track}]{','.join(chain)}[a{index}]"


def _runs_into_next(edl: EDL, index: int) -> bool:
    return index + 1 < len(edl.ranges) and edl.ranges[index + 1].runs_on


def align_running_seams(edl: EDL, fps: str) -> EDL:
    """Put every seam the recording runs on across exactly on the frame grid.

    Each range is rendered to a whole number of frames. A seam between two
    ranges that are one stretch of the recording would otherwise lose or
    repeat up to half a frame of sound there; moving the seam by that much --
    it sits in a pause -- makes the two halves meet exactly. The total length
    and every real cut stay where they were.
    """
    if not any(rng.runs_on for rng in edl.ranges[1:]):
        return edl
    rate = float(Fraction(fps))
    counts = allocate_range_frames(edl, fps)
    ranges = list(edl.ranges)
    for index in range(1, len(ranges)):
        before, after = ranges[index - 1], ranges[index]
        if not after.runs_on or before.speed != 1.0:
            continue
        seam = round(before.start + counts[index - 1] / rate, 6)
        if abs(seam - after.start) > 1.0 / rate or seam >= after.end - 0.04:
            continue  # not one stretch after all: leave it as written
        ranges[index - 1] = before.model_copy(update={"end": seam})
        ranges[index] = after.model_copy(update={"start": seam})
    return edl.model_copy(update={"ranges": ranges})


def _final_audio_chain(duration: float) -> str:
    return ",".join(
        [
            "aresample=48000:async=1:first_pts=0",
            "aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo",
            f"apad=whole_dur={duration:.9f}",
            f"atrim=duration={duration:.9f}",
            "asettb=1/48000",
            "asetpts=N/SR/TB",
        ]
    )


def _fill_source(rng: EDLRange) -> tuple[str, float, float] | None:
    if rng.visual_fill_strategy is VisualFillStrategy.SECONDARY_VIDEO:
        assert rng.secondary_video_source is not None
        assert rng.secondary_video_start is not None
        assert rng.secondary_video_end is not None
        return rng.secondary_video_source, rng.secondary_video_start, rng.secondary_video_end
    if rng.visual_fill_strategy is VisualFillStrategy.END_CARD:
        assert rng.end_card_source is not None
        assert rng.end_card_start is not None
        assert rng.end_card_end is not None
        return rng.end_card_source, rng.end_card_start, rng.end_card_end
    return None


def _fill_source_duration(rng: EDLRange) -> float:
    fill = _fill_source(rng)
    return 0.0 if fill is None else fill[2] - fill[1]


def build_filtergraph(
    edl: EDL,
    ranges: list[RenderRange],
    *,
    canvas: tuple[int, int],
    fps: str,
    caption_file: Path | None,
    loudnorm: str | None,
    mix: AudioMix | None = None,
    cleanup: str | None = None,
    caption_fonts_dir: Path | None = None,
    hold_frames: int = 0,
    shakes: list[ShakeWindow] | None = None,
    picture: PictureCorrection | None = None,
    levels: BedLevels | None = None,
) -> tuple[str, str, str]:
    """Build the whole filter graph. Returns (graph, video_label, audio_label).

    ``hold_frames`` holds the last picture after the last range, in silence,
    for an end card drawn over it. ``picture`` is each recording's measured
    correction: applied to its own pixels before the reframe, and its
    sharpening after the scale, both before any creative grade.
    """
    video_labels: list[str] = []
    audio_labels: list[str] = []
    parts: list[str] = []

    for index, (rng, media) in enumerate(zip(edl.ranges, ranges, strict=True)):
        vin = f"{media.video_input}:v:0"

        vchain: list[str] = []
        if media.video_info.video and media.video_info.video.is_hdr and has_libzimg():
            vchain.append(TONEMAP_CHAIN)
        visual_duration = rng.visual_content_end - rng.effective_video_start
        vchain.append(f"trim=duration={visual_duration:.9f}")
        vchain.append("setpts=PTS-STARTPTS")
        fix = (picture or NO_CORRECTION).of(rng.effective_video_source)
        if fix.pre:
            vchain.append(fix.pre)
        vchain.append(
            _reframe_filter(
                rng,
                media.video_info,
                canvas,
                edl.default_reframe,
                label=f"r{index}",
                post_scale=fix.post_scale,
            )
        )
        look = "+".join(g for g in (edl.grade, rng.grade) if g)
        if graded := grade_filter(look, canvas):
            vchain.append(graded)
        if rng.speed != 1.0:
            vchain.append(f"setpts=PTS/{rng.speed:.6f}")
        vchain.append(f"fps={fps}")
        rate = float(Fraction(fps))
        primary_frames = min(
            media.target_frames,
            max(1, round(rng.primary_visual_output_duration * rate)),
        )
        vchain.append(f"tpad=stop_mode=clone:stop={CLONE_HEADROOM_FRAMES}")
        vchain.append(f"trim=end_frame={primary_frames}")
        vchain.append(f"setpts=N/({fps}*TB)")
        primary_label = f"[vp{index}]"
        parts.append(f"[{vin}]{','.join(vchain)}{primary_label}")

        fill_frames = media.target_frames - primary_frames
        if media.fill_input is not None and media.fill_info is not None and fill_frames > 0:
            fill_duration = _fill_source_duration(rng)
            fill_chain = [
                f"trim=duration={fill_duration:.9f}",
                "setpts=PTS-STARTPTS",
                _reframe_filter(
                    rng,
                    media.fill_info,
                    canvas,
                    ReframeMode.FIT,
                    force_fit=True,
                ),
            ]
            if rng.speed != 1.0:
                fill_chain.append(f"setpts=PTS/{rng.speed:.6f}")
            fill_chain.extend(
                [
                    f"fps={fps}",
                    f"tpad=stop_mode=clone:stop={CLONE_HEADROOM_FRAMES}",
                    f"trim=end_frame={fill_frames}",
                    f"setpts=N/({fps}*TB)",
                ]
            )
            fill_label = f"[vf{index}]"
            parts.append(f"[{media.fill_input}:v:0]{','.join(fill_chain)}{fill_label}")
            parts.append(f"{primary_label}{fill_label}concat=n=2:v=1:a=0[v{index}]")
        else:
            # Pad in whole frames, never in seconds. A duration of "0.033333333"
            # is a hair under 1/30, and ffmpeg 7 derives the pad length with a
            # floor, so a range needing exactly one cloned frame silently got
            # none and the output came out short. Frames are exact.
            remaining_frames = max(0, media.target_frames - primary_frames)
            parts.append(
                f"{primary_label}tpad=stop_mode=clone:stop={remaining_frames},"
                f"trim=end_frame={media.target_frames},setpts=N/({fps}*TB)[v{index}]"
            )
        video_labels.append(f"[v{index}]")

        parts.append(_audio_chain(index, rng, media, runs_into_next=_runs_into_next(edl, index)))
        audio_labels.append(f"[a{index}]")

    pairs = "".join(v + a for v, a in zip(video_labels, audio_labels, strict=True))
    parts.append(f"{pairs}concat=n={len(edl.ranges)}:v=1:a=1[cv][ca]")
    total_frames = sum(media.target_frames for media in ranges) + hold_frames
    total_duration = sum(media.target_duration for media in ranges) + hold_frames / float(
        Fraction(fps)
    )
    hold = f"tpad=stop_mode=clone:stop={hold_frames}," if hold_frames else ""
    parts.append(f"[cv]{hold}trim=end_frame={total_frames},setpts=N/({fps}*TB)[cvm]")
    parts.append(f"[ca]{_final_audio_chain(total_duration)}[cam]")

    vlabel = "[cvm]"
    if shakes:
        graph, vlabel = shake_graph(vlabel, shakes, canvas)
        parts.append(graph)
    speech_label = "[cam]"
    if cleanup:
        parts.append(f"{speech_label}{cleanup}[acleaned]")
        speech_label = "[acleaned]"
    alabel = _mix_music_and_effects(parts, speech_label, edl, mix, total_duration, levels)

    for number, overlay in enumerate(edl.overlays):
        last_input = max(max(r.video_input, r.audio_input or 0, r.fill_input or 0) for r in ranges)
        src = f"{last_input + 1 + number}:v:0"
        prepared = f"[ov{number}]"
        chain = []
        if overlay.scale_width:
            chain.append(f"scale={overlay.scale_width}:-2")
        if overlay.opacity < 1.0:
            chain.append(f"format=yuva420p,colorchannelmixer=aa={overlay.opacity:.3f}")
        chain.append(f"setpts=PTS-STARTPTS+{overlay.start_in_output:.4f}/TB")
        parts.append(f"[{src}]{','.join(chain)}{prepared}")
        out = f"[vo{number}]"
        parts.append(
            f"{vlabel}{prepared}overlay={overlay.x}:{overlay.y}:"
            f"enable='between(t,{overlay.start_in_output:.4f},{overlay.end_in_output:.4f})'"
            f":eof_action=pass:repeatlast=0{out}"
        )
        vlabel = out

    # Captions are burned last, so nothing can be composited over them.
    if caption_file is not None:
        fonts = f":fontsdir={escape_filter_path(caption_fonts_dir)}" if caption_fonts_dir else ""
        parts.append(f"{vlabel}subtitles={escape_filter_path(caption_file)}{fonts}[vs]")
        vlabel = "[vs]"

    if loudnorm:
        parts.append(f"{alabel}{loudnorm},{_final_audio_chain(total_duration)}[an]")
        alabel = "[an]"

    return ";".join(parts), vlabel, alabel


def _music_inputs(edl: EDL, next_input: int, duration: float) -> tuple[AudioMix, list[str]]:
    """Add the bed and effect inputs, refusing a bed that cannot cover the edit."""
    if edl.audio_bed is None and not edl.sound_effects:
        return AudioMix(), []
    inputs: list[str] = []
    bed_input: int | None = None
    if edl.audio_bed is not None:
        bed = edl.audio_bed
        path = Path(bed.path).expanduser()
        if not path.is_file():
            raise ValueError(f"audio_bed file does not exist: {path}")
        available = max(0.0, probe(path).duration - bed.start_at)
        if not bed.loop and available + 0.05 < duration:
            raise ValueError(
                f"audio_bed covers {available:.2f}s from {bed.start_at:.2f}s but the edit is "
                f"{duration:.2f}s. Use a longer track, or set loop: true and accept the seam."
            )
        bed_input = next_input
        next_input += 1
        if bed.loop:
            inputs += ["-stream_loop", "-1"]
        inputs += ["-ss", f"{bed.start_at:.9f}", "-t", f"{duration:.9f}", "-i", str(path)]
    sfx_inputs: list[int] = []
    for effect in edl.sound_effects:
        path = Path(effect.path).expanduser()
        if not path.is_file():
            raise ValueError(f"sound effect file does not exist: {path}")
        sfx_inputs.append(next_input)
        next_input += 1
        inputs += ["-i", str(path)]
    return AudioMix(bed_input=bed_input, sfx_inputs=tuple(sfx_inputs)), inputs


def _atempo_chain(speed: float) -> list[str]:
    """``atempo`` only accepts 0.5-2.0, so larger changes are chained."""
    chain: list[str] = []
    remaining = speed
    while remaining > 2.0:
        chain.append("atempo=2.0")
        remaining /= 2.0
    while remaining < 0.5:
        chain.append("atempo=0.5")
        remaining /= 0.5
    if abs(remaining - 1.0) > 1e-6:
        chain.append(f"atempo={remaining:.6f}")
    return chain


def render_edl(
    edl: EDL,
    manifest: SourceManifest,
    output: Path,
    *,
    quality: Quality = FINAL,
    caption_file: Path | None = None,
    audio_cleanup_policy: str = "none",
    level_max_gain_db: float = MAX_LEVEL_GAIN_DB,
    caption_fonts_dir: Path | None = None,
    shakes: list[ShakeWindow] | None = None,
    voice_reference: EDL | None = None,
    picture_policy: str = "none",
    quiet_audio: Path | None = None,
) -> RenderManifest:
    """Render an EDL to a file. Returns a manifest describing what was made.

    ``caption_fonts_dir`` lets libass load the brand's own font file, so the
    captions it draws are the ones that were measured. ``voice_reference`` is
    the whole edit an excerpt comes from: the voice is measured on it, so a
    6 s preview gets the repair the full render gets, not one decided from
    6 s of noise floor. ``quiet_audio``: with a music bed, also write the
    audio without it there (AAC in M4A, normalised on its own), for a copy of
    the video with no music (`mux_audio`).
    """
    warnings = validate_edl(edl, manifest)
    for warning in warnings:
        log.warning("edl: %s", warning)

    video_infos = [
        probe(manifest.by_id(r.effective_video_source).resolved_path()) for r in edl.ranges
    ]
    canvas = _canvas_for(edl, quality)
    fps = resolve_output_fps(video_infos, edl.output_fps)
    source_fps = resolve_output_fps(video_infos, None)
    edl = align_running_seams(edl, fps)
    frame_counts = allocate_range_frames(edl, fps)
    hold_frames = end_hold_frames(edl, fps)
    rate = float(Fraction(fps))

    if caption_file is not None and not has_libass():
        # Rendering on without them would publish a video the manifest and
        # brand QA both describe as captioned.
        raise CapabilityError(
            "this ffmpeg has no libass, so it cannot burn in the captions this render asks "
            "for. Run `social-video-agent doctor --install-ffmpeg` (or install an ffmpeg "
            "built with libass), or render without captions on purpose."
        )

    inputs, render_ranges, next_input = _collect_inputs(
        edl, manifest, video_infos, frame_counts, rate
    )
    total_output_duration = sum(frames / rate for frames in frame_counts) + hold_frames / rate
    mix, mix_inputs = _music_inputs(edl, next_input, total_output_duration)
    inputs += mix_inputs

    if voice_reference is not None and audio_cleanup_policy != "none":
        reference_infos = [
            probe(manifest.by_id(r.effective_video_source).resolved_path())
            for r in voice_reference.ranges
        ]
        reference_inputs, reference_ranges, _ = _collect_inputs(
            voice_reference, manifest, reference_infos,
            allocate_range_frames(voice_reference, fps), rate,
        )  # fmt: skip
        cleanup = _plan_voice_cleanup(
            voice_reference, reference_ranges, reference_inputs,
            policy=audio_cleanup_policy, quality=quality,
        )  # fmt: skip
    else:
        cleanup = _plan_voice_cleanup(
            edl, render_ranges, inputs, policy=audio_cleanup_policy, quality=quality
        )
    # Each recording's speech at one level, before the mix is normalised as a
    # whole. Applied to this render's copy of the edit; the EDL stays as written.
    levels = _plan_levels(
        edl, render_ranges, inputs, policy=audio_cleanup_policy, max_gain_db=level_max_gain_db
    )
    edl = levels.applied_to(edl)
    hold = hold_frames / rate
    bed_levels = _plan_bed(edl, render_ranges, inputs, mix, cleanup, hold)
    loudnorm = _plan_loudness(edl, render_ranges, inputs, mix, cleanup, quality, bed_levels, hold)
    bed_measured = _measure_bed(
        edl, render_ranges, inputs, mix, cleanup, bed_levels, hold, loudnorm
    )
    # Measured on the whole edit an excerpt comes from, like the voice: a 6 s
    # preview must look like the render it previews.
    picture = _plan_picture(voice_reference or edl, manifest, policy=picture_policy)

    graph, vlabel, alabel = build_filtergraph(
        edl,
        render_ranges,
        canvas=canvas,
        fps=fps,
        caption_file=caption_file,
        loudnorm=loudnorm,
        mix=mix,
        cleanup=cleanup.chain,
        caption_fonts_dir=caption_fonts_dir,
        hold_frames=hold_frames,
        shakes=shakes,
        picture=picture,
        levels=bed_levels,
    )

    output = output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    staged = _render_staging_dir() / f"{output.stem}-{uuid4().hex}.mp4"
    args = _encode_args(
        inputs,
        graph,
        (vlabel, alabel),
        quality=quality,
        fps=fps,
        total_frames=sum(frame_counts) + hold_frames,
        staged=staged,
    )
    log.info(
        "rendering %s: %d range(s), %dx%d @ %s, quality=%s",
        output.name,
        len(edl.ranges),
        canvas[0],
        canvas[1],
        fps,
        quality.name,
    )
    try:
        run_ffmpeg(args, desc=f"render {output.name}", timeout=14400)
        run_ffmpeg(
            ["-v", "error", "-i", str(staged), "-map", "0:v:0", "-map", "0:a:0", "-f", "null", "-"],
            desc=f"decode validation for {output.name}",
            timeout=14400,
        )
        _publish_atomic(staged, output)
        rendered = probe(output)
    finally:
        staged.unlink(missing_ok=True)
    if quiet_audio is not None and mix.bed_input is not None:
        _render_quiet_audio(edl, render_ranges, inputs, mix, cleanup, quality, hold, quiet_audio)
    return RenderManifest(
        output=str(output),
        edl=edl.name,
        rendered_at=utc_timestamp(),
        duration=rendered.duration,
        width=canvas[0],
        height=canvas[1],
        frame_rate=fps,
        frame_rate_converted_from=None if fps == source_fps else source_fps,
        crf=quality.crf,
        preset=quality.preset,
        loudness_target_lufs=LOUDNORM_I if loudnorm else None,
        sources_used=edl.source_ids(),
        audio_bed_applied=_audio_bed_evidence(edl, mix, bed_levels, bed_measured),
        sound_effects_applied=len(mix.sfx_inputs),
        audio_cleanup_policy=audio_cleanup_policy,
        audio_cleanup_applied=_audio_evidence(cleanup, levels),
        picture_policy=picture_policy,
        picture_applied=picture.evidence(),
    )


def _collect_inputs(
    edl: EDL,
    manifest: SourceManifest,
    video_infos: list[MediaInfo],
    frame_counts: list[int],
    rate: float,
) -> tuple[list[str], list[RenderRange], int]:
    """One trimmed ffmpeg input per video, audio and fill use, then the overlays.

    Returns the input arguments, the per-range input map the filtergraph is
    built from, and the index the next input will get.
    """
    inputs: list[str] = []
    render_ranges: list[RenderRange] = []
    next_input = 0
    for rng, video_info, frames in zip(edl.ranges, video_infos, frame_counts, strict=True):
        if video_info.video is None:
            raise ValueError(f"source {rng.effective_video_source!r} has no video stream")
        video_input = next_input
        next_input += 1
        visual_duration = rng.visual_content_end - rng.effective_video_start
        inputs += [
            "-ss",
            f"{rng.effective_video_start:.9f}",
            "-t",
            f"{visual_duration:.9f}",
            "-i",
            str(video_info.path),
        ]
        audio_info = probe(manifest.by_id(rng.effective_audio_source).resolved_path())
        audio_input: int | None = None
        if audio_info.has_audio:
            audio_input = next_input
            next_input += 1
            inputs += [
                "-ss",
                f"{rng.effective_audio_start:.9f}",
                "-t",
                f"{rng.audio_duration:.9f}",
                "-i",
                str(audio_info.path),
            ]
        fill_input: int | None = None
        fill_info: MediaInfo | None = None
        if fill := _fill_source(rng):
            fill_source, fill_start, fill_end = fill
            fill_info = probe(manifest.by_id(fill_source).resolved_path())
            if fill_info.video is None:
                raise ValueError(f"visual fill source {fill_source!r} has no video stream")
            fill_input = next_input
            next_input += 1
            inputs += [
                "-ss",
                f"{fill_start:.9f}",
                "-t",
                f"{fill_end - fill_start:.9f}",
                "-i",
                str(fill_info.path),
            ]
        render_ranges.append(
            RenderRange(
                video_input=video_input,
                audio_input=audio_input,
                video_info=video_info,
                audio_info=audio_info,
                fill_input=fill_input,
                fill_info=fill_info,
                target_frames=frames,
                target_duration=frames / rate,
            )
        )
    for overlay in edl.overlays:
        inputs += ["-i", str(overlay.file)]
    next_input += len(edl.overlays)
    return inputs, render_ranges, next_input


def _plan_loudness(
    edl: EDL,
    render_ranges: list[RenderRange],
    inputs: list[str],
    mix: AudioMix,
    cleanup: VoiceCleanup,
    quality: Quality,
    bed_levels: BedLevels | None = None,
    hold: float = 0.0,
) -> str | None:
    """The loudnorm filter for this cut, or ``None`` when it must not run.

    Measure before normalising. loudnorm emits NaN on digitally silent input
    and the encoder then fails, which would kill any edit whose selected
    material happens to be quiet. The measurement decodes audio only, so it
    costs a fraction of the render it informs -- and it lets loudnorm run in
    its accurate linear mode rather than guessing.
    """
    if not edl.normalize_audio:
        return None
    audio_graph, audio_label = build_audio_graph(
        edl, render_ranges, mix, cleanup=cleanup.chain, levels=bed_levels, hold=hold
    )
    if quality.two_pass_loudness:
        measured = measure_loudness(inputs, audio_graph, audio_label)
    else:
        measured = _quick_silence_check(inputs, audio_graph, audio_label)
    loudnorm = loudnorm_filter(measured)
    if loudnorm is None:
        log.info("selected audio is silent; skipping loudness normalisation")
    elif is_limited_gain(loudnorm) and measured is not None:
        # The limiter takes some loudness off with the peaks. Measure what is
        # left and raise the gain by the shortfall, so the target is still met.
        heard = measure_loudness(inputs, f"{audio_graph};{audio_label}{loudnorm}[heard]", "[heard]")
        if heard is not None and not heard.is_silent:
            loudnorm = loudnorm_filter(measured, makeup_db=LOUDNORM_I - heard.input_i)
    return loudnorm


def _encode_args(
    inputs: list[str],
    graph: str,
    labels: tuple[str, str],
    *,
    quality: Quality,
    fps: str,
    total_frames: int,
    staged: Path,
) -> list[str]:
    """The delivery encode: H.264 in BT.709, AAC stereo 48 kHz, exact frame count."""
    vlabel, alabel = labels
    return [
        "-y",
        *inputs,
        "-filter_complex",
        graph,
        "-map",
        vlabel,
        "-map",
        alabel,
        "-c:v",
        "libx264",
        "-preset",
        quality.preset,
        "-crf",
        str(quality.crf),
        "-pix_fmt",
        "yuv420p",
        "-tag:v",
        "avc1",
        "-colorspace",
        "bt709",
        "-color_primaries",
        "bt709",
        "-color_trc",
        "bt709",
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        "-ar",
        "48000",
        "-ac",
        "2",
        "-vsync",
        "cfr",
        "-r",
        fps,
        "-frames:v",
        str(total_frames),
        "-movflags",
        "+faststart",
        str(staged),
    ]


def _audio_bed_evidence(
    edl: EDL,
    mix: AudioMix,
    levels: BedLevels | None = None,
    measured: dict[str, float | None] | None = None,
) -> dict:
    if edl.audio_bed is None or mix.bed_input is None:
        return {}
    return bed_evidence(edl.audio_bed, levels, measured or {})


def _render_quiet_audio(
    edl: EDL,
    render_ranges: list[RenderRange],
    inputs: list[str],
    mix: AudioMix,
    cleanup: VoiceCleanup,
    quality: Quality,
    hold: float,
    target: Path,
) -> Path:
    """The render's audio without its bed: the same speech, cleanup and effects.

    Normalised on its own, so the voice lands at the same level as in the
    version with music rather than where the bed's share of the mix left it.
    """
    quiet = edl.model_copy(update={"audio_bed": None})
    quiet_mix = AudioMix(sfx_inputs=mix.sfx_inputs)
    normaliser = _plan_loudness(
        quiet, render_ranges, inputs, quiet_mix, cleanup, quality, None, hold
    )
    graph, label = build_audio_graph(
        quiet, render_ranges, quiet_mix, cleanup=cleanup.chain, hold=hold
    )
    total = sum(media.target_duration for media in render_ranges) + hold
    if normaliser:
        graph += f";{label}{normaliser},{_final_audio_chain(total)}[aquiet]"
        label = "[aquiet]"
    target.parent.mkdir(parents=True, exist_ok=True)
    with atomic_target(target) as partial:
        run_ffmpeg(
            ["-y", *inputs, "-filter_complex", graph, "-map", label, "-c:a", "aac",
             "-b:a", "192k", "-ar", "48000", "-ac", "2", "-f", "mp4", str(partial)],
            desc=f"audio without the music bed for {target.name}",
            timeout=14400,
        )  # fmt: skip
    return target


def mux_audio(video: Path, audio: Path, output: Path) -> Path:
    """``video``'s picture, untouched, with ``audio`` as its sound."""
    with atomic_target(output) as partial:
        run_ffmpeg(
            ["-y", "-v", "error", "-i", str(video), "-i", str(audio), "-map", "0:v:0",
             "-map", "1:a:0", "-c", "copy", "-movflags", "+faststart", "-f", "mp4",
             str(partial)],
            desc=f"copy without music: {output.name}",
            timeout=3600,
        )  # fmt: skip
    return output


def _speech_and_key(
    edl: EDL,
    render_ranges: list[RenderRange],
    cleanup: VoiceCleanup,
    hold: float,
) -> tuple[list[str], str]:
    """The cut, cleaned speech over the whole output, as graph parts and a label."""
    graph, label = build_speech_graph(edl, render_ranges, hold=hold)
    parts = [graph]
    if cleanup.chain:
        parts.append(f"{label}{cleanup.chain}[acleaned]")
        label = "[acleaned]"
    return parts, label


def _bed_stem_level(
    edl: EDL,
    render_ranges: list[RenderRange],
    inputs: list[str],
    mix: AudioMix,
    cleanup: VoiceCleanup,
    levels: BedLevels,
    hold: float,
    window: tuple[float, float],
    final_gain_db: float = 0.0,
) -> float | None:
    """The bed's own loudness over one window of the output, ducked as rendered."""
    assert edl.audio_bed is not None and mix.bed_input is not None
    start, end = window
    if end - start < MIN_WINDOW_S:
        return None
    total = sum(media.target_duration for media in render_ranges) + hold
    parts, speech = _speech_and_key(edl, render_ranges, cleanup, hold)
    speech, bed = add_bed_branch(parts, speech, edl.audio_bed, mix.bed_input, total, levels)
    # The speech is mixed in silenced, not dropped into anullsink: ffmpeg 8
    # ends the whole split there once the sink stops, and the bed with it,
    # so a window after the last word (the end card) measured nothing.
    parts.append(f"{speech}volume=0[spsilent]")
    parts.append(
        f"{bed}[spsilent]amix=inputs=2:duration=first:dropout_transition=0:normalize=0,"
        f"volume={final_gain_db:.2f}dB,"
        f"atrim=start={start:.6f}:end={end:.6f},asetpts=PTS-STARTPTS[bedwin]"
    )
    measured = measure_loudness(inputs, ";".join(parts), "[bedwin]")
    if measured is None or measured.is_silent:
        return None
    return measured.input_i


def _plan_bed(
    edl: EDL,
    render_ranges: list[RenderRange],
    inputs: list[str],
    mix: AudioMix,
    cleanup: VoiceCleanup,
    hold: float,
) -> BedLevels | None:
    """Decide the bed's gains for this render from measurements.

    The speech is measured first: the gain the normaliser will give the mix
    is about the gain it gives the voice, and the ducking key is raised by
    it, so the threshold compares the finished voice rather than the
    recording. A bed with a target level is then measured on its own at a
    known gain and set to land on the target, under the voice and, apart
    from it, under a held end card.
    """
    bed = edl.audio_bed
    if bed is None or mix.bed_input is None:
        return None
    parts, label = _speech_and_key(edl, render_ranges, cleanup, hold)
    speech = measure_loudness(inputs, ";".join(parts), label)
    heard = speech is not None and not speech.is_silent
    speech_lufs = speech.input_i if heard and speech is not None else None
    expected = LOUDNORM_I - speech_lufs if speech_lufs is not None and edl.normalize_audio else 0.0
    total = sum(media.target_duration for media in render_ranges) + hold
    speech_end = total - hold
    levels = BedLevels(
        gain_db=bed.gain_db,
        key_gain_db=expected if bed.duck else 0.0,
        speech_lufs=speech_lufs,
        expected_gain_db=expected,
        speech_end=speech_end,
    )
    if not bed.targets_loudness:
        return levels
    assert bed.under_speech_lufs is not None
    notes: list[str] = []
    if speech_lufs is None:
        notes.append("the speech could not be measured; the bed got its gain_db instead")
        return replace(levels, notes=tuple(notes))
    probe_levels = replace(levels, gain_db=0.0)
    under = _bed_stem_level(
        edl, render_ranges, inputs, mix, cleanup, probe_levels, hold, (0.0, speech_end)
    )
    if under is None:
        notes.append("the bed could not be measured under the voice; it got its gain_db instead")
        return replace(levels, notes=tuple(notes))
    gain = _clamp_bed_gain(bed.under_speech_lufs - expected - under)
    levels = replace(levels, gain_db=gain)
    if bed.under_endcard_lufs is not None:
        if hold < MIN_WINDOW_S:
            notes.append(
                "under_endcard_lufs is not applied: the edit holds no end card of at least "
                f"{MIN_WINDOW_S:g}s"
            )
        else:
            end = _bed_stem_level(
                edl, render_ranges, inputs, mix, cleanup, levels, hold, (speech_end, total)
            )
            if end is None:
                notes.append("the bed could not be measured under the end card")
            else:
                levels = replace(
                    levels,
                    endcard_start=speech_end,
                    endcard_gain_db=bed.under_endcard_lufs - expected - end,
                )
    if edl.normalize_audio:
        # The bed adds a little to the mix, so the normaliser will lift it a
        # little less than the voice alone needs: give the bed that back.
        graph, mixed_label = build_audio_graph(
            edl, render_ranges, mix, cleanup=cleanup.chain, levels=levels, hold=hold
        )
        mixed = measure_loudness(inputs, graph, mixed_label)
        if mixed is not None and not mixed.is_silent:
            levels = replace(levels, gain_db=_clamp_bed_gain(gain + mixed.input_i - speech_lufs))
    log.info(
        "music bed at %+.1f dB to sit at %.1f LUFS under the voice", levels.gain_db,
        bed.under_speech_lufs,
    )  # fmt: skip
    return replace(levels, notes=tuple(notes))


def _clamp_bed_gain(gain: float) -> float:
    return round(max(-MAX_BED_GAIN_DB * 2, min(MAX_BED_GAIN_DB, gain)), 2)


def _measure_bed(
    edl: EDL,
    render_ranges: list[RenderRange],
    inputs: list[str],
    mix: AudioMix,
    cleanup: VoiceCleanup,
    levels: BedLevels | None,
    hold: float,
    normaliser: str | None,
) -> dict[str, float | None]:
    """The bed's level in the finished file, under the voice and under the end card.

    Measured on the bed alone, through the ducking and the gain the
    normaliser gives the mix, so QA can report the level a viewer hears
    rather than the number someone typed.
    """
    if edl.audio_bed is None or mix.bed_input is None or levels is None:
        return {}
    final_gain = normaliser_gain(normaliser) if edl.normalize_audio else 0.0
    if final_gain is None:
        return {}
    speech_end = levels.speech_end if levels.speech_end is not None else 0.0
    total = speech_end + hold
    return {
        "under_speech_lufs": _bed_stem_level(
            edl, render_ranges, inputs, mix, cleanup, levels, hold, (0.0, speech_end), final_gain
        ),
        "under_endcard_lufs": _bed_stem_level(
            edl, render_ranges, inputs, mix, cleanup, levels, hold, (speech_end, total), final_gain
        )
        if hold >= MIN_WINDOW_S
        else None,
    }


def _plan_voice_cleanup(
    edl: EDL,
    render_ranges: list[RenderRange],
    inputs: list[str],
    *,
    policy: str,
    quality: Quality,
) -> VoiceCleanup:
    """Measure the cut speech and decide the chain, or leave the audio alone.

    A failed measurement never silently becomes "no cleanup" under a
    `required` policy: the point of that policy is that the project expects the
    repair to have happened.
    """
    if policy == "none":
        return NO_CLEANUP
    speech_graph, speech_label = build_speech_graph(edl, render_ranges)
    lra = None
    if quality.two_pass_loudness and edl.normalize_audio:
        measured = measure_loudness(inputs, speech_graph, speech_label)
        lra = measured.input_lra if measured and not measured.is_silent else None
    measurement = measure_voice(inputs, speech_graph, speech_label, loudness_range_lu=lra)
    if measurement is None:
        if policy == "required":
            raise ValidationError(
                "audio_cleanup_policy is 'required', but this edit's speech could not be "
                "measured, so no repair can be justified. Set audio_cleanup_policy to "
                "'measured' to continue without the guarantee, or 'none' to render the "
                "audio exactly as recorded."
            )
        log.info("voice could not be measured; leaving the audio as recorded")
        return NO_CLEANUP
    plan = plan_cleanup(measurement)
    log.info("%s", plan.summary())
    return plan


def _plan_levels(
    edl: EDL,
    render_ranges: list[RenderRange],
    inputs: list[str],
    *,
    policy: str,
    max_gain_db: float = MAX_LEVEL_GAIN_DB,
) -> SpeechLevels:
    """Measure each recording's speech on its own and decide its gain.

    Part of the voice cleanup policy: `none` leaves every level as recorded.
    A recording that cannot be measured is left out, never guessed.

    Each recording is measured as the viewer will hear it: through the gain
    and the limiter the whole mix is about to get (`loudnorm_filter`). A
    recording with hot peaks loses level to that limiter and a soft one does
    not, so levels matched before it would come out apart again.
    """
    if policy == "none":
        return NO_LEVELS
    by_source: dict[str, list[int]] = {}
    for index, (rng, media) in enumerate(zip(edl.ranges, render_ranges, strict=True)):
        if rng.muted or media.audio_input is None or not media.audio_info.has_audio:
            continue
        by_source.setdefault(rng.effective_audio_source, []).append(index)
    if len(by_source) < 2:
        return NO_LEVELS
    finish = ""
    if edl.normalize_audio:
        whole_graph, whole_label = build_speech_graph(edl, render_ranges)
        whole = measure_loudness(inputs, whole_graph, whole_label)
        normaliser = loudnorm_filter(whole) if whole is not None else None
        if normaliser and is_limited_gain(normaliser):
            finish = normaliser  # one gain and a limiter: measure through it
    measured: dict[str, float] = {}
    seconds: dict[str, float] = {}
    for name, indices in by_source.items():
        length = sum(render_ranges[i].target_duration for i in indices)
        if length < MIN_SPEECH_S:
            continue
        part = edl.model_copy(update={"ranges": [edl.ranges[i] for i in indices]})
        graph, label = build_speech_graph(part, [render_ranges[i] for i in indices])
        if finish:
            graph, label = f"{graph};{label}{finish}[heard]", "[heard]"
        loudness = measure_loudness(inputs, graph, label)
        if loudness is None or loudness.is_silent:
            continue
        measured[name], seconds[name] = loudness.input_i, length
    plan = plan_levels(measured, seconds, max_gain_db=max_gain_db)
    if plan.changed:
        log.info("%s", plan.reason())
    return plan


def _audio_evidence(cleanup: VoiceCleanup, levels: SpeechLevels) -> dict[str, object]:
    """The voice cleanup's record, with the levelling between recordings in it."""
    evidence = cleanup.evidence()
    if not levels.measured:
        return evidence
    evidence["levels"] = levels.evidence()
    if levels.changed:
        evidence["changed"] = True
        applied = list(evidence.get("applied") or [])  # type: ignore[call-overload]
        applied.append({"name": "speech level", "reason": levels.reason(), "filter": "volume"})
        evidence["applied"] = applied
    return evidence


def _plan_picture(edl: EDL, manifest: SourceManifest, *, policy: str) -> PictureCorrection:
    """Measure each recording the edit shows and decide its correction.

    Under `required` a recording that cannot be measured, or a correction this
    ffmpeg cannot draw, stops the render: the project expects it to have
    happened. Under `measured` both are recorded and the picture is left.
    """
    if policy == "none":
        return NO_CORRECTION
    infos = [probe(manifest.by_id(r.effective_video_source).resolved_path()) for r in edl.ranges]
    measurements = measure_sources(edl, infos)
    missing = sorted({r.effective_video_source for r in edl.ranges} - set(measurements))
    lacking = unavailable_filters()
    if policy == "required" and (missing or lacking):
        what = (
            f"the picture of {', '.join(missing)} could not be measured"
            if missing
            else f"this ffmpeg has no {', '.join(sorted(lacking))} filter"
        )
        raise (CapabilityError if lacking and not missing else ValidationError)(
            f"picture_policy is 'required', but {what}, so no correction can be justified. "
            "Set picture_policy to 'measured' to continue without the guarantee, or 'none' "
            "to render the picture exactly as recorded."
        )
    plan = plan_correction(measurements, unavailable=lacking)
    log.info("%s", plan.summary())
    return plan


def _publish_atomic(staged: Path, output: Path) -> None:
    """Copy across filesystems under a private name, then atomically publish."""
    atomic_copy(staged, output)


def _render_staging_dir() -> Path:
    """Return a writable Linux-side directory for unpublished renders."""
    preferred = app_home() / "render-staging"
    try:
        preferred.mkdir(parents=True, exist_ok=True)
        return preferred
    except OSError:
        fallback = Path(tempfile.gettempdir()) / "social-video-agent" / "render-staging"
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback


def _quick_silence_check(inputs: list[str], audio_graph: str, audio_label: str):
    """Cheap measurement used for draft and preview renders.

    Draft and preview do not need an accurate two-pass normalisation, but they
    do need to know whether the audio is silent, because that is what makes the
    encoder fail.
    """
    return measure_loudness(inputs, audio_graph, audio_label)


def expected_duration(edl: EDL) -> float:
    """What the output should be, for QA to compare against."""
    return Timeline(edl).duration
